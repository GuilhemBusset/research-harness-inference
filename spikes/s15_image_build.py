"""Spike S15: what a deployment does when the hosts' image builds, fails its test and is replaced
(agent hosts design, sections 4.2, 10 and 12; evidence E39).

The hosts' image is a resource of the hosts stack, built and tested by EC2 Image Builder when the
stack creates it (`src/rhi/hosts/image.py`). The design reads from the resource provider's source,
not from its documentation, that the stack waits for the build and fails with it. This spike asks
it under the pipeline's bounded deployment role. **Pass:** the stack fails with the test and the
previous image stays; one image and one snapshot are left after a replacement and after a
rollback; no service-linked role appears; the time is recorded.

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
  that ends it, when the resource is created or a physical ID that no earlier event carried
  appears: an update in place and a rollback's return to the previous image carry none, and are
  no creation. An update that failed and carried none is not told apart from a creation refused
  before it had an ID: when it is the last thing the events show of the image, the reading is not
  measured. The seconds are from the first of those events to the last: the build, or the wait
  until it failed. The image was replaced when the most recent creation completed while the
  resource held an earlier image, and an event after it shows that image deleted. CloudFormation
  deletes what an update replaced in the cleanup of that same update, and nowhere else. The shape
  of these events is from memory, as the tag is: the owner's runs are its first test.
- `images`: the AMIs the account owns whose tag `TAG` names an image of the hosts' recipe, by the
  start of the recipe's name (`RECIPE`). The tag is the one Image Builder gives the AMIs it makes;
  its key is from memory, so a reading in which the launch template's AMI is available and is not
  among the counted ones is not measured.
- `snapshots`: the snapshots the account owns that are behind those AMIs, and those whose
  description, as EC2 writes it for an image's snapshot (`SNAPSHOT_OF`), names an AMI that the
  account does not hold.
- `launch_template_image_available`: the AMI that the default version of the launch template
  `LAUNCH_TEMPLATE` names is one of the account's, and is available.
- `service_linked_role_before_first_build`: the owner's reading, as it was given.
- `service_linked_role`: IAM holds the role `SERVICE_LINKED_ROLE`.
- `build_role_managed_policies`: the managed policies attached to the roles of the instance
  profile that the stack's infrastructure configuration names.

**The verdict** of a run, in this order:

1. `pending` when a call failed, when the reading is not measured as above, or when the stack's
   resources or events do not hold what a row is read from (`NotMeasured`);
2. `pending` when the role was present before the first build: an account that held it proves
   nothing (section 4.2);
3. `pending`, for `replacement`, when no image was replaced;
4. `pass` when each row holds what `EXPECTED` gives the run;
5. `fail` otherwise.

The run is written to the record with `hosts_record.record_run`, and takes the place of an earlier
run of its label. A reading that is not whole, the first case, is written with no row.

**What is printed** (section 10): the sentences of this file, counts, seconds and outcomes. No ID,
ARN, name or status reason, and no other text of AWS's, reaches the terminal or the record: an
error of the SDK is printed as the name of its class, and the record holds one of `REASONS`.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

import hosts_record
from hosts_record import Refused, Row, Spike

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

FIRST_BUILD, FAILED_TEST, REPLACEMENT = "first-build", "failed-test", "replacement"
PRESENT, ABSENT = "present", "absent"

# The hosts stack: the stack `Hosts` of the stage `Rhi` (`app.py`, `src/rhi/stage.py`).
STACK = "Rhi-Hosts"
# The status of a stack whose last update failed and was rolled back.
ROLLED_BACK = "UPDATE_ROLLBACK_COMPLETE"
IMAGE_TYPE = "AWS::ImageBuilder::Image"
INFRASTRUCTURE_TYPE = "AWS::ImageBuilder::InfrastructureConfiguration"
# The launch template's fixed name (`rhi.hosts.launch_template.LAUNCH_TEMPLATE_NAME`).
LAUNCH_TEMPLATE = "rhi-host"
# What the name of the hosts' recipe starts with (`rhi.hosts.image.NAME`); a SHA-256 follows.
RECIPE = "rhi-hosts-image"
# The tag Image Builder gives an AMI it makes. Its value is the ARN of the image, which holds the
# recipe's name after `image/`.
TAG = "Ec2ImageBuilderArn"
OF_THE_RECIPE = re.compile(rf"arn:[^:]+:imagebuilder:[^:]*:[^:]*:image/{RECIPE}-[0-9a-f]{{64}}/.+")
# The description EC2 gives the snapshot it makes for an image: it names the image.
SNAPSHOT_OF = re.compile(r"Created by CreateImage\(i-[0-9a-f]+\) for (ami-[0-9a-f]+)\b.*")
SERVICE_LINKED_ROLE = "AWSServiceRoleForImageBuilder"
# The code of IAM's error for a role it does not hold.
NO_SUCH_ROLE = "NoSuchEntity"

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
    "The stack fails with the test and the previous image stays; one image and one snapshot after a "
    "replacement and after a rollback; no service-linked role appears; the time is recorded",
    reasons=REASONS,
)


class NotMeasured(Exception):
    """The stack's resources or events do not hold what a row is read from."""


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


def creations(events: Sequence[Mapping[str, Any]]) -> list[Creation | None]:
    """The creations of the image resource that ended, oldest first, from the stack's events,
    oldest first. `None` stands for an update that failed with no new physical ID, which may be a
    creation and may not."""
    found: list[Creation | None] = []
    known: set[str] = set()  # the physical IDs the events have carried so far
    current = ""  # the image the resource holds: the one its last completed creation or update left
    start: datetime | None = None
    new = False  # a physical ID appeared in the attempt
    for index, event in enumerate(events):
        if event.get("ResourceType") != IMAGE_TYPE:
            continue
        status, physical, at = event.get("ResourceStatus", ""), event.get("PhysicalResourceId", ""), event["Timestamp"]
        action, _, outcome = status.partition("_")
        if action in ("CREATE", "UPDATE"):
            if outcome == "IN_PROGRESS" and start is None:
                start, new = at, False
            if physical and physical not in known:
                new = True
            if outcome in ("COMPLETE", "FAILED") and start is not None:
                failed = outcome == "FAILED"
                if action == "CREATE" or new:
                    deleted = bool(current) and any(
                        later.get("ResourceType") == IMAGE_TYPE
                        and later.get("ResourceStatus") == "DELETE_COMPLETE"
                        and later.get("PhysicalResourceId") == current
                        for later in events[index + 1 :]
                    )
                    found.append(Creation(failed, (at - start).total_seconds(), not failed and deleted))
                elif failed:
                    found.append(None)
                start = None
            if outcome == "COMPLETE":
                current = physical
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


def read(run: str, session: Any, role_before: bool | None) -> tuple[dict[str, bool | float], bool]:
    """The rows of a run, by their names, and whether the reading is measured: false when the
    launch template's AMI is available and is not among the counted ones."""
    wanted = EXPECTED[run]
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

    owned = list(
        _pages(ec2, "describe_images", "Images", Owners=["self"], IncludeDeprecated=True, IncludeDisabled=True)
    )
    counted = [
        image
        for image in owned
        if any(tag.get("Key") == TAG and OF_THE_RECIPE.fullmatch(tag.get("Value", "")) for tag in image.get("Tags", []))
    ]
    rows["images"] = len(counted)

    behind = {
        mapping.get("Ebs", {}).get("SnapshotId") for image in counted for mapping in image.get("BlockDeviceMappings", [])
    }
    held = {image["ImageId"] for image in owned}
    rows["snapshots"] = 0
    for snapshot in _pages(ec2, "describe_snapshots", "Snapshots", OwnerIds=["self"]):
        named = SNAPSHOT_OF.fullmatch(snapshot.get("Description", ""))
        if snapshot["SnapshotId"] in behind or (named and named.group(1) not in held):
            rows["snapshots"] += 1

    versions = ec2.describe_launch_template_versions(LaunchTemplateName=LAUNCH_TEMPLATE, Versions=["$Default"])
    if len(versions["LaunchTemplateVersions"]) != 1:
        raise NotMeasured
    launched = versions["LaunchTemplateVersions"][0]["LaunchTemplateData"].get("ImageId")
    available = any(image["ImageId"] == launched and image.get("State") == "available" for image in owned)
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
        rows, measured = read(run, boto3.Session(), None if before is None else before == PRESENT)
    except (BotoCoreError, ClientError) as error:
        print(f"a call to AWS failed: {type(error).__name__}")
        verdict, reason = "pending", CALL_FAILED
    except NotMeasured:
        verdict, reason = "pending", NOT_READ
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
