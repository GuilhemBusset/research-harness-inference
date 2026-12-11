"""The sweeper's reads, against the hosts and keys tables that moto creates (tests/unit/hosts/conftest.py)
and a stand-in for EC2 that pages its answers: every page, consistent reads, and each read marked
complete or not. Nothing here reaches a network."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from rhi_common.host_records import ClassRecord, HostRow, HostState, ItemKind, Seat, SeatState, StudentRecord, item_kind
from rhi_common.keys import key_hash
from rhi_common.students import RevocationGeneration, generation_key
from rhi_hosts.decide import InstanceState
from rhi_hosts.sweeper_reads import EC2_PAGE, KEY_READS, read

NOW = 1_800_000_000
SEAT_GROUPS = {1: "sg-1234567890abcdef0", 2: "sg-0abcdef1234567890"}


def failure(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "InternalServerError", "Message": "text-from-aws"}}, operation)


def host_row(github_id: int, state: HostState, hashed: str | None = None) -> HostRow:
    placed = state is not HostState.LAUNCHING
    return HostRow(
        github_id=github_id,
        name=f"h{github_id}",
        alias="otter",
        launch_id=f"launch-{github_id}",
        size="small",
        state=state,
        version=2,
        created_at=NOW,
        ends_at=NOW + 3600,
        latest_end=NOW + 8 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        instance_id=f"i-{github_id:08x}" if placed else None,
        private_address="10.0.0.1" if placed else None,
        zone="us-east-1a" if placed else None,
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=hashed,
        ssh_host_key="ssh-ed25519 AAAAexample" if hashed else None,
        ending_since=NOW if state is HostState.ENDING else None,
        unseen_since=None,
        expires_at=NOW + 86_400,
    )


@dataclass
class Scanning:
    """The hosts table, answering a scan `limit` items a page, failing on page `fail` if set."""

    table: Any
    limit: int = 2
    fail: int | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def scan(self, **call: Any) -> dict[str, Any]:
        self.calls.append(call)
        if len(self.calls) == self.fail:
            raise failure("Scan")
        return self.table.scan(**call, Limit=self.limit)


@dataclass
class KeysClient:
    """The keys table's client, leaving the keys of `leave` unprocessed the first `times` requests."""

    client: Any
    leave: set[str] = field(default_factory=set)
    times: int = KEY_READS
    calls: list[dict[str, Any]] = field(default_factory=list)

    def batch_get_item(self, RequestItems: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(RequestItems)
        if len(self.calls) > self.times:
            return self.client.batch_get_item(RequestItems=RequestItems)
        ((name, request),) = RequestItems.items()
        kept = [key for key in request["Keys"] if key["key_hash"] not in self.leave]
        left = [key for key in request["Keys"] if key["key_hash"] in self.leave]
        answer = self.client.batch_get_item(RequestItems={name: {**request, "Keys": kept}}) if kept else {}
        return {**answer, "UnprocessedKeys": {name: {**request, "Keys": left}} if left else {}}


@dataclass
class PagedEc2:
    """EC2's two describe calls, each answering its pages in order by `NextToken`, failing on the
    page `fail` names, as (operation, page from 1)."""

    instances: list[list[dict[str, Any]]]
    interfaces: list[list[dict[str, Any]]]
    fail: tuple[str, int] | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _page(self, operation: str, pages: list[list[dict[str, Any]]], key: str, call: dict[str, Any]) -> Any:
        self.calls.append((operation, call))
        page = int(call.get("NextToken", "0"))
        if self.fail == (operation, page + 1):
            raise failure(operation)
        answer: dict[str, Any] = {key: pages[page]}
        if page + 1 < len(pages):
            answer["NextToken"] = str(page + 1)
        return answer

    def describe_instances(self, **call: Any) -> dict[str, Any]:
        return self._page("DescribeInstances", self.instances, "Reservations", call)

    def describe_network_interfaces(self, **call: Any) -> dict[str, Any]:
        return self._page("DescribeNetworkInterfaces", self.interfaces, "NetworkInterfaces", call)


def instance(n: int, state: str = "running") -> dict[str, Any]:
    return {
        "Instances": [
            {
                "InstanceId": f"i-{n:08x}",
                "State": {"Name": state},
                "LaunchTime": datetime.datetime.fromtimestamp(NOW + n, tz=datetime.UTC),
                "Placement": {"AvailabilityZone": "us-east-1a"},
                "Tags": [{"Key": "rhi-host", "Value": f"launch-{n}"}, {"Key": "rhi-seat", "Value": "1"}],
            }
        ]
    }


def interface(group: str) -> dict[str, Any]:
    return {"Groups": [{"GroupId": group}]}


@dataclass
class Setting:
    hosts: Scanning
    keys: Any
    client: KeysClient
    ec2: PagedEc2
    ready_hash: str
    ending_hash: str

    def read(self) -> Any:
        return read(self.ec2, self.hosts, self.keys, SEAT_GROUPS)


@pytest.fixture
def setting(world: Any) -> Setting:
    """Three students' rows (ready, ending, launching), two records, a held seat and a draining
    one; the ready row's key and student 1's generation in the keys table, the ending row's key not."""
    ready_hash = key_hash(world.key(github_id=1))
    ending_hash = "e" * 64
    world.keys.put_item(Item=RevocationGeneration(github_id=1, generation=3, expires_at=NOW).to_item())
    items = [
        host_row(1, HostState.READY, ready_hash).to_item(),
        host_row(2, HostState.ENDING, ending_hash).to_item(),
        host_row(3, HostState.LAUNCHING).to_item(),
        StudentRecord(github_id=1, hosts={"small": 1}, seat=1, recent_launches=(), expires_at=NOW).to_item(),
        StudentRecord(github_id=2, hosts={"small": 1}, seat=2, recent_launches=(), expires_at=NOW).to_item(),
        Seat(number=1, state=SeatState.HELD, holder=1, empty_since=None, expires_at=NOW).to_item(),
        Seat(number=2, state=SeatState.DRAINING, holder=2, empty_since=None, expires_at=NOW).to_item(),
    ]
    for item in items:
        world.hosts.put_item(Item=item)
    client = KeysClient(world.keys.meta.client, times=0)
    keys = SimpleNamespace(name=world.keys.name, meta=SimpleNamespace(client=client))
    ec2 = PagedEc2(
        instances=[[instance(1), instance(2, "shutting-down")], [instance(3, "pending")]],
        interfaces=[[interface(SEAT_GROUPS[2])], [interface(SEAT_GROUPS[2])]],
    )
    return Setting(Scanning(world.hosts), keys, client, ec2, ready_hash, ending_hash)


def test_every_read_asks_for_every_page_with_consistent_reads(setting: Setting) -> None:
    found = setting.read()

    assert found.reads.hosts_table and found.reads.instances and found.reads.network_interfaces
    assert found.reads.keys_table
    assert found.errors == {}
    # Eight items at two a page, and each page scanned with consistent reads.
    assert len(setting.hosts.calls) >= 4
    assert all(call["ConsistentRead"] is True for call in setting.hosts.calls)
    assert sorted(row.github_id for row in found.rows) == [1, 2, 3]
    assert len(found.students) == 2 and len(found.seats) == 2 and found.class_record is not None

    assert [(i.instance_id, i.launch_id, i.state) for i in found.instances] == [
        ("i-00000001", "launch-1", InstanceState.RUNNING),
        ("i-00000002", "launch-2", InstanceState.SHUTTING_DOWN),
        ("i-00000003", "launch-3", InstanceState.PENDING),
    ]
    described = [call for operation, call in setting.ec2.calls if operation == "DescribeInstances"]
    assert len(described) == 2
    assert described[0] == {"Filters": [{"Name": "tag-key", "Values": ["rhi-host"]}], "MaxResults": EC2_PAGE}
    # Each EC2 call asks for pages, so that EC2 pages its answer.
    assert all(call["MaxResults"] == EC2_PAGE for _, call in setting.ec2.calls)

    # Only the draining seat's group, both pages counted.
    asked = [call for operation, call in setting.ec2.calls if operation == "DescribeNetworkInterfaces"]
    assert len(asked) == 2
    assert asked[0]["Filters"] == [{"Name": "group-id", "Values": [SEAT_GROUPS[2]]}]
    assert found.interfaces == {2: 2}

    # The ready and ending rows' hashes and every student's generation, in one consistent keys read.
    assert all(request["ConsistentRead"] is True for call in setting.client.calls for request in call.values())
    record = found.keys[setting.ready_hash]
    assert record is not None and record.github_id == 1
    assert found.keys == {setting.ready_hash: record, setting.ending_hash: None}
    assert found.generations == {1: 3, 2: 0, 3: 0}


@pytest.mark.parametrize("failing", ["hosts_table", "instances", "network_interfaces"])
def test_a_read_whose_second_page_fails_is_incomplete_with_its_first_page(setting: Setting, failing: str) -> None:
    if failing == "hosts_table":
        setting.hosts.fail = 2
    else:
        setting.ec2.fail = ("DescribeInstances" if failing == "instances" else "DescribeNetworkInterfaces", 2)

    found = setting.read()

    assert {name for name in ("hosts_table", "instances", "network_interfaces") if not getattr(found.reads, name)} == {
        failing
    }
    assert found.errors == {failing: "ClientError"}
    if failing == "hosts_table":
        first_page = setting.hosts.table.scan(ConsistentRead=True, Limit=2)["Items"]
        read_items = [*found.rows, *found.students, *found.seats, *filter(None, [found.class_record])]
        assert sorted(map(repr, read_items)) == sorted(map(repr, map(_record, first_page)))
    elif failing == "instances":
        assert [i.instance_id for i in found.instances] == ["i-00000001", "i-00000002"]
    else:
        assert found.interfaces == {2: 1}


def _record(item: dict[str, Any]) -> object:
    kinds: dict[ItemKind, Any] = {
        ItemKind.HOST_ROW: HostRow,
        ItemKind.STUDENT: StudentRecord,
        ItemKind.SEAT: Seat,
        ItemKind.CLASS: ClassRecord,
    }
    return kinds[item_kind(item)].from_item(item)


def test_a_key_still_unprocessed_after_key_reads_requests_makes_the_keys_read_incomplete(setting: Setting) -> None:
    setting.client.leave, setting.client.times = {setting.ready_hash, generation_key(1)["key_hash"]}, KEY_READS

    found = setting.read()

    assert len(setting.client.calls) == KEY_READS
    assert not found.reads.keys_table
    assert found.reads.hosts_table and found.reads.instances and found.reads.network_interfaces
    assert found.keys == {setting.ending_hash: None}
    assert found.generations == {2: 0, 3: 0}


def test_a_key_answered_before_key_reads_requests_is_read(setting: Setting) -> None:
    setting.client.leave, setting.client.times = {setting.ready_hash}, KEY_READS - 1

    found = setting.read()

    assert len(setting.client.calls) == KEY_READS
    assert found.reads.keys_table
    assert setting.ready_hash in found.keys and found.keys[setting.ready_hash] is not None


def test_no_draining_seat_asks_for_no_network_interface(setting: Setting, world: Any) -> None:
    world.hosts.put_item(
        Item=Seat(number=2, state=SeatState.FREE, holder=None, empty_since=None, expires_at=None).to_item()
    )

    found = setting.read()

    assert all(operation != "DescribeNetworkInterfaces" for operation, _ in setting.ec2.calls)
    assert found.reads.network_interfaces and found.interfaces == {}


@dataclass
class Answering:
    """A hosts table that answers every scan with `items` and `LastEvaluatedKey` `last`."""

    items: list[dict[str, Any]]
    last: dict[str, Any] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def scan(self, **call: Any) -> dict[str, Any]:
        self.calls.append(call)
        if len(self.calls) > 1:
            raise failure("Scan")
        return {"Items": self.items, **({"LastEvaluatedKey": self.last} if self.last is not None else {})}


def test_an_empty_last_evaluated_key_ends_the_scan(setting: Setting) -> None:
    hosts = Answering([Seat(1, SeatState.FREE, None, None, None).to_item()], last={})

    found = read(setting.ec2, hosts, setting.keys, SEAT_GROUPS)

    assert len(hosts.calls) == 1
    assert found.reads.hosts_table and found.errors == {}


def test_an_unreadable_item_makes_its_read_incomplete_and_keeps_the_rest(setting: Setting) -> None:
    unreadable_seat = Seat(1, SeatState.FREE, None, None, None).key()
    hosts = Answering([unreadable_seat, Seat(2, SeatState.FREE, None, None, None).to_item()])
    unreadable_instance = instance(1)["Instances"][0]
    del unreadable_instance["LaunchTime"]
    setting.ec2.instances = [[{"Instances": [unreadable_instance, instance(2)["Instances"][0]]}]]

    found = read(setting.ec2, hosts, setting.keys, SEAT_GROUPS)

    assert not found.reads.hosts_table and not found.reads.instances
    assert found.errors == {"hosts_table": "RecordError", "instances": "RecordError"}
    assert [seat.number for seat in found.seats] == [2]
    assert [i.instance_id for i in found.instances] == ["i-00000002"]
