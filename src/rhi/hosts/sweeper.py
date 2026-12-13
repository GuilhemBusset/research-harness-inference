"""The sweeper: the one role that terminates a host, one invocation at a time, every minute (agent
hosts design, sections 2, 5.1, 8.4 and 8.5).

The function runs the hosts' package, `services/hosts/` (`rhi_hosts.sweeper.handler`), on arm64,
packaged from `uv.lock` by `rhi.packaging`, as the scaler is (`rhi.pools.scaler`). Its reserved
concurrency is 1, so two runs never overlap. An EventBridge rule invokes it every minute; the hosts
API invokes it after a student's command that wrote, and the instructor's commands with the
instructor's own credentials. A run ends before the next starts, a failed one is not retried, and
an invocation that waited more than a minute is dropped: the next run reads everything again.

**How it is found.** The construct is `Sweeper` in the hosts stack and its function is its child
`Function`, so the admin CLI finds the function by its logical ID, as it finds the scaler's. No
listener rule, target group or function URL names it, and the only permission that names it is the
schedule's. This module grants no role the right to invoke it: the hosts API's construct grants its
own role, as the construct that creates a resource makes its grants once both exist.

**Its logs** go to the log group `LOG_GROUP_NAME`, a fixed name, so that the admin's export can
name it (section 6.6). Parked, the function, its role and its schedule go, and the log group stays
under its logical ID (`log_group`).

**Its role** is section 8.4's row, every statement written out here, with no managed policy:

- `ec2:TerminateInstances` on the instances of the stack's account and region, under the condition
  that the instance carries the tag `rhi-host`, whatever its value: it may terminate any host and
  no other instance;
- `ec2:DescribeInstances` and `ec2:DescribeNetworkInterfaces` on every resource, the only way AWS
  grants them: a run reads the hosts' instances and what is still attached to a seat's group;
- the hosts table's items read and written, and the keys table's items read only, as the scaler's
  role holds its own tables (`rhi.access.issuer`, `READ_ACTIONS` and `WRITE_ACTIONS`);
- `lambda:InvokeFunction` on the host issuer's function alone, by its ARN;
- writing to its own log group, and `aps:RemoteWrite` on the metrics workspace alone;
- `cloudwatch:PutMetricData` on every resource, the only way AWS grants it, under the condition that
  the namespace is `rhi/hosts` and no other, as the scaler's role holds it (`rhi.pools.scaler`): a
  completed run publishes the three numbers the hosts' alarms read (`rhi_hosts.cloudwatch`);
- for the cleanup of the hosts' image (`rhi_hosts.images`), four grants:
  - `cloudformation:DescribeStacks` on the hosts stack alone, by its own ID;
  - `ec2:DescribeLaunchTemplateVersions` and `ec2:DescribeImages` on every resource, the only way
    EC2 grants them, for a request made in the stack's region alone (`aws:RequestedRegion`), as
    `rhi.hosts.image_roles` conditions its descriptions;
  - `ec2:DeregisterImage` on the images of the stack's region, whose ARNs hold no account, under
    the condition that the image carries the tag `Ec2ImageBuilderArn` with a value that names an
    image of the hosts' recipe: Image Builder's image ARN in the stack's account and region, up to
    the recipe's name (`NAME` of `rhi.hosts.image`), then anything;
  - `ec2:DeleteSnapshot` on the snapshots of the stack's region, under the condition that the
    snapshot carries Image Builder's tag `CreatedBy` with the value `EC2 Image Builder`, as the
    image's execution role holds it: EC2 asks for it of whoever deletes an image's snapshots with
    the image.

It may not launch, open a session, send a command, or write the keys table. The keys table and the
workspace are another stack's, read through their outputs (`rhi.hosts.stack`); each statement names
them by an ARN built here, in the stack's account and region, around the name or the ID it reads.

**Its environment** is what `rhi_hosts.sweeper` reads, under the names `rhi_hosts.handler` gives:

- `RHI_HOSTS_TABLE` and `RHI_KEYS_TABLE`: the names the deployment gives the two tables;
- `RHI_HOST_ISSUER_FUNCTION`: the host issuer's function's name;
- `RHI_HOST_SEATS`: each seat's number and its security group's ID (`seats_text`);
- `RHI_HOSTS_SETTINGS`: the configuration's `hosts` settings, a literal string (`settings_text`);
- `RHI_REMOTE_WRITE_URL`: the workspace's remote-write address, joined as the scaler's is;
- `RHI_HOSTS_STACK`: the hosts stack's own ID, whose status the image's cleanup reads.

The two texts of the seats and the settings are made here, once, by `seats_text` and
`settings_text`: the hosts API is given the very same.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import aws_cdk as cdk
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

from rhi import packaging
from rhi.access.issuer import READ_ACTIONS, WRITE_ACTIONS
from rhi.hosts.connect import HOST_TAG
from rhi.hosts.image import NAME as RECIPE
from rhi.hosts.image_roles import CREATED_BY, IMAGE_BUILDER
from rhi.hosts.issuer import REMOTE_WRITE_URL_VARIABLE
from rhi.observability import prometheus
from rhi.pools.scaler import REMOTE_WRITE_PATH
from rhi_common.host_settings import settings_table
from rhi_hosts import handler as api_handler
from rhi_hosts.cloudwatch import NAMESPACE as METRICS_NAMESPACE
from rhi_hosts.images import TAG as IMAGE_TAG
from rhi_hosts.sweeper import HOSTS_STACK_VARIABLE

if TYPE_CHECKING:
    from aws_cdk import aws_dynamodb as dynamodb

    from rhi.hosts.issuer import HostIssuer
    from rhi.hosts.seats import Seats
    from rhi.observability.prometheus import PrometheusWorkspace
    from rhi_common.host_settings import HostSettings

HANDLER = "rhi_hosts.sweeper.handler"
ARCHITECTURE = lambda_.Architecture.ARM_64
# A run must end before the next one starts.
TIMEOUT = cdk.Duration.seconds(50)
MEMORY_MB = 256
RESERVED_CONCURRENCY = 1
SCHEDULE = events.Schedule.rate(cdk.Duration.minutes(1))
# An invocation older than a minute is one the next run replaces.
MAX_EVENT_AGE = cdk.Duration.minutes(1)

LOG_GROUP_NAME = "/rhi/hosts/sweeper"
LOG_RETENTION = logs.RetentionDays.THREE_MONTHS  # Section 6.6 (`rhi.retention`).

TERMINATE = ("ec2:TerminateInstances",)
# What a run reads of the hosts' instances and of the seats' groups; AWS grants each on every resource only.
DESCRIBE = ("ec2:DescribeInstances", "ec2:DescribeNetworkInterfaces")
INVOKE = ("lambda:InvokeFunction",)
LOG_ACTIONS = ("logs:CreateLogStream", "logs:PutLogEvents")
# Granted on every resource only, and narrowed by its condition to the sweeper's namespace.
PUBLISH_ACTIONS = ("cloudwatch:PutMetricData",)
# The cleanup of the hosts' image: the stack's status, the template's latest version and the AMIs,
# the last two granted on every resource only, and the removal of an AMI with its snapshots.
STACK_READ = ("cloudformation:DescribeStacks",)
IMAGE_DESCRIBE = ("ec2:DescribeLaunchTemplateVersions", "ec2:DescribeImages")
DEREGISTER = ("ec2:DeregisterImage",)
DELETE_SNAPSHOT = ("ec2:DeleteSnapshot",)


def log_group(scope: Construct) -> logs.LogGroup:
    """The sweeper's log group, of a fixed name, as the child `Logs` of `scope`: the construct's own,
    or, for a parked stage, a construct of the same ID that holds the log group alone, so that it
    keeps its logical ID while what writes to it is gone."""
    return logs.LogGroup(
        scope,
        "Logs",
        log_group_name=LOG_GROUP_NAME,
        retention=LOG_RETENTION,
        removal_policy=cdk.RemovalPolicy.DESTROY,
    )


def seats_text(seats: Seats) -> str:
    """`RHI_HOST_SEATS`: a JSON object from each seat's number to its security group's ID."""
    stack = cdk.Stack.of(seats)
    return stack.to_json_string({str(number): group.security_group_id for number, group in seats.by_number.items()})


def settings_text(hosts: HostSettings) -> str:
    """`RHI_HOSTS_SETTINGS`: the JSON form of the configuration's `hosts`, a literal string."""
    return json.dumps(settings_table(hosts), sort_keys=True)


def statements(
    stack: cdk.Stack,
    *,
    hosts: dynamodb.ITable,
    keys: dynamodb.ITable,
    issuer_arn: str,
    workspace: PrometheusWorkspace,
    logs_arn: str,
) -> list[iam.PolicyStatement]:
    """The sweeper's statements, for the account and region of `stack`."""
    instances = stack.format_arn(service="ec2", resource="instance", resource_name="*")
    keys_arn = stack.format_arn(service="dynamodb", resource="table", resource_name=keys.table_name)
    workspace_arn = stack.format_arn(
        service="aps", resource="workspace", resource_name=workspace.workspace.attr_workspace_id
    )
    # The ARN of an image and of a snapshot holds no account.
    images = f"arn:{stack.partition}:ec2:{stack.region}::image/*"
    snapshots = f"arn:{stack.partition}:ec2:{stack.region}::snapshot/*"
    of_the_recipe = f"arn:{stack.partition}:imagebuilder:{stack.region}:{stack.account}:image/{RECIPE}*"
    return [
        # The tag exists, whatever its value: only a host carries it.
        iam.PolicyStatement(
            actions=list(TERMINATE),
            resources=[instances],
            conditions={"Null": {f"aws:ResourceTag/{HOST_TAG}": "false"}},
        ),
        iam.PolicyStatement(actions=list(DESCRIBE), resources=["*"]),
        iam.PolicyStatement(actions=READ_ACTIONS + WRITE_ACTIONS, resources=[hosts.table_arn]),
        iam.PolicyStatement(actions=READ_ACTIONS, resources=[keys_arn]),
        iam.PolicyStatement(actions=list(INVOKE), resources=[issuer_arn]),
        iam.PolicyStatement(actions=list(LOG_ACTIONS), resources=[logs_arn]),
        iam.PolicyStatement(actions=list(prometheus.WRITE_ACTIONS), resources=[workspace_arn]),
        iam.PolicyStatement(
            actions=list(PUBLISH_ACTIONS),
            resources=["*"],
            conditions={"StringEquals": {"cloudwatch:namespace": METRICS_NAMESPACE}},
        ),
        # The cleanup of the hosts' image.
        iam.PolicyStatement(actions=list(STACK_READ), resources=[stack.stack_id]),
        iam.PolicyStatement(
            actions=list(IMAGE_DESCRIBE),
            resources=["*"],
            conditions={"StringEquals": {"aws:RequestedRegion": stack.region}},
        ),
        iam.PolicyStatement(
            actions=list(DEREGISTER),
            resources=[images],
            conditions={"StringLike": {f"aws:ResourceTag/{IMAGE_TAG}": of_the_recipe}},
        ),
        iam.PolicyStatement(
            actions=list(DELETE_SNAPSHOT),
            resources=[snapshots],
            conditions={"StringEquals": {f"aws:ResourceTag/{CREATED_BY}": IMAGE_BUILDER}},
        ),
    ]


class Sweeper(Construct):
    """The sweeper's function, as `function`, its role, as `role`, its log group, as `log_group`, and
    the rule that invokes it every minute, as `schedule`. Of `hosts_settings`, every entry is
    written into the function's environment."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        hosts_settings: HostSettings,
        hosts: dynamodb.ITable,
        keys: dynamodb.ITable,
        seats: Seats,
        issuer: HostIssuer,
        workspace: PrometheusWorkspace,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)
        lambda_service = iam.ServicePrincipal("lambda.amazonaws.com")
        # Its own role, with no managed policy: what the function may do is listed here, whole.
        self.role = iam.Role(self, "Role", assumed_by=lambda_service)  # ty: ignore[invalid-argument-type] - as in `rhi.access.issuer`
        self.log_group = log_group(self)
        for statement in statements(
            stack,
            hosts=hosts,
            keys=keys,
            issuer_arn=issuer.function.function_arn,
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
            reserved_concurrent_executions=RESERVED_CONCURRENCY,
            max_event_age=MAX_EVENT_AGE,
            retry_attempts=0,
            environment={
                api_handler.HOSTS_TABLE_VARIABLE: hosts.table_name,
                api_handler.KEYS_TABLE_VARIABLE: keys.table_name,
                api_handler.HOST_ISSUER_FUNCTION_VARIABLE: issuer.function.function_name,
                api_handler.SEATS_VARIABLE: seats_text(seats),
                api_handler.SETTINGS_VARIABLE: settings_text(hosts_settings),
                REMOTE_WRITE_URL_VARIABLE: cdk.Fn.join(
                    "", [workspace.workspace.attr_prometheus_endpoint, REMOTE_WRITE_PATH]
                ),
                HOSTS_STACK_VARIABLE: stack.stack_id,
            },
        )
        # The function names its role, and the CDK makes it depend on the role as well, which cfn-lint
        # warns about (W3005): it keeps its dependency on the role's policy alone.
        policy = self.role.node.find_child("DefaultPolicy").node.default_child
        function = self.function.node.default_child
        assert isinstance(policy, cdk.CfnResource) and isinstance(function, cdk.CfnResource)
        function.add_override("DependsOn", [stack.get_logical_id(policy)])

        self.schedule = events.Rule(
            self,
            "Schedule",
            schedule=SCHEDULE,
            targets=[targets.LambdaFunction(self.function, retry_attempts=0)],  # ty: ignore[invalid-argument-type]
        )
