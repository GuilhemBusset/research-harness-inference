"""A pool's launch template and Auto Scaling group (system design, sections 4.2, 4.3, 4.5, 5.1 and
5.4): the mock pool of the example configuration, and a pool with a fallback instance type.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config
from rhi_common.pool_config import group_name

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import ModuleType

    import aws_cdk as cdk

    from rhi_common.pool_config import Pool

EXAMPLE = config.load({"RHI_CONFIG": "example"})
MOCK = next(pool for pool in EXAMPLE.pools if pool.name == "mock")
IMAGE_PARAMETER = "/aws/service/ecs/optimized-ami/amazon-linux-2023/arm64/recommended/image_id"


def of_type(template: Mapping[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r["Properties"] for name, r in template["Resources"].items() if r["Type"] == kind}


def of_mock(template: Mapping[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    """The resources of a kind that the mock pool's constructs created. The example holds a GPU
    pool too, and a pool's constructs are named after it, so its logical IDs hold its name."""
    return {name: properties for name, properties in of_type(template, kind).items() if MOCK.name in name}


@pytest.fixture(scope="module")
def pools(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    stack = stage.pools  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    path = (Path(stage.outdir) / stack.template_file).relative_to(cloud_assembly).as_posix()  # ty: ignore[missing-attribute]
    return templates[path]


@pytest.fixture(scope="module")
def group(pools: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    (found,) = of_mock(pools, "AWS::AutoScaling::AutoScalingGroup").items()
    return found


def test_the_mock_pool_launch_template(pools: dict[str, Any]) -> None:
    (template,) = of_mock(pools, "AWS::EC2::LaunchTemplate").values()
    data = template["LaunchTemplateData"]
    assert data["MetadataOptions"] == {"HttpTokens": "required", "InstanceMetadataTags": "enabled"}
    assert "KeyName" not in data
    (interface,) = data["NetworkInterfaces"]
    assert interface["AssociatePublicIpAddress"] is False
    (security_group,) = interface["Groups"]
    assert "SecurityGroupsInstances" in security_group["Fn::ImportValue"]
    (volume,) = data["BlockDeviceMappings"]
    assert volume["Ebs"]["Encrypted"] is True
    (instance,) = [spec for spec in data["TagSpecifications"] if spec["ResourceType"] == "instance"]
    tags = {tag["Key"]: tag["Value"] for tag in instance["Tags"]}
    assert tags["rhi-pool"] == "mock"
    assert tags["rhi-release-parameter"] == "/rhi/pools/mock/release"
    user_data = Path(__file__).resolve().parents[2] / "services" / "engine" / "boot" / "user-data.sh"
    assert data["UserData"]["Fn::Base64"] == user_data.read_text(encoding="utf-8")


def test_the_mock_image_is_read_from_the_public_parameter_at_deployment(pools: dict[str, Any]) -> None:
    (template,) = of_mock(pools, "AWS::EC2::LaunchTemplate").values()
    parameter = template["LaunchTemplateData"]["ImageId"]["Ref"]
    assert pools["Parameters"][parameter] == {
        "Type": "AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>",
        "Default": IMAGE_PARAMETER,
    }


def test_the_mock_pool_group(pools: dict[str, Any], group: tuple[str, dict[str, Any]]) -> None:
    _, properties = group
    assert properties["MinSize"] == "0"
    assert properties["MaxSize"] == str(MOCK.max_instances) == "2"
    assert "DesiredCapacity" not in properties
    assert properties["NewInstancesProtectedFromScaleIn"] is True
    assert [tag["Value"] for tag in properties["Tags"] if tag["Key"] == "rhi-pool"] == ["mock"]
    # The private subnets of the three zones, and the pool's target group.
    subnets = [subnet["Fn::ImportValue"] for subnet in properties["VPCZoneIdentifier"]]
    assert len(subnets) == 3
    assert all(f"PrivateSubnet{zone}" in subnet for zone, subnet in enumerate(subnets, start=1))
    (target_group,) = of_mock(pools, "AWS::ElasticLoadBalancingV2::TargetGroup")
    assert properties["TargetGroupARNs"] == [{"Ref": target_group}]
    assert of_type(pools, "AWS::AutoScaling::ScalingPolicy") == {}


def test_each_pools_group_has_the_fixed_name_the_cost_dashboard_reads(pools: dict[str, Any]) -> None:
    """A group deleted and created again keeps its name, so its metrics keep theirs."""
    groups = of_type(pools, "AWS::AutoScaling::AutoScalingGroup")
    names = {properties["AutoScalingGroupName"]: properties["Tags"] for properties in groups.values()}
    assert len(names) == len(groups) == len(EXAMPLE.pools) == 2
    for pool in EXAMPLE.pools:
        assert [tag["Value"] for tag in names[group_name(pool.name)] if tag["Key"] == "rhi-pool"] == [pool.name]
    assert group_name("mock") == "rhi-pool-mock"


def test_rebalancing_is_suspended_when_the_group_is_created_or_replaced(
    pools: dict[str, Any], group: tuple[str, dict[str, Any]]
) -> None:
    name, _ = group
    (suspend,) = of_mock(pools, "Custom::AWS").values()
    for event in ("Create", "Update"):
        parts = suspend[event]["Fn::Join"][1]
        call = json.loads("".join(part if isinstance(part, str) else "NAME" for part in parts))
        assert {"Ref": name} in parts
        assert call["service"] == "AutoScaling"
        assert call["action"] == "suspendProcesses"
        assert call["parameters"] == {"AutoScalingGroupName": "NAME", "ScalingProcesses": ["AZRebalance"]}


def test_no_pool_has_a_warm_pool(pools: dict[str, Any]) -> None:
    """A stopped instance can start only in its own zone and as its own type (section 4.5): no group
    keeps one, and none publishes a metric of a warm pool."""
    assert of_type(pools, "AWS::AutoScaling::WarmPool") == {}
    groups = of_type(pools, "AWS::AutoScaling::AutoScalingGroup")
    assert len(groups) == len(EXAMPLE.pools)
    for properties in groups.values():
        (collection,) = properties["MetricsCollection"]
        assert collection["Metrics"]
        assert not [name for name in collection["Metrics"] if "WarmPool" in name]


def test_no_pool_has_a_scheduled_action(pools: dict[str, Any]) -> None:
    """No nightly stop, and nothing else on a schedule: a session may cross any hour (section 5.1)."""
    assert len(of_type(pools, "AWS::AutoScaling::AutoScalingGroup")) == len(EXAMPLE.pools) == 2
    assert of_type(pools, "AWS::AutoScaling::ScheduledAction") == {}


def standalone(app_module: ModuleType, pool: Pool) -> Mapping[str, Any]:
    """The template of a stack that holds only this pool's group, in a VPC of its own."""
    from aws_cdk import assertions
    from aws_cdk import aws_ec2 as ec2
    from aws_cdk import aws_elasticloadbalancingv2 as elbv2
    from aws_cdk import aws_iam as iam

    from rhi.pools.group import PoolGroup

    cdk = app_module.cdk
    stack = cdk.Stack(cdk.App(analytics_reporting=False), "Group")
    vpc = ec2.Vpc(stack, "Vpc", max_azs=2, nat_gateways=1)
    target_group = elbv2.ApplicationTargetGroup(stack, "Targets", vpc=vpc, port=8000, target_type=elbv2.TargetType.INSTANCE)
    ec2_service = iam.ServicePrincipal("ec2.amazonaws.com")
    role = iam.Role(stack, "Role", assumed_by=ec2_service)  # ty: ignore[invalid-argument-type] - jsii, as in role.py
    PoolGroup(
        stack,
        "Pool",
        pool=pool,
        subnets=vpc.private_subnets,
        security_group=ec2.SecurityGroup(stack, "Instances", vpc=vpc),
        target_group=target_group,
        role=role,
    )
    return assertions.Template.from_stack(stack).to_json()


def test_types_in_order(app_module: ModuleType) -> None:
    pool = dataclasses.replace(MOCK, name="two", instance_types=("t4g.medium", "t4g.small"))
    template = standalone(app_module, pool)
    (properties,) = of_type(template, "AWS::AutoScaling::AutoScalingGroup").values()
    policy = properties["MixedInstancesPolicy"]
    # In the configuration's order, with no WeightedCapacity, and On-Demand only.
    assert policy["LaunchTemplate"]["Overrides"] == [{"InstanceType": "t4g.medium"}, {"InstanceType": "t4g.small"}]
    assert policy["InstancesDistribution"] == {
        "OnDemandAllocationStrategy": "prioritized",
        "OnDemandBaseCapacity": 0,
        "OnDemandPercentageAboveBaseCapacity": 100,
    }


def test_every_configured_pool_synthesizes_with_its_findings_acknowledged(
    app_module: ModuleType, tmp_path: Path
) -> None:
    """A pool of any name, and a GPU pool, each get a group: the app passes cdk-nag, and each
    custom resource suspends processes only of its own pool's group. Where the GPU pool's image
    comes from is checked in test_pool_image.py."""
    gpu = dataclasses.replace(
        MOCK,
        name="coursework",
        engine="vllm",
        model="example/model",
        revision="a" * 40,
        instance_types=("g7e.2xlarge",),
        prices={"g7e.2xlarge": 3.36},
    )
    pools = (dataclasses.replace(MOCK, name="second"), gpu)
    configured = dataclasses.replace(
        EXAMPLE,
        pools=pools,
        default_pool=gpu.name,
        allowed_instance_types=tuple(t for pool in pools for t in pool.instance_types),
    )
    cdk_json = Path(__file__).resolve().parents[2] / "cdk.json"
    context = json.loads(cdk_json.read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = app_module.build(configured, outdir=str(tmp_path), context=context)
    app.synth()  # Fails on a finding no file acknowledges.
    stage = app.node.find_child("Rhi")
    template = json.loads((Path(stage.outdir) / stage.pools.template_file).read_text(encoding="utf-8"))
    groups = of_type(template, "AWS::AutoScaling::AutoScalingGroup").values()
    assert sorted(tag["Value"] for group in groups for tag in group["Tags"] if tag["Key"] == "rhi-pool") == [
        "coursework",
        "second",
    ]
    conditions = [
        statement["Condition"]
        for policy in of_type(template, "AWS::IAM::Policy").values()
        for statement in policy["PolicyDocument"]["Statement"]
        if statement["Action"] == "autoscaling:SuspendProcesses"
    ]
    assert sorted(c["StringEquals"]["autoscaling:ResourceTag/rhi-pool"] for c in conditions) == ["coursework", "second"]


def test_a_coursework_pool_with_a_choice_of_sizes(app_module: ModuleType, tmp_path: Path) -> None:
    """The owner's opt-in of docs/runbooks/capacity-failure.md: the coursework pool lists the
    single-GPU sizes in order, each priced, on the zones that offer all of them. The group is the
    single-type group but for its overrides: the scaler alone sets its desired capacity."""
    sizes = ("g7e.2xlarge", "g7e.4xlarge", "g7e.8xlarge")
    (single,) = [pool for pool in EXAMPLE.pools if pool.name == "coursework"]
    assert single.instance_types == sizes[:1]  # the example keeps the single-type default
    assert EXAMPLE.zones is not None
    assert single.zones is not None
    positions = [EXAMPLE.zones.index(zone) + 1 for zone in single.zones]
    assert positions == [1, 2, 4]  # a strict subset of the VPC's zones
    pool = dataclasses.replace(single, instance_types=sizes, prices={"g7e.2xlarge": 3.36, "g7e.4xlarge": 4.5, "g7e.8xlarge": 9.0})
    configured = dataclasses.replace(
        EXAMPLE,
        pools=tuple(pool if other is single else other for other in EXAMPLE.pools),
        allowed_instance_types=(*EXAMPLE.allowed_instance_types, *sizes[1:]),
    )
    cdk_json = Path(__file__).resolve().parents[2] / "cdk.json"
    context = json.loads(cdk_json.read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = app_module.build(configured, outdir=str(tmp_path), context=context)
    app.synth()
    stage = app.node.find_child("Rhi")
    template = json.loads((Path(stage.outdir) / stage.pools.template_file).read_text(encoding="utf-8"))
    (properties,) = [
        group
        for group in of_type(template, "AWS::AutoScaling::AutoScalingGroup").values()
        if group["AutoScalingGroupName"] == group_name("coursework")
    ]
    policy = properties["MixedInstancesPolicy"]
    assert policy["LaunchTemplate"]["Overrides"] == [{"InstanceType": size} for size in sizes]  # no weights
    assert policy["InstancesDistribution"] == {
        "OnDemandAllocationStrategy": "prioritized",
        "OnDemandBaseCapacity": 0,
        "OnDemandPercentageAboveBaseCapacity": 100,
    }
    subnets = [subnet["Fn::ImportValue"] for subnet in properties["VPCZoneIdentifier"]]
    assert len(subnets) == len(positions)
    assert all(f"PrivateSubnet{position}" in subnet for position, subnet in zip(positions, subnets, strict=True))
    assert properties["MaxSize"] == str(single.max_instances)
    assert properties["MinSize"] == "0"
    assert "DesiredCapacity" not in properties
