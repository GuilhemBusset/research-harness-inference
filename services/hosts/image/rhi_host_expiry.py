"""`rhi-host-expiry`: an agent host powers itself off eight hours and five minutes after its launch.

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

The program then waits until that time by the instance's clock, runs `systemctl poweroff` once and
exits; a time already past is reached at once. A start that cannot read the document says so in one
fixed sentence on standard error, writes nothing, powers nothing off and exits 1. The unit
rhi-host-expiry.service starts the program at every boot and again whenever it exits, so a start
that failed is tried again, and so is a power-off that left the host running.

Standard library only: the unit runs this file on Ubuntu's `python3`, with nothing installed for
it. install.sh installs the file and the unit, and enables the unit without starting it.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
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

# A time as the identity document writes its `pendingTime`, and as the file holds the power-off
# time: UTC, to the second.
_FORM = "%Y-%m-%dT%H:%M:%SZ"
_WELL_FORMED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)

# The longest sleep between two readings of the clock, so that a clock that is set is followed.
STEP_SECONDS = 30.0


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


def store_time(state: Path, instance: str, end: datetime) -> None:
    """Write the instance's ID and its power-off time to the file, replacing the file whole."""
    # In the form _time reads, with the year's four digits whatever the year.
    time = end.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    text = json.dumps({"instance_id": instance, "poweroff_time": time}) + "\n"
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


def wait_until(end: datetime, now: Callable[[], datetime], sleep: Callable[[float], None]) -> None:
    """Return once the clock has reached `end`. The clock is read again after each sleep."""
    while (left := (end - now()).total_seconds()) > 0:
        sleep(min(left, STEP_SECONDS))


def poweroff() -> int:
    """Power the host off, which terminates the instance. Never `halt`, which would leave it running."""
    try:
        # systemctl is on the PATH systemd gives a unit.
        return 0 if subprocess.run(["systemctl", "poweroff"], check=False).returncode == 0 else 1
    except OSError:
        print("rhi-host-expiry: systemctl cannot be run.", file=sys.stderr)
        return 1


def start(
    *,
    metadata: str = METADATA,
    root: Path = Path("/"),
    now: Callable[[], datetime] = _now,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """One start of the program: find the host's power-off time, wait for it, power the host off.

    `root` is the folder the file's path is taken under, and `now` and `sleep` are the clock: a
    host has the defaults. The result is the program's exit status.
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
    wait_until(end, now, sleep)
    return poweroff()


if __name__ == "__main__":
    sys.exit(start())
