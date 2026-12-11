"""A launch's transaction: the row, the student's count, the class's vCPUs and the seat, or one
cause (agent hosts, sections 5.1, 5.4 and 5.5).

The hosts API is the only role that launches a host, and the maximums per student and the class
cap hold because a launch is one DynamoDB transaction: IAM cannot count instances, and a count read
from EC2 lags. `begin` makes the first two steps of a launch, each of which can be repeated safely:

1. One consistent query reads the student's rows and record. A row with the request's launch ID
   makes the request a repeat: its row is returned, and nothing is written or charged twice.
2. Otherwise the rules are applied to that read, to a consistent read of the class record and, at a
   student's first launch, to a consistent read of every seat. A refusal writes nothing, and stands
   only if the student's partition, read again after those reads, holds no row with the request's
   launch ID: the same launch landing in between is a repeat, not a refusal. A launch
   that passes is one `TransactWriteItems` over at most four items, whose conditions hold the same
   rules against a write that landed in between:

   | Item | Write | Conditions |
   | --- | --- | --- |
   | Host row | put, `launching` at version 1 | no item has its key (`name_taken`) |
   | Student record | first launch: put, a count of 1, the seat, `now` in `recent_launches` | none exists |
   | | later launch: count raised by 1, `recent_launches` moved on | the count is below the maximum (`host_limit`), the times are those read |
   | Class record | `vcpus_in_use` raised by the size's vCPUs | the sum stays within `max_vcpus` (`class_limit`), launches are open to the student (`hosts_closed`) |
   | Seat | first launch: put `held` by the student | no item, or a free one |
   | | later launch: a check | `held` by the student (`busy` while it drains) |

A cancelled transaction reads again, with consistent reads, and applies the same rules to what it
now finds: the cause of the rule now broken is the refusal, a second first launch of the student
goes on as a later launch with the seat the first one took, and a seat that another student took
gives way to the next free one. A cancellation that no rule explains is tried again, `ATTEMPTS`
transactions in all; the rules are applied to one more read after the last, and a launch that still
passes them is refused with `busy`.

Choices of the issue that the design does not make: the seat taken is the lowest-numbered of the
deployment's seats with no item or a free one; a launch counts towards the launches a minute once
its transaction lands, and taking it back does not give that back; a launch past that limit is
`busy`; and the first attempt's zone is `first_zone`'s.

`take_back` is the way back of section 5.4: when EC2 refuses definitely, one transaction deletes the
row and gives back the counts. The seat stays the student's, and `recent_launches` stays as it is.
`give_back` is that transaction, for a `launching` row and for an `ending` one at its end: it says
whether a condition failed, and raises a cancellation for another reason. The sweeper takes a
`launching` row back with `take_back` and deletes an `ending` one at its end with `give_back`.

The table is the table resource of the AWS SDK; its client takes the items' values as the resource
does. Every refusal is a `rhi_common.hosts.HostRefusal`, which carries one cause of
`rhi_common.host_causes` and no text from AWS.
"""

from __future__ import annotations

import datetime
import secrets
import time
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from rhi_common import retention
from rhi_common.host_causes import HostCause
from rhi_common.host_records import (
    CLASS_KEY,
    PARTITION,
    SEAT_PARTITION,
    ClassRecord,
    HostRow,
    HostState,
    ItemKind,
    Launches,
    Seat,
    SeatState,
    StudentRecord,
    class_record_from_item,
    item_kind,
    seat_from_item,
    seat_key,
    student_key,
)
from rhi_common.host_settings import SIZE_NAMES, HostSettings, size_vcpus
from rhi_common.hosts import (
    HostRefusal,
    first_free_name,
    is_launch_id,
    is_name,
    launch_allowed,
    launch_ends,
    recent_launches_after,
)
from rhi_common.students import CANARY_GITHUB_ID, SPIKE_GITHUB_ID_BASE

if TYPE_CHECKING:
    from collections.abc import Sequence

# How many times a launch, or a take-back, is tried before a race it keeps losing ends it.
ATTEMPTS = 5

_CANCELLED = "TransactionCanceledException"
# What a cancelled transaction reports for an item whose condition failed.
_CONDITION_FAILED = "ConditionalCheckFailed"
# What a cancelled take-back may report for an item and still be tried again: no condition failed.
_CONFLICT_REASONS = frozenset({"None", "TransactionConflict"})
_NAMES = {
    "#p": PARTITION,
    "#hosts": "hosts",
    "#recent": "recent_launches",
    "#seat": "seat",
    "#expires": "expires_at",
    "#vcpus": "vcpus_in_use",
    "#launches": "launches",
    "#state": "state",
    "#holder": "holder",
    "#launch": "launch_id",
    "#version": "version",
    "#instance": "instance_id",
}


@dataclass(frozen=True)
class Begun:
    """A launch's row, and whether the request was a repeat of a launch already begun."""

    row: HostRow
    repeat: bool


@dataclass(frozen=True)
class _Student:
    """What one consistent query of the student's partition found: the rows and the record."""

    rows: tuple[HostRow, ...]
    record: StudentRecord | None


@dataclass(frozen=True)
class _Plan:
    """The launch's row and what its transaction writes."""

    row: HostRow
    items: list[dict[str, Any]]


def first_zone(rows: Sequence[HostRow], github_id: int, zones: Sequence[str]) -> str:
    """The zone of a launch's first attempt: the zone that holds most of the student's rows that
    name one of `zones`, the earlier in their order on a tie; with no such row, the zone at the
    place of the student's GitHub ID modulo the number of zones."""
    if not zones:
        raise ValueError("there is no zone")
    counts = Counter(row.zone for row in rows if row.zone in zones)
    # `max` keeps the first of the zones that hold most rows, in the order given.
    most = max(zones, key=lambda zone: counts[zone])
    return most if counts[most] else zones[github_id % len(zones)]


def _student(table: Any, github_id: int) -> _Student:
    """The student's rows and record, read with one consistent query of the student's partition.

    A query is not isolated from a transaction that commits while it reads: each item is the latest
    committed when it is read. The query runs backwards, so that the record (`student`, after every
    `host#` row) is read before the rows. A launch committed before the record was read then has its
    row in the read too, so a repeat is always seen; and a launch that committed after it changed
    the record, so the transaction's conditions on the record cancel it and the rules read again.
    """
    query: dict[str, Any] = {
        "KeyConditionExpression": "#p = :p",
        "ExpressionAttributeNames": {"#p": PARTITION},
        "ExpressionAttributeValues": {":p": student_key(github_id)[PARTITION]},
        "ConsistentRead": True,
        "ScanIndexForward": False,
    }
    rows: list[HostRow] = []
    record: StudentRecord | None = None
    while True:
        answer = table.query(**query)
        for item in answer.get("Items") or []:
            kind = item_kind(item)
            if kind is ItemKind.HOST_ROW:
                rows.append(HostRow.from_item(item))
            elif kind is ItemKind.STUDENT:
                record = StudentRecord.from_item(item)
        if "LastEvaluatedKey" not in answer:
            return _Student(tuple(rows), record)
        query["ExclusiveStartKey"] = answer["LastEvaluatedKey"]


def _repeated(student: _Student, launch_id: str) -> HostRow | None:
    """The student's row with the launch ID, if the request repeats a launch already begun."""
    return next((row for row in student.rows if row.launch_id == launch_id), None)


def _class_record(table: Any) -> ClassRecord:
    """The class record, read consistently; an absent one reads as `closed`."""
    return class_record_from_item(table.get_item(Key=dict(CLASS_KEY), ConsistentRead=True).get("Item"))


def _seats(table: Any) -> dict[int, Seat]:
    """Every seat that has an item, by number, read with one consistent query."""
    query: dict[str, Any] = {
        "KeyConditionExpression": "#p = :p",
        "ExpressionAttributeNames": {"#p": PARTITION},
        "ExpressionAttributeValues": {":p": SEAT_PARTITION},
        "ConsistentRead": True,
    }
    found: dict[int, Seat] = {}
    while True:
        answer = table.query(**query)
        for item in answer.get("Items") or []:
            seat = Seat.from_item(item)
            found[seat.number] = seat
        if "LastEvaluatedKey" not in answer:
            return found
        query["ExclusiveStartKey"] = answer["LastEvaluatedKey"]


def _free_seat(table: Any, seats: Sequence[int]) -> int | None:
    """The lowest-numbered of the deployment's seats with no item or a free one; `None` if none is."""
    found = _seats(table)
    free = [number for number in seats if number not in found or found[number].state is SeatState.FREE]
    return min(free, default=None)


def _own_seat(table: Any, number: int) -> Seat:
    """The student's seat, read consistently."""
    return seat_from_item(number, table.get_item(Key=seat_key(number), ConsistentRead=True).get("Item"))


def _privileged(github_id: int) -> bool:
    """Whether launches are open to the student while they are `canary`: the canary or a spikes' student."""
    return github_id == CANARY_GITHUB_ID or github_id >= SPIKE_GITHUB_ID_BASE


def _open_to(launches: Launches, github_id: int) -> bool:
    return launches is Launches.OPEN or (launches is Launches.CANARY and _privileged(github_id))


def _plan(
    table: Any,
    student: _Student,
    *,
    github_id: int,
    alias: str,
    launch_id: str,
    name: str | None,
    size: str,
    minutes: int | None,
    generation: int,
    seats: Sequence[int],
    zones: Sequence[tuple[str, str]],
    settings: HostSettings,
    expires: int,
    now: int,
) -> _Plan:
    """The launch's transaction, or the `HostRefusal` of the first rule the read breaks."""
    rows, record = student.rows, student.record
    if name is not None and any(row.name == name for row in rows):
        raise HostRefusal(HostCause.NAME_TAKEN)
    chosen = name if name is not None else first_free_name(row.name for row in rows)
    ends_at, latest_end = launch_ends(now, minutes, settings)
    recent = record.recent_launches if record is not None else ()
    # The launches a minute are counted at the latest of `now` and the launches already charged: a
    # request whose `now` is older than a launch that landed while it was on its way neither leaves
    # that launch out of the count nor drops its time from the record.
    clock = max((now, *recent))
    if not launch_allowed(recent, clock, settings):
        raise HostRefusal(HostCause.BUSY)
    maximum = settings.max_per_student[size]
    count = record.count(size) if record is not None else 0
    if count >= maximum:
        raise HostRefusal(HostCause.HOST_LIMIT)
    vcpus = size_vcpus(size)
    record_of_class = _class_record(table)
    if not _open_to(record_of_class.launches, github_id):
        raise HostRefusal(HostCause.HOSTS_CLOSED)
    if record_of_class.vcpus_in_use + vcpus > settings.max_vcpus:
        raise HostRefusal(HostCause.CLASS_LIMIT)
    if record is None:
        seat = _free_seat(table, seats)
        if seat is None:
            raise HostRefusal(HostCause.CLASS_LIMIT)
    else:
        seat = record.seat
        own = _own_seat(table, seat)
        # A record names a seat held by its student, or draining until the sweeper frees it.
        if own.state is not SeatState.HELD or own.holder != github_id:
            raise HostRefusal(HostCause.BUSY)

    zone_names = [zone for zone, _ in zones]
    subnet = dict(zones)[first_zone(rows, github_id, zone_names)]
    row = HostRow(
        github_id=github_id,
        name=chosen,
        alias=alias,
        launch_id=launch_id,
        size=size,
        state=HostState.LAUNCHING,
        version=1,
        created_at=now,
        ends_at=ends_at,
        latest_end=latest_end,
        seat=seat,
        attempt=1,
        attempt_subnet=subnet,
        instance_id=None,
        private_address=None,
        zone=None,
        generation=generation,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=None,
        ssh_host_key=None,
        ending_since=None,
        unseen_since=None,
        expires_at=expires,
    )
    name_of_table = table.name
    items: list[dict[str, Any]] = [
        {
            "Put": {
                "TableName": name_of_table,
                "Item": row.to_item(),
                "ConditionExpression": "attribute_not_exists(#p)",
                "ExpressionAttributeNames": {"#p": PARTITION},
            }
        }
    ]
    if record is None:
        first = StudentRecord(
            github_id=github_id, hosts={size: 1}, seat=seat, recent_launches=(now,), expires_at=expires
        )
        items.append(
            {
                "Put": {
                    "TableName": name_of_table,
                    "Item": first.to_item(),
                    "ConditionExpression": "attribute_not_exists(#p)",
                    "ExpressionAttributeNames": {"#p": PARTITION},
                }
            }
        )
    else:
        items.append(
            {
                "Update": {
                    "TableName": name_of_table,
                    "Key": student_key(github_id),
                    # A size the record holds no count for counts 0, as `StudentRecord` reads it.
                    "UpdateExpression": (
                        "SET #hosts.#size = if_not_exists(#hosts.#size, :zero) + :one, "
                        "#recent = :recent, #expires = :expires"
                    ),
                    "ConditionExpression": (
                        "#seat = :seat AND #recent = :read "
                        "AND (attribute_not_exists(#hosts.#size) OR #hosts.#size < :max)"
                    ),
                    # `#size` names the size's key in the map of counts.
                    "ExpressionAttributeNames": {**_pick("#hosts", "#recent", "#expires", "#seat"), "#size": size},
                    "ExpressionAttributeValues": {
                        ":zero": 0,
                        ":one": 1,
                        ":recent": list(recent_launches_after(record.recent_launches, clock)),
                        ":expires": expires,
                        ":seat": seat,
                        ":read": list(record.recent_launches),
                        ":max": maximum,
                    },
                }
            }
        )
    if _privileged(github_id):
        open_condition = "#launches IN (:open, :canary)"
        open_values = {":open": Launches.OPEN.value, ":canary": Launches.CANARY.value}
    else:
        open_condition = "#launches = :open"
        open_values = {":open": Launches.OPEN.value}
    items.append(
        {
            "Update": {
                "TableName": name_of_table,
                "Key": dict(CLASS_KEY),
                "UpdateExpression": "SET #vcpus = #vcpus + :vcpus",
                # DynamoDB compares with a value: the most vCPUs in use that leave room for this host.
                "ConditionExpression": f"#vcpus <= :room AND {open_condition}",
                "ExpressionAttributeNames": _pick("#vcpus", "#launches"),
                "ExpressionAttributeValues": {":vcpus": vcpus, ":room": settings.max_vcpus - vcpus, **open_values},
            }
        }
    )
    if record is None:
        taken = Seat(number=seat, state=SeatState.HELD, holder=github_id, empty_since=None, expires_at=expires)
        items.append(
            {
                "Put": {
                    "TableName": name_of_table,
                    "Item": taken.to_item(),
                    "ConditionExpression": "attribute_not_exists(#p) OR #state = :free",
                    "ExpressionAttributeNames": _pick("#p", "#state"),
                    "ExpressionAttributeValues": {":free": SeatState.FREE.value},
                }
            }
        )
    else:
        items.append(
            {
                "ConditionCheck": {
                    "TableName": name_of_table,
                    "Key": seat_key(seat),
                    "ConditionExpression": "#state = :held AND #holder = :me",
                    "ExpressionAttributeNames": _pick("#state", "#holder"),
                    "ExpressionAttributeValues": {":held": SeatState.HELD.value, ":me": github_id},
                }
            }
        )
    return _Plan(row, items)


def _pick(*placeholders: str) -> dict[str, str]:
    return {placeholder: _NAMES[placeholder] for placeholder in placeholders}


def _cancellation(error: ClientError) -> list[str] | None:
    """The codes of a cancelled transaction's items, or `None` when the error is no cancellation."""
    if error.response.get("Error", {}).get("Code") != _CANCELLED:
        return None
    return [reason.get("Code", "None") for reason in error.response.get("CancellationReasons") or []]


def _pause(attempt: int) -> None:
    """A short wait before trying again, longer at each attempt, with jitter."""
    time.sleep(min(0.02 * 2**attempt, 0.25) * (1 + secrets.randbelow(100) / 100))


def begin(
    table: Any,
    *,
    github_id: int,
    alias: str,
    launch_id: str,
    name: str | None,
    size: str,
    minutes: int | None,
    generation: int,
    seats: Sequence[int],
    zones: Sequence[tuple[str, str]],
    settings: HostSettings,
    course_end: datetime.date,
    now: int,
) -> Begun:
    """Begins a launch: its row and whether the request was a repeat, or a `HostRefusal`.

    `table` is the hosts table, as the table resource of the AWS SDK; `name` and `minutes` are
    `None` when the request asks none; `generation` is the student's revocation generation;
    `seats` the deployment's seat numbers; `zones` the zones in order, each with its subnet; and
    `now` the time in whole seconds since the epoch.
    """
    if not is_launch_id(launch_id):
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    expires = retention.expires_at(course_end)
    # One read more than there are transactions: after the last cancellation, the rules are applied
    # once more, so that a rule a write in between broke is still the refusal's cause.
    for attempt in range(ATTEMPTS + 1):
        if attempt:
            _pause(attempt)
        student = _student(table, github_id)
        repeated = _repeated(student, launch_id)
        if repeated is not None:
            return Begun(repeated, repeat=True)
        if (name is not None and not is_name(name)) or size not in SIZE_NAMES:
            raise HostRefusal(HostCause.REQUEST_REFUSED)
        try:
            plan = _plan(
                table,
                student,
                github_id=github_id,
                alias=alias,
                launch_id=launch_id,
                name=name,
                size=size,
                minutes=minutes,
                generation=generation,
                seats=seats,
                zones=zones,
                settings=settings,
                expires=expires,
                now=now,
            )
        except HostRefusal:
            # The class record and the seats are read after the student's partition: the same
            # launch may have landed in between and be what a rule now finds broken. A refusal
            # stands only if the student's partition, read again after them, holds no such row.
            repeated = _repeated(_student(table, github_id), launch_id)
            if repeated is not None:
                return Begun(repeated, repeat=True)
            raise
        if attempt == ATTEMPTS:
            break
        try:
            table.meta.client.transact_write_items(TransactItems=plan.items)
        except ClientError as error:
            if _cancellation(error) is None:
                raise
            # Read again: the rule the new read breaks is the cause, or the launch is tried again.
            continue
        return Begun(plan.row, repeat=False)
    raise HostRefusal(HostCause.BUSY)


def give_back(table: Any, row: HostRow) -> bool:
    """One transaction that deletes the row and gives back the student's count of its size and the
    class's vCPUs, leaving the seat and `recent_launches`. Whether it landed: `False` when a
    condition failed, another writer having got there first.

    The row is deleted only while it is that launch, in the state read and at the version read; a
    `launching` row also only while it names no instance. The count is lowered only while it is at
    least one, and the vCPUs only while they are at least the size's. A cancellation that reports
    only conflicts is tried again, `ATTEMPTS` transactions in all; any other error, or the last
    cancellation by conflicts, raises as the SDK raised it.
    """
    vcpus = size_vcpus(row.size)
    condition = "#launch = :launch AND #state = :state AND #version = :version"
    names = _pick("#launch", "#state", "#version")
    if row.state is HostState.LAUNCHING:
        condition += " AND attribute_not_exists(#instance)"
        names |= _pick("#instance")
    items: list[dict[str, Any]] = [
        {
            "Delete": {
                "TableName": table.name,
                "Key": row.key(),
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": {
                    ":launch": row.launch_id,
                    ":state": row.state.value,
                    ":version": row.version,
                },
            }
        },
        {
            "Update": {
                "TableName": table.name,
                "Key": student_key(row.github_id),
                "UpdateExpression": "SET #hosts.#size = #hosts.#size - :one",
                "ConditionExpression": "#hosts.#size >= :one",
                "ExpressionAttributeNames": {**_pick("#hosts"), "#size": row.size},
                "ExpressionAttributeValues": {":one": 1},
            }
        },
        {
            "Update": {
                "TableName": table.name,
                "Key": dict(CLASS_KEY),
                "UpdateExpression": "SET #vcpus = #vcpus - :vcpus",
                "ConditionExpression": "#vcpus >= :vcpus",
                "ExpressionAttributeNames": _pick("#vcpus"),
                "ExpressionAttributeValues": {":vcpus": vcpus},
            }
        },
    ]
    for attempt in range(ATTEMPTS):
        if attempt:
            _pause(attempt)
        try:
            table.meta.client.transact_write_items(TransactItems=items)
        except ClientError as error:
            codes = _cancellation(error)
            if codes is not None and _CONDITION_FAILED in codes:
                return False
            if codes is None or attempt == ATTEMPTS - 1 or not all(code in _CONFLICT_REASONS for code in codes):
                raise
            continue
        return True
    raise AssertionError("unreachable: the last attempt returns or raises")


def take_back(table: Any, row: HostRow, *, strict: bool = False) -> bool:
    """Takes a launch back: `give_back` on the row as a `launching` one, with no instance. Whether
    the launch was taken back: a condition that fails gives nothing back, and so does another
    cancellation, which raises instead with `strict`, for a caller that tells the two apart (the
    sweeper). An error that is no cancellation raises."""
    if row.state is not HostState.LAUNCHING:
        return False
    try:
        return give_back(table, row)
    except ClientError as error:
        if strict or _cancellation(error) is None:
            raise
        return False
