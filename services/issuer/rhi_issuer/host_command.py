"""The host issuer's one exchange with a host: steps 3 and 4 of the enrolment (agent hosts, section
5.1, "The enrolment"). The attempt around it, steps 1, 2 and 5, is the caller's.

**Step 3.** `run_host_command` is given a `launching` row that names an instance, the hosts table,
a Systems Manager client, a clock and the name of the stack's enrolment document. It sends that
document, with no parameter, to the row's instance, and writes the command's ID to the row as
`enrolment_command`, a note: one `UpdateItem` that sets that attribute alone, so the row's version
is not raised and no other writer's conditional write fails. Its condition is that the row is still
that launch, still names that instance, is still `launching`, and still names the command the
function read, or none. A note whose condition fails changes nothing here: another attempt sent at
the same moment, the program run again prints the same two lines, and step 5's conditions let one
attempt succeed. So the function still waits for its own command and goes on. It then reads the
invocation every second for at most `WAIT_SECONDS`: no read starts after that, a read that has
not answered by then is left behind, its answer unread, and an answer that came after it by the
clock is not read either: for this attempt, that command gave no result.

The send and each read are one request each: on a client of the SDK, the function turns off the
SDK's own retries of those two operations, as the spikes' `one_request` does. Sent again after an
answer that was lost, a send would be a second command, and a read sent again would not wait the
second between reads.

A row that already names a command is read first, for the same wait. Only an end that failed or
timed out, `RESEND`, is sent again. A command that has not ended is not, and neither is one Run
Command does not show yet: its results are eventually consistent. Both end the attempt with
`no_result`. A command that ended in `Success` is read as step 4 reads, and any other end is its
cause.

**Step 4** reads as the spikes' module reads (`spikes/hosts_fixture.py`), so that what the spikes
measured is what the issuer accepts. Only the invocation's standard output is read. It is accepted
only when it is exactly two lines, each ended by one newline: 64 lower-case hexadecimal characters,
the hash of the host's inference key, then `ssh-ed25519`, one space and a base64 body with nothing
after it, which decodes to the type's name and the 32 bytes of an ed25519 key, written as OpenSSH
writes it. Anything else is one cause of `EnrolCause`.

Nothing the function returns, raises or logs holds the command's output or an AWS error's message:
an error is named by its class. While it runs, the SDK's own loggers write nothing below a warning,
since their debug records hold each response's body.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from botocore.exceptions import ClientError

from rhi_common.host_records import HostRow, HostState

LOGGER = logging.getLogger(__name__)

# How long an attempt waits for one command's end, and how often it reads it.
WAIT_SECONDS = 5.0
POLL_SECONDS = 1.0

# What Systems Manager answers a send to an instance Run Command cannot reach: one whose agent has
# not registered, among others.
NOT_REACHABLE = frozenset({"InvalidInstanceId"})
# What it answers a read of an invocation it does not show yet.
NOT_THERE_YET = frozenset({"InvocationDoesNotExist"})
# What DynamoDB answers a write whose condition fails.
CONDITION_FAILED = "ConditionalCheckFailedException"
# The statuses of an invocation that has ended, and the one the two lines are read from.
ENDED = frozenset({"Success", "Cancelled", "TimedOut", "Failed"})
SUCCESS = "Success"
FAILED = "Failed"
CANCELLED = "Cancelled"
# The events on which the SDK decides to send a call again: the send and the read are one request each.
ONE_REQUEST = ("needs-retry.ssm.SendCommand", "needs-retry.ssm.GetCommandInvocation")
# The SDK's loggers, quiet below this level while the exchange runs: their debug records hold bodies.
SDK_LOGGERS = ("botocore", "boto3")
SDK_QUIET_LEVEL = logging.WARNING

_HOST_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]+={0,2})")
_KEY_START = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)
_TWO_LINES = re.compile(r"([0-9a-f]{64})\n([^\n]+)\n")


class EnrolCause(StrEnum):
    """Why an attempt gave no two lines: the spikes' fixed list."""

    SEND_REFUSED = "send_refused"
    SEND_FAILED = "send_failed"
    UNDELIVERABLE = "undeliverable"
    DELIVERY_TIMED_OUT = "delivery_timed_out"
    EXECUTION_TIMED_OUT = "execution_timed_out"
    CANCELLED = "cancelled"
    SCRIPT_FAILED = "script_failed"
    MALFORMED = "malformed"
    NO_RESULT = "no_result"
    OTHER = "other"


# An end as its status details give it, in lower case and with no space: Systems Manager writes
# them with spaces, and `Cancelled` in two spellings.
DETAILS = {
    "undeliverable": EnrolCause.UNDELIVERABLE,
    "deliverytimedout": EnrolCause.DELIVERY_TIMED_OUT,
    "executiontimedout": EnrolCause.EXECUTION_TIMED_OUT,
    "cancelled": EnrolCause.CANCELLED,
    "canceled": EnrolCause.CANCELLED,
}
# The ends of a command that failed or timed out: the only ones a later attempt sends again after.
RESEND = frozenset(
    {
        EnrolCause.UNDELIVERABLE,
        EnrolCause.DELIVERY_TIMED_OUT,
        EnrolCause.EXECUTION_TIMED_OUT,
        EnrolCause.SCRIPT_FAILED,
    }
)


class Clock(Protocol):
    """Seconds as a monotonic float, and a pause."""

    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """The clock of the process."""

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


@dataclass(frozen=True)
class Enrolled:
    """The two lines of an enrolment: the hash of the host's inference key and its SSH public host key."""

    key_hash: str
    host_key: str


def is_host_key(line: str) -> bool:
    """Whether a line is `ssh-ed25519`, one space and a base64 body with nothing after it, which
    decodes to the type's name and the 32 bytes of a key and is written as OpenSSH writes them."""
    found = _HOST_KEY.fullmatch(line)
    if found is None:
        return False
    try:
        blob = base64.b64decode(found[1], validate=True)
    except binascii.Error:
        return False
    whole = len(blob) == len(_KEY_START) + 32 and blob.startswith(_KEY_START)
    return whole and base64.b64encode(blob).decode("ascii") == found[1]


def two_lines(output: object) -> Enrolled | None:
    """The two lines of a standard output that is exactly them, or None."""
    found = _TWO_LINES.fullmatch(output) if isinstance(output, str) else None
    return None if found is None or not is_host_key(found[2]) else Enrolled(found[1], found[2])


def cause_of(invocation: Mapping[str, Any]) -> EnrolCause:
    """Why an invocation that ended otherwise than in `Success` did: its status details first, then
    a script that exited with a failure, when the details say that much or nothing."""
    details = "".join(str(invocation.get("StatusDetails") or "").split()).lower()
    if details in DETAILS:
        return DETAILS[details]
    status, exit_code = invocation.get("Status"), invocation.get("ResponseCode")
    if status == CANCELLED:
        return EnrolCause.CANCELLED
    if status == FAILED and details in ("", FAILED.lower()) and isinstance(exit_code, int) and exit_code > 0:
        return EnrolCause.SCRIPT_FAILED
    return EnrolCause.OTHER


def _code(error: BaseException) -> str | None:
    return error.response.get("Error", {}).get("Code") if isinstance(error, ClientError) else None


class _QuietSdk:
    """Raises the SDK's loggers to `SDK_QUIET_LEVEL` while any exchange, or any read it left
    behind, still runs, and puts back their levels when the last one ends."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._depth = 0
        self._saved: dict[str, int] = {}

    def _loggers(self) -> list[logging.Logger]:
        names = {name for name in logging.Logger.manager.loggerDict if name.split(".")[0] in SDK_LOGGERS}
        return [logging.getLogger(name) for name in sorted(names | set(SDK_LOGGERS))]

    @contextmanager
    def __call__(self) -> Generator[None]:
        with self._lock:
            if self._depth == 0:
                for logger in self._loggers():
                    self._saved[logger.name] = logger.level
                    logger.setLevel(max(logger.level, SDK_QUIET_LEVEL))
            self._depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._depth -= 1
                if self._depth == 0:
                    for name, level in self._saved.items():
                        logging.getLogger(name).setLevel(level)
                    self._saved.clear()


_quiet_sdk = _QuietSdk()


def _no_retry(**_event: object) -> bool:
    """What the function answers the SDK when it asks whether to send a call again."""
    return False


def _one_request(ssm: Any) -> None:
    """Makes each send and each read of a client of the SDK one request. A stand-in has no events."""
    events = getattr(getattr(ssm, "meta", None), "events", None)
    if events is not None:
        for event in ONE_REQUEST:
            events.register_first(event, _no_retry, unique_id=f"{__name__}-{event}")


def _within(call: Callable[[], Mapping[str, Any]], seconds: float) -> Mapping[str, Any] | None:
    """What a call answered within the seconds, or None when it had not answered by then or failed.
    A call still running is left behind, quiet, and its answer and its error are never read or
    logged; one whose worker had not started it by then never starts."""
    answer: list[Mapping[str, Any]] = []
    gate = threading.Lock()
    state = {"started": False, "abandoned": False}

    def run() -> None:
        with gate:
            if state["abandoned"]:
                return
            state["started"] = True
        with _quiet_sdk():
            try:
                answer.append(call())
            except Exception as error:  # noqa: BLE001 - any read that fails is read again, as the spikes do
                if _code(error) not in NOT_THERE_YET:
                    # A read left behind says nothing: the attempt that started it may have ended.
                    with gate:
                        if not state["abandoned"]:
                            LOGGER.info("enrolment read failed: %s", type(error).__name__)

    reader = threading.Thread(target=run, name="enrolment-read", daemon=True)
    reader.start()
    reader.join(max(seconds, 0.0))
    with gate:
        state["abandoned"] = reader.is_alive()
    if state["abandoned"]:
        LOGGER.info("enrolment read late")
        return None
    return answer[0] if answer else None


def _end(ssm: Any, command: str, instance: str, clock: Clock) -> Mapping[str, Any] | None:
    """The invocation once it has ended, read every second until the wait is over; None when it has
    not ended by then, or was never shown. No read starts at or after the deadline, none is waited
    for past it, and an answer the clock says came after it is not read."""
    deadline = clock.now() + WAIT_SECONDS
    while (left := deadline - clock.now()) > 0:
        invocation = _within(lambda: ssm.get_command_invocation(CommandId=command, InstanceId=instance), left)
        if clock.now() > deadline:
            if invocation is not None:
                LOGGER.info("enrolment read late")
            return None
        if invocation is not None and invocation.get("Status") in ENDED:
            return invocation
        if deadline - clock.now() <= POLL_SECONDS:
            return None
        clock.sleep(POLL_SECONDS)
    return None


def _result(invocation: Mapping[str, Any] | None) -> Enrolled | EnrolCause:
    if invocation is None:
        return EnrolCause.NO_RESULT
    if invocation.get("Status") != SUCCESS:
        return cause_of(invocation)
    # The standard output and nothing else: what the program wrote to its error stream is not read.
    lines = two_lines(invocation.get("StandardOutputContent"))
    return EnrolCause.MALFORMED if lines is None else lines


def _note(table: Any, row: HostRow, instance: str, command: str) -> None:
    """Writes the command's ID on the row, without raising its version, on the four conditions."""
    condition = "launch_id = :launch AND instance_id = :instance AND #state = :launching AND "
    values: dict[str, Any] = {
        ":command": command,
        ":launch": row.launch_id,
        ":instance": instance,
        ":launching": HostState.LAUNCHING.value,
    }
    if row.enrolment_command is None:
        condition += "attribute_not_exists(enrolment_command)"
    else:
        condition += "enrolment_command = :read"
        values[":read"] = row.enrolment_command
    try:
        table.update_item(
            Key=row.key(),
            UpdateExpression="SET enrolment_command = :command",
            ConditionExpression=condition,
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues=values,
        )
    except Exception as error:  # noqa: BLE001 - a note not written leaves the attempt waiting for its command
        # The command is sent: whatever the note's fate, its result is waited for (module docstring).
        LOGGER.info("enrolment command not noted: %s", type(error).__name__)


def _send(table: Any, row: HostRow, instance: str, ssm: Any, clock: Clock, document: str) -> Enrolled | EnrolCause:
    try:
        command = ssm.send_command(DocumentName=document, InstanceIds=[instance])["Command"]["CommandId"]
    except Exception as error:  # noqa: BLE001 - the SDK's errors have no one base class; any is a failed send
        LOGGER.info("enrolment send failed: %s", type(error).__name__)
        return EnrolCause.SEND_REFUSED if _code(error) in NOT_REACHABLE else EnrolCause.SEND_FAILED
    _note(table, row, instance, command)
    return _result(_end(ssm, command, instance, clock))


def run_host_command(row: HostRow, table: Any, ssm: Any, clock: Clock, document: str) -> Enrolled | EnrolCause:
    """Steps 3 and 4 of an enrolment for a `launching` row that names an instance: the two lines,
    or why there are none. A failed attempt never raises."""
    if row.state is not HostState.LAUNCHING or row.instance_id is None:
        raise ValueError("the row is not a launching host that names an instance")
    instance = row.instance_id
    _one_request(ssm)
    with _quiet_sdk():
        if row.enrolment_command is None:
            result = _send(table, row, instance, ssm, clock, document)
        else:
            result = _result(_end(ssm, row.enrolment_command, instance, clock))
            if result in RESEND:
                result = _send(table, row, instance, ssm, clock, document)
    if isinstance(result, EnrolCause):
        LOGGER.info("enrolment attempt failed: %s", result.value)
    return result
