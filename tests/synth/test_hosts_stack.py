"""The hosts stack (agent hosts design, sections 6.5, 8.2 and 12): two seats in the network stack's
VPC, each a security group that admits only itself, and the stack the stage deploys last. Its one
other security group is the group of the image's builds, which `test_hosts_image.py` reads.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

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
def vpc_export(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> str:
    """The name of the network stack's export whose value is its VPC's ID."""
    network = template_of(app, cloud_assembly, templates, "Network")
    (vpc,) = of_type(network, "AWS::EC2::VPC")
    (name,) = [o["Export"]["Name"] for o in network["Outputs"].values() if o["Value"] == {"Ref": vpc}]
    return name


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


def test_two_seats_each_admit_only_themselves(hosts: dict[str, Any]) -> None:
    groups, rules = seats(hosts), of_type(hosts, RULE)
    assert sorted(tag["Value"] for g in groups.values() for tag in g["Tags"] if tag["Key"] == SEAT_TAG) == ["1", "2"]
    assert len(groups) == 2
    assert len(rules) == 2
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


def test_the_stack_imports_the_vpc_id_and_the_builds_subnet_and_nothing_else(
    hosts: dict[str, Any], vpc_export: str
) -> None:
    for name, group in of_type(hosts, GROUP).items():
        assert group["VpcId"] == {"Fn::ImportValue": vpc_export}, name
    # Beside the VPC's ID, the one subnet the image's infrastructure configuration names.
    (configuration,) = of_type(hosts, "AWS::ImageBuilder::InfrastructureConfiguration").values()
    subnet_export = configuration["SubnetId"]["Fn::ImportValue"]
    assert set(functions(hosts, "Fn::ImportValue")) == {vpc_export, subnet_export}
    assert list(functions(hosts, "Fn::GetStackOutput")) == []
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


@pytest.mark.parametrize("parked", [False, True])
def test_the_stack_depends_on_every_other_stack_with_the_same_seats(
    app_module: ModuleType, tmp_path: Path, hosts: dict[str, Any], parked: bool
) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    configuration = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=parked)
    stage = EndpointStage(app, "Rhi", config=configuration)
    assert stage.hosts is stage.stack("Hosts")
    stacks = app.synth().get_nested_assembly(stage.artifact_id).stacks
    names = {stack.id: stack.stack_name for stack in stacks}
    (artifact,) = [stack for stack in stacks if stack.stack_name == HOSTS]
    assert {names[d.id] for d in artifact.dependencies if d.id in names} == OTHERS
    built = artifact.template
    assert (seats(built), of_type(built, RULE)) == (seats(hosts), of_type(hosts, RULE))
    assert len(seats(built)) == 2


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
