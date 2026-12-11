"""The host issuer's enrolment attempt (agent hosts, section 5.1, "The enrolment"; section 6.3).

`attempt_enrolment` takes a request (`rhi_common.host_requests`) and reads nothing from it but the
row's key, the student's GitHub ID and the host's name, and the launch ID the row must hold. Then:

1. **The row**, read consistently. It must be of that launch, `launching`, name an instance and not
   be past its latest end (at or after it is past) when the read has answered. Otherwise the
   attempt did nothing: `not_launching`.
2. **EC2.** The instance the row names must be listed, carry the tag `rhi-host` with the row's
   launch ID, be `running`, and have been launched less than `LATEST_END` before the read
   answered. Otherwise: `instance_refused`.
3. and 4. **The command**, `rhi_issuer.host_command.run_host_command`, given the row of step 1 and
   the enrolment document's name. One cause of its fixed list is the attempt's outcome. Two lines
   that come at or after the key's expiry, the earliest of the row's latest end, the instance's
   eighth hour and the course's end, came late: `no_result`, decided before the roster is read,
   and nothing is written.
5. **One transaction**, in this order: the roster entry read consistently just before is still
   there under the alias and the time of addition read; the student's revocation generation is
   still the row's (`generation_unchanged`); the key's record, a `StudentKey` of kind `host` with
   the row's launch ID and `host_expiry`'s expiry, is written on the condition that no key has its
   hash; and the row moves to `ready` with the key's hash and the SSH public host key, its version
   raised, on the conditions that it is still that launch, that instance, `launching` and the
   version step 1 read. A cancelled transaction writes nothing, and its outcome is the cause of the
   first condition that failed: `not_on_roster`, `generation_moved`, `key_exists`, `row_changed`.
   An entry that is not there at the read is `not_on_roster` too, with nothing written.

**Two clocks in one.** The ages of steps 1 and 2, the key's times and the log's time are wall-clock
seconds since the epoch, `AttemptClock.wall`, read again after each read that decides on one, so
that no step passes on a time taken before it waited; the command's wait is measured on the monotonic
`now` and `sleep` of `rhi_issuer.host_command.Clock`, which is a different reading.

**One outcome, one line.** An attempt ends with exactly one `Outcome`; any error the steps do
not handle, an AWS one included, ends it as `other`. It returns, for the durations of the metrics, the row's size and
creation, the instance's launch time once step 2 has read it, and for `enrolled` the time of the
transaction. It writes one structured log line (section 6.6): the alias, the host's name, the size,
the instance's ID and private address, the time and the outcome, and an error's class when there
was one: the error that ended the attempt as `other`, or else the first an AWS call of the attempt
raised, EC2's read, a send or a read of Systems Manager (other than a read of an invocation not
shown yet), the note of the command's ID on the row, or the transaction. An AWS service's error is named `ClientError`, whatever class its
client made for it. While the attempt runs, the SDK's loggers are held below a warning, so that no
debug record of a read or of the transaction carries the key's hash or the host key, and the
command function's own lines are left out for the threads of the attempt: its own, and each that
made a call of Systems Manager for it, even once the attempt has ended. A caller of the command
function other than an attempt still gets them. Nothing returned, raised or logged holds the
command's output, the key's hash, the SSH public host key or an AWS error's message.
"""

from __future__ import annotations

import datetime
import json
import logging
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from botocore.exceptions import ClientError

from rhi_common.host_records import HostRow, HostState, host_row_key
from rhi_common.host_requests import HostRequest
from rhi_common.host_settings import LATEST_END
from rhi_common.students import KeyKind, RosterEntry, StudentKey, generation_unchanged
from rhi_common.tables import KEYS, ROSTER
from rhi_issuer import host_command
from rhi_issuer.host_command import Clock, EnrolCause, Enrolled, SystemClock, run_host_command
from rhi_issuer.mint import host_expiry

LOGGER = logging.getLogger(__name__)
LOGGER.setLevel(logging.INFO)

# The tag an instance of a host carries, with its launch ID as its value, and the state it must be in.
HOST_TAG = "rhi-host"
RUNNING = "running"
# What EC2 answers a read of an instance it does not know.
UNKNOWN_INSTANCE = "InvalidInstanceID"
CANCELLED = "TransactionCanceledException"
CONDITION_FAILED = "ConditionalCheckFailed"


class Outcome(StrEnum):
    """How an attempt ended, or why the entry did not make one: a fixed list."""

    ENROLLED = "enrolled"
    NOT_LAUNCHING = "not_launching"
    INSTANCE_REFUSED = "instance_refused"
    # The command's causes, `rhi_issuer.host_command.EnrolCause`, from `send_refused` to `other`.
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
    # The transaction's causes, in the order of its four items.
    NOT_ON_ROSTER = "not_on_roster"
    GENERATION_MOVED = "generation_moved"
    KEY_EXISTS = "key_exists"
    ROW_CHANGED = "row_changed"
    # The entry's, for an event that is not a request it acts on.
    REQUEST_REFUSED = "request_refused"


if not {cause.value for cause in EnrolCause} <= {outcome.value for outcome in Outcome}:
    raise RuntimeError("a cause of the command is not an outcome of the attempt")

# The cause of each item of the transaction whose condition failed, in the items' order.
TRANSACTION_CAUSES = (Outcome.NOT_ON_ROSTER, Outcome.GENERATION_MOVED, Outcome.KEY_EXISTS, Outcome.ROW_CHANGED)


class AttemptClock(Clock, Protocol):
    """The command's monotonic clock and pause, and the wall clock's seconds since the epoch."""

    def wall(self) -> float: ...


class SystemAttemptClock(SystemClock):
    """The clocks of the process."""

    def wall(self) -> float:
        return time.time()


@dataclass(frozen=True)
class Attempt:
    """An attempt's outcome, and what the metrics' durations read: the row's size and creation once
    step 1 read the row, the instance's launch time once step 2 read it, and for `enrolled` the time
    of the transaction. Times are whole seconds since the epoch."""

    outcome: Outcome
    size: str | None = None
    created_at: int | None = None
    launch_time: int | None = None
    enrolled_at: int | None = None


class _Progress:
    """What the attempt has read so far, for its result and its line."""

    def __init__(self) -> None:
        self.row: HostRow | None = None
        self.launch_time: int | None = None
        self.enrolled_at: int | None = None
        self.error: str | None = None

    def failed(self, error: BaseException) -> None:
        """Notes an error by its class, the first one only."""
        if self.error is None:
            self.error = _class_of(error)


type RunCommand = Callable[[HostRow, Any, Any, Clock, str], Enrolled | EnrolCause]


# Marks a thread that works for an attempt: the attempt's own while it runs, and each thread that
# called Systems Manager for one, for as long as that thread lives.
_FOR_AN_ATTEMPT = threading.local()


class _OutsideAttempts(logging.Filter):
    """Leaves out the command function's lines from a thread that works for an attempt."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not getattr(_FOR_AN_ATTEMPT, "marked", False)


host_command.LOGGER.addFilter(_OutsideAttempts())


class _Watched:
    """The Systems Manager client or the hosts table as the command function is given it: the
    thread of each call is marked as working for the attempt, and an error a call raises is noted by
    its class, for the attempt's line, and raised on. A read of an invocation not shown yet is not an
    error here."""

    def __init__(self, target: Any, progress: _Progress) -> None:
        self._target = target
        self._progress = progress

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            _FOR_AN_ATTEMPT.marked = True
            try:
                return value(*args, **kwargs)
            except Exception as error:
                if _code(error) not in host_command.NOT_THERE_YET:
                    self._progress.failed(error)
                raise

        return call


@contextmanager
def _one_line() -> Generator[None]:
    """Marks the attempt's thread, so that the command function's lines are left out, and holds
    the SDK's debug records below a warning while the attempt runs. The SDK's are held by the
    command function's own counter, which a read it left behind still holds."""
    _FOR_AN_ATTEMPT.marked = True
    try:
        with host_command._quiet_sdk():  # the one counter of the SDK's levels, shared with the command's reads
            yield
    finally:
        _FOR_AN_ATTEMPT.marked = False


def _class_of(error: BaseException) -> str:
    """An error's class, and for an error of an AWS service the SDK's, `ClientError`: the class a
    client makes for one of its service's errors is named after the error's code."""
    return ClientError.__name__ if isinstance(error, ClientError) else type(error).__name__


def _code(error: BaseException) -> str:
    return str(error.response.get("Error", {}).get("Code") or "") if isinstance(error, ClientError) else ""


def _read_row(hosts: Any, request: HostRequest) -> HostRow | None:
    item = hosts.get_item(Key=host_row_key(request.github_id, request.name), ConsistentRead=True).get("Item")
    return None if item is None else HostRow.from_item(item)


def _instance(ec2: Any, instance_id: str, progress: _Progress) -> Mapping[str, Any] | None:
    """The instance as EC2 lists it, or None when EC2 does not list it."""
    try:
        reply = ec2.describe_instances(InstanceIds=[instance_id])
    except ClientError as error:
        if _code(error).startswith(UNKNOWN_INSTANCE):
            progress.failed(error)
            return None
        raise
    for reservation in reply.get("Reservations") or []:
        for instance in reservation.get("Instances") or []:
            if instance.get("InstanceId") == instance_id:
                return instance
    return None


def _launch_time(instance: Mapping[str, Any], row: HostRow, wall: float) -> float | None:
    """The instance's launch time when it passes step 2 for that row at that time, or None."""
    tags = {tag.get("Key"): tag.get("Value") for tag in instance.get("Tags") or []}
    launched = instance.get("LaunchTime")
    if tags.get(HOST_TAG) != row.launch_id or (instance.get("State") or {}).get("Name") != RUNNING:
        return None
    if not isinstance(launched, datetime.datetime) or launched.tzinfo is None:
        return None
    at = launched.timestamp()
    return at if wall - at < LATEST_END.total_seconds() else None


def _transaction(
    *, row: HostRow, entry: RosterEntry, enrolled: Enrolled, record: StudentKey, hosts: Any, keys: Any, roster: Any
) -> list[dict[str, Any]]:
    still_listed = {
        "TableName": roster.name,
        "Key": {ROSTER.partition_key.name: entry.github_id},
        "ConditionExpression": "#alias = :alias AND #added = :added",
        "ExpressionAttributeNames": {"#alias": "alias", "#added": "added_at"},
        "ExpressionAttributeValues": {":alias": entry.alias, ":added": entry.added_at},
    }
    generation = {"TableName": keys.name, **generation_unchanged(row.github_id, row.generation)}
    put = {
        "TableName": keys.name,
        "Item": record.to_item(),
        "ConditionExpression": "attribute_not_exists(#hash)",
        "ExpressionAttributeNames": {"#hash": KEYS.partition_key.name},
    }
    ready = {
        "TableName": hosts.name,
        "Key": row.key(),
        "UpdateExpression": "SET #state = :ready, key_hash = :hash, ssh_host_key = :host_key, version = :next",
        "ConditionExpression": (
            "launch_id = :launch AND instance_id = :instance AND #state = :launching AND version = :version"
        ),
        "ExpressionAttributeNames": {"#state": "state"},
        "ExpressionAttributeValues": {
            ":ready": HostState.READY.value,
            ":hash": enrolled.key_hash,
            ":host_key": enrolled.host_key,
            ":next": row.version + 1,
            ":launch": row.launch_id,
            ":instance": row.instance_id,
            ":launching": HostState.LAUNCHING.value,
            ":version": row.version,
        },
    }
    return [{"ConditionCheck": still_listed}, {"ConditionCheck": generation}, {"Put": put}, {"Update": ready}]


def _cancelled_by(error: ClientError) -> Outcome | None:
    """The cause of the first item whose condition failed, for a cancelled transaction; else None."""
    if _code(error) != CANCELLED:
        return None
    reasons = [reason.get("Code") for reason in error.response.get("CancellationReasons") or []]
    for cause, reason in zip(TRANSACTION_CAUSES, reasons, strict=False):
        if reason == CONDITION_FAILED:
            return cause
    return None


def _steps(
    request: HostRequest,
    progress: _Progress,
    *,
    hosts: Any,
    keys: Any,
    roster: Any,
    ec2: Any,
    ssm: Any,
    clock: AttemptClock,
    wall: float,
    document: str,
    course_end: datetime.date,
    run_command: RunCommand,
) -> Outcome:
    # Step 1: the row the request names, of its launch, and nothing else of the request.
    row = _read_row(hosts, request)
    if row is None or row.launch_id != request.launch_id:
        return Outcome.NOT_LAUNCHING
    progress.row = row
    if row.state is not HostState.LAUNCHING or row.instance_id is None or clock.wall() >= row.latest_end:
        return Outcome.NOT_LAUNCHING

    # Step 2: the instance, by the row's ID, checked against the row's launch.
    instance = _instance(ec2, row.instance_id, progress)
    launched = None if instance is None else instance.get("LaunchTime")
    if isinstance(launched, datetime.datetime) and launched.tzinfo is not None:
        progress.launch_time = int(launched.timestamp())
    launch_time = None if instance is None else _launch_time(instance, row, clock.wall())
    if launch_time is None:
        return Outcome.INSTANCE_REFUSED

    # Steps 3 and 4: the command and its two lines.
    result = run_command(row, _Watched(hosts, progress), _Watched(ssm, progress), clock, document)
    if isinstance(result, EnrolCause):
        return Outcome(result.value)

    # Two lines that came when their key would already have expired came late (module docstring),
    # whatever the roster holds.
    expires_at = host_expiry(row.latest_end, int(launch_time), course_end)
    if clock.wall() >= expires_at:
        return Outcome.NO_RESULT

    # Step 5: one transaction, on the entry read now.
    item = roster.get_item(Key={ROSTER.partition_key.name: row.github_id}, ConsistentRead=True).get("Item")
    if item is None:
        return Outcome.NOT_ON_ROSTER
    entry = RosterEntry.from_item(item)
    record = StudentKey(
        key_hash=result.key_hash,
        github_id=row.github_id,
        alias=entry.alias,
        installation=None,
        issued_at=int(wall),
        expires_at=expires_at,
        revoked_at=None,
        concurrency_limit=entry.concurrency_limit,
        kind=KeyKind.HOST,
        launch_id=row.launch_id,
    )
    items = _transaction(row=row, entry=entry, enrolled=result, record=record, hosts=hosts, keys=keys, roster=roster)
    at = clock.wall()
    if at >= record.expires_at:
        # The same, once the roster's read is over.
        return Outcome.NO_RESULT
    enrolled_at = int(at)
    try:
        # The table resource's client, which takes the items' values as the table resource does.
        keys.meta.client.transact_write_items(TransactItems=items)
    except ClientError as error:
        cause = _cancelled_by(error)
        if cause is None:
            raise
        progress.failed(error)
        return cause
    progress.enrolled_at = enrolled_at
    return Outcome.ENROLLED


def attempt_enrolment(
    request: HostRequest,
    *,
    hosts: Any,
    keys: Any,
    roster: Any,
    ec2: Any,
    ssm: Any,
    clock: AttemptClock,
    document: str,
    course_end: datetime.date,
    run_command: RunCommand = run_host_command,
) -> Attempt:
    """One enrolment attempt for the row the request names: its outcome, and one log line.

    `hosts`, `keys` and `roster` are table resources of the AWS SDK, `ec2` and `ssm` clients,
    `document` the name of the enrolment document and `course_end` the course's last day.
    `run_command` is steps 3 and 4. An attempt never raises: an error is the outcome `other`.
    """
    progress = _Progress()
    with _one_line():
        wall = clock.wall()
        try:
            outcome = _steps(
                request,
                progress,
                hosts=hosts,
                keys=keys,
                roster=roster,
                ec2=ec2,
                ssm=ssm,
                clock=clock,
                wall=wall,
                document=document,
                course_end=course_end,
                run_command=run_command,
            )
        except Exception as error:  # noqa: BLE001 - every attempt ends with one outcome; an error is named by its class
            outcome, progress.error = Outcome.OTHER, _class_of(error)
    row = progress.row
    line: dict[str, object] = {
        "event": "enrolment",
        "alias": None if row is None else row.alias,
        "name": request.name,
        "size": None if row is None else row.size,
        "instance_id": None if row is None else row.instance_id,
        "private_address": None if row is None else row.private_address,
        "time": int(wall),
        "outcome": outcome.value,
    }
    if progress.error is not None:
        line["error"] = progress.error
    LOGGER.info(json.dumps(line, sort_keys=True))
    return Attempt(
        outcome=outcome,
        size=None if row is None else row.size,
        created_at=None if row is None else row.created_at,
        launch_time=progress.launch_time,
        enrolled_at=progress.enrolled_at if outcome is Outcome.ENROLLED else None,
    )
