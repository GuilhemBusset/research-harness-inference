"""Spike S12: the time from the launch call to an authenticated prompt, stage by stage, on each
size offered (agent hosts design, sections 5.2, 12 and 17; evidence E35).

The design's budget for a start, 30 to 50 seconds to a ready host and 2 to 4 more to the prompt, is
arithmetic on other people's measurements of other images. This spike measures it on the fixture
of phase H0. **Pass:** under 60 s at the 95th percentile, over thirty launches of each size spread
over a day. The API's own part is not measured here: section 12 adds it in phase H1.

**How it runs.** On the owner's machine, from a checkout, with the owner's own credentials, through
the spikes' shared module (`spikes/hosts_fixture.py`), which launches, enrols, connects to and ends
each host as the three functions will:

    uv run --locked python spikes/s12_launch_to_prompt.py

The same command resumes a run that was interrupted. It does not start while a file under `spikes/`
holds an uncommitted change (`hosts_record.require_committed`): the run is recorded with the
checkout's commit, the one it started on. When the checkout's `HEAD` is another by the time the
rounds are done, nothing is recorded (`MOVED`): the state is kept, and the same command records it
once that commit is checked out again.

**The sizes** are `DEFAULT_SIZES`, small, medium and large: xlarge is not offered until the owner
raises its maximum (section 4.1). `--sizes` names others, xlarge among them.

**The rounds.** `ROUNDS` rounds, each of one launch of each size, one after another. A round starts,
with the launch call of its first launch, no sooner than `ROUND_SECONDS` after the previous one
started, so that thirty rounds span about a day. Those seconds are elapsed ones, the machine's
monotonic clock's, which no correction of the time of day moves. A run that is started again
cannot count them from the round an earlier run started: the state holds that round's UTC time, and
the time of day may have been corrected while the script was stopped, which nothing tells. So it
makes at once the launches the round that was cut still lacks, and starts the next round the whole
interval after it was itself started: an interruption costs 48 minutes at most, and no round is
early. The UTC time in the state tells when the last round started, and shortens no wait. Every
host is in the first seat. Each launch asks first for the private subnet after the one the launch before it asked
for, the first launch of a round after the last of the round before: the place in the list is the
count of the launches the state holds. With as many sizes as zones, as at the defaults in a region
of three, a size then meets one zone throughout, and the three sizes the three zones.

**A launch** (`measure`) is a host's start as the design has it. From the moment EC2 reports the
instance running, the script sends an enrolment attempt, and the next one no sooner than
`ENROL_EVERY` seconds after the one before was sent, the rate of section 17, until one returns the
two lines. An attempt's invocation is read for `ENROL_WAIT` seconds at most. Then it connects, again
a second later if the command did not run, and runs one fixed command, `COMMAND`. A launch with no
prompt within `READY_TIMEOUT` seconds of the launch call is a failed start: no attempt and no
connection is given longer than what is left of them, a connection pushes no key and asks for no
session once they have passed, and `ssh-keygen` and `ssh` are killed then. Nor is a call to AWS
waited for longer. Each one a start makes, the launch call, the read of the instance's state, the
send of an attempt, the read of its invocation, the push of the key and the request for the session,
is given what is left of them: one that has not answered by then is left to end by itself, in a
thread that keeps nothing from ending (`hosts_fixture.answered_within`), and the launch ends at the
ten minutes, not when the call comes back: as a failed start, whose host is then ended as any
other, unless the call left is the launch call. A
launch the module ends with `capacity_unavailable` is a capacity refusal, and one it ends with
`launch_failed` or `placement_wrong` a launch error: neither gives a sample. A launch call that has
not answered at the ten minutes is one the module ends with `launch_failed`, so a launch error and
not a failed start: no instance is known of it, and the module's ending looks, by the launch ID,
for the one it may have started.

The five seconds between two attempts are counted from the moment the call that sent the first was
made, `Enrolment.sent`, which the module reads as the call begins, in the thread that makes it: an
attempt whose call was made late moves the next one as much.

**Before a launch**, the first of a run too, the script ends every host of the run with
`Script.end_hosts`, which also looks, for the launch grace, for the instance of a launch whose call
never answered, and then waits until EC2 reports each instance it ended terminated, the host an
earlier run left among them. When that leaves something, an instance that could not be ended, a
launch of which no host shows or an instance that is not terminated in time, the launch is still
counted, and the run stops there with `NOT_CLEAN`: the same command, run again, first ends what an
earlier run left and then continues. That holds for the last launch too: a run started again once
the rounds are done still ends first what an earlier run left, and records nothing while a host
is left. The state does not tell whether one is, so that run also asks for the credentials and
the fixture.

**The stages** (`STAGES`), each in seconds from the launch call, on the machine's monotonic clock
unless said:

- `running`: EC2 first reports the instance running;
- `sshd_up`: the UTC time at which the unit that listens on port 22 became active, minus the UTC
  time of the launch call, so the difference between the host's clock and the machine's enters
  this stage and no other. The fixed command reads it on the host from systemd, over D-Bus, as the
  microseconds of `ActiveEnterTimestamp`, for Ubuntu's socket unit, which listens on the port and
  starts `sshd` at the first connection, and for `sshd`'s own unit: the first of the two that is
  active is the one that listens (`active_since`);
- `agent_takes_command`: the first read that showed an enrolment attempt delivered to the agent;
- `enrolment_read`: the two lines read;
- `session_started`: the key pushed and the session opened, for the first time: a connection that
  opened its session and ran nothing reached this stage, and the next one does not move it;
- `prompt`: `ssh` authenticated and the fixed command ran.

Each is the moment the shared module read it, the read that showed the instance running, the read
that held the two lines, the end of `ssh`: not a reading after the call returned, which the module
makes once it has printed the step's line, however long that took. The seconds are kept as the
clocks gave them, and nothing rounds them: not in the state, not before a percentile and not in a
row.

A failed start counts as `READY_TIMEOUT` seconds at each stage it did not reach in that time. Only
the command reads `sshd_up`, so a start that never ran it has 600 there too. One whose command ran
too late and answered keeps the `sshd_up` it read, whatever it is: that stage is on the host's
clock, which the ten minutes of the machine's do not bound. A command that ran in
time and whose answer holds no such time is not a sample of anything: the run stops with `UNREAD`,
the launch is not counted, and the fault is the script's or the image's to repair. That the command
reads the image so is the owner's first launch to show. A command that ended after the ten minutes
is a failed start whatever it answered.

**The state.** A run of a day must survive an interruption. After each launch the script writes its
state to `STATE_FILE` under the owner's state folder, `XDG_STATE_HOME` or else `.local/state` in
the home directory, as a new file renamed over the old one. It refuses a path inside the working
tree: the place the file is renamed to, whatever links lead to its folder, and the file a link of
that name leads to. The file holds the commit, each completed launch's stage seconds by size, the failed starts,
the capacity refusals and the launch errors by size, the rounds done and the UTC time the last
round started, in seconds since 1970: numbers, and no launch ID, instance ID, address or key.
Started again, the script continues with the next launch the state lacks, at the round's interval.
The launch an interruption cut is not counted, and its host is ended by the module, at the block's
end or by the next run's first step. A state file of another commit, of other sizes or that cannot
be read is refused with one sentence of this file: the owner removes it to start over.

**One run at a time.** It is the shared module's rule: before its first launch the module ends
every host whose tag begins with the script's prefix, what an earlier run left, so a second run of
this script, from any state folder, temporary folder or machine, would end the first one's host.
Keeping to one run is the owner's: one checkout, one service. Against a second start from the same
state folder by mistake, a run holds an exclusive lock on `LOCK_FILE`, an empty file beside the
state file, from before it reads the state until it has recorded. The lock ends with the process,
however it ends, and the file stays: a file a run left holds nothing. A second run started
meanwhile on that state folder launches nothing, ends nothing and says so (`ANOTHER_RUN`). The
script adds no other guard: the lock covers no other state folder, temporary folder or machine,
and the module's sweep is what it is for every spike.

**The plugin's own log.** The Session Manager plugin reads a logging configuration of its own when
it starts, and with one it can write a session's address (S13's script, `spikes/s13_hand_off.py`).
The machine the script runs on is the owner's, and the script trusts it. Before its first launch,
once its other start checks have passed and before the shared module's block is entered, it looks
once, with S13's `plugin_logs`: with a configuration there it launches nothing, ends nothing and
prints S13's sentence `PLUGIN_LOGS`, both imported from S13's script unchanged. It does not watch
for a configuration made while the run goes on, and it does not bound what a configuration the
owner wrote makes the plugin do: both are the machine's.

**The record.** When the rounds are done the script writes `docs/measurements/s12.md` with
`hosts_record.record_runs`: one run per size, labelled with the size's name, all of them in the one
step or none, so the record never holds the verdict of some sizes only. A run passes when the size
has `ROUNDS` launches, failed starts among them, whose prompt is under `PASS_BELOW` seconds at the
95th percentile, the row's own value, fails when it has that many and does not, and is pending with the reason
`TOO_FEW` when capacity refusals or launch errors left it fewer. Its rows: for each stage,
`seconds_from_launch_median` and `seconds_from_launch_p95`, labelled `stage`; and the counts
`launches`, `failed_starts`, `capacity_refusals` and `launch_errors`. A percentile is `percentile`
of `spikes/common.py`, so that a spike and a dashboard give one number for the same samples.

**What is printed** (section 10): the shared module's lines, the sentences of this file, S13's
`PLUGIN_LOGS`, and for each launch its round, its size, how it ended and its seconds to the prompt. No ID, address or key, and no line of AWS's.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import secrets
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

REPO = Path(__file__).resolve().parents[1]
# `common` imports two of the services' packages, which are installed nowhere: their roots go on
# the path, as for the tests, since the owner's command sets no `PYTHONPATH`.
for _root in ("common", "reporter"):
    if str(REPO / "services" / _root) not in sys.path:
        sys.path.append(str(REPO / "services" / _root))

import hosts_fixture
import hosts_record
from common import median, percentile
from hosts_fixture import Cause, Outcome
from hosts_record import Row, Run, Spike
from s13_hand_off import PLUGIN_LOGS, plugin_logs

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence

NAME = "s12_launch_to_prompt"
ID = "S12"
# The sizes offered at the defaults (design, section 4.1): xlarge has a default maximum of 0.
DEFAULT_SIZES = ("small", "medium", "large")
ROUNDS = 30
# Seconds from the start of a round to the start of the next, at least: thirty rounds span a day.
ROUND_SECONDS = 48 * 60
# Seconds between two enrolment attempts of a host, at least (section 17), and the seconds an
# attempt's invocation is read for, at most: the shared module's own, for its check.
ENROL_EVERY = hosts_fixture.ENROL_EVERY
ENROL_WAIT = hosts_fixture.ENROL_WAIT
# Seconds from the launch call after which a host with no prompt is a failed start: the design's
# `ready_timeout` (section 17).
READY_TIMEOUT = 600.0
# Seconds to the prompt, at the 95th percentile, under which a size passes (section 12).
PASS_BELOW = 60.0
# The longest pause in the wait for a round: the clock is read again after each.
WAIT_STEP = 60.0

RUNNING, SSHD_UP, AGENT, ENROLMENT, SESSION, PROMPT = STAGES = (
    "running",
    "sshd_up",
    "agent_takes_command",
    "enrolment_read",
    "session_started",
    "prompt",
)

# The one command a launch runs on its host. For each of the two units that may listen on port 22,
# Ubuntu's socket unit and then `sshd`'s own, systemd's state of the unit and the moment it last
# became active, as busctl prints two properties: `s "active"`, then `t` and the microseconds since
# 1970 in UTC. A unit systemd cannot give prints nothing here.
UNITS = ("ssh_2esocket", "ssh_2eservice")
COMMAND = (
    f"for unit in {' '.join(UNITS)}; do busctl get-property org.freedesktop.systemd1"
    ' "/org/freedesktop/systemd1/unit/$unit" org.freedesktop.systemd1.Unit ActiveState ActiveEnterTimestamp; done'
)
_UNIT = re.compile(r'^s "([a-z-]+)"\nt (\d+)$', re.MULTILINE)
ACTIVE = "active"

# How a launch ended.
SAMPLE, FAILED_START, CAPACITY_REFUSAL, LAUNCH_ERROR = "prompt", "failed start", "capacity refusal", "launch error"
# The state's keys: the commit, each completed launch's stage seconds by size, three counts by size,
# the rounds done and the UTC time the last round started.
COUNTS = {FAILED_START: "failed_starts", CAPACITY_REFUSAL: "capacity_refusals", LAUNCH_ERROR: "launch_errors"}
STATE_KEYS = ("commit", "launches", *COUNTS.values(), "rounds_done", "last_round_started")
STATE_FILE = Path("research-harness-inference") / "s12.json"
# The file a run holds its lock on, beside the state file. It is empty, and it stays.
LOCK_FILE = "s12.lock"
STATE_VARIABLE = "XDG_STATE_HOME"

PASS_CONDITION = "Under 60 s at the 95th percentile, over thirty launches of each size spread over a day"
TOO_FEW = "fewer than thirty launches"
SPIKE = Spike(ID, PASS_CONDITION, enumerations={"stage": STAGES}, reasons=(TOO_FEW,))

START_OVER = "Remove it to start over."
IN_TREE = "The state file would be inside the working tree: set XDG_STATE_HOME to a folder outside it."
OTHER_COMMIT = f"The state file is of a run on another commit. {START_OVER}"
OTHER_SIZES = "The state file is of a run of other sizes: name the same sizes, or remove it to start over."
NOT_A_STATE = f"The state file cannot be read as a state of this script. {START_OVER}"
NOT_WRITTEN = "The state file could not be written: the run stops here."
NO_LOCK = "The lock file beside the state file cannot be made or held: nothing is launched."
ANOTHER_RUN = (
    "Another run of this script holds the lock beside the state file, so nothing is launched: wait"
    " until it has ended, or end it."
)
NOT_CLEAN = (
    "A host may be left or is not terminated yet, so nothing more is launched. Run the same command"
    " again: it first ends what an earlier run left, then continues."
)
MOVED = (
    "The checkout's HEAD is no longer the commit the launches ran on, so nothing is recorded. Check"
    " that commit out and run the same command again: the state is kept."
)
UNREAD = (
    "The host's answer held no time for the unit that listens on port 22: the run stops here, and"
    " the launch is not counted."
)
RESUME = "Run the same command again to continue."
BAD_ARGUMENTS = f"{NAME} takes --sizes and one or more of {', '.join(hosts_fixture.SIZES)}, or nothing: see --help."


class Stopped(Exception):
    """A run that does not start or does not go on, by the sentence it prints."""


# The state.


def state_path(environ: Mapping[str, str], checkout: Path) -> Path:
    """Where the state is kept: `STATE_FILE` in the owner's state folder. Refuses a path inside the
    working tree, whatever links lead to it."""
    named = environ.get(STATE_VARIABLE, "")
    # A state folder that is not an absolute path is none (the XDG base directory specification).
    folder = Path(named) if os.path.isabs(named) else Path(environ.get("HOME") or Path.home()) / ".local" / "state"
    path = folder / STATE_FILE
    tree = checkout.resolve()
    # The name the new file is renamed to, in its folder as the links lead to it, and the file that
    # is read when that name is itself a link.
    for place in (path.parent.resolve() / path.name, path.resolve()):
        if place == tree or tree in place.parents:
            raise Stopped(IN_TREE)
    return path


def new_state(commit: str, sizes: Sequence[str]) -> dict[str, Any]:
    """The state of a run that has launched nothing."""
    counts = {key: dict.fromkeys(sizes, 0) for key in COUNTS.values()}
    return {
        "commit": commit,
        "launches": {size: [] for size in sizes},
        **counts,
        "rounds_done": 0,
        "last_round_started": None,
    }


def attempts(state: Mapping[str, Any], size: str) -> int:
    """The launches of a size the state holds, those that gave no sample among them."""
    refused = state[COUNTS[CAPACITY_REFUSAL]][size] + state[COUNTS[LAUNCH_ERROR]][size]
    return len(state["launches"][size]) + refused


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _seconds(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def well_formed(state: Mapping[str, Any]) -> bool:
    """Whether a state is one this script wrote: its keys and no other, numbers where numbers go,
    and each size at the round the state says, or one launch into the next."""
    if set(state) != set(STATE_KEYS):
        return False
    launches, done = state["launches"], state["rounds_done"]
    tables = [state[key] for key in COUNTS.values()]
    if not isinstance(launches, dict) or not all(isinstance(table, dict) for table in tables):
        return False
    sizes = list(launches)
    if not sizes or not set(sizes) <= set(hosts_fixture.SIZES) or any(list(table) != sizes for table in tables):
        return False
    if not all(isinstance(launches[size], list) for size in sizes):
        return False
    whole = all(
        isinstance(sample, dict) and set(sample) == set(STAGES) and all(map(_seconds, sample.values()))
        for size in sizes
        for sample in launches[size]
    )
    if not whole or not all(_count(table[size]) for table in tables for size in sizes):
        return False
    if not _count(done) or done > ROUNDS or not _seconds(state["last_round_started"]):
        return False
    made = [attempts(state, size) for size in sizes]
    # A round that every size has finished is a round done.
    if not all(done <= launched <= done + 1 for launched in made) or min(made) > done:
        return False
    return all(state[COUNTS[FAILED_START]][size] <= len(launches[size]) for size in sizes)


def read_state(path: Path, commit: str, sizes: Sequence[str]) -> dict[str, Any] | None:
    """The state the file holds, None when there is no file, or the refusal of a file of another
    commit, of other sizes or that this script did not write."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise Stopped(NOT_A_STATE) from None
    try:
        state = json.loads(text)
    except ValueError:
        raise Stopped(NOT_A_STATE) from None
    if not isinstance(state, dict):
        raise Stopped(NOT_A_STATE)
    held = state.get("commit")
    if isinstance(held, str) and hosts_record.COMMIT.fullmatch(held) and held != commit:
        raise Stopped(OTHER_COMMIT)
    if held != commit or not well_formed(state):
        raise Stopped(NOT_A_STATE)
    if list(state["launches"]) != list(sizes):
        raise Stopped(OTHER_SIZES)
    return state


@contextmanager
def alone(path: Path) -> Generator[None]:
    """One run at a time from a state folder: the run holds an exclusive lock on `LOCK_FILE`
    beside the state file `path`, whose folder it makes, until it ends, however it does. A second
    one is refused at once. The state file itself is no thing to hold: each write puts a new file
    in its place. The lock file is never removed: a name that is taken away while a run holds it
    would let a third run in."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        held = os.open(path.with_name(LOCK_FILE), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        raise Stopped(NO_LOCK) from None
    try:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stopped(ANOTHER_RUN) from None
        except OSError:
            raise Stopped(NO_LOCK) from None
        yield
    finally:
        os.close(held)


def write_state(path: Path, state: Mapping[str, Any]) -> None:
    """Write the state as a new file, then rename it over the old one: a write that is cut leaves
    the state as it was."""
    beside = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(beside, "x", encoding="utf-8") as file:
            json.dump(state, file, indent=1)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(beside, path)
    except OSError:
        raise Stopped(NOT_WRITTEN) from None
    finally:
        beside.unlink(missing_ok=True)


# A launch.


def active_since(output: bytes) -> float | None:
    """The UTC time, in seconds since 1970, at which the unit that listens on port 22 became active,
    from what the fixed command wrote: the first unit it shows active, with the moment it became
    so. None when it shows none."""
    shown = _UNIT.findall(output.decode("ascii", errors="replace"))
    return next((int(since) / 1e6 for state, since in shown if state == ACTIVE and int(since) > 0), None)


def measure(
    script: Any,
    size: str,
    first: int,
    *,
    clock: Callable[[], float],
    utc: Callable[[], float],
    sleep: Callable[[float], object],
    at: tuple[float, float] | None = None,
) -> tuple[str, dict[str, float] | None]:
    """One launch of `size`, its first attempt in the subnet at the place `first`: how it ended,
    and for a sample and for a failed start the seconds from the launch call to each stage. The
    host is the caller's to end. `at` is the launch call's moment, on the monotonic clock and in
    UTC, when the caller has just read both, as for the launch a round starts with."""
    called, called_utc = (clock(), utc()) if at is None else at
    deadline = called + READY_TIMEOUT
    try:
        # The launch call has the ten minutes, as every call of the start has what is left of them.
        host = script.launch(size, first=first, within=deadline - clock())
        # The instance runs within the module's own wait, and within what is left of the ten minutes.
        wait = min(hosts_fixture.RUNNING_TIMEOUT, deadline - clock())
        # Each stage is the moment the module read it: its line is printed before the call returns.
        reached = {RUNNING: script.wait_running(host, wait, read_within=wait) - called}
    except hosts_fixture.LaunchEnded as ended:
        return (CAPACITY_REFUSAL if ended.cause is Cause.CAPACITY_UNAVAILABLE else LAUNCH_ERROR), None

    # The enrolment: an attempt, and the next no sooner than `ENROL_EVERY` after the call that sent
    # it was made.
    host_key: str | None = None
    send_at = clock()
    while send_at < deadline:
        while (early := send_at - clock()) > 0:
            sleep(early)
        if clock() >= deadline:
            break
        # The attempt's seconds are also its send's and each of its reads': a call that has not
        # answered when they have passed is left, and the attempt ends then.
        wait = min(ENROL_WAIT, deadline - clock())
        enrolment = script.enrol(host, wait, send_within=wait, read_within=wait)
        if enrolment.delivered is not None:
            reached.setdefault(AGENT, enrolment.delivered - called)
        if enrolment.ok and enrolment.ended is not None:
            reached[ENROLMENT] = enrolment.ended - called
            reached.setdefault(AGENT, reached[ENROLMENT])
            host_key = enrolment.host_key
            break
        send_at = enrolment.sent + ENROL_EVERY

    # The connection, again while the command did not run, for what is left of the ten minutes.
    while host_key is not None and (left := deadline - clock()) > 0:
        connection = script.ssh(host, host_key, COMMAND, timeout=left)
        if connection.opened is not None:
            reached.setdefault(SESSION, connection.opened - called)
        if connection.outcome is Outcome.RAN and connection.ended is not None:
            since = active_since(connection.output)
            if since is not None:
                reached[SSHD_UP] = since - called_utc
            reached[PROMPT] = connection.ended - called
            reached.setdefault(SESSION, reached[PROMPT])
            # A command that ended too late is a failed start, whatever it answered.
            if since is None and reached[PROMPT] <= READY_TIMEOUT:
                raise Stopped(UNREAD)
            break
        if (left := deadline - clock()) > 0:
            sleep(min(hosts_fixture.POLL_SECONDS, left))

    if reached.get(PROMPT, math.inf) <= READY_TIMEOUT:
        return SAMPLE, {stage: reached[stage] for stage in STAGES}
    # A failed start: the ten minutes at each stage it did not reach in them, by the machine's clock.
    stages = {stage: min(reached.get(stage, READY_TIMEOUT), READY_TIMEOUT) for stage in STAGES}
    if SSHD_UP in reached:
        # What the command read is on the host's clock, and is kept as it was read.
        stages[SSHD_UP] = reached[SSHD_UP]
    return FAILED_START, stages


# The rounds.


def run(
    script: Any,
    state: dict[str, Any],
    path: Path,
    *,
    clock: Callable[[], float],
    utc: Callable[[], float],
    sleep: Callable[[float], object],
    out: Callable[[str], object],
) -> None:
    """What an earlier run left ended, then the launches the state lacks, each written to the state
    once its host is ended."""
    sizes = list(state["launches"])
    # What an earlier run left, which the block's start ended, is terminated before the first launch.
    if not script.end_hosts():
        raise Stopped(NOT_CLEAN)
    # The reading of the monotonic clock at which the last round started. A round of an earlier run
    # has none, and the seconds since its UTC time are not elapsed ones when the time of day was
    # corrected meanwhile: it counts as started now, the latest it can have been.
    began = None if state["last_round_started"] is None else clock()
    while (done := state["rounds_done"]) < ROUNDS:
        todo = [size for size in sizes if attempts(state, size) == done]
        at: tuple[float, float] | None = None
        if len(todo) == len(sizes):
            # A new round, no sooner than the interval after the last one started: the seconds since
            # then are what is compared, as the monotonic clock gave them.
            if began is not None and (early := began + ROUND_SECONDS - clock()) > 0:
                out(f"round {done + 1} of {ROUNDS} starts in {math.ceil(early / 60)} min")
                while (early := began + ROUND_SECONDS - clock()) > 0:
                    sleep(min(early, WAIT_STEP))
            # The round starts with its first launch call, at these readings of the two clocks.
            began, state["last_round_started"] = at = clock(), utc()
        for size in todo:
            # The next subnet in turn: one further at each launch, from round to round too.
            turn = sum(attempts(state, each) for each in sizes)
            outcome, stages = measure(script, size, turn, clock=clock, utc=utc, sleep=sleep, at=at)
            at = None
            clean = script.end_hosts()
            if stages is not None:
                state["launches"][size].append(stages)
            if outcome != SAMPLE:
                state[COUNTS[outcome]][size] += 1
            if size == todo[-1]:
                state["rounds_done"] = done + 1
            write_state(path, state)
            seconds = f" in {stages[PROMPT]:.1f} s" if outcome == SAMPLE and stages is not None else ""
            out(f"round {done + 1} of {ROUNDS}, {size}: {outcome}{seconds}")
            if not clean:
                raise Stopped(NOT_CLEAN)


# The record.


def verdict_of(state: Mapping[str, Any], size: str) -> tuple[str, str | None, list[Row]]:
    """A size's run: its verdict, the reason of a pending one, and its rows."""
    samples = state["launches"][size]
    rows: list[Row] = []
    at_95: dict[str, float] = {}
    for stage in STAGES if samples else ():
        seconds = [sample[stage] for sample in samples]
        at_95[stage] = percentile(seconds, 95)
        rows.append(Row("seconds_from_launch_median", median(seconds), "s", {"stage": stage}))
        rows.append(Row("seconds_from_launch_p95", at_95[stage], "s", {"stage": stage}))
    rows.append(Row("launches", len(samples), "count"))
    rows.extend(Row(key, state[key][size], "count") for key in COUNTS.values())
    if len(samples) < ROUNDS:
        return "pending", TOO_FEW, rows
    return ("pass" if at_95[PROMPT] < PASS_BELOW else "fail"), None, rows


def record(state: Mapping[str, Any], checkout: Path, out: Callable[[str], object]) -> int:
    """Write one run per size into the record, each with the commit the launches ran on, all in the
    one step: 0 when every size passed, 1 when one failed or is pending, 2 when the checkout is at
    another commit or the record refused the runs, and then none of them is written."""
    commit = state["commit"]
    try:
        moved = hosts_record.head_of(checkout) != commit
    except hosts_record.Refused:
        moved = True
    if moved:
        out(MOVED)
        return 2
    runs = []
    for size in state["launches"]:
        verdict, reason, rows = verdict_of(state, size)
        runs.append(Run(size, verdict, rows, reason))
    try:
        # The writer reads `HEAD` again as it writes, and refuses the runs of another commit.
        hosts_record.record_runs(SPIKE, runs, checkout=checkout, commit=commit)
    except hosts_record.Refused as refusal:
        out(f"not recorded: {refusal}")
        return 2
    for run in runs:
        out(f"{run.label}: {run.verdict}" + (f" ({run.reason})" if run.reason else ""))
    out(f"recorded in {(hosts_record.FOLDER / f'{ID.lower()}.md').as_posix()}")
    return 0 if all(run.verdict == "pass" for run in runs) else 1


# The command.


class Parser(argparse.ArgumentParser):
    """The command's arguments. What it is given and does not take may be anything: the refusal is
    a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{BAD_ARGUMENTS}\n")


def sizes_of(argv: Sequence[str]) -> list[str]:
    """The sizes a run measures, each once, in the order of the design's table."""
    parser = Parser(
        prog=NAME,
        description=(
            "Spike S12: measure the time from the launch call to an authenticated prompt, stage by"
            " stage, in thirty rounds of one launch of each size, a round every 48 minutes, with"
            " your own AWS credentials. Run again after an interruption, it continues. When the"
            " rounds are done it writes docs/measurements/s12.md."
        ),
    )
    parser.add_argument(
        "--sizes",
        nargs="+",
        choices=list(hosts_fixture.SIZES),
        default=list(DEFAULT_SIZES),
        help="the sizes to measure: small, medium and large unless given",
    )
    named = parser.parse_args(argv).sizes
    return [size for size in hosts_fixture.SIZES if size in named]


def main(
    argv: Sequence[str] | None = None,
    *,
    scripts: Callable[..., Any] = hosts_fixture.Script,
    clock: Callable[[], float] = time.monotonic,
    utc: Callable[[], float] = time.time,
    sleep: Callable[[float], object] = time.sleep,
    out: Callable[[str], object] = hosts_fixture.say,
    checkout: Path = hosts_record.REPO,
    environ: Mapping[str, str] = os.environ,
) -> int:
    """End what an earlier run left, run the launches the state lacks, then write the record. 0
    when every size passed, 1 when one did not or the run stopped, 2 when it did not start, the
    plugin's logging configuration among the reasons, or the record refused a run, and 128 plus the
    signal's number for a run that was interrupted."""
    sizes = sizes_of(sys.argv[1:] if argv is None else argv)
    with ExitStack() as held:
        try:
            hosts_record.require_committed(checkout)
            commit = hosts_record.head_of(checkout)
            path = state_path(environ, checkout)
            # From here until the run has recorded, no other run reads or writes this state.
            held.enter_context(alone(path))
            state = read_state(path, commit, sizes) or new_state(commit, sizes)
        except (hosts_record.Refused, Stopped) as refusal:
            out(f"not started: {refusal}")
            return 2
        # The one look of the run at the plugin's own logging configuration, before the block that
        # ends, launches and connects: with one, nothing is launched.
        if plugin_logs():
            out(PLUGIN_LOGS)
            return 2
        # With the rounds done too: the last launch's host may be left, which the state does not
        # tell, and nothing is recorded before it is ended.
        try:
            with scripts(ID, clock=clock, sleep=sleep, out=out) as script:
                run(script, state, path, clock=clock, utc=utc, sleep=sleep, out=out)
        except hosts_fixture.Refused:
            # The shared module has said why.
            return 1
        except Stopped as stopped:
            out(str(stopped))
            return 1
        except hosts_fixture.Interrupted as interrupted:
            out(hosts_fixture.INTERRUPTED)
            out(RESUME)
            return 128 + interrupted.signal
        return record(state, checkout, out)


if __name__ == "__main__":
    sys.exit(main())
