"""The five tables, the hosts table and their keys (`rhi_common.tables`), and every item against
its table's keys."""

from __future__ import annotations

import inspect
from collections.abc import Mapping

import pytest

from rhi_common import host_records, records, students, tables
from rhi_common.host_records import ClassRecord, HostRow, HostState, Launches, Seat, SeatState, StudentRecord
from rhi_common.host_settings import SIZE_NAMES
from rhi_common.records import InstanceHeartbeat, ScalerNote, Session
from rhi_common.students import Lease, RevocationGeneration, RosterEntry, StudentKey, UsageDay
from rhi_common.tables import (
    HEARTBEATS,
    HOSTS,
    KEYS,
    POOL_STATE,
    ROSTER,
    USAGE,
    AttributeType,
    KeyAttribute,
    Table,
)

NOW = 1_800_000_000

type Record = (
    StudentKey
    | RosterEntry
    | UsageDay
    | RevocationGeneration
    | ScalerNote
    | Session
    | InstanceHeartbeat
    | HostRow
    | StudentRecord
    | Seat
    | ClassRecord
)

# One of every item of `rhi_common.students`, `rhi_common.records` and `rhi_common.host_records`,
# with the table it goes to.
ITEMS: list[tuple[Table, Record]] = [
    (
        KEYS,
        StudentKey(
            key_hash="ab" * 32,
            github_id=4242,
            alias="otter",
            installation=None,
            issued_at=NOW,
            expires_at=NOW + 86400,
            revoked_at=None,
            concurrency_limit=4,
        ),
    ),
    (
        ROSTER,
        RosterEntry(
            github_id=4242,
            alias="otter",
            concurrency_limit=4,
            added_at=NOW,
            expires_at=NOW + 86400,
        ),
    ),
    (
        USAGE,
        UsageDay(
            github_id=4242,
            day="2027-01-15",
            alias="otter",
            expires_at=NOW + 86400,
            leases={"req-1": Lease(expires=NOW + 1800)},
        ),
    ),
    (KEYS, RevocationGeneration(github_id=4242, generation=1, expires_at=NOW + 86400)),
    (POOL_STATE, ScalerNote(pool="mock", capacity_asked=1, no_capacity_at=None, written_at=NOW)),
    (
        POOL_STATE,
        Session(pool="mock", instances=1, starts_at=NOW, ends_at=NOW + 3600, set_by="instructor", set_at=NOW),
    ),
    (
        HEARTBEATS,
        InstanceHeartbeat(
            instance="instance-1",
            pool="mock",
            running=1,
            waiting=0,
            image_digest="sha256:" + "ab" * 32,
            model_revision="rev-1",
            stage="serving",
            written_at=NOW,
        ),
    ),
    (
        HOSTS,
        HostRow(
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
            seat=1,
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
            expires_at=NOW + 86400,
        ),
    ),
    (HOSTS, StudentRecord(github_id=4242, hosts={}, seat=1, recent_launches=(NOW,), expires_at=NOW + 86400)),
    (HOSTS, Seat(number=1, state=SeatState.HELD, holder=4242, empty_since=None, expires_at=NOW + 86400)),
    (HOSTS, ClassRecord(vcpus_in_use=2, launches=Launches.OPEN, cutoff=None)),
]

PYTHON_TYPE = {AttributeType.STRING: str, AttributeType.NUMBER: int}


def carries(item: Mapping[str, object], key: KeyAttribute | None) -> bool:
    """Whether the item holds the key attribute with a value of its type; true of a key the table lacks."""
    return key is None or type(item.get(key.name)) is PYTHON_TYPE[key.type]


def test_the_tables_are_the_five_of_the_design() -> None:
    """The table of the issue's Context, written out: a key that changes here replaces a table."""
    described = {
        table.name: (
            (table.partition_key.name, table.partition_key.type.value),
            table.sort_key and (table.sort_key.name, table.sort_key.type.value),
            {
                index.name: (
                    (index.partition_key.name, index.partition_key.type.value),
                    index.sort_key and (index.sort_key.name, index.sort_key.type.value),
                )
                for index in table.indexes
            },
            table.expiry_attribute,
        )
        for table in tables.TABLES
    }
    assert described == {
        "keys": (
            ("key_hash", "S"),
            None,
            {"by_student": (("github_id", "N"), ("issued_at", "N"))},
            "expires_at",
        ),
        "roster": (("github_id", "N"), None, {"by_alias": (("alias", "S"), None)}, "expires_at"),
        "usage": (("github_id", "N"), ("day", "S"), {}, "expires_at"),
        "pool-state": (("pool", "S"), ("record", "S"), {}, "expires_at"),
        "heartbeats": (("pool", "S"), ("source", "S"), {}, "expires_at"),
    }
    assert len(tables.TABLES) == 5


def test_the_hosts_table_has_its_keys_and_stays_out_of_the_stacks_tables() -> None:
    """The stacks build `TABLES`; no stack builds the hosts table yet."""
    assert HOSTS.name == "hosts"
    assert (HOSTS.partition_key.name, HOSTS.partition_key.type) == ("partition", AttributeType.STRING)
    assert HOSTS.sort_key is not None
    assert (HOSTS.sort_key.name, HOSTS.sort_key.type) == ("entry", AttributeType.STRING)
    assert HOSTS.indexes == ()
    assert HOSTS.expiry_attribute == "expires_at"
    assert HOSTS not in tables.TABLES


def test_the_pool_state_records_and_the_mark_of_the_memory() -> None:
    assert set(tables.POOL_STATE_RECORDS) == {"note", "memory", "session"}
    # The session switch has no key any more.
    assert not hasattr(tables, "SESSION_SWITCH_KEY")
    assert tables.MEMORY_RECORD == "memory"
    assert tables.LAUNCH_SUSPENDED == "launch_suspended"


def test_every_item_class_of_both_modules_is_checked() -> None:
    item_classes = {
        cls
        for module in (students, records, host_records)
        for _, cls in inspect.getmembers(module, inspect.isclass)
        if cls.__module__ == module.__name__ and hasattr(cls, "to_item")
    }
    assert item_classes == {type(record) for _, record in ITEMS}


@pytest.mark.parametrize(("table", "record"), ITEMS, ids=lambda value: getattr(value, "name", type(value).__name__))
def test_every_item_carries_its_tables_keys(table: Table, record: Record) -> None:
    item = record.to_item()
    assert carries(item, table.partition_key)
    assert table.sort_key is None or table.sort_key.name in item
    assert carries(item, table.sort_key)
    # An item that expires does so by its table's expiry attribute, a whole number of seconds.
    if table.expiry_attribute in item:
        assert type(item[table.expiry_attribute]) is int


def test_the_pool_state_items_are_records_of_the_table() -> None:
    for table, record in ITEMS:
        if table is POOL_STATE:
            assert record.to_item()["record"] in tables.POOL_STATE_RECORDS


def test_the_key_item_carries_the_keys_of_by_student() -> None:
    index = KEYS.index("by_student")
    item = ITEMS[0][1].to_item()
    assert index.sort_key is not None
    assert carries(item, index.partition_key)
    assert carries(item, index.sort_key)


def test_the_roster_item_carries_the_key_of_by_alias() -> None:
    index = ROSTER.index("by_alias")
    item = ITEMS[1][1].to_item()
    assert index.sort_key is None
    assert carries(item, index.partition_key)


def test_no_item_of_a_student_carries_the_token_budget() -> None:
    """No key, entry, day or lease is written with a budget's attribute (ADR 0003, decisions 2 and 3)."""
    for _, record in ITEMS:
        if isinstance(record, (StudentKey, RosterEntry, UsageDay)):
            item = record.to_item()
            names = set(item)
            leases = item.get("leases", {})
            assert isinstance(leases, Mapping)
            for lease in leases.values():
                assert isinstance(lease, Mapping)
                names |= set(lease)
            assert not names & {"daily_token_budget", "tokens", "estimate"}
