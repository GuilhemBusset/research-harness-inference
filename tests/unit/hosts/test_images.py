"""The sweeper's cleanup of the hosts' image (`rhi_hosts.images`): its rule, from what was read
alone, and its removal, against stand-ins for EC2 and CloudFormation that check each call against
the pinned SDK's model, page their answers and record what they are asked. Nothing here reaches a
network."""

from __future__ import annotations

import ast
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters

from rhi_hosts import images

REPO = Path(__file__).resolve().parents[3]
MODELS = botocore.session.get_session()
SETTLED = ("CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE")
UNSETTLED = [s for s in MODELS.get_service_model("cloudformation").shape_for("StackStatus").enum if s not in SETTLED]
STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/Rhi-Hosts/0f0e0d0c-0b0a-4908-8706-050403020100"
LATEST, DEFAULT = "ami-0000000000000001", "ami-0000000000000002"
FAILED_BUILD, REPLACED = "ami-0000000000000003", "ami-0000000000000004"
OTHER_RECIPE, UNTAGGED = "ami-0000000000000005", "ami-0000000000000006"


def image_arn(recipe: str) -> str:
    return f"arn:aws:imagebuilder:us-east-1:123456789012:image/{recipe}-{'0' * 64}/1.0.0/1"


def ami(image_id: str, state: str = "available", recipe: str | None = images.RECIPE) -> dict[str, Any]:
    tags = [{"Key": "Name", "Value": "anything"}]
    if recipe is not None:
        tags.append({"Key": images.TAG, "Value": image_arn(recipe)})
    return {"ImageId": image_id, "State": state, "Tags": tags}


def tag_of(entry: dict[str, Any]) -> str | None:
    return next((tag["Value"] for tag in entry["Tags"] if tag["Key"] == images.TAG), None)


def checked(service: str, operation: str, call: dict[str, Any]) -> None:
    validate_parameters(call, MODELS.get_service_model(service).operation_model(operation).input_shape)


def refused(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "InternalError", "Message": "text-from-aws"}}, operation)


@dataclass
class Ec2:
    """The template's versions, each by the AMI it names, `$Latest` and `$Default`, `$Latest`
    becoming `rolled_back` once the AMIs are read, an answer holding a further page's token with
    `more`; the account's AMIs, in pages of one; a call failing where `fail` names it as
    (operation, page from 1, or the template's read from 1); and each deregistration, recorded,
    failing for the AMIs in `refuse`."""

    amis: list[dict[str, Any]]
    latest: dict[str, Any] = field(default_factory=lambda: {"ImageId": LATEST})
    rolled_back: dict[str, Any] | None = None
    more: bool = False
    fail: tuple[str, int] | None = None
    refuse: set[str] = field(default_factory=set)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _call(self, operation: str, call: dict[str, Any], page: int = 1) -> None:
        checked("ec2", operation, call)
        self.calls.append((operation, call))
        if self.fail == (operation, page):
            raise refused(operation)

    def describe_launch_template_versions(self, **call: Any) -> dict[str, Any]:
        self._call(
            "DescribeLaunchTemplateVersions",
            call,
            1 + [op for op, _ in self.calls].count("DescribeLaunchTemplateVersions"),
        )
        data = {"$Latest": self.latest, "$Default": {"ImageId": DEFAULT}}
        answer: dict[str, Any] = {"LaunchTemplateVersions": [{"LaunchTemplateData": data[v]} for v in call["Versions"]]}
        if self.more:
            answer["NextToken"] = "another-page"
        return answer

    def describe_images(self, **call: Any) -> dict[str, Any]:
        page = int(call.get("NextToken", "0"))
        self._call("DescribeImages", call, page + 1)
        if self.rolled_back is not None:
            self.latest = self.rolled_back
        # EC2 filters by the tag's key; the stand-in serves an AMI without it too.
        answer: dict[str, Any] = {"Images": self.amis[page : page + 1]}
        if page + 1 < len(self.amis):
            answer["NextToken"] = str(page + 1)
        return answer

    def deregister_image(self, **call: Any) -> dict[str, Any]:
        self._call("DeregisterImage", call)
        if call["ImageId"] in self.refuse:
            raise refused("DeregisterImage")
        number = call["ImageId"].removeprefix("ami-")
        return {
            "Return": True,
            "DeleteSnapshotResults": [
                {"SnapshotId": f"snap-{number}", "ReturnCode": "success"},
                {"SnapshotId": f"snap-{number[::-1]}", "ReturnCode": "missing-permissions"},
            ],
        }

    @property
    def removed(self) -> list[str]:
        return [call["ImageId"] for operation, call in self.calls if operation == "DeregisterImage"]


@dataclass
class CloudFormation:
    status: str = "UPDATE_ROLLBACK_COMPLETE"
    fail: bool = False
    more: bool = False
    asked: list[str] = field(default_factory=list)

    def describe_stacks(self, **call: Any) -> dict[str, Any]:
        checked("cloudformation", "DescribeStacks", call)
        self.asked.append(call["StackName"])
        if self.fail:
            raise refused("DescribeStacks")
        answer: dict[str, Any] = {
            "Stacks": [{"StackName": "Rhi-Hosts", "StackId": call["StackName"], "StackStatus": self.status}]
        }
        if self.more:
            answer["NextToken"] = "another-page"
        return answer


def world() -> tuple[Ec2, CloudFormation]:
    """The template's AMI and the default version's, a failed build's and a replaced one's, beside
    an AMI of another recipe and one without Image Builder's tag."""
    amis = [
        ami(FAILED_BUILD),
        ami(LATEST),
        ami(DEFAULT),
        ami(REPLACED),
        # A recipe whose name only starts with the hosts' is another.
        ami(OTHER_RECIPE, recipe=f"{images.RECIPE}-tools"),
        ami(UNTAGGED, recipe=None),
        ami("ami-0000000000000007", state="deregistered"),
    ]
    return Ec2(amis), CloudFormation()


STRAYS = [FAILED_BUILD, DEFAULT, REPLACED]


def guarded(case: str) -> tuple[Ec2, CloudFormation]:
    ec2, cloudformation = world()
    if case == "template_read_fails":
        ec2.fail = ("DescribeLaunchTemplateVersions", 1)
    elif case == "template_names_no_image":
        ec2.latest = {}
    elif case == "template_read_holds_another_page":
        ec2.more = True
    elif case == "template_read_again_fails":
        ec2.fail = ("DescribeLaunchTemplateVersions", 2)
    elif case == "template_rolled_back_between_reads":
        # The template named the failed build's AMI; the rollback, which settled before the
        # stack's status was read, took it back to the AMI it named before.
        ec2.latest, ec2.rolled_back = {"ImageId": FAILED_BUILD}, {"ImageId": LATEST}
    elif case == "images_read_fails_on_page_2":
        ec2.fail = ("DescribeImages", 2)
    elif case == "stack_read_fails":
        cloudformation.fail = True
    elif case == "stack_read_holds_another_page":
        cloudformation.more = True
    elif case == "template_image_not_among_the_hosts":
        ec2.amis = [each for each in ec2.amis if each["ImageId"] != LATEST]
    elif case.startswith("status_"):
        cloudformation.status = case.removeprefix("status_")
    return ec2, cloudformation


GUARDS = [
    "template_read_fails",
    "template_names_no_image",
    "template_read_holds_another_page",
    "template_read_again_fails",
    "template_rolled_back_between_reads",
    "images_read_fails_on_page_2",
    "stack_read_fails",
    "stack_read_holds_another_page",
    "template_image_not_among_the_hosts",
    *(f"status_{status}" for status in UNSETTLED),
]
ALL_HOLD = [f"settled_{status}" for status in SETTLED]


@pytest.mark.parametrize("case", [*GUARDS, *ALL_HOLD, "pending"])
def test_each_guard(case: str) -> None:
    """Nothing removed when a read is incomplete, when the template's AMI is not among the hosts',
    or when the stack has not settled; every other AMI of the hosts' recipe removed when all hold,
    a pending one never."""
    ec2, cloudformation = guarded(case)
    if case.startswith("settled_"):
        cloudformation.status = case.removeprefix("settled_")
    if case == "pending":
        ec2.amis.append(ami("ami-0000000000000008", state="pending"))

    cleanup = images.clean(ec2, cloudformation, STACK_ID)

    if case in GUARDS:
        assert ec2.removed == [] and cleanup.removed == ()
    else:
        assert sorted(ec2.removed) == sorted(cleanup.removed) == sorted(STRAYS)
    # The rule, from what was read alone, says the same.
    read = [images.Image(each["ImageId"], each["State"], tag_of(each)) for each in ec2.amis]
    template = None if case.startswith("template_") and case != "template_image_not_among_the_hosts" else LATEST
    complete = None if case == "images_read_fails_on_page_2" else read
    status = None if case.startswith("stack_") else cloudformation.status
    assert sorted(images.removable(template, complete, status)) == sorted(ec2.removed)


@pytest.mark.parametrize("case", [*GUARDS, *ALL_HOLD, "pending", "removal_fails"])
def test_the_template_s_image_is_never_removed(case: str) -> None:
    """The AMI the latest version names stays, whatever the default version names; an AMI of
    another recipe, or without Image Builder's tag, is never removed."""
    ec2, cloudformation = guarded(case)
    if case == "removal_fails":
        ec2.refuse = {FAILED_BUILD}

    images.clean(ec2, cloudformation, STACK_ID)

    assert not {LATEST, OTHER_RECIPE, UNTAGGED} & set(ec2.removed)
    versions = [call["Versions"] for operation, call in ec2.calls if operation == "DescribeLaunchTemplateVersions"]
    assert versions and all(each == ["$Latest"] for each in versions)
    if case in ALL_HOLD or case == "removal_fails":
        # The default version's AMI is no longer the one hosts launch from.
        assert DEFAULT in ec2.removed
    # The rule, given the default version's AMI as the template's, would keep it and remove the latest.
    every = [images.Image(LATEST, "available", image_arn(images.RECIPE))]
    assert images.removable(LATEST, every, "UPDATE_COMPLETE") == ()
    tagged_otherwise = [
        *every,
        images.Image(OTHER_RECIPE, "available", image_arn("rhi-gpu-image")),
        images.Image(OTHER_RECIPE, "available", image_arn(f"{images.RECIPE}-tools")),
    ]
    assert images.removable(LATEST, [*tagged_otherwise, images.Image(UNTAGGED, "available", None)], SETTLED[0]) == ()


def test_a_removal(caplog: pytest.LogCaptureFixture) -> None:
    """One DeregisterImage call per AMI, with its snapshots; each snapshot's result logged; the
    stack read only when an AMI is not the template's; a call that fails logged by its error's
    class, and the other AMIs still removed."""
    caplog.set_level(logging.INFO, logger=images.LOGGER.name)

    # Every AMI of the hosts' recipe is the template's: the stack is not read, nothing is removed.
    ec2, cloudformation = world()
    ec2.amis = [ami(LATEST), ami(OTHER_RECIPE, recipe="rhi-gpu-image"), ami(UNTAGGED, recipe=None)]
    assert images.clean(ec2, cloudformation, STACK_ID).removed == ()
    assert cloudformation.asked == [] and ec2.removed == []
    assert caplog.records == []

    ec2, cloudformation = world()
    ec2.refuse = {DEFAULT}
    cleanup = images.clean(ec2, cloudformation, STACK_ID)

    assert cloudformation.asked == [STACK_ID]
    removals = [call for operation, call in ec2.calls if operation == "DeregisterImage"]
    assert sorted(call["ImageId"] for call in removals) == sorted(STRAYS)
    assert all(call == {"ImageId": call["ImageId"], "DeleteAssociatedSnapshots": True} for call in removals)
    assert sorted(cleanup.removed) == sorted([FAILED_BUILD, REPLACED]) and cleanup.failed == (DEFAULT,)
    logged = [json.loads(record.getMessage()) for record in caplog.records]
    removed = {line["image_id"]: line for line in logged if line["event"] == "hosts_image_removed"}
    assert set(removed) == {FAILED_BUILD, REPLACED}
    number = FAILED_BUILD.removeprefix("ami-")
    assert removed[FAILED_BUILD]["snapshots"] == [
        {"snapshot_id": f"snap-{number}", "result": "success"},
        {"snapshot_id": f"snap-{number[::-1]}", "result": "missing-permissions"},
    ]
    failed = [line for line in logged if line["event"] == "hosts_image_removal"]
    assert failed == [{"event": "hosts_image_removal", "image_id": DEFAULT, "error": "ClientError"}]

    # A read that fails is logged by its error's class, never its text.
    caplog.clear()
    ec2, cloudformation = world()
    cloudformation.fail = True
    assert images.clean(ec2, cloudformation, STACK_ID).incomplete_reads == ("stack",)
    lines = [json.loads(record.getMessage()) for record in caplog.records]
    assert lines == [{"event": "hosts_images_read", "read": "stack", "error": "ClientError"}]
    assert all("text-from-aws" not in record.getMessage() for record in caplog.records)


def test_the_names_are_the_stack_s() -> None:
    def constant(module: str, name: str) -> object:
        """A module's constant, read from its source: importing the module would start the CDK."""
        tree = ast.parse((REPO / "src" / "rhi" / "hosts" / module).read_text(encoding="utf-8"))
        (assigned,) = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and [ast.unparse(target) for target in node.targets] == [name]
        ]
        return ast.literal_eval(assigned)

    assert images.TEMPLATE_NAME == constant("launch_template.py", "LAUNCH_TEMPLATE_NAME")
    assert images.RECIPE == constant("image.py", "NAME")
    # And the cleanup asks for that template by that name.
    ec2, cloudformation = world()
    images.clean(ec2, cloudformation, STACK_ID)
    templates = [call for operation, call in ec2.calls if operation == "DescribeLaunchTemplateVersions"]
    assert templates and all(each["LaunchTemplateName"] == images.TEMPLATE_NAME for each in templates)
