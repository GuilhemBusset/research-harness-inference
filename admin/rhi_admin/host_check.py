"""`rhi_admin host check`: the hosts table compared with itself, with the keys table and with EC2
(agent hosts, sections 5.1, 8.6 and 9). It changes nothing and asks the sweeper for no run.

`check` reads, then `compare` compares. The reads, with the instructor's credentials:

| Input | Read |
| --- | --- |
| The rows, the students' records, the seats and the class record | The hosts table: every page, with consistent reads |
| Every key's record, of which the comparison uses those a row names and those of kind `host` | The keys table: every page, with consistent reads |
| The instances that carry the tag `rhi-host`: state, launch time, zone, private address, tags | `DescribeInstances` filtered on the tag's key, every page |
| The security groups that carry the tag `rhi-seat` | `DescribeSecurityGroups` filtered on the tag's key, every page |
| The time | The command's clock |

A read that fails, that does not return every page, that returns a page the SDK could not parse
whole (a scan page without its items and their count, a description without its list), or that
returns an item it cannot take as its record, ends the check with one fixed sentence that names the read (`AdminError`): nothing is
compared from what was not read whole, so the check never says "no difference" from an absence it
did not see. The sentence holds nothing of AWS's error.

`compare` is a pure function of what was read. The counts are compared by
`rhi_common.host_counts`, which the sweeper calls too; the seats, the keys, the instances and the
cutoff are compared here. Each `Difference` is one line that names what it concerns: a student's
alias and a host's name, a seat's number, an instance's ID or a key's launch ID, as the instructor's
terminal may show them (section 10). No line holds a key's hash, an SSH public host key or a value
EC2 gave but an instance's ID and one of four states. A student is named by the alias of their
latest live key, else of a row, else of their latest key, whatever order the keys were read in; a
student with none is named by GitHub ID. A host's key held by no row is named by its own alias.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from botocore.parsers import ResponseParserError

from rhi_admin import hosts as admin_hosts
from rhi_admin.roster import AdminError
from rhi_common import host_counts
from rhi_common.host_records import HostState, SeatState
from rhi_common.host_settings import LATEST_END
from rhi_common.records import RecordError
from rhi_common.students import KeyKind, StudentKey

# The tags EC2's instances and the seats' security groups carry (`rhi_hosts.ec2`).
HOST_TAG = "rhi-host"
SEAT_TAG = "rhi-seat"
# The states in which an instance is not a running host, and those in which it is going or gone.
NOT_RUNNING = frozenset({"stopping", "stopped", "shutting-down", "terminated"})
GOING = frozenset({"shutting-down", "terminated"})
TERMINATED = "terminated"
LATEST_END_SECONDS = int(LATEST_END.total_seconds())

# The four reads, as the fixed sentence of a read that failed names them.
HOSTS_TABLE = "the hosts table"
KEYS_TABLE = "the keys table"
INSTANCES = "EC2's instances tagged rhi-host"
SEAT_GROUPS = "the security groups tagged rhi-seat"
# The deployed resources the check reads through, which CloudFormation names.
HOSTS_STACK = "the hosts stack's table"

# What the check prints when it finds no difference, and under the differences or their absence.
NO_DIFFERENCE = "No difference: the rows, the counts, the seats, the keys and the instances agree."
RESOLVED_BY_SWEEPER = (
    "Some differences are a state the sweeper resolves at its next run, within a minute; "
    "a difference that a second check, a few minutes later, still prints is a fault."
)

_KEY_HASH = re.compile(r"[0-9a-f]{64}")
_SEAT_NUMBER = re.compile(r"[1-9][0-9]*")
# The errors of a read: the SDK's, a response the SDK could not parse, a record refused, or a
# response of another shape.
_READ_ERRORS = (
    BotoCoreError,
    ClientError,
    ResponseParserError,
    RecordError,
    KeyError,
    TypeError,
    ValueError,
    AttributeError,
)


class UnreadPage(ValueError):
    """A page that does not hold what every page of its read holds: the read is not whole."""


def unread(read: str) -> str:
    """The fixed sentence of a read that failed or did not return every page."""
    return f"{read} could not be read whole, so nothing is compared"


class Kind(StrEnum):
    """The kinds of difference, one for each case of the check (agent hosts, section 9)."""

    STUDENT_COUNT = "student count"
    CLASS_VCPUS = "class vcpus"
    ROW_SEAT = "row seat"
    RECORD_SEAT = "record seat"
    SEAT_WITHOUT_RECORD = "seat without record"
    SHARED_SEAT = "shared seat"
    SEAT_WITHOUT_GROUP = "seat without group"
    KEY_MISSING = "key missing"
    KEY_NOT_THE_HOSTS = "key not the host's"
    KEY_ENDED = "key ended"
    KEY_UNHELD = "key unheld"
    INSTANCE_NOT_RUNNING = "instance not running"
    INSTANCE_LAUNCH = "instance launch"
    INSTANCE_PLACEMENT = "instance placement"
    INSTANCE_UNNAMED = "instance unnamed"
    INSTANCE_TOO_OLD = "instance too old"
    CUTOFF = "cutoff"


@dataclass(frozen=True)
class Difference:
    """One difference: its kind, and the line that says it."""

    kind: Kind
    line: str


@dataclass(frozen=True)
class Instance:
    """An instance as EC2 described it: what the comparison reads of it."""

    instance_id: str
    state: str
    launched_at: int
    zone: str | None
    private_address: str | None
    tags: Mapping[str, str]


def compare(
    contents: admin_hosts.Contents,
    keys: Iterable[StudentKey],
    instances: Iterable[Instance],
    seat_groups: Iterable[int],
    now: int,
) -> list[Difference]:
    """Every difference between the hosts table's items, the keys' records, the instances that carry
    the tag `rhi-host` and the seat numbers that the security groups tagged `rhi-seat` carry."""
    keys, instances = tuple(keys), tuple(instances)

    def live(key: StudentKey) -> bool:
        return key.revoked_at is None and now < key.expires_at

    # A student's alias: that of their latest live key, else of a row, else of their latest key;
    # never of the order the keys were read in.
    aliases: dict[int, str] = {}
    for key in sorted(keys, key=lambda key: (key.issued_at, key.key_hash)):
        if not live(key):
            aliases[key.github_id] = key.alias
    aliases.update({row.github_id: row.alias for row in contents.rows})
    for key in sorted(keys, key=lambda key: (key.issued_at, key.key_hash)):
        if live(key):
            aliases[key.github_id] = key.alias

    def student(github_id: int | None) -> str:
        if github_id is None:
            return "no student"
        return aliases.get(github_id) or f"with GitHub ID {github_id}"

    found: list[Difference] = []

    def say(kind: Kind, line: str) -> None:
        found.append(Difference(kind, f"{kind.value}: {line}"))

    # The counts, as the sweeper compares them.
    counts = host_counts.compare(contents.rows, contents.students, contents.class_record)
    for count in counts.differences:
        say(
            Kind.STUDENT_COUNT,
            f"the student {student(count.github_id)} counts {count.count} host(s) of size {count.size}"
            f" and has {count.rows} row(s) of that size",
        )
    if counts.class_difference:
        say(Kind.CLASS_VCPUS, f"the class counts {counts.class_vcpus} vCPUs in use and its rows hold {counts.rows_vcpus}")

    # The seats.
    records = {record.github_id: record for record in contents.students}
    seats = {seat.number: seat for seat in contents.seats}
    for row in contents.rows:
        record = records.get(row.github_id)
        if record is None:
            say(Kind.ROW_SEAT, f"the host {row.alias}/{row.name} is in seat {row.seat}, and its student has no record")
        elif record.seat != row.seat:
            say(Kind.ROW_SEAT, f"the host {row.alias}/{row.name} is in seat {row.seat}, and its student's is seat {record.seat}")
    for record in contents.students:
        seat = seats.get(record.seat)
        if seat is None or seat.state is SeatState.FREE:
            say(Kind.RECORD_SEAT, f"the student {student(record.github_id)} has seat {record.seat}, which is free")
        elif seat.holder != record.github_id:
            say(
                Kind.RECORD_SEAT,
                f"the student {student(record.github_id)} has seat {record.seat}, which is {seat.state.value}"
                f" for the student {student(seat.holder)}",
            )
    for seat in contents.seats:
        if seat.state is not SeatState.FREE and seat.holder not in records:
            say(Kind.SEAT_WITHOUT_RECORD, f"seat {seat.number} is {seat.state.value} for the student {student(seat.holder)}, who has no record")
    holders: dict[int, list[int]] = defaultdict(list)
    for record in contents.students:
        holders[record.seat].append(record.github_id)
    for number, sharing in sorted(holders.items()):
        if len(sharing) > 1:
            say(Kind.SHARED_SEAT, f"seat {number} is held by {len(sharing)} students: " + ", ".join(map(student, sorted(sharing))))
    grouped = set(seat_groups)
    named = {seat.number for seat in contents.seats} | set(holders) | {row.seat for row in contents.rows}
    for number in sorted(named - grouped):
        say(Kind.SEAT_WITHOUT_GROUP, f"seat {number} is carried by no security group tagged {SEAT_TAG}")

    # The hosts' keys.
    records_by_hash = {key.key_hash: key for key in keys}
    for row in contents.rows:
        if row.state is not HostState.READY:
            continue
        host = f"the host {row.alias}/{row.name} is ready and its key"
        key = records_by_hash.get(row.key_hash or "")
        if key is None:
            say(Kind.KEY_MISSING, f"{host} has no record")
            continue
        if key.kind is not KeyKind.HOST or key.launch_id != row.launch_id:
            say(Kind.KEY_NOT_THE_HOSTS, f"{host}'s record is not a host's key for its launch {row.launch_id}")
        if key.revoked_at is not None:
            say(Kind.KEY_ENDED, f"{host} is revoked")
        elif now >= key.expires_at:
            say(Kind.KEY_ENDED, f"{host} has expired")
    launches = {row.launch_id for row in contents.rows}
    for key in keys:
        if key.kind is KeyKind.HOST and live(key) and key.launch_id not in launches:
            say(Kind.KEY_UNHELD, f"a host's key of the student {key.alias}, for the launch {key.launch_id}, is held by no row")

    # The instances.
    by_id = {instance.instance_id: instance for instance in instances}
    for row in contents.rows:
        if row.instance_id is None:
            continue
        host = f"the host {row.alias}/{row.name} names the instance {row.instance_id}"
        instance = by_id.get(row.instance_id)
        if instance is None:
            say(Kind.INSTANCE_NOT_RUNNING, f"{host}, which EC2 does not list")
            continue
        if instance.state in NOT_RUNNING:
            say(Kind.INSTANCE_NOT_RUNNING, f"{host}, which EC2 lists {instance.state}")
        if instance.tags.get(HOST_TAG) != row.launch_id:
            say(Kind.INSTANCE_LAUNCH, f"{host}, whose tag {HOST_TAG} is not the row's launch {row.launch_id}")
        placed = (
            ("zone", instance.zone, row.zone),
            ("private address", instance.private_address, row.private_address),
            (f"tag {SEAT_TAG}", instance.tags.get(SEAT_TAG), str(row.seat)),
        )
        for what, listed, written in placed:
            if listed != written:
                say(Kind.INSTANCE_PLACEMENT, f"{host}, whose {what} is not the row's")
    named_instances = {row.instance_id for row in contents.rows}
    for instance in instances:
        if instance.instance_id not in named_instances and instance.state not in GOING:
            say(Kind.INSTANCE_UNNAMED, f"the instance {instance.instance_id} carries the tag {HOST_TAG} and no row names it")
        if instance.state != TERMINATED and now - instance.launched_at > LATEST_END_SECONDS:
            say(Kind.INSTANCE_TOO_OLD, f"the instance {instance.instance_id} was launched more than 8 hours ago and is not terminated")

    # The cutoff.
    cutoff = contents.class_record.cutoff
    for row in contents.rows:
        if cutoff is not None and row.created_at < cutoff:
            say(Kind.CUTOFF, f"the host {row.alias}/{row.name} was created before the cutoff {admin_hosts.show_time(cutoff)}")
    return found


def _whole[T](read: str, call: Callable[[], T]) -> T:
    """What a read returned whole, or the fixed sentence that names it."""
    try:
        return call()
    except _READ_ERRORS:
        raise AdminError(unread(read)) from None


def _scan(table: Any) -> Iterator[Mapping[str, Any]]:
    """Every item of a table, every page, with consistent reads. A page that does not hold its
    items and their count, as one the SDK could not parse whole, is `UnreadPage`."""
    page: dict[str, Any] = {}
    while True:
        answer = table.scan(ConsistentRead=True, **page)
        items = answer.get("Items")
        if not isinstance(items, list) or answer.get("Count") != len(items):
            raise UnreadPage
        yield from items
        if not answer.get("LastEvaluatedKey"):
            return
        page = {"ExclusiveStartKey": answer["LastEvaluatedKey"]}


def read_hosts(hosts: admin_hosts.Hosts) -> admin_hosts.Contents:
    """Every item of the hosts table, as its records."""
    return admin_hosts.contents(_scan(hosts.table))


def read_keys(table: Any) -> list[StudentKey]:
    """Every key's record in the keys table; the table's other items, the issuer's lock and the
    students' revocation generations, are not keys."""
    return [StudentKey.from_item(item) for item in _scan(table) if _KEY_HASH.fullmatch(str(item.get("key_hash", "")))]


def _pages(call: Callable[..., Mapping[str, Any]], key: str, tag: str) -> Iterator[Mapping[str, Any]]:
    """Every result of an EC2 description filtered on a tag's key, every page. A page that does
    not hold its list of results, even an empty one, is `UnreadPage`."""
    parameters: dict[str, Any] = {"Filters": [{"Name": "tag-key", "Values": [tag]}]}
    while True:
        answer = call(**parameters)
        results = answer.get(key)
        if not isinstance(results, list):
            raise UnreadPage
        yield from results
        if not answer.get("NextToken"):
            return
        parameters = {**parameters, "NextToken": answer["NextToken"]}


def _tags(described: Mapping[str, Any]) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in described.get("Tags") or []}


def read_instances(ec2: Any) -> list[Instance]:
    """Every instance that carries the tag `rhi-host`, in any state."""
    return [
        Instance(
            instance_id=str(instance["InstanceId"]),
            state=str(instance["State"]["Name"]),
            launched_at=int(instance["LaunchTime"].timestamp()),
            zone=(instance.get("Placement") or {}).get("AvailabilityZone") or None,
            private_address=instance.get("PrivateIpAddress") or None,
            tags=_tags(instance),
        )
        for reservation in _pages(ec2.describe_instances, "Reservations", HOST_TAG)
        for instance in reservation.get("Instances") or []
    ]


def read_seat_groups(ec2: Any) -> set[int]:
    """The seat numbers that the security groups tagged `rhi-seat` carry; a value that is no
    seat's number carries none."""
    values = (_tags(group).get(SEAT_TAG, "") for group in _pages(ec2.describe_security_groups, "SecurityGroups", SEAT_TAG))
    return {int(value) for value in values if _SEAT_NUMBER.fullmatch(value)}


def check(*, hosts: admin_hosts.Hosts, keys: Any, ec2: Callable[[], Any], now: int) -> list[Difference]:
    """Reads the four inputs whole, then compares them. `ec2` makes the EC2 client."""
    contents = _whole(HOSTS_TABLE, lambda: read_hosts(hosts))
    records = _whole(KEYS_TABLE, lambda: read_keys(keys))
    client = _whole(INSTANCES, ec2)
    instances = _whole(INSTANCES, lambda: read_instances(client))
    groups = _whole(SEAT_GROUPS, lambda: read_seat_groups(client))
    return compare(contents, records, instances, groups, now)
