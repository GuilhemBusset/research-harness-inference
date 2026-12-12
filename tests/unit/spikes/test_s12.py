"""Spike S12 (`spikes/s12_launch_to_prompt.py`): the rounds, a launch and its stages, the state a
run resumes from, the verdict of a size and the record.

A stand-in takes the place of the shared module's `Script` and plays launches as they were recorded,
a `Tape` each, on the test's own clock: nothing waits, no client of the SDK is made and nothing is
connected to. The plugin's logging configuration is looked for in a temporary folder, never in the
machine's own. Some tests drive the shared module itself, over the stand-ins of its own tests for the
account and for the three programs. The checkout is a temporary git repository and the state folder
a temporary one. No number here is a measurement.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import inspect
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, fields
from itertools import pairwise
from pathlib import Path
from typing import Any, Self

import pytest

import hosts_fixture
import hosts_record
import s12_launch_to_prompt as s12
import s13_hand_off
from common import percentile
from hosts_fixture import Cause, Connection, EnrolCause, Enrolment, Interrupted, LaunchEnded, Outcome

# The account and the three programs, as the shared module's own tests stand in for them.
from test_hosts_fixture import (
    TWO_LINES,
    invocation,
    programs,  # noqa: F401 - a fixture, which pytest finds by its name
)
from test_hosts_fixture import World as Account

REPO = Path(__file__).resolve().parents[3]
RECORD = Path("docs") / "measurements" / "s12.md"
# What the machine's UTC clock reads when its monotonic clock reads zero.
EPOCH = 1_800_000_000.0
ROUNDS, INTERVAL = 30, 48 * 60


def an_id(kind: str, name: str) -> str:
    """A stand-in ID, made when the tests run: it has the shape of EC2's and names nothing."""
    return f"{kind}-" + hashlib.sha256(name.encode()).hexdigest()[:17]


SUBNETS = [an_id("subnet", f"private {zone}") for zone in "abc"]
SEATS = {1: an_id("sg", "seat 1"), 2: an_id("sg", "seat 2")}
HASH = hashlib.sha256(b"a host's inference key").hexdigest()
HOST_KEY = "ssh-ed25519 " + base64.b64encode(
    b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + hashlib.sha256(b"the host").digest()
).decode()


@dataclass(frozen=True)
class Tape:
    """One launch as it was recorded, in seconds from the launch call: EC2 reports it running; the
    agent registers, and an attempt sent before is refused; the two lines are read, half a second
    at least after the send; the unit that listens on port 22 became active, by the host's clock;
    the command ran. Or how it went otherwise."""

    running: float = 6.0
    registers: float = 14.0
    read: float = 20.0
    sshd_up: float = 12.5
    prompt: float = 30.0
    # The cause the launch ends with, and no host.
    cause: Cause | None = None
    # The connections that open their session and run nothing, before the one that does.
    unconnected: int = 0
    # What the command writes, in place of systemd's answer.
    answer: bytes | None = None
    # Whether the connection ends after the seconds it was given, as one that ended at the last of them.
    overruns: bool = False
    # Whether the host cannot be ended, or is not terminated in time.
    left: bool = False


# What the default tape gives, the enrolment sent at 6, 11 and 16 seconds and taken at the third.
PLAYED = {
    "running": 6.0,
    "sshd_up": 12.5,
    "agent_takes_command": 16.5,
    "enrolment_read": 20.0,
    "session_started": 20.25,
    "prompt": 30.0,
}
NEVER = Tape(registers=math.inf)
FAILED_START = {stage: 600.0 for stage in PLAYED} | {"running": 6.0}


def answer(socket: float | None, service: float) -> bytes:
    """What the fixed command writes on a host: for the socket unit and then for `sshd`'s own, the
    unit's state and the UTC time it became active, as busctl prints them."""
    units = [("inactive", 0) if socket is None else ("active", round(socket * 1e6)), ("active", round(service * 1e6))]
    return "".join(f's "{state}"\nt {since}\n' for state, since in units).encode()


@dataclass
class Call:
    """One launch call the stand-in took: its size, the place of its first subnet, the UTC time and
    the clock's reading at the call, and the reading at each enrolment attempt sent."""

    size: str
    first: int
    at: float
    called: float
    tape: Tape
    sends: list[float] = field(default_factory=list)
    unconnected: int = 0


class World:
    """The fixture as the script meets it, and the clock. `tapes` gives the recording of a size's
    launch by its place among that size's launches, `cut` is the launch call, counted from 1, that
    a signal interrupts, and `ahead` the seconds the hosts' clock is ahead of the machine's."""

    def __init__(self, tapes: Any = lambda size, place: Tape()) -> None:
        self.tapes = tapes
        self.now = 1000.0
        self.calls: list[Call] = []
        self.made: dict[str, int] = {}
        self.current: Call | None = None
        # Whether a host an earlier run left is still shutting down.
        self.lingers = False
        self.blocks = 0
        self.cut: int | None = None
        self.ahead = 0.0
        # What a state file must not hold.
        self.identifying: list[str] = [*SUBNETS, *SEATS.values(), HASH, HOST_KEY]

    def clock(self) -> float:
        return self.now

    def utc(self) -> float:
        return EPOCH + self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds

    def script(self, spike: str, **given: Any) -> Script:
        assert spike == "S12"
        assert given["clock"] == self.clock and given["sleep"] == self.sleep
        return Script(self)


class Script:
    """Stands for `hosts_fixture.Script`: the methods the spike calls, and no other."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.fixture = hosts_fixture.Fixture(seats=SEATS, subnets=SUBNETS)

    def __enter__(self) -> Self:
        self.world.blocks += 1
        # What an earlier run left is ended first.
        self.world.current = None
        return self

    def __exit__(self, *_: object) -> None:
        self.world.current = None

    def launch(self, size: str, seat: int | None = None, *, first: int = 0, within: float) -> hosts_fixture.Host:
        world = self.world
        assert world.current is None, "the hosts of a launch are ended before the next launch"
        assert math.isclose(within, 600.0), "the launch call has the ten minutes"
        assert not world.lingers, "nothing is launched while a host an earlier run left is not terminated"
        assert seat is None, "every host is in the same seat, the first"
        place = world.made.get(size, 0)
        call = Call(size, first, world.utc(), world.clock(), world.tapes(size, place))
        call.unconnected = call.tape.unconnected
        world.calls.append(call)
        world.current = call
        world.now += 0.5
        if call.tape.cause in (Cause.CAPACITY_UNAVAILABLE, Cause.LAUNCH_FAILED):
            raise LaunchEnded(call.tape.cause)
        name = f"{size} {len(world.calls)}"
        host = hosts_fixture.Host(
            size=size,
            seat=1,
            launch_id="spike-s12-" + hashlib.sha256(name.encode()).hexdigest()[:32],
            instance=an_id("i", name),
            subnet=SUBNETS[first % len(SUBNETS)],
            group=SEATS[1],
        )
        world.identifying += [host.launch_id, host.instance]
        return host

    def _call(self) -> Call:
        assert self.world.current is not None
        return self.world.current

    def wait_running(self, host: hosts_fixture.Host, wait: float, *, read_within: float) -> float:
        call = self._call()
        # The wait is the module's own, and no read of it is given longer than what is left.
        assert read_within == wait == min(hosts_fixture.RUNNING_TIMEOUT, call.called + 600.0 - self.world.now)
        if self.world.cut == len(self.world.calls):
            raise Interrupted(signal.SIGINT)
        self.world.now = call.called + call.tape.running
        if call.tape.cause is not None:
            raise LaunchEnded(call.tape.cause)
        return self.world.now

    def enrol(self, host: hosts_fixture.Host, wait: float, *, read_within: float, send_within: float) -> Enrolment:
        world, call = self.world, self._call()
        sent = world.now
        # Neither the send nor a read is given longer than the attempt, nor than what is left.
        assert send_within == read_within == wait <= call.called + 600.0 - sent
        call.sends.append(sent)
        if sent - call.called < call.tape.registers:
            world.now += 0.125
            return Enrolment(sent, None, EnrolCause.SEND_REFUSED)
        delivered = sent + 0.5
        world.now = max(delivered, call.called + call.tape.read)
        assert world.now - sent <= wait
        return Enrolment(sent, delivered, key_hash=HASH, host_key=HOST_KEY, ended=world.now)

    def ssh(self, host: hosts_fixture.Host, host_key: str, command: str, *, timeout: float) -> Connection:
        world, call = self.world, self._call()
        assert (host_key, command) == (HOST_KEY, s12.COMMAND)
        # No connection is given longer than what is left of the ten minutes.
        until = world.now + timeout
        assert world.now < until <= call.called + 600.0
        opened = world.now + 0.25
        if call.unconnected:
            call.unconnected -= 1
            world.now = min(world.now + 2.0, until)
            return Connection(Outcome.NOT_CONNECTED, opened=opened)
        ends = max(opened + 0.25, call.called + call.tape.prompt)
        if ends > until and not call.tape.overruns:
            # `ssh` is killed.
            world.now = until
            return Connection(Outcome.NOT_CONNECTED, opened=opened)
        world.now = ends
        # The socket unit has listened since the boot, and `sshd`'s own started at this connection.
        since = call.at + call.tape.sshd_up + world.ahead
        said = answer(since, EPOCH + opened + world.ahead) if call.tape.answer is None else call.tape.answer
        return Connection(Outcome.RAN, 0, said, opened=opened, ended=ends)

    def end_hosts(self) -> bool:
        world, call = self.world, self.world.current
        if call is None:
            # Before the first launch: what an earlier run left.
            return not world.lingers
        world.made[call.size] = world.made.get(call.size, 0) + 1
        world.current = None
        return not call.tape.left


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
    (path / "spikes" / "s12_launch_to_prompt.py").write_text("# the script\n", encoding="utf-8")
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    return path


@pytest.fixture(autouse=True)
def plugin_logging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the plugin of the test's machine reads its logging configuration, the place S13's
    check looks at: no file until a test makes one, and the real machine's folder is never read."""
    path = tmp_path / "plugin" / "seelog.xml"
    path.parent.mkdir()
    monkeypatch.setattr(s13_hand_off, "PLUGIN_LOGGING", path)
    return path


@dataclass
class Ran:
    status: int
    printed: list[str]


def run(world: World, checkout: Path, folder: Path, *arguments: str, environ: dict[str, str] | None = None) -> Ran:
    """One start of the script, as the owner's command: its state under `folder`."""
    printed: list[str] = []
    status = s12.main(
        list(arguments),
        scripts=world.script,
        clock=world.clock,
        utc=world.utc,
        sleep=world.sleep,
        out=printed.append,
        checkout=checkout,
        environ={"XDG_STATE_HOME": str(folder)} if environ is None else environ,
    )
    return Ran(status, printed)


def state_file(folder: Path) -> Path:
    return folder / "research-harness-inference" / "s12.json"


def measurement_format() -> Any:
    """The format's own test, `tests/unit/test_measurements.py`."""
    spec = importlib.util.spec_from_file_location("measurement_format", REPO / "tests/unit/test_measurements.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record_of(checkout: Path) -> dict[str, Any]:
    text = (checkout / RECORD).read_text(encoding="utf-8")
    assert measurement_format().file_problems(text, RECORD.name) == []
    return measurement_format().front_matter(text)


def run_of(record: dict[str, Any], size: str) -> dict[str, Any]:
    (found,) = [each for each in record["runs"] if each["run"] == size]
    return {key: value for key, value in found.items() if key != "date"}


def near(seconds: float) -> Any:
    """A row's value, in seconds, as nothing rounded it: to a microsecond of what was recorded."""
    return (pytest.approx(seconds, rel=0, abs=1e-6), "s")


def rows_of(record: dict[str, Any], size: str) -> dict[tuple[str, str | None], Any]:
    """A size's rows: each value by the row's name and its stage."""
    rows = [row for row in record["rows"] if row["labels"]["run"] == size]
    assert all(set(row["labels"]) <= {"run", "stage"} for row in rows)
    return {(row["name"], row["labels"].get("stage")): (row["value"], row["unit"]) for row in rows}


def prompts(slow: float) -> Any:
    """Thirty recordings of a size whose prompt is at `slow` seconds at the 95th percentile: 40
    seconds, twice `slow`, and once far beyond it."""
    return lambda place: Tape(prompt={5: slow, 12: slow, 20: 200.0}.get(place, 40.0))


def test_a_size_passes_under_60_seconds_at_the_95th_percentile(checkout: Path, tmp_path: Path) -> None:
    # Small is at 59 seconds, medium at 61, and two of large's hosts never enrol.
    by_size = {"small": prompts(59.0), "medium": prompts(61.0), "large": lambda place: NEVER if place in (3, 17) else Tape()}
    world = World(lambda size, place: by_size[size](place))
    world.ahead = 3.0
    ran = run(world, checkout, tmp_path / "state")
    assert ran.status == 1, ran.printed
    assert world.blocks == 1

    # Thirty rounds of one launch of each size offered, one after another: no xlarge.
    assert [call.size for call in world.calls] == ["small", "medium", "large"] * ROUNDS
    # A round starts no sooner than 48 minutes after the one before it started: about a day in all.
    starts = [call.at for call in world.calls[::3]]
    assert all(later - earlier >= INTERVAL for earlier, later in pairwise(starts))
    assert starts[1] - starts[0] == INTERVAL
    # Each launch asks first for the subnet after the one the launch before it asked for, the first
    # of a round too.
    assert [call.first % len(SUBNETS) for call in world.calls] == [0, 1, 2] * ROUNDS

    # No two enrolment attempts of a launch are under five seconds apart, from the moment it runs
    # until the two lines are read, or until the ten minutes have passed.
    for call in world.calls:
        assert call.sends[0] == call.called + call.tape.running
        assert all(later - earlier >= 5 for earlier, later in zip(call.sends, call.sends[1:], strict=False))
    assert {len(call.sends) for call in world.calls} == {3, 119}
    assert all(call.sends[-1] - call.called < 600 for call in world.calls)

    # The seconds from the launch call to each stage, the hosts' clock in `sshd_up` and nowhere else.
    state = json.loads(state_file(tmp_path / "state").read_text())
    assert state["launches"]["small"][0] == pytest.approx(PLAYED | {"sshd_up": 15.5, "prompt": 40.0})
    assert [sample["prompt"] for sample in state["launches"]["medium"]] == [
        by_size["medium"](place).prompt for place in range(ROUNDS)
    ]
    # A failed start has 600 seconds at each stage it did not reach.
    assert state["launches"]["large"][3] == state["launches"]["large"][17] == FAILED_START
    assert state["failed_starts"] == {"small": 0, "medium": 0, "large": 2}
    assert state["rounds_done"] == ROUNDS

    # The record: one run per size, by the size's name.
    record = record_of(checkout)
    head = git(checkout, "rev-parse", "HEAD").strip()
    assert (record["id"], record["verdict"]) == ("S12", "fail")
    # The pass condition is the one the record in the repository holds, which the script writes into.
    kept = measurement_format().front_matter((REPO / RECORD).read_text(encoding="utf-8"))
    assert (kept["id"], kept["pass_condition"]) == ("S12", record["pass_condition"])
    assert [each["run"] for each in record["runs"]] == ["small", "medium", "large"]
    assert run_of(record, "small") == {"run": "small", "commit": head, "verdict": "pass"}
    assert run_of(record, "medium") == {"run": "medium", "commit": head, "verdict": "fail"}
    assert run_of(record, "large") == {"run": "large", "commit": head, "verdict": "fail"}

    small, medium, large = (rows_of(record, size) for size in ("small", "medium", "large"))
    assert small["seconds_from_launch_p95", "prompt"] == near(59.0)
    assert medium["seconds_from_launch_p95", "prompt"] == near(61.0)
    assert small["seconds_from_launch_median", "prompt"] == near(40.0)
    for stage, seconds in (PLAYED | {"sshd_up": 15.5}).items():
        if stage != "prompt":
            assert small["seconds_from_launch_median", stage] == near(seconds)
            assert small["seconds_from_launch_p95", stage] == near(seconds)
    assert {name for name, _ in small} == {
        "seconds_from_launch_median",
        "seconds_from_launch_p95",
        "launches",
        "failed_starts",
        "capacity_refusals",
        "launch_errors",
    }
    assert len(small) == len(medium) == len(large) == 2 * len(PLAYED) + 4
    counts = ("launches", "failed_starts", "capacity_refusals", "launch_errors")
    assert [small[name, None] for name in counts] == [(30, "count"), (0, "count"), (0, "count"), (0, "count")]
    # Two failed starts in thirty: the 95th percentile is between a prompt and 600 seconds.
    assert [large[name, None] for name in counts] == [(30, "count"), (2, "count"), (0, "count"), (0, "count")]
    assert large["seconds_from_launch_p95", "prompt"] == near(30.0 + 0.55 * 570.0)
    assert large["seconds_from_launch_p95", "running"] == near(6.0)


def test_the_seconds_are_as_the_clocks_gave_them(checkout: Path, tmp_path: Path) -> None:
    # Thirty prompts whose 95th percentile is under 60 seconds by a third of a millisecond.
    recorded = [40.0] * 27 + [59.899, 60.082, 200.0]
    at_95 = percentile(recorded, 95)
    assert 59.999 < at_95 < 60.0
    world = World(lambda size, place: Tape(prompt=recorded[place]))
    # The run starts between two milliseconds of the clock.
    world.now += 0.0004
    assert run(world, checkout, tmp_path / "state", "--sizes", "small").status == 0

    # The percentile of the samples is the row and decides the verdict: nothing rounded it to 60.
    record = record_of(checkout)
    assert run_of(record, "small")["verdict"] == "pass"
    value, unit = rows_of(record, "small")["seconds_from_launch_p95", "prompt"]
    assert unit == "s" and value == pytest.approx(at_95, rel=0, abs=1e-8) and value < 60.0
    # Nor is the start of a round rounded: the next one is no sooner than 48 minutes after it.
    starts = [call.called for call in world.calls]
    assert min(later - earlier for earlier, later in pairwise(starts)) >= INTERVAL
    state = json.loads(state_file(tmp_path / "state").read_text())
    assert state["last_round_started"] == world.calls[-1].at


def test_a_size_with_fewer_than_thirty_launches_is_pending(checkout: Path, tmp_path: Path) -> None:
    refused = {
        ("small", 4): Tape(cause=Cause.LAUNCH_FAILED),
        ("small", 9): Tape(cause=Cause.PLACEMENT_WRONG),
        ("xlarge", 0): Tape(cause=Cause.CAPACITY_UNAVAILABLE),
    }
    world = World(lambda size, place: refused.get((size, place), Tape()))
    # The owner names the sizes, xlarge among them: they are measured in the table's order.
    ran = run(world, checkout, tmp_path / "state", "--sizes", "xlarge", "small")
    assert ran.status == 1, ran.printed
    assert [call.size for call in world.calls] == ["small", "xlarge"] * ROUNDS

    record = record_of(checkout)
    assert record["verdict"] == "pending"
    for size in ("small", "xlarge"):
        assert (run_of(record, size)["verdict"], run_of(record, size)["reason"]) == ("pending", "fewer than thirty launches")
    small, xlarge = rows_of(record, "small"), rows_of(record, "xlarge")
    # Twenty-nine launches, each at a prompt in 30 seconds, are no pass.
    assert (xlarge["launches", None], xlarge["capacity_refusals", None]) == ((29, "count"), (1, "count"))
    assert xlarge["seconds_from_launch_p95", "prompt"] == near(30.0)
    assert (small["launches", None], small["launch_errors", None]) == ((28, "count"), (2, "count"))
    assert (small["failed_starts", None], small["capacity_refusals", None]) == ((0, "count"), (0, "count"))


def test_a_run_survives_an_interruption(checkout: Path, tmp_path: Path) -> None:
    def tapes(size: str, place: int) -> Tape:
        if (size, place) == ("medium", 1):
            return Tape(cause=Cause.CAPACITY_UNAVAILABLE)
        if (size, place) == ("large", 4):
            return NEVER
        return Tape(prompt=30.0 + (7 * place + len(size)) % 40)

    # The record of a run that nothing interrupts.
    assert run(World(tapes), checkout, tmp_path / "whole").status == 1
    whole = record_of(checkout)
    (checkout / RECORD).unlink()

    # A signal during the eighth launch, the second of the third round, once seven are in the state.
    world = World(tapes)
    world.cut = 8
    folder = tmp_path / "state"
    cut = run(world, checkout, folder)
    assert cut.status == 128 + signal.SIGINT
    assert len(world.calls) == 8 and not (checkout / RECORD).exists()
    text = state_file(folder).read_text(encoding="utf-8")
    state = json.loads(text)
    assert sum(s12.attempts(state, size) for size in state["launches"]) == 7
    assert (state["rounds_done"], state["last_round_started"]) == (2, world.calls[6].at)

    # The state holds its keys and numbers: the commit and the sizes' and stages' names are its only
    # texts, and nothing of a host is in it.
    def leaves(value: object) -> list[object]:
        if isinstance(value, dict):
            assert set(value) <= {*s12.STATE_KEYS, *hosts_fixture.SIZES, *s12.STAGES}
            return [leaf for each in value.values() for leaf in leaves(each)]
        return [leaf for each in value for leaf in leaves(each)] if isinstance(value, list) else [value]

    assert set(state) == set(s12.STATE_KEYS)
    commit = state.pop("commit")
    assert commit == git(checkout, "rev-parse", "HEAD").strip()
    assert all(type(leaf) in (int, float) for leaf in leaves(state))
    assert len(world.identifying) > 8 and not any(known in text for known in world.identifying)
    assert not re.search(r"spike-|\bi-[0-9a-f]|subnet-|sg-|ssh-|\d+\.\d+\.\d+\.\d+", text)
    # Beside the state, the lock of the run and nothing else: an empty file, which it leaves.
    beside = {each.name: each.stat().st_size for each in state_file(folder).parent.iterdir()}
    assert beside == {"s12.json": len(text.encode()), s12.LOCK_FILE: 0}

    # Started again a while later, it makes the launch that was cut, and each one after it once.
    world.cut = None
    world.now += 100.0
    restarted = world.clock()
    again = run(world, checkout, folder)
    assert again.status == 1, again.printed
    assert world.blocks == 2
    (interrupted, *resumed), before = world.calls[7:], world.calls[:7]
    assert (interrupted.size, resumed[0].size) == ("medium", "medium")
    assert [call.size for call in [*before, *resumed]] == ["small", "medium", "large"] * ROUNDS
    # The launches the round still lacked are made at once. The rounds keep their interval over the
    # interruption: the next one starts 48 minutes after the script was started again.
    assert resumed[0].called == restarted
    starts = [call.called for call in [*before, *resumed][::3]]
    assert all(later - earlier >= INTERVAL for earlier, later in pairwise(starts))
    assert starts[3] - restarted == INTERVAL

    # The record is the one the uninterrupted run gave: no launch is counted twice, and none is lost.
    record = record_of(checkout)
    assert [run_of(record, size) for size in state["launches"]] == [run_of(whole, size) for size in state["launches"]]
    names = [[{key: row[key] for key in ("name", "unit", "labels")} for row in each["rows"]] for each in (record, whole)]
    assert names[0] == names[1]
    assert [row["value"] for row in record["rows"]] == pytest.approx([row["value"] for row in whole["rows"]])
    for size, launches in (("small", 30), ("medium", 29), ("large", 30)):
        assert rows_of(record, size)["launches", None] == (launches, "count")
    assert rows_of(record, "medium")["capacity_refusals", None] == (1, "count")
    assert rows_of(record, "large")["failed_starts", None] == (1, "count")


def test_a_second_run_started_meanwhile_launches_nothing(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(s12, "ROUNDS", 2)
    folder = tmp_path / "state"
    second = World()
    meanwhile: list[Ran] = []

    def tapes(size: str, place: int) -> Tape:
        # While the first run makes a launch, the same command is started again.
        meanwhile.append(run(second, checkout, folder, "--sizes", "small"))
        return Tape()

    first = World(tapes)
    first.cut = 2
    assert run(first, checkout, folder, "--sizes", "small").status == 128 + signal.SIGINT
    # It did not start: it ended no host of the first run's and wrote no state over the first one's.
    assert [(ran.status, ran.printed) for ran in meanwhile] == [(2, [f"not started: {s12.ANOTHER_RUN}"])] * 2
    assert second.blocks == 0 and not second.calls
    state = json.loads(state_file(folder).read_text())
    assert (state["rounds_done"], state["launches"]["small"]) == (1, [PLAYED])
    # The lock is on a file beside the state file, which holds nothing.
    lock = state_file(folder).with_name(s12.LOCK_FILE)
    assert sorted(each.name for each in lock.parent.iterdir()) == ["s12.json", s12.LOCK_FILE]
    assert lock.read_bytes() == b""

    # Once the first run has ended, the same command continues from its state: one round is left.
    again = run(second, checkout, folder, "--sizes", "small")
    assert (again.status, len(second.calls)) == (0, 1)
    state = json.loads(state_file(folder).read_text())
    assert (state["rounds_done"], state["launches"]["small"]) == (2, [PLAYED, PLAYED])

    # A lock file that cannot be made, here a name that is a link: nothing is launched either.
    elsewhere, third = tmp_path / "elsewhere", World()
    state_file(elsewhere).parent.mkdir(parents=True)
    state_file(elsewhere).with_name(s12.LOCK_FILE).symlink_to(tmp_path / "another-file")
    refused = run(third, checkout, elsewhere, "--sizes", "small")
    assert (refused.status, refused.printed, third.blocks) == (2, [f"not started: {s12.NO_LOCK}"], 0)
    assert not (tmp_path / "another-file").exists()


def test_it_launches_nothing_while_the_plugin_has_a_logging_configuration(
    checkout: Path, tmp_path: Path, plugin_logging: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The look and the sentence are S13's own, unchanged.
    assert s12.plugin_logs is s13_hand_off.plugin_logs and s12.PLUGIN_LOGS is s13_hand_off.PLUGIN_LOGS
    monkeypatch.setattr(s12, "ROUNDS", 2)
    worlds: list[World] = []
    looks: list[tuple[int, int]] = []

    def looked() -> bool:
        # What the run had done when it looked: the blocks it entered and the launch calls it made.
        looks.append((worlds[-1].blocks, len(worlds[-1].calls)))
        return s13_hand_off.plugin_logs()

    monkeypatch.setattr(s12, "plugin_logs", looked)

    # A configuration there, whatever it holds: the run enters no block of the shared module, so it
    # ends and launches nothing, writes no state, and says so in S13's sentence.
    plugin_logging.write_text('<seelog minlevel="off"/>')
    worlds.append(World())
    refused = run(worlds[-1], checkout, tmp_path / "state", "--sizes", "small")
    assert (refused.status, refused.printed) == (2, [s13_hand_off.PLUGIN_LOGS])
    assert worlds[-1].blocks == 0 and not worlds[-1].calls
    assert not state_file(tmp_path / "state").exists()
    assert looks == [(0, 0)]

    # The file moved aside, the same command runs: it looked once, before its first launch, and a
    # configuration made while the run goes on is not looked for.
    plugin_logging.unlink()
    looks.clear()

    def tapes(size: str, place: int) -> Tape:
        plugin_logging.write_text("<seelog/>")
        return Tape()

    worlds.append(World(tapes))
    ran = run(worlds[-1], checkout, tmp_path / "state", "--sizes", "small")
    assert (ran.status, len(worlds[-1].calls)) == (0, 2)
    assert looks == [(0, 0)]


def test_a_correction_of_the_time_of_day_moves_no_round(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(s12, "ROUNDS", 3)

    class Corrected(World):
        """The machine's time of day is put twenty minutes forward while the script waits for its
        second round, and an hour back while it waits for its third."""

        correction = 0.0
        corrections = {1: 1200.0, 2: -3600.0}  # noqa: RUF012 - never changed

        def utc(self) -> float:
            return super().utc() + self.correction

        def sleep(self, seconds: float) -> None:
            super().sleep(seconds)
            if seconds == s12.WAIT_STEP:
                self.correction = self.corrections[len(self.calls)]

    world = Corrected()
    assert run(world, checkout, tmp_path / "state", "--sizes", "small").status == 0
    # The rounds are 48 minutes of elapsed time apart, neither sooner nor an hour later.
    starts = [call.called for call in world.calls]
    assert [later - earlier for earlier, later in pairwise(starts)] == [INTERVAL, INTERVAL]
    assert world.correction == -3600.0
    # The state holds the time of day each round started, as the clock then gave it.
    state = json.loads(state_file(tmp_path / "state").read_text())
    assert state["last_round_started"] == world.calls[-1].at == EPOCH + starts[-1] - 3600.0

    class Stopped(Corrected):
        """The script is interrupted as it waits for its second round, and the time of day is two
        hours forward when it is started again."""

        corrections = {1: 7200.0}  # noqa: RUF012 - never changed

        def sleep(self, seconds: float) -> None:
            super().sleep(seconds)
            if self.correction and self.blocks == 1:
                raise Interrupted(signal.SIGINT)

    # By the UTC time the state holds, the interval has long passed. In elapsed time it has not:
    # the second round still starts no sooner than 48 minutes after the first.
    monkeypatch.setattr(s12, "ROUNDS", 2)
    (checkout / RECORD).unlink()
    world = Stopped()
    assert run(world, checkout, tmp_path / "stopped", "--sizes", "small").status == 128 + signal.SIGINT
    assert len(world.calls) == 1 and world.correction == 7200.0
    restarted = world.clock()
    assert run(world, checkout, tmp_path / "stopped", "--sizes", "small").status == 0
    first, second = (call.called for call in world.calls)
    assert restarted - first < 120 and second - restarted == INTERVAL


def test_the_record_holds_every_size_or_none(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The record's prose with a pending front matter, whatever the repository's record holds, and a
    # state whose rounds are done: small passes and large fails.
    path = checkout / RECORD
    path.parent.mkdir(parents=True)
    shutil.copyfile(REPO / RECORD, path)
    lines = path.read_text().splitlines(keepends=True)
    fences = [number for number, line in enumerate(lines) if line.rstrip("\r\n") == "+++"]
    front = f'+++\nid = "S12"\npass_condition = "{s12.PASS_CONDITION}"\nverdict = "pending"\n+++\n'
    path.write_text(front + "".join(lines[fences[1] + 1 :]))
    pending = path.read_bytes()
    commit = git(checkout, "rev-parse", "HEAD").strip()
    state = s12.new_state(commit, ("small", "large"))
    for _ in range(ROUNDS):
        state["launches"]["small"].append(PLAYED)
        state["launches"]["large"].append(PLAYED | {"prompt": 61.0})
    state["rounds_done"] = ROUNDS

    # `HEAD` moves once the script has read it and before the writer does: no size is recorded, and
    # the record keeps the verdict it had, not the pass of the one size.
    head_of, read = hosts_record.head_of, []

    def moving(where: Path) -> str:
        head = head_of(where)
        if not read:
            git(checkout, "commit", "--quiet", "--allow-empty", "--message=second")
        read.append(head)
        return head

    monkeypatch.setattr(hosts_record, "head_of", moving)
    assert s12.record(state, checkout, lambda _: None) == 2
    assert len(read) == 2 and path.read_bytes() == pending

    # On that commit again, both sizes are recorded together, and the record fails.
    git(checkout, "checkout", "--quiet", "--detach", commit)
    assert s12.record(state, checkout, lambda _: None) == 1
    record = record_of(checkout)
    assert record["verdict"] == "fail"
    assert [(each["run"], each["verdict"]) for each in record["runs"]] == [("small", "pass"), ("large", "fail")]


def test_it_does_not_start_on_another_commit_or_with_its_state_in_the_working_tree(
    checkout: Path, tmp_path: Path
) -> None:
    # With no state folder named, the state is under `.local/state` in the home directory.
    world = World()
    world.cut = 2
    home = tmp_path / "home"
    assert run(world, checkout, home, environ={"HOME": str(home)}).status == 128 + signal.SIGINT
    held = state_file(home / ".local" / "state")
    before = held.read_bytes()
    assert json.loads(before)["launches"]["small"] == [PLAYED]

    # A state path inside the working tree, by its name or through a link: nothing is launched.
    (tmp_path / "link").symlink_to(checkout / "docs", target_is_directory=True)
    for folder in (checkout / "state", tmp_path / "link"):
        world = World()
        refused = run(world, checkout, folder)
        assert (refused.status, refused.printed) == (2, [f"not started: {s12.IN_TREE}"])
        assert world.blocks == 0 and not list(checkout.rglob("s12.json"))
    # Nor a name in the working tree that is a link to a file outside it, which the new state would
    # take the place of, nor a name outside it that is a link to a file inside.
    inside, outside = state_file(checkout / "state"), state_file(tmp_path / "elsewhere")
    for name, target in ((inside, tmp_path / "outside.json"), (outside, checkout / "inside.json")):
        name.parent.mkdir(parents=True)
        name.symlink_to(target)
        world = World()
        refused = run(world, checkout, name.parents[1])
        assert (refused.status, refused.printed) == (2, [f"not started: {s12.IN_TREE}"])
        assert world.blocks == 0 and name.is_symlink() and not target.exists()
    inside.unlink()

    # An uncommitted change to a spike script: the start check of the record writer.
    script = checkout / "spikes" / "s12_launch_to_prompt.py"
    script.write_text("# the script, changed\n", encoding="utf-8")
    world = World()
    refused = run(world, checkout, home, environ={"HOME": str(home)})
    assert refused.status == 2 and refused.printed[0].startswith("not started: ")
    assert world.blocks == 0

    # The state of a run on another commit: the owner removes it to start over.
    git(checkout, "commit", "--quiet", "--all", "--message=second")
    for arguments in ((), ("--sizes", "small")):
        world = World()
        refused = run(world, checkout, home, *arguments, environ={"HOME": str(home)})
        assert (refused.status, refused.printed) == (2, [f"not started: {s12.OTHER_COMMIT}"])
        assert world.blocks == 0 and held.read_bytes() == before
    held.unlink()
    world = World()
    world.cut = 2
    assert run(world, checkout, home, environ={"HOME": str(home)}).status == 128 + signal.SIGINT
    # And one of other sizes, or that the script did not write.
    world = World()
    refused = run(world, checkout, home, "--sizes", "small", environ={"HOME": str(home)})
    assert (refused.status, refused.printed, world.blocks) == (2, [f"not started: {s12.OTHER_SIZES}"], 0)
    held.write_text(json.dumps(json.loads(held.read_text()) | {"host": HOST_KEY}))
    refused = run(world, checkout, home, environ={"HOME": str(home)})
    assert (refused.status, refused.printed, world.blocks) == (2, [f"not started: {s12.NOT_A_STATE}"], 0)


def test_a_prompt_is_a_command_that_ran_within_ten_minutes(checkout: Path, tmp_path: Path) -> None:
    unread = b's "failed"\nt 0\nand a line of the host\n'
    tapes = [
        # Two connections open their session and run nothing, two seconds each, and the third runs
        # the command: the session was first opened at the first.
        Tape(unconnected=2),
        # The command would run a second too late: `ssh` is killed when the ten minutes have passed.
        Tape(prompt=601.0),
        # A command that ended after them all the same, with an answer that holds no time.
        Tape(prompt=600.5, overruns=True, answer=unread),
        # One that ended as late on a host whose clock is 700 seconds ahead: what it read is kept.
        Tape(prompt=600.5, overruns=True, sshd_up=712.5),
        # No connection runs the command: the session was opened, and there is no prompt.
        Tape(unconnected=10**6),
        # No socket unit on the host: `sshd`'s own unit is the one that listens.
        Tape(answer=answer(None, EPOCH + 1000.0 + 5 * INTERVAL + 9.0)),
        # The command ran in time, and its answer holds no time.
        Tape(answer=unread),
    ]
    world = World(lambda size, place: tapes[place])
    ran = run(world, checkout, tmp_path / "state", "--sizes", "small")
    # The run stops at the answer it cannot read, and does not count that launch.
    assert (ran.status, ran.printed[-1]) == (1, s12.UNREAD)
    assert len(world.calls) == 7 and world.current is None
    state = json.loads(state_file(tmp_path / "state").read_text())
    # A failed start keeps the stages it reached: only the command reads `sshd_up`, on the host's
    # clock, and the ten minutes of the machine's do not bound what it read.
    no_prompt = PLAYED | {"sshd_up": 600.0, "prompt": 600.0}
    assert state["launches"]["small"] == [
        PLAYED,
        no_prompt,
        no_prompt,
        pytest.approx(no_prompt | {"sshd_up": 712.5}),
        no_prompt,
        pytest.approx(PLAYED | {"sshd_up": 9.0}),
    ]
    assert (state["failed_starts"], state["rounds_done"]) == ({"small": 4}, 6)


def test_a_host_that_cannot_be_ended_stops_the_run(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second launch never answered, and no host of it shows: the ending says something is left.
    tapes = {("medium", 0): Tape(cause=Cause.LAUNCH_FAILED, left=True)}
    world = World(lambda size, place: tapes.get((size, place), Tape()))
    stopped = run(world, checkout, tmp_path / "state")
    assert (stopped.status, stopped.printed[-1]) == (1, s12.NOT_CLEAN)
    # Nothing more is launched, and the launch is counted.
    assert [call.size for call in world.calls] == ["small", "medium"]
    state = json.loads(state_file(tmp_path / "state").read_text())
    assert (state["launch_errors"]["medium"], len(state["launches"]["small"])) == (1, 1)

    # The same command continues with the next launch, once the module has ended what was left.
    world.cut = 4
    assert run(world, checkout, tmp_path / "state").status == 128 + signal.SIGINT
    assert [call.size for call in world.calls] == ["small", "medium", "large", "small"]

    # The host of the launch that was cut is ended at the next start, and nothing is launched until
    # it is terminated.
    world.lingers = True
    stopped = run(world, checkout, tmp_path / "state")
    assert (stopped.status, stopped.printed[-1], len(world.calls)) == (1, s12.NOT_CLEAN, 4)

    # The host of the last launch of all: the rounds are done, and nothing is recorded while it is
    # left. The same command ends it first, and then records.
    monkeypatch.setattr(s12, "ROUNDS", 1)
    world = World(lambda size, place: Tape(left=True))
    for lingers in (False, True):
        stopped = run(world, checkout, tmp_path / "last", "--sizes", "small")
        assert (stopped.status, stopped.printed[-1], len(world.calls)) == (1, s12.NOT_CLEAN, 1)
        assert json.loads(state_file(tmp_path / "last").read_text())["rounds_done"] == 1
        assert not (checkout / RECORD).exists()
        world.lingers = True
    world.lingers = False
    assert run(world, checkout, tmp_path / "last", "--sizes", "small").status == 0
    assert (world.blocks, len(world.calls)) == (3, 1)
    assert run_of(record_of(checkout), "small")["verdict"] == "pass"


def test_a_run_is_recorded_with_the_commit_it_ran_on(checkout: Path, tmp_path: Path) -> None:
    first = git(checkout, "rev-parse", "HEAD").strip()

    def tapes(size: str, place: int) -> Tape:
        # The checkout moves to another commit during the last launch.
        if place == ROUNDS - 1:
            git(checkout, "commit", "--quiet", "--allow-empty", "--message=second")
        return Tape()

    moved = run(World(tapes), checkout, tmp_path / "state", "--sizes", "small")
    assert (moved.status, moved.printed[-1]) == (2, s12.MOVED)
    assert not (checkout / RECORD).exists()
    # The state is kept: on that commit again, the same command records the run and launches
    # nothing. It still ends first what the last launch may have left.
    git(checkout, "checkout", "--quiet", "--detach", first)
    world = World()
    assert run(world, checkout, tmp_path / "state", "--sizes", "small").status == 0
    assert world.blocks == 1 and not world.calls
    assert run_of(record_of(checkout), "small") == {"run": "small", "commit": first, "verdict": "pass"}


def test_the_launches_go_through_the_shared_module(
    programs: Path,  # noqa: F811 - the fixture of that name
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = Account(programs)
    # The host answers the fixed command, and an instance shuts down for half a minute.
    account.set(output=answer(EPOCH + 4.0, EPOCH + 9.0).decode())
    account.ec2.terminates_after = 30.0
    launch, found = account.ec2.run_instances, []

    def run_instances(**parameters: Any) -> dict[str, Any]:
        found.append([instance["State"]["Name"] for instance in account.ec2.instances.values()])
        return launch(**parameters)

    monkeypatch.setattr(account.ec2, "run_instances", run_instances)
    monkeypatch.setattr(s12, "ROUNDS", 1)
    state = s12.new_state("a" * 40, ("small", "medium"))
    path = tmp_path / "s12.json"
    with account.script("S12") as script:
        s12.run(
            script,
            state,
            path,
            clock=account.clock,
            utc=lambda: EPOCH + account.now,
            sleep=account.sleep,
            out=lambda _: None,
        )
    # The first host was terminated, and not only asked to end, when the second was launched.
    assert found == [[], ["terminated"]]
    asked = account.ec2.calls("run_instances")
    assert [call["InstanceType"] for call in asked] == ["m7i-flex.large", "m7i-flex.xlarge"]
    assert [call["NetworkInterfaces"][0]["SubnetId"] for call in asked] == script.fixture.subnets[:2]
    # Each ran the fixed command over `ssh`, and has its six stages in the state.
    assert [seen["arguments"][-1] for seen in account.seen("ssh")] == [s12.COMMAND] * 2
    held = json.loads(path.read_text())
    assert [set(sample) for size in ("small", "medium") for sample in held["launches"][size]] == [set(s12.STAGES)] * 2
    assert held["launches"]["small"][0]["sshd_up"] == pytest.approx(4.0)
    assert held["rounds_done"] == 1 and held["failed_starts"] == {"small": 0, "medium": 0}


def started(account: Account, checkout: Path, folder: Path) -> Ran:
    """One start of the script on the shared module itself, for one round of small hosts."""
    printed: list[str] = []
    status = s12.main(
        ["--sizes", "small"],
        scripts=lambda spike, **given: hosts_fixture.Script(spike, session=account, **given),
        clock=account.clock,
        utc=lambda: EPOCH + account.now,
        sleep=account.sleep,
        out=printed.append,
        checkout=checkout,
        environ={"XDG_STATE_HOME": str(folder)},
    )
    return Ran(status, printed)


@pytest.fixture
def account(
    checkout: Path,
    programs: Path,  # noqa: F811 - the fixture of that name
    monkeypatch: pytest.MonkeyPatch,
) -> Account:
    """The account and the three programs, with git beside them for the record writer, a host that
    answers the fixed command, and a run of one round."""
    git_program = shutil.which("git", path=os.defpath)
    assert git_program is not None
    world = Account(programs)
    (programs / "git").symlink_to(git_program)
    world.set(output=answer(EPOCH + 1.0, EPOCH + 2.0).decode())
    monkeypatch.setattr(s12, "ROUNDS", 1)
    return world


def test_the_host_of_the_last_launch_is_ended_before_the_record_is_written(
    account: Account, checkout: Path, tmp_path: Path
) -> None:
    # EC2 takes no termination: the last launch's host is left, and the run stops with its rounds done.
    account.ec2.failing_terminations = 10**6
    stopped = started(account, checkout, tmp_path / "state")
    assert (stopped.status, stopped.printed[-1]) == (1, s12.NOT_CLEAN)
    assert len(account.ec2.alive()) == 1 and not (checkout / RECORD).exists()
    assert json.loads(state_file(tmp_path / "state").read_text())["rounds_done"] == 1
    # Once it does, the same command ends that host, launches nothing, and only then records.
    account.ec2.failing_terminations = 0
    again = started(account, checkout, tmp_path / "state")
    assert again.status == 0, again.printed
    assert not account.ec2.alive() and len(account.ec2.calls("run_instances")) == 1
    assert {instance["State"]["Name"] for instance in account.ec2.instances.values()} == {"terminated"}
    assert run_of(record_of(checkout), "small")["verdict"] == "pass"


def test_the_host_of_a_launch_a_signal_cut_is_terminated_before_the_next_launch(
    account: Account, checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ctrl-C during the launch call, which the module makes in a thread of its own, where it goes
    # on: EC2 takes it 100 seconds later, and shows the instance it started 110 seconds after that.
    account.ec2.shown_after = 110.0
    released, others = threading.Event(), set(threading.enumerate())
    launch, pause, found = account.ec2.run_instances, account.sleep, []

    def cut(**parameters: Any) -> dict[str, Any]:
        os.kill(os.getpid(), signal.SIGINT)
        released.wait(30.0)
        return launch(**parameters)

    def sleep(seconds: float) -> None:
        pause(seconds)
        if account.now >= 100.0 and not released.is_set():
            released.set()
            for left in set(threading.enumerate()) - others:
                left.join(30.0)

    def run_instances(**parameters: Any) -> dict[str, Any]:
        found.append([instance["State"]["Name"] for instance in account.ec2.instances.values()])
        return launch(**parameters)

    monkeypatch.setattr(account.ec2, "run_instances", cut)
    monkeypatch.setattr(account, "sleep", sleep)
    assert started(account, checkout, tmp_path / "state").status == 128 + signal.SIGINT
    # The launch that was cut is not counted. Started again at once, the script launches when the
    # host of that launch is terminated, and not while it is pending and not shown yet.
    assert not state_file(tmp_path / "state").exists()
    monkeypatch.setattr(account.ec2, "run_instances", run_instances)
    account.ec2.shown_after = 0.0
    assert started(account, checkout, tmp_path / "state").status == 0
    assert found == [["terminated"]]
    assert len(json.loads(state_file(tmp_path / "state").read_text())["launches"]["small"]) == 1


def test_a_stage_is_timed_when_it_is_reached_not_when_its_line_is_printed(
    programs: Path,  # noqa: F811 - the fixture of that name
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def measured(slow: str | None = None, change: Any = None) -> tuple[str, dict[str, float] | None, Account]:
        """One launch through the shared module, on an output that takes two seconds to take a
        line that begins as `slow` does."""
        account = Account(programs)
        account.set(output=answer(EPOCH + 4.0, EPOCH + 9.0).decode())
        if change is not None:
            change(account)

        def out(line: str) -> None:
            if slow is not None and line.startswith(slow):
                account.sleep(2.0)

        with hosts_fixture.Script("S12", session=account, clock=account.clock, sleep=account.sleep, out=out) as script:
            outcome, stages = s12.measure(
                script, "small", 0, clock=account.clock, utc=lambda: EPOCH + account.now, sleep=account.sleep
            )
        return outcome, stages, account

    outcome, quick, _ = measured()
    assert outcome == s12.SAMPLE and quick is not None
    assert (quick["running"], quick["agent_takes_command"], quick["enrolment_read"]) == (2.0, 4.0, 5.0)
    # A line that is slow to print moves no stage that was reached before it was printed.
    for line, reached in (("running:", 1), ("enrol:", 3), ("connect:", 5)):
        outcome, slow, _ = measured(line)
        assert outcome == s12.SAMPLE and slow is not None
        stages = [stage for stage in s12.STAGES if stage != "sshd_up"][:reached]
        assert {stage: slow[stage] for stage in stages} == {stage: quick[stage] for stage in stages}

    # The session is started when it is opened: the four seconds the machine then takes over the
    # proxy command are in the prompt, and not in that stage.
    proxy_command = hosts_fixture.proxy_command

    def slow_proxy(account: Account) -> None:
        def made(region: str) -> str:
            account.sleep(4.0)
            return proxy_command(region)

        patch.setattr(hosts_fixture, "proxy_command", made)

    with monkeypatch.context() as patch:
        outcome, slow, _ = measured(change=slow_proxy)
    assert outcome == s12.SAMPLE and slow is not None
    assert slow["session_started"] == quick["session_started"] == quick["enrolment_read"]
    assert slow["prompt"] == quick["prompt"] + 4.0

    # A command that ran a second before the ten minutes were over is a prompt, however long its
    # line took to print.
    def late_session(account: Account) -> None:
        account.ssm.during["start_session"] = lambda: account.sleep(599.0 - account.now)

    outcome, stages, _ = measured("connect:", late_session)
    assert outcome == s12.SAMPLE and stages is not None and stages["prompt"] == 599.0

    # A key whose push ends after them: the start has failed, and no session is asked for.
    def late_push(account: Account) -> None:
        push = account.connect.send_ssh_public_key

        def slow_push(**asked: Any) -> dict[str, Any]:
            account.sleep(601.0 - account.now)
            return push(**asked)

        monkeypatch.setattr(account.connect, "send_ssh_public_key", slow_push)
        account.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]

    outcome, stages, account = measured(change=late_push)
    assert outcome == s12.FAILED_START and stages is not None
    assert (stages["enrolment_read"], stages["session_started"], stages["prompt"]) == (2.0, 600.0, 600.0)
    assert not account.ssm.calls("start_session") and not account.seen("ssh")


@pytest.mark.parametrize(
    ("client", "operation"),
    [
        ("ec2", "run_instances"),
        ("ssm", "send_command"),
        ("ssm", "get_command_invocation"),
        ("connect", "send_ssh_public_key"),
        ("ssm", "start_session"),
    ],
)
def test_a_call_that_does_not_answer_does_not_keep_a_failed_start_waiting(
    programs: Path,  # noqa: F811 - the fixture of that name
    monkeypatch: pytest.MonkeyPatch,
    client: str,
    operation: str,
) -> None:
    # Through the shared module and on the machine's own clock: the ten minutes are one second
    # here, and one call of the start is taken by the service, whose answer does not come until
    # the test lets it.
    account = Account(programs)
    account.ec2.reads_before_running = account.ec2.reads_before_terminated = 0
    account.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]
    asked, released = threading.Event(), threading.Event()
    answers = getattr(getattr(account, client), operation)

    def hung(**given: Any) -> Any:
        answer = answers(**given)
        asked.set()
        released.wait(30.0)
        return answer

    monkeypatch.setattr(getattr(account, client), operation, hung)
    monkeypatch.setattr(s12, "READY_TIMEOUT", 1.0)
    others = set(threading.enumerate())
    try:
        with hosts_fixture.Script("S12", session=account, out=lambda _: None) as script:
            began = time.monotonic()
            outcome, stages = s12.measure(script, "small", 0, clock=time.monotonic, utc=time.time, sleep=time.sleep)
            took = time.monotonic() - began
            # The launch is a failed start when its seconds are over, not when the call comes back,
            # and its host is ended while the call is still out.
            assert asked.is_set() and not released.is_set()
            if operation == "run_instances":
                # The launch call itself: the module ended the launch, which gives no sample, and
                # its ending finds the instance the call started, of which the script has no ID.
                assert (outcome, stages) == (s12.LAUNCH_ERROR, None)
                assert len(account.ec2.alive()) == 1
            else:
                assert outcome == s12.FAILED_START and stages is not None and stages["prompt"] == 1.0
            assert 1.0 <= took < 3.0
            assert script.end_hosts() and not account.ec2.alive()
    finally:
        released.set()
        # The call that was left ends now: it is not running when the next test begins.
        for left in set(threading.enumerate()) - others:
            left.join(30.0)


def test_the_making_of_a_key_pair_does_not_keep_a_failed_start_waiting(
    programs: Path,  # noqa: F811 - the fixture of that name
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As above, with an `ssh-keygen` that does not end: it has what is left of the one second.
    account = Account(programs)
    account.ec2.reads_before_running = account.ec2.reads_before_terminated = 0
    account.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]
    started = programs.parent / "keygen-started"
    (programs / "ssh-keygen").write_text(
        f"#!/bin/sh\n: > '{started}'\nexec '{sys.executable}' -I -S -c 'import time; time.sleep(30)'\n"
    )
    monkeypatch.setattr(s12, "READY_TIMEOUT", 1.0)
    with hosts_fixture.Script("S12", session=account, out=lambda _: None) as script:
        began = time.monotonic()
        outcome, stages = s12.measure(script, "small", 0, clock=time.monotonic, utc=time.time, sleep=time.sleep)
        took = time.monotonic() - began
        assert started.exists()
        # The two lines were read, and no key was pushed: the start failed at its second.
        assert outcome == s12.FAILED_START and stages is not None
        assert stages["enrolment_read"] < 1.0 and (stages["session_started"], stages["prompt"]) == (1.0, 1.0)
        assert 1.0 <= took < 3.0 and not account.connect.pushed
        assert script.end_hosts() and not account.ec2.alive()


def test_two_attempts_are_five_seconds_apart_as_their_calls_were_made(
    programs: Path,  # noqa: F811 - the fixture of that name
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Through the shared module: a send is made in a thread of its own, which here starts late, by
    # the seconds of `late` in turn. The agent never registers, so every attempt is refused.
    account = Account(programs)
    account.ec2.reads_before_running = 0
    late, made, running = [1.0, 0.0, 2.5, 0.0, 0.5], [], []
    wait_for = hosts_fixture.answered_within

    def send_command(**_asked: Any) -> Any:
        made.append(account.now)
        raise hosts_fixture.ClientError({"Error": {"Code": "InvalidInstanceId"}}, "SendCommand")

    def starting_late(call: Any, seconds: float) -> Any:
        # Once the instance runs, the calls of this start are its sends: none is ever taken.
        if running and late:
            account.sleep(late.pop(0))
        return wait_for(call, seconds)

    def out(line: str) -> None:
        if line.startswith("running:"):
            running.append(line)

    monkeypatch.setattr(account.ssm, "send_command", send_command)
    monkeypatch.setattr(hosts_fixture, "answered_within", starting_late)
    monkeypatch.setattr(s12, "READY_TIMEOUT", 30.0)
    with hosts_fixture.Script("S12", session=account, clock=account.clock, sleep=account.sleep, out=out) as script:
        outcome, _ = s12.measure(
            script, "small", 0, clock=account.clock, utc=lambda: EPOCH + account.now, sleep=account.sleep
        )
    assert outcome == s12.FAILED_START and len(made) >= 5
    # Each call was made five seconds after the one before was, and no sooner, however late that was.
    assert [after - before for before, after in pairwise(made)][:4] == [5.0, 7.5, 5.0, 5.5]
    assert all(after - before >= 5.0 for before, after in pairwise(made))


def test_the_stand_in_has_the_shared_module_s_methods() -> None:
    # Each method the spike calls is one of the shared module's, with the arguments it is given.
    for name in ("launch", "wait_running", "enrol", "ssh", "end_hosts"):
        stood, real = (inspect.signature(getattr(script, name)).parameters for script in (Script, hosts_fixture.Script))
        assert set(stood) <= set(real), name
    assert {"clock", "sleep", "out"} <= set(inspect.signature(hosts_fixture.Script).parameters)
    assert {field.name for field in fields(Connection)} >= {"outcome", "output", "opened", "ended"}
    assert {field.name for field in fields(Enrolment)} >= {"sent", "delivered", "host_key", "ended"}
    # The answer of the fixed command, as the script reads it: the first unit that is active.
    assert s12.active_since(answer(1.5, 9.0)) == 1.5
    assert s12.active_since(answer(None, 9.0)) == 9.0
    assert s12.active_since(b"") is None


def test_help_needs_no_credentials() -> None:
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("AWS_") and name != "PYTHONPATH"
    }
    asked = subprocess.run(
        [sys.executable, "spikes/s12_launch_to_prompt.py", "--help"],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert asked.returncode == 0, asked.stderr
    assert "--sizes" in asked.stdout
