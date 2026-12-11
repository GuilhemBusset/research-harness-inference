"""The world of an enrolment attempt, shared by the attempt's tests and the entry's: the hosts, keys
and roster tables that moto creates with the schemas of `rhi_common.tables`, a stand-in for EC2,
a stand-in for the command of steps 3 and 4, and a clock that does not move unless told to.

Nothing here reaches a network: moto answers the tables, and the stand-ins answer the rest.
"""

from __future__ import annotations

import base64
import datetime
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

import boto3
import pytest
from moto import mock_aws

from rhi_common.host_records import HostRow, HostState
from rhi_common.host_requests import HostAction, HostRequest
from rhi_common.host_settings import SIZE_NAMES
from rhi_common.students import RosterEntry, StudentKey
from rhi_common.tables import HOSTS, KEYS, ROSTER, KeyAttribute, Table
from rhi_issuer.host_command import Clock, EnrolCause, Enrolled
from rhi_issuer.host_enrol import Attempt, attempt_enrolment

NOW = 1_800_000_000
LAUNCH = "0123456789abcdef0123456789abcdef"
OTHER_LAUNCH = "fedcba9876543210fedcba9876543210"
INSTANCE = "i-1234567890abcdef0"
ADDRESS = "10.0.0.10"
DOCUMENT = "rhi-host-enrol"
COURSE_END = datetime.date(2027, 6, 30)
HASH = "ab" * 32
HOST_KEY = "ssh-ed25519 " + base64.b64encode(
    (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4) + bytes(range(32))
).decode("ascii")
OTTER = RosterEntry(github_id=4242, alias="otter", concurrency_limit=3, added_at=NOW - 86400, expires_at=NOW + 86400)


def _schema(partition: KeyAttribute, sort: KeyAttribute | None) -> list[dict[str, str]]:
    keys = [(partition, "HASH"), (sort, "RANGE")]
    return [{"AttributeName": k.name, "KeyType": kind} for k, kind in keys if k is not None]


def _create(dynamodb: Any, table: Table) -> Any:
    keyed = {table.partition_key, table.sort_key} | {
        key for index in table.indexes for key in (index.partition_key, index.sort_key)
    }
    indexes = [
        {
            "IndexName": i.name,
            "KeySchema": _schema(i.partition_key, i.sort_key),
            "Projection": {"ProjectionType": "ALL"},
        }
        for i in table.indexes
    ]
    return dynamodb.create_table(
        TableName=f"{table.name}-{secrets.token_hex(4)}",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": k.name, "AttributeType": k.type.value} for k in keyed if k is not None],
        KeySchema=_schema(table.partition_key, table.sort_key),
        **({"GlobalSecondaryIndexes": indexes} if indexes else {}),
    )


class StandInClock:
    """The wall clock at a fixed second, and a monotonic clock that moves only when slept."""

    def __init__(self, wall: float) -> None:
        self.at = wall
        self.monotonic = 0.0

    def wall(self) -> float:
        return self.at

    def now(self) -> float:
        return self.monotonic

    def sleep(self, seconds: float) -> None:
        self.monotonic += seconds


@dataclass
class StandInEc2:
    """EC2's answer to a read of instances: the instances it lists, or the error it raises."""

    instances: list[dict[str, Any]] = field(default_factory=list)
    error: BaseException | None = None
    asked: list[list[str]] = field(default_factory=list)

    def describe_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]:
        self.asked.append(InstanceIds)
        if self.error is not None:
            raise self.error
        listed = [instance for instance in self.instances if instance["InstanceId"] in InstanceIds]
        return {"Reservations": [{"Instances": listed}] if listed else []}


@dataclass
class StandInCommand:
    """Steps 3 and 4: what they give, and what another writer does while they run."""

    result: Enrolled | EnrolCause = field(default_factory=lambda: Enrolled(HASH, HOST_KEY))
    meanwhile: Callable[[], None] | None = None
    calls: list[tuple[HostRow, str]] = field(default_factory=list)

    def __call__(self, row: HostRow, table: Any, ssm: Any, clock: Clock, document: str) -> Enrolled | EnrolCause:
        self.calls.append((row, document))
        if self.meanwhile is not None:
            self.meanwhile()
        return self.result


def instance(launch: str = LAUNCH, state: str = "running", age: float = 500.0) -> dict[str, Any]:
    launched = datetime.datetime.fromtimestamp(NOW - age, datetime.UTC)
    return {
        "InstanceId": INSTANCE,
        "PrivateIpAddress": ADDRESS,
        "State": {"Name": state},
        "LaunchTime": launched,
        "Tags": [{"Key": "rhi-seat", "Value": "1"}, {"Key": "rhi-host", "Value": launch}],
    }


def launching_row(**changes: Any) -> HostRow:
    row = HostRow(
        github_id=OTTER.github_id,
        name="h1",
        alias=OTTER.alias,
        launch_id=LAUNCH,
        size=SIZE_NAMES[0],
        state=HostState.LAUNCHING,
        version=3,
        created_at=NOW - 600,
        ends_at=NOW + 3000,
        latest_end=NOW - 600 + 8 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        instance_id=INSTANCE,
        private_address=ADDRESS,
        zone="us-east-1a",
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=NOW - 5,
        key_hash=None,
        ssh_host_key=None,
        ending_since=None,
        unseen_since=None,
        expires_at=NOW + 86400,
    )
    return replace(row, **changes)


class World:
    """The three tables, EC2, the command and the clock of one attempt, and the values the tests
    compare with: a test module cannot import this one."""

    NOW = NOW
    LAUNCH = LAUNCH
    OTHER_LAUNCH = OTHER_LAUNCH
    INSTANCE = INSTANCE
    ADDRESS = ADDRESS
    DOCUMENT = DOCUMENT
    COURSE_END = COURSE_END
    HASH = HASH
    HOST_KEY = HOST_KEY
    OTTER = OTTER
    instance = staticmethod(instance)
    launching_row = staticmethod(launching_row)

    def __init__(self) -> None:
        dynamodb = boto3.resource("dynamodb")
        self.hosts = _create(dynamodb, HOSTS)
        self.keys = _create(dynamodb, KEYS)
        self.roster = _create(dynamodb, ROSTER)
        self.ec2 = StandInEc2([instance()])
        self.command = StandInCommand()
        self.clock = StandInClock(NOW)
        self.ssm = object()
        self.roster.put_item(Item=OTTER.to_item())

    def put_row(self, row: HostRow | None = None) -> HostRow:
        row = row or launching_row()
        self.hosts.put_item(Item=row.to_item())
        return row

    def row(self, github_id: int = OTTER.github_id, name: str = "h1") -> dict[str, Any] | None:
        key = launching_row(github_id=github_id, name=name).key()
        return self.hosts.get_item(Key=key, ConsistentRead=True).get("Item")

    def stored_keys(self) -> list[StudentKey]:
        return [StudentKey.from_item(item) for item in self.keys.scan()["Items"] if "github_id" in item]

    def items(self) -> list[list[str]]:
        """Every item of the three tables, to show that nothing was written."""
        return [sorted(repr(item) for item in t.scan()["Items"]) for t in (self.hosts, self.keys, self.roster)]

    def attempt(self, launch: str = LAUNCH, name: str = "h1") -> Attempt:
        request = HostRequest(github_id=OTTER.github_id, name=name, launch_id=launch, action=HostAction.ENROL)
        return attempt_enrolment(
            request,
            hosts=self.hosts,
            keys=self.keys,
            roster=self.roster,
            ec2=self.ec2,
            ssm=self.ssm,
            clock=self.clock,
            document=DOCUMENT,
            course_end=COURSE_END,
            run_command=self.command,
        )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield World()
