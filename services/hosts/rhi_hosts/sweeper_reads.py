"""The sweeper's reads: what one run reads into the decision's inputs (agent hosts, section 5.1,
the sweeper's inputs table).

`read` takes the EC2 client, the hosts and keys tables (boto3's table resources) and every seat's
security group by the seat's number, as the run reads them from the seats' variable. It returns
`rhi_hosts.decide.Inputs` less the settings and the time, which the run adds (`SweeperReads.inputs`).

| Input | Read |
| --- | --- |
| The rows, the students' records, the seats and the class record | The hosts table: a scan of every page, with consistent reads |
| The instances that carry the tag `rhi-host`, with their state and launch time | `DescribeInstances` filtered on the tag's key, every page, in every state |
| The network interfaces in the group of a draining seat | `DescribeNetworkInterfaces` filtered on the groups of the seats the hosts table shows draining, every page |
| For each hash a `ready` or `ending` row names, the key's record | The keys table, by the hashes, with consistent reads |
| For each student with a row, the revocation generation | The keys table, under `generation_key`, with consistent reads, read by `generation_of`: an absent item is 0 |

**Complete or not.** A read that failed, or that did not return every page, is incomplete, and what
it did return is still given to the decision, which withholds whatever rests on an absence from it.
An item the read cannot take as its record makes the read incomplete too: it is not an absence,
and the rest of the read is still taken. Each EC2 call asks for pages of `EC2_PAGE` (`MaxResults`)
and follows `NextToken`; the scan follows a non-empty `LastEvaluatedKey`.
The class record is `None` when the scan is incomplete and found none; a complete scan that found
none reads it as `closed` (`class_record_from_item`). A call is retried only as the AWS SDK retries
it. The key records and the generations are one `BatchGetItem` read, in requests of at most
`BATCH_KEYS` keys: a key DynamoDB leaves unprocessed is asked for again, and one still unprocessed
after `KEY_READS` requests is left unknown (absent from `keys` or `generations`) and makes the keys
read incomplete, as does an error. A draining seat with no group in the seats' variable is left
unknown in `interfaces`.

Any error a read raises, of the SDK or of a response it cannot parse, ends that read alone and
makes it incomplete. Nothing read is logged here, and an error is kept as its class, by read in
`errors`. The
sweeper reads no Systems Manager and no roster.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from rhi_common.host_records import (
    ClassRecord,
    HostRow,
    HostState,
    ItemKind,
    Seat,
    SeatState,
    StudentRecord,
    class_record_from_item,
    item_kind,
)
from rhi_common.host_settings import HostSettings
from rhi_common.records import RecordError
from rhi_common.students import StudentKey, generation_key, generation_of
from rhi_common.tables import KEYS
from rhi_hosts.decide import Inputs, Instance, InstanceState, Reads
from rhi_hosts.ec2 import HOST_TAG

# How many requests the run makes for a key: the first, and one more for each time DynamoDB leaves
# it unprocessed.
KEY_READS = 3
# How many keys one BatchGetItem request may name.
BATCH_KEYS = 100
# How many results one page of an EC2 describe call asks for: its API's most.
EC2_PAGE = 1000

# The names of the four reads, in `errors`.
HOSTS_TABLE = "hosts_table"
INSTANCES = "instances"
NETWORK_INTERFACES = "network_interfaces"
KEYS_TABLE = "keys_table"

_HASH = KEYS.partition_key.name


@dataclass(frozen=True)
class SweeperReads:
    """What one run read: the decision's inputs less the settings and the time, and the class of the
    first error of each read that had one, by the read's name."""

    rows: tuple[HostRow, ...]
    students: tuple[StudentRecord, ...]
    seats: tuple[Seat, ...]
    class_record: ClassRecord | None
    instances: tuple[Instance, ...]
    interfaces: Mapping[int, int]
    keys: Mapping[str, StudentKey | None]
    generations: Mapping[int, int]
    reads: Reads
    errors: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def inputs(self, settings: HostSettings, now: int) -> Inputs:
        """The decision's inputs, with the settings and the time the run adds."""
        return Inputs(
            rows=self.rows,
            students=self.students,
            seats=self.seats,
            class_record=self.class_record,
            instances=self.instances,
            interfaces=self.interfaces,
            keys=self.keys,
            generations=self.generations,
            settings=settings,
            now=now,
            reads=self.reads,
        )


@dataclass
class _Table:
    rows: list[HostRow] = field(default_factory=list)
    students: list[StudentRecord] = field(default_factory=list)
    seats: list[Seat] = field(default_factory=list)
    class_record: ClassRecord | None = None


def _scan(hosts: Any) -> Iterator[dict[str, Any]]:
    scan: dict[str, Any] = {"ConsistentRead": True}
    while True:
        answer = hosts.scan(**scan)
        yield from answer.get("Items") or []
        if not answer.get("LastEvaluatedKey"):
            return
        scan["ExclusiveStartKey"] = answer["LastEvaluatedKey"]


def _hosts_table(hosts: Any, found: _Table) -> str | None:
    """Every item into `found`; the class of the first error of an item that is not its record."""
    unreadable: str | None = None
    for item in _scan(hosts):
        try:
            kind = item_kind(item)
            if kind is ItemKind.HOST_ROW:
                found.rows.append(HostRow.from_item(item))
            elif kind is ItemKind.STUDENT:
                found.students.append(StudentRecord.from_item(item))
            elif kind is ItemKind.SEAT:
                found.seats.append(Seat.from_item(item))
            else:
                found.class_record = ClassRecord.from_item(item)
        except RecordError as error:
            unreadable = unreadable or type(error).__name__
    return unreadable


def _ec2_pages(call: Any, key: str, **parameters: object) -> Iterator[dict[str, Any]]:
    parameters = {**parameters, "MaxResults": EC2_PAGE}
    while True:
        answer = call(**parameters)
        yield from answer.get(key) or []
        token = answer.get("NextToken")
        if not token:
            return
        parameters = {**parameters, "NextToken": token}


def _instance(instance: Mapping[str, Any]) -> Instance:
    tags = {tag.get("Key"): tag.get("Value") for tag in instance.get("Tags") or []}
    try:
        state = InstanceState(instance["State"]["Name"])
        return Instance(
            instance_id=instance["InstanceId"],
            launch_id=tags[HOST_TAG],
            state=state,
            launched_at=int(instance["LaunchTime"].timestamp()),
            private_address=instance.get("PrivateIpAddress") or None,
            zone=instance["Placement"]["AvailabilityZone"],
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise RecordError("EC2 listed an instance the sweeper cannot read") from None


def _instances(ec2: Any, found: list[Instance]) -> str | None:
    """Every instance into `found`; the class of the first error of one the sweeper cannot read."""
    unreadable: str | None = None
    pages = _ec2_pages(ec2.describe_instances, "Reservations", Filters=[{"Name": "tag-key", "Values": [HOST_TAG]}])
    for reservation in pages:
        for instance in reservation.get("Instances") or []:
            try:
                found.append(_instance(instance))
            except RecordError as error:
                unreadable = unreadable or type(error).__name__
    return unreadable


def _interfaces(ec2: Any, groups: Mapping[str, int], found: dict[int, int]) -> None:
    filters = [{"Name": "group-id", "Values": sorted(groups)}]
    for interface in _ec2_pages(ec2.describe_network_interfaces, "NetworkInterfaces", Filters=filters):
        for seat in {groups[g["GroupId"]] for g in interface.get("Groups") or [] if g.get("GroupId") in groups}:
            found[seat] += 1


def _keys(keys: Any, wanted: list[dict[str, str]], found: dict[str, dict[str, Any] | None]) -> bool:
    """Every key's item, or `None` for none, in `found`; whether every key was answered."""
    client = keys.meta.client
    for _ in range(KEY_READS):
        unprocessed: list[dict[str, str]] = []
        for start in range(0, len(wanted), BATCH_KEYS):
            batch = wanted[start : start + BATCH_KEYS]
            request = {keys.name: {"Keys": batch, "ConsistentRead": True}}
            answer = client.batch_get_item(RequestItems=request)
            items = {item[_HASH]: item for item in answer.get("Responses", {}).get(keys.name, [])}
            left = answer.get("UnprocessedKeys", {}).get(keys.name, {}).get("Keys", [])
            left_hashes = {key[_HASH] for key in left}
            for key in batch:
                if key[_HASH] not in left_hashes:
                    found[key[_HASH]] = items.get(key[_HASH])
            unprocessed.extend(left)
        wanted = unprocessed
        if not wanted:
            return True
    return False


def read(ec2: Any, hosts: Any, keys: Any, seat_groups: Mapping[int, str]) -> SweeperReads:
    """The sweeper's five inputs, each of the four reads marked complete or not."""
    errors: dict[str, str] = {}

    def attempt(name: str, call: Any, *arguments: object) -> bool:
        """Whether the read was complete: no AWS error, every key answered, and no unreadable item."""
        try:
            answered = call(*arguments)
        except Exception as error:  # noqa: BLE001 - any error ends the read alone: the SDK's, or a response it cannot parse
            errors[name] = type(error).__name__
            return False
        if isinstance(answered, str):
            errors[name] = answered
            return False
        return answered is not False

    table = _Table()
    hosts_complete = attempt(HOSTS_TABLE, _hosts_table, hosts, table)
    if hosts_complete and table.class_record is None:
        table.class_record = class_record_from_item(None)

    instances: list[Instance] = []
    instances_complete = attempt(INSTANCES, _instances, ec2, instances)

    draining = {seat.number for seat in table.seats if seat.state is SeatState.DRAINING}
    groups = {seat_groups[number]: number for number in draining if number in seat_groups}
    interfaces = dict.fromkeys(groups.values(), 0)
    interfaces_complete = not groups or attempt(NETWORK_INTERFACES, _interfaces, ec2, groups, interfaces)

    hashes = sorted(
        {row.key_hash for row in table.rows if row.state in (HostState.READY, HostState.ENDING) and row.key_hash}
    )
    students = sorted({row.github_id for row in table.rows})
    generation_hashes = {generation_key(github_id)[_HASH]: github_id for github_id in students}
    wanted = [{_HASH: key_hash} for key_hash in hashes] + [{_HASH: key} for key in generation_hashes]
    items: dict[str, dict[str, Any] | None] = {}
    keys_complete = not wanted or attempt(KEYS_TABLE, _keys, keys, wanted, items)
    key_records: dict[str, StudentKey | None] = {}
    for key_hash in hashes:
        if key_hash in items:
            item = items[key_hash]
            try:
                key_records[key_hash] = None if item is None else StudentKey.from_item(item)
            except RecordError as error:
                errors.setdefault(KEYS_TABLE, type(error).__name__)
                keys_complete = False
    generations: dict[int, int] = {}
    for key, github_id in generation_hashes.items():
        if key in items:
            try:
                generations[github_id] = generation_of(items[key])
            except RecordError as error:
                errors.setdefault(KEYS_TABLE, type(error).__name__)
                keys_complete = False

    return SweeperReads(
        rows=tuple(table.rows),
        students=tuple(table.students),
        seats=tuple(table.seats),
        class_record=table.class_record,
        instances=tuple(instances),
        interfaces=MappingProxyType(interfaces),
        keys=MappingProxyType(key_records),
        generations=MappingProxyType(generations),
        reads=Reads(
            hosts_table=hosts_complete,
            instances=instances_complete,
            network_interfaces=interfaces_complete,
            keys_table=keys_complete,
        ),
        errors=MappingProxyType(errors),
    )
