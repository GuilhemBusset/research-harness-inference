"""The instructor's commands on the agent hosts (`rhi_admin.hosts`), through the CLI.

The hosts table is moto's. CloudFormation and Lambda are stubbed: the stub answers for the hosts
stack's resources by logical ID, and for the sweeper's function, its settings and its runs. The
session records every client and resource it is asked for.
"""

from __future__ import annotations

import dataclasses
import datetime
import io
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from moto import mock_aws

from rhi_admin import main
from rhi_admin.hosts import NO_SWEEPER
from rhi_common.host_records import (
    CLASS_KEY,
    PARTITION,
    SORT,
    HostRow,
    HostState,
    Seat,
    SeatState,
    StudentRecord,
    host_row_key,
)

NOW = 1_800_000_000  # 2027-01-15 08:00 UTC
SWEEPER = "deployed-sweeper"
TABLE = "deployed-hosts"
SETTINGS = json.dumps({"max_vcpus": 64})
INSTANCE = "i-1234567890abcdef0"
ADDRESS = "192.0.2.10"
KEY_HASH = "ab" * 32


def row(github_id: int, name: str, alias: str, *, created: int = NOW - 600, ends: int = NOW + 600, **changes: Any) -> HostRow:
    host = HostRow(
        github_id=github_id,
        name=name,
        alias=alias,
        launch_id=f"{github_id:016x}{sum(map(ord, name)):016x}",
        size="small",
        state=HostState.LAUNCHING,
        version=1,
        created_at=created,
        ends_at=ends,
        latest_end=created + 8 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet="subnet-a",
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
        expires_at=NOW + 10**7,
    )
    return dataclasses.replace(host, **changes)


READY = {"state": HostState.READY, "instance_id": INSTANCE, "private_address": ADDRESS, "zone": "zone-a", "key_hash": KEY_HASH, "ssh_host_key": "ssh-ed25519 AAAA"}


class _Session:
    """The caller's session, with CloudFormation and Lambda stubbed, which records what it is asked for."""

    def __init__(self, real: Any, stubbed: dict[str, Any]) -> None:
        self.real, self.stubbed, self.asked = real, stubbed, []

    def client(self, name: str) -> Any:
        self.asked.append(name)
        return self.stubbed.get(name) or self.real.client(name)

    def resource(self, name: str) -> Any:
        self.asked.append(name)
        return self.real.resource(name)


class _Wrapped:
    """The hosts table, with something done before the first `update_item`, or each scan paged."""

    def __init__(self, table: Any, *, before_update: Callable[[], None] | None = None, limit: int | None = None) -> None:
        self.table, self.before_update, self.limit = table, before_update, limit

    def update_item(self, **kwargs: Any) -> Any:
        if self.before_update is not None:
            before, self.before_update = self.before_update, None
            before()
        return self.table.update_item(**kwargs)

    def scan(self, **kwargs: Any) -> Any:
        return self.table.scan(**kwargs, **({} if self.limit is None else {"Limit": self.limit}))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.table, name)


def _detail(logical_id: str, physical_id: str, kind: str) -> dict[str, Any]:
    return {
        "StackResourceDetail": {
            "LogicalResourceId": logical_id,
            "PhysicalResourceId": physical_id,
            "ResourceType": kind,
            "LastUpdatedTimestamp": datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC),
            "ResourceStatus": "CREATE_COMPLETE",
        }
    }


@dataclass
class Deployed:
    """The CLI against the deployed hosts stack: `run` queues what a host command reads of it."""

    admin: main.Admin
    table: Any
    cloudformation: Stubber
    functions: Stubber
    session: _Session

    def run(
        self,
        *argv: str,
        now: int = NOW,
        parked: bool = False,
        invoke: str | None = "ran",
        wrap: Callable[[Any], Any] | None = None,
    ) -> tuple[int, str, str]:
        for logical_id, physical_id, kind in (
            (main.HOSTS_TABLE_LOGICAL_ID, TABLE, "AWS::DynamoDB::Table"),
            (main.SWEEPER_FUNCTION_LOGICAL_ID, SWEEPER, "AWS::Lambda::Function"),
        ):
            expected = {"StackName": main.HOSTS_STACK_NAME, "LogicalResourceId": logical_id}
            if parked and physical_id == SWEEPER:
                # A parked stage's stack holds no sweeper: CloudFormation knows no such resource in it.
                self.cloudformation.add_client_error("describe_stack_resource", "ValidationError", expected_params=expected)
                continue
            self.cloudformation.add_response("describe_stack_resource", _detail(logical_id, physical_id, kind), expected)
        if argv[0] == "ls" and not parked:
            answer = {"FunctionName": SWEEPER, "Environment": {"Variables": {"RHI_HOSTS_SETTINGS": SETTINGS}}}
            self.functions.add_response("get_function_configuration", answer, {"FunctionName": SWEEPER})
        elif invoke is not None and not parked:
            self._queue_invoke(invoke)
        admin = self.admin
        if wrap is not None:
            hosts = self.admin.hosts
            admin = dataclasses.replace(admin, hosts=lambda: dataclasses.replace(hosts(), table=wrap(self.table)))
        out, err = io.StringIO(), io.StringIO()
        status = main.run(["host", *argv], admin, now=now, out=out, err=err)
        self.cloudformation.assert_no_pending_responses()
        self.functions.assert_no_pending_responses()
        return status, out.getvalue(), err.getvalue()

    def _queue_invoke(self, invoke: str) -> None:
        expected = {"FunctionName": SWEEPER, "InvocationType": "RequestResponse", "Payload": b"{}"}
        reasons = {"busy": "ReservedFunctionConcurrentInvocationLimitExceeded", "throttled": "CallerRateLimitExceeded"}
        if invoke in reasons:
            self.functions.add_client_error(
                "invoke", "TooManyRequestsException", http_status_code=429, modeled_fields={"Reason": reasons[invoke]}, expected_params=expected
            )
            return
        # The sweeper answers with its run's summary (`rhi_hosts.sweeper.SweeperRun.summary`).
        summary = {
            "completed": invoke != "incomplete",
            "read_errors": {"hosts_table": "TimeoutError"} if invoke == "incomplete" else {},
            "failed_acts": {"end": 1} if invoke == "act failed" else {},
        }
        payload = json.dumps(summary).encode()
        answer: dict[str, Any] = {"StatusCode": 200, "Payload": StreamingBody(io.BytesIO(payload), len(payload))}
        if invoke == "failed":
            answer["FunctionError"] = "Unhandled"
        self.functions.add_response("invoke", answer, expected)

    def put(self, *records: HostRow | Seat | StudentRecord) -> None:
        for record in records:
            self.table.put_item(Item=record.to_item())

    def items(self) -> list[dict[str, Any]]:
        return sorted(self.table.scan(ConsistentRead=True)["Items"], key=lambda item: (item[PARTITION], item[SORT]))

    def item(self, key: dict[str, str]) -> dict[str, Any] | None:
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item")

    def clear(self) -> None:
        for item in self.items():
            self.table.delete_item(Key={PARTITION: item[PARTITION], SORT: item[SORT]})


@pytest.fixture
def deployed(monkeypatch: pytest.MonkeyPatch) -> Iterator[Deployed]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        real = boto3.session.Session()
        keys = [(PARTITION, "HASH"), (SORT, "RANGE")]
        table = real.resource("dynamodb").create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": name, "AttributeType": "S"} for name, _ in keys],
            KeySchema=[{"AttributeName": name, "KeyType": kind} for name, kind in keys],
        )
        cloudformation, functions = real.client("cloudformation"), real.client("lambda")
        with Stubber(cloudformation) as cloudformation_stub, Stubber(functions) as functions_stub:
            # The access stack's two tables, which `connect` finds before any command runs.
            for logical_id in (main.ROSTER_LOGICAL_ID, main.KEYS_LOGICAL_ID):
                expected = {"StackName": main.STACK_NAME, "LogicalResourceId": logical_id}
                answer = _detail(logical_id, f"deployed-{logical_id}", "AWS::DynamoDB::Table")
                cloudformation_stub.add_response("describe_stack_resource", answer, expected)
            session = _Session(real, {"cloudformation": cloudformation, "lambda": functions})
            admin = main.connect(session)
            yield Deployed(admin, table, cloudformation_stub, functions_stub, session)


def test_ls(deployed: Deployed) -> None:
    deployed.put(
        row(2, "h1", "bob", created=NOW - 600, ends=NOW + 3000, **READY),
        row(1, "h2", "ann", created=NOW - 3600, ends=NOW + 7200),
        row(1, "h1", "ann", created=NOW - 1800, ends=NOW + 1800),
        StudentRecord(github_id=1, hosts={"small": 2}, seat=1, recent_launches=(), expires_at=NOW),
        Seat(number=1, state=SeatState.HELD, holder=1, empty_since=None, expires_at=NOW),
        Seat(number=2, state=SeatState.DRAINING, holder=3, empty_since=None, expires_at=NOW),
        Seat(number=3, state=SeatState.FREE, holder=None, empty_since=None, expires_at=None),
    )
    deployed.table.put_item(Item={**CLASS_KEY, "vcpus_in_use": 6, "launches": "canary", "cutoff": NOW - 7200})

    # Each scan reads two items at most: every page is read.
    status, out, err = deployed.run("ls", wrap=lambda table: _Wrapped(table, limit=2))

    assert (status, err) == (0, "")
    assert out.splitlines() == [
        "alias\tname\tsize\tstate\tage_minutes\tminutes_left",
        "ann\th1\tsmall\tlaunching\t30\t30",
        "ann\th2\tsmall\tlaunching\t60\t120",
        "bob\th1\tsmall\tready\t10\t50",
        "vCPUs in use: 6 of 64",
        "seats: 1 held, 1 draining",
        "launches: canary, cutoff 2027-01-15 06:00 UTC",
    ]
    for private in (INSTANCE, ADDRESS, KEY_HASH):
        assert private not in out

    # An absent class record reads as closed, with no vCPU in use and no cutoff.
    deployed.table.delete_item(Key=CLASS_KEY)
    status, out, _ = deployed.run("ls")
    assert status == 0
    assert out.splitlines()[-3:] == ["vCPUs in use: 0 of 64", "seats: 1 held, 1 draining", "launches: closed"]

    # A host created before the cutoff has ended, whatever its row's end says: no time left.
    deployed.table.put_item(Item={**CLASS_KEY, "vcpus_in_use": 6, "launches": "closed", "cutoff": NOW - 1000})
    _, out, _ = deployed.run("ls")
    assert [line.rsplit("\t", 1)[1] for line in out.splitlines()[1:4]] == ["0", "0", "50"]

    # A host the sweeper is ending has no time left, whatever its row's end says: an early end leaves it.
    deployed.table.delete_item(Key=CLASS_KEY)
    deployed.put(row(3, "h1", "cid", created=NOW - 660, ends=NOW + 2940, state=HostState.ENDING, ending_since=NOW - 60))
    _, out, _ = deployed.run("ls")
    assert out.splitlines()[4] == "cid\th1\tsmall\tending\t11\t0"


def _seed(deployed: Deployed) -> list[dict[str, Any]]:
    deployed.clear()
    deployed.put(
        row(1, "h1", "ann"),
        row(1, "h2", "ann"),
        row(2, "h1", "bob"),
        row(3, "h1", "cid", state=HostState.ENDING, ending_since=NOW - 60),
        row(3, "h2", "cid", ends=NOW - 60),
    )
    return deployed.items()


def _ended(deployed: Deployed, before: list[dict[str, Any]]) -> set[tuple[str, int]]:
    """The rows whose item changed, by alias and name, each checked to have ended at NOW on the next version."""
    changed = set()
    after = {(item[PARTITION], item[SORT]): item for item in deployed.items()}
    for item in before:
        now = after[(item[PARTITION], item[SORT])]
        if now != item:
            assert now == {**item, "ends_at": NOW, "version": item["version"] + 1}
            changed.add((now["alias"], now[SORT]))
    return changed


def test_rm(deployed: Deployed) -> None:
    before = _seed(deployed)
    status, out, _ = deployed.run("rm", "ann")
    assert status == 0 and "The sweeper has run" in out
    assert _ended(deployed, before) == {("ann", "host#h1"), ("ann", "host#h2")}

    before = _seed(deployed)
    assert deployed.run("rm", "ann", "h2")[0] == 0
    assert _ended(deployed, before) == {("ann", "host#h2")}

    # Every row, except the one ending and the one whose end has passed, which are left unwritten.
    before = _seed(deployed)
    assert deployed.run("rm", "--all")[0] == 0
    assert _ended(deployed, before) == {("ann", "host#h1"), ("ann", "host#h2"), ("bob", "host#h1")}

    # Nothing to end: no write, and no run asked for.
    for argv in (["rm", "cid"], ["rm", "nobody"]):
        before = _seed(deployed)
        status, out, _ = deployed.run(*argv, invoke=None)
        assert status == 0 and "nothing written" in out
        assert deployed.items() == before

    # A name the alias does not hold is refused, having written nothing.
    before = _seed(deployed)
    status, _, err = deployed.run("rm", "ann", "h9", invoke=None)
    assert status == 1 and "h9" in err
    assert deployed.items() == before

    # Another writer moves the row's end between the read and the write: written again on its new version.
    before = _seed(deployed)
    key = host_row_key(1, "h1")

    def moved() -> None:
        deployed.table.update_item(Key=key, UpdateExpression="SET ends_at = :end, version = :v", ExpressionAttributeValues={":end": NOW + 900, ":v": 5})

    assert deployed.run("rm", "ann", "h1", wrap=lambda table: _Wrapped(table, before_update=moved))[0] == 0
    stored = deployed.item(key)
    assert stored is not None and (stored["ends_at"], stored["version"]) == (NOW, 6)

    # Another launch, of another alias, takes the row's key between the read and the write: it was
    # not chosen, and is left as it is.
    before = _seed(deployed)
    replacement = row(1, "h1", "bea", launch_id="b" * 32, created=NOW + 1, ends=NOW + 3601)

    def replaced() -> None:
        deployed.table.delete_item(Key=key)
        deployed.put(replacement)

    assert deployed.run("rm", "ann", wrap=lambda table: _Wrapped(table, before_update=replaced))[0] == 0
    assert deployed.item(key) == replacement.to_item()


def _class(deployed: Deployed) -> dict[str, Any]:
    item = deployed.item(CLASS_KEY)
    assert item is not None
    return {name: value for name, value in item.items() if name not in (PARTITION, SORT)}


def test_close_and_open(deployed: Deployed) -> None:
    deployed.table.put_item(Item={**CLASS_KEY, "vcpus_in_use": 6, "launches": "open", "cutoff": NOW - 7200})

    assert deployed.run("close")[0] == 0
    assert _class(deployed) == {"vcpus_in_use": 6, "launches": "closed", "cutoff": NOW - 7200}

    assert deployed.run("close", "--now")[0] == 0
    assert _class(deployed) == {"vcpus_in_use": 6, "launches": "closed", "cutoff": NOW}

    # A clock behind the one that wrote the cutoff writes none.
    deployed.table.update_item(Key=CLASS_KEY, UpdateExpression="SET launches = :open", ExpressionAttributeValues={":open": "open"})
    status, out, _ = deployed.run("close", "--now", now=NOW - 60)
    assert status == 0 and "A later cutoff stays" in out
    assert _class(deployed) == {"vcpus_in_use": 6, "launches": "closed", "cutoff": NOW}

    for argv, launches in ((["open"], "open"), (["open", "--canary"], "canary")):
        assert deployed.run(*argv, now=NOW + 60)[0] == 0
        assert _class(deployed) == {"vcpus_in_use": 6, "launches": launches, "cutoff": NOW}

    # The first open writes the absent record, with no vCPU in use and no cutoff.
    deployed.table.delete_item(Key=CLASS_KEY)
    assert deployed.run("open")[0] == 0
    assert _class(deployed) == {"vcpus_in_use": 0, "launches": "open"}

    # A launch raises the vCPUs in use between the command's read and its write: they stay as it wrote them.
    def launched() -> None:
        deployed.table.update_item(Key=CLASS_KEY, UpdateExpression="SET vcpus_in_use = :v", ExpressionAttributeValues={":v": 14})

    assert deployed.run("close", "--now", wrap=lambda table: _Wrapped(table, before_update=launched))[0] == 0
    assert _class(deployed) == {"vcpus_in_use": 14, "launches": "closed", "cutoff": NOW}


def test_each_write_asks_the_sweeper_for_a_run(deployed: Deployed) -> None:
    deployed.put(row(1, "h1", "ann"))
    # The stub answers one invocation, with the sweeper's name, synchronously and an empty payload:
    # a second one, or another form, fails the command.
    for argv in (["rm", "ann"], ["close"], ["open", "--canary"]):
        status, out, err = deployed.run(*argv)
        assert (status, err) == (0, "")
        assert out.splitlines()[-1] == "The sweeper has run: the change applies now."

    status, out, _ = deployed.run("close", invoke="busy")
    assert status == 0 and "within a minute" in out.splitlines()[-1]

    status, _, err = deployed.run("open", invoke="failed")
    assert status == 1 and "/rhi/hosts/sweeper" in err

    # A run that could not read the hosts table answers, with no function error, that it did not complete.
    status, _, err = deployed.run("close", invoke="incomplete")
    assert status == 1 and "/rhi/hosts/sweeper" in err

    # A run that completed but whose end of a host failed did not apply the change.
    deployed.put(row(2, "h1", "bob"))
    status, _, err = deployed.run("rm", "bob", invoke="act failed")
    assert status == 1 and "/rhi/hosts/sweeper" in err

    status, _, err = deployed.run("close", invoke="throttled")
    assert status == 1 and "throttled" in err


def test_a_parked_stage(deployed: Deployed) -> None:
    deployed.put(row(1, "h1", "ann"), row(2, "h1", "bob"))
    before = deployed.items()

    status, out, err = deployed.run("ls", parked=True)
    assert (status, err) == (0, "")
    assert [line.split("\t")[:2] for line in out.splitlines()[1:3]] == [["ann", "h1"], ["bob", "h1"]]
    assert "no cap" in out

    for argv in (["rm", "ann"], ["rm", "--all"], ["close", "--now"], ["open"]):
        status, _, err = deployed.run(*argv, parked=True)
        assert (status, err) == (1, f"Refused: {NO_SWEEPER}.\n")
    assert deployed.items() == before


def test_nothing_calls_ec2(deployed: Deployed) -> None:
    deployed.put(row(1, "h1", "ann"), row(1, "h2", "ann"), row(2, "h1", "bob"))
    for argv in (["ls"], ["rm", "ann", "h1"], ["rm", "ann"], ["rm", "--all"], ["close"], ["close", "--now"], ["open"], ["open", "--canary"]):
        assert deployed.run(*argv)[0] == 0
    assert "lambda" in deployed.session.asked
    assert "ec2" not in deployed.session.asked
