"""The sweeper's run, run after run, against the hosts and keys tables that moto creates
(tests/unit/hosts/conftest.py), a stand-in for EC2 that pages its answers and records each
termination and each AMI it deregisters, a stand-in for CloudFormation that answers the hosts
stack's status, and the Lambda double that records each invocation. Nothing here reaches a network."""

from __future__ import annotations

import datetime
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError
from botocore.parsers import ResponseParserError

from rhi_common import host_metrics
from rhi_common.host_records import (
    CLASS_KEY,
    PARTITION,
    SORT,
    ClassRecord,
    HostRow,
    HostState,
    Seat,
    SeatState,
    StudentRecord,
    seat_key,
    student_key,
)
from rhi_common.host_settings import HostSettings, HostSettingsError, parse_host_settings, size_vcpus
from rhi_common.keys import key_hash
from rhi_common.remote_write import decode, encode
from rhi_common.students import KeyKind
from rhi_common.tables import KEYS
from rhi_hosts import metrics, sweeper
from rhi_hosts.decide import Inputs, TerminationReason
from rhi_hosts.handler import ConfigurationError
from rhi_hosts.launch import begin
from rhi_hosts.sweeper import Clients, Environment, SweeperRun, Tables, run_once

GROUPS = {1: "sg-00000001", 2: "sg-00000002", 3: "sg-00000003", 4: "sg-00000004"}
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleHostKeyOnly"
STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/Rhi-Hosts/0f0e0d0c-0b0a-4908-8706-050403020100"
# The AMI the launch template's latest version names, of the hosts' recipe.
TEMPLATE_AMI = "ami-0000000000000001"
SMALL = size_vcpus("small")
MINUTE = 60


def failure(world: Any, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "InternalError", "Message": world.aws_text}}, operation)


def address(instance_id: str) -> str:
    return f"10.0.0.{int(instance_id.removeprefix('i-'), 16) % 250 + 1}"


def instance(instance_id: str, launch: str, launched: int, state: str = "running") -> dict[str, Any]:
    return {
        "InstanceId": instance_id,
        "State": {"Name": state},
        "LaunchTime": datetime.datetime.fromtimestamp(launched, datetime.UTC),
        "PrivateIpAddress": address(instance_id),
        "Placement": {"AvailabilityZone": "us-east-1a"},
        "Tags": [{"Key": "rhi-host", "Value": launch}],
    }


@dataclass
class Ec2:
    """EC2's describe calls, in pages of `page`, failing on the page `fail` names as (operation,
    page from 1); `terminate_instances`, recorded, failing for the instances in `refuse`. With
    `malformed`, a failure is an answer the SDK cannot parse rather than an error of the service."""

    world: Any
    instances: list[dict[str, Any]] = field(default_factory=list)
    interfaces: list[dict[str, Any]] = field(default_factory=list)
    page: int = 1000
    fail: tuple[str, int] | None = None
    refuse: set[str] = field(default_factory=set)
    terminations: list[list[str]] = field(default_factory=list)
    groups_asked: list[list[str]] = field(default_factory=list)
    malformed: bool = False
    # The cleanup's reads: the AMIs the account owns, by ID and state, each of the hosts' recipe;
    # the image calls `refuse_images` names raise.
    amis: dict[str, str] = field(default_factory=lambda: {TEMPLATE_AMI: "available"})
    refuse_images: set[str] = field(default_factory=set)
    deregistered: list[dict[str, Any]] = field(default_factory=list)

    def _failure(self, operation: str) -> Exception:
        return ResponseParserError(self.world.aws_text) if self.malformed else failure(self.world, operation)

    @property
    def terminated(self) -> list[str]:
        return [one for call in self.terminations for one in call]

    def _pages(self, operation: str, items: list[Any], key: str, call: dict[str, Any]) -> dict[str, Any]:
        number = int(call.get("NextToken", "0"))
        if self.fail == (operation, number + 1):
            raise self._failure(operation)
        start = number * self.page
        answer: dict[str, Any] = {key: items[start : start + self.page]}
        if start + self.page < len(items):
            answer["NextToken"] = str(number + 1)
        return answer

    def describe_instances(self, **call: Any) -> dict[str, Any]:
        reservations = [{"Instances": [each]} for each in self.instances]
        return self._pages("DescribeInstances", reservations, "Reservations", call)

    def describe_network_interfaces(self, **call: Any) -> dict[str, Any]:
        groups = set(call["Filters"][0]["Values"])
        self.groups_asked.append(sorted(groups))
        found = [each for each in self.interfaces if any(g["GroupId"] in groups for g in each["Groups"])]
        return self._pages("DescribeNetworkInterfaces", found, "NetworkInterfaces", call)

    def terminate_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        if set(InstanceIds) & self.refuse:
            raise self._failure("TerminateInstances")
        self.terminations.append(list(InstanceIds))
        return {"TerminatingInstances": []}

    def describe_launch_template_versions(self, **call: Any) -> dict[str, Any]:
        return {"LaunchTemplateVersions": [{"VersionNumber": 2, "LaunchTemplateData": {"ImageId": TEMPLATE_AMI}}]}

    def describe_images(self, **call: Any) -> dict[str, Any]:
        if "DescribeImages" in self.refuse_images:
            raise self._failure("DescribeImages")
        image = "arn:aws:imagebuilder:us-east-1:123456789012:image/rhi-hosts-image-" + "0a" * 32 + "/1.0.0/1"
        tags = [{"Key": "Ec2ImageBuilderArn", "Value": image}]
        return {"Images": [{"ImageId": one, "State": state, "Tags": tags} for one, state in self.amis.items()]}

    def deregister_image(self, **call: Any) -> dict[str, Any]:
        if "DeregisterImage" in self.refuse_images:
            raise self._failure("DeregisterImage")
        self.deregistered.append(call)
        return {"Return": True, "DeleteSnapshotResults": [{"SnapshotId": "snap-0000000000000002", "ReturnCode": "success"}]}

    def set_state(self, instance_id: str, state: str) -> None:
        next(each for each in self.instances if each["InstanceId"] == instance_id)["State"] = {"Name": state}


class Hosts:
    """The hosts table, watched: its scans counted; with `fail_scan`, a scan whose first page lacks
    the items of `hide` and whose second page fails; its transactions recorded; and `meddle` called
    once, before the first write to the item `target`, as another writer landing first."""

    def __init__(
        self,
        table: Any,
        *,
        hide: tuple[dict[str, str], ...] = (),
        fail_scan: bool = False,
        target: dict[str, str] | None = None,
        meddle: Callable[[], object] | None = None,
    ) -> None:
        self.table, self.name, self.hide, self.fail_scan = table, table.name, hide, fail_scan
        self.target, self.meddle = target, meddle
        self.scans = 0
        self.transactions: list[list[dict[str, Any]]] = []
        self.meta = SimpleNamespace(client=self)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.table, name)

    def _touch(self, key: dict[str, str]) -> None:
        if self.meddle is not None and key == self.target:
            meddle, self.meddle = self.meddle, None
            meddle()

    def scan(self, **call: Any) -> dict[str, Any]:
        self.scans += 1
        if not self.fail_scan:
            return self.table.scan(**call)
        if "ExclusiveStartKey" in call:
            raise ClientError({"Error": {"Code": "InternalServerError", "Message": "text-from-aws"}}, "Scan")
        items = self.table.scan(ConsistentRead=True)["Items"]
        shown = [each for each in items if {PARTITION: each[PARTITION], SORT: each[SORT]} not in self.hide]
        return {"Items": shown, "LastEvaluatedKey": {"page": "2"}}

    def update_item(self, **call: Any) -> Any:
        self._touch(call["Key"])
        return self.table.update_item(**call)

    def transact_write_items(self, TransactItems: list[dict[str, Any]]) -> Any:
        self.transactions.append(TransactItems)
        for item in TransactItems:
            (body,) = item.values()
            self._touch(body["Key"])
        return self.table.meta.client.transact_write_items(TransactItems=TransactItems)


class Scene:
    """Rows, records, seats and instances written for a run."""

    def __init__(self, world: Any, ec2: Ec2) -> None:
        self.world, self.ec2 = world, ec2
        self.rows: dict[str, HostRow] = {}
        self.serial = 0

    def instance(self, launch: str, launched: int, state: str = "running") -> str:
        self.serial += 1
        instance_id = f"i-{self.serial:08x}"
        self.ec2.instances.append(instance(instance_id, launch, launched, state))
        return instance_id

    def row(
        self,
        name: str,
        state: HostState,
        *,
        created: int,
        instance_id: str | None = None,
        launch: str | None = None,
        keyed: bool = False,
        revoked: bool = False,
        ends_at: int | None = None,
        unseen_since: int | None = None,
        ending_since: int | None = None,
        seat: int = 1,
        github_id: int | None = None,
        alias: str | None = None,
    ) -> HostRow:
        world = self.world
        launch = launch or world.launch_id()
        hashed = key_hash(world.key(kind=KeyKind.HOST, launch=launch, revoked=revoked)) if keyed else None
        row = HostRow(
            github_id=world.student if github_id is None else github_id,
            name=name,
            alias=alias or world.alias,
            launch_id=launch,
            size="small",
            state=state,
            version=2,
            created_at=created,
            ends_at=ends_at if ends_at is not None else created + 3600,
            latest_end=created + 8 * 3600,
            seat=seat,
            attempt=1,
            attempt_subnet=world.zones[0][1],
            instance_id=instance_id,
            private_address=None if instance_id is None else address(instance_id),
            zone=None if instance_id is None else "us-east-1a",
            generation=0,
            enrolment_command=None,
            enrolment_asked_at=None,
            key_hash=hashed,
            ssh_host_key=HOST_KEY if keyed else None,
            ending_since=ending_since if ending_since is not None or state is not HostState.ENDING else world.now,
            unseen_since=unseen_since,
            expires_at=world.now + 90 * 86_400,
        )
        world.hosts.put_item(Item=row.to_item())
        self.rows[name] = row
        return row

    def counts(self, github_id: int, small: int, seat: int = 1) -> None:
        record = StudentRecord(github_id, {"small": small}, seat, (), self.world.now + 90 * 86_400)
        self.world.hosts.put_item(Item=record.to_item())

    def seat(self, number: int, state: SeatState, holder: int | None, empty_since: int | None = None) -> None:
        expires = None if holder is None else self.world.now + 90 * 86_400
        self.world.hosts.put_item(Item=Seat(number, state, holder, empty_since, expires).to_item())

    def interface(self, seat: int) -> None:
        self.ec2.interfaces.append({"NetworkInterfaceId": f"eni-{seat:08x}", "Groups": [{"GroupId": GROUPS[seat]}]})


class CloudWatch:
    """A CloudWatch client that records each publication, or raises at each with `refuse`."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.refuse = refuse

    def put_metric_data(self, **call: Any) -> dict[str, Any]:
        self.calls.append(call)
        if self.refuse:
            raise ClientError({"Error": {"Code": "InternalFailure", "Message": "text-from-aws"}}, "PutMetricData")
        return {}


class CloudFormation:
    """CloudFormation's description of the hosts stack, settled."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def describe_stacks(self, StackName: str) -> dict[str, Any]:
        self.asked.append(StackName)
        return {"Stacks": [{"StackId": StackName, "StackStatus": "UPDATE_ROLLBACK_COMPLETE"}]}


def clients(world: Any, ec2: Ec2, functions: Any = None, cloudwatch: CloudWatch | None = None) -> Clients:
    return Clients(
        ec2=ec2,
        functions=functions or world.functions,
        host_issuer_function=world.host_issuer,
        cloudwatch=cloudwatch or CloudWatch(),
        cloudformation=CloudFormation(),
        hosts_stack=STACK_ID,
    )


def sweep(
    world: Any,
    ec2: Ec2,
    *,
    at: int | None = None,
    hosts: Any = None,
    functions: Any = None,
    cloudwatch: CloudWatch | None = None,
) -> SweeperRun:
    tables = Tables(hosts=world.hosts if hosts is None else hosts, keys=world.keys)
    return run_once(clients(world, ec2, functions, cloudwatch), tables, HostSettings(), world.now if at is None else at, seat_groups=GROUPS)


def stored_row(world: Any, name: str) -> HostRow | None:
    return world.row(name)


def count(world: Any, github_id: int) -> int | None:
    item = world.hosts.get_item(Key=student_key(github_id), ConsistentRead=True).get("Item")
    return None if item is None else StudentRecord.from_item(item).count("small")


def vcpus(world: Any) -> int:
    return ClassRecord.from_item(world.hosts.get_item(Key=dict(CLASS_KEY), ConsistentRead=True)["Item"]).vcpus_in_use


def seat(world: Any, number: int) -> Seat:
    return Seat.from_item(world.hosts.get_item(Key=seat_key(number), ConsistentRead=True)["Item"])


def asked(world: Any) -> list[tuple[str, str]]:
    """The host issuer's asynchronous invocations, as (host's name, action)."""
    found = []
    for _, call in world.functions.calls:
        assert call["FunctionName"] == world.host_issuer
        assert call["InvocationType"] == "Event"
        payload = json.loads(call["Payload"])
        found.append((payload["name"], payload["action"]))
    return found


def lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [json.loads(record.getMessage()) for record in caplog.records if record.name == "rhi_hosts.sweeper"]


# test_an_incomplete_read


@pytest.mark.parametrize("failing", ["hosts_table", "instances"])
def test_an_incomplete_read(world: Any, failing: str) -> None:
    """A read whose second page fails: what a complete read would take as absent is left alone."""
    now = world.now
    ec2 = Ec2(world, page=1)
    scene = Scene(world, ec2)
    # A ready row naming a running instance: without its row, the instance would seem to have none.
    named_launch = world.launch_id()
    named = scene.instance(named_launch, now - 3000)
    scene.row("named", HostState.READY, created=now - 3000, instance_id=named, launch=named_launch, keyed=True)
    # A launching row, marked unseen, and an ending row long unseen: their instances are on page 2.
    launching_launch, ending_launch = world.launch_id(), world.launch_id()
    scene.row("launching", HostState.LAUNCHING, created=now - 300, launch=launching_launch, unseen_since=now - 60)
    late = scene.instance(launching_launch, now - 280)
    ending = scene.instance(ending_launch, now - 4 * 3600)
    scene.row(
        "ending",
        HostState.ENDING,
        created=now - 4 * 3600,
        instance_id=ending,
        launch=ending_launch,
        ending_since=now - 3 * 3600,
        unseen_since=now - 3600,
    )
    # Seat 2 drains, empty long enough: only the row naming it keeps it.
    scene.row("seated", HostState.LAUNCHING, created=now - 30, seat=2)
    scene.counts(world.student, 4)
    world.open(vcpus=4 * SMALL)
    scene.seat(2, SeatState.DRAINING, world.student, empty_since=now - 3600)
    before = world.hosts.scan(ConsistentRead=True)["Items"]

    if failing == "hosts_table":
        hosts = Hosts(world.hosts, hide=(scene.rows["named"].key(), scene.rows["seated"].key()), fail_scan=True)
    else:
        hosts = Hosts(world.hosts)
        ec2.fail = ("DescribeInstances", 2)
    published = CloudWatch()
    run = sweep(world, ec2, hosts=hosts, cloudwatch=published)

    assert getattr(run.inputs.reads, failing) is False
    assert run.decision.incomplete
    assert run.completed is False
    assert count(world, world.student) == 4
    assert vcpus(world) == 4 * SMALL
    assert seat(world, 2).state is SeatState.DRAINING
    assert all(stored_row(world, name) is not None for name in ("named", "launching", "ending", "seated"))
    assert named not in ec2.terminated
    assert late not in ec2.terminated
    assert all(each.reason is not TerminationReason.NO_ROW for each in run.decision.terminations)
    # No item deleted.
    assert len(world.hosts.scan(ConsistentRead=True)["Items"]) == len(before)
    # Its numbers would rest on a partial read: nothing is published.
    assert published.calls == []


# test_each_act


@dataclass
class EachAct:
    """A world where one run has every kind of act to make."""

    scene: Scene
    small: int
    orphan: str

    @property
    def rows(self) -> dict[str, HostRow]:
        return self.scene.rows


def each_act(world: Any, ec2: Ec2) -> EachAct:
    now = world.now
    scene = Scene(world, ec2)
    rows = scene.rows
    # An end: a ready host past its end.
    launch = world.launch_id()
    scene.row(
        "ended",
        HostState.READY,
        created=now - 3600,
        instance_id=scene.instance(launch, now - 3500),
        launch=launch,
        keyed=True,
        ends_at=now - 60,
    )
    # An instance written: a launching row with none, past the grace, and an instance of its launch.
    launch = world.launch_id()
    scene.row("written", HostState.LAUNCHING, created=now - 300, launch=launch)
    scene.instance(launch, now - 290)
    # An enrolment: a launching row with its instance.
    launch = world.launch_id()
    enrolled = scene.instance(launch, now - 290)
    scene.row("enrolled", HostState.LAUNCHING, created=now - 300, instance_id=enrolled, launch=launch)
    # A revocation and a termination: an ending row with its key and its running instance.
    launch = world.launch_id()
    scene.row(
        "revoked",
        HostState.ENDING,
        created=now - 3600,
        instance_id=scene.instance(launch, now - 3500),
        launch=launch,
        keyed=True,
        ending_since=now - 60,
    )
    # A termination for want of a row.
    orphan = scene.instance(world.launch_id(), now - 600)
    # A take-back: a launching row long unanswered, marked at an earlier run.
    scene.row("taken", HostState.LAUNCHING, created=now - 400, unseen_since=now - 60)
    # A deletion: an ending row whose instance is shutting down, with no key.
    launch = world.launch_id()
    scene.row(
        "deleted",
        HostState.ENDING,
        created=now - 3600,
        instance_id=scene.instance(launch, now - 3500, "shutting-down"),
        launch=launch,
        ending_since=now - 120,
    )
    # A row's mark set: a launching row with no instance, past the grace.
    scene.row("marked", HostState.LAUNCHING, created=now - 200)
    # A row's mark cleared and an end in one run: an instance of its launch, past the ready timeout.
    launch = world.launch_id()
    scene.row("cleared", HostState.LAUNCHING, created=now - 700, launch=launch, unseen_since=now - 100)
    scene.instance(launch, now - 650)
    small = len(rows)
    scene.counts(world.student, small)
    world.open(vcpus=small * SMALL)
    # A seat freed with its student's record; a seat's mark set; a seat's mark cleared.
    scene.seat(2, SeatState.DRAINING, 77, empty_since=now - 11 * MINUTE)
    scene.counts(77, 0, seat=2)
    scene.seat(3, SeatState.DRAINING, 78)
    scene.seat(4, SeatState.DRAINING, 79, empty_since=now - 100)
    scene.interface(4)
    return EachAct(scene, small, orphan)


def effects(world: Any, ec2: Ec2, acts: EachAct) -> dict[str, bool]:
    """Whether each act's write is in the world."""
    now, rows = world.now, acts.rows

    def row(name: str) -> HostRow | None:
        return stored_row(world, name)

    instance_of = {each["Tags"][0]["Value"]: each["InstanceId"] for each in ec2.instances}
    ended, written, marked, cleared = row("ended"), row("written"), row("marked"), row("cleared")
    freed = seat(world, 2)
    return {
        "end": ended is not None
        and ended.state is HostState.ENDING
        and ended.ending_since == now
        and ended.version == 3,
        "instance_write": written is not None
        and written.instance_id == instance_of[rows["written"].launch_id]
        and written.private_address == address(written.instance_id or "")
        and written.version == 3,
        "enrolment": ("enrolled", "enrol") in asked(world),
        "revocation": ("revoked", "revoke") in asked(world),
        "termination_ending": rows["revoked"].instance_id in ec2.terminated,
        "termination_no_row": acts.orphan in ec2.terminated,
        "take_back": row("taken") is None,
        "deletion_ended": row("deleted") is None,
        "row_mark_set": marked is not None and marked.unseen_since == now and marked.version == 2,
        "row_mark_cleared_and_end": cleared is not None
        and cleared.unseen_since is None
        and cleared.state is HostState.ENDING,
        "seat_freed": freed.state is SeatState.FREE
        and freed.holder is None
        and freed.expires_at is None
        and count(world, 77) is None,
        "seat_mark_set": seat(world, 3).empty_since == now,
        "seat_mark_cleared": seat(world, 4).empty_since is None and seat(world, 4).holder == 79,
    }


def _bump(world: Any, key: dict[str, str]) -> Callable[[], object]:
    return lambda: world.hosts.update_item(
        Key=key, UpdateExpression="SET version = version + :one", ExpressionAttributeValues={":one": 1}
    )


# For each act whose condition another writer breaks: the item it writes and that writer's change.
MEDDLES: dict[str, Callable[[Any, EachAct], tuple[dict[str, str], Callable[[], object]]]] = {
    "end": lambda world, acts: (acts.rows["ended"].key(), _bump(world, acts.rows["ended"].key())),
    "instance_write": lambda world, acts: (
        acts.rows["written"].key(),
        lambda: world.hosts.update_item(
            Key=acts.rows["written"].key(),
            UpdateExpression="SET instance_id = :i, private_address = :a, #zone = :z",
            ExpressionAttributeNames={"#zone": "zone"},
            ExpressionAttributeValues={":i": "i-0000aaaa", ":a": "10.0.0.250", ":z": "us-east-1b"},
        ),
    ),
    "take_back": lambda world, acts: (acts.rows["taken"].key(), _bump(world, acts.rows["taken"].key())),
    "deletion_ended": lambda world, acts: (acts.rows["deleted"].key(), _bump(world, acts.rows["deleted"].key())),
    "row_mark_set": lambda world, acts: (
        acts.rows["marked"].key(),
        lambda: world.hosts.update_item(
            Key=acts.rows["marked"].key(),
            UpdateExpression="SET launch_id = :l",
            ExpressionAttributeValues={":l": world.launch_id()},
        ),
    ),
    "seat_freed": lambda world, _: (
        seat_key(2),
        lambda: world.hosts.update_item(
            Key=seat_key(2), UpdateExpression="SET empty_since = :e", ExpressionAttributeValues={":e": world.now}
        ),
    ),
    "seat_mark_set": lambda world, _: (
        seat_key(3),
        lambda: world.hosts.update_item(
            Key=seat_key(3), UpdateExpression="SET holder = :h", ExpressionAttributeValues={":h": 99}
        ),
    ),
}
KINDS = {
    "end": "end",
    "instance_write": "instance_write",
    "take_back": "deletion",
    "deletion_ended": "deletion",
    "row_mark_set": "row_mark",
    "seat_freed": "seat_freed",
    "seat_mark_set": "seat_mark",
}


def cancelled() -> None:
    """A transaction cancelled for want of throughput, with no condition failed."""
    reasons = [{"Code": "None"}, {"Code": "ProvisionedThroughputExceeded"}, {"Code": "None"}]
    error = {"Code": "TransactionCanceledException", "Message": "text-from-aws"}
    raise ClientError({"Error": error, "CancellationReasons": reasons}, "TransactWriteItems")


# A deletion's transaction cancelled for another reason than a condition: the row it would delete.
CANCELLED = {"take_back_cancelled": "taken", "deletion_ended_cancelled": "deleted"}


@pytest.mark.parametrize("case", ["applied", *MEDDLES, "a_call_fails", *CANCELLED])
def test_each_act(world: Any, caplog: pytest.LogCaptureFixture, case: str) -> None:
    """Each kind of act with its conditions; a condition another writer broke; a call that fails, and
    a transaction cancelled for another reason than a condition."""
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    ec2 = Ec2(world)
    acts = each_act(world, ec2)
    hosts: Any = world.hosts
    if case in MEDDLES:
        target, meddle = MEDDLES[case](world, acts)
        hosts = Hosts(world.hosts, target=target, meddle=meddle)
    if case == "a_call_fails":
        ec2.refuse = {acts.orphan}
    if case in CANCELLED:
        hosts = Hosts(world.hosts, target=acts.rows[CANCELLED[case]].key(), meddle=cancelled)

    run = sweep(world, ec2, hosts=hosts)

    expected = {name: True for name in effects(world, ec2, acts)}
    if case in MEDDLES:
        expected[case] = False
    if case == "a_call_fails":
        expected["termination_no_row"] = False
    if case in CANCELLED:
        expected[case.removesuffix("_cancelled")] = False
    assert effects(world, ec2, acts) == expected
    given_back = expected["take_back"] + expected["deletion_ended"]
    assert count(world, world.student) == acts.small - given_back
    assert vcpus(world) == (acts.small - given_back) * SMALL
    # The seat stays the student's.
    assert world.hosts.get_item(Key=student_key(world.student), ConsistentRead=True)["Item"]["seat"] == 1
    # One termination call per instance, one invocation per request.
    assert all(len(call) == 1 for call in ec2.terminations)
    assert len(world.functions.calls) == 2
    assert run.completed is True
    acts_logged = [line for line in lines(caplog) if line["event"] == "sweeper_act"]
    outcomes = [(line["act"], line["outcome"]) for line in acts_logged]
    if case in MEDDLES:
        assert (KINDS[case], "another_writer") in outcomes
        assert run.failed_acts == {}
    elif case == "a_call_fails":
        assert run.failed_acts == {"termination": 1}
        assert ("termination", "failed") in outcomes
    elif case in CANCELLED:
        assert run.failed_acts == {"deletion": 1}
        (failed,) = [line for line in acts_logged if line["outcome"] == "failed"]
        # The class of the error raised, never a code or text of AWS's.
        assert (failed["act"], failed["name"], failed["error"]) == ("deletion", CANCELLED[case], "ClientError")
    else:
        assert run.failed_acts == {}
        assert {outcome for _, outcome in outcomes} == {"applied"}
    assert len(outcomes) == 14
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert summary["completed"] is True
    assert summary["failed_starts"] == {"small": 1}
    assert summary["ends"] == {"end": 1, "ready_timeout": 1}
    assert summary["terminations"] == {"ending": 1, "no_row": 1}


# test_the_image_cleanup


@pytest.mark.parametrize("case", ["removed", "removal_fails", "read_fails", "cleanup_raises"])
def test_the_image_cleanup(
    world: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A run removes, after its acts, an AMI of the hosts' recipe that the template does not name,
    with its snapshots; a cleanup that fails, in a call, in a read or as a whole, is logged by its
    error's class, and the run still applies every act of its decision and completes."""
    caplog.set_level(logging.INFO)
    ec2 = Ec2(world)
    acts = each_act(world, ec2)
    stray = "ami-0000000000000003"
    ec2.amis[stray] = "available"
    if case == "removal_fails":
        ec2.refuse_images = {"DeregisterImage"}
    if case == "read_fails":
        ec2.refuse_images = {"DescribeImages"}
    if case == "cleanup_raises":

        def raising(*arguments: object) -> None:
            raise RuntimeError(world.aws_text)

        monkeypatch.setattr(sweeper.images, "clean", raising)
    published = CloudWatch()

    run = sweep(world, ec2, cloudwatch=published)

    assert effects(world, ec2, acts) == {name: True for name in effects(world, ec2, acts)}
    assert run.completed is True and run.failed_acts == {}
    assert len(published.calls) == 1
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert summary["completed"] is True
    logged = [json.loads(r.getMessage()) for r in caplog.records if r.name in ("rhi_hosts.images", "rhi_hosts.sweeper")]
    cleanup = [line for line in logged if line["event"].startswith(("hosts_image", "sweeper_images"))]
    if case == "removed":
        assert ec2.deregistered == [{"ImageId": stray, "DeleteAssociatedSnapshots": True}]
        assert cleanup == [
            {
                "event": "hosts_image_removed",
                "image_id": stray,
                "snapshots": [{"snapshot_id": "snap-0000000000000002", "result": "success"}],
            }
        ]
        # After the acts of the decision.
        events = [line["event"] for line in logged]
        assert events.index("hosts_image_removed") > max(i for i, e in enumerate(events) if e == "sweeper_act")
        return
    assert ec2.deregistered == []
    assert all(world.aws_text not in record.getMessage() for record in caplog.records)
    assert cleanup == {
        "removal_fails": [{"event": "hosts_image_removal", "image_id": stray, "error": "ClientError"}],
        "read_fails": [{"event": "hosts_images_read", "read": "images", "error": "ClientError"}],
        "cleanup_raises": [{"event": "sweeper_images", "error": "RuntimeError"}],
    }[case]


# test_an_ending_row_to_its_end


def test_an_ending_row_to_its_end(world: Any) -> None:
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    launch = world.launch_id()
    running = scene.instance(launch, now - 3600)
    row = scene.row(
        "host", HostState.ENDING, created=now - 3600, instance_id=running, launch=launch, keyed=True, ending_since=now
    )
    scene.counts(world.student, 1)
    scene.seat(1, SeatState.HELD, world.student)
    world.open(vcpus=SMALL)
    hosts = Hosts(world.hosts)

    first = sweep(world, ec2, hosts=hosts)
    assert first.completed
    assert asked(world) == [("host", "revoke")]
    assert ec2.terminations == [[running]]
    assert stored_row(world, "host") is not None
    assert hosts.transactions == []

    # The host issuer revokes the key; EC2 shuts the instance down.
    world.keys.update_item(
        Key={KEYS.partition_key.name: row.key_hash},
        UpdateExpression="SET revoked_at = :at",
        ExpressionAttributeValues={":at": now},
    )
    ec2.set_state(running, "shutting-down")
    second = sweep(world, ec2, at=now + MINUTE, hosts=hosts)

    assert second.completed
    assert stored_row(world, "host") is None
    assert count(world, world.student) == 0
    assert vcpus(world) == 0
    (transaction,) = hosts.transactions
    assert sorted(next(iter(item)) for item in transaction) == ["Delete", "Update", "Update"]
    keys = [next(iter(item.values()))["Key"] for item in transaction]
    assert keys == [row.key(), student_key(world.student), dict(CLASS_KEY)]
    held = seat(world, 1)
    assert held.state is SeatState.HELD
    assert held.holder == world.student
    assert ec2.terminations == [[running]]


# test_a_launch_with_no_answer


def test_a_launch_with_no_answer(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    taken: list[str] = []
    take_back = sweeper.take_back
    monkeypatch.setattr(
        sweeper, "take_back", lambda table, row, **kw: taken.append(row.name) or take_back(table, row, **kw)
    )
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    row = scene.row("host", HostState.LAUNCHING, created=now - 300)
    scene.counts(world.student, 1)
    world.open(vcpus=SMALL)

    first = sweep(world, ec2)
    marked = stored_row(world, "host")
    assert first.completed
    assert marked is not None
    assert marked.unseen_since == now
    assert count(world, world.student) == 1
    assert vcpus(world) == SMALL

    second = sweep(world, ec2, at=now + MINUTE)
    assert second.completed
    # Taken back as the hosts API takes a launch back.
    assert taken == ["host"]
    assert stored_row(world, "host") is None
    assert count(world, world.student) == 0
    assert vcpus(world) == 0

    # The instance of that launch appears after its row was taken back: it has no row.
    late = scene.instance(row.launch_id, now - 200)
    third = sweep(world, ec2, at=now + 2 * MINUTE)
    assert third.completed
    assert [(each.instance_id, each.reason) for each in third.decision.terminations] == [
        (late, TerminationReason.NO_ROW)
    ]
    assert ec2.terminations == [[late]]


def test_a_freed_seat_keeps_a_new_record(world: Any) -> None:
    """The record of a student is deleted with their old seat only while it names that seat: one a
    new launch wrote for another seat, after the old record expired, stays with its count."""
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    scene.seat(2, SeatState.DRAINING, world.student, empty_since=now - 3600)
    scene.counts(world.student, 0, seat=2)

    def relaunch() -> None:
        # The old record expires, and a new launch takes seat 1, after the run read them.
        world.hosts.delete_item(Key=student_key(world.student))
        begin(
            world.hosts,
            github_id=world.student,
            alias=world.alias,
            launch_id=world.launch_id(),
            name="new",
            size="small",
            minutes=None,
            generation=0,
            seats=(1, 2),
            zones=world.zones,
            settings=HostSettings(),
            course_end=world.course_end,
            now=now,
        )

    first = sweep(world, ec2, hosts=Hosts(world.hosts, target=seat_key(2), meddle=relaunch))
    assert first.completed
    assert first.failed_acts == {}
    assert seat(world, 2).state is SeatState.DRAINING
    assert count(world, world.student) == 1

    # The next run reads the new record: the old seat is freed alone.
    second = sweep(world, ec2, at=now + MINUTE)
    assert second.completed
    assert seat(world, 2).state is SeatState.FREE
    record = world.hosts.get_item(Key=student_key(world.student), ConsistentRead=True)["Item"]
    assert StudentRecord.from_item(record).seat == 1
    assert count(world, world.student) == 1
    assert stored_row(world, "new") is not None


def test_a_termination_line_names_its_row(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    """A termination's line holds the host of the row that is the instance's, and none when rows of
    two students share its launch ID."""
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    shared = world.launch_id()
    for github_id, name, alias in ((world.student, "first", "first-alias"), (77, "second", "second-alias")):
        scene.row(name, HostState.ENDING, created=now - 700, launch=shared, github_id=github_id, alias=alias)
    unshared = world.launch_id()
    scene.row("own", HostState.ENDING, created=now - 700, launch=unshared)
    ambiguous, own = scene.instance(shared, now - 650), scene.instance(unshared, now - 650)

    sweep(world, ec2)

    terminated = {line["instance_id"]: line for line in lines(caplog) if line.get("act") == "termination"}
    assert terminated[ambiguous] == {
        "event": "sweeper_act",
        "act": "termination",
        "outcome": "applied",
        "instance_id": ambiguous,
        "at": now,
        "reason": "ending",
    }
    assert (terminated[own]["alias"], terminated[own]["name"]) == (world.alias, "own")


def test_a_partial_scan_names_no_host_for_a_termination(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    """An instance past eight hours whose row is on the page a scan did not return: another
    student's row of the same launch, naming no instance, is not taken for its row."""
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    shared = world.launch_id()
    old = scene.instance(shared, now - 9 * 3600)
    scene.row("other", HostState.LAUNCHING, created=now - 9 * 3600, launch=shared, github_id=77, alias="other-alias")
    owner = scene.row("owner", HostState.READY, created=now - 9 * 3600, launch=shared, instance_id=old, keyed=True)

    run = sweep(world, ec2, hosts=Hosts(world.hosts, hide=(owner.key(),), fail_scan=True))

    assert run.inputs.reads.hosts_table is False
    assert [(each.instance_id, each.reason) for each in run.decision.terminations] == [
        (old, TerminationReason.EIGHT_HOURS)
    ]
    (line,) = [line for line in lines(caplog) if line.get("act") == "termination"]
    assert line == {
        "event": "sweeper_act",
        "act": "termination",
        "outcome": "applied",
        "instance_id": old,
        "at": now,
        "reason": "eight_hours",
    }


def test_an_answer_the_sdk_cannot_parse(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    """A response the SDK cannot parse fails its act alone, or makes its read incomplete: the run
    still tries every other act, returns, and logs its summary."""
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    now = world.now
    ec2 = Ec2(world, page=1, malformed=True)
    scene = Scene(world, ec2)
    first, second = scene.instance(world.launch_id(), now - 600), scene.instance(world.launch_id(), now - 600)
    ec2.refuse = {first}

    run = sweep(world, ec2)
    assert ec2.terminated == [second]
    assert run.failed_acts == {"termination": 1}
    assert run.completed
    (failed,) = [line for line in lines(caplog) if line.get("outcome") == "failed"]
    assert (failed["instance_id"], failed["error"]) == (first, "ResponseParserError")

    caplog.clear()
    ec2.fail = ("DescribeInstances", 2)
    run = sweep(world, ec2, at=now + MINUTE)
    assert run.inputs.reads.instances is False
    assert run.inputs.reads.hosts_table is True
    assert run.completed is False
    assert run.comparison is not None
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert summary["completed"] is False
    assert summary["incomplete_reads"] == ["instances"]
    assert summary["read_errors"] == {"instances": "ResponseParserError"}
    assert all(world.aws_text not in record.getMessage() for record in caplog.records)


# test_the_comparison


def test_the_comparison(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    scene.row("one", HostState.LAUNCHING, created=now - 30)
    scene.row("two", HostState.LAUNCHING, created=now - 30)
    scene.counts(world.student, 3)  # one more than its rows
    scene.counts(55, 1, seat=2)  # a count with no row
    world.open(vcpus=50)

    run = sweep(world, ec2)
    assert run.comparison is not None
    numbers = vars(run.comparison)
    assert numbers == {"class_difference": 50 - 2 * SMALL, "students_difference": 2, "differing_counts": 2}
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert summary["comparison"] == numbers

    caplog.clear()
    incomplete = sweep(world, ec2, hosts=Hosts(world.hosts, fail_scan=True))
    assert incomplete.inputs.reads.hosts_table is False
    assert incomplete.comparison is None
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert summary["comparison"] is None


# test_what_a_completed_run_publishes


def test_what_a_completed_run_publishes(world: Any) -> None:
    """One call: that it completed, the age of the oldest instance not terminated, the class's vCPUs."""
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    launch = world.launch_id()
    scene.row("one", HostState.LAUNCHING, created=now - 400, instance_id=scene.instance(launch, now - 390), launch=launch)
    scene.instance(world.launch_id(), now - 9 * 3600, state="terminated")
    scene.counts(world.student, 1)
    world.open(vcpus=SMALL)
    published = CloudWatch()

    assert sweep(world, ec2, cloudwatch=published).completed is True
    assert published.calls == [
        {
            "Namespace": "rhi/hosts",
            "MetricData": [
                {"MetricName": "RunCompleted", "Value": 1.0, "Unit": "Count"},
                {"MetricName": "OldestInstanceAgeSeconds", "Value": 390.0, "Unit": "Seconds"},
                {"MetricName": "VcpusInUse", "Value": float(SMALL), "Unit": "Count"},
            ],
        }
    ]


@pytest.mark.parametrize("refuse", [False, True], ids=["published", "refused"])
def test_a_publication_that_fails_changes_nothing_of_the_run(
    world: Any, caplog: pytest.LogCaptureFixture, refuse: bool
) -> None:
    """Every act's write lands and the run's answer is the same whether CloudWatch takes the numbers
    or not; a refusal is one fixed line, with the error's class and no text of AWS's."""
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    ec2 = Ec2(world)
    acts = each_act(world, ec2)
    published = CloudWatch(refuse=refuse)

    run = sweep(world, ec2, cloudwatch=published)

    assert effects(world, ec2, acts) == {name: True for name in effects(world, ec2, acts)}
    assert vcpus(world) == acts.small * SMALL - 2 * SMALL
    assert (run.completed, run.failed_acts) == (True, {})
    assert len(published.calls) == 1
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert summary == run.summary()
    failures = [line for line in lines(caplog) if line["event"] == "sweeper_publication"]
    assert failures == ([{"event": "sweeper_publication", "message": sweeper.PUBLICATION_FAILED, "error": "ClientError"}] if refuse else [])
    assert all("text-from-aws" not in record.getMessage() for record in caplog.records)


# test_the_handler


def environment(world: Any, **changes: str | None) -> dict[str, str]:
    environ = {
        "RHI_HOSTS_TABLE": world.hosts.name,
        "RHI_KEYS_TABLE": world.keys.name,
        "RHI_HOST_ISSUER_FUNCTION": world.host_issuer,
        "RHI_HOST_SEATS": json.dumps({"1": GROUPS[1], "2": GROUPS[2]}),
        "RHI_HOSTS_SETTINGS": json.dumps({"launch_grace_minutes": 3, "seat_drain_minutes": 20}),
        "RHI_HOSTS_STACK": STACK_ID,
    }
    for name, value in changes.items():
        if value is None:
            del environ[name]
        else:
            environ[name] = value
    return environ


def test_the_handler(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ec2 = Ec2(world)
    hosts = Hosts(world.hosts)
    connected: list[Environment] = []

    def connector(found: Environment) -> tuple[Clients, Tables]:
        connected.append(found)
        assert found.hosts_stack == STACK_ID
        return clients(world, ec2), Tables(hosts, world.keys)

    seen: list[Inputs] = []
    decide = sweeper.decide
    monkeypatch.setattr(sweeper, "decide", lambda inputs: seen.append(inputs) or decide(inputs))
    Scene(world, ec2).seat(2, SeatState.DRAINING, 77)

    events: list[object] = [{}, "anything", None, {"detail": {"seats": {"9": "sg-99999999"}}, "settings": "{}"}]
    for number, event in enumerate(events, start=1):
        answer = sweeper.handler(event, object(), environment(world), connector=connector, clock=lambda: world.now)
        assert hosts.scans == number
        assert len(seen) == number
        assert answer["completed"] is True

    # The seats and the settings of the environment reach the decision.
    expected = parse_host_settings({"launch_grace_minutes": 3, "seat_drain_minutes": 20})
    assert all(inputs.settings == expected for inputs in seen)
    assert all(dict(inputs.interfaces) == {2: 0} for inputs in seen)
    assert ec2.groups_asked == [[GROUPS[2]]] * len(events)

    # Each variable absent, and settings the module refuses, raise before any read.
    connected.clear()
    for name in environment(world):
        with pytest.raises(ConfigurationError) as raised:
            sweeper.handler({}, None, environment(world, **{name: None}), connector=connector)
        assert raised.value.variable == name
    with pytest.raises(ConfigurationError) as raised:
        sweeper.handler({}, None, environment(world, RHI_HOSTS_STACK="Rhi-Hosts"), connector=connector)
    assert raised.value.variable == "RHI_HOSTS_STACK"
    with pytest.raises(HostSettingsError):
        sweeper.handler({}, None, environment(world, RHI_HOSTS_SETTINGS='{"max_vcpus": 0}'), connector=connector)
    assert connected == []
    assert hosts.scans == len(events)


# test_nothing_identifying_is_logged


def test_nothing_identifying_is_logged(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    now = world.now
    ec2 = Ec2(world)
    scene = Scene(world, ec2)
    launch = world.launch_id()
    ended = scene.row(
        "ended",
        HostState.READY,
        created=now - 3600,
        instance_id=scene.instance(launch, now - 3500),
        launch=launch,
        keyed=True,
        ends_at=now - 60,
    )
    launch = world.launch_id()
    ending = scene.row(
        "ending",
        HostState.ENDING,
        created=now - 3600,
        instance_id=scene.instance(launch, now - 3500),
        launch=launch,
        keyed=True,
    )
    scene.counts(world.student, 2)
    world.open(vcpus=2 * SMALL)
    # The termination and the revocation both fail, with AWS's text in their errors.
    ec2.refuse = {ending.instance_id or ""}
    functions = world.lambda_double(world.clock, fail=True)

    run = sweep(world, ec2, functions=functions)

    assert run.failed_acts == {"revocation": 1, "termination": 1}
    assert run.completed
    found = lines(caplog)
    text = "\n".join(record.getMessage() for record in caplog.records)
    for secret in (ended.key_hash, ending.key_hash, HOST_KEY, world.aws_text):
        assert secret is not None
        assert secret not in text
    failed = [line for line in found if line.get("outcome") == "failed"]
    assert {line["error"] for line in failed} == {"ClientError"}
    (end,) = [line for line in found if line.get("act") == "end"]
    assert end == {
        "event": "sweeper_act",
        "act": "end",
        "outcome": "applied",
        "alias": world.alias,
        "name": "ended",
        "size": "small",
        "instance_id": ended.instance_id,
        "private_address": ended.private_address,
        "at": now,
        "reason": "end",
    }
    (summary,) = [line for line in found if line["event"] == "sweeper_run"]
    summary_text = json.dumps(summary)
    assert world.alias not in summary_text
    assert str(world.student) not in summary_text


# test_a_push_that_fails_changes_nothing_of_the_run


class Writer:
    """A remote writer that keeps each push's body, decoded, or raises at each with `refuse`."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.pushed: list[Any] = []
        self.refuse = refuse

    def push(self, series: Any) -> None:
        if self.refuse:
            raise ConnectionError("text-from-aws")
        self.pushed.append(decode(encode(series)))


@pytest.mark.parametrize("refuse", [False, True], ids=["pushed", "refused"])
def test_a_push_that_fails_changes_nothing_of_the_run(
    world: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, refuse: bool
) -> None:
    """Every act lands and the entry answers the run's summary whether the push lands or not; a
    completed run pushes the cap and its time, and a refusal is one fixed line with the error's class."""
    caplog.set_level(logging.INFO, logger="rhi_hosts.sweeper")
    monkeypatch.setattr(metrics, "SWEEPER_COUNTERS", host_metrics.Counters())
    ec2 = Ec2(world)
    acts = each_act(world, ec2)
    writer = Writer(refuse=refuse)

    def connector(found: Environment) -> tuple[Clients, Tables]:
        return clients(world, ec2), Tables(world.hosts, world.keys)

    answer = sweeper.handler(
        {},
        None,
        {**environment(world), "RHI_HOSTS_SETTINGS": "{}", "RHI_HOST_SEATS": json.dumps({str(n): g for n, g in GROUPS.items()})},
        connector=connector,
        clock=lambda: world.now + 0.25,
        writer=lambda: writer,
    )

    assert effects(world, ec2, acts) == {name: True for name in effects(world, ec2, acts)}
    (summary,) = [line for line in lines(caplog) if line["event"] == "sweeper_run"]
    assert answer == summary and answer["completed"] is True
    failures = [json.loads(r.getMessage()) for r in caplog.records if r.name == host_metrics.LOGGER.name]
    if refuse:
        assert failures == [{"event": "hosts_metrics", "message": host_metrics.PUSH_FAILED, "error": "ConnectionError"}]
        assert all("text-from-aws" not in record.getMessage() for record in caplog.records)
        return
    assert failures == []
    (request,) = writer.pushed
    sent = {
        {label.name: label.value for label in one.labels}["__name__"]: one.samples[-1] for one in request.timeseries
    }
    stamp = world.now * 1000 + 250
    assert (sent[host_metrics.VCPUS_CAP].value, sent[host_metrics.VCPUS_CAP].timestamp) == (HostSettings().max_vcpus, stamp)
    assert sent[host_metrics.LAST_COMPLETED_RUN].value == world.now
