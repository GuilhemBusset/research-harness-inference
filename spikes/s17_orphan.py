"""Spike S17, its second criterion: an instance that no row names is ended within two minutes of its
grace (agent hosts design, sections 5.1 and 12).

Such an instance comes from a launch whose row was taken back before EC2's answer arrived (section
5.1), which no client of the public API can cause. So the owner makes one by hand, as for S12 to
S16, with the shared module's launch (`spikes/hosts_fixture.py`): one small host, tagged with a
launch ID of the module's, `spike-s17-` and 32 hexadecimal digits, which no row of the hosts table
holds. The deployed sweeper (`rhi_hosts.decide`) terminates an instance that no row names once it
is older than `launch_grace_minutes`, counted from EC2's launch time. **Pass:** EC2 reports the
instance shutting down or terminated within that grace and `MARGIN_SECONDS` more of its launch time.

**How it runs.** On the owner's machine, from a checkout, with the owner's own credentials, in phase
H1 before launches are first opened to the class (section 14), when only the canary and the spikes'
students can hold a seat, so that the instance shares no student's network:

    uv run --locked python spikes/s17_orphan.py

It reads the grace from the deployed configuration (`rhi.config.read_ssm`), with the owner's
credentials, before anything is launched. Then it launches the host, and reads the instance's state
every `POLL_SECONDS` seconds until EC2 reports it `shutting-down` or `terminated`. The seconds it
prints are from the instance's launch time, as EC2 reports it, to the read that showed it ended, on
the machine's clock: the sweeper counts the instance's age from the same launch time. A host still
running `LATE_SECONDS` after the bound is terminated by the script itself, and the run fails; when
EC2 does not take that termination, the script says so, since the instance may still be running. When
EC2 never gives the launch time, the bound and the minute are counted from the launch's answer, on
the machine's monotonic clock, and the run fails as well. The shared module ends what is left when
its block ends, after an error and on a signal.

It records nothing: it prints fixed sentences, the step lines of the shared module, outcomes and
seconds. Never an instance ID, an address, a launch ID or a line of AWS's.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

REPO = Path(__file__).resolve().parents[1]
# The configuration's loader and the hosts' settings it parses are installed nowhere: their roots go
# on the path, as for the tests, since the owner's command sets no `PYTHONPATH` (as S12 does).
for _root in (REPO / "src", REPO / "services" / "common"):
    if str(_root) not in sys.path:
        sys.path.append(str(_root))

import hosts_fixture
from hosts_fixture import Host, Interrupted, LaunchEnded
from rhi import config

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

NAME = "s17_orphan"
ID = "S17"
SIZE = "small"
# Seconds between two reads of the instance's state; seconds after the grace by which the sweeper
# must have ended it; seconds after that bound at which the script ends it itself.
POLL_SECONDS = 5.0
MARGIN_SECONDS = 120.0
LATE_SECONDS = 60.0
ENDED = frozenset({"shutting-down", "terminated"})

STARTED = "S17, an instance that no row names: one small host, its launch ID held by no row."
NO_GRACE = "The configuration's parameters could not be read with these credentials: nothing is launched."
NO_HOST = "The launch gave no host: nothing is measured."
PASSED = "verdict: pass"
LATE = "The sweeper ended the instance after the grace and two minutes: the run fails."
TERMINATED = (
    "The instance was still running a minute after the grace and two minutes: the script terminated it,"
    " and the run fails."
)
UNREAD = (
    "EC2 never gave the instance's launch time: the script terminated it at the minute after the bound,"
    " counted from the launch's answer, and the run fails."
)
NOT_TAKEN = (
    "EC2 did not take the script's termination of the instance: it may still be running, end it by hand; the run fails."
)
NO_ARGUMENT = "s17_orphan takes no argument: run it with none, or with --help."


def state_of(ec2: Any, instance: str) -> tuple[str | None, float | None]:
    """The instance's state and its launch time, in seconds since the epoch, as EC2 reports them;
    None for what a read did not give, a read that failed included."""
    try:
        found = ec2.describe_instances(InstanceIds=[instance])
    except hosts_fixture.CALL_ERRORS:
        return None, None
    for reservation in found.get("Reservations") or []:
        for reported in reservation.get("Instances") or []:
            state = (reported.get("State") or {}).get("Name")
            launched = reported.get("LaunchTime")
            at = launched.timestamp() if hasattr(launched, "timestamp") else None
            return (state if isinstance(state, str) else None), at
    return None, None


def watch(
    run: Any,
    host: Host,
    grace_minutes: int,
    *,
    out: Callable[[str], object],
    clock: Callable[[], float],
    wall: Callable[[], float],
    sleep: Callable[[float], object],
) -> bool:
    """Read the instance until EC2 reports it ended, or the script ends it a minute after the bound;
    whether the sweeper ended it within the bound."""
    bound = grace_minutes * 60 + MARGIN_SECONDS
    answered = clock()
    launched_at: float | None = None
    while True:
        state, launched = state_of(run.clients.ec2, host.instance)
        now = wall()
        if launched is not None:
            launched_at = launched
        if launched_at is not None:
            age = now - launched_at
            if state in ENDED:
                out(f"ended: {age:.0f} s after its launch; the bound is {bound:.0f} s")
                if age <= bound:
                    out(PASSED)
                    return True
                out(LATE)
                return False
            if age >= bound + LATE_SECONDS:
                out(TERMINATED if run.terminate(host.instance) else NOT_TAKEN)
                return False
        elif clock() - answered >= bound + LATE_SECONDS:
            out(UNREAD if run.terminate(host.instance) else NOT_TAKEN)
            return False
        sleep(POLL_SECONDS)


class Parser(argparse.ArgumentParser):
    """The command's arguments, of which there are none but `--help`: what it is given and does
    not take is refused with a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{NO_ARGUMENT}\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    script: Callable[..., Any] = hosts_fixture.Script,
    out: Callable[[str], object] = hosts_fixture.say,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Launch the host and watch it end: 0 when the sweeper ended it in time, 1 when it did not or
    no host was launched, 2 when the script did not start, and 128 plus the signal's number for a
    run that was interrupted."""
    Parser(
        prog=NAME,
        description=(
            "Spike S17, second criterion: with your own AWS credentials, launch one small host of the"
            " fixture whose launch ID no row holds, and print the seconds from its launch until EC2"
            " reports it ended by the sweeper. It passes within launch_grace_minutes and two minutes;"
            " a minute later the script terminates the host itself, and the run fails."
        ),
    ).parse_args(sys.argv[1:] if argv is None else argv)
    out(STARTED)
    try:
        with script(ID, out=out, clock=clock, sleep=sleep) as run:
            try:
                grace = config.read_ssm(run.clients.ssm).hosts.launch_grace_minutes
            except config.ConfigError:
                out(NO_GRACE)
                return 2
            host = run.launch(SIZE)
            ended = watch(run, host, grace, out=out, clock=clock, wall=wall, sleep=sleep)
    except hosts_fixture.Refused:
        # The module printed its refusal.
        return 2
    except LaunchEnded:
        out(NO_HOST)
        return 1
    except Interrupted as interrupted:
        out(hosts_fixture.INTERRUPTED)
        return 128 + interrupted.signal
    return 0 if ended else 1


if __name__ == "__main__":
    sys.exit(main())
