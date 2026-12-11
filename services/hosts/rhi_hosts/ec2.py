"""A launch's call to EC2, one attempt at a time, and what each answer decides (agent hosts,
sections 5.1, steps 3 and 4, and 5.4).

Once a launch's transaction has landed (`rhi_hosts.launch.begin`), `launch` asks EC2 for the
instance. Each call is `RunInstances` with the launch template at its latest version, the size's
instance type, the attempt's subnet and the seat's group in the interface of device index 0 with
no public address, the tags `rhi-host` and `rhi-seat` set at creation, one instance, and a client
token made of the launch ID and the attempt's ordinal; nothing else, user data least of all
(section 8.4). It is the call of the spikes' fixture (`spikes/hosts_fixture.py`), the template
named by its ID. A call repeated under one token starts no second instance, and a token holds for
one zone only: so an attempt is on the row before its call, and a repeat is the identical call.

What EC2 answers decides the rest, by its error code:

| Answer | What `launch` does |
| --- | --- |
| An instance | Writes its ID, private address and zone to the row and returns the row |
| `InsufficientInstanceCapacity`, `Unsupported` | Writes the next attempt to the row, the next zone in the deployment's order after the attempt's own, and calls again; after the last zone, takes the launch back: `capacity_unavailable` |
| `VcpuLimitExceeded`, `InstanceLimitExceeded` | Takes the launch back: `capacity_unavailable` |
| `RequestLimitExceeded` | Repeats the identical call, after a pause that grows, until `throttled_retry_seconds` have passed since the first throttled answer; then takes the launch back: `busy` |
| Anything else: another code, a timeout, a lost connection, an answer with no instance it can read | Leaves the row, the counts and the seat as they are: `busy` |

A write to the table whose condition fails reads the row again, and one that times out or loses
its connection leaves the outcome unknown, as above, except the write of the instance: it reads the
row again, and returns it when it names an instance, the launch placed, or else raises the error
it got, since no answer then says what the launch came to. Any other error of the table, a throttled call
among them, is raised to the caller as the SDK gave it: the row, the counts and the seat stay as
they are, and the caller tells a throttled call (`busy`) from an error its alarm must count. Only
a timeout or a lost connection (`TRANSPORT`) is an unknown outcome, of a call to EC2 as of a write:
an error the SDK raises before it sends anything, a request it finds invalid among them, is raised
too.

Only the codes of a definite refusal prove that nothing started: after any other answer a new zone
would start a second instance, so the launch stays charged until the sweeper knows it, and the same
launch repeated makes the same call. A take-back that gives nothing back, because the row changed
in between, leaves the row to the sweeper and answers `busy`.

The write of an attempt names the launch ID, `launching`, the version read and that no instance is
named. The write of the instance names the launch ID, `launching` and that no instance is named,
not the version: a student's change of end while the host starts must not lose its instance. Of
EC2's answer only the instance's ID, private address and zone are kept, and a refusal is a
`rhi_common.hosts.HostRefusal`, which carries one cause of `rhi_common.host_causes` and no text from
AWS.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as SdkConnectionError

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostRow, HostState
from rhi_common.hosts import HostRefusal
from rhi_hosts.launch import ATTEMPTS, take_back

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from rhi_common.host_settings import HostSettings

# The launch template's version that the last deployment wrote.
LATEST = "$Latest"
# The tags set on the instance at its creation: the launch ID and the seat's number.
HOST_TAG = "rhi-host"
SEAT_TAG = "rhi-seat"

_CONDITION_FAILED = "ConditionalCheckFailedException"
# The errors of the SDK that leave a call's outcome unknown: a timeout, a lost connection.
TRANSPORT = (HTTPClientError, SdkConnectionError)
_NAMES = {
    "#launch": "launch_id",
    "#state": "state",
    "#version": "version",
    "#instance": "instance_id",
    "#address": "private_address",
    "#zone": "zone",
    "#attempt": "attempt",
    "#subnet": "attempt_subnet",
}


class _Answer(Enum):
    """What one call's answer decides."""

    INSTANCE = "instance"
    ZONE_REFUSED = "zone_refused"
    QUOTA = "quota"
    THROTTLED = "throttled"
    UNKNOWN = "unknown"


_BY_CODE = {
    "InsufficientInstanceCapacity": _Answer.ZONE_REFUSED,
    "Unsupported": _Answer.ZONE_REFUSED,
    "VcpuLimitExceeded": _Answer.QUOTA,
    "InstanceLimitExceeded": _Answer.QUOTA,
    "RequestLimitExceeded": _Answer.THROTTLED,
}


@dataclass(frozen=True)
class _Instance:
    """All that is kept of EC2's answer."""

    instance_id: str
    private_address: str
    zone: str


def _pause(attempt: int) -> None:
    """A wait before a throttled call is repeated, longer at each repeat, with jitter."""
    time.sleep(min(0.02 * 2**attempt, 0.5) * (1 + secrets.randbelow(100) / 100))


def parameters(row: HostRow, *, instance_type: str, launch_template_id: str, security_group: str) -> dict[str, Any]:
    """What the attempt the row records gives `RunInstances`, and all it gives."""
    return {
        "LaunchTemplate": {"LaunchTemplateId": launch_template_id, "Version": LATEST},
        "InstanceType": instance_type,
        # The template's one interface names no subnet and no group: the call gives both, in the
        # interface of the same device index, and asks as the template does for no public address.
        "NetworkInterfaces": [
            {
                "DeviceIndex": 0,
                "SubnetId": row.attempt_subnet,
                "Groups": [security_group],
                "AssociatePublicIpAddress": False,
            }
        ],
        "TagSpecifications": [
            {
                "ResourceType": "instance",
                "Tags": [{"Key": HOST_TAG, "Value": row.launch_id}, {"Key": SEAT_TAG, "Value": str(row.seat)}],
            }
        ],
        "ClientToken": f"{row.launch_id}-{row.attempt}",
        "MinCount": 1,
        "MaxCount": 1,
    }


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _instance(answer: object) -> _Instance | None:
    """The instance's ID, private address and zone, or `None` when the answer holds none of them."""
    instances = answer.get("Instances") if isinstance(answer, dict) else None
    first = instances[0] if isinstance(instances, list) and instances else None
    if not isinstance(first, dict):
        return None
    placement = first.get("Placement")
    instance_id, address = _text(first.get("InstanceId")), _text(first.get("PrivateIpAddress"))
    zone = _text(placement.get("AvailabilityZone")) if isinstance(placement, dict) else None
    if instance_id is None or address is None or zone is None:
        return None
    return _Instance(instance_id, address, zone)


def _ask(ec2: Any, call: dict[str, Any]) -> tuple[_Answer, _Instance | None]:
    """One call and what its answer decides; nothing of an error is kept but its kind."""
    try:
        answer = ec2.run_instances(**call)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        return (_BY_CODE.get(code, _Answer.UNKNOWN) if isinstance(code, str) else _Answer.UNKNOWN), None
    except TRANSPORT:
        # A timeout, a lost connection: the call may have started an instance.
        return _Answer.UNKNOWN, None
    instance = _instance(answer)
    return (_Answer.UNKNOWN, None) if instance is None else (_Answer.INSTANCE, instance)


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == _CONDITION_FAILED


def _pick(*placeholders: str) -> dict[str, str]:
    return {placeholder: _NAMES[placeholder] for placeholder in placeholders}


def _stored(table: Any, row: HostRow) -> HostRow | None:
    """The launch's row as it stands, read consistently; `None` when it is gone, another launch's
    or cannot be read."""
    try:
        item = table.get_item(Key=row.key(), ConsistentRead=True).get("Item")
    except TRANSPORT:
        return None
    if item is None:
        return None
    stored = HostRow.from_item(item)
    return stored if stored.launch_id == row.launch_id else None


def _write_attempt(table: Any, row: HostRow, subnet: str) -> HostRow | None:
    """Writes the next attempt to the row: its ordinal raised by one and the subnet, on the
    conditions that the row is that launch, `launching`, at the version read and with no instance.
    The row written; or the row as it stands when it names an instance; `None` when the attempt
    cannot be written."""
    for _ in range(ATTEMPTS):
        try:
            answer = table.update_item(
                Key=row.key(),
                UpdateExpression="SET #attempt = :attempt, #subnet = :subnet, #version = :next",
                ConditionExpression=(
                    "#launch = :launch AND #state = :launching AND #version = :version AND attribute_not_exists(#instance)"
                ),
                ExpressionAttributeNames=_pick("#attempt", "#subnet", "#version", "#launch", "#state", "#instance"),
                ExpressionAttributeValues={
                    ":attempt": row.attempt + 1,
                    ":subnet": subnet,
                    ":next": row.version + 1,
                    ":launch": row.launch_id,
                    ":launching": HostState.LAUNCHING.value,
                    ":version": row.version,
                },
                ReturnValues="ALL_NEW",
            )
            return HostRow.from_item(answer["Attributes"])
        except ClientError as error:
            if not _condition_failed(error):
                raise
        except TRANSPORT:
            # The write's outcome is unknown: the row records this attempt or the next, and the
            # same launch repeated makes the call it records.
            return None
        stored = _stored(table, row)
        if stored is None or stored.instance_id is not None:
            return stored
        if stored.state is not HostState.LAUNCHING or (stored.attempt, stored.attempt_subnet) != (
            row.attempt,
            row.attempt_subnet,
        ):
            return None
        # Only the version moved, a change of end: the attempt is written at the version now read.
        row = stored
    return None


def _write_instance(
    table: Any, row: HostRow, instance: _Instance, on_placed: Callable[[HostRow], None] | None
) -> HostRow | None:
    """Writes the instance to the row, with the version raised by one, on the conditions that the
    row is that launch, `launching` and names no instance; `on_placed` is given the row written
    when that write lands, or when its outcome is unknown and the row read again names this
    instance. When its condition fails, the row as it stands, `None` when it is gone; when its
    outcome is unknown, the row as it stands if it names an instance, else the error is raised."""
    try:
        answer = table.update_item(
            Key=row.key(),
            UpdateExpression="SET #instance = :instance, #address = :address, #zone = :zone, #version = #version + :one",
            ConditionExpression="#launch = :launch AND #state = :launching AND attribute_not_exists(#instance)",
            ExpressionAttributeNames=_pick("#instance", "#address", "#zone", "#version", "#launch", "#state"),
            ExpressionAttributeValues={
                ":instance": instance.instance_id,
                ":address": instance.private_address,
                ":zone": instance.zone,
                ":one": 1,
                ":launch": row.launch_id,
                ":launching": HostState.LAUNCHING.value,
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as error:
        if not _condition_failed(error):
            raise
        return _stored(table, row)
    except TRANSPORT:
        # The write's outcome is unknown: the row read again decides it. A row that names this
        # instance was placed by this write (another writer's call, under the same token, would
        # name the same instance, and the line is then logged twice at worst); a row that names
        # another was placed by another writer; a row that names none, or cannot be read, leaves
        # the outcome unknown, and the error is raised so that the function's errors count it.
        stored = _stored(table, row)
        if stored is None or stored.instance_id is None:
            raise
        if stored.instance_id == instance.instance_id and on_placed is not None:
            on_placed(stored)
        return stored
    placed = HostRow.from_item(answer["Attributes"])
    if on_placed is not None:
        on_placed(placed)
    return placed


def _taken_back(table: Any, row: HostRow) -> bool:
    """Whether the launch was taken back; a take-back whose outcome is unknown gave nothing back."""
    try:
        return take_back(table, row)
    except TRANSPORT:
        return False


def _next_subnet(row: HostRow, subnets: Sequence[str]) -> str | None:
    """The subnet of the next zone after the attempt's own, in the deployment's order; `None` when
    every zone has been tried, or the attempt's subnet is no longer one of the deployment's."""
    if row.attempt >= len(subnets) or row.attempt_subnet not in subnets:
        return None
    return subnets[(subnets.index(row.attempt_subnet) + 1) % len(subnets)]


def launch(
    ec2: Any,
    table: Any,
    row: HostRow,
    *,
    zones: Sequence[tuple[str, str]],
    launch_template_id: str,
    security_group: str,
    settings: HostSettings,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[int], None] = _pause,
    on_placed: Callable[[HostRow], None] | None = None,
) -> HostRow:
    """Asks EC2 for the launch's instance: the row with its instance, or a `HostRefusal` with
    `capacity_unavailable` or `busy`. `on_placed`, when given, is called with the row once, when
    this call's write of the instance lands, and not when the row already named one or another
    writer's write did. A write of the instance whose outcome stays unknown, the row read again
    naming no instance, raises the SDK's error.

    `ec2` is a client of the SDK for EC2, `table` the hosts table as the table resource of the
    SDK, `row` the launch's row as `rhi_hosts.launch.begin` returned it, `zones` the zones in the
    deployment's order, each with its subnet, `security_group` the seat's group, and `settings` the
    hosts' `rhi_common.host_settings.HostSettings`. `clock` gives seconds and `pause` waits before
    a throttled call's n-th repeat.
    """
    if row.instance_id is not None:
        return row
    if row.state is not HostState.LAUNCHING:
        # A row being ended takes no instance: a call now would start one that no row names.
        raise HostRefusal(HostCause.BUSY)
    instance_type = settings.instance_type(row.size)
    subnets = [subnet for _, subnet in zones]
    first_throttled: float | None = None
    repeats = 0
    while True:
        call = parameters(
            row, instance_type=instance_type, launch_template_id=launch_template_id, security_group=security_group
        )
        answer, instance = _ask(ec2, call)
        if answer is _Answer.INSTANCE and instance is not None:
            placed = _write_instance(table, row, instance, on_placed)
            if placed is None:
                raise HostRefusal(HostCause.BUSY)
            return placed
        if answer is _Answer.THROTTLED:
            first_throttled = clock() if first_throttled is None else first_throttled
            if clock() - first_throttled < settings.throttled_retry_seconds:
                repeats += 1
                pause(repeats)
                # No call starts once the interval has passed, however long the pause took.
                if clock() - first_throttled < settings.throttled_retry_seconds:
                    continue
            _taken_back(table, row)
            raise HostRefusal(HostCause.BUSY)
        if answer is _Answer.UNKNOWN:
            raise HostRefusal(HostCause.BUSY)
        subnet = _next_subnet(row, subnets) if answer is _Answer.ZONE_REFUSED else None
        if subnet is None:
            raise HostRefusal(HostCause.CAPACITY_UNAVAILABLE if _taken_back(table, row) else HostCause.BUSY)
        written = _write_attempt(table, row, subnet)
        if written is None:
            raise HostRefusal(HostCause.BUSY)
        if written.instance_id is not None:
            return written
        row = written
