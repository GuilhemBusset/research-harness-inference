"""Spike S15's script (`spikes/s15_image_build.py`): the rows each run reads, the verdict they give,
what stops the script before it reads, and what it prints. CloudFormation, Image Builder, EC2 and
IAM are stand-ins that answer from what a deployment left, and the checkout is a temporary git
repository: nothing here opens a connection, and no number is a measurement.
"""

from __future__ import annotations

import ast
import fcntl
import hashlib
import json
import logging
import os
import pty
import select
import subprocess
import sys
import termios
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import boto3
import botocore.session
import pytest
from botocore import xform_name
from botocore.exceptions import ClientError
from botocore.parsers import ResponseParserError
from botocore.validate import validate_parameters

import s15_image_build as s15

if TYPE_CHECKING:
    from collections.abc import Callable

REPO = Path(__file__).resolve().parents[3]
RECORD = Path("docs") / "measurements" / "s15.md"
STARTED = datetime(2026, 1, 15, 9, 0, tzinfo=UTC)
BUILD_SECONDS, FAILED_AFTER_SECONDS = 1830.0, 2415.5

# What the stand-ins hold that identifies an account, by its kind, each as it was made.
IDENTIFYING: dict[str, set[str]] = {"id": set(), "arn": set(), "name": set(), "reason": set()}


def identifying(kind: str, text: str) -> str:
    IDENTIFYING[kind].add(text)
    return text


def an_id(prefix: str, of: object) -> str:
    """A resource ID of EC2's form, made from what it stands for."""
    return identifying("id", f"{prefix}-{hashlib.sha256(f'{prefix} {of}'.encode()).hexdigest()[:17]}")


def arn(service: str, resource: str, region: str = "eu-west-1") -> str:
    return identifying("arn", f"arn:aws:{service}:{region}:123456789012:{resource}")


def image_arn(build: int) -> str:
    """The image resource of a build: each build has a recipe of its own, named after its files."""
    return arn("imagebuilder", f"image/{s15.RECIPE}-{hashlib.sha256(str(build).encode()).hexdigest()}/1.0.0/1")


def recipe_arn(build: int) -> str:
    return arn("imagebuilder", f"image-recipe/{s15.RECIPE}-{hashlib.sha256(str(build).encode()).hexdigest()}/1.0.0")


def ami(build: int, *, tagged: bool = True) -> dict[str, Any]:
    return {
        "ImageId": an_id("ami", build),
        "Name": identifying("name", f"{s15.RECIPE}-{build}-2026-01-15T09-30-00.000Z"),
        "State": "available",
        "Tags": [{"Key": "Ec2ImageBuilderArn", "Value": image_arn(build)}] if tagged else [],
        "BlockDeviceMappings": [{"DeviceName": "/dev/sda1", "Ebs": {"SnapshotId": an_id("snap", build)}}],
    }


def snapshot(build: int) -> dict[str, Any]:
    made_for = f"Created by CreateImage({an_id('i', build)}) for {an_id('ami', build)}"
    return {"SnapshotId": an_id("snap", build), "Description": identifying("name", made_for)}


def snapshot_of_a_copy(build: int) -> dict[str, Any]:
    """The snapshot of an AMI that EC2 copied from an image of elsewhere, as EC2 describes it."""
    copied = (
        f"Copied for DestinationAmi {an_id('ami', build)} from SourceAmi {an_id('ami', 'elsewhere')} "
        f"for SourceSnapshot {an_id('snap', 'elsewhere')}. Task created on 1,700,000,000,000."
    )
    return {"SnapshotId": an_id("snap", f"copy {build}"), "Description": identifying("name", copied)}


STACK_ID = arn("cloudformation", "stack/Rhi-Hosts/1")


def event(
    status: str, physical: str, seconds: float, kind: str = s15.IMAGE_TYPE, *, build: int | None = None
) -> dict[str, Any]:
    """An event of the stack, as CloudFormation gives it: of the image built from a build's recipe,
    of another resource, or of the stack itself."""
    entry = {
        "StackId": STACK_ID,
        "LogicalResourceId": "Rhi-Hosts" if kind == s15.STACK_TYPE else identifying("name", "ImageA1B2C3D4"),
        "ResourceType": kind,
        "ResourceStatus": status,
        "PhysicalResourceId": physical,
        "ResourceStatusReason": identifying("reason", f"Resource handler returned message: {status} of {physical}"),
        "Timestamp": STARTED + timedelta(seconds=seconds),
    }
    if build is not None:
        entry["ResourceProperties"] = json.dumps({"ImageRecipeArn": recipe_arn(build), "Tags": {"build": str(build)}})
    return entry


def of_the_stack(status: str, seconds: float) -> dict[str, Any]:
    return event(status, STACK_ID, seconds, s15.STACK_TYPE)


BUILD_ROLE = identifying("name", "Rhi-Hosts-ImageRolesBuildRole1A2B3C4D-EXAMPLE")
PROFILE = identifying("name", "Rhi-Hosts-ImageRolesProfile5E6F7A8B-EXAMPLE")
INFRASTRUCTURE = arn("imagebuilder", f"infrastructure-configuration/{s15.RECIPE}")
DENIED = identifying("reason", f"User: {arn('iam', 'user/owner', region='')} is not authorized to perform this")
MANAGED = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"


def refused(operation: str) -> Exception:
    """AWS refuses the call: the SDK's error of a service."""
    return ClientError({"Error": {"Code": "AccessDenied", "Message": DENIED}}, operation)


def unreadable(_: str) -> Exception:
    """The SDK cannot read the answer: an error of its own that is neither of its two families,
    and whose message is the answer."""
    return ResponseParserError(DENIED)


@dataclass
class Left:
    """What a deployment left in the account, which the stand-ins answer from, and every call
    they were asked."""

    stack_status: str
    events: list[dict[str, Any]]  # oldest first
    images: list[dict[str, Any]]  # the account's own
    snapshots: list[dict[str, Any]]
    launched: str  # the AMI of the launch template's latest version
    default: str | None = None  # the AMI of its default version, when that is an earlier one
    shared: list[dict[str, Any]] = field(default_factory=list)  # the AMIs of others the account may launch
    roles: dict[str, list[str]] = field(default_factory=lambda: {BUILD_ROLE: []})  # each role's managed policies
    fails: str | None = None  # the operation that fails
    fails_with: Callable[[str], Exception] = refused
    calls: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    answered: list[object] = field(default_factory=list)
    paged: set[tuple[str, str]] = field(default_factory=set)  # the operations read through a paginator


def _built(
    build: int, had: str, start: float, seconds: float, outcome: str = "COMPLETE", *, new_id: bool = True
) -> list[dict[str, Any]]:
    """The start of an update of the stack and the creation of a build's image in it, as
    CloudFormation writes them, among the events of another resource. `had` is the image the
    resource held. With `new_id` false the creation never shows an ID of its own."""
    action = "UPDATE" if had else "CREATE"
    new = image_arn(build) if new_id else had
    return [
        of_the_stack("UPDATE_IN_PROGRESS", start - 20),
        event("CREATE_IN_PROGRESS", "", start - 10, "AWS::ImageBuilder::ImageRecipe"),
        event("CREATE_COMPLETE", recipe_arn(build), start - 5, "AWS::ImageBuilder::ImageRecipe"),
        event(f"{action}_IN_PROGRESS", had, start, build=build),
        *([event(f"{action}_IN_PROGRESS", new, start + 4, build=build)] if new_id else []),
        event(f"{action}_{outcome}", new, start + seconds, build=build),
    ]


def _completed(at: float, *gone: int) -> list[dict[str, Any]]:
    """The end of an update that succeeded: its cleanup deletes the images of the builds it replaced
    or removed."""
    deleted = [event(f"DELETE_{state}", image_arn(build), at + 10, build=build) for build in gone for state in STATES]
    return [of_the_stack(s15.CLEANUP, at), *deleted, of_the_stack("UPDATE_COMPLETE", at + 60)]


STATES = ("IN_PROGRESS", "COMPLETE")


def first_build() -> Left:
    """The deployment that first builds the image."""
    events = [*_built(1, "", 0, BUILD_SECONDS), *_completed(BUILD_SECONDS + 30)]
    return Left("UPDATE_COMPLETE", events, [ami(1)], [snapshot(1)], an_id("ami", 1))


def failed_test(*, image_failed: bool = True, new_id: bool = True) -> Left:
    """After the first build, an update whose new image failed its test, rolled back: the stack
    returns to the first image, and removes what the failed build left. With `image_failed` false
    the image was built and the update failed elsewhere. With `new_id` false the failed image
    never showed an ID: only its recipe tells it from the first."""
    left, start = first_build(), 86400.0
    outcome, seconds = ("FAILED", FAILED_AFTER_SECONDS) if image_failed else ("COMPLETE", BUILD_SECONDS)
    end = start + seconds
    left.stack_status = "UPDATE_ROLLBACK_COMPLETE"
    left.events += [
        *_built(2, image_arn(1), start, seconds, outcome, new_id=new_id),
        of_the_stack("UPDATE_ROLLBACK_IN_PROGRESS", end + 20),
        event("UPDATE_IN_PROGRESS", image_arn(2) if new_id else image_arn(1), end + 30, build=1),
        event("UPDATE_COMPLETE", image_arn(1), end + 40, build=1),
        of_the_stack("UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS", end + 50),
        *([event(f"DELETE_{state}", image_arn(2), end + 60, build=2) for state in STATES] if new_id else []),
        of_the_stack("UPDATE_ROLLBACK_COMPLETE", end + 100),
    ]
    return left


def cancelled(*, new_id: bool) -> Left:
    """The same update, which failed at another resource: CloudFormation cancelled what it had begun
    of the image, and ends it as failed, with its own reason."""
    left = failed_test(new_id=new_id)
    (ended,) = [entry for entry in left.events if entry["ResourceStatus"] == "UPDATE_FAILED"]
    ended["ResourceStatusReason"] = identifying("reason", "Resource update cancelled")
    return left


def replacement() -> Left:
    """After the failed test and its revert, which changes nothing of the stack, an update that
    replaced the image and removed the first one with its snapshot."""
    left, start = failed_test(), 172800.0
    left.stack_status = "UPDATE_COMPLETE"
    left.events += [*_built(3, image_arn(1), start, BUILD_SECONDS), *_completed(start + BUILD_SECONDS + 30, 1)]
    left.images, left.snapshots, left.launched = [ami(3)], [snapshot(3)], an_id("ami", 3)
    # The deployment wrote a new version of the launch template and left the default one, which
    # names the first image, where it was.
    left.default = an_id("ami", 1)
    return left


def _describe_images(left: Left, **arguments: Any) -> dict[str, Any]:
    """The account's own AMIs, or, asked by ID, those among every AMI it may launch."""
    if "ImageIds" not in arguments:
        return {"Images": left.images if arguments.get("Owners") == ["self"] else [*left.images, *left.shared]}
    found = [image for image in [*left.images, *left.shared] if image["ImageId"] in arguments["ImageIds"]]
    if not found:
        message = identifying("reason", f"The image id '[{arguments['ImageIds'][0]}]' does not exist")
        raise ClientError({"Error": {"Code": "InvalidAMIID.NotFound", "Message": message}}, "DescribeImages")
    return {"Images": found}


def _describe_launch_template_versions(left: Left, *, Versions: list[str], **_: Any) -> dict[str, Any]:
    """The versions asked for, by `$Latest` or `$Default`: one version when no default was left behind."""
    latest_is_default = left.default is None
    named = {"$Latest": (left.launched, latest_is_default), "$Default": (left.default or left.launched, True)}
    return {
        "LaunchTemplateVersions": [
            {
                "LaunchTemplateId": an_id("lt", 1),
                "DefaultVersion": named[version][1],
                "LaunchTemplateData": {"ImageId": named[version][0]},
            }
            for version in Versions
        ]
    }


def _get_role(left: Left, *, RoleName: str) -> dict[str, Any]:
    if RoleName not in left.roles:
        message = identifying("reason", f"The role with name {RoleName} cannot be found in {arn('iam', 'root', '')}.")
        raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": message}}, "GetRole")
    return {"Role": {"RoleName": RoleName, "Arn": arn("iam", f"role/{RoleName}", "")}}


# What each service answers, by the SDK's name for the operation. A client has no other operation.
ANSWERS: dict[str, dict[str, Callable[..., dict[str, Any]]]] = {
    "cloudformation": {
        "describe_stacks": lambda left, **_: {
            "Stacks": [
                {
                    "StackName": s15.STACK,
                    "StackId": STACK_ID,
                    "StackStatus": left.stack_status,
                    "StackStatusReason": identifying("reason", "The following resource(s) failed to update: [Image]."),
                }
            ]
        },
        "describe_stack_events": lambda left, **_: {"StackEvents": left.events[::-1]},
        "list_stack_resources": lambda left, **_: {
            "StackResourceSummaries": [
                {"ResourceType": s15.IMAGE_TYPE, "PhysicalResourceId": image_arn(1)},
                {"ResourceType": s15.INFRASTRUCTURE_TYPE, "PhysicalResourceId": INFRASTRUCTURE},
            ]
        },
    },
    "imagebuilder": {
        "get_infrastructure_configuration": lambda left, *, infrastructureConfigurationArn: {
            "infrastructureConfiguration": {"arn": infrastructureConfigurationArn, "instanceProfileName": PROFILE}
        },
    },
    "ec2": {
        "describe_images": _describe_images,
        "describe_snapshots": lambda left, **_: {"Snapshots": left.snapshots},
        "describe_launch_template_versions": _describe_launch_template_versions,
    },
    "iam": {
        "get_role": _get_role,
        "get_instance_profile": lambda left, *, InstanceProfileName: {
            "InstanceProfile": {
                "InstanceProfileName": InstanceProfileName,
                "Roles": [{"RoleName": BUILD_ROLE, "Arn": arn("iam", f"role/{BUILD_ROLE}", "")}],
            }
        },
        "list_attached_role_policies": lambda left, *, RoleName: {
            "AttachedPolicies": [{"PolicyArn": policy} for policy in left.roles[RoleName]]
        },
    },
}


SDK_LOG = logging.getLogger("botocore.stand-in")


class Client:
    """Stands for the SDK's client of one service: it answers the operations of `ANSWERS` from
    what was left, in one page, and has no other. As the SDK does, it logs each answer it reads,
    and each failure with its text."""

    def __init__(self, service: str, left: Left) -> None:
        self.service, self.left = service, left

    def __getattr__(self, operation: str) -> Callable[..., dict[str, Any]]:
        if operation not in ANSWERS[self.service]:
            raise AttributeError(operation)

        def call(**arguments: Any) -> dict[str, Any]:
            self.left.calls.append((self.service, operation, arguments))
            try:
                if operation == self.left.fails:
                    raise self.left.fails_with(operation)
                answer = ANSWERS[self.service][operation](self.left, **arguments)
            except Exception:
                SDK_LOG.warning("The call failed.", exc_info=True)
                raise
            SDK_LOG.debug("Response body: %r", answer)
            self.left.answered.append(answer)
            return answer

        return call

    def get_paginator(self, operation: str) -> SimpleNamespace:
        self.left.paged.add((self.service, operation))
        call = getattr(self, operation)
        return SimpleNamespace(paginate=lambda **arguments: [call(**arguments)])


def git(checkout: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=checkout, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit, which holds a script under `spikes/`. No git variable of the
    caller (a hook sets several) and no user or system git configuration reaches it."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    path = tmp_path / "checkout"
    (path / "spikes").mkdir(parents=True)
    (path / "spikes" / "s15_image_build.py").write_text("# the script\n", encoding="utf-8")
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    return path


@dataclass
class Taken:
    """One run of the script: its exit status, what it printed, and what it left in the record."""

    status: int
    printed: str
    record: dict[str, Any] | None

    def run(self, label: str) -> dict[str, Any]:
        assert self.record is not None
        (run,) = [run for run in self.record["runs"] if run["run"] == label]
        return run

    def rows(self, label: str) -> dict[str, Any]:
        assert self.record is not None
        return {row["name"]: row["value"] for row in self.record.get("rows", []) if row["labels"] == {"run": label}}


@pytest.fixture
def take(checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Callable[..., Taken]:
    """Runs the script in the checkout, as the owner would, against what a deployment left."""
    measurements = s15.hosts_record._FORMAT

    def take(left: Left, *arguments: str) -> Taken:
        monkeypatch.setattr(boto3, "Session", lambda: SimpleNamespace(client=lambda service: Client(service, left)))
        status = s15.main(list(arguments), checkout=checkout)
        printed = capsys.readouterr()
        path = checkout / RECORD
        record = measurements.read(path.read_text(encoding="utf-8"))[0] if path.exists() else None
        return Taken(status, printed.out + printed.err, record)

    return take


def _ends_without_properties(left: Left) -> Left:
    """The same events, of which those that end a creation or an update carry no properties."""
    for entry in left.events:
        if entry["ResourceStatus"].endswith("_COMPLETE"):
            entry.pop("ResourceProperties", None)
    return left


def _beside_a_copied_image() -> Left:
    """The account also holds an AMI that is not the hosts', copied from elsewhere, and its snapshot."""
    left = replacement()
    left.images.append(ami(7, tagged=False))
    left.snapshots.append(snapshot_of_a_copy(7))
    return left


ABSENT = ("first-build", "--role-before-first-build", "absent")
COMMON = {"images": 1, "snapshots": 1, "launch_template_image_available": True, "service_linked_role": False}


@pytest.mark.parametrize(
    ("left", "arguments", "rows"),
    [
        (
            first_build,
            ABSENT,
            {
                "image_creation_failed": False,
                "image_creation_seconds": BUILD_SECONDS,
                "service_linked_role_before_first_build": False,
                "build_role_managed_policies": 0,
            },
        ),
        (
            failed_test,
            ("failed-test",),
            {
                "stack_update_rolled_back": True,
                "image_creation_failed": True,
                "image_creation_seconds": FAILED_AFTER_SECONDS,
            },
        ),
        (
            # The failed image never had an ID of its own: its recipe is what shows the creation.
            lambda: failed_test(new_id=False),
            ("failed-test",),
            {
                "stack_update_rolled_back": True,
                "image_creation_failed": True,
                "image_creation_seconds": FAILED_AFTER_SECONDS,
            },
        ),
        (
            # Nor do the events that end a creation or an update carry the resource's properties:
            # the recipe of the first image is the one its creation started with.
            lambda: _ends_without_properties(failed_test(new_id=False)),
            ("failed-test",),
            {
                "stack_update_rolled_back": True,
                "image_creation_failed": True,
                "image_creation_seconds": FAILED_AFTER_SECONDS,
            },
        ),
        (
            replacement,
            ("replacement",),
            {"image_creation_failed": False, "image_creation_seconds": BUILD_SECONDS, "image_replaced": True},
        ),
        (
            _beside_a_copied_image,
            ("replacement",),
            {"image_creation_failed": False, "image_creation_seconds": BUILD_SECONDS, "image_replaced": True},
        ),
    ],
    ids=[
        "first-build",
        "failed-test",
        "failed-test-with-no-new-id",
        "failed-test-with-no-new-id-and-ends-without-properties",
        "replacement",
        "replacement-beside-a-copied-image",
    ],
)
def test_a_run_passes_with_the_rows_its_column_gives(
    take: Callable[..., Taken], left: Callable[[], Left], arguments: tuple[str, ...], rows: dict[str, Any]
) -> None:
    taken = take(left(), *arguments)
    assert taken.status == 0
    assert taken.run(arguments[0])["verdict"] == "pass"
    # The run's rows, and no row of another run's column.
    assert taken.rows(arguments[0]) == COMMON | rows
    assert taken.record is not None and taken.record["verdict"] == "pass"


def _two_images() -> Left:
    left = replacement()
    left.images, left.snapshots = [ami(1), ami(3)], [snapshot(1), snapshot(3)]
    return left


def _snapshot_left_behind() -> Left:
    left = replacement()
    left.snapshots = [snapshot(1), snapshot(3)]
    return left


def _snapshot_of_a_deleted_copy() -> Left:
    """A snapshot stayed of an AMI that EC2 had copied, and that the account no longer holds."""
    left = replacement()
    left.snapshots.append(snapshot_of_a_copy(1))
    return left


def _deregistered_image_still_listed() -> Left:
    """The first image was deregistered and its snapshot stayed. EC2 still lists the AMI, as it
    does for a while, in the state of one that is gone."""
    left = _snapshot_left_behind()
    left.images = [{**ami(1), "State": "deregistered"}, ami(3)]
    return left


def _role_appeared() -> Left:
    left = first_build()
    left.roles[s15.SERVICE_LINKED_ROLE] = []
    return left


def _managed_policy() -> Left:
    left = first_build()
    left.roles[BUILD_ROLE] = [MANAGED]
    return left


def _only_the_default_version_s_image_left() -> Left:
    """One image and one snapshot stayed, of the default version, which no launch names."""
    left = replacement()
    left.images, left.snapshots = [ami(1)], [snapshot(1)]
    return left


def _launches_a_deleted_image() -> Left:
    left = replacement()
    left.launched = an_id("ami", 1)
    return left


@pytest.mark.parametrize(
    ("left", "arguments", "not_held"),
    [
        (_two_images, ("replacement",), {"images": 2, "snapshots": 2}),
        (_snapshot_left_behind, ("replacement",), {"snapshots": 2}),
        (_snapshot_of_a_deleted_copy, ("replacement",), {"snapshots": 2}),
        (_deregistered_image_still_listed, ("replacement",), {"snapshots": 2}),
        (lambda: failed_test(image_failed=False), ("failed-test",), {"image_creation_failed": False}),
        (_role_appeared, ABSENT, {"service_linked_role": True}),
        (_managed_policy, ABSENT, {"build_role_managed_policies": 1}),
        (_launches_a_deleted_image, ("replacement",), {"launch_template_image_available": False}),
        (_only_the_default_version_s_image_left, ("replacement",), {"launch_template_image_available": False}),
    ],
    ids=[
        "two-images",
        "snapshot-of-a-deleted-image",
        "snapshot-of-a-deleted-copied-image",
        "snapshot-of-a-deregistered-image-still-listed",
        "image-creation-did-not-fail",
        "role-appeared",
        "managed-policy",
        "launch-template-image-deleted",
        "only-the-default-version-s-image-left",
    ],
)
def test_a_run_fails_on_the_rows_that_do_not_hold(
    take: Callable[..., Taken], left: Callable[[], Left], arguments: tuple[str, ...], not_held: dict[str, object]
) -> None:
    taken = take(left(), *arguments)
    assert taken.status == 1
    assert taken.run(arguments[0])["verdict"] == "fail"
    # These rows, and no other, keep the run from passing.
    expected = s15.EXPECTED[arguments[0]]
    read = taken.rows(arguments[0])
    assert {
        name: read[name] for name, wanted in expected.items() if wanted is not None and read[name] != wanted
    } == not_held


@pytest.mark.parametrize("new_id", [True, False])
def test_what_cloudformation_cancelled_of_the_image_is_no_creation(take: Callable[..., Taken], new_id: bool) -> None:
    taken = take(cancelled(new_id=new_id), "failed-test")
    assert taken.run("failed-test")["verdict"] == "fail"
    # The most recent creation is still the first build: the stack did not fail with the test.
    rows = taken.rows("failed-test")
    assert (rows["image_creation_failed"], rows["image_creation_seconds"]) == (False, BUILD_SECONDS)


def _not_tagged() -> Left:
    left = first_build()
    left.images = [ami(1, tagged=False)]
    return left


def _of_another_account() -> Left:
    """The launch template names an AMI that another account shares with this one, which still
    owns the hosts' image."""
    left = first_build()
    left.shared, left.launched = [ami(9)], an_id("ami", 9)
    return left


def _deleted_by_a_later_update() -> Left:
    """An update built a new image, failed elsewhere and returned to the first image. A later
    update takes the image out of the stack and deletes the first one: it replaced nothing."""
    left, start = failed_test(image_failed=False), 172800.0
    left.stack_status = "UPDATE_COMPLETE"
    left.events += [of_the_stack("UPDATE_IN_PROGRESS", start), *_completed(start + 30, 1)]
    left.images, left.snapshots = [], []
    return left


@pytest.mark.parametrize(
    ("left", "arguments", "reason", "rows"),
    [
        (first_build, ("first-build", "--role-before-first-build", "present"), s15.ROLE_WAS_THERE, {}),
        # The stack as the failed test left it: its last creation of the image replaced none.
        (failed_test, ("replacement",), s15.NOT_REPLACED, {"image_replaced": False}),
        (lambda: failed_test(image_failed=False), ("replacement",), s15.NOT_REPLACED, {"image_replaced": False}),
        (_deleted_by_a_later_update, ("replacement",), s15.NOT_REPLACED, {"image_replaced": False}),
        (_not_tagged, ABSENT, s15.NOT_COUNTED, {"launch_template_image_available": True, "images": 0}),
        (_of_another_account, ABSENT, s15.NOT_COUNTED, {"launch_template_image_available": True, "images": 1}),
    ],
    ids=[
        "role-present-before",
        "no-image-replaced",
        "new-image-rolled-back",
        "old-image-deleted-by-a-later-update",
        "launch-template-image-not-counted",
        "launch-template-image-of-another-account",
    ],
)
def test_a_run_is_pending_when_it_proves_nothing(
    take: Callable[..., Taken],
    left: Callable[[], Left],
    arguments: tuple[str, ...],
    reason: str,
    rows: dict[str, object],
) -> None:
    taken = take(left(), *arguments)
    assert taken.status == 1
    run = taken.run(arguments[0])
    assert (run["verdict"], run["reason"]) == ("pending", reason)
    # The reading is whole: its rows are recorded.
    read = taken.rows(arguments[0])
    assert set(read) == set(s15.EXPECTED[arguments[0]])
    assert {name: read[name] for name in rows} == rows


@pytest.mark.parametrize("error", [refused, unreadable])
def test_a_failed_call_is_pending_and_printed_as_its_class(
    take: Callable[..., Taken], error: Callable[[str], Exception]
) -> None:
    left = replacement()
    left.fails, left.fails_with = "describe_snapshots", error
    taken = take(left, "replacement")
    assert taken.status == 1
    run = taken.run("replacement")
    assert (run["verdict"], run["reason"]) == ("pending", s15.CALL_FAILED)
    assert taken.rows("replacement") == {}
    assert f"a call to AWS failed: {type(error('')).__name__}\n" in taken.printed
    assert DENIED not in taken.printed and "AccessDenied" not in taken.printed


def test_events_that_show_no_creation_of_the_image_are_pending(take: Callable[..., Taken]) -> None:
    left = first_build()
    left.events = [entry for entry in left.events if entry["ResourceType"] != s15.IMAGE_TYPE]
    run = take(left, *ABSENT).run("first-build")
    assert (run["verdict"], run["reason"]) == ("pending", s15.NOT_READ)

    # An update of the image that failed with no new image and no other recipe is not known to be
    # a creation.
    left = first_build()
    left.events += [
        of_the_stack("UPDATE_IN_PROGRESS", 86380),
        event("UPDATE_IN_PROGRESS", image_arn(1), 86400, build=1),
        event("UPDATE_FAILED", image_arn(1), 86460, build=1),
    ]
    left.stack_status = "UPDATE_ROLLBACK_COMPLETE"
    run = take(left, "failed-test").run("failed-test")
    assert (run["verdict"], run["reason"]) == ("pending", s15.NOT_READ)


def test_a_later_run_replaces_the_run_of_its_label(take: Callable[..., Taken]) -> None:
    take(first_build(), *ABSENT)
    take(failed_test(image_failed=False), "failed-test")
    taken = take(failed_test(), "failed-test")
    assert taken.record is not None
    assert [(run["run"], run["verdict"]) for run in taken.record["runs"]] == [
        ("first-build", "pass"),
        ("failed-test", "pass"),
    ]
    assert taken.rows("failed-test")["image_creation_failed"] is True
    assert taken.record["verdict"] == "pass"


def test_it_does_not_start_with_uncommitted_spikes_or_without_the_owner_s_reading(
    take: Callable[..., Taken], checkout: Path
) -> None:
    # `first-build` without the reading of step 5, and the reading given to another run.
    for arguments in (("first-build",), ("replacement", "--role-before-first-build", "absent")):
        left = replacement()
        taken = take(left, *arguments)
        assert (taken.status, left.calls, taken.record) == (2, [], None)

    (checkout / "spikes" / "s15_image_build.py").write_text("# changed\n", encoding="utf-8")
    left = first_build()
    taken = take(left, *ABSENT)
    assert (taken.status, left.calls, taken.record) == (2, [], None)
    assert "not started" in taken.printed


def test_every_call_is_a_read_the_sdk_has(take: Callable[..., Taken]) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    paged: set[tuple[str, str]] = set()
    for left, arguments in (
        (first_build(), ABSENT),
        (failed_test(), ("failed-test",)),
        (replacement(), ("replacement",)),
    ):
        assert take(left, *arguments).status == 0
        calls += left.calls
        paged |= left.paged
    another = _of_another_account()  # the one reading that asks for an AMI by its ID
    take(another, *ABSENT)
    calls += another.calls
    assert {service for service, _, _ in calls} == {"cloudformation", "imagebuilder", "ec2", "iam"}

    # botocore's own description of each service, which it holds as files: no client is made.
    models = botocore.session.Session()
    for service, operation, arguments in calls:
        assert operation.split("_")[0] in ("describe", "list", "get"), operation
        model = models.get_service_model(service)
        (name,) = [name for name in model.operation_names if xform_name(name) == operation]
        validate_parameters(arguments, model.operation_model(name).input_shape)
        if (service, operation) in paged:  # the SDK has a paginator for what is read in pages
            models.get_paginator_model(service).get_paginator(name)

    # Each is asked of the hosts stack, and of the launch template by its fixed name.
    assert {arguments["StackName"] for service, _, arguments in calls if service == "cloudformation"} == {"Rhi-Hosts"}
    assert {"LaunchTemplateName": "rhi-host", "Versions": ["$Latest"]} in [arguments for _, _, arguments in calls]
    # AMIs are the account's own, or the one the launch template names: never every AMI there is.
    asked_for = [arguments for _, operation, arguments in calls if operation == "describe_images"]
    assert {"ImageIds": [another.launched]} in asked_for
    assert all(arguments.get("Owners") == ["self"] or "ImageIds" in arguments for arguments in asked_for)

    # Only the run that needs the build role reads it, and only `failed-test` reads the stack's status.
    def asked(left: Left) -> set[str]:
        return {operation for _, operation, _ in left.calls}

    left = replacement()
    take(left, "replacement")
    assert asked(left).isdisjoint({"describe_stacks", "list_stack_resources", "get_instance_profile"})


def test_nothing_identifying_is_printed(
    take: Callable[..., Taken], checkout: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    failing = [replacement(), replacement(), _launches_a_deleted_image()]
    failing[0].fails = "describe_stack_events"
    failing[1].fails, failing[1].fails_with = "describe_launch_template_versions", unreadable
    lefts = [first_build(), _role_appeared(), failed_test(), replacement(), _two_images(), *failing]
    runs = [ABSENT, ABSENT, ("failed-test",), *[("replacement",)] * 5]
    written = ""
    for left, arguments in zip(lefts, runs, strict=True):
        written += take(left, *arguments).printed
        written += (checkout / RECORD).read_text(encoding="utf-8")
    # The SDK logs what it reads and what it fails on: none of it is logged while the script
    # reads, and logging is as it was once the script is done.
    SDK_LOG.warning("logged after the runs")
    assert caplog.messages == ["logged after the runs"]
    written += caplog.text

    # The stand-ins did hold something of each kind, and gave it to the script.
    given = repr([left.answered for left in lefts]) + DENIED
    assert all(any(text in given for text in texts) for texts in IDENTIFYING.values())
    assert [text for texts in IDENTIFYING.values() for text in texts if text in written] == []
    # Nor a part of one: no ID's or ARN's own text, whatever surrounds it.
    assert not any(mark in written for mark in ("ami-", "snap-", "arn:", "123456789012", "Resource handler"))


# The script as the owner runs it, with the SDK as it is pinned, which sends nothing: its first
# request, for the role's credentials, fails as `RuntimeError`.
OFFLINE = """
import sys
from pathlib import Path
from botocore.httpsession import URLLib3Session
import s15_image_build as s15

def send(*_, **__):
    raise RuntimeError

URLLib3Session.send = send
sys.exit(s15.main(["failed-test"], checkout=Path(sys.argv[1])))
"""
CODE = "135790"


@pytest.mark.parametrize("terminal", [True, False])
def test_the_code_of_an_mfa_device_is_asked_in_its_own_words_and_only_hidden(
    checkout: Path, tmp_path: Path, terminal: bool
) -> None:
    """A profile that assumes a role with an MFA device makes the SDK ask for the code before its
    first request. The script runs in a session of its own, whose terminal is one the test holds
    the other end of, or which has none."""
    device = arn("iam", "mfa/owner", region="")
    configuration = tmp_path / "config"
    configuration.write_text(
        "[profile owner]\n"
        "region = eu-west-1\n"
        f"role_arn = {arn('iam', 'role/owner', region='')}\n"
        f"mfa_serial = {device}\n"
        "source_profile = keys\n"
        "[profile keys]\n"
        "aws_access_key_id = example\n"
        "aws_secret_access_key = example\n",
        encoding="utf-8",
    )
    environment = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    environment |= {
        "AWS_CONFIG_FILE": str(configuration),
        "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "AWS_PROFILE": "owner",
        "AWS_EC2_METADATA_DISABLED": "true",
        "BOTO_CONFIG": os.devnull,
        "PYTHONPATH": os.pathsep.join([str(REPO / "spikes"), environment.get("PYTHONPATH", "")]),
    }
    # The test keeps its own hold on the script's end of the terminal, which is otherwise closed,
    # and unreadable, between the moments the script holds it.
    ours, theirs = pty.openpty()

    def take_the_terminal() -> None:
        fcntl.ioctl(theirs, termios.TIOCSCTTY, 0)

    script = subprocess.Popen(
        [sys.executable, "-Walways", "-c", OFFLINE, str(checkout)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
        start_new_session=True,
        preexec_fn=take_the_terminal if terminal else None,  # noqa: PLW1509 - it only takes the terminal
    )
    try:
        shown = b""
        while terminal and s15.MFA_PROMPT.encode() not in shown:  # the terminal hides what follows the prompt
            assert select.select([ours], [], [], 60)[0]
            shown += os.read(ours, 1024)
        if terminal:
            os.write(ours, f"{CODE}\n".encode())
        printed, errors = script.communicate(f"{CODE}\n", timeout=60)
        while select.select([ours], [], [], 0)[0]:
            shown += os.read(ours, 1024)
    finally:
        script.kill()
        script.communicate()
        os.close(ours)
        os.close(theirs)
    written = printed + errors + shown.decode() + (checkout / RECORD).read_text(encoding="utf-8")

    # Asked, the SDK went on to its first request. Not asked, the script said so and made none. The
    # run is pending either way, and nothing but the script's sentences is printed: no warning of
    # Python's, with the path of its file, and neither the device nor the code.
    assert script.returncode == 1
    assert errors == ""
    said = "a call to AWS failed: RuntimeError" if terminal else s15.NO_TERMINAL
    assert f"{said}\nverdict: pending ({s15.CALL_FAILED})\n" in printed
    assert shown.decode().strip() == (s15.MFA_PROMPT.strip() if terminal else "")
    assert not any(mark in written for mark in (CODE, device, "arn:", "123456789012", "mfa/", "Warning", str(REPO)))


def test_the_names_it_reads_by_are_the_stack_s() -> None:
    def constant(module: str, name: str) -> object:
        """A module's constant, read from its source: importing the module would start the CDK."""
        tree = ast.parse((REPO / "src" / "rhi" / "hosts" / module).read_text(encoding="utf-8"))
        (assigned,) = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and [ast.unparse(target) for target in node.targets] == [name]
        ]
        return ast.literal_eval(assigned)

    assert s15.RECIPE == constant("image.py", "NAME")
    assert s15.LAUNCH_TEMPLATE == constant("launch_template.py", "LAUNCH_TEMPLATE_NAME")


def test_the_record_holds_the_script_s_pass_condition_and_keeps_its_prose(
    take: Callable[..., Taken], checkout: Path
) -> None:
    committed = (REPO / RECORD).read_text(encoding="utf-8")
    front, prose = s15.hosts_record._FORMAT.read(committed)
    assert (front["id"], front["pass_condition"]) == (s15.SPIKE.id, s15.SPIKE.pass_condition)

    # The owner's run goes into the record as it is committed, whose prose stays.
    (checkout / RECORD).parent.mkdir(parents=True)
    (checkout / RECORD).write_text(committed, encoding="utf-8")
    taken = take(first_build(), *ABSENT)
    assert taken.run("first-build")["verdict"] == "pass"
    assert (checkout / RECORD).read_text(encoding="utf-8").endswith(prose)
    assert "## Running it" in prose


def test_help_needs_no_credentials() -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    ran = subprocess.run(
        [sys.executable, str(REPO / "spikes" / "s15_image_build.py"), "--help"],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0
    assert "first-build" in ran.stdout
