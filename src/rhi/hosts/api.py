"""The hosts API: the one role that may launch a host, a function behind the public load balancer
under `/hosts` (agent hosts design, sections 2, 5.1, 8.3, 8.4 and 8.5).

The function runs the hosts' package, `services/hosts/` (`rhi_hosts.handler.handler`), on arm64,
packaged from `uv.lock` by `rhi.packaging`, as the key issuer runs its own (`rhi.access.issuer`):
privileges apart from the data path, nothing running at rest. Its reserved concurrency is the
hosts' setting `api_reserved_concurrency`. Its timeout, `TIMEOUT`, is longer than the 20 seconds a
throttled launch is repeated (section 5.4) and shorter than the load balancer's idle timeout.

**How it is reached.** One rule of the public load balancer's HTTPS listener, at priority
`PRIORITY`, forwards `/hosts` and the paths under `/hosts/` to the function's target group. The
gateway's rule is at 10, the key issuer's at 20 and Grafana's at 30. The listener exists only while
the configuration's `https_listener` is true (`rhi.network.edge`): without it the function has no
target group, no rule and no permission for the load balancer to invoke it, and nothing reaches it.
With it, that permission holds only for a load balancer of the deploying account. The listener is
the network stack's, read through that stack's output, never its export, as the hosts stack reads
every other stack (`rhi.hosts.stack`).

**Its logs** go to the log group `LOG_GROUP_NAME`, a fixed name (section 6.6). Parked, the function,
its role, its target group, its permission and its rule go, and the log group stays under its
logical ID (`log_group`).

**Its role** is section 8.4's row, every statement written out in `statements`, with no managed
policy. The launch follows the promotion job's
(`rhi.pipeline.image_promotion`): the template named, the tags required in the request, tagging
only within the launch, one role passed to one service.

- `ec2:RunInstances` on the hosts' launch template, `rhi-host`, alone, by its ARN;
- `ec2:RunInstances` on the other resources of the call, each only in a call that names that
  template (`ec2:LaunchTemplate`): instances of the four types of the hosts' sizes whose request
  carries the tags `rhi-host` and `rhi-seat` and no other key; volumes and network interfaces; the
  VPC's private subnets, by their ARNs; security groups that carry the tag `rhi-seat`; and the image
  only as the template's own (`ec2:IsLaunchTemplateResource`);
- `ec2:CreateTags` on instances only within the launch, with the same two keys and no other;
- `iam:PassRole` on the hosts' instance role alone, to EC2 alone;
- the hosts table's items read and written, and the keys table's items read only;
- `lambda:InvokeFunction` on the host issuer's function and the sweeper's;
- writing to its own log group, and `aps:RemoteWrite` on the metrics workspace alone;
- for the route `connect` (sections 6.1 and 6.2), as the connect role writes them
  (`rhi.hosts.connect`): `ec2-instance-connect:SendSSHPublicKey` on instances that carry the tag
  `rhi-host`, for the operating-system user `ubuntu` alone (`ec2:osuser`); `ssm:StartSession` in
  two statements, on instances that carry the tag `rhi-host` and on the stack's document
  `rhi-host-ssh` alone, by its name (`DOCUMENT_NAME`), never AWS's `AWS-StartSSHSession`; and
  `ssmmessages:OpenDataChannel` on a session only while its tag `aws:ssmmessages:session-id` is
  the caller's own user ID, so that the address the route signs is one IAM allows.

It may not terminate, stop, start or modify an instance, change a tag outside a launch or a
security group, write the keys table, send a command, or resume or terminate a session. IAM cannot
restrict user data: the launch template sets none and the API passes none. Whether EC2 and Systems
Manager enforce each condition as written is spike S18's.

**Its environment** is what `rhi_hosts.handler` reads, under the names it gives:

- `RHI_HOSTS_TABLE` and `RHI_KEYS_TABLE`: the names the deployment gives the two tables;
- `RHI_COURSE_END`: the configuration's course end, YYYY-MM-DD;
- `RHI_HOST_LAUNCH_TEMPLATE`: the launch template's ID;
- `RHI_HOST_SEATS` and `RHI_HOSTS_SETTINGS`: the very texts the sweeper is given
  (`rhi.hosts.sweeper`, `seats_text` and `settings_text`), so the two functions decide from one table;
- `RHI_HOST_SUBNETS`: a JSON list of pairs of a zone and its private subnet, in the VPC's order;
- `RHI_HOST_ISSUER_FUNCTION` and `RHI_SWEEPER_FUNCTION`: the two functions' names;
- `RHI_REMOTE_WRITE_URL`: the workspace's remote-write address, joined as the scaler's is.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk
from aws_cdk import aws_elasticloadbalancingv2 as elbv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

from rhi import packaging
from rhi.access.issuer import LOAD_BALANCER_PRINCIPAL, READ_ACTIONS, WRITE_ACTIONS, _AccountScopedTarget
from rhi.hosts.connect import DOCUMENT_NAME, HOST_TAG, OPEN_DATA_CHANNEL, SESSION_OWNER_TAG, START_SESSION
from rhi.hosts.issuer import REMOTE_WRITE_URL_VARIABLE
from rhi.hosts.seats import SEAT_TAG
from rhi.hosts.sweeper import seats_text, settings_text
from rhi.network.vpc import PRIVATE
from rhi.observability import prometheus
from rhi.pools.scaler import REMOTE_WRITE_PATH
from rhi_hosts import handler as api_handler

if TYPE_CHECKING:
    from aws_cdk import aws_dynamodb as dynamodb
    from aws_cdk import aws_ec2 as ec2

    from rhi.config import Config
    from rhi.hosts.issuer import HostIssuer
    from rhi.hosts.launch_template import HostLaunchTemplate
    from rhi.hosts.role import HostRole
    from rhi.hosts.seats import Seats
    from rhi.hosts.sweeper import Sweeper
    from rhi.observability.prometheus import PrometheusWorkspace

HANDLER = "rhi_hosts.handler.handler"
ARCHITECTURE = lambda_.Architecture.ARM_64
# Longer than the 20 seconds a throttled launch is repeated (section 5.4), with the transaction and
# the invocations around it, and far shorter than the load balancer's idle timeout.
TIMEOUT = cdk.Duration.seconds(60)
MEMORY_MB = 256

LOG_GROUP_NAME = "/rhi/hosts/api"
LOG_RETENTION = logs.RetentionDays.THREE_MONTHS  # Section 6.6 (`rhi.retention`).

# The listener's rules need distinct priorities: the gateway's 10, the issuer's 20, Grafana's 30.
PRIORITY = 40
PATH_PATTERNS = ("/hosts", "/hosts/*")

# The tags a launch gives a host, and the only keys it may give.
LAUNCH_TAGS = (HOST_TAG, SEAT_TAG)
RUN = ("ec2:RunInstances",)
CREATE_TAGS = ("ec2:CreateTags",)
PASS_ROLE = ("iam:PassRole",)
EC2_SERVICE = "ec2.amazonaws.com"
INVOKE = ("lambda:InvokeFunction",)
LOG_ACTIONS = ("logs:CreateLogStream", "logs:PutLogEvents")
KEY_PUSH = "ec2-instance-connect:SendSSHPublicKey"
# The one user a key is pushed for: the user the hosts' image logs in (section 6.1).
HOST_USER = "ubuntu"


def log_group(scope: Construct) -> logs.LogGroup:
    """The hosts API's log group, of a fixed name, as the child `Logs` of `scope`: the construct's
    own, or, for a parked stage, a construct of the same ID that holds the log group alone, so that
    it keeps its logical ID while what writes to it is gone."""
    return logs.LogGroup(
        scope,
        "Logs",
        log_group_name=LOG_GROUP_NAME,
        retention=LOG_RETENTION,
        removal_policy=cdk.RemovalPolicy.DESTROY,
    )


def host_subnets(vpc: ec2.IVpc) -> list[ec2.ISubnet]:
    """The VPC's private subnets, one for each of its zones, in the order of its zones."""
    return list(vpc.select_subnets(subnet_group_name=PRIVATE).subnets)


def subnets_text(subnets: list[ec2.ISubnet]) -> str:
    """`RHI_HOST_SUBNETS`: a JSON list of pairs of a zone and its private subnet's ID."""
    stack = cdk.Stack.of(subnets[0])
    return stack.to_json_string([[subnet.availability_zone, subnet.subnet_id] for subnet in subnets])


def statements(
    stack: cdk.Stack,
    *,
    instance_types: list[str],
    launch_template_id: str,
    subnet_ids: list[str],
    instance_role_arn: str,
    hosts: dynamodb.ITable,
    keys: dynamodb.ITable,
    functions: list[str],
    workspace: PrometheusWorkspace,
    logs_arn: str,
) -> list[iam.PolicyStatement]:
    """The hosts API's statements, for the account and region of `stack`."""

    def ec2_arn(resource: str, name: str, account: str | None = None) -> str:
        return stack.format_arn(service="ec2", resource=resource, resource_name=name, account=account)

    template = ec2_arn("launch-template", launch_template_id)
    from_the_template = {"ArnEquals": {"ec2:LaunchTemplate": template}}
    two_keys = {"ForAllValues:StringEquals": {"aws:TagKeys": list(LAUNCH_TAGS)}}
    keys_arn = stack.format_arn(service="dynamodb", resource="table", resource_name=keys.table_name)
    workspace_arn = stack.format_arn(
        service="aps", resource="workspace", resource_name=workspace.workspace.attr_workspace_id
    )
    return [
        # The hosts' template, and no other.
        iam.PolicyStatement(actions=list(RUN), resources=[template]),
        # A host of one of the four types, tagged rhi-host and rhi-seat in the request and nothing else.
        iam.PolicyStatement(
            actions=list(RUN),
            resources=[ec2_arn("instance", "*")],
            conditions={
                **from_the_template,
                "StringEquals": {"ec2:InstanceType": instance_types},
                "Null": {f"aws:RequestTag/{key}": "false" for key in LAUNCH_TAGS},
                **two_keys,
            },
        ),
        # Its root volume and its network interface, and the private subnets, by their ARNs.
        iam.PolicyStatement(
            actions=list(RUN),
            resources=[
                ec2_arn("volume", "*"),
                ec2_arn("network-interface", "*"),
                *(ec2_arn("subnet", subnet) for subnet in subnet_ids),
            ],
            conditions=from_the_template,
        ),
        # A seat's security group: one that carries the tag rhi-seat.
        iam.PolicyStatement(
            actions=list(RUN),
            resources=[ec2_arn("security-group", "*")],
            conditions={**from_the_template, "Null": {f"aws:ResourceTag/{SEAT_TAG}": "false"}},
        ),
        # The image, only as the template's own. An image's ARN has no account.
        iam.PolicyStatement(
            actions=list(RUN),
            resources=[ec2_arn("image", "*", account="")],
            conditions={**from_the_template, "Bool": {"ec2:IsLaunchTemplateResource": "true"}},
        ),
        # Tags on the instance only as the launch creates it, the two keys alone.
        iam.PolicyStatement(
            actions=list(CREATE_TAGS),
            resources=[ec2_arn("instance", "*")],
            conditions={"StringEquals": {"ec2:CreateAction": "RunInstances"}, **two_keys},
        ),
        iam.PolicyStatement(
            actions=list(PASS_ROLE),
            resources=[instance_role_arn],
            conditions={"StringEquals": {"iam:PassedToService": EC2_SERVICE}},
        ),
        iam.PolicyStatement(actions=READ_ACTIONS + WRITE_ACTIONS, resources=[hosts.table_arn]),
        iam.PolicyStatement(actions=READ_ACTIONS, resources=[keys_arn]),
        iam.PolicyStatement(actions=list(INVOKE), resources=functions),
        iam.PolicyStatement(actions=list(LOG_ACTIONS), resources=[logs_arn]),
        iam.PolicyStatement(actions=list(prometheus.WRITE_ACTIONS), resources=[workspace_arn]),
        # The route `connect`: a key pushed to a host, for ubuntu alone.
        iam.PolicyStatement(
            actions=[KEY_PUSH],
            resources=[ec2_arn("instance", "*")],
            conditions={
                "Null": {f"aws:ResourceTag/{HOST_TAG}": "false"},
                "StringEquals": {"ec2:osuser": HOST_USER},
            },
        ),
        # A session started on a host, and on the stack's document alone: two statements, as the
        # connect role writes them, since a document carries no host's tag.
        iam.PolicyStatement(
            actions=[START_SESSION],
            resources=[ec2_arn("instance", "*")],
            conditions={"Null": {f"ssm:resourceTag/{HOST_TAG}": "false"}},
        ),
        iam.PolicyStatement(
            actions=[START_SESSION],
            resources=[stack.format_arn(service="ssm", resource="document", resource_name=DOCUMENT_NAME)],
        ),
        # The data channel of a session the role itself started. `${aws:userid}` is IAM's policy
        # variable, resolved when the call is made.
        iam.PolicyStatement(
            actions=[OPEN_DATA_CHANNEL],
            resources=[stack.format_arn(service="ssm", resource="session", resource_name="*")],
            conditions={"StringEquals": {f"ssm:resourceTag/{SESSION_OWNER_TAG}": "${aws:userid}"}},
        ),
    ]


class HostsApi(Construct):
    """The hosts API's function, as `function`, its role, as `role`, its log group, as `log_group`,
    and, when `listener` is given, its target group and its rule on that listener, as `target_group`
    and `rule`; both are None without one. Of `config`, `course_end` and `hosts` are read."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: Config,
        vpc: ec2.IVpc,
        hosts: dynamodb.ITable,
        keys: dynamodb.ITable,
        seats: Seats,
        launch_template: HostLaunchTemplate,
        host_role: HostRole,
        issuer: HostIssuer,
        sweeper: Sweeper,
        workspace: PrometheusWorkspace,
        listener: elbv2.IApplicationListener | None,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)
        subnets = host_subnets(vpc)
        template_id = launch_template.launch_template.ref
        lambda_service = iam.ServicePrincipal("lambda.amazonaws.com")
        # Its own role, with no managed policy: what the function may do is listed here, whole.
        self.role = iam.Role(self, "Role", assumed_by=lambda_service)  # ty: ignore[invalid-argument-type] - as in `rhi.access.issuer`
        self.log_group = log_group(self)
        for statement in statements(
            stack,
            instance_types=sorted(set(config.hosts.instance_types())),
            launch_template_id=template_id,
            subnet_ids=[subnet.subnet_id for subnet in subnets],
            instance_role_arn=host_role.role.role_arn,
            hosts=hosts,
            keys=keys,
            functions=[issuer.function.function_arn, sweeper.function.function_arn],
            workspace=workspace,
            logs_arn=self.log_group.log_group_arn,
        ):
            self.role.add_to_policy(statement)

        self.function = lambda_.Function(
            self,
            "Function",
            runtime=packaging.RUNTIME,
            architecture=ARCHITECTURE,
            handler=HANDLER,
            code=packaging.function_code("hosts", ARCHITECTURE),
            role=self.role,  # ty: ignore[invalid-argument-type] - as above
            log_group=self.log_group,
            memory_size=MEMORY_MB,
            timeout=TIMEOUT,
            reserved_concurrent_executions=config.hosts.api_reserved_concurrency,
            environment={
                api_handler.HOSTS_TABLE_VARIABLE: hosts.table_name,
                api_handler.KEYS_TABLE_VARIABLE: keys.table_name,
                api_handler.COURSE_END_VARIABLE: config.course_end.isoformat(),
                api_handler.LAUNCH_TEMPLATE_VARIABLE: template_id,
                api_handler.SEATS_VARIABLE: seats_text(seats),
                api_handler.SUBNETS_VARIABLE: subnets_text(subnets),
                api_handler.HOST_ISSUER_FUNCTION_VARIABLE: issuer.function.function_name,
                api_handler.SWEEPER_FUNCTION_VARIABLE: sweeper.function.function_name,
                api_handler.SETTINGS_VARIABLE: settings_text(config.hosts),
                REMOTE_WRITE_URL_VARIABLE: cdk.Fn.join(
                    "", [workspace.workspace.attr_prometheus_endpoint, REMOTE_WRITE_PATH]
                ),
            },
        )
        # The function names its role, and the CDK makes it depend on the role as well, which cfn-lint
        # warns about (W3005): it keeps its dependency on the role's policy alone.
        policy = self.role.node.find_child("DefaultPolicy").node.default_child
        function = self.function.node.default_child
        assert isinstance(policy, cdk.CfnResource) and isinstance(function, cdk.CfnResource)
        function.add_override("DependsOn", [stack.get_logical_id(policy)])

        self.target_group: elbv2.ApplicationTargetGroup | None = None
        self.rule: elbv2.ApplicationListenerRule | None = None
        if listener is None:
            return
        # Elastic Load Balancing may invoke the function only for a load balancer of the deploying
        # account, as the key issuer's (`rhi.access.issuer`).
        permission = lambda_.CfnPermission(
            self,
            "Invoke",
            action="lambda:InvokeFunction",
            function_name=self.function.function_arn,
            principal=LOAD_BALANCER_PRINCIPAL,
            source_account=stack.account,
        )
        # Multi-value headers on, as `rhi_hosts.handler` expects: only then does its event show a
        # request that sent two `Authorization` headers, which it refuses; with them off the load
        # balancer would pass the last one alone.
        target = _AccountScopedTarget(self.function, permission)
        self.target_group = elbv2.ApplicationTargetGroup(
            self,
            "Target",
            targets=[target],
            target_type=elbv2.TargetType.LAMBDA,
            multi_value_headers_enabled=True,
        )
        self.rule = elbv2.ApplicationListenerRule(
            self,
            "Rule",
            listener=listener,
            priority=PRIORITY,
            conditions=[elbv2.ListenerCondition.path_patterns(list(PATH_PATTERNS))],
            action=elbv2.ListenerAction.forward([self.target_group]),
        )
