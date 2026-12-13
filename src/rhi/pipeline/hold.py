"""The pipeline's step that holds the stage's deployment while a session is active on any pool,
or the session switch is on, and a deployment that parks while a host runs (system design, sections
5.6, 8.2 and 8.4; agent hosts design, sections 8.2, 8.3 and 8.5).

There is one environment: a deployment that touches a pool refreshes its instances, which in a
class would cost the students their warm instances and cached transcripts, and a gateway
deployment drains for up to 30 minutes (sections 4.3 and 8.5). So among the stage's steps before
its deployment, the step runs `scripts/pipeline/deploy_hold.py`, on the source, in a locked
environment: it reads the session of every pool of the stage, and the session switch, and passes
once no session is active and the switch reads off: at once when that is already so, which is
also how a missing item reads, or when the pools stack or its table does not exist yet. Until then, the job reads them again every 60 seconds. It does not ask whose
session it is. The pipeline has no manual approval: this step is what keeps a deployment from
reaching a class or a measurement. On a deployment that parks, the job also reads the hosts table
whole and passes only once it holds no host row: a parked stage keeps the table and nothing that
could end a host. On any other deployment it reads nothing of the hosts table, since it replaces
no host.

**The action is named `ACTION`.** `tests/policy/test_pipeline.py` lists it, after the copy of the
weights and before the stage's deployment actions, and holds its role to what is written below.

**How long it waits.** A session is a few hours (assumption A2), and ends by itself at most the
configuration's `session_max_hours` after its start or its last change. The step's timeout is
CodeBuild's limit for one build, `TIMEOUT_HOURS`, so that only a hold of a day and a half fails
the execution (section 17).

**What the step is told.** `RHI_HOLD_POOLS_STACK` is the pools stack's name and
`RHI_HOLD_TABLE_LOGICAL_ID` the pool-state table's logical ID in it, both read from the stage as
text: the pipeline stack, another assembly, holds no reference to a resource of the stage
(`rhi.pipeline.spikes.pool_state_table_arn` reads the table the same way). The job finds the
table's name by that logical ID, as the admin CLI does. `RHI_HOLD_POOLS` holds the names of the
stage's pools, separated by commas, which no pool's name holds: the job reads the session item of
each, and none for a stage with no pool, whose variable is empty. `RHI_HOLD_SESSION_MAX_HOURS` is
the configuration's `session_max_hours`, the bound under which every reader reads a session
(`rhi_common.sessions`). `RHI_HOLD_PARKING` is `true` or `false`, the configuration's `parked` as
the pipeline synthesizes it, and `RHI_HOLD_HOSTS_STACK` and `RHI_HOLD_HOSTS_TABLE_LOGICAL_ID` are
the hosts stack's name and the hosts table's logical ID in it, read as the pools stack's are. All
come from the stage, as text. `PYTHONPATH` holds the
folders of pytest's import path, as in the synth step: the job imports `rhi_common`.

**The role** may read the one stack resource that names the table,
`cloudformation:DescribeStackResource` on the pools stack, and read the table's items,
`dynamodb:GetItem` on the pool-state table, named by the pools stack's name, its logical ID and
the suffix CloudFormation generates: a pool's session and the switch are items of that one table.
It may also read the one stack resource that names the hosts table,
`cloudformation:DescribeStackResource` on the hosts stack, and read that table whole,
`dynamodb:Scan` on the hosts table, named as the pool-state table is (`hosts_table_arn`). It holds
those two whether or not the deployment parks: the pipeline stack is one, and the job decides what
it reads.
Beside that it holds what CDK Pipelines gives every project of the pipeline: its own logs, its own
test reports and a read of its input in the artifact bucket. Nothing else: `tests/synth/test_pipeline_hold.py` and `tests/policy/test_pipeline.py` hold it to that.

The step is a step, not a construct: CDK Pipelines creates its project and role inside the
pipeline construct of `rhi.pipeline.stack`, whose acknowledgement file covers them. This module
creates no resource.
"""

from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from aws_cdk import pipelines

from rhi.pipeline.spikes import MAX_TIMEOUT_HOURS, pool_state_table_arn
from rhi.pipeline.synth import UV_VERSION, import_path
from rhi.stage import EndpointStage

# The name of the step's action.
ACTION = "Hold"
SCRIPT = "scripts/pipeline/deploy_hold.py"
# The variables that name the pools stack and the pool-state table's logical ID to the job.
STACK_VARIABLE = "RHI_HOLD_POOLS_STACK"
LOGICAL_ID_VARIABLE = "RHI_HOLD_TABLE_LOGICAL_ID"
# The variables that give the job the names of the stage's pools, separated by commas, and the
# configuration's `session_max_hours`.
POOLS_VARIABLE = "RHI_HOLD_POOLS"
SESSION_MAX_HOURS_VARIABLE = "RHI_HOLD_SESSION_MAX_HOURS"
# The variables that tell the job whether the deployment parks, and name the hosts stack and the
# hosts table's logical ID.
PARKING_VARIABLE = "RHI_HOLD_PARKING"
HOSTS_STACK_VARIABLE = "RHI_HOLD_HOSTS_STACK"
HOSTS_LOGICAL_ID_VARIABLE = "RHI_HOLD_HOSTS_TABLE_LOGICAL_ID"
# CodeBuild's limit for one build.
TIMEOUT_HOURS = MAX_TIMEOUT_HOURS

INSTALL_COMMANDS = [f"python3 -m pip install uv=={UV_VERSION}"]
COMMANDS = ["uv sync --locked", f"uv run --locked python {SCRIPT}"]


def pool_state_logical_id(stage: EndpointStage) -> str:
    """The logical ID of the pool-state table in the pools stack of `stage`, as text."""
    pools = stage.pools
    table = pools.tables.pool_state.node.default_child
    assert isinstance(table, cdk.CfnElement)
    logical_id = pools.resolve(table.logical_id)
    assert isinstance(logical_id, str)
    return logical_id


def hosts_logical_id(stage: EndpointStage) -> str:
    """The logical ID of the hosts table in the hosts stack of `stage`, as text."""
    hosts = stage.hosts
    table = hosts.tables.hosts.node.default_child
    assert isinstance(table, cdk.CfnElement)
    logical_id = hosts.resolve(table.logical_id)
    assert isinstance(logical_id, str)
    return logical_id


def hosts_table_arn(scope: cdk.Stack, stage: EndpointStage) -> str:
    """The ARN pattern of the hosts table of `stage`, in the partition, region and account of
    `scope`, as `rhi.pipeline.spikes.pool_state_table_arn` names the pool-state table: the hosts
    stack's name, a hyphen, the table's logical ID, a hyphen and the suffix CloudFormation adds."""
    name = f"{stage.hosts.stack_name}-{hosts_logical_id(stage)}-*"
    return scope.format_arn(service="dynamodb", resource="table", resource_name=name)


def hold_step(scope: cdk.Stack, source: pipelines.IFileSetProducer, stage: EndpointStage) -> pipelines.CodeBuildStep:
    """The step of the pipeline of `scope` that holds the deployment of `stage` while a session is
    active on one of its pools or the session switch is on, and while a host runs when it parks,
    on `source`."""
    pools_stack = scope.format_arn(
        service="cloudformation", resource="stack", resource_name=f"{stage.pools.stack_name}/*"
    )
    hosts_stack = scope.format_arn(
        service="cloudformation", resource="stack", resource_name=f"{stage.hosts.stack_name}/*"
    )
    return pipelines.CodeBuildStep(
        ACTION,
        input=source,
        install_commands=INSTALL_COMMANDS,
        commands=COMMANDS,
        env={
            STACK_VARIABLE: stage.pools.stack_name,
            LOGICAL_ID_VARIABLE: pool_state_logical_id(stage),
            POOLS_VARIABLE: ",".join(pool.name for pool in stage.config.pools),
            SESSION_MAX_HOURS_VARIABLE: str(stage.config.session_max_hours),
            PARKING_VARIABLE: "true" if stage.config.parked else "false",
            HOSTS_STACK_VARIABLE: stage.hosts.stack_name,
            HOSTS_LOGICAL_ID_VARIABLE: hosts_logical_id(stage),
            "PYTHONPATH": ":".join(import_path()),
        },
        role_policy_statements=[
            # The table's name, by its logical ID in the pools stack: that one stack's resources.
            iam.PolicyStatement(actions=["cloudformation:DescribeStackResource"], resources=[pools_stack]),
            # Each pool's session and the session switch, items of the pool-state table.
            iam.PolicyStatement(actions=["dynamodb:GetItem"], resources=[pool_state_table_arn(scope, stage)]),
            # The hosts table's name, by its logical ID in the hosts stack: that one stack's resources.
            iam.PolicyStatement(actions=["cloudformation:DescribeStackResource"], resources=[hosts_stack]),
            # Every item of the hosts table, read whole on a deployment that parks.
            iam.PolicyStatement(actions=["dynamodb:Scan"], resources=[hosts_table_arn(scope, stage)]),
        ],
        timeout=cdk.Duration.hours(TIMEOUT_HOURS),
    )
