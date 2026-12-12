"""The verification script (scripts/pipeline/verify.py): with no listener or no canary key it runs
no test, exits 0 and leaves its reason; with a key it runs the smoke tests, on the mock pool all but
those of the coursework pool's run, a failed test is a non-zero exit and leaves its ID, and
what the tests print reaches the log without the key. After a failed run it leaves the last
lifecycle stage each instance of the tested pools reached, and nothing else of a heartbeat's row.
When the decision on the coursework pool left that pool, the smoke tests run again on it, with the
tests of that run only. The hosts test runs in the mock pool's run in its session alone, and a run
in which it was skipped without a reason of its list fails.

Before it books the mock pool, when that pool has no session, the script runs the one test of a
pool nobody has booked, alone, and leaves it out of every other run, whatever the environment it
was started in marks; on a mock pool that already has a session it does not run it, books nothing,
also when that session ends a moment later, says so and exits 1: the verification is not complete.

Around each other run the script books the run's pool, waits until the gateway's status reads it ready
or the wait is over, and stops the session it booked, also when the tests fail; a pool that already
has a session is neither booked nor stopped. On a pool the decision left, a wait that ends with the
pool not ready and no instance's heartbeat row written since the booking runs no test: the script
stops its session, leaves `no-capacity` and exits with the result of its other runs; with such a
row, also one that expired before the wait ended, or when the table's answers cannot tell, the
tests run and their failure is the script's. A read of the table that failed is neither a launch
nor the lack of one.

A stand-in for the Secrets Manager client replaces AWS, and moto holds the heartbeats table and
the pool-state table in process: no account, no credentials, no network. A clock the test controls
stands for time: its `sleep` moves it forward. The tests that pytest really collects and runs do
so in a process of their own, as the script starts one, and reach no stack.
"""

from __future__ import annotations

import json
import os
import runpy
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

import verify
from rhi_common.records import EXPIRY_SECONDS, SESSION_RECORD, InstanceHeartbeat, Session
from rhi_common.tables import HEARTBEATS, POOL_STATE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

REPO = Path(__file__).resolve().parents[2]
SMOKE_TEST_IDS: tuple[str, ...] = runpy.run_path(str(REPO / "tests/smoke/ids.py"))["SMOKE_TEST_IDS"]
ENDPOINT = "smoke.example.com"


class Secrets:
    """A Secrets Manager client as far as the script uses one: the canary's secret holds `held`,
    does not exist when `held` is None, or cannot be read, with the error code `refused`."""

    def __init__(self, held: str | None, *, refused: str | None = None) -> None:
        self.held, self.refused, self.asked = held, refused, []

    def get_secret_value(self, **request: Any) -> dict[str, Any]:
        self.asked.append(request)
        code = self.refused or ("ResourceNotFoundException" if self.held is None else None)
        if code is not None:
            raise ClientError({"Error": {"Code": code, "Message": "refused"}}, "GetSecretValue")
        return {"Name": request["SecretId"], "SecretString": self.held}


class Run:
    """In place of the run of the smoke tests: records the environment it was given."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.environments: list[Mapping[str, str]] = []

    def __call__(self, environ: Mapping[str, str]) -> int:
        self.environments.append(environ)
        return self.exit_code


def a_key() -> str:
    """A key drawn now: none is written in the repository."""
    from rhi_common.keys import generate_key

    return generate_key()


REGION = "us-east-1"
POOLS_STACK = "Rhi-Pools"
POOL_STATE_LOGICAL_ID = "TablesPoolState68A872F7"
POOL_STATE_TABLE = "Rhi-Pools-TablesPoolState68A872F7-EXAMPLE"
NOW = 1_800_000_000
# What the step gives for the session on the mock pool: a wait of 45 minutes, a session of 12 hours at most.
BOOKING = {
    verify.POOLS_STACK_VARIABLE: POOLS_STACK,
    verify.POOL_STATE_LOGICAL_ID_VARIABLE: POOL_STATE_LOGICAL_ID,
    verify.CHECK_WAIT_MINUTES_VARIABLE: "45",
    verify.SESSION_MAX_HOURS_VARIABLE: "12",
}


def create_table(name: str, schema: Any) -> None:
    """A table of that name, in moto, with the key schema of `schema`, a table of `rhi_common.tables`."""
    keys = [(schema.partition_key, "HASH"), (schema.sort_key, "RANGE")]
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=name,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": key.name, "AttributeType": key.type.value} for key, _ in keys if key is not None
        ],
        KeySchema=[{"AttributeName": key.name, "KeyType": kind} for key, kind in keys if key is not None],
    )


@pytest.fixture(autouse=True)
def pool_state() -> Iterator[Any]:
    """The stage's pool-state table, in moto, with no item: every test of the script has one."""
    with mock_aws():
        create_table(POOL_STATE_TABLE, POOL_STATE)
        yield boto3.resource("dynamodb", region_name=REGION).Table(POOL_STATE_TABLE)


class Stacks:
    """A CloudFormation client as far as the script uses one: it names the pool-state table by its
    logical ID in the pools stack."""

    def describe_stack_resource(self, **request: str) -> dict[str, Any]:
        assert request == {"StackName": POOLS_STACK, "LogicalResourceId": POOL_STATE_LOGICAL_ID}
        return {"StackResourceDetail": {"PhysicalResourceId": POOL_STATE_TABLE}}


class Clock:
    def __init__(self) -> None:
        self.now = float(NOW)

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def verification(
    environ: Mapping[str, str],
    clock: Clock | None = None,
    *,
    unbooked: Callable[[Mapping[str, str]], int] | None = None,
    **given: Any,
) -> int:
    """`verify.main` in `environ` and the booking's variables, with moto's pool-state table behind
    the stand-in for CloudFormation, a status that reads every pool ready unless one is given,
    and a clock that only its `sleep` moves.

    The run the script makes on the mock pool before it books it goes to `unbooked`, which passes
    at once unless one is given, and every other run to `run`: a test of what the script does
    around a pool's session counts the runs made in a session, and no other."""
    clock = clock or Clock()
    if "run" in given:
        in_a_session, before = given["run"], unbooked or (lambda environ: 0)
        given["run"] = lambda environ: (before if environ.get(verify.UNBOOKED_VARIABLE) else in_a_session)(environ)
    stand_ins: dict[str, Any] = {
        "status": lambda pool, within: "ready",
        "cloudformation": Stacks(),
        "resource": boto3.resource("dynamodb", region_name=REGION),
        "sleep": clock.sleep,
        "clock": clock.time,
    }
    return verify.main({**BOOKING, **environ}, **{**stand_ins, **given})


@pytest.mark.parametrize("held", [None, "", " \n"], ids=["no secret", "an empty secret", "a blank secret"])
def test_with_no_canary_key_no_test_runs_and_the_reason_is_canary_missing(tmp_path: Path, held: str | None) -> None:
    reason, run, secrets = tmp_path / "build" / "not-run", Run(), Secrets(held)
    environ = {verify.ENDPOINT_VARIABLE: ENDPOINT, verify.REASON_FILE_VARIABLE: str(reason)}

    assert verify.main(environ, client=secrets, run=run) == 0

    assert run.environments == []
    assert reason.read_text(encoding="utf-8") == "canary-missing\n"
    assert secrets.asked == [{"SecretId": "rhi/canary-key"}]


@pytest.mark.parametrize(
    ("endpoint", "held"), [("none", "a-key"), (ENDPOINT, None)], ids=["no listener", "no canary key"]
)
def test_when_no_test_runs_the_mock_pool_is_not_booked(
    tmp_path: Path, pool_state: Any, endpoint: str, held: str | None
) -> None:
    environ = {verify.ENDPOINT_VARIABLE: endpoint, verify.REASON_FILE_VARIABLE: str(tmp_path / "not-run")}
    assert verification(environ, client=Secrets(held), run=Run()) == 0
    assert pool_state.scan()["Items"] == []


def test_with_no_listener_no_test_runs_and_the_reason_is_listener_off(tmp_path: Path) -> None:
    reason, run, secrets = tmp_path / "not-run", Run(), Secrets(a_key())
    environ = {verify.ENDPOINT_VARIABLE: "none", verify.REASON_FILE_VARIABLE: str(reason)}

    assert verify.main(environ, client=secrets, run=run) == 0

    assert run.environments == []
    assert reason.read_text(encoding="utf-8") == "listener-off\n"
    # There is nothing to call: the key is not even read.
    assert secrets.asked == []


def test_a_secret_that_cannot_be_read_is_not_a_missing_canary(tmp_path: Path) -> None:
    reason, run = tmp_path / "not-run", Run()
    environ = {verify.ENDPOINT_VARIABLE: ENDPOINT, verify.REASON_FILE_VARIABLE: str(reason)}

    with pytest.raises(ClientError):
        verify.main(environ, client=Secrets(a_key(), refused="AccessDeniedException"), run=run)

    assert run.environments == [] and not reason.exists()


def test_no_endpoint_given_is_an_error(tmp_path: Path) -> None:
    run = Run()
    assert verify.main({verify.REASON_FILE_VARIABLE: str(tmp_path / "not-run")}, client=Secrets(a_key()), run=run) != 0
    assert run.environments == []


@pytest.mark.parametrize("exit_code", [0, 1, 5], ids=["every test passed", "a test failed", "no test was collected"])
def test_with_a_key_the_tests_run_with_it_and_their_exit_is_the_script_s(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], exit_code: int
) -> None:
    key, reason, run = a_key(), tmp_path / "not-run", Run(exit_code)
    environ = {
        verify.ENDPOINT_VARIABLE: ENDPOINT,
        verify.REASON_FILE_VARIABLE: str(reason),
        verify.RELEASE_PARAMETERS_VARIABLE: "mock=/rhi/pools/mock/release,other-1=/rhi/pools/other-1/release",
        "RHI_SMOKE_WORKSPACE_URL": "https://workspace.example.com/",
    }

    assert verification(environ, client=Secrets(f"{key}\n"), run=run) == exit_code

    (given,) = run.environments
    # What the smoke tests read: the endpoint and the workspace as given, the key, and the pools'
    # parameters as JSON.
    assert given[verify.ENDPOINT_VARIABLE] == ENDPOINT
    assert given["RHI_SMOKE_WORKSPACE_URL"] == "https://workspace.example.com/"
    assert given["RHI_SMOKE_KEY"] == key
    assert json.loads(given["RHI_SMOKE_RELEASE_PARAMETERS"]) == {
        "mock": "/rhi/pools/mock/release",
        "other-1": "/rhi/pools/other-1/release",
    }
    assert not reason.exists()
    assert key not in "".join(capsys.readouterr())


def coursework_pass(tmp_path: Path, left: str | None, exits: list[int]) -> tuple[int, list[Mapping[str, str]]]:
    """The script's exit after runs of the tests that end in `exits`, one after the other, once the
    decision left `left` as the pools to verify on, None for no file, and the environments the runs
    were given."""
    named, given = tmp_path / "gpu-pools", []
    if left is not None:
        named.write_text(left, encoding="utf-8")

    def run(environ: Mapping[str, str]) -> int:
        given.append(environ)
        return exits[len(given) - 1]

    environ = {
        verify.ENDPOINT_VARIABLE: ENDPOINT,
        verify.RELEASE_PARAMETERS_VARIABLE: "mock=/rhi/pools/mock/release,coursework=/rhi/pools/coursework/release",
        verify.GPU_POOLS_FILE_VARIABLE: str(named),
    }
    return verification(environ, client=Secrets(a_key()), run=run), given


def test_the_pools_the_decision_left_are_run_on_after_the_mock_pool(tmp_path: Path) -> None:
    exit_code, given = coursework_pass(tmp_path, "coursework\n", [0, 0])
    assert exit_code == 0
    # The mock pool's run names no pool; the coursework pool's names it, with the same key and pools.
    assert [environ.get(verify.POOL_VARIABLE) for environ in given] == [None, "coursework"]
    assert given[0][verify.KEY_VARIABLE] == given[1][verify.KEY_VARIABLE]
    # Every run is made, and the exit is the first failed one's.
    assert coursework_pass(tmp_path, "coursework\n", [0, 3])[0] == 3
    exit_code, given = coursework_pass(tmp_path, "coursework\n", [2, 0])
    assert exit_code == 2 and len(given) == 2


def test_no_pool_left_by_the_decision_is_the_mock_pool_s_run_alone(tmp_path: Path) -> None:
    exit_code, given = coursework_pass(tmp_path, "", [0])
    assert exit_code == 0 and [environ.get(verify.POOL_VARIABLE) for environ in given] == [None]


def test_a_decision_that_left_no_file_runs_no_test(tmp_path: Path) -> None:
    assert coursework_pass(tmp_path, None, []) == (1, [])


def test_no_pool_is_no_release_parameter() -> None:
    assert verify.release_parameters("none") == {}


def session_of(pool_state: Any, pool: str = "mock") -> Session | None:
    """The session of a pool, the mock pool unless one is named, as the table holds it, None for no item."""
    item = pool_state.get_item(Key={"pool": pool, "record": SESSION_RECORD}, ConsistentRead=True).get("Item")
    return None if item is None else Session.from_item(item)


class Booked:
    """In place of the run of the smoke tests: keeps the mock pool's session as the table holds it
    while the tests run, and when they started; the tests take five minutes and end in `exit_code`."""

    def __init__(self, pool_state: Any, clock: Clock, exit_code: int = 0) -> None:
        self.pool_state, self.clock, self.exit_code = pool_state, clock, exit_code
        self.sessions: list[Session | None] = []
        self.started_at: list[float] = []

    def __call__(self, environ: Mapping[str, str]) -> int:
        self.sessions.append(session_of(self.pool_state))
        self.started_at.append(self.clock.now)
        self.clock.sleep(300)
        return self.exit_code


ENVIRON = {verify.ENDPOINT_VARIABLE: ENDPOINT}


@pytest.mark.parametrize("exit_code", [0, 1], ids=["the tests pass", "a test fails"])
def test_the_mock_pool_is_booked_before_the_tests_and_stopped_after_them(pool_state: Any, exit_code: int) -> None:
    clock = Clock()
    run = Booked(pool_state, clock, exit_code)

    assert verification(ENVIRON, clock, client=Secrets(a_key()), run=run) == exit_code

    # While the tests ran: one instance, under the step's name, for twice the wait, 90 minutes.
    booked = Session(pool="mock", instances=1, starts_at=NOW, ends_at=NOW + 5400, set_by="pipeline/verify", set_at=NOW)
    assert run.sessions == [booked]
    # After them, whatever their result: the same session, ended when the tests did.
    ended = NOW + 300
    assert session_of(pool_state) == Session(
        pool="mock", instances=1, starts_at=NOW, ends_at=ended, set_by="pipeline/verify", set_at=ended
    )


def test_each_pool_is_booked_for_its_own_run_and_its_session_stopped_also_when_the_run_breaks(
    tmp_path: Path, pool_state: Any
) -> None:
    named = tmp_path / "gpu-pools"
    named.write_text("coursework\n", encoding="utf-8")
    environ = {**ENVIRON, verify.GPU_POOLS_FILE_VARIABLE: str(named)}
    clock = Clock()
    held: list[tuple[Session | None, Session | None]] = []

    def run(environ: Mapping[str, str]) -> int:
        # The tests take five minutes, in the sessions the table holds then.
        held.append((session_of(pool_state), session_of(pool_state, "coursework")))
        clock.sleep(300)
        return 0

    assert verification(environ, clock, client=Secrets(a_key()), run=run) == 0

    # The mock pool's run is in that pool's session alone. The coursework pool's comes after that
    # session's end, in a session booked as the mock pool's was: one instance, for twice the wait.
    (on_mock, not_yet), (stopped, on_coursework) = held
    assert on_mock is not None and on_mock.ends_at == NOW + 5400 and not_yet is None
    assert stopped is not None and stopped.ends_at == NOW + 300
    assert on_coursework == Session(
        pool="coursework",
        instances=1,
        starts_at=NOW + 300,
        ends_at=NOW + 300 + 5400,
        set_by="pipeline/verify",
        set_at=NOW + 300,
    )
    # And that session is stopped in its turn, when its tests end.
    ended = session_of(pool_state, "coursework")
    assert ended is not None and ended.starts_at == NOW + 300 and ended.ends_at == NOW + 600

    for at, breaks_on in ((NOW + 3600, None), (NOW + 7200, "coursework")):

        def broken(environ: Mapping[str, str], breaks_on: str | None = breaks_on) -> int:
            if environ.get(verify.POOL_VARIABLE) == breaks_on:
                raise RuntimeError("the run of the tests broke")
            return 0

        later = Clock()
        later.now = at
        with pytest.raises(RuntimeError):
            verification(environ, later, client=Secrets(a_key()), run=broken)
        left = session_of(pool_state, breaks_on or "mock")
        assert left is not None and left.starts_at == left.ends_at == at


def never_read(pool: str, within: float) -> str:
    raise AssertionError("the status is not waited for on a pool the step did not book")


def never_run(environ: Mapping[str, str]) -> int:
    raise AssertionError("a pool that has a session is not tested as one nobody has booked")


@pytest.mark.parametrize(
    ("starts_in", "ends_in"), [(600, 4200), (-600, 600)], ids=["a session booked", "a session active"]
)
def test_a_mock_pool_that_already_has_a_session_is_neither_booked_nor_stopped_and_the_verification_does_not_pass(
    pool_state: Any, capsys: pytest.CaptureFixture[str], starts_in: int, ends_in: int
) -> None:
    theirs = Session(
        pool="mock", instances=2, starts_at=NOW + starts_in, ends_at=NOW + ends_in, set_by="admin", set_at=NOW - 900
    )
    pool_state.put_item(Item=theirs.to_item())
    clock = Clock()
    run = Booked(pool_state, clock)

    stand_ins = {"client": Secrets(a_key()), "run": run, "status": never_read, "unbooked": never_run}
    # Every test that ran passed, and the one of a pool nobody has booked could not be made.
    assert verification(ENVIRON, clock, **stand_ins) == 1

    # The tests ran at once, on the session that was there, which is as it was after them.
    assert run.sessions == [theirs] and run.started_at == [NOW]
    assert session_of(pool_state) == theirs
    # The script's own line says what is missing.
    assert "the verification is not complete" in capsys.readouterr().err


class Ticking(Clock):
    """A clock each reading of which comes a second after the one before it."""

    def time(self) -> float:
        self.now += 1
        return self.now - 1


def test_a_mock_pool_whose_session_ends_once_it_was_read_is_not_booked_without_the_test_of_the_unbooked_pool(
    pool_state: Any,
) -> None:
    # Active at the script's first reading of the clock, and over at any later one.
    theirs = Session(pool="mock", instances=1, starts_at=NOW - 600, ends_at=NOW + 1, set_by="admin", set_at=NOW - 900)
    pool_state.put_item(Item=theirs.to_item())
    clock = Ticking()
    stand_ins = {"client": Secrets(a_key()), "run": Run(), "status": never_read, "unbooked": never_run}

    # The reading that found the session decided: nothing is booked over it, and the verification
    # that lacks the test does not pass.
    assert verification(ENVIRON, clock, **stand_ins) == 1
    assert session_of(pool_state) == theirs


def test_a_pool_of_the_decision_s_file_that_already_has_a_session_is_tested_as_it_is(
    tmp_path: Path, pool_state: Any
) -> None:
    named = tmp_path / "gpu-pools"
    named.write_text("coursework\n", encoding="utf-8")
    theirs = Session(
        pool="coursework", instances=2, starts_at=NOW - 600, ends_at=NOW + 7200, set_by="admin", set_at=NOW - 900
    )
    pool_state.put_item(Item=theirs.to_item())
    run = Run()

    environ = {**ENVIRON, verify.GPU_POOLS_FILE_VARIABLE: str(named)}
    assert verification(environ, client=Secrets(a_key()), run=run) == 0

    # Its tests ran, on the session that was there: only the mock pool is tested unbooked.
    assert [given.get(verify.POOL_VARIABLE) for given in run.environments] == [None, "coursework"]
    assert session_of(pool_state, "coursework") == theirs


@pytest.mark.parametrize(
    "inherited", [{}, {verify.UNBOOKED_VARIABLE: verify.UNBOOKED_RUN}], ids=["no mark given", "the mark inherited"]
)
def test_the_test_of_an_unbooked_pool_runs_once_before_the_mock_pool_is_booked(
    tmp_path: Path, pool_state: Any, inherited: dict[str, str]
) -> None:
    named = tmp_path / "gpu-pools"
    named.write_text("coursework\n", encoding="utf-8")
    # The mark of that run is the script's to give: one the step's environment carries marks no run.
    environ = {**ENVIRON, **inherited, verify.GPU_POOLS_FILE_VARIABLE: str(named)}
    runs: list[tuple[str | None, str | None, bool]] = []

    def run(given: Mapping[str, str]) -> int:
        # Which run it is, the pool it names, and whether the table holds a session of its pool then.
        booked = session_of(pool_state, given.get(verify.POOL_VARIABLE) or "mock") is not None
        runs.append((given.get(verify.UNBOOKED_VARIABLE), given.get(verify.POOL_VARIABLE), booked))
        return 0

    assert verification(environ, client=Secrets(a_key()), run=run, unbooked=run) == 0

    # First, and once: on the mock pool, which names no pool, while the table holds no session of it.
    # Then the mock pool's run in the session the script booked, and the coursework pool's in its own.
    assert runs == [(verify.UNBOOKED_RUN, None, False), (None, None, True), (None, "coursework", True)]


@pytest.mark.parametrize(("before", "after", "exit_code"), [(5, 0, 5), (5, 3, 5), (0, 3, 3)])
def test_the_run_on_the_unbooked_pool_counts_like_any_other(
    pool_state: Any, before: int, after: int, exit_code: int
) -> None:
    clock = Clock()
    run = Booked(pool_state, clock, after)

    result = verification(ENVIRON, clock, client=Secrets(a_key()), run=run, unbooked=lambda environ: before)

    # Its failure is the script's exit, the first failed run's, and the mock pool is booked, tested
    # and stopped all the same.
    assert result == exit_code
    assert len(run.sessions) == 1 and run.sessions[0] is not None
    left = session_of(pool_state)
    assert left is not None and left.ends_at == NOW + 300


def test_a_session_someone_else_booked_meanwhile_is_not_stopped(pool_state: Any) -> None:
    clock = Clock()
    theirs = Session(pool="mock", instances=2, starts_at=NOW + 60, ends_at=NOW + 7200, set_by="admin", set_at=NOW + 60)

    def run(environ: Mapping[str, str]) -> int:
        # During the tests, an admin stops the step's session and books the pool.
        pool_state.put_item(Item=theirs.to_item())
        return 0

    assert verification(ENVIRON, clock, client=Secrets(a_key()), run=run) == 0
    assert session_of(pool_state) == theirs


def states(*read: str | None) -> Callable[[str, float], str | None]:
    """A status that reads each of `read` in turn, then the last of them for good."""
    left = list(read)
    return lambda pool, within: left.pop(0) if len(left) > 1 else left[0]


@pytest.mark.parametrize(
    ("status", "waited"),
    [
        (states("ready"), 0),
        (states("cold", "warming", None, "ready"), 3 * verify.POLL_SECONDS),
        (states("warming"), 45 * 60),
        (states(None), 45 * 60),
    ],
    ids=["ready at once", "ready at the fourth reading", "never ready", "no reading"],
)
def test_the_tests_start_once_the_status_reads_ready_or_the_wait_is_over(
    pool_state: Any, status: Callable[[str, float], str | None], waited: float
) -> None:
    clock = Clock()
    run = Booked(pool_state, clock)

    assert verification(ENVIRON, clock, client=Secrets(a_key()), run=run, status=status) == 0

    # At the first reading that says ready, or 45 minutes after the booking and no later: in the
    # session, which lasts as long again.
    assert run.started_at == [NOW + waited]
    (during,) = run.sessions
    assert during is not None and during.ends_at == NOW + 90 * 60
    stopped = session_of(pool_state)
    assert stopped is not None and stopped.ends_at == NOW + waited + 300


@pytest.mark.parametrize("takes", [5, 8], ids=["a reading would start then", "a reading is under way then"])
def test_no_reading_of_the_status_goes_past_the_end_of_the_wait(pool_state: Any, takes: int) -> None:
    clock = Clock()
    run = Booked(pool_state, clock)
    read_at: list[float] = []

    def warming(pool: str, within: float) -> str | None:
        # A reading takes `takes` seconds to say the pool is warming, and gives nothing when it is
        # allowed less.
        read_at.append(clock.now)
        clock.sleep(min(takes, within))
        return "warming" if within >= takes else None

    env = {**ENVIRON, verify.CHECK_WAIT_MINUTES_VARIABLE: "1"}
    assert verification(env, clock, client=Secrets(a_key()), run=run, status=warming) == 0

    # The tests start one minute after the booking, not one reading later.
    assert run.started_at == [NOW + 60]
    assert read_at and max(read_at) < NOW + 60


def test_the_pool_s_state_is_read_from_the_gateway_s_status_with_the_canary_s_key() -> None:
    import httpx

    asked: list[httpx.Request] = []
    answers = iter(
        [
            httpx.Response(
                200, json={"pools": [{"model": "coursework", "state": "ready"}, {"model": "mock", "state": "cold"}]}
            ),
            httpx.Response(200, json={"pools": [{"model": "mock", "state": "ready"}]}),
            httpx.Response(200, json={"pools": [{"model": "coursework", "state": "ready"}]}),
            httpx.Response(503, json={"pools": [{"model": "mock", "state": "ready"}]}),
            httpx.Response(200, text="not a status"),
            httpx.Response(
                200, json={"pools": [{"model": "coursework", "state": "warming"}, {"model": "mock", "state": "ready"}]}
            ),
        ]
    )

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return next(answers)

    read = verify.status_reader(ENDPOINT, "a-key", httpx.MockTransport(answer))

    # The state of the pool that is asked for; a status that does not give it, or does not answer,
    # reads as none. A reading may take the seconds it is given, and no longer than the longest one may.
    assert [read("mock", within) for within in (2.5, 3600, 1, 1, 1)] == ["cold", "ready", None, None, None]
    assert read("coursework", 1) == "warming"
    assert [request.extensions["timeout"]["read"] for request in asked[:2]] == [2.5, verify.READ_SECONDS]
    assert {str(request.url) for request in asked} == {f"https://{ENDPOINT}/status"}
    assert {request.headers["Authorization"] for request in asked} == {"Bearer a-key"}


def test_a_reading_of_the_status_that_has_no_answer_in_its_seconds_is_given_up() -> None:
    import httpx

    let_go = threading.Event()

    def held(request: httpx.Request) -> httpx.Response:
        # The gateway holds its answer far longer than the reading may take.
        let_go.wait(5)
        return httpx.Response(200, json={"pools": [{"model": "mock", "state": "ready"}]})

    read = verify.status_reader(ENDPOINT, "a-key", httpx.MockTransport(held))
    try:
        assert read("mock", 0.05) is None
    finally:
        let_go.set()


def test_a_pool_that_cannot_be_booked_fails_the_script_before_any_test(
    pool_state: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    class Refuses:
        def describe_stack_resource(self, **_request: str) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "said by AWS"}}, "DescribeStackResource")

    run = Run()
    assert verification(ENVIRON, client=Secrets(a_key()), run=run, cloudformation=Refuses()) != 0
    # Twice the wait is longer than a session may last: nothing is written.
    assert verification({**ENVIRON, verify.SESSION_MAX_HOURS_VARIABLE: "1"}, client=Secrets(a_key()), run=run) != 0
    assert run.environments == [] and session_of(pool_state) is None
    assert "said by AWS" not in "".join(capsys.readouterr())


@pytest.mark.parametrize(
    "given",
    [
        {verify.POOLS_STACK_VARIABLE: ""},
        {verify.POOL_STATE_LOGICAL_ID_VARIABLE: ""},
        {verify.CHECK_WAIT_MINUTES_VARIABLE: "0"},
        {verify.CHECK_WAIT_MINUTES_VARIABLE: "4.5"},
        {verify.SESSION_MAX_HOURS_VARIABLE: "twelve"},
    ],
    ids=["no stack", "no logical ID", "a wait of zero", "a wait that is not whole", "hours that are no number"],
)
def test_without_what_the_booking_needs_no_test_runs(pool_state: Any, given: dict[str, str]) -> None:
    run = Run()
    assert verification({**ENVIRON, **given}, client=Secrets(a_key()), run=run) != 0
    assert run.environments == [] and session_of(pool_state) is None


def test_a_session_that_could_not_be_stopped_fails_a_run_whose_tests_passed(pool_state: Any) -> None:
    class StopsNothing:
        """The pool-state table, whose second write, the stop's, is refused."""

        def __init__(self) -> None:
            self.writes = 0

        def Table(self, name: str) -> StopsNothing:
            assert name == POOL_STATE_TABLE
            return self

        def get_item(self, **request: Any) -> dict[str, Any]:
            return pool_state.get_item(**request)

        def put_item(self, **request: Any) -> dict[str, Any]:
            self.writes += 1
            if self.writes > 1:
                raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "said by AWS"}}, "PutItem")
            return pool_state.put_item(**request)

    def result(exit_code: int) -> int:
        pool_state.delete_item(Key={"pool": "mock", "record": SESSION_RECORD})
        return verification(ENVIRON, client=Secrets(a_key()), run=Run(exit_code), resource=StopsNothing())

    assert result(0) != 0
    # The exit of tests that failed stays the script's.
    assert result(5) == 5


TABLE = "heartbeats-under-test"


@pytest.fixture
def heartbeats() -> Iterator[Any]:
    """A DynamoDB client, in moto, of a region that holds the heartbeats table with the key schema
    of `rhi_common.tables.HEARTBEATS`, and no row."""
    with mock_aws():
        create_table(TABLE, HEARTBEATS)
        yield boto3.client("dynamodb", region_name=REGION)


def instance_row(pool: str, stage: str, written_at: int = 1) -> tuple[str, dict[str, Any]]:
    """An instance's heartbeat as its lifecycle agent writes it, at that time, with the stage it has
    reached: the instance's ID, drawn now, and the row's item."""
    instance = f"instance-{secrets.token_hex(8)}"
    release = {"image_digest": f"sha256:{secrets.token_hex(32)}", "model_revision": secrets.token_hex(20)}
    row = InstanceHeartbeat(
        instance=instance, pool=pool, running=0, waiting=0, stage=stage, written_at=written_at, **release
    )
    return instance, row.to_item()


def gateway_row(pool: str, written_at: int) -> dict[str, Any]:
    """A gateway task's heartbeat as an earlier release wrote it, which the table may still hold."""
    return {
        "pool": pool,
        "source": "gateway#task-1",
        "in_flight": 0,
        "held": 0,
        "written_at": written_at,
        "expires_at": written_at + EXPIRY_SECONDS,
    }


def failed_run(tmp_path: Path, dynamodb: Any, exit_code: int = 1) -> tuple[int, str | None]:
    """The script's exit after a run of the tests of the pools `mock` and `gpu` that ends in
    `exit_code`, and what it left as the instances' last stages, None for no file."""
    left = tmp_path / "build" / "last-stages"
    environ = {
        verify.ENDPOINT_VARIABLE: ENDPOINT,
        verify.RELEASE_PARAMETERS_VARIABLE: "mock=/rhi/pools/mock/release,gpu=/rhi/pools/gpu/release",
        verify.HEARTBEATS_TABLE_VARIABLE: TABLE,
        verify.LAST_STAGES_FILE_VARIABLE: str(left),
    }
    exited = verification(environ, client=Secrets(a_key()), run=Run(exit_code), dynamodb=dynamodb)
    return exited, left.read_text(encoding="utf-8") if left.exists() else None


def test_a_failed_run_leaves_the_last_stage_of_each_instance_of_the_tested_pools_and_nothing_else(
    tmp_path: Path, heartbeats: Any
) -> None:
    table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
    # Two pools the step tested, with an instance that never served, one that serves and a gateway
    # task's own heartbeat, and a pool it did not test.
    rows = [instance_row("mock", "weights"), instance_row("mock", "serving"), instance_row("gpu", "release-check")]
    untested = instance_row("other", "boot")
    for _, item in [*rows, untested]:
        table.put_item(Item=item)
    table.put_item(Item=gateway_row("mock", written_at=1))

    exit_code, left = failed_run(tmp_path, heartbeats)

    # The tests' exit is the script's, and each line is a stage: no instance, no release, no pool.
    assert exit_code == 1 and left is not None and left.endswith("\n")
    assert sorted(left.splitlines()) == ["release-check", "serving", "weights"]
    # A table read a page at a time gives the same lines.
    assert sorted((failed_run(tmp_path, OneRowAPage(heartbeats))[1] or "").splitlines()) == sorted(left.splitlines())


class OneRowAPage:
    """A DynamoDB client that answers a query one row at a time, as DynamoDB pages a long answer."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def query(self, **request: Any) -> dict[str, Any]:
        return self.client.query(**request, Limit=1)


def test_a_run_that_passed_or_a_pool_with_no_instance_leaves_no_last_stage(tmp_path: Path, heartbeats: Any) -> None:
    # No instance's row: a failed run has no stage to leave.
    assert failed_run(tmp_path, heartbeats) == (1, None)
    boto3.resource("dynamodb", region_name=REGION).Table(TABLE).put_item(Item=instance_row("mock", "weights")[1])
    # A run whose tests passed does not read the table.
    assert failed_run(tmp_path, None, exit_code=0) == (0, None)
    assert failed_run(tmp_path, heartbeats) == (1, "weights\n")


def test_a_table_that_cannot_be_read_leaves_the_tests_exit_as_it_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Refuses:
        def query(self, **_request: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "said by AWS"}}, "Query")

    assert failed_run(tmp_path, Refuses(), exit_code=2) == (2, None)
    printed = capsys.readouterr().err
    assert "last stages were not read" in printed and "said by AWS" not in printed


class PoolRuns:
    """In place of the run of the smoke tests: keeps the pool each run names, None for the mock
    pool's, and ends the run on a pool in the exit it was given for it, 0 without one."""

    def __init__(self, **exits: int) -> None:
        self.exits, self.pools = exits, []

    def __call__(self, environ: Mapping[str, str]) -> int:
        self.pools.append(environ.get(verify.POOL_VARIABLE))
        return self.exits.get(self.pools[-1] or "mock", 0)


class Asked:
    """A DynamoDB client that keeps each query it is asked before `client` answers it."""

    def __init__(self, client: Any) -> None:
        self.client, self.queries = client, []

    def query(self, **request: Any) -> dict[str, Any]:
        self.queries.append(request)
        return self.client.query(**request)


# When the coursework pool is booked, below: the mock pool reads ready at once and its run takes no
# time, so the booking is made at `NOW`, and its wait of 45 minutes ends then.
WAIT_ENDS = NOW + 45 * 60


class Lifetimes(Clock):
    """A clock whose `sleep` also puts each of `rows` in the heartbeats table when its `written_at`
    comes, and removes it when its `expires_at` does: DynamoDB at its promptest."""

    def __init__(self, *rows: dict[str, Any]) -> None:
        super().__init__()
        self.rows = rows

    def sleep(self, seconds: float) -> None:
        before = self.now
        super().sleep(seconds)
        table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
        for row in self.rows:
            if before < row["written_at"] <= self.now:
                table.put_item(Item=row)
            if before < row["expires_at"] <= self.now:
                table.delete_item(Key={"pool": row["pool"], "source": row["source"]})


def on_a_pool_that_is_not_ready(
    tmp_path: Path, run: PoolRuns, dynamodb: Any, clock: Clock | None = None, /, **changes: str
) -> tuple[int, str | None, str | None]:
    """The script's exit once the decision left the coursework pool, whose state never reads ready
    while the mock pool's does, on `clock` when one is given; what it left as the reason its GPU
    tests did not run, and as the instances' last stages, None for no file."""
    named, reason, stages = tmp_path / "gpu-pools", tmp_path / "build" / "gpu-not-run", tmp_path / "last-stages"
    named.write_text("coursework\n", encoding="utf-8")
    for left in (reason, stages):
        left.unlink(missing_ok=True)
    environ = {
        verify.ENDPOINT_VARIABLE: ENDPOINT,
        verify.RELEASE_PARAMETERS_VARIABLE: "mock=/rhi/pools/mock/release,coursework=/rhi/pools/coursework/release",
        verify.GPU_POOLS_FILE_VARIABLE: str(named),
        verify.GPU_REASON_FILE_VARIABLE: str(reason),
        verify.HEARTBEATS_TABLE_VARIABLE: TABLE,
        verify.LAST_STAGES_FILE_VARIABLE: str(stages),
        **changes,
    }
    exited = verification(
        {name: value for name, value in environ.items() if value},
        clock,
        client=Secrets(a_key()),
        run=run,
        dynamodb=dynamodb,
        status=lambda pool, within: "ready" if pool == "mock" else "warming",
    )
    left_as_reason, left_as_stages = (
        left.read_text(encoding="utf-8") if left.exists() else None for left in (reason, stages)
    )
    return exited, left_as_reason, left_as_stages


@pytest.mark.parametrize("on_mock", [0, 3], ids=["the mock run passed", "the mock run failed"])
@pytest.mark.parametrize("paged", [False, True], ids=["one answer", "an answer in pages"])
def test_with_no_row_written_since_the_booking_no_gpu_test_runs_for_lack_of_capacity(
    tmp_path: Path, pool_state: Any, heartbeats: Any, on_mock: int, paged: bool
) -> None:
    table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
    # What says nothing of a launch on the coursework pool since the booking: the rows of instances
    # it had before, however many pages they fill, an instance another pool launched, and a gateway
    # task's own heartbeat.
    before = [instance_row("coursework", "serving", NOW - 1) for _ in range(verify.ROW_PAGES + 1)]
    for _, item in (*before, instance_row("coursework", "weights", NOW - 3600), instance_row("mock", "boot", NOW + 60)):
        table.put_item(Item=item)
    table.put_item(Item=gateway_row("coursework", written_at=NOW))
    run = PoolRuns(mock=on_mock)

    exited, reason, _ = on_a_pool_that_is_not_ready(tmp_path, run, OneRowAPage(heartbeats) if paged else heartbeats)

    # No test on the pool, the one line of the reason, and the exit of the other run, the mock
    # pool's, whatever it is: what a failed build's reason becomes is the step's affair.
    assert (exited, reason) == (on_mock, "no-capacity\n")
    assert run.pools == [None]
    # The session the script booked on the pool is stopped when the wait ends.
    stopped = session_of(pool_state, "coursework")
    assert stopped is not None and (stopped.starts_at, stopped.ends_at) == (NOW, WAIT_ENDS)
    assert stopped.set_by == "pipeline/verify"


@pytest.mark.parametrize("written_at", [NOW, WAIT_ENDS], ids=["at the booking", "as the wait ends"])
def test_with_a_row_written_since_the_booking_the_gpu_tests_run_and_their_failure_is_the_exit(
    tmp_path: Path, pool_state: Any, heartbeats: Any, written_at: int
) -> None:
    table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
    row = instance_row("coursework", "weights", written_at)[1]
    # The row is there from the time it is written at: at the booking, or not before the wait's last moment.
    if written_at == NOW:
        table.put_item(Item=row)
    run, asked = PoolRuns(coursework=3), Asked(heartbeats)

    exited, reason, stages = on_a_pool_that_is_not_ready(tmp_path, run, asked, Lifetimes(row))

    # An instance was launched and does not serve: the tests run, fail, and say where it stopped.
    assert (exited, reason, stages) == (3, None, "weights\n")
    assert run.pools == [None, "coursework"]
    # The read that could say no instance was launched is strongly consistent: it sees a row
    # written a moment before.
    assert asked.queries[0]["ConsistentRead"] is True
    stopped = session_of(pool_state, "coursework")
    assert stopped is not None and (stopped.starts_at, stopped.ends_at) == (NOW, WAIT_ENDS)


def test_a_launch_is_not_forgotten_when_its_row_expires_before_the_wait_ends(
    tmp_path: Path, pool_state: Any, heartbeats: Any
) -> None:
    # A wait of two hours. An instance is launched a minute after the booking, writes its row once
    # and never serves; the row expires an hour later, before the wait ends.
    row = instance_row("coursework", "boot", NOW + 60)[1]
    assert row["expires_at"] < NOW + 120 * 60
    run, clock = PoolRuns(coursework=3), Lifetimes(row)

    exited, reason, stages = on_a_pool_that_is_not_ready(
        tmp_path, run, heartbeats, clock, **{verify.CHECK_WAIT_MINUTES_VARIABLE: "120"}
    )

    # The table holds no row of the pool when the wait ends, and the launch still counts: the
    # tests run and fail, and the stage the instance was last seen at is the one that is left.
    assert heartbeats.scan(TableName=TABLE)["Items"] == [] and clock.now >= NOW + 120 * 60
    assert (exited, reason, stages) == (3, None, "boot\n")
    assert run.pools == [None, "coursework"]


def test_an_instance_that_was_replaced_keeps_the_stage_it_was_last_seen_at(
    tmp_path: Path, pool_state: Any, heartbeats: Any
) -> None:
    # A wait of two hours. The first instance stops at its boot and its row expires; the group
    # launches another, which stops at its weights and whose row is there when the tests fail.
    first = instance_row("coursework", "boot", NOW + 60)[1]
    second = instance_row("coursework", "weights", first["expires_at"] + 240)[1]
    assert second["written_at"] < NOW + 120 * 60 < second["expires_at"]

    _, _, stages = on_a_pool_that_is_not_ready(
        tmp_path,
        PoolRuns(coursework=3),
        heartbeats,
        Lifetimes(first, second),
        **{verify.CHECK_WAIT_MINUTES_VARIABLE: "120"},
    )

    # Each instance has its line, once: the one that is gone, and the one whose row is still read.
    assert sorted((stages or "").splitlines()) == ["boot", "weights"]


class UnreadableUntil:
    """A DynamoDB client whose queries fail until the time `until` of `clock`, then are `client`'s."""

    def __init__(self, client: Any, clock: Clock, until: int) -> None:
        self.client, self.clock, self.until = client, clock, until

    def query(self, **request: Any) -> dict[str, Any]:
        if self.clock.time() < self.until:
            raise ClientError({"Error": {"Code": "InternalServerError", "Message": "said by AWS"}}, "Query")
        return self.client.query(**request)


def test_a_read_that_failed_is_not_a_launch_when_a_later_answer_covers_the_whole_wait(
    tmp_path: Path, pool_state: Any, heartbeats: Any
) -> None:
    assert verify.ROW_LASTS_SECONDS == EXPIRY_SECONDS
    # A wait of 45 minutes, less than a row lasts: the table cannot be read until the wait's last
    # minute, and then holds no row since the booking. A row written at any time of the wait would
    # still be there, so no instance was launched.
    run, clock = PoolRuns(coursework=4), Clock()
    dynamodb = UnreadableUntil(heartbeats, clock, WAIT_ENDS - 60)

    exited, reason, _ = on_a_pool_that_is_not_ready(tmp_path, run, dynamodb, clock)

    assert (exited, reason) == (0, "no-capacity\n")
    assert run.pools == [None]


def test_answers_too_far_apart_do_not_say_that_no_instance_was_launched(
    tmp_path: Path, pool_state: Any, heartbeats: Any
) -> None:
    # A wait of two hours. The table cannot be read for longer than a row lasts, and an instance
    # launched then wrote its row once: the row is gone when the table answers again, with no row.
    row = instance_row("coursework", "boot", NOW + 60)[1]
    run, clock = PoolRuns(coursework=4), Lifetimes(row)
    dynamodb = UnreadableUntil(heartbeats, clock, row["expires_at"] + 60)

    exited, reason, _ = on_a_pool_that_is_not_ready(
        tmp_path, run, dynamodb, clock, **{verify.CHECK_WAIT_MINUTES_VARIABLE: "120"}
    )

    # Every answer the script had held no row, and none says what happened before: the tests run.
    assert (exited, reason) == (4, None)
    assert run.pools == [None, "coursework"]


class RefusesQueries:
    def query(self, **_request: Any) -> dict[str, Any]:
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "said by AWS"}}, "Query")


@pytest.mark.parametrize("cannot_tell", ["a table that cannot be read", "no table named"])
def test_only_the_table_s_own_answer_says_that_no_instance_was_launched(
    tmp_path: Path, pool_state: Any, heartbeats: Any, capsys: pytest.CaptureFixture[str], cannot_tell: str
) -> None:
    dynamodb, changes = heartbeats, {}
    if cannot_tell == "a table that cannot be read":
        dynamodb = RefusesQueries()
    else:
        changes = {verify.HEARTBEATS_TABLE_VARIABLE: ""}
    run = PoolRuns(coursework=4)

    exited, reason, _ = on_a_pool_that_is_not_ready(tmp_path, run, dynamodb, **changes)

    # Not known is not a lack of capacity: the tests run, and their failure is the script's.
    assert (exited, reason) == (4, None)
    assert run.pools == [None, "coursework"]
    # Whatever the read did, the session the script booked is stopped.
    stopped = session_of(pool_state, "coursework")
    assert stopped is not None and stopped.ends_at == WAIT_ENDS
    assert "said by AWS" not in "".join(capsys.readouterr())


def test_a_reason_that_cannot_be_left_fails_the_script(tmp_path: Path, pool_state: Any, heartbeats: Any) -> None:
    # No instance was launched, and the step names no file for the reason: a passing exit would
    # read as a verification whose GPU tests ran.
    run = PoolRuns()
    exited, reason, _ = on_a_pool_that_is_not_ready(tmp_path, run, heartbeats, **{verify.GPU_REASON_FILE_VARIABLE: ""})
    assert exited != 0 and reason is None and run.pools == [None]
    stopped = session_of(pool_state, "coursework")
    assert stopped is not None and stopped.ends_at == WAIT_ENDS


# A plugin of the collection below: it writes, as JSON, the IDs of the tests that were deselected
# and of those that were kept, to the file its variable names.
RECORDER = """
import json, os

deselected = []


def ids(items):
    return [marker.args[0] for item in items for marker in item.iter_markers("smoke_id")]


def pytest_deselected(items):
    deselected.extend(ids(items))


def pytest_collection_finish(session):
    with open(os.environ["RECORDED"], "w", encoding="utf-8") as file:
        json.dump({"deselected": deselected, "kept": ids(session.items)}, file)
"""


def run_tests_in(tmp_path: Path, tests: list[str], *, more: Mapping[str, str] | None = None) -> int:
    """`verify.run_tests` on `tests`, in an environment with an endpoint and a key, where pytest
    also takes what `more` gives it. Nothing of the machine's own smoke variables takes part."""
    environ = {name: value for name, value in os.environ.items() if not name.startswith(("RHI_SMOKE_", "PYTEST_"))}
    environ |= {verify.ENDPOINT_VARIABLE: f"https://{ENDPOINT}", verify.KEY_VARIABLE: a_key(), **(more or {})}
    return verify.run_tests(environ, tests)


@pytest.mark.parametrize(
    ("unbooked", "pool"),
    [(True, None), (False, None), (False, "coursework")],
    ids=["the unbooked mock pool's run", "the mock pool's run", "the coursework pool's run"],
)
def test_each_run_keeps_its_own_tests(tmp_path: Path, unbooked: bool, pool: str | None) -> None:
    (tmp_path / "recorder.py").write_text(RECORDER, encoding="utf-8")
    recorded = tmp_path / "recorded.json"
    # Collection only: nothing is run, so nothing is reached.
    more = {
        "PYTHONPATH": str(tmp_path),
        "PYTEST_ADDOPTS": "-p recorder --collect-only -q -p no:cacheprovider",
        "RECORDED": str(recorded),
        **({verify.POOL_VARIABLE: pool} if pool else {}),
        **({verify.UNBOOKED_VARIABLE: verify.UNBOOKED_RUN} if unbooked else {}),
    }

    assert run_tests_in(tmp_path, [verify.SMOKE_TESTS], more=more) == 0

    found = json.loads(recorded.read_text(encoding="utf-8"))
    assert verify.UNBOOKED_ONLY == ("no-session",) and "gpu-release-served" in verify.GPU_PASS_ONLY
    assert verify.MOCK_POOL_ONLY == ("host-lifecycle",)
    if unbooked:
        # The run before the booking keeps the test of a pool nobody has booked, and nothing else.
        kept = set(verify.UNBOOKED_ONLY)
    else:
        # A run in a session leaves that test out, the mock pool's run the tests of the coursework
        # pool's run too, and the coursework pool's run the hosts test: one host per verification,
        # in the mock pool's run alone. Every other smoke test is kept, the deployed-only ones and
        # the forbidden routes at the gateway's hop among them.
        only_elsewhere = set(verify.MOCK_POOL_ONLY) if pool else set(verify.GPU_PASS_ONLY)
        kept = set(SMOKE_TEST_IDS) - set(verify.UNBOOKED_ONLY) - only_elsewhere
        assert {"forbidden-invocations", "stream-messages", "metrics-pool", "release-served"} <= kept
        assert ("host-lifecycle" in kept) is (pool is None)
    assert sorted(found["kept"]) == sorted(kept)
    assert sorted(found["deselected"]) == sorted(set(SMOKE_TEST_IDS) - kept)


@pytest.mark.parametrize(
    ("left", "exit_code"),
    [
        *[(f"{reason}\n", 0) for reason in ("hosts-closed", "class-limit", "no-capacity")],
        (None, 1),
        ("", 1),
        ("parked\n", 1),
        ("hosts-closed\nclass-limit\n", 1),
    ],
    ids=["hosts-closed", "class-limit", "no-capacity", "no file", "an empty file", "another reason", "two reasons"],
)
def test_a_skip_of_the_hosts_test_without_a_listed_reason_fails_the_run(
    tmp_path: Path, left: str | None, exit_code: int
) -> None:
    # A test that carries the hosts test's ID, left its reason as the test does, and was skipped,
    # beside one that passes.
    reason, failed = tmp_path / "build" / "hosts-not-run", tmp_path / "build" / "failed"
    tests = tmp_path / "tests" / "test_it.py"
    tests.parent.mkdir()
    tests.write_text(
        "import os, pathlib, pytest\n\n\n"
        "@pytest.mark.smoke_id('hello')\ndef test_passes() -> None:\n    pass\n\n\n"
        "@pytest.mark.smoke_id('host-lifecycle')\ndef test_hosts(request) -> None:\n"
        "    left = os.environ.get('LEFT')\n"
        "    if left is not None:\n"
        "        pathlib.Path(os.environ['RHI_VERIFY_HOSTS_REASON_FILE']).write_text(left)\n"
        "    pytest.skip('not run')\n",
        encoding="utf-8",
    )
    reason.parent.mkdir()
    more = {
        verify.HOSTS_REASON_FILE_VARIABLE: str(reason),
        verify.FAILED_TESTS_FILE_VARIABLE: str(failed),
        "PYTEST_ADDOPTS": "-q -p no:cacheprovider -W ignore::pytest.PytestUnknownMarkWarning",
        **({"LEFT": left} if left is not None else {}),
    }

    assert (run_tests_in(tmp_path, [str(tests)], more=more) != 0) is bool(exit_code)
    # A skip that fails the run is named among the failed tests; one with its reason is not.
    assert (failed.read_text(encoding="utf-8") if failed.exists() else None) == ("host-lifecycle\n" if exit_code else None)


def test_the_tests_are_given_the_hosts_test_s_reason_file_and_settings_and_the_run_they_are_in(
    tmp_path: Path,
) -> None:
    hosts = {
        verify.HOSTS_REASON_FILE_VARIABLE: str(tmp_path / "hosts-not-run"),
        verify.READY_TIMEOUT_MINUTES_VARIABLE: "10",
        verify.LIFETIME_MIN_MINUTES_VARIABLE: "10",
    }
    left = tmp_path / "gpu-pools"
    left.write_text("coursework\n", encoding="utf-8")
    environ = {verify.ENDPOINT_VARIABLE: ENDPOINT, verify.GPU_POOLS_FILE_VARIABLE: str(left), **hosts}
    runs = {"before": Run(), "in a session": Run()}

    assert verification(environ, client=Secrets(a_key()), run=runs["in a session"], unbooked=runs["before"]) == 0

    # Every run is given the hosts test's variables as the step gives them, and is told which run it is.
    (before,), (on_mock, on_coursework) = runs["before"].environments, runs["in a session"].environments
    for given in (before, on_mock, on_coursework):
        assert {name: given.get(name) for name in hosts} == hosts
    assert before[verify.UNBOOKED_VARIABLE] == verify.UNBOOKED_RUN and verify.POOL_VARIABLE not in before
    assert verify.UNBOOKED_VARIABLE not in on_mock and verify.POOL_VARIABLE not in on_mock
    assert on_coursework[verify.POOL_VARIABLE] == "coursework" and verify.UNBOOKED_VARIABLE not in on_coursework


def test_a_failed_test_makes_the_script_exit_non_zero(tmp_path: Path) -> None:
    def run_these(tests: Path) -> int:
        environ = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
        environ |= {verify.ENDPOINT_VARIABLE: ENDPOINT, verify.REASON_FILE_VARIABLE: str(tmp_path / "not-run")}
        return verification(
            environ,
            client=Secrets(a_key()),
            run=lambda given: verify.run_tests({**given, "PYTEST_ADDOPTS": "-q -p no:cacheprovider"}, [str(tests)]),
        )

    passing, failing = tmp_path / "passing" / "test_it.py", tmp_path / "failing" / "test_it.py"
    for file, body in ((passing, "assert True"), (failing, "assert False")):
        file.parent.mkdir()
        file.write_text(f"def test_it() -> None:\n    {body}\n", encoding="utf-8")

    assert run_these(passing) == 0
    assert run_these(failing) != 0


def test_the_ids_of_the_tests_that_failed_are_left_one_per_line_and_nothing_else(tmp_path: Path) -> None:
    # Tests that carry their IDs as the smoke tests do: one passes, one fails, one fails before it
    # starts, and one is among those the verification leaves out.
    tests = tmp_path / "tests" / "test_it.py"
    tests.parent.mkdir()
    tests.write_text(
        "import pytest\n\n\n"
        "@pytest.fixture\ndef broken() -> None:\n    raise RuntimeError('what a test says is not an ID')\n\n\n"
        "@pytest.mark.smoke_id('hello')\ndef test_passes() -> None:\n    pass\n\n\n"
        "@pytest.mark.smoke_id('no-key')\ndef test_fails() -> None:\n    assert False, 'nor is this'\n\n\n"
        "@pytest.mark.smoke_id('environment')\ndef test_fails_before_it_starts(broken: None) -> None:\n    pass\n\n\n"
        "@pytest.mark.smoke_id('gpu-release-served')\ndef test_is_left_out() -> None:\n    assert False\n",
        encoding="utf-8",
    )
    quiet = "-q -p no:cacheprovider -W ignore::pytest.PytestUnknownMarkWarning"

    def left_by(*selection: str) -> tuple[int, str | None]:
        """The exit of a run of those tests, and what it left as its failed tests, None for no file."""
        left = tmp_path / "build" / "failed"
        left.unlink(missing_ok=True)
        more = {verify.FAILED_TESTS_FILE_VARIABLE: str(left), "PYTEST_ADDOPTS": quiet}
        exit_code = run_tests_in(tmp_path, [str(tests), *selection], more=more)
        return exit_code, left.read_text(encoding="utf-8") if left.exists() else None

    exit_code, left = left_by()
    assert exit_code != 0 and left is not None
    assert sorted(left.splitlines()) == ["environment", "no-key"] and left.endswith("\n")
    # A run in which no test fails leaves no file: there is nothing for the step to copy.
    assert left_by("-k", "passes") == (0, None)
    # A second run of the same verification, on another pool, adds only the IDs not yet left.
    left_by()
    more = {verify.FAILED_TESTS_FILE_VARIABLE: str(tmp_path / "build" / "failed"), "PYTEST_ADDOPTS": quiet}
    assert run_tests_in(tmp_path, [str(tests)], more=more) != 0
    assert sorted((tmp_path / "build" / "failed").read_text(encoding="utf-8").splitlines()) == ["environment", "no-key"]


def test_what_the_tests_print_reaches_the_log_without_the_key(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    # A test that fails holding the key, and prints it whole, then cut as pytest cuts a long value.
    key = a_key()
    (tmp_path / "test_it.py").write_text(
        "import os, sys\n\n\n"
        "def test_it() -> None:\n"
        "    key = os.environ['RHI_SMOKE_KEY']\n"
        "    print('whole:', key)\n"
        "    print('cut:', key[:20] + '...' + key[-12:], file=sys.stderr)\n"
        "    print('nothing of a key')\n"
        "    assert key == 'another'\n",
        encoding="utf-8",
    )
    more = {verify.KEY_VARIABLE: key, "PYTEST_ADDOPTS": "-p no:cacheprovider"}

    assert run_tests_in(tmp_path, [str(tmp_path)], more=more) != 0

    printed = "".join(capfd.readouterr())
    # The failure is told, with the lines that hold no key as they were.
    assert "AssertionError" in printed and "nothing of a key" in printed
    assert verify.REDACTED in printed
    assert not [at for at in range(len(key) - verify.PIECE + 1) if key[at : at + verify.PIECE] in printed]


def test_the_script_runs_as_the_step_runs_it(tmp_path: Path) -> None:
    # From the checkout, with no import path given: the script needs none.
    reason = tmp_path / "not-run"
    environ = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    environ |= {verify.ENDPOINT_VARIABLE: "none", verify.REASON_FILE_VARIABLE: str(reason)}
    command = [sys.executable, "scripts/pipeline/verify.py"]
    done = subprocess.run(command, cwd=REPO, env=environ, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert reason.read_text(encoding="utf-8") == "listener-off\n"
