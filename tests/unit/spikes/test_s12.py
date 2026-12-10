"""Spike S12 (`spikes/s12_launch_to_prompt.py`): the rounds, a launch and its stages, the state a
run resumes from, the verdict of a size and the record.

A stand-in takes the place of the shared module's `Script` and plays launches as they were recorded,
a `Tape` each, on the test's own clock: nothing waits, no client of the SDK is made and nothing is
connected to. The checkout is a temporary git repository and the state folder a temporary one. No
number here is a measurement.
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
import signal
import subprocess
import sys
from dataclasses import dataclass, field, fields
from itertools import pairwise
from pathlib import Path
from typing import Any, Self

import pytest

import hosts_fixture
import s12_launch_to_prompt as s12
from hosts_fixture import Cause, Connection, EnrolCause, Enrolment, Interrupted, LaunchEnded, Outcome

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
    # The connections that run nothing, before the one that does.
    unconnected: int = 0
    # What the command writes, in place of systemd's answer.
    answer: bytes | None = None
    # Whether the host cannot be ended.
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

    def launch(self, size: str, seat: int | None = None, *, first: int = 0) -> hosts_fixture.Host:
        world = self.world
        assert world.current is None, "the hosts of a launch are ended before the next launch"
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

    def wait_running(self, host: hosts_fixture.Host) -> None:
        call = self._call()
        if self.world.cut == len(self.world.calls):
            raise Interrupted(signal.SIGINT)
        self.world.now = call.called + call.tape.running
        if call.tape.cause is not None:
            raise LaunchEnded(call.tape.cause)

    def enrol(self, host: hosts_fixture.Host, wait: float) -> Enrolment:
        world, call = self.world, self._call()
        sent = world.now
        call.sends.append(sent)
        if sent - call.called < call.tape.registers:
            world.now += 0.125
            return Enrolment(sent, None, EnrolCause.SEND_REFUSED)
        delivered = sent + 0.5
        world.now = max(delivered, call.called + call.tape.read)
        assert world.now - sent <= wait
        return Enrolment(sent, delivered, key_hash=HASH, host_key=HOST_KEY)

    def ssh(self, host: hosts_fixture.Host, host_key: str, command: str) -> Connection:
        world, call = self.world, self._call()
        assert (host_key, command) == (HOST_KEY, s12.COMMAND)
        if call.unconnected:
            call.unconnected -= 1
            world.now += 2.0
            return Connection(Outcome.NOT_CONNECTED)
        opened = world.now + 0.25
        world.now = max(opened + 0.25, call.called + call.tape.prompt)
        # The socket unit has listened since the boot, and `sshd`'s own started at this connection.
        since = call.at + call.tape.sshd_up + world.ahead
        said = answer(since, EPOCH + opened + world.ahead) if call.tape.answer is None else call.tape.answer
        return Connection(Outcome.RAN, 0, said, opened)

    def end_hosts(self) -> bool:
        call = self._call()
        self.world.made[call.size] = self.world.made.get(call.size, 0) + 1
        self.world.current = None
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
    # Each launch asks first for the next subnet in turn, in a round and for a size from round to
    # round: every size meets every zone as often.
    turns = [call.first % len(SUBNETS) for call in world.calls]
    assert turns[:6] == [0, 1, 2, 1, 2, 0]
    for index in range(3):
        of_size = turns[index::3]
        assert all((later - earlier) % 3 == 1 for earlier, later in pairwise(of_size))
        assert [of_size.count(subnet) for subnet in range(3)] == [10, 10, 10]

    # No two enrolment attempts of a launch are under five seconds apart, from the moment it runs
    # until the two lines are read, or until the ten minutes have passed.
    for call in world.calls:
        assert call.sends[0] == call.called + call.tape.running
        assert all(later - earlier >= 5 for earlier, later in zip(call.sends, call.sends[1:], strict=False))
    assert {len(call.sends) for call in world.calls} == {3, 119}
    assert all(call.sends[-1] - call.called < 600 for call in world.calls)

    # The seconds from the launch call to each stage, the hosts' clock in `sshd_up` and nowhere else.
    state = json.loads(state_file(tmp_path / "state").read_text())
    assert state["launches"]["small"][0] == PLAYED | {"sshd_up": 15.5, "prompt": 40.0}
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
    assert small["seconds_from_launch_p95", "prompt"] == (59.0, "s")
    assert medium["seconds_from_launch_p95", "prompt"] == (61.0, "s")
    assert small["seconds_from_launch_median", "prompt"] == (40.0, "s")
    for stage, seconds in (PLAYED | {"sshd_up": 15.5}).items():
        if stage != "prompt":
            assert small["seconds_from_launch_median", stage] == small["seconds_from_launch_p95", stage] == (seconds, "s")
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
    assert large["seconds_from_launch_p95", "prompt"] == (30.0 + 0.55 * 570.0, "s")
    assert large["seconds_from_launch_p95", "running"] == (6.0, "s")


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
    assert xlarge["seconds_from_launch_p95", "prompt"] == (30.0, "s")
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
    assert [each.name for each in state_file(folder).parent.iterdir()] == ["s12.json"]

    # Started again a while later, it makes the launch that was cut, and each one after it once.
    world.cut = None
    world.now += 100.0
    again = run(world, checkout, folder)
    assert again.status == 1, again.printed
    assert world.blocks == 2
    (interrupted, *resumed), before = world.calls[7:], world.calls[:7]
    assert (interrupted.size, resumed[0].size) == ("medium", "medium")
    assert [call.size for call in [*before, *resumed]] == ["small", "medium", "large"] * ROUNDS
    # The rounds keep their interval over the interruption.
    starts = [call.at for call in [*before, *resumed][::3]]
    assert all(later - earlier >= INTERVAL for earlier, later in pairwise(starts))
    assert starts[3] - starts[2] == INTERVAL

    # The record is the one the uninterrupted run gave: no launch is counted twice, and none is lost.
    record = record_of(checkout)
    assert [run_of(record, size) for size in state["launches"]] == [run_of(whole, size) for size in state["launches"]]
    assert record["rows"] == whole["rows"]
    for size, launches in (("small", 30), ("medium", 29), ("large", 30)):
        assert rows_of(record, size)["launches", None] == (launches, "count")
    assert rows_of(record, "medium")["capacity_refusals", None] == (1, "count")
    assert rows_of(record, "large")["failed_starts", None] == (1, "count")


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
    tapes = [
        # Two connections run nothing, two seconds each: the third is a second after the second.
        Tape(unconnected=2),
        # The command ran, a second too late.
        Tape(prompt=601.0),
        # No socket unit on the host: `sshd`'s own unit is the one that listens.
        Tape(answer=answer(None, EPOCH + 1000.0 + 2 * INTERVAL + 9.0)),
        # The command's answer holds no time.
        Tape(answer=b's "failed"\nt 0\nand a line of the host\n'),
    ]
    world = World(lambda size, place: tapes[place])
    ran = run(world, checkout, tmp_path / "state", "--sizes", "small")
    # The run stops at the answer it cannot read, and does not count that launch.
    assert (ran.status, ran.printed[-1]) == (1, s12.UNREAD)
    assert len(world.calls) == 4 and world.current is None
    state = json.loads(state_file(tmp_path / "state").read_text())
    assert state["launches"]["small"] == [
        PLAYED | {"session_started": 26.25},
        PLAYED | {"prompt": 600.0},
        PLAYED | {"sshd_up": 9.0},
    ]
    assert (state["failed_starts"], state["rounds_done"]) == ({"small": 1}, 3)


def test_a_host_that_cannot_be_ended_stops_the_run(checkout: Path, tmp_path: Path) -> None:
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


def test_the_stand_in_has_the_shared_module_s_methods() -> None:
    # Each method the spike calls is one of the shared module's, with the arguments it is given.
    for name in ("launch", "wait_running", "enrol", "ssh", "end_hosts"):
        stood, real = (inspect.signature(getattr(script, name)).parameters for script in (Script, hosts_fixture.Script))
        assert set(stood) <= set(real), name
    assert {"clock", "sleep", "out"} <= set(inspect.signature(hosts_fixture.Script).parameters)
    assert {field.name for field in fields(Connection)} >= {"outcome", "output", "opened"}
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
