"""The deployment hold (scripts/pipeline/deploy_hold.py): it passes once no session is active on
a pool of the stage, at once when that is already so, when the items are missing, or when the pools
stack or its table does not exist yet; until then, it reads them again every 60 seconds. It reads
the pools' sessions and no other item of the pool-state table. On a deployment that parks, it also
reads the hosts table whole, and holds while a host row is in it; on any other, it reads nothing of
the hosts table.

Stand-ins answer in the place of CloudFormation and DynamoDB, and a clock the test controls stands
for time: its `sleep` moves it forward.
"""

from __future__ import annotations

import io
import sys
from typing import Any

import pytest
from botocore.exceptions import ClientError

import deploy_hold
from rhi_common.host_records import CLASS_KEY, host_row_key, seat_key, student_key
from rhi_common.records import SESSION_RECORD, Session
from rhi_common.sessions import stopped

STACK = "Rhi-Pools"
LOGICAL_ID = "TablesPoolState68A872F7"
TABLE = "Rhi-Pools-TablesPoolState68A872F7-EXAMPLE"
POOLS = ["coursework", "mock"]
HOSTS_STACK = "Rhi-Hosts"
HOSTS_LOGICAL_ID = "TablesHosts0A1B2C3D"
HOSTS_TABLE = "Rhi-Hosts-TablesHosts0A1B2C3D-EXAMPLE"
ENVIRON = {
    deploy_hold.STACK_VARIABLE: STACK,
    deploy_hold.LOGICAL_ID_VARIABLE: LOGICAL_ID,
    deploy_hold.POOLS_VARIABLE: ",".join(POOLS),
    deploy_hold.SESSION_MAX_HOURS_VARIABLE: "12",
    deploy_hold.PARKING_VARIABLE: "false",
    deploy_hold.HOSTS_STACK_VARIABLE: HOSTS_STACK,
    deploy_hold.HOSTS_LOGICAL_ID_VARIABLE: HOSTS_LOGICAL_ID,
}
PARKING = {deploy_hold.PARKING_VARIABLE: "true"}
HOUR = 3600
# A student, and the name and alias of their host: no line the job prints may hold one.
GITHUB_ID = 4242
HOST_NAME = "quiet-otter"
ALIAS = "student-alias"
HOST_ROW = host_row_key(GITHUB_ID, HOST_NAME) | {"alias": ALIAS, "state": "ready"}


def error(code: str, message: str = "") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "Read")


def session(pool: str, starts_at: int, ends_at: int) -> dict[str, Any]:
    """The item of a session of the pool, written at the time 0."""
    booked = Session(pool=pool, instances=1, starts_at=starts_at, ends_at=ends_at, set_by="admin", set_at=0)
    return booked.to_item()


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class CloudFormation:
    """Names each table by its logical ID in its stack, or fails with `failure`, the hosts stack's
    lookup alone with `hosts_failure`. `asked` lists the stacks it was asked about."""

    def __init__(
        self,
        failure: ClientError | None = None,
        detail: dict[str, Any] | None = None,
        *,
        hosts_failure: ClientError | None = None,
    ) -> None:
        self.failure = failure
        self.hosts_failure = hosts_failure
        self.detail = {"PhysicalResourceId": TABLE} if detail is None else detail
        self.asked: list[str] = []

    @property
    def reads(self) -> int:
        return len(self.asked)

    def describe_stack_resource(self, *, StackName: str, LogicalResourceId: str) -> dict[str, Any]:
        self.asked.append(StackName)
        if StackName == HOSTS_STACK:
            assert LogicalResourceId == HOSTS_LOGICAL_ID
            if self.hosts_failure is not None:
                raise self.hosts_failure
            return {"StackResourceDetail": {"PhysicalResourceId": HOSTS_TABLE}}
        if self.failure is not None:
            raise self.failure
        assert (StackName, LogicalResourceId) == (STACK, LOGICAL_ID)
        return {"StackResourceDetail": self.detail}


class HostsTable:
    """The hosts table, its items in `pages`, one scan's answer each, or `failures` on the pages of
    those numbers, from 0. It answers only a consistent scan. `scans` counts the scans begun."""

    def __init__(self, *pages: list[dict[str, Any]], failures: dict[int, ClientError] | None = None) -> None:
        self.pages = list(pages) or [[]]
        self.failures = failures or {}
        self.scans = 0

    def scan(self, *, ConsistentRead: bool, ExclusiveStartKey: dict[str, str] | None = None) -> dict[str, Any]:
        assert ConsistentRead
        if ExclusiveStartKey is None:
            self.scans += 1
            page = 0
        else:
            (page,) = [
                n + 1 for n, items in enumerate(self.pages[:-1]) if items and ExclusiveStartKey == key(items[-1])
            ]
        if page in self.failures:
            raise self.failures[page]
        answer: dict[str, Any] = {"Items": self.pages[page]}
        if page + 1 < len(self.pages):
            answer["LastEvaluatedKey"] = key(self.pages[page][-1])
        return answer


def key(item: dict[str, Any]) -> dict[str, str]:
    return {name: item[name] for name in ("partition", "entry")}


class DynamoDB:
    """The pool-state table: the item under each pool's session key, for the pools of `sessions`,
    or `failure` on every read. It refuses a read of any other key, the switch an earlier release
    left in the table among them. `asked` lists the pools whose session was read. `hosts` is the
    hosts table."""

    def __init__(
        self,
        *,
        failure: ClientError | None = None,
        sessions: dict[str, dict[str, Any]] | None = None,
        hosts: HostsTable | None = None,
    ) -> None:
        self.failure = failure
        self.sessions = sessions or {}
        self.hosts = HostsTable() if hosts is None else hosts
        self.asked: list[str] = []

    def Table(self, name: str) -> DynamoDB | HostsTable:
        if name == HOSTS_TABLE:
            return self.hosts
        assert name == TABLE
        return self

    def get_item(self, *, Key: dict[str, str], ConsistentRead: bool) -> dict[str, Any]:
        assert ConsistentRead
        assert Key == {"pool": Key["pool"], "record": SESSION_RECORD}
        assert Key["pool"] in POOLS
        self.asked.append(Key["pool"])
        if self.failure is not None:
            raise self.failure
        item = self.sessions.get(Key["pool"])
        return {} if item is None else {"Item": item}


def run(cloudformation: CloudFormation, dynamodb: DynamoDB, clock: Clock, **environ: str) -> int:
    return deploy_hold.main(
        ENVIRON | environ, cloudformation=cloudformation, dynamodb=dynamodb, sleep=clock.sleep, clock=clock.time
    )


def test_passes_at_once_when_no_pool_has_a_session() -> None:
    dynamodb, clock = DynamoDB(), Clock()
    assert run(CloudFormation(), dynamodb, clock) == 0
    # No pool has a session item, and every pool was asked for one. The stand-in refuses any other read.
    assert (dynamodb.asked, clock.now) == (POOLS, 0)


@pytest.mark.parametrize(
    "message", ["Stack with id Rhi-Pools does not exist", "Resource TablesPoolState68A872F7 does not exist for stack"]
)
def test_passes_at_once_when_the_stack_or_its_table_does_not_exist(message: str) -> None:
    cloudformation, dynamodb, clock = CloudFormation(error("ValidationError", message)), DynamoDB(), Clock()
    assert run(cloudformation, dynamodb, clock) == 0
    assert (cloudformation.reads, dynamodb.asked, clock.now) == (1, [], 0)


def test_passes_at_once_when_the_table_was_never_created() -> None:
    cloudformation = CloudFormation(detail={"LogicalResourceId": LOGICAL_ID, "ResourceStatus": "CREATE_FAILED"})
    dynamodb, clock = DynamoDB(), Clock()
    assert run(cloudformation, dynamodb, clock) == 0
    assert (cloudformation.reads, dynamodb.asked, clock.now) == (1, [], 0)


def test_passes_at_once_when_the_table_is_not_there() -> None:
    dynamodb, clock = DynamoDB(failure=error("ResourceNotFoundException")), Clock()
    assert run(CloudFormation(), dynamodb, clock) == 0
    assert (dynamodb.asked, clock.now) == (POOLS[:1], 0)


@pytest.mark.parametrize(
    ("cloudformation", "dynamodb"),
    [
        pytest.param(CloudFormation(error("ValidationError", "1 validation error detected")), DynamoDB(), id="lookup"),
        pytest.param(CloudFormation(error("AccessDenied")), DynamoDB(), id="lookup refused"),
        pytest.param(CloudFormation(), DynamoDB(failure=error("AccessDeniedException")), id="read refused"),
    ],
)
def test_a_read_that_fails_otherwise_holds_the_deployment(cloudformation: CloudFormation, dynamodb: DynamoDB) -> None:
    assert run(cloudformation, dynamodb, Clock()) == 1


def test_waits_while_one_pool_s_session_is_active_and_passes_once_it_has_ended() -> None:
    # One pool's session ends at 150 s, and the other's is booked for later.
    sessions = {"mock": session("mock", 0, 150), "coursework": session("coursework", HOUR, 2 * HOUR)}
    dynamodb, clock = DynamoDB(sessions=sessions), Clock()
    assert run(CloudFormation(), dynamodb, clock) == 0
    # Read at 0, 60 and 120 s, when it is active, and at 180 s, when it has ended.
    assert (clock.now, dynamodb.asked) == (180, POOLS * 4)


def test_passes_once_the_session_is_stopped() -> None:
    booked = session("mock", 0, 2 * HOUR)
    dynamodb, clock = DynamoDB(sessions={"mock": booked}), Clock()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if clock.now == 120:
            now = int(clock.now)
            end = stopped(Session.from_item(booked), set_by="admin", now=now, session_max_hours=12)
            assert end is not None
            dynamodb.sessions["mock"] = end.to_item()

    assert (
        deploy_hold.main(ENVIRON, cloudformation=CloudFormation(), dynamodb=dynamodb, sleep=sleep, clock=clock.time)
        == 0
    )
    assert clock.now == 120


def test_a_session_holds_no_longer_than_the_longest_session() -> None:
    # Its record ends in a day: it is read as ending two hours after it was written.
    dynamodb, clock = DynamoDB(sessions={"mock": session("mock", 0, 24 * HOUR)}), Clock()
    assert run(CloudFormation(), dynamodb, clock, **{deploy_hold.SESSION_MAX_HOURS_VARIABLE: "2"}) == 0
    assert clock.now == 2 * HOUR


@pytest.mark.parametrize(
    "item",
    [
        pytest.param({"pool": "mock", "record": "mode", "mode": "enabled"}, id="another record"),
        pytest.param(session("mock", 0, 150) | {"ends_at": "later"}, id="an end that is not a time"),
    ],
)
def test_an_item_that_is_not_a_session_holds_the_deployment(item: dict[str, Any]) -> None:
    clock = Clock()
    assert run(CloudFormation(), DynamoDB(sessions={"mock": item}), clock) == 1
    assert clock.now == 0


def test_a_stage_with_no_pool_passes_at_once_and_asks_aws_nothing() -> None:
    # A lookup would fail the job: with no pool there is no session to read, so none is made.
    cloudformation, dynamodb, clock = CloudFormation(error("AccessDenied")), DynamoDB(), Clock()
    assert run(cloudformation, dynamodb, clock, **{deploy_hold.POOLS_VARIABLE: ""}) == 0
    assert (cloudformation.reads, dynamodb.asked, clock.now) == (0, [], 0)


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        pytest.param(deploy_hold.POOLS_VARIABLE, None, id="no pools named"),
        pytest.param(deploy_hold.POOLS_VARIABLE, "coursework,,mock", id="a pool with no name"),
        pytest.param(deploy_hold.POOLS_VARIABLE, "coursework, mock", id="a pool's name with a space"),
        pytest.param(deploy_hold.POOLS_VARIABLE, "Mock", id="a pool's name the configuration refuses"),
        pytest.param(deploy_hold.SESSION_MAX_HOURS_VARIABLE, None, id="no hours"),
        pytest.param(deploy_hold.SESSION_MAX_HOURS_VARIABLE, "0", id="zero hours"),
        pytest.param(deploy_hold.SESSION_MAX_HOURS_VARIABLE, "twelve", id="hours that are no number"),
        pytest.param(deploy_hold.PARKING_VARIABLE, None, id="not told whether it parks"),
        pytest.param(deploy_hold.PARKING_VARIABLE, "yes", id="parking that is neither true nor false"),
        pytest.param(deploy_hold.PARKING_VARIABLE, "True", id="parking in another case"),
        pytest.param(deploy_hold.HOSTS_STACK_VARIABLE, None, id="no hosts stack"),
        pytest.param(deploy_hold.HOSTS_STACK_VARIABLE, " ", id="a hosts stack of a space"),
        pytest.param(deploy_hold.HOSTS_STACK_VARIABLE, "Rhi Hosts", id="a hosts stack no stack is named"),
        pytest.param(deploy_hold.HOSTS_LOGICAL_ID_VARIABLE, None, id="no hosts table"),
        pytest.param(deploy_hold.HOSTS_LOGICAL_ID_VARIABLE, "", id="an empty hosts table"),
        pytest.param(deploy_hold.HOSTS_LOGICAL_ID_VARIABLE, "Tables/Hosts", id="a hosts table no logical ID is"),
        pytest.param(deploy_hold.STACK_VARIABLE, "\t", id="a pools stack of a tab"),
    ],
)
@pytest.mark.parametrize("parking", ["false", "true"])
def test_without_a_variable_or_with_a_malformed_one_the_job_fails_before_it_reads(
    variable: str, value: str | None, parking: str
) -> None:
    environ = ENVIRON | {deploy_hold.PARKING_VARIABLE: parking}
    environ = {name: text for name, text in environ.items() if name != variable} | (
        {} if value is None else {variable: value}
    )
    hosts = HostsTable([HOST_ROW])
    cloudformation, dynamodb = CloudFormation(), DynamoDB(hosts=hosts)
    assert deploy_hold.main(environ, cloudformation=cloudformation, dynamodb=dynamodb, sleep=Clock().sleep) == 1
    assert (cloudformation.reads, dynamodb.asked, hosts.scans) == (0, [], 0)


def test_parking_a_host_row_holds_the_deployment_until_it_is_gone(capsys: pytest.CaptureFixture[str]) -> None:
    hosts, clock = HostsTable([HOST_ROW]), Clock()
    dynamodb = DynamoDB(hosts=hosts)

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if clock.now == 2 * deploy_hold.INTERVAL:
            hosts.pages = [[]]

    assert (
        deploy_hold.main(
            ENVIRON | PARKING, cloudformation=CloudFormation(), dynamodb=dynamodb, sleep=sleep, clock=clock.time
        )
        == 0
    )
    # Read at 0 and 60 s, when the row is there, and at 120 s, when it is gone, the sessions with it.
    assert (clock.now, hosts.scans, dynamodb.asked) == (120, 3, POOLS * 3)
    printed = capsys.readouterr()
    assert "1 host row" in printed.out
    for text in (str(GITHUB_ID), HOST_NAME, ALIAS):
        assert text not in printed.out + printed.err


def test_parking_each_read_s_lines_reach_the_log_before_the_job_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    # The build's output is a pipe: what the job prints must be written through before it sleeps,
    # so that a parking deployment shows why it waits while it waits.
    log = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(log, encoding="utf-8"))
    hosts, clock = HostsTable([HOST_ROW]), Clock()
    seen: list[str] = []

    def sleep(seconds: float) -> None:
        seen.append(log.getvalue().decode("utf-8"))
        clock.sleep(seconds)
        hosts.pages = [[]]

    assert (
        deploy_hold.main(
            ENVIRON | PARKING,
            cloudformation=CloudFormation(),
            dynamodb=DynamoDB(hosts=hosts),
            sleep=sleep,
            clock=clock.time,
        )
        == 0
    )
    assert len(seen) == 1
    assert "1 host row" in seen[0]
    assert "the parking deployment waits" in seen[0]


def test_parking_every_read_of_the_hosts_table_prints_its_count_none_included(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The session holds until 90 s, and the hosts table holds no host row.
    dynamodb, clock = DynamoDB(sessions={"mock": session("mock", 0, 90)}, hosts=HostsTable([])), Clock()
    assert run(CloudFormation(), dynamodb, clock, **PARKING) == 0
    assert capsys.readouterr().out.count("the hosts table holds 0 host rows") == 3


def test_parking_a_host_row_on_a_later_page_holds_the_deployment() -> None:
    hosts, clock = HostsTable([student_key(GITHUB_ID)], [seat_key(1), HOST_ROW]), Clock()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        hosts.pages = [[student_key(GITHUB_ID)], [seat_key(1)]]

    dynamodb = DynamoDB(hosts=hosts)
    assert (
        deploy_hold.main(
            ENVIRON | PARKING, cloudformation=CloudFormation(), dynamodb=dynamodb, sleep=sleep, clock=clock.time
        )
        == 0
    )
    assert (clock.now, hosts.scans) == (60, 2)


def test_parking_a_seat_a_student_record_and_the_class_record_hold_nothing() -> None:
    hosts, clock = (
        HostsTable([seat_key(1), seat_key(2) | {"state": "held"}], [student_key(GITHUB_ID), CLASS_KEY]),
        Clock(),
    )
    assert run(CloudFormation(), DynamoDB(hosts=hosts), clock, **PARKING) == 0
    assert (clock.now, hosts.scans) == (0, 1)


@pytest.mark.parametrize(
    ("cloudformation", "hosts"),
    [
        pytest.param(
            CloudFormation(hosts_failure=error("ValidationError", "Stack with id Rhi-Hosts does not exist")),
            HostsTable([HOST_ROW]),
            id="no stack",
        ),
        pytest.param(CloudFormation(), HostsTable(failures={0: error("ResourceNotFoundException")}), id="no table"),
    ],
)
def test_parking_a_missing_hosts_stack_or_table_holds_nothing(
    cloudformation: CloudFormation, hosts: HostsTable
) -> None:
    clock = Clock()
    assert run(cloudformation, DynamoDB(hosts=hosts), clock, **PARKING) == 0
    assert clock.now == 0


@pytest.mark.parametrize(
    "hosts",
    [
        pytest.param(HostsTable([HOST_ROW], failures={0: error("AccessDeniedException")}), id="the first page"),
        pytest.param(
            HostsTable([seat_key(1)], [CLASS_KEY], failures={1: error("ProvisionedThroughputExceededException")}),
            id="a later page",
        ),
        # Once the scan has begun, even a table said not to be there is a read that failed.
        pytest.param(
            HostsTable([HOST_ROW], [CLASS_KEY], failures={1: error("ResourceNotFoundException")}),
            id="a later page not found",
        ),
        pytest.param(HostsTable([{"partition": "student#1", "entry": "note"}]), id="an item of no kind"),
    ],
)
def test_parking_a_page_that_fails_fails_the_job(hosts: HostsTable) -> None:
    clock = Clock()
    assert run(CloudFormation(), DynamoDB(hosts=hosts), clock, **PARKING) == 1
    assert clock.now == 0


@pytest.mark.parametrize("pools", [",".join(POOLS), ""], ids=["pools", "no pool"])
def test_not_parking_the_job_asks_nothing_of_the_hosts_table(pools: str) -> None:
    hosts, cloudformation, clock = HostsTable([HOST_ROW]), CloudFormation(), Clock()
    assert run(cloudformation, DynamoDB(hosts=hosts), clock, **{deploy_hold.POOLS_VARIABLE: pools}) == 0
    assert (HOSTS_STACK not in cloudformation.asked, hosts.scans, clock.now) == (True, 0, 0)


def test_parking_a_stage_with_no_pool_still_reads_the_hosts_table() -> None:
    hosts, clock = HostsTable([HOST_ROW]), Clock()
    dynamodb, cloudformation = DynamoDB(hosts=hosts), CloudFormation()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        hosts.pages = [[CLASS_KEY]]

    environ = ENVIRON | PARKING | {deploy_hold.POOLS_VARIABLE: ""}
    assert (
        deploy_hold.main(environ, cloudformation=cloudformation, dynamodb=dynamodb, sleep=sleep, clock=clock.time) == 0
    )
    # The sessions are skipped, and the pools stack is not looked up.
    assert (clock.now, hosts.scans, dynamodb.asked, cloudformation.asked) == (60, 2, [], [HOSTS_STACK])


def test_parking_with_no_pools_stack_still_reads_the_hosts_table() -> None:
    hosts, clock = HostsTable([HOST_ROW]), Clock()
    cloudformation = CloudFormation(error("ValidationError", "Stack with id Rhi-Pools does not exist"))
    dynamodb = DynamoDB(hosts=hosts)

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        hosts.pages = [[]]

    assert (
        deploy_hold.main(
            ENVIRON | PARKING, cloudformation=cloudformation, dynamodb=dynamodb, sleep=sleep, clock=clock.time
        )
        == 0
    )
    assert (clock.now, hosts.scans, dynamodb.asked) == (60, 2, [])
