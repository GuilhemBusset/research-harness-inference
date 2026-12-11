"""A launch's call to EC2 (`rhi_hosts.ec2`), with a double of the EC2 client that records every call
and a hosts table that moto creates, with no AWS credentials and no network."""

from __future__ import annotations

import copy
import datetime
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
from moto import mock_aws

from rhi_common.host_causes import HostCause
from rhi_common.host_records import (
    CLASS_KEY,
    PARTITION,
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
from rhi_common.host_settings import FAMILIES, HostSettings
from rhi_common.hosts import HostRefusal
from rhi_common.tables import HOSTS
from rhi_hosts import ec2
from rhi_hosts.launch import begin

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

COURSE_END = datetime.date(2027, 6, 30)
NOW = 1_800_000_000
# 4242 % 3 == 0: the first attempt is in the first zone; 4243's is in the second.
STUDENT = 4242
ZONES = (("zone-a", "net-a"), ("zone-b", "net-b"), ("zone-c", "net-c"))
SETTINGS = HostSettings()
TEMPLATE = "lt-1234567890abcdef0"
GROUP = "sg-1234567890abcdef0"
INSTANCE = "i-1234567890abcdef0"
ENDPOINT = "https://ec2.us-east-1.example.com"
# Text of EC2's that no refusal may carry.
MARKER = "text-from-ec2"
ABSENT = ("UserData", "ImageId", "KeyName", "SecurityGroupIds", "SecurityGroups")

type Meddle = Callable[[Any, dict[str, str]], object]


@dataclass(frozen=True)
class Call:
    """One call to `run_instances`, the row as the table held it then, and the call's inputs."""

    parameters: dict[str, Any]
    stored: HostRow
    template: str
    group: str
    instance_type: str
    at: float


# Every call every test of this file made, which the last test reads.
CALLS: list[Call] = []


class Clock:
    """The test's clock, which only a pause moves on, `step` seconds at a time."""

    def __init__(self, step: float = 1.0) -> None:
        self.now, self.step = 0.0, step
        self.pauses: list[int] = []

    def __call__(self) -> float:
        return self.now

    def pause(self, repeat: int) -> None:
        self.pauses.append(repeat)
        self.now += self.step


class Recorder:
    """The EC2 client: records each call with the row the table holds when it is made, then plays
    the next answer, after running the writes in between (a `Meddle`) that come before it."""

    def __init__(self, table: Any, row: HostRow, answers: list[Any], clock: Clock, **inputs: str) -> None:
        self.table, self.key, self.answers, self.clock, self.inputs = table, row.key(), answers, clock, inputs
        self.calls: list[Call] = []

    def run_instances(self, **parameters: Any) -> object:
        stored = HostRow.from_item(self.table.get_item(Key=self.key, ConsistentRead=True)["Item"])
        call = Call(copy.deepcopy(parameters), stored, at=self.clock(), **self.inputs)
        CALLS.append(call)
        self.calls.append(call)
        answer = self.answers.pop(0)
        while callable(answer):
            answer(self.table, self.key)
            answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Failing:
    """The hosts table, whose updates that set `placeholder` time out, after landing when `lands`."""

    def __init__(self, table: Any, placeholder: str, *, lands: bool) -> None:
        self.table, self.placeholder, self.lands = table, placeholder, lands

    def __getattr__(self, name: str) -> Any:
        return getattr(self.table, name)

    def update_item(self, **request: Any) -> object:
        if self.placeholder not in request["ExpressionAttributeValues"]:
            return self.table.update_item(**request)
        if self.lands:
            self.table.update_item(**request)
        raise ReadTimeoutError(endpoint_url=ENDPOINT)


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    keys = (HOSTS.partition_key, HOSTS.sort_key)
    with mock_aws():
        made = boto3.resource("dynamodb").create_table(
            TableName=f"{HOSTS.name}-{secrets.token_hex(4)}",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": k.name, "AttributeType": k.type.value} for k in keys if k],
            KeySchema=[
                {"AttributeName": k.name, "KeyType": kind} for k, kind in zip(keys, ("HASH", "RANGE"), strict=True) if k
            ],
        )
        made.put_item(Item=ClassRecord(vcpus_in_use=0, launches=Launches.OPEN, cutoff=None).to_item())
        yield made


def begun(table: Any, github_id: int = STUDENT, size: str = "small") -> HostRow:
    return begin(
        table,
        github_id=github_id,
        alias=f"alias-{github_id % 1000}",
        launch_id=secrets.token_hex(16),
        name=None,
        size=size,
        minutes=None,
        generation=0,
        seats=range(1, 9),
        zones=ZONES,
        settings=SETTINGS,
        course_end=COURSE_END,
        now=NOW,
    ).row


def run(
    table: Any,
    row: HostRow,
    answers: list[Any],
    *,
    clock: Clock | None = None,
    template: str = TEMPLATE,
    group: str = GROUP,
    settings: HostSettings = SETTINGS,
    through: Any = None,
) -> tuple[HostRow | HostCause, Recorder]:
    """`launch` of the row: the row it returned or its refusal's cause, and the double it called."""
    clock = clock or Clock()
    double = Recorder(
        table, row, answers, clock, template=template, group=group, instance_type=settings.instance_type(row.size)
    )
    try:
        result = ec2.launch(
            double,
            through or table,
            row,
            zones=ZONES,
            launch_template_id=template,
            security_group=group,
            settings=settings,
            clock=clock,
            pause=clock.pause,
        )
    except HostRefusal as refusal:
        # A cause and nothing else: no text, and no error of EC2's chained to it.
        assert refusal.args == (refusal.cause,)
        assert refusal.__cause__ is None and refusal.__context__ is None
        assert MARKER not in str(refusal)
        return refusal.cause, double
    assert not double.answers
    return result, double


def answered(instance_id: str = INSTANCE, address: str = "10.0.1.5", zone: str = "zone-b") -> dict[str, Any]:
    """EC2's answer of an instance, with more than the three things that are kept."""
    placement = {"AvailabilityZone": zone, "Tenancy": "default"}
    return {
        "Instances": [
            {
                "InstanceId": instance_id,
                "PrivateIpAddress": address,
                "Placement": placement,
                "ImageId": "ami-1234567890abcdef0",
                "State": {"Name": "pending"},
                "StateReason": {"Message": MARKER},
            }
        ],
        "OwnerId": "123456789012",
    }


def refused(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": MARKER}}, "RunInstances")


def bump_version(table: Any, key: dict[str, str]) -> None:
    """A student's change of end in between: the version raised."""
    table.update_item(
        Key=key,
        UpdateExpression="SET #v = #v + :one",
        ExpressionAttributeNames={"#v": "version"},
        ExpressionAttributeValues={":one": 1},
    )


def delete_row(table: Any, key: dict[str, str]) -> None:
    table.delete_item(Key=key)


def items(table: Any) -> list[dict[str, Any]]:
    return sorted(table.scan(ConsistentRead=True)["Items"], key=lambda item: (item[PARTITION], item[SORT]))


def stored(table: Any, row: HostRow) -> HostRow | None:
    item = table.get_item(Key=row.key(), ConsistentRead=True).get("Item")
    return None if item is None else HostRow.from_item(item)


def assert_taken_back(table: Any, row: HostRow) -> None:
    """The row deleted, the count and the vCPUs given back, the seat still the student's."""
    assert stored(table, row) is None
    record = StudentRecord.from_item(table.get_item(Key=student_key(row.github_id), ConsistentRead=True)["Item"])
    assert record.count(row.size) == 0
    assert table.get_item(Key=dict(CLASS_KEY), ConsistentRead=True)["Item"]["vcpus_in_use"] == 0
    seat = Seat.from_item(table.get_item(Key=seat_key(row.seat), ConsistentRead=True)["Item"])
    assert (seat.state, seat.holder) == (SeatState.HELD, row.github_id)


@pytest.mark.parametrize(("github_id", "order"), [(STUDENT, (0, 1, 2)), (STUDENT + 1, (1, 2, 0))])
def test_no_capacity_tries_each_zone_once(table: Any, github_id: int, order: tuple[int, ...]) -> None:
    row = begun(table, github_id)
    answers = [refused("InsufficientInstanceCapacity"), refused("Unsupported"), refused("InsufficientInstanceCapacity")]

    result, double = run(table, row, answers)

    assert result is HostCause.CAPACITY_UNAVAILABLE
    assert [call.parameters["ClientToken"] for call in double.calls] == [f"{row.launch_id}-{n}" for n in (1, 2, 3)]
    subnets = [ZONES[place][1] for place in order]
    # Each attempt was on the row, ordinal and subnet, when its call was made.
    assert [(call.stored.attempt, call.stored.attempt_subnet) for call in double.calls] == list(zip((1, 2, 3), subnets))
    assert [call.parameters["NetworkInterfaces"][0]["SubnetId"] for call in double.calls] == subnets
    assert_taken_back(table, row)


@pytest.mark.parametrize("code", ["VcpuLimitExceeded", "InstanceLimitExceeded"])
def test_quota_ends_at_once(table: Any, code: str) -> None:
    row = begun(table)

    result, double = run(table, row, [refused(code)])

    assert result is HostCause.CAPACITY_UNAVAILABLE
    assert len(double.calls) == 1
    assert_taken_back(table, row)


def test_a_take_back_that_gives_nothing_back_is_busy(table: Any) -> None:
    row = begun(table)

    result, _ = run(table, row, [bump_version, refused("VcpuLimitExceeded")])

    assert result is HostCause.BUSY
    left = stored(table, row)
    assert left is not None and left.version == row.version + 1
    assert table.get_item(Key=dict(CLASS_KEY), ConsistentRead=True)["Item"]["vcpus_in_use"] == 2


def test_throttled_for_twenty_seconds(table: Any) -> None:
    row = begun(table)
    result, double = run(table, row, [refused("RequestLimitExceeded"), answered()])
    assert isinstance(result, HostRow) and result.instance_id == INSTANCE
    assert double.calls[0].parameters == double.calls[1].parameters

    other = begun(table, STUDENT + 3)
    clock = Clock()
    result, double = run(table, other, [refused("RequestLimitExceeded")] * 21, clock=clock)

    assert result is HostCause.BUSY
    # Repeated identically, one token, until 20 seconds after the first throttled answer and not after.
    assert all(call.parameters == double.calls[0].parameters for call in double.calls)
    assert double.calls[0].parameters["ClientToken"] == f"{other.launch_id}-1"
    assert [call.at for call in double.calls] == [float(second) for second in range(20)]
    assert clock.pauses == list(range(1, 21))
    assert stored(table, other) is None
    record = StudentRecord.from_item(table.get_item(Key=student_key(other.github_id), ConsistentRead=True)["Item"])
    assert record.count("small") == 0
    # The first launch's host keeps its vCPUs; the throttled one gave its own back.
    assert table.get_item(Key=dict(CLASS_KEY), ConsistentRead=True)["Item"]["vcpus_in_use"] == 2

    # A pause that ends past the deadline starts no further call, whatever EC2 would answer.
    late = begun(table, STUDENT + 4)
    result, double = run(table, late, [refused("RequestLimitExceeded")] * 27 + [answered()], clock=Clock(0.75))
    assert result is HostCause.BUSY
    assert len(double.calls) == 27 and max(call.at for call in double.calls) < 20
    assert stored(table, late) is None


@pytest.mark.parametrize(
    "unknown",
    [
        ReadTimeoutError(endpoint_url=ENDPOINT),
        EndpointConnectionError(endpoint_url=ENDPOINT),
        refused("InternalError"),
        refused("InvalidParameterValue"),
        {"Instances": []},
        {"Instances": [{"InstanceId": INSTANCE, "Placement": {"AvailabilityZone": "zone-a"}}]},
    ],
    ids=["timeout", "connection", "service-error", "unlisted-code", "no-instance", "no-address"],
)
def test_an_unknown_answer_stays_charged(table: Any, unknown: object) -> None:
    row = begun(table)
    before = items(table)

    result, first = run(table, row, [unknown])

    assert result is HostCause.BUSY
    assert items(table) == before
    again, second = run(table, row, [answered()])
    assert [call.parameters for call in second.calls] == [first.calls[0].parameters]
    assert isinstance(again, HostRow) and again.instance_id == INSTANCE


def test_the_instance_is_written_once(table: Any) -> None:
    row = begun(table)
    result, _ = run(table, row, [answered(address="10.0.1.7", zone="zone-a")])

    assert isinstance(result, HostRow)
    assert (result.instance_id, result.private_address, result.zone) == (INSTANCE, "10.0.1.7", "zone-a")
    assert result.version == row.version + 1
    assert stored(table, result) == result
    # Only the three are kept of EC2's answer.
    item = table.get_item(Key=row.key(), ConsistentRead=True)["Item"]
    assert set(item) == set(row.to_item()) | {"instance_id", "private_address", "zone"}

    again, double = run(table, result, [])
    assert again == result
    assert double.calls == []

    other = begun(table, STUDENT + 3)

    def gives_instance(table: Any, key: dict[str, str]) -> None:
        table.update_item(
            Key=key,
            UpdateExpression="SET instance_id = :i, private_address = :a, #z = :z",
            ExpressionAttributeNames={"#z": "zone"},
            ExpressionAttributeValues={":i": "i-0abcdef1234567890", ":a": "10.0.2.9", ":z": "zone-c"},
        )

    as_it_stands, _ = run(table, other, [gives_instance, answered()])
    assert as_it_stands == stored(table, other)
    assert isinstance(as_it_stands, HostRow) and as_it_stands.instance_id == "i-0abcdef1234567890"


def test_a_change_of_end_in_between_keeps_the_instance(table: Any) -> None:
    row = begun(table)

    result, _ = run(table, row, [bump_version, answered()])

    assert isinstance(result, HostRow) and result.instance_id == INSTANCE
    assert result.version == row.version + 2


def test_a_gone_row_takes_no_instance(table: Any) -> None:
    row = begun(table)

    result, _ = run(table, row, [delete_row, answered()])

    assert result is HostCause.BUSY


def test_an_instance_write_that_times_out_reads_the_row_again(table: Any) -> None:
    row = begun(table)

    result, _ = run(table, row, [answered()], through=Failing(table, ":instance", lands=True))

    assert isinstance(result, HostRow)
    assert result == stored(table, row)
    assert result.instance_id == INSTANCE


def test_an_instance_write_that_times_out_unwritten_raises(table: Any) -> None:
    """A row read again that names no instance leaves the outcome unknown: the error is raised."""
    row = begun(table)

    with pytest.raises(ReadTimeoutError):
        run(table, row, [answered()], through=Failing(table, ":instance", lands=False))
    assert stored(table, row) == row


def test_a_change_of_end_in_between_does_not_stop_the_next_attempt(table: Any) -> None:
    row = begun(table)

    result, double = run(table, row, [bump_version, refused("InsufficientInstanceCapacity"), answered()])

    assert [call.stored.attempt for call in double.calls] == [1, 2]
    assert double.calls[1].stored.version == row.version + 2
    assert isinstance(result, HostRow) and result.instance_id == INSTANCE and result.attempt == 2


def test_no_call_before_its_attempt_lands(table: Any) -> None:
    row = begun(table)
    before = items(table)

    result, double = run(
        table, row, [refused("InsufficientInstanceCapacity")], through=Failing(table, ":attempt", lands=False)
    )

    assert result is HostCause.BUSY
    assert len(double.calls) == 1
    assert items(table) == before


def test_a_row_being_ended_is_not_launched(table: Any) -> None:
    row = begun(table)
    table.update_item(
        Key=row.key(),
        UpdateExpression="SET #s = :ending, ending_since = :now",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":ending": HostState.ENDING.value, ":now": NOW},
    )
    ending = stored(table, row)
    assert ending is not None

    result, double = run(table, ending, [])

    assert result is HostCause.BUSY
    assert double.calls == []


def test_every_call_is_the_template_launch(table: Any) -> None:
    """Last in the file: every call of every test before it, and calls of its own of two templates,
    sizes, families, groups and seats, are the template's launch with the attempt's subnet and
    nothing else."""
    run(table, begun(table, STUDENT), [refused("InsufficientInstanceCapacity"), answered()])
    row = begun(table, STUDENT + 1, size="medium")
    settings = HostSettings(family=FAMILIES[1])
    answers = [refused("Unsupported"), answered()]
    run(table, row, answers, template="lt-0abcdef1234567890", group="sg-0abcdef1234567890", settings=settings)

    assert row.seat == 2
    assert {call.instance_type for call in CALLS} >= {settings.instance_type("medium"), SETTINGS.instance_type("small")}
    assert {(call.template, call.group) for call in CALLS} == {
        (TEMPLATE, GROUP),
        ("lt-0abcdef1234567890", "sg-0abcdef1234567890"),
    }
    assert {call.stored.attempt for call in CALLS} >= {1, 2}
    for call in CALLS:
        launch_id, attempt = call.stored.launch_id, call.stored.attempt
        assert call.parameters == {
            "LaunchTemplate": {"LaunchTemplateId": call.template, "Version": "$Latest"},
            "InstanceType": call.instance_type,
            "MinCount": 1,
            "MaxCount": 1,
            "ClientToken": f"{launch_id}-{attempt}",
            "NetworkInterfaces": [
                {
                    "DeviceIndex": 0,
                    "SubnetId": call.stored.attempt_subnet,
                    "Groups": [call.group],
                    "AssociatePublicIpAddress": False,
                }
            ],
            "TagSpecifications": [
                {
                    "ResourceType": "instance",
                    "Tags": [
                        {"Key": "rhi-host", "Value": launch_id},
                        {"Key": "rhi-seat", "Value": str(call.stored.seat)},
                    ],
                }
            ],
        }
        assert not set(ABSENT) & set(call.parameters)
