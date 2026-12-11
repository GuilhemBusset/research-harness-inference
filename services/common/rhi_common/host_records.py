"""The items of the hosts table: a host row, a student record, a seat and the class record (agent
hosts, section 5.1, "What the hosts table holds").

The hosts API writes rows, student records, seats and the class record at a launch, the host
issuer moves a row to `ready`, the sweeper ends rows and gives counts back, and the admin CLI
writes the class record and reads everything. Four writers share the same items, so their shape is
decided here and nowhere else. Nothing here calls AWS: a record converts to and from an item, and
whoever holds the table reads and writes it. The table and the names of its two key attributes are
`rhi_common.tables.HOSTS`.

**The keys.** Every item's key is two strings, the table's partition key and sort key:

| Item | Partition key | Sort key |
| --- | --- | --- |
| Host row, `HostRow` | `student#<GitHub ID>` | `host#<name>` |
| Student record, `StudentRecord` | `student#<GitHub ID>` | `student` |
| Seat, `Seat` | `seat` | `seat#<number>` |
| Class record, `ClassRecord` | `class` | `class` |

So a host row is keyed by its student and its name, and two rows of one student never share a
name; one consistent query on `student#<GitHub ID>` reads every row of a student and that
student's record, and nothing of another student; one query on `seat` reads every seat; the class
record is one item under a fixed key; and `item_kind` names the kind of any item from its key
alone, so that a scan sorts what it reads without another attribute.

**The attributes.** Each item writes its key and these attributes only:

| Item | Attributes |
| --- | --- |
| Host row | `alias`, `launch_id`, `size`, `state`, `version`, `created_at`, `ends_at`, `latest_end`, `seat`, `attempt`, `attempt_subnet`, `instance_id`, `private_address`, `zone`, `generation`, `enrolment_command`, `enrolment_asked_at`, `key_hash`, `ssh_host_key`, `ending_since`, `unseen_since`, `expires_at` |
| Student record | `hosts` (a map from size to count), `seat`, `recent_launches` (a list of times), `expires_at` |
| Seat | `state`, `holder`, `empty_since`, `expires_at` |
| Class record | `vcpus_in_use`, `launches`, `cutoff` |

What the design's table does not list, and the items hold: the student's alias on the row, which
each log line of a launch, a change of end and an end carries (section 6.6) and the metric of hosts
running by alias and size (section 7) counts, so that the sweeper reads no roster; `ending_since`,
when the row became `ending`, for the sweeper's rule on a row `ending` for more than two hours;
`enrolment_asked_at`, when the API last asked the host issuer for an enrolment attempt, which holds
it to one in five seconds for a host; the sweeper's marks for its rules that wait for two complete
reads, `unseen_since` on a row (the first complete read that did not list its instance) and
`empty_since` on a seat (the first complete read that found it empty); and on the student record
`recent_launches`, the times of the student's launches of the last minute, which the API's limit
of launches a minute counts.

`expires_at` is on every item that holds a student, the course end plus 90 days
(`rhi_common.retention.expires_at`), set by whoever writes the item. A free seat holds no student
and the class record holds none: neither expires.

**Versions and notes.** A row's `version` is raised by every write that changes the host: its
state, its end, its attempt, its instance, its key. Three attributes are notes, written on their
own conditions without raising the version, so that no writer's note makes another's conditional
write fail: `enrolment_asked_at` (the API), `enrolment_command` (the host issuer) and
`unseen_since` (the sweeper). A seat has no version: its writes name its state and holder. Which
conditions each write names is the writer's.

**Absent items.** No deployment writes an item of this table. An absent class record reads as
`closed`, with no vCPU in use and no cutoff (`class_record_from_item`), so launches are closed
until the admin first opens them; an absent seat reads as free (`seat_from_item`). Which security
group each seat number is comes from the stack.

**The form.** An item is in the form of `rhi_common.records`: `to_item` writes every number as an
`int`, `from_item` also takes the `Decimal` boto3 gives back, a time is whole seconds since the
epoch, and what is not known is `None` in the record and absent from the item. A size is one of the
four of `rhi_common.host_settings`. A record that breaks its rules is refused with a `RecordError`,
when made and when read: a record made with an attribute of another type than its item holds (a
boolean for a number, bytes or an empty string for a text) is refused, and `from_item` also refuses an item of another kind, one that lacks an
attribute or holds one of the wrong type, and a state, a setting of launches, a seat state or a size
outside its list.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from rhi_common.host_settings import SIZE_NAMES
from rhi_common.records import RecordError, _optional_time, _text, _whole
from rhi_common.tables import HOSTS_PARTITION_KEY, HOSTS_SORT_KEY

type Key = dict[str, str]
type Item = dict[str, str | int | list[int] | dict[str, int]]

PARTITION = HOSTS_PARTITION_KEY.name
SORT = HOSTS_SORT_KEY.name

# The values of the keys: what comes before a student's GitHub ID, a host's name and a seat's number.
STUDENT_PREFIX = "student#"
HOST_PREFIX = "host#"
STUDENT_ENTRY = "student"
SEAT_PARTITION = "seat"
SEAT_PREFIX = "seat#"
CLASS_PARTITION = "class"
CLASS_ENTRY = "class"

_KEY_HASH = re.compile(r"[0-9a-f]{64}")
_GITHUB_ID = re.compile(r"0|[1-9][0-9]*")
_SEAT_NUMBER = re.compile(r"[1-9][0-9]*")


class HostState(StrEnum):
    """The state of a running host (section 3). A host that has ended has no row."""

    LAUNCHING = "launching"
    READY = "ready"
    ENDING = "ending"


class Launches(StrEnum):
    """Whether launches are closed, open to the canary only, or open (section 5.1)."""

    CLOSED = "closed"
    CANARY = "canary"
    OPEN = "open"


class SeatState(StrEnum):
    """A seat is free, held by one student, or draining (section 5.1)."""

    FREE = "free"
    HELD = "held"
    DRAINING = "draining"


class ItemKind(StrEnum):
    """The four kinds of item of the hosts table."""

    HOST_ROW = "host_row"
    STUDENT = "student"
    SEAT = "seat"
    CLASS = "class"


def host_row_key(github_id: int, name: str) -> Key:
    """The key of a host row, from its student's GitHub ID and its name."""
    return {PARTITION: f"{STUDENT_PREFIX}{github_id}", SORT: HOST_PREFIX + name}


def student_key(github_id: int) -> Key:
    """The key of a student record, from the student's GitHub ID."""
    return {PARTITION: f"{STUDENT_PREFIX}{github_id}", SORT: STUDENT_ENTRY}


def seat_key(number: int) -> Key:
    """The key of a seat, from its number."""
    return {PARTITION: SEAT_PARTITION, SORT: f"{SEAT_PREFIX}{number}"}


CLASS_KEY: Key = {PARTITION: CLASS_PARTITION, SORT: CLASS_ENTRY}


def item_kind(key: Mapping[str, object]) -> ItemKind:
    """The kind of an item of the hosts table, from its two key attributes alone.

    Any other attribute of the mapping is ignored. A key of no kind is a `RecordError`.
    """
    partition, entry = key.get(PARTITION), key.get(SORT)
    if not isinstance(partition, str) or not isinstance(entry, str):
        raise RecordError("the item has no key of the hosts table")
    if partition.startswith(STUDENT_PREFIX) and _GITHUB_ID.fullmatch(partition.removeprefix(STUDENT_PREFIX)):
        if entry == STUDENT_ENTRY:
            return ItemKind.STUDENT
        if entry.startswith(HOST_PREFIX) and entry != HOST_PREFIX:
            return ItemKind.HOST_ROW
    seat_number = entry.removeprefix(SEAT_PREFIX)
    if partition == SEAT_PARTITION and entry.startswith(SEAT_PREFIX) and _SEAT_NUMBER.fullmatch(seat_number):
        return ItemKind.SEAT
    if partition == CLASS_PARTITION and entry == CLASS_ENTRY:
        return ItemKind.CLASS
    raise RecordError("the key is of no kind of item of the hosts table")


def _kind(item: Mapping[str, object], kind: ItemKind) -> tuple[str, str]:
    """The two key values of an item of that kind; a `RecordError` for an item of another kind."""
    if item_kind(item) is not kind:
        raise RecordError(f"the item is not a {kind.value}")
    return str(item[PARTITION]), str(item[SORT])


def _github_id(partition: str) -> int:
    return int(partition.removeprefix(STUDENT_PREFIX))


def _optional_text(item: Mapping[str, object], name: str) -> str | None:
    return None if item.get(name) is None else _text(item, name)


def _enum[E: StrEnum](enum: type[E], item: Mapping[str, object], name: str) -> E:
    value = item.get(name)
    if not isinstance(value, str):
        raise RecordError(f"`{name}` is not a string")
    try:
        return enum(value)
    except ValueError:
        raise RecordError(f"`{name}` is not one of its values") from None


def _size(size: object) -> None:
    if size not in SIZE_NAMES:
        raise RecordError("the size is not one of the four")


def _at_least_one(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RecordError(f"`{name}` is not a whole number from 1")


def _check_text(value: object, name: str, *, optional: bool = False) -> None:
    """A record's text, as its reader takes it: a non-empty string (or `None`, when optional)."""
    if not (optional and value is None) and (not isinstance(value, str) or not value):
        raise RecordError(f"`{name}` is not a non-empty string")


def _check_whole(value: object, name: str, *, optional: bool = False) -> None:
    """A record's count or time, as its item writes it: an `int`, zero or more (or `None`)."""
    if optional and value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RecordError(f"`{name}` is not a whole number, zero or more")


def _check_fields(record: object, texts: tuple[str, ...], wholes: tuple[str, ...], *, optional: bool) -> None:
    for name in texts:
        _check_text(getattr(record, name), name, optional=optional)
    for name in wholes:
        _check_whole(getattr(record, name), name, optional=optional)


def _set_optional(item: Item, name: str, value: str | int | None) -> None:
    if value is not None:
        item[name] = value


@dataclass(frozen=True)
class HostRow:
    """One running host, keyed by its student and its name (section 5.1).

    `attempt` and `attempt_subnet` are the launch attempt last made, an ordinal from 1 and a subnet.
    `generation` is the student's revocation generation at the launch. The instance, its address
    and zone, the enrolment command, the time of the last ask, the key hash, the SSH host key,
    `ending_since` and `unseen_since` are `None` until known.
    """

    github_id: int
    name: str
    alias: str
    launch_id: str
    size: str
    state: HostState
    version: int
    created_at: int
    ends_at: int
    latest_end: int
    seat: int
    attempt: int
    attempt_subnet: str
    instance_id: str | None
    private_address: str | None
    zone: str | None
    generation: int
    enrolment_command: str | None
    enrolment_asked_at: int | None
    key_hash: str | None
    ssh_host_key: str | None
    ending_since: int | None
    unseen_since: int | None
    expires_at: int

    def __post_init__(self) -> None:
        # Every attribute's type first, as `from_item` reads it, so that `to_item` writes no other.
        texts = ("name", "alias", "launch_id", "attempt_subnet")
        wholes = ("github_id", "created_at", "ends_at", "latest_end", "generation", "expires_at")
        _check_fields(self, texts, wholes, optional=False)
        texts = ("instance_id", "private_address", "zone", "enrolment_command", "key_hash", "ssh_host_key")
        wholes = ("enrolment_asked_at", "ending_since", "unseen_since")
        _check_fields(self, texts, wholes, optional=True)
        _size(self.size)
        if not isinstance(self.state, HostState):
            raise RecordError("`state` is not a host state")
        _at_least_one(self.version, "version")
        _at_least_one(self.attempt, "attempt")
        _at_least_one(self.seat, "seat")
        placed = (self.instance_id, self.private_address, self.zone)
        has_instance = all(value is not None for value in placed)
        if not has_instance and any(value is not None for value in placed):
            raise RecordError("only some of the instance, its address and its zone are set")
        if (self.key_hash is None) != (self.ssh_host_key is None):
            raise RecordError("only one of the key hash and the SSH host key is set")
        if self.key_hash is not None and not _KEY_HASH.fullmatch(self.key_hash):
            raise RecordError("`key_hash` is not 64 lower-case hexadecimal characters")
        if self.state is HostState.LAUNCHING and self.key_hash is not None:
            raise RecordError("a launching host has a key hash")
        if self.state is HostState.READY and (not has_instance or self.key_hash is None):
            raise RecordError("a ready host lacks its instance or its key hash")
        if (self.ending_since is not None) != (self.state is HostState.ENDING):
            raise RecordError("`ending_since` is set while the host is not ending, or missing while it is")

    def key(self) -> Key:
        return host_row_key(self.github_id, self.name)

    def to_item(self) -> Item:
        item: Item = {
            **self.key(),
            "alias": self.alias,
            "launch_id": self.launch_id,
            "size": self.size,
            "state": self.state.value,
            "version": self.version,
            "created_at": self.created_at,
            "ends_at": self.ends_at,
            "latest_end": self.latest_end,
            "seat": self.seat,
            "attempt": self.attempt,
            "attempt_subnet": self.attempt_subnet,
            "generation": self.generation,
            "expires_at": self.expires_at,
        }
        for name in ("instance_id", "private_address", "zone", "enrolment_command", "key_hash", "ssh_host_key"):
            _set_optional(item, name, getattr(self, name))
        for name in ("enrolment_asked_at", "ending_since", "unseen_since"):
            _set_optional(item, name, getattr(self, name))
        return item

    @classmethod
    def from_item(cls, item: Mapping[str, object]) -> Self:
        partition, entry = _kind(item, ItemKind.HOST_ROW)
        size = _text(item, "size")
        _size(size)
        return cls(
            github_id=_github_id(partition),
            name=entry.removeprefix(HOST_PREFIX),
            alias=_text(item, "alias"),
            launch_id=_text(item, "launch_id"),
            size=size,
            state=_enum(HostState, item, "state"),
            version=_whole(item, "version"),
            created_at=_whole(item, "created_at"),
            ends_at=_whole(item, "ends_at"),
            latest_end=_whole(item, "latest_end"),
            seat=_whole(item, "seat"),
            attempt=_whole(item, "attempt"),
            attempt_subnet=_text(item, "attempt_subnet"),
            instance_id=_optional_text(item, "instance_id"),
            private_address=_optional_text(item, "private_address"),
            zone=_optional_text(item, "zone"),
            generation=_whole(item, "generation"),
            enrolment_command=_optional_text(item, "enrolment_command"),
            enrolment_asked_at=_optional_time(item, "enrolment_asked_at"),
            key_hash=_optional_text(item, "key_hash"),
            ssh_host_key=_optional_text(item, "ssh_host_key"),
            ending_since=_optional_time(item, "ending_since"),
            unseen_since=_optional_time(item, "unseen_since"),
            expires_at=_whole(item, "expires_at"),
        )


def _counts(hosts: Mapping[str, int]) -> dict[str, int]:
    """A count for each of the four sizes, in their order: a size not given counts 0."""
    for size, count in hosts.items():
        _size(size)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise RecordError("a count of hosts is not a whole number, zero or more")
    return {size: hosts.get(size, 0) for size in SIZE_NAMES}


@dataclass(frozen=True)
class StudentRecord:
    """A student who has launched a host: the count of hosts per size, the student's seat, and the
    times of the student's launches of the last minute. A size it holds no count for counts 0."""

    github_id: int
    hosts: Mapping[str, int]
    seat: int
    recent_launches: tuple[int, ...]
    expires_at: int

    def __post_init__(self) -> None:
        # Every size, in the order of `SIZE_NAMES`, a size not given counting 0.
        object.__setattr__(self, "hosts", _counts(self.hosts))
        _check_fields(self, (), ("github_id", "expires_at"), optional=False)
        _at_least_one(self.seat, "seat")
        if not isinstance(self.recent_launches, tuple):
            raise RecordError("`recent_launches` is not a tuple")
        for at in self.recent_launches:
            _check_whole(at, "recent_launches")

    def count(self, size: str) -> int:
        """The student's count of hosts of that size."""
        _size(size)
        return self.hosts[size]

    def key(self) -> Key:
        return student_key(self.github_id)

    def to_item(self) -> Item:
        return {
            **self.key(),
            "hosts": dict(self.hosts),
            "seat": self.seat,
            "recent_launches": list(self.recent_launches),
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_item(cls, item: Mapping[str, object]) -> Self:
        partition, _ = _kind(item, ItemKind.STUDENT)
        hosts = item.get("hosts")
        if not isinstance(hosts, Mapping):
            raise RecordError("`hosts` is not a map")
        launches = item.get("recent_launches")
        if not isinstance(launches, list):
            raise RecordError("`recent_launches` is not a list")
        return cls(
            github_id=_github_id(partition),
            hosts={str(size): _whole(hosts, size) for size in hosts},
            seat=_whole(item, "seat"),
            recent_launches=tuple(_whole({"recent_launches": at}, "recent_launches") for at in launches),
            expires_at=_whole(item, "expires_at"),
        )


@dataclass(frozen=True)
class Seat:
    """A seat, one security group of the stack, by the value of its `rhi-seat` tag (section 6.5).

    `holder` is the GitHub ID of the student who holds the seat or whose seat drains, and
    `expires_at` the expiry of that student's data: a free seat has neither, a held or draining
    one both. `empty_since` is the time of the first complete read that found it empty, `None`
    until one does.
    """

    number: int
    state: SeatState
    holder: int | None
    empty_since: int | None
    expires_at: int | None

    def __post_init__(self) -> None:
        _at_least_one(self.number, "number")
        _check_fields(self, (), ("holder", "empty_since", "expires_at"), optional=True)
        if not isinstance(self.state, SeatState):
            raise RecordError("`state` is not a seat state")
        free = self.state is SeatState.FREE
        if free != (self.holder is None) or free != (self.expires_at is None):
            raise RecordError("a free seat has a holder or an expiry, or a seat that is not free lacks one")

    def key(self) -> Key:
        return seat_key(self.number)

    def to_item(self) -> Item:
        item: Item = {**self.key(), "state": self.state.value}
        _set_optional(item, "holder", self.holder)
        _set_optional(item, "empty_since", self.empty_since)
        _set_optional(item, "expires_at", self.expires_at)
        return item

    @classmethod
    def from_item(cls, item: Mapping[str, object]) -> Self:
        _, entry = _kind(item, ItemKind.SEAT)
        return cls(
            number=int(entry.removeprefix(SEAT_PREFIX)),
            state=_enum(SeatState, item, "state"),
            # A GitHub ID, read as an optional whole number like a time.
            holder=_optional_time(item, "holder"),
            empty_since=_optional_time(item, "empty_since"),
            expires_at=_optional_time(item, "expires_at"),
        )


def seat_from_item(number: int, item: Mapping[str, object] | None) -> Seat:
    """The seat of that number, from its item: an absent item reads as free, with no holder."""
    _at_least_one(number, "number")
    if item is None:
        return Seat(number=number, state=SeatState.FREE, holder=None, empty_since=None, expires_at=None)
    seat = Seat.from_item(item)
    if seat.number != number:
        raise RecordError("the item is not the seat of that number")
    return seat


@dataclass(frozen=True)
class ClassRecord:
    """The class record: the vCPUs of hosts in use, whether launches are open, and the cutoff time,
    before which every host created has ended (`None` when no cutoff was written)."""

    vcpus_in_use: int
    launches: Launches
    cutoff: int | None

    def __post_init__(self) -> None:
        _check_whole(self.vcpus_in_use, "vcpus_in_use")
        _check_whole(self.cutoff, "cutoff", optional=True)
        if not isinstance(self.launches, Launches):
            raise RecordError("`launches` is not a setting of launches")

    def key(self) -> Key:
        return dict(CLASS_KEY)

    def to_item(self) -> Item:
        item: Item = {**self.key(), "vcpus_in_use": self.vcpus_in_use, "launches": self.launches.value}
        _set_optional(item, "cutoff", self.cutoff)
        return item

    @classmethod
    def from_item(cls, item: Mapping[str, object]) -> Self:
        _kind(item, ItemKind.CLASS)
        return cls(
            vcpus_in_use=_whole(item, "vcpus_in_use"),
            launches=_enum(Launches, item, "launches"),
            cutoff=_optional_time(item, "cutoff"),
        )


def class_record_from_item(item: Mapping[str, object] | None) -> ClassRecord:
    """The class record, from its item: an absent item reads as `closed`, 0 vCPUs, no cutoff."""
    if item is None:
        return ClassRecord(vcpus_in_use=0, launches=Launches.CLOSED, cutoff=None)
    return ClassRecord.from_item(item)
