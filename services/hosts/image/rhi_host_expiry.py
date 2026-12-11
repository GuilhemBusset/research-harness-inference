"""`rhi-host-expiry`: an agent host warns before its end, and powers itself off eight hours and five
minutes after its launch.

The sweeper ends a host at eight hours. This is what ends it when the sweeper is broken
(docs/design/agent-hosts.md, sections 4.3 and 5.1): the launch template sets the shutdown behaviour
to `terminate`, so a power-off from inside the instance terminates it, and a halt would not. It
guards against a broken sweeper, not against a student, who has `sudo` and can disable it.

At each start the program reads the instance identity document through IMDSv2, with a session
token. The document's `pendingTime` is the instance's launch time, and it is generated again when
the instance is stopped and started or restarted. So the power-off time is computed once and
kept in a file under /var/lib, which a reboot keeps, with the instance's ID beside it: a start that
finds the file of this instance takes its time and leaves the file as it is, and any other start
computes the time and replaces the file whole. A file that a build of the image left, or one that
cannot be read as this program writes it, therefore never sets a host's time.

While it waits for that time by the instance's clock, the program learns the host's end and warns
of it (sections 4.3 and 5.6). Once the `rhi` CLI of the user `ubuntu` holds a key, which
rhi-host-enrol stores, it asks the hosts API's `GET /hosts/self` for the end every five minutes,
with that key as a bearer token, at the address of the CLI's configuration, and keeps the last end
it learned: an error, an answer other than a 200 or one it cannot read leaves it. It follows no
redirect, so the key goes to that address only. An ask lasts at most until the next warning or the
power-off is due, so that no stalled ask holds them back. Ten minutes and two minutes before
that end it runs `wall` once each, with fixed text that gives the minutes left, fewer when a warning is written
late; an end that moves gets its own two warnings, and when both are due at once only the two-minute
one is written. The warnings `wall` wrote are kept in a file under /var/lib with the instance's ID,
so a start after another one on the same instance does not write them again, and one that `wall`
failed to write is written by the next start while it is still due. The file is written at most
until the power-off is due, so that no stalled write holds it back. What it does next is
`next_act`, a pure function of the time and of what it knows.

At the stored time it runs `systemctl poweroff` once and exits, whatever the API answered: no answer
moves that time, and no ask delays it, since an ask gets no longer than what is left of it. A time
already past is reached at once. No line it writes holds the key, the address or an answer: each
is a fixed sentence, at most with a time, and what `wall` and `systemctl` write is discarded. A start that cannot read the document says so in one
fixed sentence on standard error, writes nothing, powers nothing off and exits 1. The unit
rhi-host-expiry.service starts the program at every boot and again whenever it exits, so a start
that failed is tried again, and so is a power-off that left the host running.

Standard library only: the unit runs this file on Ubuntu's `python3`, with nothing installed for
it. install.sh installs the file and the unit, and enables the unit without starting it.
"""

from __future__ import annotations

import contextlib
import functools
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path

# How long after its launch a host powers itself off: five minutes after the sweeper's eight hours.
LIFE = timedelta(hours=8, minutes=5)

# The instance metadata service, and what is asked of it.
METADATA = "http://169.254.169.254"
TOKEN_PATH = "/latest/api/token"
DOCUMENT_PATH = "/latest/dynamic/instance-identity/document"
# The session token is used once, at once.
TOKEN_SECONDS = 60
ANSWER_SECONDS = 10

# The file that holds the instance's ID and its power-off time. Not under /run, which a reboot empties.
STATE = Path("/var/lib/rhi-host-expiry/poweroff.json")
# The file that holds the instance's ID and the warnings written, each with the end it was written
# for, so that a start of the program after another one does not write a warning again.
WARNED = Path("/var/lib/rhi-host-expiry/warned.json")

# A time as the identity document writes its `pendingTime`, and as the file holds the power-off
# time: UTC, to the second.
_FORM = "%Y-%m-%dT%H:%M:%SZ"
_WELL_FORMED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)

# The longest sleep between two readings of the clock, so that a clock that is set is followed.
STEP_SECONDS = 30.0

# The CLI's files of the user `ubuntu`, where rhi-host-enrol stores the host's inference key and the
# endpoint's address: `config_dir()`, `KEY_FILE` and `CONFIG_FILE` of client/rhi_cli/store.py for
# that user's home, repeated here because this program imports nothing but the standard library.
CLI_FOLDER = Path("/home/ubuntu/.config/rhi")
KEY_FILE = "key"
CONFIG_FILE = "config.json"

# The hosts API's route that a host's key opens, which answers the host's end (section 5.3).
SELF_PATH = "/hosts/self"
ASK_EVERY = timedelta(minutes=5)


class Act(Enum):
    """What the program does next."""

    ASK = "ask"
    WARN_TEN = "warn-ten"
    WARN_TWO = "warn-two"
    POWEROFF = "poweroff"


# How long before the end each warning is written.
BEFORE = {Act.WARN_TEN: timedelta(minutes=10), Act.WARN_TWO: timedelta(minutes=2)}
# What a warning says: the minutes left, and that nothing on the host is kept (section 5.6).
WARNING = (
    "This agent host ends in {minutes}. Nothing on it is kept: its disk is deleted with it, "
    "so push or copy elsewhere now what you want to keep."
)


class Refusal(ValueError):
    """The identity document does not give what is asked of it; the message is the sentence for standard error."""


def _time(text: object) -> datetime:
    """The time `text` writes, or a ValueError when it is not one written in the one form."""
    if not isinstance(text, str) or _WELL_FORMED.fullmatch(text) is None:
        raise ValueError("not a time")
    return datetime.strptime(text, _FORM).replace(tzinfo=UTC)


def poweroff_time(document: Mapping[str, object]) -> datetime:
    """A host's power-off time: eight hours and five minutes after its identity document's `pendingTime`.

    A document with no `pendingTime`, or with one that is not a date and a time of the calendar
    written as the document writes them (`2016-11-19T16:32:11Z`), is refused.
    """
    try:
        return _time(document.get("pendingTime")) + LIFE
    except (ValueError, OverflowError) as error:  # OverflowError: no such time in the last hours of the year 9999
        raise Refusal("the instance identity document has no well-formed pendingTime.") from error


def read_document(metadata: str = METADATA) -> dict[str, object]:
    """The instance identity document, read through IMDSv2: a session token first, then a read that carries it."""
    # The metadata service is the instance's own: no proxy is between them, whatever the environment sets.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    lifetime = {"X-aws-ec2-metadata-token-ttl-seconds": str(TOKEN_SECONDS)}
    try:
        asked = urllib.request.Request(metadata + TOKEN_PATH, method="PUT", headers=lifetime)
        with opener.open(asked, timeout=ANSWER_SECONDS) as answer:
            token = answer.read().decode("ascii")
        read = urllib.request.Request(metadata + DOCUMENT_PATH, headers={"X-aws-ec2-metadata-token": token})
        with opener.open(read, timeout=ANSWER_SECONDS) as answer:
            document = json.loads(answer.read())
    except (OSError, http.client.HTTPException, ValueError) as error:  # ValueError: not ASCII, or not JSON
        raise Refusal("the instance identity document cannot be read.") from error
    if not isinstance(document, dict):
        raise Refusal("the instance identity document cannot be read.")
    return document


def instance_id(document: Mapping[str, object]) -> str:
    """The ID of the instance the document is of."""
    found = document.get("instanceId")
    if not isinstance(found, str) or not found:
        raise Refusal("the instance identity document names no instance.")
    return found


def stored_time(state: Path, instance: str) -> datetime | None:
    """The power-off time the file holds for `instance`; None when the file is not there, is of
    another instance, or is not what this program writes."""
    try:
        held = json.loads(state.read_bytes())
        if not isinstance(held, dict) or held.get("instance_id") != instance:
            return None
        return _time(held.get("poweroff_time"))
    except (OSError, ValueError, RecursionError):  # RecursionError: JSON nested too deep to read
        return None


def _written(moment: datetime) -> str:
    """`moment` in the form _time reads, with the year's four digits whatever the year."""
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def store_time(state: Path, instance: str, end: datetime) -> None:
    """Write the instance's ID and its power-off time to the file, replacing the file whole."""
    _replace(state, json.dumps({"instance_id": instance, "poweroff_time": _written(end)}) + "\n")


def stored_warnings(record: Path, instance: str) -> set[tuple[datetime, Act]]:
    """The warnings the file holds as written for `instance`, each with its end; none when the file
    is not there, is of another instance, or is not what this program writes."""
    try:
        held = json.loads(record.read_bytes())
        if not isinstance(held, dict) or held.get("instance_id") != instance:
            return set()
        written = held.get("warned")
        if not isinstance(written, list):
            return set()
        return {(_time(end), Act(act)) for end, act in written if Act(act) in BEFORE}
    except (OSError, ValueError, TypeError, RecursionError):  # TypeError: an entry that is not a pair
        return set()


def store_warnings(record: Path, instance: str, warned: Collection[tuple[datetime, Act]]) -> None:
    """Write the instance's ID and the warnings written to the file, replacing the file whole."""
    written = sorted([_written(end), act.value] for end, act in warned)
    _replace(record, json.dumps({"instance_id": instance, "warned": written}) + "\n")


def _replace(state: Path, text: str) -> None:
    """Write `text` to the file, replacing it whole."""
    state.parent.mkdir(parents=True, exist_ok=True)
    # Written beside the file and moved over it: a reader finds the old file or the new one.
    descriptor, name = tempfile.mkstemp(dir=state.parent, prefix=state.name + ".")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o644)
        os.replace(name, state)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def _now() -> datetime:
    return datetime.now(UTC)


def next_act(
    now: datetime,
    end: datetime | None,
    warned: Collection[tuple[datetime, Act]],
    last_ask: datetime | None,
    poweroff_at: datetime,
) -> tuple[Act, datetime]:
    """The next act and the time it is due, which is `now` or before when it is due already.

    `end` is the host's end last learned, or None; `warned` holds the warnings written, each with
    the end it was written for, so an end that moves has none written yet; `last_ask` is the time of
    the last ask, or None before the first. The power-off is due at `poweroff_at` and comes first
    once that time is reached, whatever else is due. An ask is due five minutes after the last one.
    A warning is due ten or two minutes before the end, once for that end and never once it has
    passed; the ten-minute one is not due once the two-minute one is, so when both are due at once
    only the two-minute one is written. Of the acts due already, a warning comes before an ask.
    """
    if now >= poweroff_at:
        return Act.POWEROFF, poweroff_at
    due = [(poweroff_at, 0, Act.POWEROFF), (now if last_ask is None else last_ask + ASK_EVERY, 2, Act.ASK)]
    if end is not None and now < end and (end, Act.WARN_TWO) not in warned:
        two = end - BEFORE[Act.WARN_TWO]
        due.append((two, 1, Act.WARN_TWO))
        if now < two and (end, Act.WARN_TEN) not in warned:
            due.append((end - BEFORE[Act.WARN_TEN], 1, Act.WARN_TEN))
    at, _, act = min(due, key=lambda each: (max(each[0], now), each[1]))
    return act, at


def _bounded[T](call: Callable[[], T | None], seconds: float) -> T | None:
    """What `call` gives, or None when it has not given it within `seconds`; it is then left behind."""
    given: list[T | None] = []
    worker = threading.Thread(target=lambda: given.append(call()), daemon=True)
    worker.start()
    worker.join(seconds)
    return given[0] if given else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: the key goes to the configured address and nowhere else."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        return None


def ask_end(folder: Path, seconds: float) -> datetime | None:
    """The host's end, as the hosts API answers it to the host's key; None when the CLI holds no key
    or no address, or when there is no answer that gives an end."""
    try:
        key = (folder / KEY_FILE).read_text(encoding="utf-8").strip()
        config = json.loads((folder / CONFIG_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # ValueError: not UTF-8, or not JSON
        return None
    endpoint = config.get("endpoint") if isinstance(config, dict) else None
    if not key or not isinstance(endpoint, str) or not endpoint:
        return None
    try:
        asked = urllib.request.Request(endpoint + SELF_PATH, headers={"Authorization": f"Bearer {key}"})
        # A redirect is refused, which urllib raises as an HTTPError.
        with urllib.request.build_opener(_NoRedirect).open(asked, timeout=seconds) as answer:
            if answer.status != 200:
                return None
            ends_at = json.loads(answer.read()).get("ends_at")
        if not isinstance(ends_at, int) or isinstance(ends_at, bool):
            return None
        return datetime.fromtimestamp(ends_at, UTC)
    # ValueError: no such address, not JSON or no time; AttributeError: not an object
    except (OSError, http.client.HTTPException, ValueError, AttributeError, RecursionError, OverflowError):
        return None


def minutes_left(now: datetime, end: datetime) -> str:
    """The minutes from `now` to `end`, counted up to a whole minute and at least one, in words."""
    minutes = max(1, -int((now - end).total_seconds() // 60))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def warn(now: datetime, end: datetime, seconds: float) -> bool:
    """Write the warning to every terminal of the host: the time left until `end`, which is the
    warning's own ten or two minutes when it is written on time, and less when it is written late.
    The result is whether wall wrote it."""
    message = WARNING.format(minutes=minutes_left(now, end))
    # What wall writes is not the program's: only fixed lines go to the unit's log.
    try:
        ran = subprocess.run(
            ["wall"],
            input=message,
            text=True,
            check=False,
            timeout=seconds,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        print("rhi-host-expiry: wall cannot be run.", file=sys.stderr)
        return False
    if ran.returncode != 0:
        print("rhi-host-expiry: wall failed.", file=sys.stderr)
        return False
    return True


def keep_warnings(record: Path, instance: str, written: Collection[tuple[datetime, Act]]) -> None:
    """Write the warnings written to the file; a file that cannot be written is said in a fixed line."""
    try:
        store_warnings(record, instance, written)
    except OSError:
        print(f"rhi-host-expiry: {WARNED} cannot be written.", file=sys.stderr)


def watch(
    poweroff_at: datetime,
    folder: Path,
    now: Callable[[], datetime],
    sleep: Callable[[float], None],
    record: Path | None = None,
    instance: str = "",
) -> None:
    """Ask for the host's end and warn of it until the clock reaches `poweroff_at`, then return.

    `folder` is the CLI's folder of the user `ubuntu`. The clock is read again after each sleep. An
    ask lasts at most until the act after it is due, a warning or the power-off, and a warning at
    most until `poweroff_at`. `record`, when given, is the file of the warnings written on
    `instance`: they are not written again, and each warning wall wrote is added to it, a write that
    lasts at most until `poweroff_at`. A warning that wall failed to write is not tried again by
    this start, and is left to the next one.
    """
    end: datetime | None = None
    # The warnings wall wrote, which the file keeps; and those this start tried, which it does not try again.
    written = set() if record is None else stored_warnings(record, instance)
    warned = set(written)
    last_ask: datetime | None = None
    while True:
        moment = now()
        act, at = next_act(moment, end, warned, last_ask, poweroff_at)
        if at > moment:
            sleep(min((at - moment).total_seconds(), STEP_SECONDS))
            continue
        if act is Act.POWEROFF:
            return
        seconds = min(ANSWER_SECONDS, (poweroff_at - moment).total_seconds())
        if act is Act.ASK:
            last_ask = moment
            # Overdue warnings come before an ask, so the act after it is still to come.
            _, upcoming = next_act(moment, end, warned, last_ask, poweroff_at)
            seconds = min(seconds, (upcoming - moment).total_seconds())
            learned = _bounded(functools.partial(ask_end, folder, seconds), seconds)
            if learned is not None and learned != end:
                end = learned
                print(f"rhi-host-expiry: the host ends at {end.strftime(_FORM)}.", file=sys.stderr)
        elif end is not None:  # a warning is due only for an end that is known
            warned.add((end, act))
            if warn(moment, end, seconds):
                written.add((end, act))
                if record is not None:
                    # Only the warnings of ends still to come are worth keeping.
                    kept = {(each, done) for each, done in written if each > moment}
                    left = max(0.0, (poweroff_at - now()).total_seconds())
                    _bounded(functools.partial(keep_warnings, record, instance, kept), left)


def poweroff() -> int:
    """Power the host off, which terminates the instance. Never `halt`, which would leave it running."""
    try:
        # systemctl is on the PATH systemd gives a unit; what it writes is not the program's.
        ran = subprocess.run(
            ["systemctl", "poweroff"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except OSError:
        print("rhi-host-expiry: systemctl cannot be run.", file=sys.stderr)
        return 1
    if ran.returncode != 0:
        print("rhi-host-expiry: systemctl poweroff failed.", file=sys.stderr)
        return 1
    return 0


def start(
    *,
    metadata: str = METADATA,
    root: Path = Path("/"),
    now: Callable[[], datetime] = _now,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """One start of the program: find the host's power-off time, warn of the host's end until that
    time, power the host off.

    `root` is the folder the paths of the file and of the CLI's folder are taken under, and `now`
    and `sleep` are the clock: a host has the defaults. The result is the program's exit status.
    """
    state = root / STATE.relative_to("/")
    try:
        document = read_document(metadata)
        instance = instance_id(document)
        end = stored_time(state, instance)
        kept = end is not None
        if end is None:
            end = poweroff_time(document)
    except Refusal as refusal:
        print(f"rhi-host-expiry: {refusal}", file=sys.stderr)
        return 1
    if not kept:
        try:
            store_time(state, instance, end)
        except OSError:
            # The host still powers off at this time; a reboot before it would compute the time again.
            print(f"rhi-host-expiry: {STATE} cannot be written.", file=sys.stderr)
    watch(end, root / CLI_FOLDER.relative_to("/"), now, sleep, root / WARNED.relative_to("/"), instance)
    return poweroff()


if __name__ == "__main__":
    sys.exit(start())
