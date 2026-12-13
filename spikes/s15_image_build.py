"""Spike S15: what a deployment does when the hosts' image builds, fails its test and is replaced
(agent hosts design, sections 4.2, 10 and 12; evidence E39).

The hosts' image is a resource of the hosts stack, built and tested by EC2 Image Builder when the
stack creates it (`src/rhi/hosts/image.py`). The design reads from the resource provider's source,
not from its documentation, that the stack waits for the build and fails with it. This spike asks
it under the pipeline's bounded deployment role. **Pass:** the stack fails with the test and the
previous image stays; after the cleanup, one image and one snapshot; no service-linked role
appears; the time is recorded. The cleanup is the sweeper's (`services/hosts/rhi_hosts/images.py`):
once the hosts stack has settled, it removes each AMI of the hosts' recipe that the launch
template's latest version does not name, with its snapshots, so `failed-test` and `replacement`
are read once the sweeper has run after the stack settled.

**How it runs.** The deployments are the pipeline's, so they are the owner's acts, merges of pull
requests. This script only reads what each left, with the owner's own credentials, from a
checkout:

    uv run --locked python spikes/s15_image_build.py first-build --role-before-first-build absent
    uv run --locked python spikes/s15_image_build.py failed-test
    uv run --locked python spikes/s15_image_build.py replacement

`first-build` is read after the deployment that first builds the image, and before any other
change to a file of the image; `failed-test` after a pull request that makes the image's test fail
was merged and its execution failed; `replacement` after a pull request that changes a file of the
image was merged and deployed. The record's prose gives the procedure
(`docs/measurements/s15.md`, "Running it"). `first-build` needs the owner's reading of the design's
section 8.6, step 5: whether the account held Image Builder's service-linked role before the first
build, `present` or `absent`. It does not start without it.

The script writes nothing to AWS and launches nothing: every call is a describe, a list or a get.
It does not start while a file under `spikes/` holds an uncommitted change
(`hosts_record.require_committed`), since the run is recorded with the checkout's commit.

**What it reads.** A run reads the rows `EXPECTED` gives it, and no other:

- `stack_update_rolled_back`: the status of the stack `STACK` is that of an update rolled back.
- `image_creation_failed`, `image_creation_seconds`, `image_replaced`: from the stack's events of
  the image resource, found by its type (`creations`). A creation is what the events show between
  the resource's first `CREATE_IN_PROGRESS` or `UPDATE_IN_PROGRESS` and the `COMPLETE` or `FAILED`
  that ends it, when the resource is created, when a physical ID that no earlier event carried
  appears, or when it failed and its events' properties name another recipe than the one the
  resource holds: the recipe is fixed at creation, so another recipe is another image, and one
  that is refused may never have had an ID. An event need not carry properties: the recipe the
  resource holds is the last one that the events of the attempt that left its image named. An
  update in place and a rollback's return to the previous image are no creation: neither is
  anything of the image's that begins while the stack rolls back. Nor is what CloudFormation
  cancelled, because another resource of the update failed: its event is a `FAILED` one whose
  status reason is `CANCELLED`, the one use the script makes of a status reason, and the creation
  before it stays the most recent one. An update that failed with no new ID and no other recipe in
  its events is not told apart from a creation: when it is the last thing the events show of the
  image, the reading is not measured. The seconds are from the first of those events to the last:
  the build, or the wait until it failed. The image was replaced when the most recent creation
  completed while the resource held an earlier image, and that image was deleted in the same
  update: in the cleanup the stack's own events open with `CLEANUP`, before any other event of the
  stack's. A rollback, the update's end or a later update is such an event, so what a later update
  deletes replaces nothing. The shape of these events is from memory, as the tag is: the owner's
  runs are its first test.
- `images`: the AMIs the account owns whose tag `TAG` names an image of the hosts' recipe, by the
  start of the recipe's name (`RECIPE`). EC2 goes on listing an AMI for a while after it is
  deregistered, in the state `DEREGISTERED`: such an entry is an AMI that no longer exists, in
  this row and in the two after it. The tag is the one Image Builder gives the AMIs it makes;
  its key is from memory, so a reading in which the launch template's AMI is available and is not
  among the counted ones is not measured.
- `snapshots`: the snapshots the account owns that are behind those AMIs, and those whose
  description, as EC2 writes it for an image's snapshot (`SNAPSHOT_OF`), names an AMI that the
  account does not hold. EC2 writes one description for the snapshot of an image it makes from an
  instance, and another for the snapshot of an image it copies, which names the copy, the image
  it was copied from and that image's snapshot: the snapshot is the copy's.
- `launch_template_image_available`: the AMI that the latest version (`LATEST`) of the launch
  template `LAUNCH_TEMPLATE` names is available: every launch names the latest version, and a
  deployment that builds an image writes a new version and leaves the default one where it was,
  so the image the cleanup keeps is the latest version's. It is available whether it is one of
  the account's or another account's that the account may launch: the first is read among the
  account's own, the second by its ID.
- `service_linked_role_before_first_build`: the owner's reading, as it was given.
- `service_linked_role`: IAM holds the role `SERVICE_LINKED_ROLE`.
- `build_role_managed_policies`: the managed policies attached to the roles of the instance
  profile that the stack's infrastructure configuration names.

**The verdict** of a run, in this order:

1. `pending` when a call failed, which is anything the reading raised, the SDK's errors and an
   answer it could not read alike; when the reading is not measured as above; or when the stack's
   resources or events do not hold what a row is read from (`NotMeasured`);
2. `pending` when the role was present before the first build: an account that held it proves
   nothing (section 4.2);
3. `pending`, for `replacement`, when no image was replaced;
4. `pass` when each row holds what `EXPECTED` gives the run;
5. `fail` otherwise.

The run is written to the record with `hosts_record.record_run`, and takes the place of an earlier
run of its label. A reading that is not whole, the first case, is written with no row.

**What is printed** (section 10): the sentences of this file, counts, seconds and outcomes. No ID,
ARN, name or status reason, and no other text of AWS's, reaches the terminal, a log or the record:
whatever the reading raises is printed as the name of its class, with no message and no traceback,
and the record holds one of `REASONS`. The SDK writes what it sends, receives and fails on to
Python's logging, and Python prints a warning with the path of the file that gave it, so logging
and warnings are off while the script reads (`_quiet`). The SDK also asks for the code of an MFA
device, when the owner's profile assumes a role with one, in a sentence that names the device by
its ARN: the script asks in its own words instead (`_ask_in_its_own_words`), and only where the
code is not shown as it is typed. With no terminal to ask on, it asks nothing, reads nothing from
its standard input and says so in a sentence of its own (`NO_TERMINAL`): no call is made, and the
run is pending as one whose call failed.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import re
import sys
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import boto3
from boto3.session import Session as SdkSession
from botocore.exceptions import ClientError

import hosts_record
from hosts_record import Refused, Row, Spike

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

FIRST_BUILD, FAILED_TEST, REPLACEMENT = "first-build", "failed-test", "replacement"
PRESENT, ABSENT = "present", "absent"

# The hosts stack: the stack `Hosts` of the stage `Rhi` (`app.py`, `src/rhi/stage.py`).
STACK = "Rhi-Hosts"
# The status of a stack whose last update failed and was rolled back.
ROLLED_BACK = "UPDATE_ROLLBACK_COMPLETE"
STACK_TYPE = "AWS::CloudFormation::Stack"
# The stack's status while a successful update deletes what it replaced. The stack's next event
# ends the update.
CLEANUP = "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
IMAGE_TYPE = "AWS::ImageBuilder::Image"
# The version of the launch template that every launch names.
LATEST = "$Latest"
# The property of the image resource that names its recipe, in the properties an event carries.
RECIPE_PROPERTY = "ImageRecipeArn"
INFRASTRUCTURE_TYPE = "AWS::ImageBuilder::InfrastructureConfiguration"
# The launch template's fixed name (`rhi.hosts.launch_template.LAUNCH_TEMPLATE_NAME`).
LAUNCH_TEMPLATE = "rhi-host"
# What the name of the hosts' recipe starts with (`rhi.hosts.image.NAME`); a SHA-256 follows.
RECIPE = "rhi-hosts-image"
# The tag Image Builder gives an AMI it makes. Its value is the ARN of the image, which holds the
# recipe's name after `image/`.
TAG = "Ec2ImageBuilderArn"
OF_THE_RECIPE = re.compile(rf"arn:[^:]+:imagebuilder:[^:]*:[^:]*:image/{RECIPE}-[0-9a-f]{{64}}/.+")
# The status reason of the event with which CloudFormation ends, as failed, what it cancelled of a
# resource because another resource of the update failed.
CANCELLED = re.compile(r"Resource (creation|update) cancelled\.?", re.IGNORECASE)
# The descriptions EC2 gives the snapshot of an image, each with the image the snapshot is of: an
# image it makes from an instance, and the copy it makes of an image.
SNAPSHOT_OF = (
    re.compile(r"Created by CreateImage\(i-[0-9a-f]+\) for (ami-[0-9a-f]+)\b.*"),
    re.compile(r"Copied for DestinationAmi (ami-[0-9a-f]+) from SourceAmi ami-[0-9a-f]+\b.*"),
)
# The state in which EC2 still lists, for a while, an AMI that was deregistered.
DEREGISTERED = "deregistered"
SERVICE_LINKED_ROLE = "AWSServiceRoleForImageBuilder"
# The code of IAM's error for a role it does not hold.
NO_SUCH_ROLE = "NoSuchEntity"
# The codes of EC2's error for an AMI that is not there, or no longer.
NO_SUCH_IMAGE = ("InvalidAMIID.NotFound", "InvalidAMIID.Unavailable")
# What the script asks in place of the SDK's own prompt for the code of an MFA device.
MFA_PROMPT = "MFA code: "
# What the script prints when it has no terminal on which the code is not shown as it is typed.
NO_TERMINAL = "the code of an MFA device was not asked: there is no terminal that hides it"

# What each run's pass needs of each row it reads. `None` is a row that is recorded, whatever it is.
EXPECTED: Mapping[str, Mapping[str, bool | int | None]] = {
    FIRST_BUILD: {
        "image_creation_failed": False,
        "image_creation_seconds": None,
        "images": 1,
        "snapshots": 1,
        "launch_template_image_available": True,
        "service_linked_role_before_first_build": False,
        "service_linked_role": False,
        "build_role_managed_policies": 0,
    },
    FAILED_TEST: {
        "stack_update_rolled_back": True,
        "image_creation_failed": True,
        "image_creation_seconds": None,
        "images": 1,
        "snapshots": 1,
        "launch_template_image_available": True,
        "service_linked_role": False,
    },
    REPLACEMENT: {
        "image_creation_failed": False,
        "image_creation_seconds": None,
        "image_replaced": True,
        "images": 1,
        "snapshots": 1,
        "launch_template_image_available": True,
        "service_linked_role": False,
    },
}
# The unit of each row that is a number.
UNITS = {"image_creation_seconds": "s", "images": "count", "snapshots": "count", "build_role_managed_policies": "count"}

CALL_FAILED = "A call to AWS failed."
NOT_READ = "The stack's resources or events did not hold what a row is read from."
NOT_COUNTED = "The launch template's image is available and is not among the counted images."
ROLE_WAS_THERE = "The account held Image Builder's service-linked role before the first build."
NOT_REPLACED = "No image was replaced."
REASONS = (CALL_FAILED, NOT_READ, NOT_COUNTED, ROLE_WAS_THERE, NOT_REPLACED)

SPIKE = Spike(
    "S15",
    "The stack fails with the test and the previous image stays; after the cleanup, one image and one "
    "snapshot; no service-linked role appears; the time is recorded",
    reasons=REASONS,
)


class NotMeasured(Exception):
    """The stack's resources or events do not hold what a row is read from."""


class NoTerminal(Exception):
    """There is no terminal on which the code of an MFA device is not shown as it is typed."""


@dataclass(frozen=True)
class Creation:
    """One creation of the image resource, as the stack's events show it."""

    failed: bool
    seconds: float
    # Whether it replaced an image the resource had, and an event after it shows that image deleted.
    replaced: bool


def _pages(client: Any, operation: str, key: str, **arguments: Any) -> Iterator[Any]:
    """Every entry under `key` in the pages of a read."""
    for page in client.get_paginator(operation).paginate(**arguments):
        yield from page.get(key, [])


def _of_the_stack(event: Mapping[str, Any]) -> bool:
    """Whether an event is the stack's own, which says where an update starts, rolls back and ends."""
    return event.get("ResourceType") == STACK_TYPE and event.get("LogicalResourceId") == STACK


def _recipe(event: Mapping[str, Any]) -> str | None:
    """The recipe that the properties of an event of the image name, when it carries them."""
    try:
        properties = json.loads(event.get("ResourceProperties") or "{}")
    except ValueError:
        return None
    named = properties.get(RECIPE_PROPERTY) if isinstance(properties, dict) else None
    return named if isinstance(named, str) and named else None


def _deleted_in_the_update(later: Sequence[Mapping[str, Any]], image: str) -> bool:
    """Whether the events after a creation show the image it replaced deleted in the same update:
    in its cleanup, before any other event of the stack's own."""
    for event in later:
        status = event.get("ResourceStatus")
        if _of_the_stack(event):
            if status != CLEANUP:
                return False
        elif (
            event.get("ResourceType") == IMAGE_TYPE
            and status == "DELETE_COMPLETE"
            and event.get("PhysicalResourceId") == image
        ):
            return True
    return False


def creations(events: Sequence[Mapping[str, Any]]) -> list[Creation | None]:
    """The creations of the image resource that ended, oldest first, from the stack's events,
    oldest first. `None` stands for an update that failed with no new physical ID and no other
    recipe in its events, which may be a creation and may not. What CloudFormation cancelled is
    not among them."""
    found: list[Creation | None] = []
    known: set[str] = set()  # the physical IDs the events have carried so far
    current = ""  # the image the resource holds: the one its last completed creation or update left
    recipe: str | None = None  # the recipe of that image, when the events gave it
    start: datetime | None = None
    fresh: set[str] = set()  # the physical IDs that the attempt was the first to show
    attempted: str | None = None  # the recipe that the attempt's events named last
    other_recipe = False  # the attempt's events named another recipe than the image's
    rolling_back = undoing = False  # the stack is undoing an update, and was when the attempt began
    for index, event in enumerate(events):
        status = event.get("ResourceStatus", "")
        if _of_the_stack(event):
            rolling_back = "ROLLBACK_IN_PROGRESS" in status
            continue
        if event.get("ResourceType") != IMAGE_TYPE:
            continue
        physical, at, named = event.get("PhysicalResourceId", ""), event["Timestamp"], _recipe(event)
        action, _, outcome = status.partition("_")
        if action in ("CREATE", "UPDATE"):
            if outcome == "IN_PROGRESS" and start is None:
                start, fresh, attempted, other_recipe, undoing = at, set(), None, False, rolling_back
            if physical and physical not in known:
                fresh.add(physical)
            attempted = named or attempted
            other_recipe = other_recipe or (named is not None and recipe is not None and named != recipe)
            if outcome in ("COMPLETE", "FAILED") and start is not None:
                failed = outcome == "FAILED"
                cancelled = failed and bool(CANCELLED.fullmatch((event.get("ResourceStatusReason") or "").strip()))
                # A creation that completed left an image of its own. One that failed may have shown
                # no more than its recipe. What began while the stack rolled back is neither, and
                # nor is what CloudFormation cancelled for the failure of another resource.
                made = bool(fresh or other_recipe) if failed else physical in fresh
                if not cancelled and (action == "CREATE" or (made and not undoing)):
                    replaced = not failed and bool(current) and _deleted_in_the_update(events[index + 1 :], current)
                    found.append(Creation(failed, (at - start).total_seconds(), replaced))
                elif failed and not cancelled and not undoing:
                    found.append(None)
                start = None
            if outcome == "COMPLETE":
                # The event that ends an attempt need not carry properties: the image's recipe is
                # the one the attempt named. An attempt that named none left the recipe as it was
                # if the image is the same, and left an image whose recipe the events do not give
                # otherwise.
                if attempted is not None or physical != current:
                    recipe = attempted
                current, attempted = physical, None
        elif status == "DELETE_COMPLETE" and physical == current:
            current, recipe = "", None
        if physical:
            known.add(physical)
    return found


def _most_recent_creation(cloudformation: Any) -> Creation:
    # CloudFormation gives a stack's events newest first.
    events = list(_pages(cloudformation, "describe_stack_events", "StackEvents", StackName=STACK))[::-1]
    found = creations(events)
    if not found or found[-1] is None:
        raise NotMeasured
    return found[-1]


def _build_role_managed_policies(cloudformation: Any, imagebuilder: Any, iam: Any) -> int:
    resources = _pages(cloudformation, "list_stack_resources", "StackResourceSummaries", StackName=STACK)
    configurations = [
        resource["PhysicalResourceId"] for resource in resources if resource.get("ResourceType") == INFRASTRUCTURE_TYPE
    ]
    if len(configurations) != 1:
        raise NotMeasured
    held = imagebuilder.get_infrastructure_configuration(infrastructureConfigurationArn=configurations[0])
    profile = iam.get_instance_profile(InstanceProfileName=held["infrastructureConfiguration"]["instanceProfileName"])
    roles = [role["RoleName"] for role in profile["InstanceProfile"]["Roles"]]
    if not roles:
        raise NotMeasured
    return sum(
        1 for role in roles for _ in _pages(iam, "list_attached_role_policies", "AttachedPolicies", RoleName=role)
    )


def _service_linked_role(iam: Any) -> bool:
    try:
        iam.get_role(RoleName=SERVICE_LINKED_ROLE)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == NO_SUCH_ROLE:
            return False
        raise
    return True


def _available(ec2: Any, image: str | None, owned: Sequence[Mapping[str, Any]]) -> bool:
    """Whether an AMI is available: one of the account's own, as it was read with them, or, by its
    ID, another account's that the account may launch."""
    if not image:
        return False
    held = [entry for entry in owned if entry.get("ImageId") == image]
    if not held:
        try:
            # An AMI of the account's that was deregistered is still answered for a while, in that
            # state, which is not `available`.
            held = ec2.describe_images(ImageIds=[image])["Images"]
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in NO_SUCH_IMAGE:
                return False
            raise
    return any(entry.get("ImageId") == image and entry.get("State") == "available" for entry in held)


def read(run: str, session: Any, role_before: bool | None) -> tuple[dict[str, bool | float], bool]:
    """The rows of a run, by their names, and whether the reading is measured: false when the
    launch template's AMI is available and is not among the counted ones."""
    wanted = EXPECTED[run]
    _ask_in_its_own_words(session)
    cloudformation, ec2, iam = (session.client(service) for service in ("cloudformation", "ec2", "iam"))
    rows: dict[str, bool | float] = {}

    if "stack_update_rolled_back" in wanted:
        (stack,) = cloudformation.describe_stacks(StackName=STACK)["Stacks"]
        rows["stack_update_rolled_back"] = stack["StackStatus"] == ROLLED_BACK

    creation = _most_recent_creation(cloudformation)
    rows["image_creation_failed"] = creation.failed
    rows["image_creation_seconds"] = round(creation.seconds, 1)
    if "image_replaced" in wanted:
        rows["image_replaced"] = creation.replaced

    # The AMIs the account holds: EC2 still lists one that was deregistered, which no longer exists.
    owned = [
        image
        for image in _pages(
            ec2, "describe_images", "Images", Owners=["self"], IncludeDeprecated=True, IncludeDisabled=True
        )
        if image.get("State") != DEREGISTERED
    ]
    counted = [
        image
        for image in owned
        if any(tag.get("Key") == TAG and OF_THE_RECIPE.fullmatch(tag.get("Value", "")) for tag in image.get("Tags", []))
    ]
    rows["images"] = len(counted)

    behind = {
        mapping.get("Ebs", {}).get("SnapshotId")
        for image in counted
        for mapping in image.get("BlockDeviceMappings", [])
    }
    held = {image["ImageId"] for image in owned}
    rows["snapshots"] = 0
    for snapshot in _pages(ec2, "describe_snapshots", "Snapshots", OwnerIds=["self"]):
        description = snapshot.get("Description", "")
        of = [named.group(1) for named in (written.fullmatch(description) for written in SNAPSHOT_OF) if named]
        if snapshot["SnapshotId"] in behind or any(image not in held for image in of):
            rows["snapshots"] += 1

    versions = ec2.describe_launch_template_versions(LaunchTemplateName=LAUNCH_TEMPLATE, Versions=[LATEST])
    if len(versions["LaunchTemplateVersions"]) != 1:
        raise NotMeasured
    launched = versions["LaunchTemplateVersions"][0]["LaunchTemplateData"].get("ImageId")
    available = _available(ec2, launched, owned)
    rows["launch_template_image_available"] = available
    measured = not available or any(image["ImageId"] == launched for image in counted)

    if role_before is not None:
        rows["service_linked_role_before_first_build"] = role_before
    rows["service_linked_role"] = _service_linked_role(iam)
    if "build_role_managed_policies" in wanted:
        rows["build_role_managed_policies"] = _build_role_managed_policies(
            cloudformation, session.client("imagebuilder"), iam
        )
    return {name: rows[name] for name in wanted}, measured


def verdict_of(run: str, rows: Mapping[str, bool | float], measured: bool) -> tuple[str, str | None]:
    """The verdict of a run whose reading is whole, and the reason of a pending one."""
    if not measured:
        return "pending", NOT_COUNTED
    if rows.get("service_linked_role_before_first_build"):
        return "pending", ROLE_WAS_THERE
    if run == REPLACEMENT and not rows["image_replaced"]:
        return "pending", NOT_REPLACED
    held = all(want is None or rows[name] == want for name, want in EXPECTED[run].items())
    return ("pass" if held else "fail"), None


def _shown(value: bool | float) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    return str(value) if isinstance(value, int) else f"{value:.1f}"


def _mfa_code(_: str) -> str:
    """Asks for the code of an MFA device in this file's words, whatever sentence the SDK gives,
    on a terminal that does not show it. Where there is none, Python would warn, with the path of
    its own file, and read the code from the standard input, shown as it is typed: the warning is
    taken as the refusal it is, before anything is asked or read."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(MFA_PROMPT)
        except getpass.GetPassWarning:
            raise NoTerminal from None


def _ask_in_its_own_words(session: Any) -> None:
    """Replaces the SDK's prompt for the code of an MFA device, in a session of the SDK's, before
    the session resolves its credentials. A profile that assumes a role with `mfa_serial` makes
    the SDK ask for the code on the terminal, in a sentence that names the device: by its ARN, for
    a virtual one. The SDK gives its provider the prompt when it builds it and offers no setting
    for it, so the provider's own attribute is set. `tests/unit/spikes/test_s15.py` holds this
    against the SDK that is pinned. A session that is not the SDK's, a test's, has no prompt."""
    if isinstance(session, SdkSession):
        resolver = session._session.get_component("credential_provider")
        resolver.get_provider("assume-role")._prompter = _mfa_code


@contextmanager
def _quiet() -> Generator[None]:
    """Turns Python's logging and its warnings off, whatever their configuration, and back to what
    they were: the SDK logs what it sends and receives, and the errors it meets with their text,
    and a warning is printed with the path of the file that gave it."""
    was = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield
    finally:
        logging.disable(was)


def main(arguments: Sequence[str] | None = None, *, checkout: Path = hosts_record.REPO) -> int:
    """Reads one run and records it: 0 when it passed, 1 when it failed or is pending, 2 when the
    script did not start or the record refused the run."""
    parser = argparse.ArgumentParser(
        description="Spike S15: reads what a deployment of the hosts' image left, and records the run. "
        "It writes nothing to AWS.",
    )
    parser.add_argument("run", choices=list(EXPECTED), help="which deployment is read")
    parser.add_argument(
        "--role-before-first-build",
        choices=[PRESENT, ABSENT],
        help="first-build only, and required there: whether the account held Image Builder's service-linked "
        "role before the first build, as the owner recorded it (agent hosts design, section 8.6, step 5)",
    )
    given = parser.parse_args(arguments)
    run, before = given.run, given.role_before_first_build
    if (run == FIRST_BUILD) != (before is not None):
        print("not started: first-build, and only first-build, takes --role-before-first-build present or absent")
        return 2
    try:
        hosts_record.require_committed(checkout)
    except Refused as refusal:
        print(f"not started: {refusal}")
        return 2

    print(f"S15, run {run}")
    rows: dict[str, bool | float] = {}
    reason: str | None
    try:
        with _quiet():
            rows, measured = read(run, boto3.Session(), None if before is None else before == PRESENT)
    except NotMeasured:
        verdict, reason = "pending", NOT_READ
    except NoTerminal:
        print(NO_TERMINAL)
        verdict, reason = "pending", CALL_FAILED
    # Whatever the reading raises: the SDK's errors are not of one class (the error of an answer it
    # cannot read is a plain `Exception`), and a traceback would show the message of any of them.
    except Exception as error:  # noqa: BLE001 - see above; only the name of the class is printed
        print(f"a call to AWS failed: {type(error).__name__}")
        verdict, reason = "pending", CALL_FAILED
    else:
        verdict, reason = verdict_of(run, rows, measured)

    for name, value in rows.items():
        print(f"{name}: {_shown(value)}")
    print(f"verdict: {verdict}" + (f" ({reason})" if reason else ""))
    try:
        hosts_record.record_run(
            SPIKE,
            run,
            verdict,
            [Row(name, value, UNITS.get(name)) for name, value in rows.items()],
            reason=reason,
            checkout=checkout,
        )
    except Refused as refusal:
        print(f"not recorded: {refusal}")
        return 2
    print(f"recorded in {(hosts_record.FOLDER / 's15.md').as_posix()}")
    return 0 if verdict == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
