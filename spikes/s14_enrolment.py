"""Spike S14: the enrolment's two lines, a command sent too early, and the pushed key's sixty
seconds (agent hosts design, sections 4.3, 5.1, 6.1, 10 and 12; evidence E36 and E43).

The spike asks four things of the baked image, on ten hosts: does a host answer the enrolment
command with exactly the two lines, and with the same two when asked again; what does a command
meet that is sent before the agent has registered; does `sshd` admit a key pushed for `ubuntu`, and
refuse a new login with it after 60 seconds, with no standing key and no connection kept open to
reuse; does each host have its own SSH host key. **Pass:** each, on ten hosts; a command sent too
early is refused or fails in a way the host issuer can tell from a failure of the script.

**How it runs.** The owner runs it from a checkout, with their own credentials, against the fixture
the pipeline deployed:

    uv run --locked python spikes/s14_enrolment.py

It launches `HOSTS` hosts of the size `SIZE` in the seat `SEAT`, one after another, through the
spikes' shared module (`hosts_fixture`), so that the run needs the vCPUs of one small host. Each
host is terminated, and reported terminated by EC2, before the next is launched: a host that EC2
does not report terminated within the module's wait stops the run. It does not start while a file
under `spikes/` holds an uncommitted change (`hosts_record.require_committed`), since the run is
recorded with the checkout's commit. Nor does it launch anything with an `ssh` that does not know
the option `KnownHostsCommand`, as OpenSSH before 8.5 (`Script.require_keys_in_memory`): its logins
give `ssh` the host's key with that option, so that no host key is written to a file. Ten hosts
take about forty minutes, an estimate.

**The cases**, on each host in this order, each with one outcome of its list in `CASES`:

1. `early_command`: one enrolment command, sent as soon as the launch call returns and before the
   script waits for the instance to run, while EC2 reports the instance pending, so that its agent
   cannot have registered, and read until it ends or `EARLY_WAIT` seconds have passed. It is read
   until then, and the next case begins by then, whatever a read of the invocation does: one read
   is given `READ_WITHIN` seconds, or what is left of the `EARLY_WAIT` when that is less, and one
   that has not answered within them is left. What EC2 reports is the state its answer to the
   launch holds: the command is sent only when that is pending. The module's cause gives the outcome (`EARLY`): `refused` for a send that Run Command
   refused; `failed_otherwise` for an end the host issuer can tell from the script's;
   `failed_as_script` for an end it cannot; `ran` for a command that waited for the agent and gave
   the two lines; `no_result` for none within the wait.
2. `enrolment`: from the moment EC2 reports the instance running, attempts that start at least
   `ENROL_EVERY` seconds apart, until one gives the two lines or `ENROL_WITHIN` seconds have passed
   since the launch call began. The instance has until then to run, and the attempts what is left.
   An attempt is read for `ENROL_WAIT` seconds, or for what is left of those `ENROL_WITHIN` if
   that is less, however little that is, each read given its seconds as the early command's, so
   that two lines that come later are not taken: `two_lines`, or the cause of the last attempt,
   `no_result` when there was time for none. An instance that EC2 does not report running within those
   `ENROL_WITHIN` seconds, or that ended before it ran, is a host all the same: the module ends it,
   its `enrolment` is `no_result`, and the run goes on to the next host.
3. `enrolment_again`: one more command once the first gave the two lines: `same`, `different`
   or `failed`.
4. `pushed_key`: a key pair made, its public half pushed for `ubuntu`, and a login with it at
   once: `admitted`, `refused`, `host_key_changed` or `not_connected`, from the module's outcomes
   (`LOGIN`). A pair that could not be made or pushed is `not_connected`.
5. `unpushed_key`: a login, through a new session, with a second pair that is never pushed: the
   same outcomes. It shows that no standing key admits anyone.
6. `pushed_key_after_60s`: a new login with the first pair, through a new session, `KEY_AFTER`
   seconds after its push call returned: the same outcomes. Instance Connect keeps a key for 60
   seconds; the 10 more cover the call's own latency. Each login is one `ssh` that has ended before
   the next begins and shares no connection, so none reuses one that is open. The login is the
   moment `ssh` starts, and a session takes time to open: the script begins `KEY_LEAD` seconds
   ahead, the module opens the session at once and starts `ssh` at the moment, not before
   (`Script.login`, `at`). The module reads the moment `ssh` started once all it starts `ssh` with
   is ready, the program found on the `PATH` included. An `ssh` that started more than `KEY_SLACK`
   seconds after its moment, because the session took longer to open or `ssh` longer to make ready
   than that lead, is not the login the case asks for, and
   what the host answered it is not counted: a refusal later still would say nothing of the key at
   `KEY_AFTER` seconds. Nor is a login made when the logins before it ended that late.

A case that cannot run because an earlier one gave it nothing to run with is `not_tried`: the last
four without the two lines of `enrolment`, whose host key a login trusts, and the last without a
push that Instance Connect took, or when its `ssh` did not start at its moment.

**The plugin's own log.** The Session Manager plugin reads a logging configuration of its own when
it starts, and with one it can write a session's address (`s13_hand_off`, whose `plugin_logs` and
`PLUGIN_LOGS` this script imports unchanged). The machine the script runs on is the owner's, and
the script trusts it. Before its first launch, and before the shared module's own check, it looks
once: with a configuration there, whatever it holds, it launches nothing and prints the sentence
`PLUGIN_LOGS`, which asks the owner to move the file aside. That is all it does about that log. It
does not watch for a configuration made while the run goes on, and it does not bound what a
configuration the owner wrote makes the plugin do: both are the machine's.

**The host keys.** The SSH public host keys that the ten `enrolment` cases read are held in memory,
in a set, and only their number leaves it: no key and no hash is printed or recorded. A login
trusts its host's key from memory too: the module gives it to `ssh` in no file.

**The record.** When the ten hosts are done, the run `RUN` is written to `docs/measurements/s14.md`
with `hosts_record.record_run`: for each case and each outcome of its list, zeros included, a row
`hosts` in counts, labelled with the case and the outcome; `hosts_tried` and
`distinct_ssh_host_keys`, in counts. The run passes only when every host gives a passing outcome of
every case (`PASSING`) and the host keys are as many as the hosts; it fails otherwise. A run that
does not finish its ten hosts writes nothing: its host is ended by the module, and it is run again
from the start. That is a run a signal interrupted, at any moment until the module has ended the
last host, a signal that came while it ended it included; one whose launch ended with no host, or
with an instance that EC2 did not report pending, which the early command cannot be tried on; one
whose host ran somewhere else than the launch asked, a fault of the fixture and not of a host; and
one whose host was not reported terminated.

**What is printed** (section 10): the module's steps, each case's outcome from its list, and fixed
sentences: the module's, this script's, and `PLUGIN_LOGS`.
"""

from __future__ import annotations

import argparse
import sys
import time
from itertools import chain
from typing import TYPE_CHECKING, Any, NoReturn

import hosts_fixture
import hosts_record
from hosts_fixture import Cause, Connection, EnrolCause, Enrolment, Host, Interrupted, LaunchEnded, Outcome
from hosts_record import Refused, Row, Spike
from s13_hand_off import PLUGIN_LOGS, plugin_logs

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

NAME = "s14_enrolment"
RUN = "ten-hosts"
HOSTS = 10
SIZE = "small"
SEAT = 1
# What a login runs on the host.
COMMAND = "true"

# Seconds: how long the command sent too early is read; how long one read of an invocation may
# take, or what is left of its attempt's wait if less, so that an attempt ends within its wait; the
# least between the starts of two attempts of
# the enrolment (design, section 17); how long after the launch call began the enrolment may give
# its two lines; how long one attempt is read, as the shared module reads its own; how long after
# its push the first pair is tried again, 60 seconds and the call's latency; how long before that
# the session of that login is opened; and how much later than that moment its `ssh` may start and
# still be the login at that moment.
EARLY_WAIT = 120.0
READ_WITHIN = 10.0
ENROL_EVERY = 5.0
ENROL_WITHIN = 600.0
ENROL_WAIT = hosts_fixture.ENROL_WAIT
KEY_AFTER = 70.0
KEY_LEAD = 10.0
KEY_SLACK = 1.0

EARLY_COMMAND = "early_command"
ENROLMENT = "enrolment"
ENROLMENT_AGAIN = "enrolment_again"
PUSHED_KEY = "pushed_key"
UNPUSHED_KEY = "unpushed_key"
PUSHED_KEY_AFTER_60S = "pushed_key_after_60s"

REFUSED = "refused"
FAILED_OTHERWISE = "failed_otherwise"
FAILED_AS_SCRIPT = "failed_as_script"
RAN = "ran"
NO_RESULT = "no_result"
TWO_LINES = "two_lines"
SAME = "same"
DIFFERENT = "different"
FAILED = "failed"
ADMITTED = "admitted"
HOST_KEY_CHANGED = "host_key_changed"
NOT_CONNECTED = "not_connected"
NOT_TRIED = "not_tried"

# The outcome of the command sent too early, from the module's cause: None is the two lines.
EARLY: dict[EnrolCause | None, str] = {
    EnrolCause.SEND_REFUSED: REFUSED,
    EnrolCause.UNDELIVERABLE: FAILED_OTHERWISE,
    EnrolCause.DELIVERY_TIMED_OUT: FAILED_OTHERWISE,
    EnrolCause.CANCELLED: FAILED_OTHERWISE,
    EnrolCause.SEND_FAILED: FAILED_OTHERWISE,
    EnrolCause.OTHER: FAILED_OTHERWISE,
    EnrolCause.SCRIPT_FAILED: FAILED_AS_SCRIPT,
    EnrolCause.EXECUTION_TIMED_OUT: FAILED_AS_SCRIPT,
    EnrolCause.MALFORMED: FAILED_AS_SCRIPT,
    EnrolCause.NO_RESULT: NO_RESULT,
    None: RAN,
}
# The outcome of a login, from the module's.
LOGIN = {
    Outcome.RAN: ADMITTED,
    Outcome.KEY_REFUSED: REFUSED,
    Outcome.HOST_KEY_CHANGED: HOST_KEY_CHANGED,
    Outcome.NOT_CONNECTED: NOT_CONNECTED,
}
LOGINS = (ADMITTED, REFUSED, HOST_KEY_CHANGED, NOT_CONNECTED, NOT_TRIED)
# The cases in their order, each with the list its outcome is one of.
CASES: dict[str, tuple[str, ...]] = {
    EARLY_COMMAND: (REFUSED, FAILED_OTHERWISE, FAILED_AS_SCRIPT, RAN, NO_RESULT),
    ENROLMENT: (TWO_LINES, *(cause.value for cause in EnrolCause)),
    ENROLMENT_AGAIN: (SAME, DIFFERENT, FAILED, NOT_TRIED),
    PUSHED_KEY: LOGINS,
    UNPUSHED_KEY: LOGINS,
    PUSHED_KEY_AFTER_60S: LOGINS,
}
# The outcomes of each case with which a host passes.
PASSING: dict[str, tuple[str, ...]] = {
    EARLY_COMMAND: (REFUSED, FAILED_OTHERWISE),
    ENROLMENT: (TWO_LINES,),
    ENROLMENT_AGAIN: (SAME,),
    PUSHED_KEY: (ADMITTED,),
    UNPUSHED_KEY: (REFUSED,),
    PUSHED_KEY_AFTER_60S: (REFUSED,),
}

SPIKE = Spike(
    "S14",
    "Each, on ten hosts; a command sent too early is refused or fails in a way the host issuer can tell "
    "from a failure of the script",
    enumerations={"case": tuple(CASES), "outcome": tuple(dict.fromkeys(chain.from_iterable(CASES.values())))},
)

NOT_TERMINATED = "A host was not reported terminated: the next host is not launched, and nothing is recorded."
NOT_PENDING = (
    "A launch was not answered with an instance that is pending: no command can be sent to it too early,"
    " and nothing is recorded."
)
NOT_FINISHED = "The ten hosts were not done: nothing is recorded."
NO_ARGUMENT = "s14_enrolment takes no argument: run it with none, or with --help."


class NotTerminated(Exception):
    """A host that EC2 did not take the termination of, or did not report terminated in time."""


class NotPending(Exception):
    """A launch that EC2 answered with an instance it did not report pending: nothing shows that its
    agent cannot have registered, so it gives no command sent too early."""


def enrolment(
    script: Any, host: Host, deadline: float, clock: Callable[[], float], sleep: Callable[[float], object]
) -> Enrolment | EnrolCause:
    """The case `enrolment`: attempts that start at least `ENROL_EVERY` seconds apart until one
    gives the two lines by `deadline`, a reading of the script's clock. The attempt that gave them,
    or the cause of the last one. No attempt is read past the deadline, and two lines that the
    script holds only after it are none: `no_result`, as when there was time for no attempt."""
    last = EnrolCause.NO_RESULT
    while True:
        began = clock()
        if began >= deadline:
            return last
        attempt: Enrolment = script.enrol(host, min(ENROL_WAIT, deadline - began), read_within=READ_WITHIN)
        if attempt.cause is None:
            return attempt if clock() <= deadline else EnrolCause.NO_RESULT
        last = attempt.cause
        if began + ENROL_EVERY >= deadline:
            return last
        pause = began + ENROL_EVERY - clock()
        if pause > 0:
            sleep(pause)


def one_host(script: Any, clock: Callable[[], float], sleep: Callable[[float], object]) -> tuple[dict[str, str], str]:
    """Launch one host, run the six cases on it in their order, and end it. Each case's outcome,
    and the SSH public host key its enrolment read, empty when it read none. The host is reported
    terminated when this returns: `NotTerminated` otherwise. `NotPending`, with nothing sent, for a
    launch that EC2 did not answer with an instance that is pending, and `LaunchEnded` for a launch
    that gave no host or one placed elsewhere than asked."""
    outcomes = dict.fromkeys(CASES, NOT_TRIED)
    launched = clock()
    host: Host = script.launch(SIZE, SEAT)
    if host.state != hosts_fixture.PENDING:
        raise NotPending
    # At once: EC2 has just answered the launch with an instance that is pending.
    outcomes[EARLY_COMMAND] = EARLY[script.enrol(host, EARLY_WAIT, read_within=READ_WITHIN).cause]
    # The instance has what is left of the ten minutes to run, and the enrolment what is left then.
    deadline = launched + ENROL_WITHIN
    first: Enrolment | EnrolCause
    try:
        script.wait_running(host, max(deadline - clock(), 0.0))
    except LaunchEnded as ended:
        if ended.cause is not Cause.LAUNCH_FAILED:
            raise
        # An instance that did not run by then, or that ended first: a host that gave no enrolment.
        # The module asked EC2 to end it, and the script waits below until it is reported so.
        first = EnrolCause.NO_RESULT
    else:
        first = enrolment(script, host, deadline, clock, sleep)
    host_key = ""
    if isinstance(first, Enrolment):
        outcomes[ENROLMENT], host_key = TWO_LINES, first.host_key
        again: Enrolment = script.enrol(host, ENROL_WAIT)
        if again.cause is not None:
            outcomes[ENROLMENT_AGAIN] = FAILED
        else:
            same = (again.key_hash, again.host_key) == (first.key_hash, first.host_key)
            outcomes[ENROLMENT_AGAIN] = SAME if same else DIFFERENT

        pushed_at: float | None = None
        pair = script.key_pair()
        if pair is not None and script.push(host, pair):
            pushed_at = clock()
            outcomes[PUSHED_KEY] = LOGIN[script.login(host, host_key, pair, COMMAND).outcome]
        else:
            outcomes[PUSHED_KEY] = NOT_CONNECTED
        never_pushed = script.key_pair()
        outcomes[UNPUSHED_KEY] = (
            NOT_CONNECTED
            if never_pushed is None
            else LOGIN[script.login(host, host_key, never_pushed, COMMAND).outcome]
        )
        if pair is not None and pushed_at is not None:
            due = pushed_at + KEY_AFTER
            # The session is opened ahead of the moment, and `ssh` started at it.
            while (left := due - KEY_LEAD - clock()) > 0:
                sleep(left)
            # A login that begins later than its moment says nothing of the key at that moment: a
            # refusal then is not the one the case asks for. So none is made when the moment has
            # passed, and one whose `ssh` started late, behind a session slow to open, is not counted.
            if clock() - due <= KEY_SLACK:
                last: Connection = script.login(host, host_key, pair, COMMAND, at=due)
                if last.began is None or last.began - due <= KEY_SLACK:
                    outcomes[PUSHED_KEY_AFTER_60S] = LOGIN[last.outcome]
    else:
        outcomes[ENROLMENT] = first.value
    if not (script.terminate(host.instance) and script.wait_terminated(host)):
        raise NotTerminated
    return outcomes, host_key


def rows_of(hosts: Sequence[dict[str, str]], distinct: int) -> list[Row]:
    """What a run records: the hosts that gave each outcome of each case, zeros included, the hosts
    tried and the distinct SSH public host keys."""
    rows = [
        Row(
            "hosts",
            sum(1 for outcomes in hosts if outcomes[case] == outcome),
            "count",
            {"case": case, "outcome": outcome},
        )
        for case, listed in CASES.items()
        for outcome in listed
    ]
    return [*rows, Row("hosts_tried", len(hosts), "count"), Row("distinct_ssh_host_keys", distinct, "count")]


def verdict_of(hosts: Sequence[dict[str, str]], distinct: int) -> str:
    """`pass` only when each of the ten hosts gave a passing outcome of every case and the ten
    host keys differ."""
    every = all(outcomes[case] in passing for outcomes in hosts for case, passing in PASSING.items())
    return "pass" if len(hosts) == HOSTS and every and distinct == HOSTS else "fail"


class Parser(argparse.ArgumentParser):
    """The command's arguments, of which there are none but `--help`: what it is given and does
    not take is refused with a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{NO_ARGUMENT}\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    checkout: Path = hosts_record.REPO,
    script: Callable[..., Any] = hosts_fixture.Script,
    out: Callable[[str], object] = hosts_fixture.say,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Run the ten hosts and record the run: 0 when it passed, 1 when it failed or did not finish,
    2 when the script did not start or the record refused the run, and 128 plus the signal's number
    for a run that was interrupted."""
    Parser(
        prog=NAME,
        description=(
            "Spike S14: launch ten small hosts of the fixture one after another with your own AWS"
            " credentials, send each the enrolment command before its agent has registered, enrol it"
            " twice, log in with a pushed key, with a key never pushed and with the pushed key 70"
            " seconds later, terminate it, and record the run in docs/measurements/s14.md."
        ),
    ).parse_args(sys.argv[1:] if argv is None else argv)
    try:
        hosts_record.require_committed(checkout)
    except Refused as refusal:
        out(f"not started: {refusal}")
        return 2
    # The one look of the run, before the shared module is entered and so before any launch or session.
    if plugin_logs():
        out(PLUGIN_LOGS)
        return 2

    out(f"S14, run {RUN}")
    hosts: list[dict[str, str]] = []
    # The SSH public host keys the enrolments read: compared here, and written nowhere.
    host_keys: set[str] = set()
    try:
        with script(SPIKE.id, out=out, clock=clock, sleep=sleep) as run:
            # Before any launch: a login gives `ssh` the host's key in no file, which an old one cannot take.
            run.require_keys_in_memory()
            for number in range(1, HOSTS + 1):
                out(f"host {number} of {HOSTS}")
                outcomes, host_key = one_host(run, clock, sleep)
                for case, outcome in outcomes.items():
                    out(f"{case}: {outcome}")
                hosts.append(outcomes)
                if host_key:
                    host_keys.add(host_key)
    except (hosts_fixture.Refused, LaunchEnded):
        # The module printed the refusal, or the cause of a launch that gave no host of the fixture.
        out(NOT_FINISHED)
        return 1
    except NotTerminated:
        out(NOT_TERMINATED)
        return 1
    except NotPending:
        out(NOT_PENDING)
        return 1
    except Interrupted as interrupted:
        # In a case, or while the module ended the last host: it raises the signal once it has.
        out(hosts_fixture.INTERRUPTED)
        return 128 + interrupted.signal

    distinct = len(host_keys)
    verdict = verdict_of(hosts, distinct)
    out(f"hosts_tried: {len(hosts)}")
    out(f"distinct_ssh_host_keys: {distinct}")
    out(f"verdict: {verdict}")
    try:
        hosts_record.record_run(SPIKE, RUN, verdict, rows_of(hosts, distinct), checkout=checkout)
    except Refused as refusal:
        out(f"not recorded: {refusal}")
        return 2
    out(f"recorded in {(hosts_record.FOLDER / 's14.md').as_posix()}")
    return 0 if verdict == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
