"""The hosts' instance role (agent hosts design, section 4.3): trusted by EC2 alone, the five
actions of the Systems Manager agent and nothing else, one instance profile, and neither the role
nor the profile in a parked stage (section 8.5).

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
ACKNOWLEDGED = REPO / "tests" / "policy" / "acknowledged" / "hosts_role.toml"
TAG = {"Key": "rhi-instance-role", "Value": "hosts"}
AGENT_ACTIONS = {
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
}
ROLE = "AWS::IAM::Role"
POLICY = "AWS::IAM::Policy"
PROFILE = "AWS::IAM::InstanceProfile"


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r.get("Properties", {}) for name, r in template.get("Resources", {}).items() if r["Type"] == kind}


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    stack = stage.hosts  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / stack.template_file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


@pytest.fixture(scope="module")
def role(hosts: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The hosts' role, the stack's one role that carries its tag, by its logical ID."""
    ((name, properties),) = [(n, p) for n, p in of_type(hosts, ROLE).items() if TAG in p.get("Tags", [])]
    return name, properties


def test_the_role_is_trusted_by_ec2_alone_and_carries_the_tag_and_no_managed_policy(
    role: tuple[str, dict[str, Any]],
) -> None:
    _, properties = role
    (trust,) = properties["AssumeRolePolicyDocument"]["Statement"]
    assert trust == {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}
    assert TAG in properties["Tags"]
    assert "ManagedPolicyArns" not in properties
    assert "Policies" not in properties


def test_one_policy_allows_the_five_actions_on_every_resource(
    hosts: dict[str, Any], role: tuple[str, dict[str, Any]]
) -> None:
    name, _ = role
    # Beside the seats, which are of EC2, the stack holds roles, policies, profiles, the hosts table
    # (`rhi.hosts.table`), the log group of the image's build (`rhi.hosts.image_roles`), the SSH
    # document of spike S13 (`rhi.hosts.connect`), the enrolment document (`rhi.hosts.enrolment`),
    # the image with its two components, its recipe and its infrastructure configuration, which
    # carry no policy (`rhi.hosts.image`), the host issuer's function with its invocation settings
    # (`rhi.hosts.issuer`), the sweeper's, with its schedule and the permission that lets
    # EventBridge alone invoke it (`rhi.hosts.sweeper`), and the hosts API's, with its target group,
    # its listener rule and the permission that lets the load balancer invoke it (`rhi.hosts.api`),
    # and the four alarms, which hold no role (`rhi.hosts.alarms`): no resource of another kind grants the role more, and each policy names one role by
    # reference, the hosts' role in one of them only.
    others = {r["Type"] for r in hosts["Resources"].values() if not r["Type"].startswith("AWS::EC2::")}
    image = {
        f"AWS::ImageBuilder::{kind}" for kind in ("Component", "ImageRecipe", "InfrastructureConfiguration", "Image")
    }
    held = {PROFILE, POLICY, ROLE, "AWS::DynamoDB::Table", "AWS::Logs::LogGroup", "AWS::SSM::Document"}
    functions = {"AWS::Lambda::Function", "AWS::Lambda::EventInvokeConfig"}
    schedule = {"AWS::Events::Rule", "AWS::Lambda::Permission"}
    route = {"AWS::ElasticLoadBalancingV2::TargetGroup", "AWS::ElasticLoadBalancingV2::ListenerRule"}
    alarms = {"AWS::CloudWatch::Alarm"}
    assert others == held | image | functions | schedule | route | alarms
    policies = of_type(hosts, POLICY).values()
    assert all(len(p["Roles"]) == 1 and list(p["Roles"][0]) == ["Ref"] for p in policies)
    (policy,) = [p for p in policies if p["Roles"] == [{"Ref": name}]]
    (statement,) = policy["PolicyDocument"]["Statement"]
    assert sorted(statement["Action"]) == sorted(AGENT_ACTIONS)
    # No condition, and no key beside the three: the session shares the template, so it is not changed.
    assert statement == {"Effect": "Allow", "Action": statement["Action"], "Resource": "*"}


def test_one_instance_profile_names_the_role(hosts: dict[str, Any], role: tuple[str, dict[str, Any]]) -> None:
    name, _ = role
    (profile,) = [p for p in of_type(hosts, PROFILE).values() if {"Ref": name} in p["Roles"]]
    assert profile["Roles"] == [{"Ref": name}]


def test_parked_holds_no_hosts_role_and_no_instance_profile(app_module: ModuleType, tmp_path: Path) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    assert stage.hosts.host_role is None
    stacks = {stack.stack_name: stack.template for stack in app.synth().get_nested_assembly(stage.artifact_id).stacks}
    # The hosts stack holds no role at all, and no stack of the stage one that carries the tag.
    assert of_type(stacks["Rhi-Hosts"], ROLE) == {}
    for name, template in stacks.items():
        assert of_type(template, PROFILE) == {}, name
        tagged = [
            role
            for role, properties in of_type(template, ROLE).items()
            if any(tag["Key"] == TAG["Key"] for tag in properties.get("Tags", []))
        ]
        assert tagged == [], name


def test_the_modules_file_acknowledges_the_five_actions_and_the_one_finding() -> None:
    tables = tomllib.loads(ACKNOWLEDGED.read_text(encoding="utf-8"))
    assert {table: set(entries) for table, entries in tables.items()} == {
        "wildcard_actions": AGENT_ACTIONS,
        "nag": {"AwsSolutions-IAM5[Resource::*]"},
    }
