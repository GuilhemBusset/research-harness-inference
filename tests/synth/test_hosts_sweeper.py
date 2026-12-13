"""The sweeper of the hosts stack (`rhi.hosts.sweeper`; agent hosts design, sections 2, 5.1, 8.4 and
8.5): one function of the hosts' package, one invocation at a time, invoked every minute with no
retry; its role, which holds section 8.4's row and nothing else; its environment; the logical ID the
admin CLI finds it by; no route; and, parked, its log group alone.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config
from rhi_common.host_settings import parse_host_settings

if TYPE_CHECKING:
    from types import ModuleType


REPO = Path(__file__).resolve().parents[2]
HOSTS = "Rhi-Hosts"
# The logical ID of the sweeper's function, the construct `Sweeper` and its child `Function`: the
# admin CLI finds the function by it, in the hosts stack.
FUNCTION_LOGICAL_ID = "SweeperFunction15FDF226"
PSEUDO = {"AWS::Partition": "P", "AWS::Region": "R", "AWS::AccountId": "A", "AWS::StackId": "<stack ID>"}
HERE = "arn:P:{service}:R:A"
VARIABLES = {
    "RHI_HOSTS_TABLE",
    "RHI_KEYS_TABLE",
    "RHI_HOST_ISSUER_FUNCTION",
    "RHI_HOST_SEATS",
    "RHI_HOSTS_SETTINGS",
    "RHI_REMOTE_WRITE_URL",
    "RHI_HOSTS_STACK",
}
READS = {"dynamodb:BatchGetItem", "dynamodb:ConditionCheckItem", "dynamodb:GetItem", "dynamodb:Query", "dynamodb:Scan"}
WRITES = {"dynamodb:BatchWriteItem", "dynamodb:DeleteItem", "dynamodb:PutItem", "dynamodb:UpdateItem"}


@dataclasses.dataclass(frozen=True)
class Stage:
    """The app's stage: its construct, and each stack's template by the stack's name."""

    stage: Any
    templates: dict[str, dict[str, Any]]

    def logical_id(self, construct: Any) -> str:
        stack = construct.stack
        return stack.resolve(stack.get_logical_id(construct.node.default_child or construct))

    def text(self, value: Any, stack: str = HOSTS) -> str:
        """A value as deployment reads it: a resource as `<stack/logical ID>`, with the attribute read,
        and a read of another stack's output as that output's value in its own stack."""
        if isinstance(value, str):
            return value
        ((function, argument),) = value.items()
        if function == "Ref":
            return PSEUDO.get(argument, f"<{stack}/{argument}>")
        if function == "Fn::GetAtt":
            return f"<{stack}/{'.'.join(argument)}>"
        if function == "Fn::GetStackOutput":
            output = self.templates[argument["StackName"]]["Outputs"][argument["OutputName"]]
            return self.text(output["Value"], argument["StackName"])
        assert function == "Fn::Join", function
        return argument[0].join(self.text(part, stack) for part in argument[1])


def built(outdir: Path, *, parked: bool) -> Stage:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(outdir), context=context, analytics_reporting=False)
    configuration = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=parked)
    stage = EndpointStage(app, "Rhi", config=configuration)
    stacks = app.synth().get_nested_assembly(stage.artifact_id).stacks
    return Stage(stage, {stack.stack_name: stack.template for stack in stacks})


@pytest.fixture(scope="module")
def stages(app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[bool, Stage]:
    return {parked: built(tmp_path_factory.mktemp("cdk.out"), parked=parked) for parked in (False, True)}


@pytest.fixture(scope="module")
def unparked(stages: dict[bool, Stage]) -> Stage:
    return stages[False]


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r for name, r in template["Resources"].items() if r["Type"] == kind}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def test_one_function_on_arm64_one_run_at_a_time_under_its_logical_id(unparked: Stage) -> None:
    hosts = unparked.templates[HOSTS]
    sweepers = {
        name: f["Properties"]
        for name, f in of_type(hosts, "AWS::Lambda::Function").items()
        if f["Properties"]["Handler"].startswith("rhi_hosts.sweeper.")
    }
    assert list(sweepers) == [FUNCTION_LOGICAL_ID] == [unparked.logical_id(unparked.stage.hosts.sweeper.function)]
    function = sweepers[FUNCTION_LOGICAL_ID]
    assert function["Handler"] == "rhi_hosts.sweeper.handler"
    assert function["Architectures"] == ["arm64"]
    assert function["ReservedConcurrentExecutions"] == 1
    assert function["Timeout"] < 60
    log_group = function["LoggingConfig"]["LogGroup"]["Ref"]
    assert hosts["Resources"][log_group]["Properties"]["LogGroupName"] == "/rhi/hosts/sweeper"
    (invoke,) = [
        r["Properties"]
        for r in of_type(hosts, "AWS::Lambda::EventInvokeConfig").values()
        if r["Properties"]["FunctionName"] == {"Ref": FUNCTION_LOGICAL_ID}
    ]
    assert (invoke["MaximumRetryAttempts"], invoke["MaximumEventAgeInSeconds"]) == (0, 60)


def test_one_rule_invokes_it_every_minute_with_no_retry(unparked: Stage) -> None:
    rules = [
        (rule["Properties"], target)
        for rule in of_type(unparked.templates[HOSTS], "AWS::Events::Rule").values()
        for target in rule["Properties"].get("Targets", [])
        if target["Arn"] == {"Fn::GetAtt": [FUNCTION_LOGICAL_ID, "Arn"]}
    ]
    ((rule, target),) = rules
    assert rule["ScheduleExpression"] == "rate(1 minute)"
    assert target["RetryPolicy"]["MaximumRetryAttempts"] == 0


def test_the_environment_is_the_seven_variables_the_sweeper_reads(unparked: Stage) -> None:
    hosts_stack, access = unparked.stage.hosts, unparked.stage.access
    variables = unparked.templates[HOSTS]["Resources"][FUNCTION_LOGICAL_ID]["Properties"]["Environment"]["Variables"]
    assert set(variables) == VARIABLES and len(variables) == 7
    # The settings are a literal string, which reads back to the configuration's.
    assert isinstance(variables["RHI_HOSTS_SETTINGS"], str)
    configured = config.load({"RHI_CONFIG": "example"}).hosts
    assert parse_host_settings(json.loads(variables["RHI_HOSTS_SETTINGS"])) == configured
    # One security group for each seat, by its number.
    seats = json.loads(unparked.text(variables["RHI_HOST_SEATS"]))
    assert seats == {
        str(number): f"<{HOSTS}/{unparked.logical_id(group)}.GroupId>"
        for number, group in hosts_stack.seats.by_number.items()
    }
    assert sorted(map(int, seats)) == list(range(1, configured.seats + 1))
    workspace = unparked.logical_id(unparked.stage.observability.prometheus.workspace)
    assert {name: unparked.text(variables[name]) for name in VARIABLES - {"RHI_HOST_SEATS", "RHI_HOSTS_SETTINGS"}} == {
        "RHI_HOSTS_TABLE": f"<{HOSTS}/{unparked.logical_id(hosts_stack.tables.hosts)}>",
        "RHI_KEYS_TABLE": f"<Rhi-Access/{unparked.logical_id(access.tables.keys)}>",
        "RHI_HOST_ISSUER_FUNCTION": f"<{HOSTS}/{unparked.logical_id(hosts_stack.issuer.function)}>",
        "RHI_REMOTE_WRITE_URL": f"<Rhi-Observability/{workspace}.PrometheusEndpoint>api/v1/remote_write",
        # The hosts stack's own ID, by which the cleanup of the image reads the stack's status.
        "RHI_HOSTS_STACK": "<stack ID>",
    }


def test_the_role_holds_section_8_4_s_row_and_nothing_else(unparked: Stage) -> None:
    hosts = unparked.templates[HOSTS]
    sweeper, access = unparked.stage.hosts.sweeper, unparked.stage.access
    role_id = unparked.logical_id(sweeper.role)
    role = hosts["Resources"][role_id]["Properties"]
    (trust,) = role["AssumeRolePolicyDocument"]["Statement"]
    assert (trust["Effect"], trust["Action"], trust["Principal"]) == (
        "Allow",
        "sts:AssumeRole",
        {"Service": "lambda.amazonaws.com"},
    )
    assert not {"ManagedPolicyArns", "Policies"} & role.keys()
    (policy,) = [
        p["Properties"]
        for p in of_type(hosts, "AWS::IAM::Policy").values()
        if {"Ref": role_id} in p["Properties"]["Roles"]
    ]
    assert policy["Roles"] == [{"Ref": role_id}]
    statements = policy["PolicyDocument"]["Statement"]
    assert all(s["Effect"] == "Allow" and not {"NotAction", "NotResource"} & s.keys() for s in statements)

    granted: dict[str, set[str]] = {}
    for statement in statements:
        for resource in as_list(statement["Resource"]):
            granted.setdefault(unparked.text(resource), set()).update(as_list(statement["Action"]))
    instances = HERE.format(service="ec2") + ":instance/*"
    keys = HERE.format(service="dynamodb") + f":table/<Rhi-Access/{unparked.logical_id(access.tables.keys)}>"
    workspace = unparked.logical_id(unparked.stage.observability.prometheus.workspace)
    issuer = f"<{HOSTS}/{unparked.logical_id(unparked.stage.hosts.issuer.function)}.Arn>"
    images, snapshots = "arn:P:ec2:R::image/*", "arn:P:ec2:R::snapshot/*"
    assert granted == {
        instances: {"ec2:TerminateInstances"},
        "*": {
            "ec2:DescribeInstances",
            "ec2:DescribeNetworkInterfaces",
            "cloudwatch:PutMetricData",
            "ec2:DescribeLaunchTemplateVersions",
            "ec2:DescribeImages",
        },
        f"<{HOSTS}/{unparked.logical_id(unparked.stage.hosts.tables.hosts)}.Arn>": READS | WRITES,
        keys: READS,
        issuer: {"lambda:InvokeFunction"},
        f"<{HOSTS}/{unparked.logical_id(sweeper.log_group)}.Arn>": {"logs:CreateLogStream", "logs:PutLogEvents"},
        HERE.format(service="aps") + f":workspace/<Rhi-Observability/{workspace}.WorkspaceId>": {"aps:RemoteWrite"},
        # The cleanup of the hosts' image: the hosts stack alone, the images and their snapshots.
        "<stack ID>": {"cloudformation:DescribeStacks"},
        images: {"ec2:DeregisterImage"},
        snapshots: {"ec2:DeleteSnapshot"},
    }
    # Terminating requires the tag rhi-host, publishing the namespace rhi/hosts, deregistering an
    # image the tag Ec2ImageBuilderArn naming the hosts' recipe, deleting a snapshot Image Builder's
    # tag, the two descriptions of the cleanup a request in the stack's region, and no other
    # statement has a condition.
    (terminate,) = [s for s in statements if "ec2:TerminateInstances" in as_list(s["Action"])]
    assert terminate["Condition"] == {"Null": {"aws:ResourceTag/rhi-host": "false"}}
    (publish,) = [s for s in statements if "cloudwatch:PutMetricData" in as_list(s["Action"])]
    assert as_list(publish["Action"]) == ["cloudwatch:PutMetricData"]
    assert publish["Condition"] == {"StringEquals": {"cloudwatch:namespace": "rhi/hosts"}}
    (deregister,) = [s for s in statements if "ec2:DeregisterImage" in as_list(s["Action"])]
    assert as_list(deregister["Action"]) == ["ec2:DeregisterImage"]
    assert [unparked.text(r) for r in as_list(deregister["Resource"])] == [images]
    ((operator, condition),) = deregister["Condition"].items()
    ((key, value),) = condition.items()
    assert (operator, key, unparked.text(value)) == (
        "StringLike",
        "aws:ResourceTag/Ec2ImageBuilderArn",
        HERE.format(service="imagebuilder") + ":image/rhi-hosts-image*",
    )
    (delete,) = [s for s in statements if "ec2:DeleteSnapshot" in as_list(s["Action"])]
    assert as_list(delete["Action"]) == ["ec2:DeleteSnapshot"]
    assert [unparked.text(r) for r in as_list(delete["Resource"])] == [snapshots]
    assert delete["Condition"] == {"StringEquals": {"aws:ResourceTag/CreatedBy": "EC2 Image Builder"}}
    (describe,) = [s for s in statements if "ec2:DescribeImages" in as_list(s["Action"])]
    assert sorted(as_list(describe["Action"])) == ["ec2:DescribeImages", "ec2:DescribeLaunchTemplateVersions"]
    assert describe["Condition"] == {"StringEquals": {"aws:RequestedRegion": {"Ref": "AWS::Region"}}}
    (stack_read,) = [s for s in statements if "cloudformation:DescribeStacks" in as_list(s["Action"])]
    assert [unparked.text(r) for r in as_list(stack_read["Resource"])] == ["<stack ID>"]
    assert as_list(stack_read["Action"]) == ["cloudformation:DescribeStacks"] and "Condition" not in stack_read
    conditioned = (terminate, publish, deregister, delete, describe)
    assert [s for s in statements if "Condition" in s and s not in conditioned] == []
    actions = set().union(*granted.values())
    assert {a for a in actions if a.startswith("ec2:")} == {
        "ec2:TerminateInstances",
        "ec2:DescribeInstances",
        "ec2:DescribeNetworkInterfaces",
        "ec2:DescribeLaunchTemplateVersions",
        "ec2:DescribeImages",
        "ec2:DeregisterImage",
        "ec2:DeleteSnapshot",
    }
    assert {a for a in actions if a.startswith("cloudformation:")} == {"cloudformation:DescribeStacks"}
    assert not {"ec2:RunInstances", "ssm:SendCommand", "ssm:StartSession"} & actions
    assert not WRITES & granted[keys]
    (invoke,) = [s for s in statements if "lambda:InvokeFunction" in as_list(s["Action"])]
    assert [unparked.text(r) for r in as_list(invoke["Resource"])] == [issuer]


def test_no_route_names_the_function_and_only_its_schedule_may_invoke_it(unparked: Stage) -> None:
    hosts = unparked.templates[HOSTS]
    assert "Outputs" not in hosts
    named = [
        r["Type"]
        for r in hosts["Resources"].values()
        if r["Type"].startswith("AWS::ElasticLoadBalancingV2::") or r["Type"] == "AWS::Lambda::Url"
        if FUNCTION_LOGICAL_ID in json.dumps(r)
    ]
    assert named == []
    (rule,) = [name for name, r in of_type(hosts, "AWS::Events::Rule").items() if FUNCTION_LOGICAL_ID in json.dumps(r)]
    permissions = [
        p["Properties"]
        for p in of_type(hosts, "AWS::Lambda::Permission").values()
        if FUNCTION_LOGICAL_ID in json.dumps(p)
    ]
    assert permissions == [
        {
            "Action": "lambda:InvokeFunction",
            "FunctionName": {"Fn::GetAtt": [FUNCTION_LOGICAL_ID, "Arn"]},
            "Principal": "events.amazonaws.com",
            "SourceArn": {"Fn::GetAtt": [rule, "Arn"]},
        }
    ]


def test_parked_keeps_the_log_group_alone(stages: dict[bool, Stage]) -> None:
    unparked, parked = stages[False], stages[True]
    sweeper = unparked.stage.hosts.sweeper
    log_group, role, schedule = (unparked.logical_id(c) for c in (sweeper.log_group, sweeper.role, sweeper.schedule))
    assert parked.stage.hosts.sweeper is None
    held = parked.templates[HOSTS]["Resources"]
    assert held[log_group] == unparked.templates[HOSTS]["Resources"][log_group]
    assert not {FUNCTION_LOGICAL_ID, role, schedule} & held.keys()
