"""The host issuer of the hosts stack (`rhi.hosts.issuer`; agent hosts design, sections 2, 5.1, 6.3,
8.4 and 8.5): one function of the issuer's package with its own handler, invoked asynchronously with
no retry, behind no route; its role, which holds section 8.4's row and nothing else; its environment;
and, parked, its log group alone. The hosts stack reads the access and observability stacks through
their outputs, unparked and parked.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import copy
import dataclasses
import fnmatch
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType


REPO = Path(__file__).resolve().parents[2]
HOSTS = "Rhi-Hosts"
# What stands for the deploying partition, region and account where a template names them.
PSEUDO = {"AWS::Partition": "P", "AWS::Region": "R", "AWS::AccountId": "A"}
HERE = "P:{service}:R:A"
# The action that invokes a function, as IAM matches it: case aside.
INVOKE = "lambda:invokefunction"
ROUTES = ("AWS::Lambda::Permission", "AWS::Lambda::Url", "AWS::ElasticLoadBalancingV2::TargetGroup")


@dataclasses.dataclass(frozen=True)
class Stage:
    """The app's stage: its construct, and each stack's template by the stack's name."""

    stage: Any
    templates: dict[str, dict[str, Any]]

    def logical_id(self, construct: Any) -> str:
        stack = construct.stack
        # A resource of CloudFormation is its own element; a construct of the CDK holds one.
        return stack.resolve(stack.get_logical_id(construct.node.default_child or construct))

    def text(self, value: Any, stack: str = HOSTS) -> str:
        """A value of the template of `stack` as deployment reads it: a resource as `<stack/logical
        ID>`, with the attribute read of it, and a read of another stack's output as what that
        output's value is in its own stack."""
        if isinstance(value, str):
            return value
        ((function, argument),) = value.items()
        if function == "Ref":
            return PSEUDO.get(argument, f"<{stack}/{argument}>")
        if function == "Fn::GetAtt":
            return f"<{stack}/{'.'.join(argument)}>"
        if function == "Fn::GetStackOutput":
            assert argument.keys() <= {"StackName", "OutputName", "Region"}
            assert argument.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}
            output = self.templates[argument["StackName"]]["Outputs"][argument["OutputName"]]
            return self.text(output["Value"], argument["StackName"])
        assert function == "Fn::Join", function
        return argument[0].join(self.text(part, stack) for part in argument[1])


def built(app_module: ModuleType, outdir: Path, *, parked: bool) -> Stage:
    """The example's stage, parked or not, synthesized into `outdir`."""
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
    return {parked: built(app_module, tmp_path_factory.mktemp("cdk.out"), parked=parked) for parked in (False, True)}


@pytest.fixture(scope="module")
def unparked(stages: dict[bool, Stage]) -> Stage:
    return stages[False]


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r for name, r in template["Resources"].items() if r["Type"] == kind}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def test_one_function_of_the_issuer_s_bundle_with_the_host_handler_on_arm64(unparked: Stage) -> None:
    from rhi import packaging
    from rhi.hosts.issuer import HANDLER
    from rhi_issuer.host_command import WAIT_SECONDS

    hosts = unparked.templates[HOSTS]
    functions = of_type(hosts, "AWS::Lambda::Function")
    (name,) = [n for n, f in functions.items() if f["Properties"]["Handler"] == "rhi_issuer.host_handler.handler"]
    assert HANDLER == "rhi_issuer.host_handler.handler"
    function = functions[name]["Properties"]
    assert function["Architectures"] == ["arm64"]
    assert function["Runtime"] == packaging.RUNTIME.name
    assert function["Timeout"] > WAIT_SECONDS
    assert "ReservedConcurrentExecutions" not in function
    # The key issuer's bundle: one asset for both functions.
    (key_issuer,) = [
        f["Properties"]
        for f in of_type(unparked.templates["Rhi-Access"], "AWS::Lambda::Function").values()
        if f["Properties"]["Handler"] == "rhi_issuer.handler.handler"
    ]
    assert function["Code"]["S3Key"] == key_issuer["Code"]["S3Key"]
    # Its log group, of its fixed name.
    log_group = function["LoggingConfig"]["LogGroup"]["Ref"]
    assert hosts["Resources"][log_group]["Properties"]["LogGroupName"] == "/rhi/hosts/issuer"
    # Asynchronous invocations: no retry, and none older than a minute.
    (invoke,) = [
        r["Properties"]
        for r in of_type(hosts, "AWS::Lambda::EventInvokeConfig").values()
        if r["Properties"]["FunctionName"] == {"Ref": name}
    ]
    assert (invoke["MaximumRetryAttempts"], invoke["MaximumEventAgeInSeconds"]) == (0, 60)


def test_the_environment_is_the_six_variables_the_handler_and_its_metrics_read(unparked: Stage) -> None:
    issuer, access = unparked.stage.hosts.issuer, unparked.stage.access
    function = unparked.templates[HOSTS]["Resources"][unparked.logical_id(issuer.function)]["Properties"]
    variables = {key: unparked.text(value) for key, value in function["Environment"]["Variables"].items()}
    workspace = unparked.logical_id(unparked.stage.observability.prometheus.workspace)
    assert variables == {
        "RHI_HOSTS_TABLE": f"<{HOSTS}/{unparked.logical_id(unparked.stage.hosts.tables.hosts)}>",
        "RHI_KEYS_TABLE": f"<Rhi-Access/{unparked.logical_id(access.tables.keys)}>",
        "RHI_ROSTER_TABLE": f"<Rhi-Access/{unparked.logical_id(access.tables.roster)}>",
        "RHI_ENROLMENT_DOCUMENT": "rhi-host-enrol",
        "RHI_COURSE_END": config.load({"RHI_CONFIG": "example"}).course_end.isoformat(),
        "RHI_REMOTE_WRITE_URL": f"<Rhi-Observability/{workspace}.PrometheusEndpoint>api/v1/remote_write",
    }


def test_the_role_holds_section_8_4_s_row_and_nothing_else(unparked: Stage) -> None:
    hosts = unparked.templates[HOSTS]
    issuer = unparked.stage.hosts.issuer
    role_id = unparked.logical_id(issuer.role)
    role = hosts["Resources"][role_id]["Properties"]
    # Trusted by Lambda alone, with no managed or inline policy.
    (trust,) = role["AssumeRolePolicyDocument"]["Statement"]
    assert (trust["Effect"], trust["Action"], trust["Principal"]) == (
        "Allow",
        "sts:AssumeRole",
        {"Service": "lambda.amazonaws.com"},
    )
    assert not {"ManagedPolicyArns", "Policies"} & role.keys()
    (policy,) = [p["Properties"] for p in of_type(hosts, "AWS::IAM::Policy").values() if {"Ref": role_id} in p["Properties"]["Roles"]]
    assert policy["Roles"] == [{"Ref": role_id}]
    statements = policy["PolicyDocument"]["Statement"]
    assert all(s["Effect"] == "Allow" and not {"NotAction", "NotResource"} & s.keys() for s in statements)

    granted: dict[str, set[str]] = {}
    for statement in statements:
        for resource in as_list(statement["Resource"]):
            granted.setdefault(unparked.text(resource), set()).update(as_list(statement["Action"]))
    access, observability = unparked.stage.access, unparked.stage.observability
    reads = {"dynamodb:BatchGetItem", "dynamodb:ConditionCheckItem", "dynamodb:GetItem", "dynamodb:Query", "dynamodb:Scan"}
    writes = {"dynamodb:BatchWriteItem", "dynamodb:DeleteItem", "dynamodb:PutItem", "dynamodb:UpdateItem"}
    table = "arn:" + HERE.format(service="dynamodb") + ":table/<Rhi-Access/{}>"
    workspace = unparked.logical_id(observability.prometheus.workspace)
    document = "arn:" + HERE.format(service="ssm") + ":document/rhi-host-enrol"
    instances = "arn:" + HERE.format(service="ec2") + ":instance/*"
    assert granted == {
        document: {"ssm:SendCommand"},
        instances: {"ssm:SendCommand"},
        "*": {"ssm:GetCommandInvocation", "ec2:DescribeInstances"},
        table.format(unparked.logical_id(access.tables.roster)): reads,
        table.format(unparked.logical_id(access.tables.keys)): reads | writes,
        f"<{HOSTS}/{unparked.logical_id(unparked.stage.hosts.tables.hosts)}.Arn>": {
            "dynamodb:GetItem",
            "dynamodb:UpdateItem",
        },
        f"<{HOSTS}/{unparked.logical_id(issuer.log_group)}.Arn>": {"logs:CreateLogStream", "logs:PutLogEvents"},
        "arn:" + HERE.format(service="aps") + f":workspace/<Rhi-Observability/{workspace}.WorkspaceId>": {
            "aps:RemoteWrite"
        },
    }
    # The two statements of ssm:SendCommand: the document alone, and the instances under the tag.
    sends = [s for s in statements if "ssm:SendCommand" in as_list(s["Action"])]
    assert sorted((unparked.text(s["Resource"]), json.dumps(s.get("Condition"))) for s in sends) == sorted(
        [(document, "null"), (instances, json.dumps({"Null": {"ssm:resourceTag/rhi-host": "false"}}))]
    )
    assert [s for s in statements if "Condition" in s and s not in sends] == []
    actions = set().union(*granted.values())
    assert {a for a in actions if a.startswith("ec2:")} == {"ec2:DescribeInstances"}
    assert "ssm:StartSession" not in actions


def invocation_grants(template: dict[str, Any]) -> list[dict[str, Any]]:
    """Each statement of an identity policy of `template` that allows an action `lambda:InvokeFunction`
    matches, as IAM matches a wildcard, case and all, or that allows every action but some."""

    def invokes(statement: dict[str, Any]) -> bool:
        if "NotAction" in statement:
            return not any(fnmatch.fnmatch(INVOKE, str(a).lower()) for a in as_list(statement["NotAction"]))
        return any(fnmatch.fnmatch(INVOKE, str(a).lower()) for a in as_list(statement.get("Action", [])))

    documents = []
    for resource in template["Resources"].values():
        properties = resource.get("Properties", {})
        if resource["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
            documents.append(properties["PolicyDocument"])
        if resource["Type"] == "AWS::IAM::Role":
            documents.extend(p["PolicyDocument"] for p in properties.get("Policies", []))
    return [s for d in documents for s in as_list(d["Statement"]) if s["Effect"] == "Allow" and invokes(s)]



def test_no_route_and_no_permission_names_the_function(unparked: Stage) -> None:
    hosts = unparked.templates[HOSTS]
    function = unparked.logical_id(unparked.stage.hosts.issuer.function)
    # The stack declares no output, so no other stack can name the function.
    assert "Outputs" not in hosts
    named = [
        name
        for name, r in hosts["Resources"].items()
        if r["Type"] in ROUTES or r["Type"].startswith("AWS::ElasticLoadBalancingV2::")
        if function in json.dumps(r)
    ]
    assert named == []
    assert of_type(hosts, "AWS::Lambda::Permission") == of_type(hosts, "AWS::Lambda::Url") == {}
    # No role of the stack is granted to invoke a function.
    assert invocation_grants(hosts) == []


def test_a_denial_of_invocation_is_no_grant_and_an_allowance_is(unparked: Stage) -> None:
    hosts = copy.deepcopy(unparked.templates[HOSTS])
    statements = hosts["Resources"][unparked.logical_id(unparked.stage.hosts.issuer.role.node.find_child("DefaultPolicy"))][
        "Properties"
    ]["PolicyDocument"]["Statement"]
    statements.append({"Effect": "Deny", "Action": "lambda:InvokeFunction", "Resource": "*"})
    assert invocation_grants(hosts) == []
    statements.append(allowed := {"Effect": "Allow", "Action": "Lambda:Invoke*", "Resource": "*"})
    assert invocation_grants(hosts) == [allowed]


def test_parked_keeps_the_log_group_alone_and_neither_stack_imports(stages: dict[bool, Stage]) -> None:
    unparked, parked = stages[False], stages[True]
    issuer = unparked.stage.hosts.issuer
    log_group, function, role = (unparked.logical_id(c) for c in (issuer.log_group, issuer.function, issuer.role))
    assert parked.stage.hosts.issuer is None
    held = parked.templates[HOSTS]["Resources"]
    assert held[log_group] == unparked.templates[HOSTS]["Resources"][log_group]
    assert function not in held
    assert role not in held
    assert [r for r in held.values() if r["Type"] == "AWS::Lambda::Function"] == []
    for stage in (unparked, parked):
        assert "Fn::ImportValue" not in json.dumps(stage.templates[HOSTS])
