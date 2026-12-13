"""The sweeper's cleanup of the hosts' image (agent hosts design, sections 4.2 and 5.1).

A build that fails its test leaves its AMI and its snapshot, and a replacement can leave the
replaced ones: the image resource's deletion settings act only when CloudFormation deletes an image
resource it holds (spike S15). At each run, after the acts of its decision, the sweeper removes
every AMI of the hosts' recipe that the launch template's latest version does not name, with its
snapshots, once the hosts stack has settled:

1. it reads the latest version (`$Latest`) of the launch template `TEMPLATE_NAME` and the AMI it
   names: every launch names the latest version, and a deployment that builds an image writes a
   new version and leaves the default one where it was;
2. it reads every AMI the account owns whose tag `TAG` names an image of the hosts' recipe, whose
   name is `RECIPE` and the SHA-256 that `rhi.hosts.image` gives it, after `image/` in the tag's
   value, as spike S15 counts them (`OF_THE_RECIPE`); an AMI that EC2 lists as deregistered is
   gone and is not read;
3. only when one of those AMIs is not the template's, it reads the hosts stack's status and, when
   that has settled, the template's latest version again: a rollback that settled between the
   first read and the status may have taken the template back to the AMI it returned to, so a
   template that no longer names the AMI first read counts as a read that was not whole;
4. it removes each AMI the rule (`removable`) returns with one `DeregisterImage` call that deletes
   its associated snapshots.

**The rule** removes nothing unless every read returned every page and no error (an answer that
says another page follows a read of one item is not whole either), the template's AMI is among
the hosts' AMIs read, which shows the tag read as the images carry it, and the hosts stack's
status is one of `SETTLED`: an AMI that a build in progress made exists only while the
stack is being updated, and while it is, the AMI the template does not name may be the one a
rollback returns to. No age is read. An AMI that EC2 lists as `pending` is never removed.

**What is logged**, in the sweeper's private log group, where section 10 keeps image IDs: one line
per AMI removed, with its ID and each snapshot's result as EC2 gives it; one line per read or call
that failed, by its error's class, never its text. Nothing here raises: what failed is tried again
at the next run.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

LOGGER = logging.getLogger("rhi_hosts.images")
LOGGER.setLevel(logging.INFO)

# The launch template's fixed name (`rhi.hosts.launch_template.LAUNCH_TEMPLATE_NAME`), and the
# version every launch names.
TEMPLATE_NAME = "rhi-host"
LATEST = "$Latest"
# What the name of the hosts' recipe starts with (`rhi.hosts.image.NAME`): the stack ends it with
# a hyphen and the SHA-256 of what the recipe is made from.
RECIPE = "rhi-hosts-image"
# The tag Image Builder gives an AMI it makes: its value is the image's ARN, which holds the
# recipe's name after `image/`, then the image's version and build. The same form as spike S15's
# `OF_THE_RECIPE`: a recipe whose name only starts with `RECIPE` is another's.
TAG = "Ec2ImageBuilderArn"
OF_THE_RECIPE = re.compile(rf"arn:[^:]+:imagebuilder:[^:]*:[^:]*:image/{re.escape(RECIPE)}-[0-9a-f]{{64}}/.+")
# The statuses that end an operation on the stack, in which no build is in progress and no rollback
# is to come.
SETTLED = frozenset({"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"})
PENDING = "pending"
DEREGISTERED = "deregistered"
# The page EC2 is asked for in the read of the AMIs.
EC2_PAGE = 100


@dataclass(frozen=True)
class Image:
    """One AMI the account owns, as read: its ID, its state and the value of its tag `TAG`."""

    image_id: str
    state: str
    tag: str | None


@dataclass(frozen=True)
class Cleanup:
    """What one cleanup removed and could not: AMI IDs, and the reads that were not whole."""

    removed: tuple[str, ...]
    failed: tuple[str, ...]
    incomplete_reads: tuple[str, ...]


def of_the_hosts(images: Iterable[Image]) -> tuple[Image, ...]:
    """The AMIs of the hosts' recipe, deregistered ones left out."""
    return tuple(
        image
        for image in images
        if image.state != DEREGISTERED and image.tag is not None and OF_THE_RECIPE.fullmatch(image.tag)
    )


def removable(template: str | None, images: Sequence[Image] | None, status: str | None) -> tuple[str, ...]:
    """The AMIs to remove, from what was read alone.

    `template` is the AMI the template's latest version names, `images` the account's AMIs read by
    their tag, `status` the hosts stack's status; each is `None` when its read was not whole, and
    the status when it was not read. Every AMI of the hosts' recipe that the template does not name
    and that is not pending, and none unless every read was whole, the template's AMI is among the
    hosts' and the stack has settled.
    """
    if template is None or images is None or status not in SETTLED:
        return ()
    hosts = of_the_hosts(images)
    if template not in {image.image_id for image in hosts}:
        return ()
    return tuple(image.image_id for image in hosts if image.image_id != template and image.state != PENDING)


def _log(record: Mapping[str, Any]) -> None:
    LOGGER.info(json.dumps(record, sort_keys=True))


def _attempt[T](name: str, read: Callable[[], T], failed: list[str]) -> T | None:
    """A read's result, or `None`, logged by its error's class, when it raised."""
    try:
        return read()
    except Exception as error:  # noqa: BLE001 - any error makes the read incomplete: the SDK's, or an answer it cannot parse
        failed.append(name)
        _log({"event": "hosts_images_read", "read": name, "error": type(error).__name__})
        return None


class AnotherPage(Exception):
    """An answer to a read of one item that says another page follows: the read is not whole."""


def _one_page(answer: Mapping[str, Any]) -> Mapping[str, Any]:
    if answer.get("NextToken"):
        raise AnotherPage
    return answer


def _template(ec2: Any) -> str:
    answer = _one_page(ec2.describe_launch_template_versions(LaunchTemplateName=TEMPLATE_NAME, Versions=[LATEST]))
    (version,) = answer["LaunchTemplateVersions"]
    image = version["LaunchTemplateData"]["ImageId"]
    if not isinstance(image, str) or not image:
        raise ValueError
    return image


def _pages(ec2: Any) -> Iterator[Mapping[str, Any]]:
    parameters: dict[str, Any] = {
        "Owners": ["self"],
        "Filters": [{"Name": "tag-key", "Values": [TAG]}],
        "IncludeDeprecated": True,
        "IncludeDisabled": True,
        "MaxResults": EC2_PAGE,
    }
    while True:
        answer = ec2.describe_images(**parameters)
        yield from answer["Images"]
        token = answer.get("NextToken")
        if not token:
            return
        parameters = {**parameters, "NextToken": token}


def _images(ec2: Any) -> tuple[Image, ...]:
    found = []
    for entry in _pages(ec2):
        tags = [tag["Value"] for tag in entry.get("Tags") or [] if tag.get("Key") == TAG]
        found.append(Image(image_id=entry["ImageId"], state=entry["State"], tag=tags[0] if tags else None))
    return tuple(found)


def _status(cloudformation: Any, stack: str) -> str:
    (described,) = _one_page(cloudformation.describe_stacks(StackName=stack))["Stacks"]
    return described["StackStatus"]


def clean(ec2: Any, cloudformation: Any, stack: str) -> Cleanup:
    """One cleanup, with the sweeper's clients: `stack` is the hosts stack's own ID."""
    incomplete: list[str] = []
    template = _attempt("launch_template", lambda: _template(ec2), incomplete)
    images = _attempt("images", lambda: _images(ec2), incomplete)
    status = None
    # Only when one of the hosts' AMIs is not the template's.
    if (
        template is not None
        and images is not None
        and any(image.image_id != template for image in of_the_hosts(images))
    ):
        status = _attempt("stack", lambda: _status(cloudformation, stack), incomplete)
        if status in SETTLED:
            # The template, read again once the stack is seen settled: what it names now is what
            # hosts launch from, and no rollback is left to change it.
            again = _attempt("launch_template_again", lambda: _template(ec2), incomplete)
            if again != template:
                if again is not None:
                    incomplete.append("launch_template_again")
                    _log({"event": "hosts_images_read", "read": "launch_template_again", "error": "Changed"})
                template = None
    removed: list[str] = []
    failed: list[str] = []
    for image_id in removable(template, images, status):
        try:
            answer = ec2.deregister_image(ImageId=image_id, DeleteAssociatedSnapshots=True)
        except Exception as error:  # noqa: BLE001 - a removal that fails is tried again at the next run, and stops no other
            failed.append(image_id)
            _log({"event": "hosts_image_removal", "image_id": image_id, "error": type(error).__name__})
            continue
        removed.append(image_id)
        snapshots = [
            {"snapshot_id": each.get("SnapshotId"), "result": each.get("ReturnCode")}
            for each in answer.get("DeleteSnapshotResults") or []
        ]
        _log({"event": "hosts_image_removed", "image_id": image_id, "snapshots": snapshots})
    return Cleanup(tuple(removed), tuple(failed), tuple(incomplete))
