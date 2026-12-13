"""The world of the hosts API's tests: the hosts and keys tables that moto creates with the schemas
of `rhi_common.tables`, doubles of the EC2, Lambda, EC2 Instance Connect and Systems Manager
clients that record their calls, the function's credentials and region, a clock that moves only
when told to, and the load balancer's events.

Nothing here reaches a network: moto answers the tables, and the doubles answer the rest.
"""

from __future__ import annotations

import datetime
import json
import secrets
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import boto3
import pytest
from botocore.credentials import ReadOnlyCredentials
from botocore.exceptions import ClientError
from moto import mock_aws

from rhi_common.host_records import CLASS_KEY, HostRow, Launches, host_row_key
from rhi_common.host_settings import HostSettings
from rhi_common.keys import generate_key, key_hash
from rhi_common.students import KeyKind, StudentKey
from rhi_common.tables import HOSTS, KEYS, KeyAttribute, Table
from rhi_hosts.api import HostsApi

NOW = 1_800_000_000
STUDENT = 4242
ALIAS = "otter"
COURSE_END = datetime.date(2027, 6, 30)
SEATS = {1: "sg-1234567890abcdef0", 2: "sg-0abcdef1234567890"}
ZONES = (("us-east-1a", "subnet-1234567890abcdef0"), ("us-east-1b", "subnet-0abcdef1234567890"))
TEMPLATE = "lt-1234567890abcdef0"
HOST_ISSUER = "rhi-host-issuer"
SWEEPER = "rhi-sweeper"
REGION = "us-east-1"
# Text of AWS's that no answer may carry.
AWS_TEXT = "text-from-aws"


def throttled(operation: str = "Query") -> ClientError:
    return ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": AWS_TEXT}}, operation)


def launch_id() -> str:
    return secrets.token_hex(16)


def _schema(partition: KeyAttribute, sort: KeyAttribute | None) -> list[dict[str, str]]:
    keys = [(partition, "HASH"), (sort, "RANGE")]
    return [{"AttributeName": k.name, "KeyType": kind} for k, kind in keys if k is not None]


def create_table(dynamodb: Any, table: Table, name: str | None = None) -> Any:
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
        TableName=name or f"{table.name}-{secrets.token_hex(4)}",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": k.name, "AttributeType": k.type.value} for k in keyed if k is not None],
        KeySchema=_schema(table.partition_key, table.sort_key),
        **({"GlobalSecondaryIndexes": indexes} if indexes else {}),
    )


class Clock:
    """The wall clock at a fixed second, which only the test moves."""

    def __init__(self, at: float = NOW) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


class Refusing:
    """A table that fails on any call."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the table was called: {name}")


class Raising:
    """A table whose named methods raise an error of the SDK with that code; every other call
    reaches the table."""

    def __init__(self, table: Any, code: str, *methods: str) -> None:
        self._table, self._code, self._methods = table, code, methods

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:

            def refuse(**_: Any) -> Any:
                raise ClientError({"Error": {"Code": self._code, "Message": AWS_TEXT}}, name)

            return refuse
        return getattr(self._table, name)


class Throttling(Raising):
    """A table whose named methods are throttled; every other call reaches the table."""

    def __init__(self, table: Any, *methods: str) -> None:
        super().__init__(table, "ProvisionedThroughputExceededException", *methods)


@dataclass
class Ec2Double:
    """`run_instances`: an instance in the call's subnet's zone, or the error `refuse` names.
    `meddle` is called with the call before the instance is answered."""

    refuse: str | None = None
    meddle: Callable[[dict[str, Any]], object] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def run_instances(self, **call: Any) -> dict[str, Any]:
        self.calls.append(call)
        if self.refuse is not None:
            raise ClientError({"Error": {"Code": self.refuse, "Message": AWS_TEXT}}, "RunInstances")
        if self.meddle is not None:
            self.meddle(call)
        subnet = call["NetworkInterfaces"][0]["SubnetId"]
        zone = next(zone for zone, each in ZONES if each == subnet)
        n = len(self.calls)
        return {
            "Instances": [
                {"InstanceId": f"i-{n:08x}", "PrivateIpAddress": f"10.0.0.{n}", "Placement": {"AvailabilityZone": zone}}
            ]
        }


@dataclass
class LambdaDouble:
    """`invoke`, recorded with the clock's second; it fails while `fail` is set."""

    clock: Clock
    fail: bool = False
    calls: list[tuple[float, dict[str, Any]]] = field(default_factory=list)

    def invoke(self, **call: Any) -> dict[str, Any]:
        if self.fail:
            raise ClientError({"Error": {"Code": "ServiceException", "Message": AWS_TEXT}}, "Invoke")
        self.calls.append((self.clock.at, call))
        return {"StatusCode": 202}


@dataclass
class ConnectDouble:
    """EC2 Instance Connect's `send_ssh_public_key` and Systems Manager's `start_session`, recorded
    in one list in the order they were called, each with the error `refuse` names for it. Each read
    of `credentials` gives a new set, and `ssm` records the set each client is made from; each
    session started has its own ID, address and token. `pushed` is the `Success` a push answers."""

    refuse: dict[str, str] = field(default_factory=dict)
    pushed: bool = True
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    reads: list[ReadOnlyCredentials] = field(default_factory=list)
    made: list[ReadOnlyCredentials] = field(default_factory=list)
    started: list[dict[str, str]] = field(default_factory=list)

    def credentials(self) -> ReadOnlyCredentials:
        n = len(self.reads) + 1
        found = ReadOnlyCredentials(f"ASIA{n:016d}", secrets.token_urlsafe(30), f"token-{secrets.token_hex(8)}")
        self.reads.append(found)
        return found

    def ssm(self, credentials: ReadOnlyCredentials) -> ConnectDouble:
        self.made.append(credentials)
        return self

    def _call(self, operation: str, call: dict[str, Any]) -> None:
        self.calls.append((operation, call))
        if operation in self.refuse:
            raise ClientError({"Error": {"Code": self.refuse[operation], "Message": AWS_TEXT}}, operation)

    def send_ssh_public_key(self, **call: Any) -> dict[str, Any]:
        self._call("SendSSHPublicKey", call)
        return {"RequestId": secrets.token_hex(8), "Success": self.pushed}

    def start_session(self, **call: Any) -> dict[str, Any]:
        self._call("StartSession", call)
        session = f"session-{secrets.token_hex(8)}"
        answer = {
            "SessionId": session,
            "StreamUrl": f"wss://ssmmessages.example.com/v1/data-channel/{session}?role=publish_subscribe",
            "TokenValue": secrets.token_urlsafe(40),
        }
        self.started.append(answer)
        return dict(answer)


def event(
    method: str, path: str, key: str | None = None, body: object = None, headers: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """A load balancer's event; a body that is not a string is sent as its JSON."""
    if headers is None:
        headers = {} if key is None else {"authorization": f"Bearer {key}"}
    return {
        "httpMethod": method,
        "path": path,
        "headers": dict(headers),
        "body": body if isinstance(body, str) or body is None else json.dumps(body),
        "isBase64Encoded": False,
    }


def answered(answer: Mapping[str, Any]) -> tuple[int, Any]:
    """The status and the JSON body of an answer, which is always JSON and never cached."""
    assert answer["headers"]["Content-Type"] == "application/json"
    assert answer["headers"]["Cache-Control"] == "no-store"
    return answer["statusCode"], json.loads(answer["body"])


@dataclass
class World:
    """The tables, the doubles and the clock, with the constants and helpers above: the tests reach
    this module through its fixture only."""

    hosts: Any
    keys: Any
    clock: Clock
    ec2: Ec2Double
    functions: LambdaDouble
    connect: ConnectDouble = field(default_factory=ConnectDouble)

    now = NOW
    student = STUDENT
    alias = ALIAS
    course_end = COURSE_END
    seats = SEATS
    zones = ZONES
    template = TEMPLATE
    host_issuer = HOST_ISSUER
    sweeper = SWEEPER
    region = REGION
    aws_text = AWS_TEXT
    event = staticmethod(event)
    answered = staticmethod(answered)
    throttled = staticmethod(throttled)
    launch_id = staticmethod(launch_id)
    refusing = Refusing
    throttling = Throttling
    raising = Raising
    lambda_double = LambdaDouble

    def api(self, settings: HostSettings | None = None, *, hosts: Any = None, keys: Any = None) -> HostsApi:
        return HostsApi(
            hosts=self.hosts if hosts is None else hosts,
            keys=self.keys if keys is None else keys,
            ec2=self.ec2,
            functions=self.functions,
            settings=settings or HostSettings(),
            course_end=COURSE_END,
            launch_template_id=TEMPLATE,
            seats=SEATS,
            zones=ZONES,
            host_issuer_function=HOST_ISSUER,
            sweeper_function=SWEEPER,
            instance_connect=self.connect,
            sessions=self.connect.ssm,
            credentials=self.connect.credentials,
            region=REGION,
            clock=self.clock,
        )

    def key(
        self,
        *,
        github_id: int = STUDENT,
        kind: KeyKind = KeyKind.STUDENT,
        revoked: bool = False,
        expires_at: int = NOW + 86_400,
        launch: str | None = None,
    ) -> str:
        """A key stored in the keys table: a student's, or a host's with a launch ID (`launch`, or
        a new one)."""
        key = generate_key()
        stored = StudentKey(
            key_hash=key_hash(key),
            github_id=github_id,
            alias=ALIAS,
            installation=None,
            issued_at=NOW - 100,
            expires_at=expires_at,
            revoked_at=NOW - 10 if revoked else None,
            concurrency_limit=3,
            kind=kind,
            launch_id=(launch or launch_id()) if kind is KeyKind.HOST else None,
        )
        self.keys.put_item(Item=stored.to_item())
        return key

    def open(self, launches: Launches = Launches.OPEN, vcpus: int = 0) -> None:
        self.hosts.put_item(Item={**CLASS_KEY, "vcpus_in_use": vcpus, "launches": launches.value})

    def row(self, name: str, github_id: int = STUDENT) -> HostRow | None:
        item = self.hosts.get_item(Key=host_row_key(github_id, name), ConsistentRead=True).get("Item")
        return None if item is None else HostRow.from_item(item)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb")
        clock = Clock()
        found = World(
            hosts=create_table(dynamodb, HOSTS),
            keys=create_table(dynamodb, KEYS),
            clock=clock,
            ec2=Ec2Double(),
            functions=LambdaDouble(clock),
        )
        found.open()
        yield found
