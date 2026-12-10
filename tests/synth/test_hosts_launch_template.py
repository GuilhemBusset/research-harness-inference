"""The launch template of a host (`rhi.hosts.launch_template`; agent hosts design, sections 4.3,
8.5 and 17): one template, `rhi-host`, on the image the stack builds, with the hosts' instance
profile and what every host gets, and nothing a launcher gives. A parked stage holds none.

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
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
LAUNCH_TEMPLATE = "AWS::EC2::LaunchTemplate"
HOSTS_ROLE_TAG = {"Key": "rhi-instance-role", "Value": "hosts"}


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r.get("Properties", {}) for name, r in template.get("Resources", {}).items() if r["Type"] == kind}


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    stack = stage.hosts  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / stack.template_file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


@pytest.fixture(scope="module")
def data(hosts: dict[str, Any]) -> dict[str, Any]:
    """What the stack's one launch template, named `rhi-host`, gives an instance."""
    (properties,) = of_type(hosts, LAUNCH_TEMPLATE).values()
    assert properties["LaunchTemplateName"] == "rhi-host"
    # No tag specification beside the data either: the template itself carries no tag.
    assert properties.keys() == {"LaunchTemplateName", "LaunchTemplateData"}
    return properties["LaunchTemplateData"]


def test_the_image_is_the_one_the_stack_builds_with_no_parameter_in_between(
    hosts: dict[str, Any], data: dict[str, Any]
) -> None:
    (image,) = of_type(hosts, "AWS::ImageBuilder::Image")
    assert data["ImageId"] == {"Fn::GetAtt": [image, "ImageId"]}


def test_a_host_gets_imdsv2_no_public_address_the_hosts_profile_and_shutdown_that_terminates(
    hosts: dict[str, Any], data: dict[str, Any]
) -> None:
    assert data["MetadataOptions"] == {"HttpTokens": "required", "HttpPutResponseHopLimit": 1}
    # The one interface names no subnet and no group: it holds the two keys and no other.
    assert data["NetworkInterfaces"] == [{"DeviceIndex": 0, "AssociatePublicIpAddress": False}]
    assert data["InstanceInitiatedShutdownBehavior"] == "terminate"
    # The profile is the stack's one whose role is the hosts', the role that carries its tag.
    (role,) = [n for n, p in of_type(hosts, "AWS::IAM::Role").items() if HOSTS_ROLE_TAG in p.get("Tags", [])]
    (profile,) = [n for n, p in of_type(hosts, "AWS::IAM::InstanceProfile").items() if p["Roles"] == [{"Ref": role}]]
    assert data["IamInstanceProfile"] == {"Arn": {"Fn::GetAtt": [profile, "Arn"]}}


def test_the_root_volume_is_30_gib_of_gp3_encrypted_and_deleted_on_termination(
    hosts: dict[str, Any], data: dict[str, Any]
) -> None:
    (mapping,) = data["BlockDeviceMappings"]
    assert mapping["Ebs"] == {"VolumeSize": 30, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}
    # On the image's root device: the one device its recipe maps, at the same size.
    (recipe,) = of_type(hosts, "AWS::ImageBuilder::ImageRecipe").values()
    (root,) = recipe["BlockDeviceMappings"]
    assert mapping.keys() == {"DeviceName", "Ebs"}
    assert (mapping["DeviceName"], mapping["Ebs"]["VolumeSize"]) == (root["DeviceName"], root["Ebs"]["VolumeSize"])


def test_the_template_holds_nothing_a_launcher_gives_and_no_user_data(data: dict[str, Any]) -> None:
    # No user data, instance type, key pair, security group or tag specification: exactly these six.
    refused = {"UserData", "InstanceType", "KeyName", "SecurityGroupIds", "SecurityGroups", "TagSpecifications"}
    assert not refused & data.keys()
    assert data.keys() == {
        "ImageId",
        "MetadataOptions",
        "NetworkInterfaces",
        "IamInstanceProfile",
        "BlockDeviceMappings",
        "InstanceInitiatedShutdownBehavior",
    }


def test_parked_holds_no_launch_template(app_module: ModuleType, tmp_path: Path) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    assert stage.hosts.launch_template is None
    stacks = {stack.stack_name: stack.template for stack in app.synth().get_nested_assembly(stage.artifact_id).stacks}
    assert of_type(stacks["Rhi-Hosts"], LAUNCH_TEMPLATE) == {}
