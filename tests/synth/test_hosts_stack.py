"""The hosts stack (agent hosts design, sections 2, 6.5, 8.2, 8.5 and 12): the hosts table, on demand
and protected, and the configuration's `seats` seats in the network stack's VPC, each a security
group that admits only itself, both kept parked under the same logical IDs, the stack the stage
deploys last, and every read of another stack through its outputs, never its exports. Its one other security group is the group of the image's builds, which
`test_hosts_image.py` reads. Parked, the stack holds its state and nothing that acts: the table, the
seats and their rules and its log groups of a fixed name, and no type that `MAY_STAY` of
`test_parked.py` leaves out.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config
from rhi_common.tables import HOSTS as HOSTS_TABLE

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
HOSTS = "Rhi-Hosts"
NETWORK = "Rhi-Network"
OTHERS = {NETWORK, "Rhi-Access", "Rhi-Observability", "Rhi-Pools", "Rhi-Gateway", "Rhi-Guardrails"}
GROUP = "AWS::EC2::SecurityGroup"
RULE = "AWS::EC2::SecurityGroupIngress"
SEAT_TAG = "rhi-seat"
TABLE = "AWS::DynamoDB::Table"
# The seats of the example configuration.
EXAMPLE_SEATS = 48
# The logical IDs of the first two seats, as the stack that built only those two deployed them: a
# group cannot be replaced while a network interface is in it.
FIRST_SEATS = {1: "SeatsSeat153062BC0", 2: "SeatsSeat267D886B7"}


def of_type(template: Mapping[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r["Properties"] for name, r in template["Resources"].items() if r["Type"] == kind}


def template_of(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]], stack: str) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    file = stage.stack(stack).template_file  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return template_of(app, cloud_assembly, templates, "Hosts")


@pytest.fixture(scope="module")
def outputs(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The outputs of every other stack of the stage, by the stack's name."""
    return {
        f"Rhi-{stack}": template_of(app, cloud_assembly, templates, stack).get("Outputs", {})
        for stack in ("Network", "Access", "Observability", "Pools", "Gateway", "Guardrails")
    }


def functions(node: Any, name: str) -> Iterator[Any]:
    """The argument of every use of the intrinsic function `name` under `node`."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == name:
                yield value
            yield from functions(value, name)
    elif isinstance(node, list):
        for item in node:
            yield from functions(item, name)


def seats(template: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The seats of a template: its security groups that carry the tag `rhi-seat`."""
    return {
        name: group
        for name, group in of_type(template, GROUP).items()
        if any(tag["Key"] == SEAT_TAG for tag in group.get("Tags", []))
    }


def numbers(groups: Mapping[str, dict[str, Any]]) -> dict[int, str]:
    """Each seat's logical ID, by the number its tag holds."""
    return {int(tag["Value"]): name for name, g in groups.items() for tag in g["Tags"] if tag["Key"] == SEAT_TAG}


def test_the_example_s_seats_each_admit_only_themselves(hosts: dict[str, Any]) -> None:
    groups, rules = seats(hosts), of_type(hosts, RULE)
    assert sorted(numbers(groups)) == list(range(1, EXAMPLE_SEATS + 1))
    assert len(groups) == EXAMPLE_SEATS
    assert len(rules) == EXAMPLE_SEATS
    assert {number: numbers(groups)[number] for number in FIRST_SEATS} == FIRST_SEATS
    for name, group in groups.items():
        itself = {"Fn::GetAtt": [name, "GroupId"]}
        assert "SecurityGroupIngress" not in group, name
        (rule,) = [r for r in rules.values() if r["GroupId"] == itself]
        assert {k: v for k, v in rule.items() if k != "Description"} == {
            "GroupId": itself,
            "IpProtocol": "-1",
            "SourceSecurityGroupId": itself,
        }, name
        (egress,) = group["SecurityGroupEgress"]
        assert {k: v for k, v in egress.items() if k != "Description"} == {"CidrIp": "0.0.0.0/0", "IpProtocol": "-1"}
    # No other resource of EC2 but the one group of the image's builds and the one launch template
    # of a host (`test_hosts_launch_template.py`): no rule beside each seat's own, so no inbound
    # rule on that group.
    of_ec2 = {name for name, resource in hosts["Resources"].items() if resource["Type"].startswith("AWS::EC2::")}
    (build_group,) = of_type(hosts, GROUP).keys() - groups.keys()
    (launch_template,) = of_type(hosts, "AWS::EC2::LaunchTemplate")
    assert of_ec2 == groups.keys() | rules.keys() | {build_group, launch_template}


def test_the_stack_holds_one_protected_hosts_table(hosts: dict[str, Any]) -> None:
    (resource,) = [r for r in hosts["Resources"].values() if r["Type"] == TABLE]
    assert HOSTS_TABLE.sort_key is not None
    properties = resource["Properties"]
    assert properties["KeySchema"] == [
        {"AttributeName": HOSTS_TABLE.partition_key.name, "KeyType": "HASH"},
        {"AttributeName": HOSTS_TABLE.sort_key.name, "KeyType": "RANGE"},
    ]
    assert sorted(properties["AttributeDefinitions"], key=lambda a: a["AttributeName"]) == [
        {"AttributeName": "entry", "AttributeType": "S"},
        {"AttributeName": "partition", "AttributeType": "S"},
    ]
    assert "GlobalSecondaryIndexes" not in properties
    assert properties["TimeToLiveSpecification"] == {"AttributeName": "expires_at", "Enabled": True}
    assert properties["BillingMode"] == "PAY_PER_REQUEST"
    assert properties["PointInTimeRecoverySpecification"] == {"PointInTimeRecoveryEnabled": True}
    assert properties["DeletionProtectionEnabled"] is True
    assert (resource["DeletionPolicy"], resource["UpdateReplacePolicy"]) == ("Retain", "Retain")


def test_the_stack_reads_the_vpc_id_and_the_builds_subnet_through_the_network_stack_s_outputs(
    app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]], hosts: dict[str, Any], outputs: Any
) -> None:
    network = template_of(app, cloud_assembly, templates, "Network")
    (vpc,) = of_type(network, "AWS::EC2::VPC")
    reads = list(functions(hosts, "Fn::GetStackOutput"))
    # Every read of another stack is of an output that stack declares, in the deploying region and
    # with the deploying credentials, and none is an import: the stack holds no export in use.
    assert reads
    for read in reads:
        assert read.keys() <= {"StackName", "OutputName", "Region"}, read
        assert read.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}, read
        assert read["OutputName"] in outputs[read["StackName"]], read
    assert list(functions(hosts, "Fn::ImportValue")) == []
    vpc_reads = {name: group["VpcId"]["Fn::GetStackOutput"] for name, group in of_type(hosts, GROUP).items()}
    for name, vpc_read in vpc_reads.items():
        assert vpc_read["StackName"] == NETWORK, name
        assert outputs[NETWORK][vpc_read["OutputName"]]["Value"] == {"Ref": vpc}, name
    # Beside the VPC's ID, the one subnet the image's infrastructure configuration names
    # (`test_hosts_image.py`), the private subnets the hosts API launches in and the HTTPS listener
    # its rule is on (`test_hosts_api.py`): nothing else of the network stack.
    (configuration,) = of_type(hosts, "AWS::ImageBuilder::InfrastructureConfiguration").values()
    subnet = configuration["SubnetId"]["Fn::GetStackOutput"]
    assert subnet["StackName"] == NETWORK
    private = {
        name
        for name, properties in of_type(network, "AWS::EC2::Subnet").items()
        if {"Key": "aws-cdk:subnet-name", "Value": "Private"} in properties["Tags"]
    }
    (listener,) = [name for name, p in of_type(network, "AWS::ElasticLoadBalancingV2::Listener").items() if p["Port"] == 443]
    assert outputs[NETWORK][subnet["OutputName"]]["Value"]["Ref"] in private
    of_network = {outputs[NETWORK][r["OutputName"]]["Value"]["Ref"] for r in reads if r["StackName"] == NETWORK}
    assert of_network == {vpc, listener} | private
    # The one parameter is the CDK's, the version of the bootstrap: no value is passed in.
    assert set(hosts.get("Parameters", {})) == {"BootstrapVersion"}
    assert "Outputs" not in hosts


def test_the_pipeline_deploys_the_stack_last(templates: dict[str, dict[str, Any]]) -> None:
    (pipeline,) = of_type(templates["RhiPipeline.template.json"], "AWS::CodePipeline::Pipeline").values()
    (stage,) = [s for s in pipeline["Stages"] if s["Name"] == "Rhi"]
    orders: dict[str, list[int]] = {}
    for action in stage["Actions"]:
        if action["ActionTypeId"]["Provider"] == "CloudFormation":
            orders.setdefault(action["Configuration"]["StackName"], []).append(action["RunOrder"])
    assert orders.keys() == OTHERS | {HOSTS}
    assert min(orders[HOSTS]) > max(order for stack in OTHERS for order in orders[stack])


@pytest.mark.parametrize("seat_count", [None, 3], ids=["example", "three-seats"])
@pytest.mark.parametrize("parked", [False, True], ids=["unparked", "parked"])
def test_the_stack_depends_on_every_other_stack_with_the_same_table_and_seats(
    app_module: ModuleType, tmp_path: Path, hosts: dict[str, Any], parked: bool, seat_count: int | None
) -> None:
    """Parked or not, with the example's seats or with 3, the table and every seat the stack builds
    are the example's unparked ones, under the same logical IDs; each seat's group is given by its
    number."""
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    example = config.load({"RHI_CONFIG": "example"})
    assert example.hosts.seats == EXAMPLE_SEATS
    hosts_settings = example.hosts if seat_count is None else dataclasses.replace(example.hosts, seats=seat_count)
    configuration = dataclasses.replace(example, parked=parked, hosts=hosts_settings)
    stage = EndpointStage(app, "Rhi", config=configuration)
    assert stage.hosts is stage.stack("Hosts")
    stack = stage.hosts
    groups = {number: group.node.default_child for number, group in stack.seats.by_number.items()}
    by_number = {n: stack.resolve(stack.get_logical_id(g)) for n, g in groups.items() if isinstance(g, cdk.CfnElement)}
    stacks = app.synth().get_nested_assembly(stage.artifact_id).stacks
    names = {stack.id: stack.stack_name for stack in stacks}
    (artifact,) = [stack for stack in stacks if stack.stack_name == HOSTS]
    assert {names[d.id] for d in artifact.dependencies if d.id in names} == OTHERS
    built = artifact.template
    count = hosts_settings.seats
    assert len(seats(built)) == len(of_type(built, RULE)) == count == (seat_count or EXAMPLE_SEATS)
    # Each seat and its rule as the example's, under the same logical ID: fewer seats are its first.
    assert {name: seats(hosts).get(name) for name in seats(built)} == seats(built)
    assert {name: of_type(hosts, RULE).get(name) for name in of_type(built, RULE)} == of_type(built, RULE)
    assert by_number == numbers(seats(built))
    assert sorted(by_number) == list(range(1, count + 1))
    assert {number: by_number[number] for number in FIRST_SEATS} == FIRST_SEATS
    assert {n: r for n, r in built["Resources"].items() if r["Type"] == TABLE} == {
        n: r for n, r in hosts["Resources"].items() if r["Type"] == TABLE
    }


def test_parked_the_stack_keeps_its_state_and_nothing_that_acts(
    app_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosts: dict[str, Any]
) -> None:
    """Parked, the stack holds the table, every seat and every seat's ingress rule and its log groups
    of a fixed name, each as unparked under the same logical ID, and no resource of a type
    `MAY_STAY` of `test_parked.py` leaves out: no function, schedule, alarm, launch template,
    document or image (agent hosts design, sections 8.3 and 8.5)."""
    import importlib.util
    import sys

    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    spec = importlib.util.spec_from_file_location("parked_rules", REPO / "tests" / "synth" / "test_parked.py")
    assert spec is not None and spec.loader is not None
    parked_rules = importlib.util.module_from_spec(spec)
    # Its dataclasses look their module up by name.
    monkeypatch.setitem(sys.modules, spec.name, parked_rules)
    spec.loader.exec_module(parked_rules)

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    stage = EndpointStage(app, "Rhi", config=dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True))
    (artifact,) = [s for s in app.synth().get_nested_assembly(stage.artifact_id).stacks if s.stack_name == HOSTS]
    parked = artifact.template["Resources"]

    unparked = hosts["Resources"]
    logs = {
        name
        for name, resource in unparked.items()
        if resource["Type"] == "AWS::Logs::LogGroup" and isinstance(resource["Properties"].get("LogGroupName"), str)
    }
    kept = of_type(hosts, TABLE).keys() | seats(hosts).keys() | of_type(hosts, RULE).keys() | logs
    assert len(of_type(hosts, TABLE)) == 1 and len(seats(hosts)) == len(of_type(hosts, RULE)) == EXAMPLE_SEATS
    assert logs
    assert {name: parked.get(name, {}).get("Properties") for name in kept} == {
        name: unparked[name]["Properties"] for name in kept
    }
    assert {name: parked[name]["Type"] for name in kept} == {name: unparked[name]["Type"] for name in kept}
    assert sorted({resource["Type"] for resource in parked.values()} - parked_rules.MAY_STAY) == []


def test_a_third_seat_leaves_the_first_two_under_their_logical_ids(app_module: ModuleType) -> None:
    import aws_cdk as cdk
    from aws_cdk import aws_ec2 as ec2

    from rhi.hosts.seats import Seats

    def seats(count: int) -> dict[str, dict[str, Any]]:
        stack = cdk.Stack(cdk.App(analytics_reporting=False), "Stack")
        Seats(stack, "Seats", vpc=ec2.Vpc(stack, "Vpc", max_azs=1, nat_gateways=0), count=count)
        template = cdk.assertions.Template.from_stack(stack).to_json()
        return of_type(template, GROUP) | of_type(template, RULE)

    two, three = seats(2), seats(3)
    assert len(two) == 4
    assert len(three) == 6
    assert {name: three.get(name) for name in two} == two


@pytest.mark.parametrize("parked", [False, True], ids=["unparked", "parked"])
def test_renaming_the_table_s_construct_breaks_the_stateful_record(
    app_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parked: bool
) -> None:
    """The hosts table is recorded under its logical ID: built under another construct ID, parked
    or not, the stateful invariant of `tests/policy/` finds the new table unrecorded and the
    recorded one gone."""
    import importlib.util

    import aws_cdk as cdk

    from rhi.hosts import table
    from rhi.stage import EndpointStage

    spec = importlib.util.spec_from_file_location("stateful", REPO / "tests" / "policy" / "test_stateful_resources.py")
    assert spec is not None and spec.loader is not None
    stateful = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stateful)

    built = table.protected_table
    monkeypatch.setattr(table, "protected_table", lambda scope, _, schema: built(scope, "HostEntries", schema))
    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    configuration = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=parked)
    EndpointStage(app, "Rhi", config=configuration)
    stacks = stateful.stage_stacks(app.synth())
    (renamed,) = [name for name, r in stacks[HOSTS]["Resources"].items() if r["Type"] == TABLE]
    record = stateful.read_record(stateful.RECORD)
    (recorded,) = record[HOSTS]
    assert renamed != recorded
    assert stateful.violations(stacks, record) == [
        (HOSTS, renamed, stateful.NOT_RECORDED),
        (HOSTS, recorded, stateful.NO_LONGER_HELD),
    ]
