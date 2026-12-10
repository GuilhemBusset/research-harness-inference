"""Spike S14's script (`spikes/s14_enrolment.py`): the ten hosts one after another, the six cases
on each and the outcome each gives, the host keys counted, the run recorded, and what stops the
script or leaves nothing recorded. `Hosts` stands in for the spikes' shared module: it answers as
ten hosts would, each by its `Plan`, on a clock that only it and the script's sleeps move. The
checkout is a temporary git repository. What a case asks of the module's own timing, a result read
late in its wait and a login's moment, runs through the module itself, on the stand-in for the
account that its tests have (`World`). The plugin's logging configuration is looked for at a path
of the test's own, whatever the machine that runs the tests holds. Nothing here opens a connection,
and no number is a measurement.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import math
import os
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple, Self

import pytest

import hosts_fixture
import s13_hand_off
import s14_enrolment as s14
import test_hosts_fixture
from hosts_fixture import (
    Cause,
    Connection,
    EnrolCause,
    Enrolment,
    Host,
    Interrupted,
    KeyPair,
    LaunchEnded,
    Outcome,
    Refusal,
    Refused,
)
from test_hosts_fixture import TWO_LINES, World, invocation

# The fixture a `World` needs: a folder of stand-in programs that is the whole `PATH`.
programs = test_hosts_fixture.programs

REPO = Path(__file__).resolve().parents[3]
# Where git is on this machine, for a test that needs it beside the stand-in programs.
GIT = shutil.which("git")
RECORD = Path("docs") / "measurements" / "s14.md"

# The cases and the list each one's outcome is from, as the issue gives them.
LOGINS = ("admitted", "refused", "host_key_changed", "not_connected", "not_tried")
CASES = {
    "early_command": ("refused", "failed_otherwise", "failed_as_script", "ran", "no_result"),
    "enrolment": ("two_lines", *(cause.value for cause in EnrolCause)),
    "enrolment_again": ("same", "different", "failed", "not_tried"),
    "pushed_key": LOGINS,
    "unpushed_key": LOGINS,
    "pushed_key_after_60s": LOGINS,
}
PASSING = ("refused", "two_lines", "same", "admitted", "refused", "refused")


def a_key(name: str) -> str:
    """A stand-in SSH public host key, made when the tests run: it has the shape of an ed25519 key."""
    body = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + hashlib.sha256(name.encode()).digest()
    return "ssh-ed25519 " + base64.b64encode(body).decode()


def a_hash(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


@dataclass
class Plan:
    """What one host does. By default, what the design expects of it."""

    # How the command sent while the instance is pending ends: None is the two lines.
    early: EnrolCause | None = EnrolCause.SEND_REFUSED
    # The attempts Run Command refuses once the instance runs, before the agent has registered;
    # the seconds after the launch call began from which the host answers, None for never; and the
    # seconds a send takes before the attempt's own wait begins.
    refused: int = 2
    answers_at: float | None = 0.0
    send_takes: float = 0.1
    # The second enrolment: a cause it fails with, or other lines than the first.
    again: EnrolCause | None = None
    changes: bool = False
    # The name its SSH host key is made from: the host's number unless given.
    key: str = ""
    # The seconds it admits a pushed key for, whether it admits any key, whether a push is taken,
    # whether it presents its enrolment's key, and whether a session reaches it.
    keeps: float = 60.0
    standing: bool = False
    pushes: bool = True
    presents_another: bool = False
    relays: bool = True
    # Whether a launch finds capacity, the state EC2 answers the launch with, the seconds the
    # instance takes to run once the script waits for it, whether it then runs where the launch
    # asked, whether EC2 reports it terminated, and the call a signal interrupts, `ending` for one
    # that comes while the module ends the hosts.
    capacity: bool = True
    answered: str = "pending"
    runs_after: float = 20.0
    placed: bool = True
    terminates: bool = True
    interrupted_in: str = ""
    # The seconds its login with a pair never pushed takes, and the seconds the session of its last
    # login takes to open.
    unpushed_takes: float = 3.0
    last_opens_in: float = 0.0


@dataclass
class State:
    state: str = "pending"
    launched: float = 0.0
    refused: int = 0
    answers: int = 0
    pushed: dict[str, float] = field(default_factory=dict)


class Call(NamedTuple):
    name: str
    host: int
    began: float
    details: dict[str, Any]


class Hosts:
    """Stands in for `hosts_fixture.Script`, and holds the clock. `log` holds each call the script
    made, with the host it was for and the moment it began. `old_ssh` is a machine whose `ssh` does
    not know the option a login gives it a host's key with."""

    def __init__(self, plans: list[Plan], *, old_ssh: bool = False) -> None:
        self.plans = plans
        self.old_ssh = old_ssh
        # The launches made when the script asked whether its `ssh` keeps a host's key in memory.
        self.asked_before: list[int] = []
        self.now = 0.0
        self.log: list[Call] = []
        self.states: dict[int, State] = {}
        # The hosts that were not terminated when each launch was called.
        self.alive_at_launch: list[list[int]] = []
        self.pairs = 0
        self.entered = self.exited = False
        self.left = 0

    def script(self, spike: str, **_given: object) -> Hosts:
        assert spike == "S14"
        return self

    def __enter__(self) -> Self:
        self.entered = True
        return self

    def __exit__(self, *_error: object) -> None:
        # As the module does: every host the run launched is ended when its block ends, and a
        # signal that came meanwhile is raised once they are.
        self.exited = True
        if any(plan.interrupted_in == "ending" for plan in self.plans):
            raise Interrupted(signal.SIGTERM)

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds

    def require_keys_in_memory(self) -> None:
        self.asked_before.append(len(self.states))
        if self.old_ssh:
            raise Refused(Refusal.OLD_SSH)

    def key_of(self, number: int) -> str:
        return a_key(self.plans[number - 1].key or f"host {number}")

    def _called(self, name: str, host: Host, **details: Any) -> tuple[int, Plan, State]:
        number = int(host.instance.removeprefix("host-"))
        plan = self.plans[number - 1]
        if plan.interrupted_in == name:
            raise Interrupted(signal.SIGINT)
        self.log.append(Call(name, number, self.now, details))
        return number, plan, self.states[number]

    def launch(self, size: str, seat: int) -> Host:
        number = len(self.states) + 1
        self.alive_at_launch.append([held for held, state in self.states.items() if state.state != "terminated"])
        self.log.append(Call("launch", number, self.now, {"size": size, "seat": seat}))
        self.states[number] = State(launched=self.now)
        self.now += 2.0
        if not self.plans[number - 1].capacity:
            raise LaunchEnded(Cause.CAPACITY_UNAVAILABLE)
        self.states[number].state = answered = self.plans[number - 1].answered
        return Host(size, seat, f"spike-s14-{number}", f"host-{number}", "a-subnet", "a-group", answered)

    def wait_running(self, host: Host, wait: float) -> None:
        """As the module's: an instance that does not run within the wait is ended as a launch that failed."""
        _, plan, state = self._called("wait_running", host, wait=wait)
        if plan.runs_after > wait:
            self.now += wait
            state.state = "shutting-down"
            raise LaunchEnded(Cause.LAUNCH_FAILED)
        self.now += plan.runs_after
        if not plan.placed:
            state.state = "shutting-down"
            raise LaunchEnded(Cause.PLACEMENT_WRONG)
        state.state = "running"

    def enrol(self, host: Host, wait: float, *, read_within: float | None = None) -> Enrolment:
        """One attempt, as the module reads it: the wait counts from the send, and an answer that
        would come after it is `no_result` at its end."""
        details: dict[str, Any] = {
            "wait": wait,
            "read_within": read_within,
            "state": self.states[int(host.instance.removeprefix("host-"))].state,
        }
        number, plan, state = self._called("enrol", host, **details)
        self.now += plan.send_takes
        sent = self.now
        key_hash = a_hash(f"inference key {number}")
        cause: EnrolCause | None
        if state.state == "pending":
            cause, answered = plan.early, sent + (math.inf if plan.early is EnrolCause.NO_RESULT else 0.3)
        elif state.refused < plan.refused:
            state.refused += 1
            cause, answered = EnrolCause.SEND_REFUSED, sent + 0.2
        elif plan.answers_at is None:
            cause, answered = EnrolCause.NO_RESULT, math.inf
        else:
            cause, answered = None, max(sent + 4.0, state.launched + plan.answers_at)
            if answered <= sent + wait:
                state.answers += 1
                if state.answers > 1:
                    cause = plan.again
                    key_hash = a_hash(f"another key {number}") if plan.changes else key_hash
        if answered > sent + wait:
            self.now = sent + wait
            return Enrolment(sent, None, EnrolCause.NO_RESULT)
        self.now = answered
        if cause is not None:
            return Enrolment(sent, None, cause)
        return Enrolment(sent, answered, key_hash=key_hash, host_key=self.key_of(number))

    def key_pair(self) -> KeyPair:
        self.pairs += 1
        return KeyPair(f"key-{self.pairs}", a_key(f"pair {self.pairs}"))

    def push(self, host: Host, pair: KeyPair) -> bool:
        _, plan, state = self._called("push", host, pair=pair.name)
        self.now += 0.5
        if plan.pushes:
            state.pushed[pair.name] = self.now
        return plan.pushes

    def login(self, host: Host, host_key: str, pair: KeyPair, command: str, *, at: float | None = None) -> Connection:
        """One login through a session of its own, as the module's: the session is opened at once,
        `ssh` is started at the moment `at` and not before, and the host admits a pair for `keeps`
        seconds after its push returned. `ssh` in the call's details is the moment it started."""
        number, plan, state = self._called("login", host, pair=pair.name, command=command, at=at)
        if at is not None:
            self.now += plan.last_opens_in
        self.now = began = self.now if at is None else max(self.now, at)
        self.log[-1].details["ssh"] = began
        pushed = state.pushed.get(pair.name)
        admitted = plan.standing or (pushed is not None and began - pushed < plan.keeps)
        self.now += 3.0 if pushed is not None else plan.unpushed_takes
        if not plan.relays:
            return Connection(Outcome.NOT_CONNECTED, began=began)
        if plan.presents_another or host_key != self.key_of(number):
            return Connection(Outcome.HOST_KEY_CHANGED, began=began)
        return Connection(Outcome.RAN, 0, began=began) if admitted else Connection(Outcome.KEY_REFUSED, began=began)

    def terminate(self, instance: str) -> bool:
        number = int(instance.removeprefix("host-"))
        self.log.append(Call("terminate", number, self.now, {}))
        self.states[number].state = "shutting-down"
        return True

    def wait_terminated(self, host: Host) -> bool:
        _, plan, state = self._called("wait_terminated", host)
        self.now += 30.0
        if plan.terminates:
            state.state = "terminated"
        return plan.terminates

    def calls(self, name: str, host: int | None = None) -> list[Call]:
        return [call for call in self.log if call.name == name and host in (None, call.host)]


def git(checkout: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=checkout, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit, which holds a script under `spikes/`. No git variable of the
    caller (a hook sets several) and no user or system git configuration reaches it."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    path = tmp_path / "checkout"
    (path / "spikes").mkdir(parents=True)
    (path / "spikes" / "s14_enrolment.py").write_text("# the script\n", encoding="utf-8")
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    return path


@pytest.fixture(autouse=True)
def plugin_logging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the plugin of this test's machine reads its logging configuration: no file until a
    test makes one."""
    path = tmp_path / "plugin" / "seelog.xml"
    path.parent.mkdir()
    monkeypatch.setattr(s13_hand_off, "PLUGIN_LOGGING", path)
    return path


@dataclass
class Taken:
    """One run of the script: its exit status, what it printed, the stand-in, and the record."""

    status: int
    printed: str
    hosts: Hosts
    written: str

    @property
    def record(self) -> dict[str, Any]:
        return s14.hosts_record._FORMAT.read(self.written)[0]

    @property
    def verdict(self) -> str:
        (run,) = self.record["runs"]
        assert run["run"] == "ten-hosts"
        return run["verdict"]

    def rows(self) -> dict[Any, int]:
        """Each row of the run: a count of hosts by its case and outcome, any other by its name."""
        rows = {}
        for row in self.record["rows"]:
            labels = dict(row["labels"])
            assert labels.pop("run") == "ten-hosts"
            assert row["unit"] == "count"
            key = (labels.pop("case"), labels.pop("outcome")) if row["name"] == "hosts" else row["name"]
            assert not labels
            assert key not in rows
            rows[key] = row["value"]
        return rows

    def outcomes(self, host_count: int = 1) -> dict[str, str]:
        """The outcome of each case that exactly `host_count` hosts gave, when one outcome did."""
        found = {}
        for case in CASES:
            (found[case],) = [
                key[1] for key, count in self.rows().items() if key[0] == case and len(key) == 2 and count == host_count
            ] or ["-"]
        return found


def take(checkout: Path, given: list[Plan] | None = None, /, **changed: Plan) -> Taken:
    """Run the script in the checkout over ten hosts: the plans given, or ten that do what the
    design expects but for the ones named by their number, as `host_3`."""
    plans = [Plan() for _ in range(10)] if given is None else given
    for name, plan in changed.items():
        plans[int(name.removeprefix("host_")) - 1] = plan
    return run(checkout, Hosts(plans))


def run(checkout: Path, hosts: Hosts) -> Taken:
    printed: list[str] = []
    status = s14.main(
        [], checkout=checkout, script=hosts.script, out=printed.append, clock=hosts.clock, sleep=hosts.sleep
    )
    path = checkout / RECORD
    return Taken(status, "\n".join(printed), hosts, path.read_text(encoding="utf-8") if path.exists() else "")


def test_ten_passing_hosts_pass(checkout: Path) -> None:
    # Both ends of an early command that pass: refused, and failed otherwise than the script does.
    plans = [Plan(early=EnrolCause.SEND_REFUSED if number % 2 else EnrolCause.UNDELIVERABLE) for number in range(10)]
    taken = take(checkout, plans)
    assert (taken.status, taken.verdict) == (0, "pass")
    assert taken.record["verdict"] == "pass"

    # The rows: every outcome of every case, zeros included, and the two counts.
    rows = taken.rows()
    assert set(rows) == {(case, outcome) for case, listed in CASES.items() for outcome in listed} | {
        "hosts_tried",
        "distinct_ssh_host_keys",
    }
    assert (rows["hosts_tried"], rows["distinct_ssh_host_keys"]) == (10, 10)
    assert (rows["early_command", "refused"], rows["early_command", "failed_otherwise"]) == (5, 5)
    passing = dict(zip(list(CASES)[1:], PASSING[1:], strict=True))
    assert {key: count for key, count in rows.items() if count and key[0] in passing} == {
        (case, outcome): 10 for case, outcome in passing.items()
    }

    # Ten small hosts in one seat, one at a time: each is reported terminated before the next launch.
    hosts = taken.hosts
    assert [call.details for call in hosts.calls("launch")] == [{"size": "small", "seat": 1}] * 10
    assert hosts.alive_at_launch == [[]] * 10
    assert hosts.entered
    assert hosts.exited
    assert hosts.asked_before == [0], "asked once, before the first launch, whether ssh keeps a key in memory"
    # The six cases in their order on each host: the early command, the enrolment's attempts, the
    # second enrolment, a pair pushed and a login, a login with a pair never pushed, and the last login.
    for number in range(1, 11):
        assert [call.name for call in hosts.log if call.host == number] == [
            "launch",
            "enrol",
            "wait_running",
            *["enrol"] * 3,
            "enrol",
            "push",
            *["login"] * 3,
            "terminate",
            "wait_terminated",
        ]

    # The host keys were compared in memory: no key and no hash is printed or written, and the
    # record is all the run left in the checkout.
    said = taken.printed + taken.written
    for number in range(1, 11):
        assert hosts.key_of(number).split()[1] not in said
        assert a_hash(f"inference key {number}") not in said
    assert git(checkout, "status", "--porcelain", "--untracked-files=all").split() == ["??", RECORD.as_posix()]


@pytest.mark.parametrize(
    ("plans", "case", "outcome", "distinct"),
    [
        ({"host_3": Plan(early=EnrolCause.SCRIPT_FAILED)}, "early_command", "failed_as_script", 10),
        ({"host_5": Plan(changes=True)}, "enrolment_again", "different", 10),
        ({"host_8": Plan(keeps=math.inf)}, "pushed_key_after_60s", "admitted", 10),
        ({"host_2": Plan(key="shared"), "host_9": Plan(key="shared")}, "", "", 9),
        # An early command that waited and ran is kept apart, and is not what the pass condition says.
        ({"host_1": Plan(early=None)}, "early_command", "ran", 10),
    ],
)
def test_one_host_fails_the_run(checkout: Path, plans: dict[str, Plan], case: str, outcome: str, distinct: int) -> None:
    taken = take(checkout, **plans)
    assert (taken.status, taken.verdict) == (1, "fail")
    rows = taken.rows()
    assert (rows["hosts_tried"], rows["distinct_ssh_host_keys"]) == (10, distinct)
    # The one host is counted under its outcome, and every other case of every host passed.
    passing = set(zip(CASES, PASSING, strict=True))
    failing = {key: count for key, count in rows.items() if len(key) == 2 and count and key not in passing}
    assert failing == ({(case, outcome): 1} if case else {})


EARLY = {
    EnrolCause.SEND_REFUSED: "refused",
    EnrolCause.UNDELIVERABLE: "failed_otherwise",
    EnrolCause.DELIVERY_TIMED_OUT: "failed_otherwise",
    EnrolCause.CANCELLED: "failed_otherwise",
    EnrolCause.SEND_FAILED: "failed_otherwise",
    EnrolCause.OTHER: "failed_otherwise",
    EnrolCause.SCRIPT_FAILED: "failed_as_script",
    EnrolCause.EXECUTION_TIMED_OUT: "failed_as_script",
    EnrolCause.MALFORMED: "failed_as_script",
    EnrolCause.NO_RESULT: "no_result",
    None: "ran",
}


def test_every_cause_has_an_early_outcome() -> None:
    assert set(EARLY) == {*EnrolCause, None}


@pytest.mark.parametrize("cause", EARLY)
def test_the_early_command(checkout: Path, cause: EnrolCause | None) -> None:
    taken = take(checkout, host_4=Plan(early=cause))
    assert taken.rows()["early_command", EARLY[cause]] == (10 if cause is EnrolCause.SEND_REFUSED else 1)
    assert sum(count for key, count in taken.rows().items() if key[0] == "early_command") == 10
    # It is the first thing after the launch call returned, before the script waits for the
    # instance to run, and is read for two minutes at most: a read is given ten seconds, and the
    # module gives it no more than are left of the two minutes (its own tests hold that).
    for number in range(1, 11):
        launch, early, running = [call for call in taken.hosts.log if call.host == number][:3]
        assert (launch.name, early.name, running.name) == ("launch", "enrol", "wait_running")
        assert early.details == {"wait": 120.0, "read_within": 10.0, "state": "pending"}
        assert early.began == launch.began + 2.0
        assert running.began <= early.began + 0.1 + 120.0
    # One whose command had not ended after the two minutes is enrolled afterwards like any other.
    if cause is EnrolCause.NO_RESULT:
        assert taken.outcomes()["enrolment"] == "-"
        assert taken.rows()["enrolment", "two_lines"] == 10


def test_no_early_command_is_sent_to_an_instance_not_reported_pending(checkout: Path) -> None:
    # A launch that EC2 answers with an instance it reports running, or in no state: nothing shows
    # that its agent cannot have registered, so no command is sent to it, the module ends it as the
    # block ends, and the run stops with nothing recorded.
    for answered in ("running", ""):
        taken = take(checkout, host_3=Plan(answered=answered))
        assert (taken.status, taken.written) == (1, "")
        assert [call.name for call in taken.hosts.log if call.host == 3] == ["launch"]
        assert len(taken.hosts.calls("launch")) == 3
        assert taken.hosts.exited
        assert taken.printed.splitlines()[-1] == s14.NOT_PENDING


def test_the_enrolment_is_tried_until_ten_minutes_after_the_launch(checkout: Path) -> None:
    def attempts(taken: Taken, host: int) -> tuple[float, list[Call]]:
        launch, _, _, *later = [call for call in taken.hosts.log if call.host == host]
        return launch.began, [call for call in later if call.name == "enrol"]

    # A host whose agent never registers: an attempt every five seconds from the moment it runs
    # until ten minutes after the launch call, then the last cause. Nothing else is tried on it, it
    # is ended, and the run goes on to the next host.
    taken = take(checkout, host_2=Plan(refused=10**6))
    launched, tried = attempts(taken, 2)
    starts = [call.began for call in tried]
    assert min(later - earlier for earlier, later in itertools.pairwise(starts)) >= 5.0
    assert launched + 590.0 <= starts[-1] < launched + 600.0
    assert len(tried) > 100
    assert taken.outcomes() == {
        "early_command": "-",
        "enrolment": "send_refused",
        "enrolment_again": "not_tried",
        "pushed_key": "not_tried",
        "unpushed_key": "not_tried",
        "pushed_key_after_60s": "not_tried",
    }
    assert not taken.hosts.calls("push", 2)
    assert not taken.hosts.calls("login", 2)
    assert [call.name for call in taken.hosts.log if call.host == 2][-2:] == ["terminate", "wait_terminated"]
    assert (taken.status, taken.verdict, taken.rows()["hosts_tried"]) == (1, "fail", 10)
    assert taken.rows()["distinct_ssh_host_keys"] == 9

    # A host that takes six minutes to run: the instance has what is left of the ten minutes to run,
    # and the enrolment what is left of them then.
    taken = take(checkout, host_3=Plan(runs_after=350.0))
    (launch,), (waited,) = taken.hosts.calls("launch", 3), taken.hosts.calls("wait_running", 3)
    assert waited.began + waited.details["wait"] == pytest.approx(launch.began + 600.0)
    assert taken.rows()["enrolment", "two_lines"] == 10
    assert (taken.status, taken.verdict) == (0, "pass")
    # One that is not running by then is a host all the same, which was launched and gave no
    # enrolment: no attempt is made, the script waits until the instance the module ended is
    # reported terminated, goes on to the seven other hosts, and records a run that failed.
    taken = take(checkout, host_3=Plan(runs_after=601.0))
    assert [call.name for call in taken.hosts.log if call.host == 3] == [
        "launch",
        "enrol",
        "wait_running",
        "terminate",
        "wait_terminated",
    ]
    assert taken.outcomes() == {
        "early_command": "-",
        "enrolment": "no_result",
        "enrolment_again": "not_tried",
        "pushed_key": "not_tried",
        "unpushed_key": "not_tried",
        "pushed_key_after_60s": "not_tried",
    }
    assert taken.hosts.alive_at_launch == [[]] * 10
    rows = taken.rows()
    assert (rows["hosts_tried"], rows["distinct_ssh_host_keys"], rows["enrolment", "two_lines"]) == (10, 9, 9)
    assert (taken.status, taken.verdict) == (1, "fail")
    # An instance that runs elsewhere than the launch asked is a fault of the fixture, not a host:
    # the run stops there and records nothing, so the record is still the run before it.
    recorded = taken.written
    taken = take(checkout, host_3=Plan(placed=False))
    assert (taken.status, taken.written) == (1, recorded)
    assert len(taken.hosts.calls("launch")) == 3

    # A host that answers late, and an attempt is read for 75 seconds: no attempt is read past the
    # ten minutes, so each one's wait is what is left of them when that is less.
    for answers_at, outcome in ((590.0, "two_lines"), (601.0, "no_result"), (None, "no_result")):
        taken = take(checkout, host_6=Plan(refused=0, answers_at=answers_at, send_takes=3.0))
        launched, tried = attempts(taken, 6)
        in_the_case = tried if outcome != "two_lines" else tried[:-1]
        assert [call.details["wait"] for call in in_the_case[:3]] == [75.0] * 3
        assert all(call.began + call.details["wait"] <= launched + 600.0 for call in in_the_case)
        assert in_the_case[-1].details["wait"] < 75.0
        # Two lines that the script holds only after the ten minutes are not counted: the send took
        # three seconds, and the answer came within the attempt's own wait.
        assert taken.rows()["enrolment", outcome] == (10 if outcome == "two_lines" else 1)


def test_the_second_enrolment_and_the_three_logins(checkout: Path) -> None:
    # On a host that does what the design expects: one pair is pushed, once, and logged in with at
    # once; a second pair is never pushed; and the first is used again 70 seconds after its push
    # returned, with no other push. Each login is one of the module's, which opens its own session.
    taken = take(checkout)
    for number in range(1, 11):
        (push,) = taken.hosts.calls("push", number)
        first, unpushed, last = taken.hosts.calls("login", number)
        assert first.details["pair"] == last.details["pair"] == push.details["pair"] != unpushed.details["pair"]
        assert {call.details["command"] for call in (first, unpushed, last)} == {"true"}
        assert first.began == first.details["ssh"] == push.began + 0.5
        assert unpushed.began < push.began + 60.0
        # The last login is asked ten seconds ahead, for its session to be open, and its `ssh`
        # starts at the moment: 70 seconds after the push returned.
        assert last.began == push.began + 0.5 + 60.0
        assert last.details["at"] == last.details["ssh"] == push.began + 0.5 + 70.0

    # What else a host may do, each with the outcomes it gives the cases after the enrolment.
    passing = dict(zip(CASES, PASSING, strict=True))
    for plan, outcomes in (
        (Plan(again=EnrolCause.SCRIPT_FAILED), {"enrolment_again": "failed"}),
        (Plan(again=EnrolCause.NO_RESULT), {"enrolment_again": "failed"}),
        (Plan(keeps=0.0), {"pushed_key": "refused"}),
        # A standing key: the host admits a pair that was never pushed, and the first one for ever.
        (Plan(standing=True), {"unpushed_key": "admitted", "pushed_key_after_60s": "admitted"}),
        (Plan(presents_another=True), dict.fromkeys(list(CASES)[3:], "host_key_changed")),
        (Plan(relays=False), dict.fromkeys(list(CASES)[3:], "not_connected")),
        # A push that Instance Connect does not take: nothing was pushed to try again later.
        (Plan(pushes=False), {"pushed_key": "not_connected", "pushed_key_after_60s": "not_tried"}),
    ):
        taken = take(checkout, host_7=plan)
        expected = {case: "-" if passing[case] == outcome else outcome for case, outcome in (passing | outcomes).items()}
        assert taken.outcomes() == expected
        assert (taken.status, taken.verdict) == (1, "fail")


def test_a_last_login_that_does_not_begin_at_its_moment_is_not_counted(checkout: Path) -> None:
    def last_login(
        unpushed_takes: float = 3.0, keeps: float = 60.0, opens_in: float = 0.0
    ) -> tuple[Taken, float | None]:
        """A run whose seventh host takes that long over its login with the pair never pushed, and
        whose last session takes that long to open: how long after its push returned the `ssh` of
        its last login started, None when no login was made."""
        taken = take(checkout, host_7=Plan(unpushed_takes=unpushed_takes, keeps=keeps, last_opens_in=opens_in))
        (push,) = taken.hosts.calls("push", 7)
        logins = taken.hosts.calls("login", 7)
        return taken, logins[2].details["ssh"] - (push.began + 0.5) if len(logins) == 3 else None

    # A session that takes nine seconds to open was asked for ten seconds ahead: `ssh` starts at 70
    # seconds all the same. A host that keeps a pushed key for 75 seconds admits it then, and does
    # not pass for a refusal it would have given a login nine seconds late.
    for keeps, outcome in ((60.0, "-"), (75.0, "admitted")):
        taken, began = last_login(keeps=keeps, opens_in=9.0)
        assert began == pytest.approx(70.0)
        assert taken.outcomes()["pushed_key_after_60s"] == outcome
        assert taken.verdict == ("pass" if outcome == "-" else "fail")
    # A session slower than that: `ssh` started two seconds late, and what the host answered it,
    # a refusal here, is not counted as the one at 70 seconds.
    taken, began = last_login(keeps=71.0, opens_in=12.0)
    assert began == pytest.approx(72.0)
    assert taken.outcomes()["pushed_key_after_60s"] == "not_tried"
    assert taken.rows()["pushed_key_after_60s", "refused"] == 9
    assert (taken.status, taken.verdict) == (1, "fail")

    # The logins before it ended after the 70 seconds: the last one could only begin late, and a
    # host that refused it then would have said nothing of the key at 70 seconds. So none is made
    # and the host does not pass: not one that keeps a pushed key for 60 seconds, and not one that
    # keeps it for 73, which a login eleven seconds late would have taken for the first.
    for keeps in (60.0, 73.0):
        taken, began = last_login(75.0, keeps)
        assert began is None
        assert taken.outcomes()["pushed_key_after_60s"] == "not_tried"
        assert taken.rows()["pushed_key_after_60s", "refused"] == 9
        assert (taken.status, taken.verdict) == (1, "fail")
    # Within a second of its moment the login is the one at that moment; later than that it is not.
    taken, began = last_login(67.5)
    assert began == pytest.approx(70.5)
    assert (taken.status, taken.verdict) == (0, "pass")
    taken, began = last_login(68.5)
    assert began is None
    assert taken.verdict == "fail"


def one_host(world: World) -> dict[str, str]:
    """The six cases on one host, through the shared module itself."""
    with world.script("S14") as script:
        outcomes, _ = s14.one_host(script, world.clock, world.sleep)
    return outcomes


def test_a_result_that_comes_late_in_its_wait_is_read(programs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def early(ends_at: float) -> dict[str, str]:
        """A host whose command sent too early waits for the agent, and ends with the two lines
        that many seconds after it was sent. Its later commands end at once."""
        world = World(programs)
        read = world.ssm.get_command_invocation

        def answer(**asked: Any) -> dict[str, Any]:
            waits = len(world.ssm.calls("send_command")) == 1 and world.now < ends_at
            world.ssm.reads = [invocation("Pending") if waits else invocation("Success", code=0, output=TWO_LINES)]
            return read(**asked)

        monkeypatch.setattr(world.ssm, "get_command_invocation", answer)
        return one_host(world)

    # The early command is read until its two minutes have passed: two lines that come five seconds
    # before their end are `ran`, and only what comes after them is `no_result`.
    assert early(115.0)["early_command"] == "ran"
    assert early(121.0)["early_command"] == "no_result"

    # An instance that runs four seconds before the ten minutes end is enrolled in those four: the
    # attempt is read for what is left, less than the seconds one read is given.
    world = World(programs)
    world.ec2.reads_before_running = 596
    world.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]
    assert one_host(world)["enrolment"] == "two_lines"


def test_the_last_login_is_judged_by_the_moment_ssh_starts(programs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def last_login(finds_in: float, keeps: float) -> str:
        """The outcome of the last login on a host that keeps a pushed key for `keeps` seconds,
        from a machine that takes `finds_in` seconds to find `ssh` for that login."""
        world, pushed = World(programs), []
        find, run, push = shutil.which, subprocess.run, world.connect.send_ssh_public_key

        def pushing(**asked: Any) -> dict[str, Any]:
            answer = push(**asked)
            pushed.append(world.now)
            return answer

        def which(name: str, *more: Any, **named: Any) -> str | None:
            if name == "ssh" and len(world.ssm.calls("start_session")) == 3:
                world.sleep(finds_in)
            return find(name, *more, **named)

        def ssh(arguments: list[str], **given: Any) -> Any:
            if Path(arguments[0]).name == "ssh" and pushed and world.now - pushed[0] >= keeps:
                world.set(admitted=[])
            return run(arguments, **given)

        with monkeypatch.context() as patched:
            patched.setattr(world.connect, "send_ssh_public_key", pushing)
            patched.setattr(shutil, "which", which)
            patched.setattr(subprocess, "run", ssh)
            return one_host(world)["pushed_key_after_60s"]

    # Finding `ssh` takes nine of the ten seconds the login is asked ahead: `ssh` still starts 70
    # seconds after the push. A host that keeps the key for 75 seconds admits it then, and is not
    # taken for one that refused it, as it would refuse an `ssh` started nine seconds later.
    assert last_login(finds_in=9.0, keeps=75.0) == "admitted"
    assert last_login(finds_in=9.0, keeps=60.0) == "refused"
    # A search slower than that starts `ssh` late, and what the host answered it is not counted.
    assert last_login(finds_in=12.0, keeps=60.0) == "not_tried"


def test_a_run_that_does_not_finish_records_nothing(checkout: Path) -> None:
    # A signal while the fourth host is logged in to: the module ends the host as its block ends,
    # and the script exits as one a signal ended.
    taken = take(checkout, host_4=Plan(interrupted_in="login"))
    assert (taken.status, taken.written) == (128 + signal.SIGINT, "")
    assert taken.hosts.exited
    assert len(taken.hosts.calls("launch")) == 4

    # A signal that comes once the ten hosts are done, while the module ends the last of them as its
    # block ends: the module raises it when it has, and the run is one a signal interrupted.
    taken = take(checkout, host_10=Plan(interrupted_in="ending"))
    assert (taken.status, taken.written) == (128 + signal.SIGTERM, "")
    assert len(taken.hosts.calls("wait_terminated")) == 10
    assert taken.hosts.exited
    assert not (checkout / RECORD).exists()

    # A launch that finds no capacity.
    taken = take(checkout, host_5=Plan(capacity=False))
    assert (taken.status, taken.written) == (1, "")
    assert taken.hosts.exited

    # A host that EC2 does not report terminated: the next one is not launched.
    taken = take(checkout, host_2=Plan(terminates=False))
    assert (taken.status, taken.written) == (1, "")
    assert len(taken.hosts.calls("launch")) == 2
    assert not (checkout / RECORD).exists()

    # An `ssh` that cannot be given a host's key in memory: the module refuses, and nothing is launched.
    taken = run(checkout, Hosts([Plan() for _ in range(10)], old_ssh=True))
    assert (taken.status, taken.written) == (1, "")
    assert taken.hosts.exited
    assert not taken.hosts.log


def test_uncommitted_spikes_stop_the_script(checkout: Path) -> None:
    (checkout / "spikes" / "s14_enrolment.py").write_text("# changed\n", encoding="utf-8")
    taken = take(checkout)
    assert (taken.status, taken.written) == (2, "")
    assert taken.printed.startswith("not started: ")
    assert not taken.hosts.entered
    assert not taken.hosts.log


def test_a_plugin_logging_configuration_stops_the_script(
    checkout: Path, programs: Path, plugin_logging: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The `PATH` is the stand-in programs, then git for the checkout.
    assert GIT is not None
    monkeypatch.setenv("PATH", os.pathsep.join([str(programs), str(Path(GIT).parent)]))
    looks: list[bool] = []
    monkeypatch.setattr(s14, "plugin_logs", lambda: looks.append(s13_hand_off.plugin_logs()) or looks[-1])

    # A configuration made once the run has begun, here during its first launch, is the machine's:
    # the script looked once, before that launch, and the run goes on and is recorded.
    hosts = Hosts([Plan() for _ in range(10)])
    launch = hosts.launch

    def launching(size: str, seat: int) -> Host:
        plugin_logging.write_text('<seelog minlevel="info"/>', encoding="utf-8")
        return launch(size, seat)

    monkeypatch.setattr(hosts, "launch", launching)
    taken = run(checkout, hosts)
    assert (taken.status, taken.verdict) == (0, "pass")
    assert looks == [False]
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message=recorded")
    recorded = (checkout / RECORD).read_text(encoding="utf-8")

    # A configuration that is there when the script starts, whatever it holds: S13's sentence, and
    # the shared module is not entered, so nothing is launched and no record is written.
    plugin_logging.write_text('<seelog minlevel="off"/>', encoding="utf-8")
    taken = take(checkout)
    assert (taken.status, taken.printed) == (2, s13_hand_off.PLUGIN_LOGS)
    assert not taken.hosts.entered
    assert not taken.hosts.log
    assert taken.written == recorded
    assert looks == [False, True]

    # The same through the shared module itself, on a machine whose plugin would be started for each
    # login: no instance is launched, no session is opened and the plugin is never started.
    world = World(programs)
    status = s14.main(
        [],
        checkout=checkout,
        script=lambda spike, **given: hosts_fixture.Script(spike, session=world, **given),
        out=lambda _said: None,
        clock=world.clock,
        sleep=world.sleep,
    )
    assert status == 2
    assert not world.ec2.calls("run_instances")
    assert not world.ssm.calls("start_session")
    assert not world.seen(hosts_fixture.PLUGIN)


def test_the_record_is_the_spikes() -> None:
    record = s14.hosts_record._FORMAT.read((REPO / RECORD).read_text(encoding="utf-8"))[0]
    assert (record["id"], record["pass_condition"]) == (s14.SPIKE.id, s14.SPIKE.pass_condition)


def test_help_needs_no_credentials() -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    asked = subprocess.run(
        [sys.executable, "spikes/s14_enrolment.py", "--help"],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert asked.returncode == 0, asked.stderr
    assert "S14" in asked.stdout
