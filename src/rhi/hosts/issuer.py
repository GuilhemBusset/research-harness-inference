"""The host issuer: the one role that issues a host's inference key, behind no route (agent hosts
design, sections 2, 5.1 and 6.3).

The function runs the issuer's package, `services/issuer/`, with its own handler,
`rhi_issuer.host_handler.handler`: one enrolment attempt, or a host's key revoked at its end. It is
built as the key issuer is (`rhi.access.issuer`), on arm64, from the same bundle, so a change to the
issuer's package deploys both functions: the host issuer is reviewed as the issuer is.

**How it is reached.** It is invoked asynchronously, by the hosts API at most once in five seconds
for a host and by the sweeper at each of its runs (section 5.1). An attempt that fails is asked
again by them, so Lambda retries no invocation, and an invocation that waited more than a minute
is dropped, as the scaler's are (`rhi.pools.scaler`). It has no reserved concurrency: section 17
gives none, and its callers bound it. No listener rule, target group, function URL or
resource-based permission names it, and this module grants no one the right to invoke it: the
sweeper's construct and the hosts API's each grant their own role, as the construct that creates a
resource makes its grants once both exist (`rhi.pools.role`).

**Its logs** go to the log group `LOG_GROUP_NAME`, a fixed name, so that the admin's export can
name it (section 6.6). Parked, the function and its role go, and the log group stays under its
logical ID (`log_group`).

**Its role** is section 8.4's row, every statement written out here, with no managed policy:

- `ssm:SendCommand` in two statements, as the spikes' contract check grants its own
  (`rhi.pipeline.spikes`): the enrolment document `rhi-host-enrol` alone, by its ARN in the stack's
  account and region, and the instances that carry the tag `rhi-host`, whatever its value, as the
  connect role names them (`rhi.hosts.connect`). IAM reads the condition on each resource the call
  names, and the document carries no such tag, so the condition has a statement of its own;
- `ssm:GetCommandInvocation`, the one read of a command's result the handler makes
  (`rhi_issuer.host_command`), and `ec2:DescribeInstances` (`rhi_issuer.host_enrol`), on every
  resource: AWS grants each on every resource only;
- the roster table's items read, and the keys table's items read and written, as the key issuer's
  role holds them (`rhi.access.issuer`, `READ_ACTIONS` and `WRITE_ACTIONS`), and no index: a host's
  key is found by the hash its row records;
- on the hosts table, `dynamodb:GetItem` and `dynamodb:UpdateItem` and nothing else: the issuer
  reads a row consistently and moves it to `ready` in the enrolment's transaction, and creates no
  row and deletes none;
- writing to its own log group, and `aps:RemoteWrite` on the metrics workspace alone, as the
  scaler's role holds it.

The tables of the access stack and the workspace are another stack's: the hosts stack reads them
through their outputs (`rhi.hosts.stack`). Each statement names its resource by an ARN built here,
in the stack's account and region, around the name or the ID it reads, so the ARN's form shows
which resource it is whatever the output holds.

What the function is told, as environment variables (`rhi_issuer.host_handler`):

- `RHI_HOSTS_TABLE`, `RHI_KEYS_TABLE` and `RHI_ROSTER_TABLE`: the names the deployment gives the
  three tables;
- `RHI_ENROLMENT_DOCUMENT`: the enrolment document's name, `rhi-host-enrol`;
- `RHI_COURSE_END`: the course end date, YYYY-MM-DD, from the configuration;
- `RHI_REMOTE_WRITE_URL`: the workspace's remote-write address, joined as the scaler's is.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

from rhi import packaging
from rhi.access.issuer import READ_ACTIONS, WRITE_ACTIONS
from rhi.hosts.connect import HOST_TAG
from rhi.hosts.enrolment import DOCUMENT_NAME
from rhi.observability import prometheus
from rhi.pools.scaler import REMOTE_WRITE_PATH

if TYPE_CHECKING:
    from aws_cdk import aws_dynamodb as dynamodb

    from rhi.config import Config
    from rhi.observability.prometheus import PrometheusWorkspace

HANDLER = "rhi_issuer.host_handler.handler"
ARCHITECTURE = lambda_.Architecture.ARM_64
# An attempt waits at most 5 seconds for a command's result (`rhi_issuer.host_command.WAIT_SECONDS`),
# after a description of the instance and before the enrolment's transaction.
TIMEOUT = cdk.Duration.seconds(30)
MEMORY_MB = 256
# Its callers ask again for what fails: no retry, and nothing older than a minute is run.
MAX_EVENT_AGE = cdk.Duration.minutes(1)

LOG_GROUP_NAME = "/rhi/hosts/issuer"
LOG_RETENTION = logs.RetentionDays.THREE_MONTHS  # Section 6.6 (`rhi.retention`).

SEND = "ssm:SendCommand"
# What the handler reads of a command and of an instance; AWS grants each on every resource only.
RESULT_READS = ("ssm:GetCommandInvocation",)
DESCRIBE = ("ec2:DescribeInstances",)
# On the hosts table: a row read, and a row moved to `ready`.
HOSTS_TABLE_ACTIONS = ("dynamodb:GetItem", "dynamodb:UpdateItem")
LOG_ACTIONS = ("logs:CreateLogStream", "logs:PutLogEvents")

HOSTS_TABLE_VARIABLE = "RHI_HOSTS_TABLE"
KEYS_TABLE_VARIABLE = "RHI_KEYS_TABLE"
ROSTER_TABLE_VARIABLE = "RHI_ROSTER_TABLE"
ENROLMENT_DOCUMENT_VARIABLE = "RHI_ENROLMENT_DOCUMENT"
COURSE_END_VARIABLE = "RHI_COURSE_END"
REMOTE_WRITE_URL_VARIABLE = "RHI_REMOTE_WRITE_URL"


def log_group(scope: Construct) -> logs.LogGroup:
    """The host issuer's log group, of a fixed name, as the child `Logs` of `scope`: the construct's
    own, or, for a parked stage, a construct of the same ID that holds the log group alone, so that it
    keeps its logical ID while what writes to it is gone."""
    return logs.LogGroup(
        scope,
        "Logs",
        log_group_name=LOG_GROUP_NAME,
        retention=LOG_RETENTION,
        removal_policy=cdk.RemovalPolicy.DESTROY,
    )


def statements(
    stack: cdk.Stack,
    *,
    hosts: dynamodb.ITable,
    roster: dynamodb.ITable,
    keys: dynamodb.ITable,
    workspace: PrometheusWorkspace,
    logs_arn: str,
) -> list[iam.PolicyStatement]:
    """The host issuer's statements, for the account and region of `stack`."""

    def table(name: str) -> str:
        return stack.format_arn(service="dynamodb", resource="table", resource_name=name)

    document = stack.format_arn(service="ssm", resource="document", resource_name=DOCUMENT_NAME)
    instances = stack.format_arn(service="ec2", resource="instance", resource_name="*")
    workspace_arn = stack.format_arn(
        service="aps", resource="workspace", resource_name=workspace.workspace.attr_workspace_id
    )
    return [
        iam.PolicyStatement(actions=[SEND], resources=[document]),
        # The tag exists, whatever its value: only a host carries it.
        iam.PolicyStatement(
            actions=[SEND], resources=[instances], conditions={"Null": {f"ssm:resourceTag/{HOST_TAG}": "false"}}
        ),
        iam.PolicyStatement(actions=[*RESULT_READS, *DESCRIBE], resources=["*"]),
        iam.PolicyStatement(actions=READ_ACTIONS, resources=[table(roster.table_name)]),
        iam.PolicyStatement(actions=READ_ACTIONS + WRITE_ACTIONS, resources=[table(keys.table_name)]),
        iam.PolicyStatement(actions=list(HOSTS_TABLE_ACTIONS), resources=[hosts.table_arn]),
        iam.PolicyStatement(actions=list(LOG_ACTIONS), resources=[logs_arn]),
        iam.PolicyStatement(actions=list(prometheus.WRITE_ACTIONS), resources=[workspace_arn]),
    ]


class HostIssuer(Construct):
    """The host issuer's function, as `function`, its role, as `role`, and its log group, as
    `log_group`. Of `config`, `course_end` is read."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: Config,
        hosts: dynamodb.ITable,
        roster: dynamodb.ITable,
        keys: dynamodb.ITable,
        workspace: PrometheusWorkspace,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)
        lambda_service = iam.ServicePrincipal("lambda.amazonaws.com")
        # Its own role, with no managed policy: what the function may do is listed here, whole.
        self.role = iam.Role(self, "Role", assumed_by=lambda_service)  # ty: ignore[invalid-argument-type] - as in `rhi.access.issuer`
        self.log_group = log_group(self)
        for statement in statements(
            stack, hosts=hosts, roster=roster, keys=keys, workspace=workspace, logs_arn=self.log_group.log_group_arn
        ):
            self.role.add_to_policy(statement)

        self.function = lambda_.Function(
            self,
            "Function",
            runtime=packaging.RUNTIME,
            architecture=ARCHITECTURE,
            handler=HANDLER,
            code=packaging.function_code("issuer", ARCHITECTURE),
            role=self.role,  # ty: ignore[invalid-argument-type] - as above
            log_group=self.log_group,
            memory_size=MEMORY_MB,
            timeout=TIMEOUT,
            max_event_age=MAX_EVENT_AGE,
            retry_attempts=0,
            environment={
                HOSTS_TABLE_VARIABLE: hosts.table_name,
                KEYS_TABLE_VARIABLE: keys.table_name,
                ROSTER_TABLE_VARIABLE: roster.table_name,
                ENROLMENT_DOCUMENT_VARIABLE: DOCUMENT_NAME,
                COURSE_END_VARIABLE: config.course_end.isoformat(),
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
