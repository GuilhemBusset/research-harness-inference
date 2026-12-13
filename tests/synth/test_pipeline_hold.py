"""The pipeline's step that holds the stage's deployment while a session is on, and a deployment
that parks while a host runs (src/rhi/pipeline/hold.py; system design, sections 5.6 and 8.2; agent
hosts design, section 8.2): the action named Hold, after the copy of the weights and before the
stage's deployment actions, which runs the hold job on the source with a timeout of 36 hours; the
pools stack's name, the pool-state table's logical ID, the names of the stage's pools, the longest
a session lasts, whether the deployment parks, the hosts stack's name and the hosts table's logical
ID in its environment, as text; and a role that reads the resources of those two stacks, the
pool-state table's items and the hosts table whole, and holds nothing else but what CDK Pipelines
gives every project, parked or not.

The tests read the app's own pipeline, the one that is deployed, and the one the example
configuration parked synthesizes.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

    import aws_cdk as cdk

Templates = dict[str, dict[str, Any]]

PIPELINE_TEMPLATE = "RhiPipeline.template.json"
STAGE = "Rhi"
ACTION = "Hold"
SCRIPT = "scripts/pipeline/deploy_hold.py"
STACK_VARIABLE = "RHI_HOLD_POOLS_STACK"
LOGICAL_ID_VARIABLE = "RHI_HOLD_TABLE_LOGICAL_ID"
POOLS_VARIABLE = "RHI_HOLD_POOLS"
SESSION_MAX_HOURS_VARIABLE = "RHI_HOLD_SESSION_MAX_HOURS"
PARKING_VARIABLE = "RHI_HOLD_PARKING"
HOSTS_STACK_VARIABLE = "RHI_HOLD_HOSTS_STACK"
HOSTS_LOGICAL_ID_VARIABLE = "RHI_HOLD_HOSTS_TABLE_LOGICAL_ID"
REPO = Path(__file__).resolve().parents[2]


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def text(value: Any) -> str:
    """A value of the template as text, `<>` in place of each pseudo parameter and `<Name>` or
    `<Name.Attribute>` in place of each resource."""
    if isinstance(value, str):
        return value
    ((function, argument),) = value.items()
    if function == "Fn::Join":
        return argument[0].join(text(part) for part in argument[1])
    if function == "Ref":
        return "<>" if argument.startswith("AWS::") else f"<{argument}>"
    assert function == "Fn::GetAtt", value
    return f"<{'.'.join(argument)}>"


class Hold:
    """The step of the synthesized pipeline: its action, the actions of its stage, its project, its
    environment and what its role is allowed, as `(action, resource)` pairs."""

    def __init__(self, templates: Templates) -> None:
        self.resources = templates[PIPELINE_TEMPLATE]["Resources"]
        (pipeline,) = [r["Properties"] for r in self.resources.values() if r["Type"] == "AWS::CodePipeline::Pipeline"]
        self.pipeline = pipeline
        ((stage, self.action),) = [
            (stage, action) for stage in pipeline["Stages"] for action in stage["Actions"] if action["Name"] == ACTION
        ]
        assert stage["Name"] == STAGE
        self.actions = stage["Actions"]
        project_id = self.action["Configuration"]["ProjectName"]["Ref"]
        self.project = self.resources[project_id]["Properties"]
        self.environment = {v["Name"]: v["Value"] for v in self.project["Environment"]["EnvironmentVariables"]}
        role = self.project["ServiceRole"]["Fn::GetAtt"][0]
        assert not self.resources[role]["Properties"].get("ManagedPolicyArns")
        assert not self.resources[role]["Properties"].get("Policies")
        statements = [
            statement
            for policy in self.resources.values()
            if policy["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy")
            and {"Ref": role} in policy["Properties"].get("Roles", [])
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert all(set(statement) == {"Action", "Effect", "Resource"} for statement in statements)
        assert all(statement["Effect"] == "Allow" for statement in statements)
        self.allowed = {
            (action, text(resource))
            for statement in statements
            for action in as_list(statement["Action"])
            for resource in as_list(statement["Resource"])
        }
        self.own = f"<{project_id}>"
        self.artifacts = f"<{pipeline['ArtifactStore']['Location']['Ref']}.Arn>"

    def run_order(self, name: str) -> int:
        (action,) = [action for action in self.actions if action["Name"] == name]
        return action["RunOrder"]

    def deployed_at(self) -> list[int]:
        return [action["RunOrder"] for action in self.actions if action["ActionTypeId"]["Provider"] == "CloudFormation"]


@pytest.fixture(scope="module")
def hold(templates: Templates) -> Hold:
    return Hold(templates)


@pytest.fixture(scope="module")
def parked(app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> Hold:
    """The step of the pipeline the example configuration synthesizes parked."""
    outdir = tmp_path_factory.mktemp("cdk.out")
    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    example = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    app_module.build(example, outdir=str(outdir), context=context).synth()
    return Hold({PIPELINE_TEMPLATE: json.loads((outdir / PIPELINE_TEMPLATE).read_text(encoding="utf-8"))})


def deployed_table(hold: Hold, templates: Templates, stack: str, logical_id: str) -> dict[str, Any]:
    """The resource of that logical ID in the template the stage deploys under that stack's name."""
    (path,) = {
        action["Configuration"]["TemplatePath"].partition("::")[2]
        for action in hold.actions
        if action["Configuration"].get("StackName") == stack and "TemplatePath" in action["Configuration"]
    }
    return templates[path]["Resources"][logical_id]


def test_the_hold_runs_after_the_copy_and_before_the_stage_s_deployment(hold: Hold) -> None:
    assert hold.action["ActionTypeId"] == {"Category": "Build", "Owner": "AWS", "Provider": "CodeBuild", "Version": "1"}
    assert hold.deployed_at()
    assert hold.run_order("CopyWeights") < hold.action["RunOrder"] < min(hold.deployed_at())
    # It runs the hold job on the source, in a locked environment.
    (source,) = hold.pipeline["Stages"][0]["Actions"]
    assert hold.action["InputArtifacts"] == source["OutputArtifacts"]
    phases = json.loads(hold.project["Source"]["BuildSpec"])["phases"]
    assert phases["build"]["commands"] == ["uv sync --locked", f"uv run --locked python {SCRIPT}"]


def test_the_hold_waits_up_to_codebuild_s_limit(hold: Hold) -> None:
    assert hold.project["TimeoutInMinutes"] == 36 * 60


def test_the_hold_is_told_the_pools_stack_and_the_pool_state_table(
    hold: Hold, templates: Templates, app: cdk.App
) -> None:
    stage: Any = app.node.find_child(STAGE)
    table = stage.pools.tables.pool_state.node.default_child
    stack, logical_id = hold.environment[STACK_VARIABLE], hold.environment[LOGICAL_ID_VARIABLE]
    # Text, not a reference: the stage is another assembly.
    assert (stack, logical_id) == (stage.pools.stack_name, stage.pools.resolve(table.logical_id))
    # The stack the stage deploys under that name holds an unnamed table of that logical ID.
    resource = deployed_table(hold, templates, stack, logical_id)
    assert resource["Type"] == "AWS::DynamoDB::Table" and "TableName" not in resource["Properties"]


def test_the_hold_is_told_the_hosts_stack_and_the_hosts_table(hold: Hold, templates: Templates, app: cdk.App) -> None:
    stage: Any = app.node.find_child(STAGE)
    table = stage.hosts.tables.hosts.node.default_child
    stack, logical_id = hold.environment[HOSTS_STACK_VARIABLE], hold.environment[HOSTS_LOGICAL_ID_VARIABLE]
    assert (stack, logical_id) == (stage.hosts.stack_name, stage.hosts.resolve(table.logical_id))
    resource = deployed_table(hold, templates, stack, logical_id)
    assert resource["Type"] == "AWS::DynamoDB::Table" and "TableName" not in resource["Properties"]


def test_the_hold_is_told_whether_the_deployment_parks(hold: Hold, parked: Hold, app: cdk.App) -> None:
    stage: Any = app.node.find_child(STAGE)
    assert stage.config.parked is False
    assert (hold.environment[PARKING_VARIABLE], parked.environment[PARKING_VARIABLE]) == ("false", "true")
    # Parked, the step names the same stacks and tables.
    names = (STACK_VARIABLE, LOGICAL_ID_VARIABLE, HOSTS_STACK_VARIABLE, HOSTS_LOGICAL_ID_VARIABLE)
    assert [parked.environment[name] for name in names] == [hold.environment[name] for name in names]


def test_the_hold_is_told_every_pool_of_the_stage_and_the_longest_session(hold: Hold, app: cdk.App) -> None:
    stage: Any = app.node.find_child(STAGE)
    pools = [pool.name for pool in stage.config.pools]
    # The job reads one session item per name: every pool is named, and nothing else is.
    assert pools and hold.environment[POOLS_VARIABLE].split(",") == pools
    assert hold.environment[SESSION_MAX_HOURS_VARIABLE] == str(stage.config.session_max_hours)


@pytest.mark.parametrize("parking", [False, True], ids=["unparked", "parked"])
def test_the_hold_s_role_reads_the_two_stacks_and_the_two_tables_and_nothing_else(
    request: pytest.FixtureRequest, parking: bool
) -> None:
    hold: Hold = request.getfixturevalue("parked" if parking else "hold")
    stack, logical_id = hold.environment[STACK_VARIABLE], hold.environment[LOGICAL_ID_VARIABLE]
    hosts, hosts_id = hold.environment[HOSTS_STACK_VARIABLE], hold.environment[HOSTS_LOGICAL_ID_VARIABLE]
    every_project = {
        *((action, hold.artifacts) for action in ("s3:GetBucket*", "s3:GetObject*", "s3:List*")),
        *((action, f"{hold.artifacts}/*") for action in ("s3:GetBucket*", "s3:GetObject*", "s3:List*")),
        *(
            (action, f"arn:<>:logs:<>:<>:log-group:/aws/codebuild/{hold.own}{suffix}")
            for action in ("logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents")
            for suffix in ("", ":*")
        ),
        *(
            (f"codebuild:{action}", f"arn:<>:codebuild:<>:<>:report-group/{hold.own}-*")
            for action in (
                "BatchPutCodeCoverages",
                "BatchPutTestCases",
                "CreateReport",
                "CreateReportGroup",
                "UpdateReport",
            )
        ),
    }
    assert hold.allowed - every_project == {
        ("cloudformation:DescribeStackResource", f"arn:<>:cloudformation:<>:<>:stack/{stack}/*"),
        ("dynamodb:GetItem", f"arn:<>:dynamodb:<>:<>:table/{stack}-{logical_id}-*"),
        ("cloudformation:DescribeStackResource", f"arn:<>:cloudformation:<>:<>:stack/{hosts}/*"),
        ("dynamodb:Scan", f"arn:<>:dynamodb:<>:<>:table/{hosts}-{hosts_id}-*"),
    }
