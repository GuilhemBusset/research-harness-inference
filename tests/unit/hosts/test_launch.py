"""A launch's transaction (`rhi_hosts.launch`), against a hosts table that moto creates with the keys
of `rhi_common.tables`, with no AWS credentials and no network."""

from __future__ import annotations

import dataclasses
import datetime
import secrets
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from rhi_common import retention
from rhi_common.host_causes import HostCause
from rhi_common.host_records import (
    CLASS_KEY,
    PARTITION,
    SEAT_PARTITION,
    SORT,
    ClassRecord,
    HostRow,
    HostState,
    Launches,
    Seat,
    SeatState,
    StudentRecord,
    seat_key,
    student_key,
)
from rhi_common.host_settings import HostSettings
from rhi_common.hosts import LATEST_END_SECONDS, HostRefusal
from rhi_common.students import CANARY_GITHUB_ID, SPIKE_GITHUB_ID_BASE
from rhi_common.tables import HOSTS
from rhi_hosts.launch import ATTEMPTS, Begun, begin, first_zone, take_back

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

COURSE_END = datetime.date(2027, 6, 30)
NOW = 1_800_000_000
STUDENT = 4242
OTHER = 4343
SEATS = (1, 2, 3)
ZONES = (("zone-a", "net-a"), ("zone-b", "net-b"), ("zone-c", "net-c"))
SETTINGS = HostSettings()


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    keys = (HOSTS.partition_key, HOSTS.sort_key)
    with mock_aws():
        yield boto3.resource("dynamodb").create_table(
            TableName=f"{HOSTS.name}-{secrets.token_hex(4)}",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": k.name, "AttributeType": k.type.value} for k in keys if k],
            KeySchema=[
                {"AttributeName": k.name, "KeyType": kind} for k, kind in zip(keys, ("HASH", "RANGE"), strict=True) if k
            ],
        )


def launch(table: Any, *, github_id: int = STUDENT, launch_id: str | None = None, **asked: Any) -> Begun:
    request: dict[str, Any] = {
        "alias": f"alias-{github_id % 1000}",
        "name": None,
        "size": "small",
        "minutes": None,
        "generation": 0,
        "seats": SEATS,
        "zones": ZONES,
        "settings": SETTINGS,
        "course_end": COURSE_END,
        "now": NOW,
    }
    return begin(table, github_id=github_id, launch_id=launch_id or secrets.token_hex(16), **(request | asked))


def set_class(table: Any, launches: Launches = Launches.OPEN, vcpus: int = 0) -> None:
    table.put_item(Item=ClassRecord(vcpus_in_use=vcpus, launches=launches, cutoff=None).to_item())


def put_seat(table: Any, number: int, state: SeatState, holder: int) -> None:
    table.put_item(Item=Seat(number, state, holder, None, retention.expires_at(COURSE_END)).to_item())


def items(table: Any) -> list[dict[str, Any]]:
    found = table.scan(ConsistentRead=True)["Items"]
    return sorted(found, key=lambda item: (item[PARTITION], item[SORT]))


def record(table: Any, github_id: int = STUDENT) -> StudentRecord:
    return StudentRecord.from_item(table.get_item(Key=student_key(github_id), ConsistentRead=True)["Item"])


def vcpus_in_use(table: Any) -> int:
    return int(table.get_item(Key=dict(CLASS_KEY), ConsistentRead=True)["Item"]["vcpus_in_use"])


def seat(table: Any, number: int) -> Seat:
    return Seat.from_item(table.get_item(Key=seat_key(number), ConsistentRead=True)["Item"])


def held_seats(table: Any) -> list[int]:
    answer = table.query(
        KeyConditionExpression="#p = :p",
        ExpressionAttributeNames={"#p": PARTITION},
        ExpressionAttributeValues={":p": SEAT_PARTITION},
        ConsistentRead=True,
    )
    return [seat.number for seat in map(Seat.from_item, answer["Items"]) if seat.state is SeatState.HELD]


def update(table: Any, key: dict[str, str], attribute: str, value: object) -> None:
    """Sets one attribute of an item, or one count of a student record's `hosts` (`hosts.<size>`)."""
    path = ".".join(f"#{n}" for n in range(len(attribute.split("."))))
    table.update_item(
        Key=key,
        UpdateExpression=f"SET {path} = :value",
        ExpressionAttributeNames={f"#{n}": part for n, part in enumerate(attribute.split("."))},
        ExpressionAttributeValues={":value": value},
    )


def cancellation(*codes: str) -> ClientError:
    error = {"Code": "TransactionCanceledException", "Message": "cancelled"}
    reasons = [{"Code": code} for code in codes]
    return ClientError({"Error": error, "CancellationReasons": reasons}, "TransactWriteItems")


class Meddling:
    """The hosts table, whose first transaction lets `meddle` write to the real table just before it
    is sent: the write in between a launch's read and its transaction."""

    def __init__(self, table: Any, meddle: Callable[[Any], object]) -> None:
        self.table, self.meddle = table, meddle
        self.name = table.name
        self.meta = SimpleNamespace(client=self)
        self.cancelled = 0
        # Each cancelled transaction's items whose condition failed, by their place in it.
        self.failed: list[list[int]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.table, name)

    def transact_write_items(self, **request: Any) -> object:
        meddle, self.meddle = self.meddle, None
        if meddle is not None:
            meddle(self.table)
        try:
            return self.table.meta.client.transact_write_items(**request)
        except ClientError as error:
            if error.response["Error"]["Code"] == "TransactionCanceledException":
                self.cancelled += 1
                reasons = [reason.get("Code") for reason in error.response.get("CancellationReasons") or []]
                self.failed.append([place for place, code in enumerate(reasons) if code == "ConditionalCheckFailed"])
            raise


def test_a_repeat_charges_nothing_twice(table: Any) -> None:
    set_class(table)
    launch_id = secrets.token_hex(16)
    first = launch(table, launch_id=launch_id, name="web")
    after_first = items(table)

    second = launch(table, launch_id=launch_id, name="web", now=NOW + 5)

    assert second == Begun(first.row, repeat=True)
    assert first.repeat is False
    assert items(table) == after_first
    assert record(table).count("small") == 1
    assert record(table).recent_launches == (NOW,)
    assert vcpus_in_use(table) == 2


def _named_web(table: Any) -> dict[str, Any]:
    launch(table, name="web")
    return {"name": "web"}


def _six_a_minute(table: Any) -> dict[str, Any]:
    put_seat(table, 1, SeatState.HELD, STUDENT)
    recent = tuple(NOW - 50 + at for at in range(SETTINGS.student_launches_per_minute))
    table.put_item(Item=StudentRecord(STUDENT, {}, 1, recent, retention.expires_at(COURSE_END)).to_item())
    return {}


def _one_large(table: Any) -> dict[str, Any]:
    launch(table, size="large")
    return {"size": "large"}


def _closed(table: Any) -> dict[str, Any]:
    set_class(table, Launches.CLOSED)
    return {}


def _near_the_cap(table: Any) -> dict[str, Any]:
    set_class(table, vcpus=SETTINGS.max_vcpus - 1)
    return {}


def _every_seat_held(table: Any) -> dict[str, Any]:
    for number in SEATS:
        put_seat(table, number, SeatState.HELD, OTHER + number)
    return {}


def _seat_draining(table: Any) -> dict[str, Any]:
    launch(table)
    put_seat(table, 1, SeatState.DRAINING, STUDENT)
    return {}


REFUSALS: dict[str, tuple[Callable[[Any], dict[str, Any]], dict[str, Any], HostCause]] = {
    "name in use": (_named_web, {}, HostCause.NAME_TAKEN),
    "malformed name": (lambda _: {}, {"name": "Web!"}, HostCause.REQUEST_REFUSED),
    "too short": (lambda _: {}, {"minutes": SETTINGS.lifetime_min_minutes - 1}, HostCause.LIFETIME_LIMIT),
    "past the latest end": (lambda _: {}, {"minutes": LATEST_END_SECONDS // 60 + 1}, HostCause.LIFETIME_LIMIT),
    "no length": (lambda _: {}, {"minutes": 0}, HostCause.REQUEST_REFUSED),
    "six a minute": (_six_a_minute, {}, HostCause.BUSY),
    "at the size's maximum": (_one_large, {}, HostCause.HOST_LIMIT),
    "closed": (_closed, {}, HostCause.HOSTS_CLOSED),
    "past the cap": (_near_the_cap, {}, HostCause.CLASS_LIMIT),
    "no seat free": (_every_seat_held, {}, HostCause.CLASS_LIMIT),
    "seat draining": (_seat_draining, {}, HostCause.BUSY),
}


@pytest.mark.parametrize(("setup", "asked", "cause"), REFUSALS.values(), ids=REFUSALS)
def test_each_refusal_writes_nothing(
    table: Any, setup: Callable[[Any], dict[str, Any]], asked: dict[str, Any], cause: HostCause
) -> None:
    set_class(table)
    asked = setup(table) | asked
    before = items(table)

    with pytest.raises(HostRefusal) as refused:
        launch(table, **asked)

    assert refused.value.cause is cause
    assert items(table) == before


def _first_medium(table: Any) -> object:
    launch(table, size="medium")


def _row_named_web(table: Any) -> None:
    """Another launch's row under the name `web`, and nothing else: only the row's condition fails."""
    table.put_item(Item=dataclasses.replace(_row(None), name="web", launch_id="1" * 32).to_item())


# The place of each item in the transaction: the row, the student record, the class record, the seat.
ROW, STUDENT_RECORD, CLASS_RECORD, SEAT = range(4)

IN_BETWEEN: dict[str, tuple[Callable[[Any], object] | None, Callable[[Any], object], dict[str, Any], HostCause]] = {
    "row: another launch takes the name": (
        None,
        _row_named_web,
        {"name": "web"},
        HostCause.NAME_TAKEN,
    ),
    "student record: the count reaches the maximum": (
        _first_medium,
        lambda t: update(t, student_key(STUDENT), "hosts.medium", SETTINGS.max_per_student["medium"]),
        {"size": "medium"},
        HostCause.HOST_LIMIT,
    ),
    "class record: the vCPUs reach the cap": (
        None,
        lambda t: update(t, dict(CLASS_KEY), "vcpus_in_use", SETTINGS.max_vcpus),
        {},
        HostCause.CLASS_LIMIT,
    ),
    "class record: launches close": (
        None,
        lambda t: update(t, dict(CLASS_KEY), "launches", Launches.CLOSED.value),
        {},
        HostCause.HOSTS_CLOSED,
    ),
    "seat: it drains": (
        lambda t: launch(t),
        lambda t: update(t, seat_key(1), "state", SeatState.DRAINING.value),
        {},
        HostCause.BUSY,
    ),
}


@pytest.mark.parametrize(("setup", "meddle", "asked", "cause"), IN_BETWEEN.values(), ids=IN_BETWEEN)
def test_each_condition_holds_against_a_write_in_between(
    table: Any,
    setup: Callable[[Any], object] | None,
    meddle: Callable[[Any], object],
    asked: dict[str, Any],
    cause: HostCause,
) -> None:
    set_class(table)
    if setup is not None:
        setup(table)
    meddling = Meddling(table, meddle)

    with pytest.raises(HostRefusal) as refused:
        launch(meddling, **asked)

    assert meddling.cancelled == 1
    # The item whose condition the write breaks, and it alone, cancels the transaction.
    held_by = {HostCause.NAME_TAKEN: ROW, HostCause.HOST_LIMIT: STUDENT_RECORD, HostCause.BUSY: SEAT}
    assert meddling.failed == [[held_by.get(cause, CLASS_RECORD)]]
    assert refused.value.cause is cause


def test_a_seat_taken_in_between_gives_way_to_the_next_free_one(table: Any) -> None:
    set_class(table)
    meddling = Meddling(table, lambda t: launch(t, github_id=OTHER))

    begun = launch(meddling)

    assert meddling.cancelled == 1
    assert begun.row.seat == 2
    assert seat(table, 1).holder == OTHER
    assert seat(table, 2).holder == STUDENT
    assert record(table).seat == 2


def test_two_first_launches_at_once(table: Any) -> None:
    set_class(table)
    second: list[Begun] = []
    # The second launch reads, finds no record and lands while the first's transaction is on its way.
    meddling = Meddling(table, lambda t: second.append(launch(t)))

    first = launch(meddling)

    assert meddling.cancelled == 1
    assert {first.row.name, second[0].row.name} == {"h1", "h2"}
    assert first.row.seat == second[0].row.seat == record(table).seat
    assert record(table).count("small") == 2
    assert held_seats(table) == [record(table).seat]


def test_a_repeat_is_seen_when_a_launch_commits_during_the_read(table: Any) -> None:
    set_class(table)
    launch(table, name="existing")
    launch_id = secrets.token_hex(16)
    landed: list[Begun] = []

    class Interleaved:
        """The hosts table, whose first query of the student lets the same launch land just before
        the query reads its last item: every item but that one is as it was before the launch."""

        def __getattr__(self, name: str) -> Any:
            return getattr(table, name)

        def query(self, **query: Any) -> dict[str, Any]:
            before = table.query(**query)
            if landed or query["ExpressionAttributeValues"][":p"] != student_key(STUDENT)[PARTITION]:
                return before
            landed.append(launch(table, launch_id=launch_id, name="web"))
            after = table.query(**query)
            return {**after, "Items": [*before["Items"][:-1], after["Items"][-1]]}

    repeated = launch(Interleaved(), launch_id=launch_id, name="worker")

    assert repeated == Begun(landed[0].row, repeat=True)
    assert record(table).count("small") == 2
    assert record(table).recent_launches == (NOW, NOW)
    assert vcpus_in_use(table) == 4


def test_a_repeat_is_seen_when_its_launch_fills_the_class_after_the_read(table: Any) -> None:
    set_class(table, vcpus=SETTINGS.max_vcpus - 2)
    launch_id = secrets.token_hex(16)
    landed: list[Begun] = []
    after_it: list[dict[str, Any]] = []

    def query(**query: Any) -> dict[str, Any]:
        answer = table.query(**query)
        if not landed:
            # The same launch lands once the student's partition is read, before the class record is.
            landed.append(launch(table, launch_id=launch_id, name="web"))
            after_it.extend(items(table))
        return answer

    interleaved = SimpleNamespace(name=table.name, query=query, get_item=table.get_item, meta=table.meta)

    repeated = launch(interleaved, launch_id=launch_id, name="web")

    assert repeated == Begun(landed[0].row, repeat=True)
    assert items(table) == after_it


def test_an_older_request_counts_a_launch_that_landed_after_it(table: Any) -> None:
    set_class(table)
    for at in range(NOW - 5, NOW):
        assert take_back(table, launch(table, now=at).row)
    # Five launches in the last minute: a sixth lands at NOW + 1 while a request of NOW is on its way.
    meddling = Meddling(table, lambda t: launch(t, name="newer", now=NOW + 1))

    with pytest.raises(HostRefusal) as refused:
        launch(meddling, name="older", now=NOW)

    assert refused.value.cause is HostCause.BUSY
    assert record(table).recent_launches == (*range(NOW - 5, NOW), NOW + 1)
    assert record(table).count("small") == 1
    assert vcpus_in_use(table) == 2


def test_a_rule_broken_before_the_last_transaction_is_its_cause(table: Any) -> None:
    set_class(table)
    sent: list[object] = []

    def conflicts_then_closes(**request: Any) -> object:
        sent.append(request)
        if len(sent) < ATTEMPTS:
            raise cancellation("TransactionConflict")
        update(table, dict(CLASS_KEY), "launches", Launches.CLOSED.value)
        return table.meta.client.transact_write_items(**request)

    double = SimpleNamespace(name=table.name, query=table.query, get_item=table.get_item)
    double.meta = SimpleNamespace(client=SimpleNamespace(transact_write_items=conflicts_then_closes))

    with pytest.raises(HostRefusal) as refused:
        launch(double)

    assert refused.value.cause is HostCause.HOSTS_CLOSED
    assert len(sent) == ATTEMPTS


def test_a_cancellation_no_rule_explains_ends_busy(table: Any) -> None:
    set_class(table)
    before = items(table)
    sent: list[object] = []

    def cancelled(**request: Any) -> None:
        sent.append(request)
        raise cancellation("TransactionConflict")

    double = SimpleNamespace(name=table.name, query=table.query, get_item=table.get_item)
    double.meta = SimpleNamespace(client=SimpleNamespace(transact_write_items=cancelled))

    with pytest.raises(HostRefusal) as refused:
        launch(double)

    assert refused.value.cause is HostCause.BUSY
    assert len(sent) == ATTEMPTS
    assert items(table) == before


def test_a_throttled_cancellation_is_tried_again(table: Any) -> None:
    """A cancellation for a reason that is no launch rule's, a throttled item, is read again and
    tried again; the caller sees only the launch that lands."""
    set_class(table)
    sent: list[object] = []

    def throttled_once(**request: Any) -> object:
        sent.append(request)
        if len(sent) == 1:
            raise cancellation("None", "ThrottlingError")
        return table.meta.client.transact_write_items(**request)

    double = SimpleNamespace(name=table.name, query=table.query, get_item=table.get_item)
    double.meta = SimpleNamespace(client=SimpleNamespace(transact_write_items=throttled_once))

    begun = launch(double)

    assert not begun.repeat and len(sent) == 2
    assert HostRow.from_item(table.get_item(Key=begun.row.key())["Item"]) == begun.row


def test_the_row_written(table: Any) -> None:
    set_class(table)
    expires = retention.expires_at(COURSE_END)

    launch_id = secrets.token_hex(16)
    begun = launch(table, launch_id=launch_id, minutes=30, generation=3)

    stored = HostRow.from_item(table.get_item(Key=begun.row.key(), ConsistentRead=True)["Item"])
    assert stored == begun.row
    assert (stored.github_id, stored.name, stored.launch_id) == (STUDENT, "h1", launch_id)
    assert (stored.state, stored.version, stored.created_at) == (HostState.LAUNCHING, 1, NOW)
    assert (stored.ends_at, stored.latest_end) == (NOW + 30 * 60, NOW + LATEST_END_SECONDS)
    assert (stored.alias, stored.seat, stored.size) == ("alias-242", 1, "small")
    assert stored.generation == 3
    # A student with no host starts in the zone at the place of their GitHub ID.
    assert (stored.attempt, stored.attempt_subnet) == (1, ZONES[STUDENT % len(ZONES)][1])
    assert (stored.instance_id, stored.zone, stored.key_hash) == (None, None, None)
    assert stored.expires_at == record(table).expires_at == seat(table, 1).expires_at == expires

    # A later launch under a moved course end: the row and the record carry the same new expiry.
    later_end = COURSE_END + datetime.timedelta(days=30)
    second = launch(table, course_end=later_end)
    assert second.row.name == "h2"
    assert second.row.expires_at == record(table).expires_at == retention.expires_at(later_end)

    set_class(table, Launches.CANARY)
    assert launch(table, github_id=CANARY_GITHUB_ID).row.seat == 2
    assert launch(table, github_id=SPIKE_GITHUB_ID_BASE + 1).row.seat == 3
    with pytest.raises(HostRefusal) as refused:
        launch(table, github_id=OTHER)
    assert refused.value.cause is HostCause.HOSTS_CLOSED

    table.delete_item(Key=dict(CLASS_KEY))
    with pytest.raises(HostRefusal) as refused:
        launch(table, github_id=OTHER)
    assert refused.value.cause is HostCause.HOSTS_CLOSED


def _row(zone: str | None) -> HostRow:
    placed = {"instance_id": "instance-1", "private_address": "10.0.0.1", "zone": zone} if zone else {}
    return dataclasses.replace(
        HostRow(
            github_id=STUDENT,
            name="h1",
            alias="otter",
            launch_id="0" * 32,
            size="small",
            state=HostState.LAUNCHING,
            version=1,
            created_at=NOW,
            ends_at=NOW + 60,
            latest_end=NOW + 120,
            seat=1,
            attempt=1,
            attempt_subnet="net-a",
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
            expires_at=NOW + 600,
        ),
        **placed,
    )


def test_first_zone() -> None:
    zones = [zone for zone, _ in ZONES]

    assert first_zone([_row("zone-c"), _row("zone-b"), _row("zone-c"), _row(None)], STUDENT, zones) == "zone-c"
    assert first_zone([_row("zone-c"), _row("zone-b")], STUDENT, zones) == "zone-b"
    alone = {first_zone([_row(None)], github_id, zones) for github_id in (STUDENT, STUDENT + 1)}
    assert len(alone) == 2


def test_take_back(table: Any) -> None:
    set_class(table)

    begun = launch(table)
    assert take_back(table, begun.row) is True

    assert "Item" not in table.get_item(Key=begun.row.key(), ConsistentRead=True)
    assert record(table).count("small") == 0
    assert record(table).recent_launches == (NOW,)
    assert vcpus_in_use(table) == 0
    assert (seat(table, 1).state, seat(table, 1).holder) == (SeatState.HELD, STUDENT)

    placed = launch(table, now=NOW + 1)
    table.update_item(
        Key=placed.row.key(),
        UpdateExpression="SET instance_id = :i, private_address = :a, #zone = :z",
        ExpressionAttributeNames={"#zone": "zone"},
        ExpressionAttributeValues={":i": "instance-1", ":a": "10.0.0.1", ":z": "zone-a"},
    )
    moved = launch(table, now=NOW + 2)
    update(table, moved.row.key(), "version", 2)
    before = items(table)

    assert take_back(table, placed.row) is False
    assert take_back(table, moved.row) is False
    assert items(table) == before


def test_take_back_is_tried_again_after_a_conflict(table: Any) -> None:
    set_class(table)
    begun = launch(table)
    sent: list[object] = []

    def conflict_once(**request: Any) -> object:
        sent.append(request)
        if len(sent) == 1:
            raise cancellation("TransactionConflict", "None", "None")
        return table.meta.client.transact_write_items(**request)

    double = SimpleNamespace(
        name=table.name, meta=SimpleNamespace(client=SimpleNamespace(transact_write_items=conflict_once))
    )

    assert take_back(double, begun.row) is True
    assert len(sent) == 2
    assert vcpus_in_use(table) == 0
