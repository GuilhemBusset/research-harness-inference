"""The hosts API of the hosts stack (`rhi.hosts.api`; agent hosts design, sections 2, 5.1, 8.3, 8.4
and 8.5): one function of the hosts' package on arm64, its concurrency the hosts' setting, its
environment; its role, which holds section 8.4's row, the route `connect`'s grants among it, and
nothing else; its route on the public HTTPS listener, read through the network stack's output, with the listener on
and none with it off; and, parked, its log group alone.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import fnmatch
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
NETWORK = "Rhi-Network"
EXAMPLE = config.load({"RHI_CONFIG": "example"})
PSEUDO = {"AWS::Partition": "P", "AWS::Region": "R", "AWS::AccountId": "A"}
HERE = "arn:P:{service}:R:A"
VARIABLES = {
    "RHI_HOSTS_TABLE",
    "RHI_KEYS_TABLE",
    "RHI_COURSE_END",
    "RHI_HOST_LAUNCH_TEMPLATE",
    "RHI_HOST_SEATS",
    "RHI_HOST_SUBNETS",
    "RHI_HOST_ISSUER_FUNCTION",
    "RHI_SWEEPER_FUNCTION",
    "RHI_HOSTS_SETTINGS",
    "RHI_REMOTE_WRITE_URL",
}
READS = {"dynamodb:BatchGetItem", "dynamodb:ConditionCheckItem", "dynamodb:GetItem", "dynamodb:Query", "dynamodb:Scan"}
WRITES = {"dynamodb:BatchWriteItem", "dynamodb:DeleteItem", "dynamodb:PutItem", "dynamodb:UpdateItem"}
TAG_KEYS = ["rhi-host", "rhi-seat"]
# Section 8.4's "May not" of the hosts API, and the session calls beside the connection's.
MAY_NOT = (
    "ec2:TerminateInstances",
    "ec2:StopInstances",
    "ec2:StartInstances",
    "ec2:ModifyInstanceAttribute",
    "ec2:DeleteTags",
    "ec2:AuthorizeSecurityGroupIngress",
    "ssm:SendCommand",
    "ssm:ResumeSession",
    "ssm:TerminateSession",
)
TABLE_WRITES = (*WRITES, "dynamodb:PartiQLInsert", "dynamodb:PartiQLUpdate", "dynamodb:PartiQLDelete")
ELB = "AWS::ElasticLoadBalancingV2::"


@dataclasses.dataclass(frozen=True)
class Stage:
    """The app's stage: its construct, and each stack's template by the stack's name."""

    stage: Any
    templates: dict[str, dict[str, Any]]

    def logical_id(self, construct: Any) -> str:
        import aws_cdk as cdk

        stack = cdk.Stack.of(construct)
        return stack.resolve(stack.get_logical_id(construct.node.default_child or construct))

    def text(self, value: Any, stack: str = HOSTS) -> str:
        """A value as deployment reads it: a resource as `<stack/logical ID>`, with the attribute read,
        a zone the template selects as `<zone n>`, and a read of another stack's output as that
        output's value in its own stack."""
        if isinstance(value, str):
            return value
        ((function, argument),) = value.items()
        if function == "Ref":
            return PSEUDO.get(argument, f"<{stack}/{argument}>")
        if function == "Fn::GetAtt":
            return f"<{stack}/{'.'.join(argument)}>"
        if function == "Fn::GetStackOutput":
            assert argument.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}, argument
            output = self.templates[argument["StackName"]]["Outputs"][argument["OutputName"]]
            return self.text(output["Value"], argument["StackName"])
        if function == "Fn::Select":
            assert argument[1] == {"Fn::GetAZs": ""}, argument
            return f"<zone {argument[0]}>"
        assert function == "Fn::Join", function
        return argument[0].join(self.text(part, stack) for part in argument[1])

    @property
    def hosts(self) -> dict[str, Any]:
        return self.templates[HOSTS]

    def function(self) -> dict[str, Any]:
        return self.hosts["Resources"][self.logical_id(self.stage.hosts.api.function)]["Properties"]

    def statements(self) -> list[dict[str, Any]]:
        """The statements of the API's role: those of the one policy attached to it."""
        role_id = self.logical_id(self.stage.hosts.api.role)
        (policy,) = [
            p["Properties"]
            for p in of_type(self.hosts, "AWS::IAM::Policy").values()
            if {"Ref": role_id} in p["Properties"]["Roles"]
        ]
        assert policy["Roles"] == [{"Ref": role_id}]
        return policy["PolicyDocument"]["Statement"]


def built(outdir: Path, configuration: config.Config) -> Stage:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(outdir), context=context, analytics_reporting=False)
    stage = EndpointStage(app, "Rhi", config=configuration)
    stacks = app.synth().get_nested_assembly(stage.artifact_id).stacks
    return Stage(stage, {stack.stack_name: stack.template for stack in stacks})


CONFIGURATIONS = {
    "example": EXAMPLE,
    "parked": dataclasses.replace(EXAMPLE, parked=True),
    "no listener": dataclasses.replace(EXAMPLE, https_listener=False),
    "concurrency 7": dataclasses.replace(
        EXAMPLE, hosts=dataclasses.replace(EXAMPLE.hosts, api_reserved_concurrency=7)
    ),
}


@pytest.fixture(scope="module")
def stages(app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Stage]:
    assert EXAMPLE.https_listener is True
    return {name: built(tmp_path_factory.mktemp("cdk.out"), c) for name, c in CONFIGURATIONS.items()}


@pytest.fixture(scope="module")
def example(stages: dict[str, Stage]) -> Stage:
    return stages["example"]


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r for name, r in template["Resources"].items() if r["Type"] == kind}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def private_subnets(stage: Stage) -> list[str]:
    """The VPC's private subnets, by logical ID, in the order of the VPC's zones."""
    network = stage.templates[NETWORK]
    by_zone = {
        stage.text(subnet["Properties"]["AvailabilityZone"], NETWORK): name
        for name, subnet in of_type(network, "AWS::EC2::Subnet").items()
        if {"Key": "aws-cdk:subnet-name", "Value": "Private"} in subnet["Properties"]["Tags"]
    }
    zones = [stage.text(stage.stage.network.resolve(zone), NETWORK) for zone in stage.stage.network.availability_zones]
    assert sorted(by_zone) == sorted(zones)
    return [by_zone[zone] for zone in zones]


def matches(action: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)


def test_one_function_on_arm64_with_the_hosts_concurrency_and_its_log_group(stages: dict[str, Stage]) -> None:
    from rhi.hosts import api
    from rhi.network.edge import IDLE_TIMEOUT_SECONDS

    example = stages["example"]
    hosts = example.hosts
    functions = {
        name: f["Properties"]
        for name, f in of_type(hosts, "AWS::Lambda::Function").items()
        if f["Properties"]["Handler"].startswith("rhi_hosts.handler.")
    }
    assert list(functions) == [example.logical_id(example.stage.hosts.api.function)]
    function = example.function()
    assert function["Handler"] == "rhi_hosts.handler.handler"
    assert function["Architectures"] == ["arm64"]
    assert function["ReservedConcurrentExecutions"] == EXAMPLE.hosts.api_reserved_concurrency == 10
    assert stages["concurrency 7"].function()["ReservedConcurrentExecutions"] == 7
    # Longer than a throttled launch is repeated, shorter than the load balancer waits.
    assert function["Timeout"] == api.TIMEOUT.to_seconds()
    assert EXAMPLE.hosts.throttled_retry_seconds < function["Timeout"] < IDLE_TIMEOUT_SECONDS
    log_group = function["LoggingConfig"]["LogGroup"]["Ref"]
    assert hosts["Resources"][log_group]["Properties"]["LogGroupName"] == "/rhi/hosts/api"


def test_the_environment_is_the_ten_variables_the_handler_reads(example: Stage) -> None:
    hosts_stack, access = example.stage.hosts, example.stage.access
    variables = example.function()["Environment"]["Variables"]
    assert set(variables) == VARIABLES
    # The seats and the settings are the sweeper's very texts; the settings, a literal string, read
    # back to the configuration's.
    sweeper = example.hosts["Resources"][example.logical_id(hosts_stack.sweeper.function)]["Properties"]
    for name in ("RHI_HOSTS_SETTINGS", "RHI_HOST_SEATS"):
        assert variables[name] == sweeper["Environment"]["Variables"][name], name
    assert isinstance(variables["RHI_HOSTS_SETTINGS"], str)
    assert parse_host_settings(json.loads(variables["RHI_HOSTS_SETTINGS"])) == EXAMPLE.hosts
    # A pair for every zone of the VPC, in its order, each with that zone's private subnet.
    subnets = json.loads(example.text(variables["RHI_HOST_SUBNETS"]))
    zones = [example.text(example.stage.network.resolve(z), NETWORK) for z in example.stage.network.availability_zones]
    assert len(zones) == len(EXAMPLE.zones or ())
    assert subnets == [[zone, f"<{NETWORK}/{subnet}>"] for zone, subnet in zip(zones, private_subnets(example), strict=True)]
    workspace = example.logical_id(example.stage.observability.prometheus.workspace)
    others = VARIABLES - {"RHI_HOST_SEATS", "RHI_HOSTS_SETTINGS", "RHI_HOST_SUBNETS"}
    assert {name: example.text(variables[name]) for name in others} == {
        "RHI_HOSTS_TABLE": f"<{HOSTS}/{example.logical_id(hosts_stack.tables.hosts)}>",
        "RHI_KEYS_TABLE": f"<Rhi-Access/{example.logical_id(access.tables.keys)}>",
        "RHI_COURSE_END": EXAMPLE.course_end.isoformat(),
        "RHI_HOST_LAUNCH_TEMPLATE": f"<{HOSTS}/{example.logical_id(hosts_stack.launch_template.launch_template)}>",
        "RHI_HOST_ISSUER_FUNCTION": f"<{HOSTS}/{example.logical_id(hosts_stack.issuer.function)}>",
        "RHI_SWEEPER_FUNCTION": f"<{HOSTS}/{example.logical_id(hosts_stack.sweeper.function)}>",
        "RHI_REMOTE_WRITE_URL": f"<Rhi-Observability/{workspace}.PrometheusEndpoint>api/v1/remote_write",
    }


def test_the_role_holds_section_8_4_s_row(example: Stage) -> None:
    hosts_stack = example.stage.hosts
    role = example.hosts["Resources"][example.logical_id(hosts_stack.api.role)]["Properties"]
    (trust,) = role["AssumeRolePolicyDocument"]["Statement"]
    assert (trust["Effect"], trust["Action"], trust["Principal"]) == (
        "Allow",
        "sts:AssumeRole",
        {"Service": "lambda.amazonaws.com"},
    )
    assert not {"ManagedPolicyArns", "Policies"} & role.keys()
    statements = example.statements()
    assert all(s["Effect"] == "Allow" and not {"NotAction", "NotResource"} & s.keys() for s in statements)

    granted: dict[str, set[str]] = {}
    for statement in statements:
        for resource in as_list(statement["Resource"]):
            granted.setdefault(example.text(resource), set()).update(as_list(statement["Action"]))
    ec2 = HERE.format(service="ec2")
    template = f"{ec2}:launch-template/<{HOSTS}/{example.logical_id(hosts_stack.launch_template.launch_template)}>"
    keys = HERE.format(service="dynamodb") + f":table/<Rhi-Access/{example.logical_id(example.stage.access.tables.keys)}>"
    workspace = example.logical_id(example.stage.observability.prometheus.workspace)
    run = {"ec2:RunInstances"}
    ssm = HERE.format(service="ssm")
    assert granted == {
        template: run,
        f"{ec2}:instance/*": run | {"ec2:CreateTags", "ec2-instance-connect:SendSSHPublicKey", "ssm:StartSession"},
        f"{ssm}:document/rhi-host-ssh": {"ssm:StartSession"},
        f"{ssm}:session/*": {"ssmmessages:OpenDataChannel"},
        f"{ec2}:volume/*": run,
        f"{ec2}:network-interface/*": run,
        **{f"{ec2}:subnet/<{NETWORK}/{subnet}>": run for subnet in private_subnets(example)},
        f"{ec2}:security-group/*": run,
        "arn:P:ec2:R::image/*": run,
        f"<{HOSTS}/{example.logical_id(hosts_stack.host_role.role)}.Arn>": {"iam:PassRole"},
        f"<{HOSTS}/{example.logical_id(hosts_stack.tables.hosts)}.Arn>": READS | WRITES,
        keys: READS,
        f"<{HOSTS}/{example.logical_id(hosts_stack.issuer.function)}.Arn>": {"lambda:InvokeFunction"},
        f"<{HOSTS}/{example.logical_id(hosts_stack.sweeper.function)}.Arn>": {"lambda:InvokeFunction"},
        f"<{HOSTS}/{example.logical_id(hosts_stack.api.log_group)}.Arn>": {"logs:CreateLogStream", "logs:PutLogEvents"},
        HERE.format(service="aps") + f":workspace/<Rhi-Observability/{workspace}.WorkspaceId>": {"aps:RemoteWrite"},
    }


def test_the_launch_is_the_hosts_launch_only(example: Stage) -> None:
    hosts_stack = example.stage.hosts
    ec2 = HERE.format(service="ec2")
    template_id = example.logical_id(hosts_stack.launch_template.launch_template)
    template = f"{ec2}:launch-template/<{HOSTS}/{template_id}>"
    assert example.hosts["Resources"][template_id]["Properties"]["LaunchTemplateName"] == "rhi-host"
    statements = example.statements()

    def resources(statement: dict[str, Any]) -> list[str]:
        return [example.text(r) for r in as_list(statement["Resource"])]

    def conditions(statement: dict[str, Any]) -> dict[str, Any]:
        return {
            operator: {key: example.text(v) if isinstance(v, dict) else v for key, v in block.items()}
            for operator, block in statement.get("Condition", {}).items()
        }

    launches = [s for s in statements if as_list(s["Action"]) == ["ec2:RunInstances"]]
    assert [s for s in statements if "ec2:RunInstances" in as_list(s["Action"]) and s not in launches] == []
    # The template rhi-host by reference, and no other template.
    named = [r for s in launches for r in resources(s) if ":launch-template/" in r]
    assert named == [template]
    (of_the_template,) = [s for s in launches if resources(s) == [template]]
    assert "Condition" not in of_the_template
    # Every other resource of the call only in a call that names that template.
    by_resource: dict[str, dict[str, Any]] = {}
    for statement in launches:
        if statement is of_the_template:
            continue
        found = conditions(statement)
        assert found.pop("ArnEquals") == {"ec2:LaunchTemplate": template}
        for resource in resources(statement):
            by_resource[resource] = found
    subnets = {f"{ec2}:subnet/<{NETWORK}/{subnet}>" for subnet in private_subnets(example)}
    assert {r for r in by_resource if ":subnet/" in r} == subnets
    # Instances: the four types, both tags in the request and no other key.
    instances = by_resource[f"{ec2}:instance/*"]
    types = instances["StringEquals"]["ec2:InstanceType"]
    assert sorted(types) == sorted(set(EXAMPLE.hosts.instance_types())) and len(types) == 4
    assert instances == {
        "StringEquals": {"ec2:InstanceType": types},
        "Null": {f"aws:RequestTag/{key}": "false" for key in TAG_KEYS},
        "ForAllValues:StringEquals": {"aws:TagKeys": TAG_KEYS},
    }
    assert by_resource[f"{ec2}:volume/*"] == by_resource[f"{ec2}:network-interface/*"] == {}
    assert all(by_resource[subnet] == {} for subnet in subnets)
    assert by_resource[f"{ec2}:security-group/*"] == {"Null": {"aws:ResourceTag/rhi-seat": "false"}}
    assert by_resource["arn:P:ec2:R::image/*"] == {"Bool": {"ec2:IsLaunchTemplateResource": "true"}}
    assert len(by_resource) == 5 + len(subnets)

    # Tags on instances only within a launch, the two keys alone.
    (tags,) = [s for s in statements if "ec2:CreateTags" in as_list(s["Action"])]
    assert (as_list(tags["Action"]), resources(tags)) == (["ec2:CreateTags"], [f"{ec2}:instance/*"])
    assert conditions(tags) == {
        "StringEquals": {"ec2:CreateAction": "RunInstances"},
        "ForAllValues:StringEquals": {"aws:TagKeys": TAG_KEYS},
    }
    # The hosts' instance role alone, passed to EC2 alone.
    (passes,) = [s for s in statements if "iam:PassRole" in as_list(s["Action"])]
    instance_role = example.logical_id(hosts_stack.host_role.role)
    assert resources(passes) == [f"<{HOSTS}/{instance_role}.Arn>"]
    assert conditions(passes) == {"StringEquals": {"iam:PassedToService": "ec2.amazonaws.com"}}
    tags_of_the_role = example.hosts["Resources"][instance_role]["Properties"]["Tags"]
    assert {"Key": "rhi-instance-role", "Value": "hosts"} in tags_of_the_role


def test_the_role_connects_only_as_section_8_4_grants(example: Stage) -> None:
    from rhi.hosts.connect import DOCUMENT_NAME

    instances = HERE.format(service="ec2") + ":instance/*"
    document = HERE.format(service="ssm") + f":document/{DOCUMENT_NAME}"
    connecting = ["ec2-instance-connect:*", "ssm:*session*", "ssmmessages:*"]
    found = sorted(
        (
            as_list(s["Action"]),
            [example.text(r) for r in as_list(s["Resource"])],
            s.get("Condition", {}),
        )
        for s in example.statements()
        if any(matches(action, connecting) for action in as_list(s["Action"]))
    )
    # One action each, one resource each: the instances and the stack's document of a session start
    # are two statements, and no other document is named.
    assert DOCUMENT_NAME == "rhi-host-ssh"
    assert found == [
        (
            ["ec2-instance-connect:SendSSHPublicKey"],
            [instances],
            {"Null": {"aws:ResourceTag/rhi-host": "false"}, "StringEquals": {"ec2:osuser": "ubuntu"}},
        ),
        (["ssm:StartSession"], [instances], {"Null": {"ssm:resourceTag/rhi-host": "false"}}),
        (["ssm:StartSession"], [document], {}),
        (
            ["ssmmessages:OpenDataChannel"],
            [HERE.format(service="ssm") + ":session/*"],
            {"StringEquals": {"ssm:resourceTag/aws:ssmmessages:session-id": "${aws:userid}"}},
        ),
    ]


def test_the_api_holds_nothing_it_may_not(example: Stage) -> None:
    statements = example.statements()
    assert all(not {"NotAction", "NotResource"} & s.keys() for s in statements)
    patterns = [a for s in statements for a in as_list(s["Action"])]
    assert [action for action in MAY_NOT if matches(action, patterns)] == []
    keys = HERE.format(service="dynamodb") + ":table/"
    keys += f"<Rhi-Access/{example.logical_id(example.stage.access.tables.keys)}>"
    on_keys = [
        a for s in statements for a in as_list(s["Action"]) if keys in [example.text(r) for r in as_list(s["Resource"])]
    ]
    assert on_keys and [action for action in TABLE_WRITES if matches(action, on_keys)] == []
    invoked = {
        example.text(r)
        for s in statements
        if matches("lambda:InvokeFunction", as_list(s["Action"]))
        for r in as_list(s["Resource"])
    }
    hosts_stack = example.stage.hosts
    assert invoked == {
        f"<{HOSTS}/{example.logical_id(hosts_stack.issuer.function)}.Arn>",
        f"<{HOSTS}/{example.logical_id(hosts_stack.sweeper.function)}.Arn>",
    }


def route(stage: Stage) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """The target groups, rules and permissions of the hosts stack that name the API's function or
    its target group, by type."""
    function = stage.logical_id(stage.stage.hosts.api.function)
    found: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for kind in (ELB + "TargetGroup", ELB + "ListenerRule", "AWS::Lambda::Permission"):
        for name, resource in of_type(stage.hosts, kind).items():
            text = json.dumps(resource)
            groups = [g for g, r in of_type(stage.hosts, ELB + "TargetGroup").items() if function in json.dumps(r)]
            if function in text or any(f'"{g}"' in text for g in groups):
                found.setdefault(kind, []).append((name, resource["Properties"]))
    return found


def test_the_route(stages: dict[str, Stage]) -> None:
    on = stages["example"]
    function = on.logical_id(on.stage.hosts.api.function)
    found = route(on)
    ((group_id, group),) = found[ELB + "TargetGroup"]
    assert (group["TargetType"], group["Targets"]) == ("lambda", [{"Id": {"Fn::GetAtt": [function, "Arn"]}}])
    # Multi-value headers on, so that the handler sees, and refuses, two Authorization headers.
    assert {"Key": "lambda.multi_value_headers.enabled", "Value": "true"} in group["TargetGroupAttributes"]
    ((_, rule),) = found[ELB + "ListenerRule"]
    assert rule["Priority"] == 40
    ((condition),) = rule["Conditions"]
    assert (condition["Field"], condition["PathPatternConfig"]["Values"]) == ("path-pattern", ["/hosts", "/hosts/*"])
    assert rule["Actions"] == [{"Type": "forward", "TargetGroupArn": {"Ref": group_id}}]
    # The listener, read through the network stack's output: its public listener on 443.
    read = rule["ListenerArn"]["Fn::GetStackOutput"]
    assert read["StackName"] == NETWORK
    network = on.templates[NETWORK]
    listener = network["Outputs"][read["OutputName"]]["Value"]["Ref"]
    assert "Export" not in network["Outputs"][read["OutputName"]]
    properties = network["Resources"][listener]["Properties"]
    assert (network["Resources"][listener]["Type"], properties["Port"]) == (ELB + "Listener", 443)
    balancer = network["Resources"][properties["LoadBalancerArn"]["Ref"]]["Properties"]
    assert balancer["Scheme"] == "internet-facing"
    ((_, permission),) = found["AWS::Lambda::Permission"]
    assert permission == {
        "Action": "lambda:InvokeFunction",
        "FunctionName": {"Fn::GetAtt": [function, "Arn"]},
        "Principal": "elasticloadbalancing.amazonaws.com",
        "SourceAccount": {"Ref": "AWS::AccountId"},
    }

    # With the listener off, the function stays, and nothing of the module routes to it. The
    # stack's other permissions, the sweeper's schedule's, are not the module's.
    off = stages["no listener"]
    assert off.stage.network.https_listener is None
    assert (off.stage.hosts.api.target_group, off.stage.hosts.api.rule) == (None, None)
    assert route(off) == {}
    assert of_type(off.hosts, ELB + "TargetGroup") == of_type(off.hosts, ELB + "ListenerRule") == {}


def test_parked_keeps_the_log_group_alone(stages: dict[str, Stage]) -> None:
    unparked, parked = stages["example"], stages["parked"]
    api = unparked.stage.hosts.api
    log_group = unparked.logical_id(api.log_group)
    gone = {
        unparked.logical_id(construct)
        for construct in (api.function, api.role, api.role.node.find_child("DefaultPolicy"), api.target_group, api.rule)
    } | {name for names in route(unparked).values() for name, _ in names}
    assert parked.stage.hosts.api is None
    held = parked.hosts["Resources"]
    assert held[log_group] == unparked.hosts["Resources"][log_group]
    assert not gone & held.keys()
    assert [r for r in held.values() if r["Type"] == "AWS::Lambda::Function" and "rhi_hosts.handler" in json.dumps(r)] == []
