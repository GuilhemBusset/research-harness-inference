"""The items of the hosts table (`rhi_common.host_records`): their round trip, their refusals,
absent items and keys."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from decimal import Decimal

import pytest

from rhi_common.host_records import (
    CLASS_KEY,
    ClassRecord,
    HostRow,
    HostState,
    ItemKind,
    Launches,
    Seat,
    SeatState,
    StudentRecord,
    class_record_from_item,
    host_row_key,
    item_kind,
    seat_from_item,
    seat_key,
    student_key,
)
from rhi_common.host_settings import SIZE_NAMES
from rhi_common.records import RecordError
from rhi_common.tables import HOSTS

NOW = 1_800_000_000
EXPIRY = NOW + 100 * 86400
KEY_HASH = "ab" * 32
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample"
INSTANCE = {"instance_id": "i-1234567890abcdef0", "private_address": "192.0.2.10", "zone": "zone-a"}
NO_INSTANCE = dict.fromkeys(INSTANCE)
KEYS = {"key_hash": KEY_HASH, "ssh_host_key": HOST_KEY}
NO_KEYS = dict.fromkeys(KEYS)

LAUNCHING = HostRow(
    github_id=4242,
    name="h1",
    alias="otter",
    launch_id="launch-1",
    size=SIZE_NAMES[0],
    state=HostState.LAUNCHING,
    version=1,
    created_at=NOW,
    ends_at=NOW + 3600,
    latest_end=NOW + 8 * 3600,
    seat=3,
    attempt=1,
    attempt_subnet="subnet-1234567890abcdef0",
    instance_id=None,
    private_address=None,
    zone=None,
    generation=0,
    enrolment_command=None,
    enrolment_asked_at=None,
    key_hash=None,
    ssh_host_key=None,
    ending_since=None,
    unseen_since=None,
    expires_at=EXPIRY,
)
READY = dataclasses.replace(LAUNCHING, state=HostState.READY, version=3, **INSTANCE, **KEYS)
ENDING = dataclasses.replace(
    READY,
    state=HostState.ENDING,
    version=4,
    size=SIZE_NAMES[-1],
    attempt=2,
    enrolment_command="command-1",
    enrolment_asked_at=NOW + 5,
    ending_since=NOW + 60,
    unseen_since=NOW + 120,
)

STUDENT_FULL = StudentRecord(
    github_id=4242,
    hosts={size: index + 1 for index, size in enumerate(SIZE_NAMES)},
    seat=3,
    recent_launches=(NOW, NOW + 10),
    expires_at=EXPIRY,
)
STUDENT_NONE = StudentRecord(github_id=4242, hosts={}, seat=1, recent_launches=(), expires_at=EXPIRY)
SEAT_FULL = Seat(number=3, state=SeatState.DRAINING, holder=4242, empty_since=NOW, expires_at=EXPIRY)
SEAT_NONE = Seat(number=3, state=SeatState.FREE, holder=None, empty_since=None, expires_at=None)
CLASS_FULL = ClassRecord(vcpus_in_use=12, launches=Launches.OPEN, cutoff=NOW)
CLASS_NONE = ClassRecord(vcpus_in_use=0, launches=Launches.CANARY, cutoff=None)

type Record = HostRow | StudentRecord | Seat | ClassRecord

# Each record, once with every optional attribute set and once with none.
RECORDS: list[Record] = [ENDING, LAUNCHING, STUDENT_FULL, STUDENT_NONE, SEAT_FULL, SEAT_NONE, CLASS_FULL, CLASS_NONE]
KEY_NAMES = {HOSTS.partition_key.name, HOSTS.sort_key.name if HOSTS.sort_key else ""}
ATTRIBUTES: dict[type, set[str]] = {
    HostRow: {f.name for f in dataclasses.fields(HostRow)} - {"github_id", "name"},
    StudentRecord: {"hosts", "seat", "recent_launches", "expires_at"},
    Seat: {"state", "holder", "empty_since", "expires_at"},
    ClassRecord: {"vcpus_in_use", "launches", "cutoff"},
}


def as_decimals(value: object) -> object:
    """The value as boto3 gives it back: every number a `Decimal`, in maps and lists too."""
    if isinstance(value, Mapping):
        return {name: as_decimals(inner) for name, inner in value.items()}
    if isinstance(value, list):
        return [as_decimals(inner) for inner in value]
    return Decimal(value) if isinstance(value, int) else value


def numbers(value: object) -> list[object]:
    if isinstance(value, Mapping):
        return [number for inner in value.values() for number in numbers(inner)]
    if isinstance(value, list):
        return [number for inner in value for number in numbers(inner)]
    return [] if isinstance(value, str) else [value]


@pytest.mark.parametrize("record", RECORDS, ids=lambda r: f"{type(r).__name__}")
def test_each_record_converts_to_an_item_and_back(record: Record) -> None:
    item = record.to_item()
    assert type(record).from_item(item) == record
    assert all(type(number) is int for number in numbers(item))
    assert None not in item.values()
    assert set(item) <= ATTRIBUTES[type(record)] | KEY_NAMES
    decimal_item = as_decimals(item)
    assert isinstance(decimal_item, Mapping)
    assert type(record).from_item(decimal_item) == record


def test_the_full_records_write_every_attribute_and_the_empty_ones_leave_the_unknown_out() -> None:
    for record in (ENDING, STUDENT_FULL, SEAT_FULL, CLASS_FULL):
        assert set(record.to_item()) == ATTRIBUTES[type(record)] | KEY_NAMES
    unknown = {
        "instance_id", "private_address", "zone", "enrolment_command", "enrolment_asked_at",
        "key_hash", "ssh_host_key", "ending_since", "unseen_since",
    }  # fmt: skip
    assert not unknown & set(LAUNCHING.to_item())
    assert not {"holder", "empty_since", "expires_at"} & set(SEAT_NONE.to_item())
    assert "cutoff" not in CLASS_NONE.to_item()


def changed(record: Record, **change: object) -> dict[str, object]:
    """The record's item, with attributes changed or, for `None`, removed."""
    item: dict[str, object] = dict(record.to_item())
    for name, value in change.items():
        if value is None:
            item.pop(name, None)
        else:
            item[name] = value
    return item


# Each refusal of a host row: the row it changes, and the change.
REFUSALS = {
    "version below 1": (READY, {"version": 0}),
    "attempt below 1": (READY, {"attempt": 0}),
    "only the instance": (LAUNCHING, {"instance_id": INSTANCE["instance_id"]}),
    "instance without a zone": (LAUNCHING, {**INSTANCE, "zone": None}),
    "only the key hash": (READY, {"ssh_host_key": None}),
    "only the host key": (READY, {"key_hash": None}),
    "launching with a key hash": (LAUNCHING, {**INSTANCE, **KEYS}),
    "ready without an instance": (READY, NO_INSTANCE),
    "ready without a key hash": (READY, NO_KEYS),
    "ending since, while ready": (READY, {"ending_since": NOW}),
    "ending, without ending since": (READY, {"state": HostState.ENDING}),
    "key hash in upper case": (READY, {"key_hash": KEY_HASH.upper()}),
    "key hash too short": (READY, {"key_hash": KEY_HASH[:-2]}),
    "key hash not hexadecimal": (READY, {"key_hash": "g" * 64}),
    "key hash as bytes": (READY, {"key_hash": b"ab" * 32}),
    "ready with an empty instance": (READY, {"instance_id": ""}),
}


@pytest.mark.parametrize(("row", "change"), REFUSALS.values(), ids=REFUSALS.keys())
def test_each_refusal(row: HostRow, change: dict[str, object]) -> None:
    with pytest.raises(RecordError):
        dataclasses.replace(row, **change)
    with pytest.raises(RecordError):
        HostRow.from_item(changed(row, **change))


ITEM_REFUSALS = {
    "a row lacking its alias": (HostRow, changed(READY, alias=None)),
    "a row with a version as text": (HostRow, changed(READY, version="3")),
    "a row with a boolean seat": (HostRow, changed(READY, seat=True)),
    "a row in no state": (HostRow, changed(READY, state="running")),
    "a row of no size": (HostRow, changed(READY, size="huge")),
    "a student record counting no size": (StudentRecord, changed(STUDENT_FULL, hosts={"huge": 1})),
    "a student record with a count as text": (StudentRecord, changed(STUDENT_FULL, hosts={SIZE_NAMES[0]: "1"})),
    "a student record lacking its seat": (StudentRecord, changed(STUDENT_FULL, seat=None)),
    "a student record lacking its launches": (StudentRecord, changed(STUDENT_FULL, recent_launches=None)),
    "a seat in no state": (Seat, changed(SEAT_FULL, state="taken")),
    "a held seat with no holder": (Seat, changed(SEAT_FULL, holder=None)),
    "a held seat with no expiry": (Seat, changed(SEAT_FULL, expires_at=None)),
    "a free seat with a holder": (Seat, changed(SEAT_NONE, holder=4242, expires_at=EXPIRY)),
    "a class record of no setting": (ClassRecord, changed(CLASS_FULL, launches="half")),
    "a class record lacking its vCPUs": (ClassRecord, changed(CLASS_FULL, vcpus_in_use=None)),
}


@pytest.mark.parametrize(("kind", "item"), ITEM_REFUSALS.values(), ids=ITEM_REFUSALS.keys())
def test_an_item_that_breaks_its_record_is_refused(kind: type[Record], item: dict[str, object]) -> None:
    with pytest.raises(RecordError):
        kind.from_item(item)


# Records made with a value of another type than their item holds: `to_item` would write it.
WRONG_TYPES = {
    "a row created at True": lambda: dataclasses.replace(LAUNCHING, created_at=True),
    "a row with an alias as bytes": lambda: dataclasses.replace(LAUNCHING, alias=b"otter"),
    "a row asked at a Decimal": lambda: dataclasses.replace(LAUNCHING, enrolment_asked_at=Decimal(NOW)),
    "a student launching at True": lambda: dataclasses.replace(STUDENT_FULL, recent_launches=(True,)),
    "a student expiring at text": lambda: dataclasses.replace(STUDENT_FULL, expires_at=str(EXPIRY)),
    "a seat held by True": lambda: dataclasses.replace(SEAT_FULL, holder=True),
    "a class record using True vCPUs": lambda: dataclasses.replace(CLASS_FULL, vcpus_in_use=True),
    "a class record with a negative cutoff": lambda: dataclasses.replace(CLASS_FULL, cutoff=-1),
    "the seat True, read from seat 1": lambda: seat_from_item(True, dataclasses.replace(SEAT_FULL, number=1).to_item()),
    "the seat True, absent": lambda: seat_from_item(True, None),
}


@pytest.mark.parametrize("make", WRONG_TYPES.values(), ids=WRONG_TYPES.keys())
def test_a_record_made_with_a_value_of_the_wrong_type_is_refused(make: Callable[[], object]) -> None:
    with pytest.raises(RecordError):
        make()


@pytest.mark.parametrize("kind", [HostRow, StudentRecord, Seat, ClassRecord])
def test_an_item_of_another_kind_is_refused(kind: type[Record]) -> None:
    for record in (READY, STUDENT_FULL, SEAT_FULL, CLASS_FULL):
        if not isinstance(record, kind):
            with pytest.raises(RecordError):
                kind.from_item(record.to_item())


def test_absent_items() -> None:
    assert class_record_from_item(None) == ClassRecord(vcpus_in_use=0, launches=Launches.CLOSED, cutoff=None)
    seat = seat_from_item(3, None)
    assert (seat.number, seat.state, seat.holder) == (3, SeatState.FREE, None)
    assert seat_from_item(3, SEAT_FULL.to_item()) == SEAT_FULL
    with pytest.raises(RecordError):
        seat_from_item(4, SEAT_FULL.to_item())
    # A count the record was not given, and one the item does not hold, read as 0.
    assert all(STUDENT_NONE.count(size) == 0 for size in SIZE_NAMES)
    partial = changed(STUDENT_FULL, hosts={SIZE_NAMES[1]: Decimal(2)})
    read = StudentRecord.from_item(partial)
    assert [read.count(size) for size in SIZE_NAMES] == [0, 2, 0, 0]


def test_keys() -> None:
    partition, sort = HOSTS.partition_key.name, HOSTS.sort_key.name if HOSTS.sort_key else ""
    first, second = host_row_key(4242, "h1"), host_row_key(4242, "h2")
    assert first != second
    assert first[partition] == student_key(4242)[partition]
    assert first[partition] != host_row_key(4343, "h1")[partition]
    assert first != student_key(4242)
    assert seat_key(1)[partition] == seat_key(2)[partition]
    assert seat_key(1)[sort] != seat_key(2)[sort]
    others = {seat_key(1)[partition], CLASS_KEY[partition]}
    assert first[partition] not in others
    assert len(others) == 2
    kinds = {
        ItemKind.HOST_ROW: first,
        ItemKind.STUDENT: student_key(4242),
        ItemKind.SEAT: seat_key(7),
        ItemKind.CLASS: CLASS_KEY,
    }
    for kind, key in kinds.items():
        assert set(key) == {partition, sort}
        assert item_kind(key) is kind
    # Each record's item carries its own key.
    assert READY.to_item()[partition] == first[partition]
    for bad in ({partition: "student#4242", sort: "host#"}, {partition: "seat", sort: "seat#0"}, {partition: "x"}):
        with pytest.raises(RecordError):
            item_kind(bad)
