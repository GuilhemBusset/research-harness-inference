"""`rhi_admin host check` (`rhi_admin.host_check`), through the CLI.

The hosts table and the keys table are moto's; CloudFormation and EC2 are stubs. The command runs
as a real one does, from `main.connect`, on a session that records every call made to any client
or table it gives. Each table's scan reads two items a page and each EC2 description one result a
page, so every check reads many pages.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import io
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.parsers import EC2QueryParser, JSONParser
from botocore.session import get_session
from moto import mock_aws

from rhi_admin import host_check, main
from rhi_admin.host_check import Difference, Kind
from rhi_admin.hosts import Contents
from rhi_common.host_records import (
    PARTITION,
    SORT,
    ClassRecord,
    HostRow,
    HostState,
    Launches,
    Seat,
    SeatState,
    StudentRecord,
)
from rhi_common.students import KeyKind, RevocationGeneration, StudentKey
from rhi_common.tables import KEYS

NOW = 1_800_000_000
# What a stubbed AWS error says: the output never holds it.
AWS_TEXT = "SECRET-AWS-TEXT"
AWS_CODE = "AccessDeniedException"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _row(github_id: int, name: str, alias: str, size: str, created: int, *, ready: bool) -> HostRow:
    launch_id = _hash(f"{alias}/{name}")[:32]
    return HostRow(
        github_id=github_id,
        name=name,
        alias=alias,
        launch_id=launch_id,
        size=size,
        state=HostState.READY if ready else HostState.LAUNCHING,
        version=2,
        created_at=created,
        ends_at=created + 3600,
        latest_end=created + 8 * 3600,
        seat=github_id,
        attempt=1,
        attempt_subnet="subnet-a",
        instance_id=f"i-{alias}{name}",
        private_address=f"192.0.2.{github_id * 10 + int(name[1:])}",
        zone="zone-a",
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=_hash(launch_id) if ready else None,
        ssh_host_key=f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5{alias}{name}" if ready else None,
        ending_since=None,
        unseen_since=None,
        expires_at=NOW + 10**7,
    )


def _key(row: HostRow, **changes: Any) -> StudentKey:
    key = StudentKey(
        key_hash=row.key_hash or "",
        github_id=row.github_id,
        alias=row.alias,
        installation=None,
        issued_at=row.created_at,
        expires_at=row.latest_end,
        revoked_at=None,
        concurrency_limit=4,
        kind=KeyKind.HOST,
        launch_id=row.launch_id,
    )
    return dataclasses.replace(key, **changes)


def _instance(row: HostRow, **changes: Any) -> dict[str, Any]:
    instance = {
        "InstanceId": row.instance_id,
        "State": {"Name": "running"},
        "LaunchTime": datetime.datetime.fromtimestamp(row.created_at, tz=datetime.UTC),
        "Placement": {"AvailabilityZone": row.zone},
        "PrivateIpAddress": row.private_address,
        "Tags": [{"Key": "rhi-host", "Value": row.launch_id}, {"Key": "rhi-seat", "Value": str(row.seat)}],
    }
    return {**instance, **changes}


def _tags(instance: dict[str, Any], **tags: str) -> list[dict[str, str]]:
    held = {tag["Key"]: tag["Value"] for tag in instance["Tags"]}
    return [{"Key": key, "Value": value} for key, value in {**held, **tags}.items()]


@dataclass
class World:
    """What the tables and EC2 hold."""

    rows: list[HostRow]
    students: list[StudentRecord]
    seats: list[Seat]
    class_record: ClassRecord
    keys: list[StudentKey]
    instances: list[dict[str, Any]]
    groups: list[int]

    def row(self, alias: str, name: str) -> HostRow:
        return next(row for row in self.rows if (row.alias, row.name) == (alias, name))

    def replace_row(self, alias: str, name: str, **changes: Any) -> None:
        self.rows = [dataclasses.replace(r, **changes) if (r.alias, r.name) == (alias, name) else r for r in self.rows]

    def instance(self, instance_id: str) -> dict[str, Any]:
        return next(instance for instance in self.instances if instance["InstanceId"] == instance_id)

    def contents(self) -> Contents:
        return Contents(rows=self.rows, seats=self.seats, class_record=self.class_record, students=self.students)


def consistent() -> World:
    """Two students, three rows, their counts and seats, the class's vCPUs, the ready hosts' keys,
    their instances and the seats' groups, all in agreement."""
    ann1 = _row(1, "h1", "ann", "small", NOW - 1800, ready=True)
    ann2 = _row(1, "h2", "ann", "medium", NOW - 600, ready=False)
    bob1 = _row(2, "h1", "bob", "small", NOW - 1200, ready=True)
    old = _instance(ann1, InstanceId="i-gone", State={"Name": "terminated"})
    old["LaunchTime"] = datetime.datetime.fromtimestamp(NOW - 9 * 3600, tz=datetime.UTC)
    return World(
        rows=[ann1, ann2, bob1],
        students=[
            StudentRecord(github_id=1, hosts={"small": 1, "medium": 1}, seat=1, recent_launches=(), expires_at=NOW + 10**7),
            StudentRecord(github_id=2, hosts={"small": 1}, seat=2, recent_launches=(), expires_at=NOW + 10**7),
        ],
        seats=[
            Seat(number=1, state=SeatState.HELD, holder=1, empty_since=None, expires_at=NOW + 10**7),
            Seat(number=2, state=SeatState.HELD, holder=2, empty_since=None, expires_at=NOW + 10**7),
            Seat(number=3, state=SeatState.FREE, holder=None, empty_since=None, expires_at=None),
        ],
        class_record=ClassRecord(vcpus_in_use=8, launches=Launches.OPEN, cutoff=NOW - 7200),
        keys=[
            _key(ann1),
            _key(bob1),
            # A student's own key, and a host's key of an ended launch, revoked: neither is a difference.
            _key(ann1, key_hash=_hash("ann's key"), kind=KeyKind.STUDENT, launch_id=None),
            _key(ann1, key_hash=_hash("an ended host"), launch_id="0" * 32, revoked_at=NOW - 3600),
        ],
        # A terminated instance that no row names, launched nine hours ago: no difference either.
        instances=[_instance(ann1), _instance(ann2), _instance(bob1), old],
        groups=[1, 2, 3],
    )


class _Recorded:
    """A client or a table that records the name of every method called on it."""

    def __init__(self, target: Any, label: str, calls: list[tuple[str, str]]) -> None:
        self._target, self._label, self._calls = target, label, calls

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            self._calls.append((self._label, name))
            return value(*args, **kwargs)

        return call


def _error(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": AWS_CODE, "Message": AWS_TEXT}}, operation)


def _unparsed(service: str, operation: str) -> dict[str, Any]:
    """What the SDK makes of a page whose body was cut short: for DynamoDB, a page without its
    items; for EC2's instances, its parser's error, which quotes the body; for EC2's groups, a
    page without its list."""
    response = {"status_code": 200, "headers": {}}
    if service == "dynamodb":
        shape = get_session().get_service_model("dynamodb").operation_model(operation).output_shape
        return JSONParser().parse({**response, "body": b'{"Items": [{"' + AWS_TEXT.encode()}, shape)
    if operation == "describe_instances":
        return EC2QueryParser().parse({**response, "body": f"<Response>{AWS_TEXT}".encode()}, None)
    shape = get_session().get_service_model("ec2").operation_model("DescribeSecurityGroups").output_shape
    return EC2QueryParser().parse({**response, "body": b"<DescribeSecurityGroupsResponse/>"}, shape)


class _Table:
    """A moto table whose scan reads two items a page, and fails at the page `fail_page`: with
    the SDK's error, or (`unparsed`) as a page cut short."""

    def __init__(self, table: Any, fail_page: int | None, unparsed: bool) -> None:
        self.table, self.fail_page, self.unparsed, self.pages = table, fail_page, unparsed, 0

    def scan(self, **kwargs: Any) -> Any:
        self.pages += 1
        if self.pages == self.fail_page:
            if self.unparsed:
                return _unparsed("dynamodb", "Scan")
            raise _error("Scan")
        return self.table.scan(**kwargs, Limit=2)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.table, name)


@dataclass
class _EC2:
    """EC2's descriptions, one result a page; `fail` names one that fails at the page `fail_page`,
    with the SDK's error or (`unparsed`) as a page cut short. Any other call answers nothing."""

    world: World
    fail: str | None = None
    fail_page: int = 1
    unparsed: bool = False

    def _pages(self, operation: str, key: str, results: list[dict[str, Any]], kwargs: dict[str, Any]) -> dict[str, Any]:
        at = int(kwargs.get("NextToken", "0"))
        if operation == self.fail and at + 1 == self.fail_page:
            if self.unparsed:
                return _unparsed("ec2", operation)
            raise _error(operation)
        answer: dict[str, Any] = {key: results[at : at + 1]}
        if at + 1 < len(results):
            answer["NextToken"] = str(at + 1)
        return answer

    def describe_instances(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["Filters"] == [{"Name": "tag-key", "Values": ["rhi-host"]}]
        reservations = [{"Instances": [instance]} for instance in self.world.instances]
        return self._pages("describe_instances", "Reservations", reservations, kwargs)

    def describe_security_groups(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["Filters"] == [{"Name": "tag-key", "Values": ["rhi-seat"]}]
        groups = [{"GroupId": f"sg-seat{n}", "Tags": [{"Key": "rhi-seat", "Value": str(n)}]} for n in self.world.groups]
        return self._pages("describe_security_groups", "SecurityGroups", groups, kwargs)

    def __getattr__(self, name: str) -> Callable[..., dict[str, Any]]:
        return lambda **_: {}


@dataclass
class _CloudFormation:
    """The deployed stacks' resources by logical ID; a parked stage's hosts stack holds no sweeper."""

    names: dict[str, str]
    parked: bool = False
    fail: str | None = None
    unparsed: bool = False

    def describe_stack_resource(self, *, StackName: str, LogicalResourceId: str) -> dict[str, Any]:
        if LogicalResourceId == self.fail and self.unparsed:
            # A resource still being created: CloudFormation gives it no deployed name yet.
            return {"StackResourceDetail": {"LogicalResourceId": LogicalResourceId, "ResourceStatus": "CREATE_IN_PROGRESS"}}
        if LogicalResourceId == self.fail:
            raise _error("DescribeStackResource")
        if self.parked and LogicalResourceId == main.SWEEPER_FUNCTION_LOGICAL_ID:
            raise ClientError({"Error": {"Code": "ValidationError", "Message": AWS_TEXT}}, "DescribeStackResource")
        return {"StackResourceDetail": {"PhysicalResourceId": self.names[LogicalResourceId], "StackName": StackName}}

    def __getattr__(self, name: str) -> Callable[..., dict[str, Any]]:
        return lambda **_: {}


@dataclass
class Stage:
    """A deployed stage: moto's two tables, and what `run` stubs of CloudFormation and EC2."""

    real: Any
    hosts: Any
    keys: Any
    calls: list[tuple[str, str]] = field(default_factory=list)

    def load(self, world: World) -> None:
        for table in (self.hosts, self.keys):
            for item in table.scan()["Items"]:
                key = {PARTITION: item[PARTITION], SORT: item[SORT]} if table is self.hosts else {"key_hash": item["key_hash"]}
                table.delete_item(Key=key)
        for record in [*world.rows, *world.students, *world.seats, world.class_record]:
            self.hosts.put_item(Item=record.to_item())
        for key in world.keys:
            self.keys.put_item(Item=key.to_item())
        # The keys table's other items: a student's revocation generation, which is not a key.
        self.keys.put_item(Item=RevocationGeneration(github_id=1, generation=1, expires_at=NOW).to_item())

    def items(self) -> list[list[dict[str, Any]]]:
        return [sorted(table.scan(ConsistentRead=True)["Items"], key=str) for table in (self.hosts, self.keys)]

    def run(
        self,
        world: World,
        *,
        parked: bool = False,
        fail: str | None = None,
        fail_page: int | None = None,
        unparsed: bool = False,
    ) -> tuple[int, str, str]:
        self.load(world)
        self.calls.clear()
        names = {
            main.ROSTER_LOGICAL_ID: "deployed-roster",
            main.KEYS_LOGICAL_ID: self.keys.name,
            main.HOSTS_TABLE_LOGICAL_ID: self.hosts.name,
            main.SWEEPER_FUNCTION_LOGICAL_ID: "deployed-sweeper",
        }
        cloudformation = _CloudFormation(names, parked=parked, fail=fail, unparsed=unparsed)
        ec2 = _EC2(world, fail=fail, fail_page=fail_page or 1, unparsed=unparsed)
        stage = self

        class Session:
            def client(self, name: str) -> Any:
                target = {"cloudformation": cloudformation, "ec2": ec2}.get(name) or stage.real.client(name)
                return _Recorded(target, name, stage.calls)

            def resource(self, name: str) -> Any:
                assert name == "dynamodb"
                return Resource()

        class Resource:
            def Table(self, name: str) -> Any:
                table = stage.real.resource("dynamodb").Table(name)
                label = {stage.hosts.name: "hosts", stage.keys.name: "keys"}.get(name, name)
                pages = fail_page if fail == label else None
                return _Recorded(_Table(table, pages, unparsed), f"table {label}", stage.calls)

        out, err = io.StringIO(), io.StringIO()
        status = main.run(["host", "check"], lambda: main.connect(Session()), now=NOW, out=out, err=err)
        return status, out.getvalue(), err.getvalue()


@pytest.fixture
def stage(monkeypatch: pytest.MonkeyPatch) -> Iterator[Stage]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        real = boto3.session.Session()
        dynamodb = real.resource("dynamodb")
        keys = [(PARTITION, "HASH"), (SORT, "RANGE")]
        hosts = dynamodb.create_table(
            TableName="deployed-hosts",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": name, "AttributeType": "S"} for name, _ in keys],
            KeySchema=[{"AttributeName": name, "KeyType": kind} for name, kind in keys],
        )
        key_table = dynamodb.create_table(
            TableName="deployed-keys",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": KEYS.partition_key.name, "AttributeType": "S"}],
            KeySchema=[{"AttributeName": KEYS.partition_key.name, "KeyType": "HASH"}],
        )
        yield Stage(real, hosts, key_table)


@pytest.mark.parametrize("parked", [False, True], ids=["deployed", "parked"])
def test_no_difference(stage: Stage, parked: bool) -> None:
    world = consistent()
    instances = host_check.read_instances(_EC2(world))
    assert host_check.compare(world.contents(), world.keys, instances, world.groups, NOW) == []

    status, out, err = stage.run(world, parked=parked)

    assert (status, err) == (0, "")
    assert out.splitlines() == [host_check.NO_DIFFERENCE, host_check.RESOLVED_BY_SWEEPER]
    # Every page was read: each scan reads two items a page, each description one result.
    assert stage.calls.count(("table hosts", "scan")) > 1
    assert stage.calls.count(("table keys", "scan")) > 1
    assert stage.calls.count(("ec2", "describe_instances")) == len(world.instances)


def _break(case: str, world: World) -> None:
    """One thing of the consistent world made wrong."""
    bob1, ann2 = world.row("bob", "h1"), world.row("ann", "h2")
    if case == "student count":
        world.students[0] = dataclasses.replace(world.students[0], hosts={"small": 2, "medium": 1})
    elif case == "class vcpus":
        world.class_record = dataclasses.replace(world.class_record, vcpus_in_use=10)
    elif case == "row seat":
        world.replace_row("bob", "h1", seat=3)
        world.instance("i-bobh1")["Tags"] = _tags(world.instance("i-bobh1"), **{"rhi-seat": "3"})
    elif case == "record seat":
        world.seats[1] = Seat(number=2, state=SeatState.FREE, holder=None, empty_since=None, expires_at=None)
    elif case == "seat without record":
        world.seats[2] = Seat(number=3, state=SeatState.DRAINING, holder=3, empty_since=None, expires_at=NOW)
        world.keys.append(_key(bob1, key_hash=_hash("cid's key"), github_id=3, alias="cid", kind=KeyKind.STUDENT, launch_id=None))
    elif case == "shared seat":
        world.students.append(StudentRecord(github_id=3, hosts={}, seat=2, recent_launches=(), expires_at=NOW))
    elif case == "seat without group":
        world.groups.remove(2)
    elif case == "key missing":
        world.keys = [key for key in world.keys if key.key_hash != bob1.key_hash]
    elif case == "key not the host's":
        world.keys[1] = dataclasses.replace(world.keys[1], kind=KeyKind.STUDENT, launch_id=None)
    elif case == "key revoked":
        world.keys[1] = dataclasses.replace(world.keys[1], revoked_at=NOW - 60)
    elif case == "key expired":
        world.keys[1] = dataclasses.replace(world.keys[1], expires_at=NOW)
    elif case == "key unheld":
        world.keys.append(_key(bob1, key_hash=_hash("a lost launch"), launch_id="f" * 32))
    elif case == "instance not listed":
        world.instances.remove(world.instance("i-annh2"))
    elif case == "instance stopped":
        world.instance("i-bobh1")["State"] = {"Name": "stopped"}
    elif case == "instance launch":
        world.instance("i-bobh1")["Tags"] = _tags(world.instance("i-bobh1"), **{"rhi-host": ann2.launch_id})
    elif case == "instance zone":
        world.instance("i-bobh1")["Placement"] = {"AvailabilityZone": "zone-b"}
    elif case == "instance address":
        world.instance("i-bobh1")["PrivateIpAddress"] = "192.0.2.99"
    elif case == "instance seat tag":
        world.instance("i-bobh1")["Tags"] = _tags(world.instance("i-bobh1"), **{"rhi-seat": "1"})
    elif case == "instance unnamed":
        world.instances.append(_instance(bob1, InstanceId="i-stray"))
    elif case == "instance too old":
        world.instance("i-annh2")["LaunchTime"] = datetime.datetime.fromtimestamp(NOW - 8 * 3600 - 60, tz=datetime.UTC)
    else:
        world.class_record = dataclasses.replace(world.class_record, cutoff=NOW - 1500)


BOB_LAUNCH = consistent().row("bob", "h1").launch_id
# Each case of the check: the kind of difference, and the line printed, which names what it concerns.
CASES = {
    "student count": (Kind.STUDENT_COUNT, "student count: the student ann counts 2 host(s) of size small and has 1 row(s) of that size"),
    "class vcpus": (Kind.CLASS_VCPUS, "class vcpus: the class counts 10 vCPUs in use and its rows hold 8"),
    "row seat": (Kind.ROW_SEAT, "row seat: the host bob/h1 is in seat 3, and its student's is seat 2"),
    "record seat": (Kind.RECORD_SEAT, "record seat: the student bob has seat 2, which is free"),
    "seat without record": (Kind.SEAT_WITHOUT_RECORD, "seat without record: seat 3 is draining for the student cid, who has no record"),
    "shared seat": (Kind.SHARED_SEAT, "shared seat: seat 2 is held by 2 students: bob, with GitHub ID 3"),
    "seat without group": (Kind.SEAT_WITHOUT_GROUP, "seat without group: seat 2 is carried by no security group tagged rhi-seat"),
    "key missing": (Kind.KEY_MISSING, "key missing: the host bob/h1 is ready and its key has no record"),
    "key not the host's": (Kind.KEY_NOT_THE_HOSTS, f"key not the host's: the host bob/h1 is ready and its key's record is not a host's key for its launch {BOB_LAUNCH}"),
    "key revoked": (Kind.KEY_ENDED, "key ended: the host bob/h1 is ready and its key is revoked"),
    "key expired": (Kind.KEY_ENDED, "key ended: the host bob/h1 is ready and its key has expired"),
    "key unheld": (Kind.KEY_UNHELD, f"key unheld: a host's key of the student bob, for the launch {'f' * 32}, is held by no row"),
    "instance not listed": (Kind.INSTANCE_NOT_RUNNING, "instance not running: the host ann/h2 names the instance i-annh2, which EC2 does not list"),
    "instance stopped": (Kind.INSTANCE_NOT_RUNNING, "instance not running: the host bob/h1 names the instance i-bobh1, which EC2 lists stopped"),
    "instance launch": (Kind.INSTANCE_LAUNCH, f"instance launch: the host bob/h1 names the instance i-bobh1, whose tag rhi-host is not the row's launch {BOB_LAUNCH}"),
    "instance zone": (Kind.INSTANCE_PLACEMENT, "instance placement: the host bob/h1 names the instance i-bobh1, whose zone is not the row's"),
    "instance address": (Kind.INSTANCE_PLACEMENT, "instance placement: the host bob/h1 names the instance i-bobh1, whose private address is not the row's"),
    "instance seat tag": (Kind.INSTANCE_PLACEMENT, "instance placement: the host bob/h1 names the instance i-bobh1, whose tag rhi-seat is not the row's"),
    "instance unnamed": (Kind.INSTANCE_UNNAMED, "instance unnamed: the instance i-stray carries the tag rhi-host and no row names it"),
    "instance too old": (Kind.INSTANCE_TOO_OLD, "instance too old: the instance i-annh2 was launched more than 8 hours ago and is not terminated"),
    "cutoff": (Kind.CUTOFF, "cutoff: the host ann/h1 was created before the cutoff 2027-01-15 07:35 UTC"),
}


@pytest.mark.parametrize("case", list(CASES))
def test_each_difference(stage: Stage, case: str) -> None:
    kind, line = CASES[case]
    world = consistent()
    _break(case, world)

    # The comparison alone finds it, as a difference of its kind.
    instances = host_check.read_instances(_EC2(world))
    found = host_check.compare(world.contents(), world.keys, instances, world.groups, NOW)
    assert Difference(kind, line) in found

    status, out, err = stage.run(world)

    assert (status, err) == (1, "")
    lines = out.splitlines()
    assert line in lines
    assert host_check.NO_DIFFERENCE not in lines
    assert lines[-1] == host_check.RESOLVED_BY_SWEEPER

# The calls a check may make: the tables' reads, EC2's descriptions, CloudFormation's description of
# a stack's resource.
READS = {"scan", "query", "get_item"}


@pytest.mark.parametrize("parked", [False, True], ids=["deployed", "parked"])
@pytest.mark.parametrize("broken", [None, "key unheld", "instance unnamed", "cutoff"])
def test_nothing_is_written(stage: Stage, broken: str | None, parked: bool) -> None:
    world = consistent()
    if broken is not None:
        _break(broken, world)
    stage.load(world)
    before = stage.items()

    status, _, _ = stage.run(world, parked=parked)

    assert status == (0 if broken is None else 1)
    assert stage.items() == before
    assert stage.calls
    for label, call in stage.calls:
        if label.startswith("table "):
            assert call in READS, (label, call)
        elif label == "ec2":
            assert call.startswith("describe_"), call
        else:
            # No invocation of a function, and nothing of any other service but CloudFormation's reads.
            assert (label, call) == ("cloudformation", "describe_stack_resource")


INCOMPLETE = {
    "the hosts table fails": ("hosts", 1, False, host_check.unread(host_check.HOSTS_TABLE)),
    "the hosts table's second page fails": ("hosts", 2, False, host_check.unread(host_check.HOSTS_TABLE)),
    "the hosts table's second page is cut short": ("hosts", 2, True, host_check.unread(host_check.HOSTS_TABLE)),
    "the keys table fails": ("keys", 1, False, host_check.unread(host_check.KEYS_TABLE)),
    "the keys table's second page fails": ("keys", 2, False, host_check.unread(host_check.KEYS_TABLE)),
    "the keys table's second page is cut short": ("keys", 2, True, host_check.unread(host_check.KEYS_TABLE)),
    "EC2's instances fail": ("describe_instances", 1, False, host_check.unread(host_check.INSTANCES)),
    "EC2's instances' second page is cut short": ("describe_instances", 2, True, host_check.unread(host_check.INSTANCES)),
    "EC2's groups fail": ("describe_security_groups", 1, False, host_check.unread(host_check.SEAT_GROUPS)),
    "EC2's groups' second page is cut short": ("describe_security_groups", 2, True, host_check.unread(host_check.SEAT_GROUPS)),
    "the hosts table is not found": (main.HOSTS_TABLE_LOGICAL_ID, 1, False, host_check.unread(host_check.HOSTS_STACK)),
    "the hosts table has no deployed name yet": (main.HOSTS_TABLE_LOGICAL_ID, 1, True, host_check.unread(host_check.HOSTS_STACK)),
    "the keys table is not found": (main.KEYS_LOGICAL_ID, 1, False, main.ACCESS_STACK_UNREAD),
}


@pytest.mark.parametrize("case", list(INCOMPLETE))
def test_an_incomplete_read(stage: Stage, case: str) -> None:
    fail, page, unparsed, sentence = INCOMPLETE[case]
    # A world with differences: none of them is printed, from reads that were not whole.
    world = consistent()
    _break("instance unnamed", world)

    status, out, err = stage.run(world, fail=fail, fail_page=page, unparsed=unparsed)

    # One sentence that names the read, and nothing compared: no difference, and no "no difference".
    assert (status, out, err) == (1, "", f"Refused: {sentence}.\n")


@pytest.mark.parametrize("unparsed", [False, True], ids=["failed", "cut short"])
@pytest.mark.parametrize("fail", [None, "hosts", "keys", "describe_instances", "describe_security_groups", main.HOSTS_TABLE_LOGICAL_ID])
def test_what_it_never_prints(stage: Stage, fail: str | None, unparsed: bool) -> None:
    world = consistent()
    for case in ("key missing", "key unheld"):
        _break(case, world)
    world.keys[0] = dataclasses.replace(world.keys[0], revoked_at=NOW - 60)

    status, out, err = stage.run(world, fail=fail, fail_page=1, unparsed=unparsed)

    assert status == 1
    printed = out + err
    if fail is None:
        assert "key ended: the host ann/h1" in printed
        assert "key unheld" in printed
    hashes = {key.key_hash for key in world.keys} | {row.key_hash for row in world.rows if row.key_hash}
    host_keys = {row.ssh_host_key for row in world.rows if row.ssh_host_key}
    for secret in (*hashes, *host_keys, *(host_key.split()[1] for host_key in host_keys), AWS_TEXT, AWS_CODE):
        assert secret not in printed


def test_a_student_is_named_by_their_current_alias() -> None:
    # A student enrolled again under a new alias, with no host left: a revoked key of the former
    # alias, a live key of the present one, and a live host's key that no row holds.
    world = consistent()
    world.students[1] = dataclasses.replace(world.students[1], hosts={"small": 2})
    bob1 = world.row("bob", "h1")
    former = _key(bob1, key_hash=_hash("bob's key"), kind=KeyKind.STUDENT, launch_id=None, revoked_at=NOW - 7200)
    present = dataclasses.replace(former, key_hash=_hash("bea's key"), alias="bea", issued_at=bob1.created_at + 1, revoked_at=None)
    orphan = _key(bob1, key_hash=_hash("bea's host"), alias="bea", launch_id="e" * 32)
    world.rows.remove(bob1)
    world.class_record = dataclasses.replace(world.class_record, vcpus_in_use=6)
    instances = [instance for instance in host_check.read_instances(_EC2(world)) if instance.instance_id != "i-bobh1"]
    others = [key for key in world.keys if key.github_id != 2]

    for keys in ([former, present, orphan], [orphan, present, former]):
        found = host_check.compare(world.contents(), [*others, *keys], instances, world.groups, NOW)
        lines = {difference.kind: difference.line for difference in found}
        assert lines[Kind.STUDENT_COUNT] == "student count: the student bea counts 2 host(s) of size small and has 0 row(s) of that size"
        assert lines[Kind.KEY_UNHELD] == f"key unheld: a host's key of the student bea, for the launch {'e' * 32}, is held by no row"
