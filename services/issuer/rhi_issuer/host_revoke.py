"""The host issuer's revocation of a host's inference key at its end (agent hosts, section 5.1;
section 6.3, "Its end").

`revoke_host_key` takes a request (`rhi_common.host_requests`) of the action `revoke` and believes
nothing of it but which row to look at, the student's GitHub ID and the host's name, and the launch
ID the row must hold. Then:

1. **The row**, read consistently. It must be of that launch and `ending`: the sweeper ends a host
   by moving its row to `ending`, and nothing else asks for a host's key to be revoked. Otherwise:
   `not_ending`. A row that names no key's hash has nothing to revoke: `never_issued`.
2. **The key's item** under the row's hash, read consistently. None: `absent`. One that names no
   student, is not of kind `host` or carries another launch ID: `not_a_host_key`. One revoked
   already: `already_revoked`. Each of these writes nothing.
3. **One conditional write**, an `UpdateItem` that sets `revoked_at`, on condition that the item
   names a student, is of kind `host`, carries the row's launch ID and is not revoked yet. When the
   item's expiry, as step 2 read it, is later than the retention of personal rows
   (`rhi_common.retention`), the same write holds it there, as `rhi_issuer.revoke` does for a
   student's key, on condition that it is still later; otherwise the write leaves it, on condition
   that it is still not later, so that no expiry is ever raised. A host's key expires within eight
   hours, so in practice the write leaves its expiry. When the condition fails, nothing was written,
   and the item read again names the outcome of step 2; no second write is made, the sweeper asks
   again at its next run. An item that still reads as revocable then had its expiry moved between the
   read and the write: `ExpiryMoved` is raised, and the sweeper asks again too.

The gateway's lookup cache keeps a revoked key alive for up to 60 seconds, as for any key.

**One revocation, one line** (section 6.6): the alias and the instance's ID of the row once it is of
that launch, the host's name, the time and the outcome, and an error's class when one ended the
revocation, an AWS service's error being `ClientError`. While the revocation runs, the SDK's loggers
are held below a warning, so that no debug record of a read or of the write carries the key's hash.
An error that ends the revocation is raised as `RevocationFailed`, which names its class only and
chains nothing, so that the report the function's runtime makes of it holds no AWS error's message.
Nothing returned, raised or logged holds the key's hash or an AWS error's message.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Protocol

from botocore.exceptions import ClientError

from rhi_common import retention
from rhi_common.host_records import HostRow, HostState, host_row_key
from rhi_common.host_requests import HostRequest
from rhi_common.students import KIND, LAUNCH_ID, KeyKind
from rhi_common.tables import BY_STUDENT, EXPIRES_AT, KEYS
from rhi_issuer import host_command
from rhi_issuer.host_enrol import LOGGER, _class_of, _code

CONDITION_FAILED = "ConditionalCheckFailedException"
REVOKED_AT = "revoked_at"


class RevokeOutcome(StrEnum):
    """How a revocation ended: a fixed list."""

    REVOKED = "revoked"
    # Nothing left to do: the sweeper reads each of these three as revoked.
    ALREADY_REVOKED = "already_revoked"
    NEVER_ISSUED = "never_issued"
    ABSENT = "absent"
    # No row under that key, a row of another launch, or one not `ending`.
    NOT_ENDING = "not_ending"
    # An item under the hash that is not a host's key of that launch: nothing is written.
    NOT_A_HOST_KEY = "not_a_host_key"


class ExpiryMoved(RuntimeError):
    """The item's expiry moved between the read and the write, which wrote nothing."""


class RevocationFailed(RuntimeError):
    """An error ended the revocation, which had no outcome; it names the error's class only, never its
    message, which may hold the key's hash. The sweeper asks again at its next run."""

    def __init__(self, error: str | None) -> None:
        super().__init__(f"the revocation failed: {error}")
        self.error = error


class WallClock(Protocol):
    """The wall clock's seconds since the epoch."""

    def wall(self) -> float: ...


def _student() -> str:
    """The attribute a key item names its student by; a missing item, or the lock of a login, has none."""
    return KEYS.index(BY_STUDENT).partition_key.name


def _classify(item: Mapping[str, Any] | None, launch_id: str) -> RevokeOutcome | None:
    """What an item of the keys table leaves to do: an outcome, or None for a key to revoke."""
    if item is None:
        return RevokeOutcome.ABSENT
    # An item with no kind is a student's key.
    if _student() not in item or item.get(KIND) != KeyKind.HOST.value or item.get(LAUNCH_ID) != launch_id:
        return RevokeOutcome.NOT_A_HOST_KEY
    if item.get(REVOKED_AT) is not None:
        return RevokeOutcome.ALREADY_REVOKED
    return None


def _read_key(keys: Any, hashed: str) -> Mapping[str, Any] | None:
    return keys.get_item(Key={KEYS.partition_key.name: hashed}, ConsistentRead=True).get("Item")


def _write(keys: Any, row: HostRow, hashed: str, item: Mapping[str, Any], now: int, course_end: datetime.date) -> bool:
    """The one conditional write; False when its condition failed, and nothing was written."""
    held = retention.expires_at(course_end)
    expiry = item.get(EXPIRES_AT)
    names = {
        "#student": _student(),
        "#kind": KIND,
        "#launch": LAUNCH_ID,
        "#revoked": REVOKED_AT,
        "#expires": EXPIRES_AT,
    }
    values: dict[str, Any] = {":host": KeyKind.HOST.value, ":launch": row.launch_id, ":now": now, ":expires": held}
    condition = "attribute_exists(#student) AND #kind = :host AND #launch = :launch AND attribute_not_exists(#revoked)"
    if expiry is None or expiry > held:
        # An item with no expiry is given one: only an expiry not later is left as it is.
        update = "SET #revoked = :now, #expires = :expires"
        condition += " AND (attribute_not_exists(#expires) OR #expires > :expires)"
    else:
        update = "SET #revoked = :now"
        condition += " AND #expires <= :expires"
    try:
        keys.update_item(
            Key={KEYS.partition_key.name: hashed},
            UpdateExpression=update,
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as error:
        if _code(error) != CONDITION_FAILED:
            raise
        return False
    return True


def _revoke(
    request: HostRequest, row: HostRow | None, *, keys: Any, now: int, course_end: datetime.date
) -> RevokeOutcome:
    if row is None or row.launch_id != request.launch_id or row.state is not HostState.ENDING:
        return RevokeOutcome.NOT_ENDING
    if row.key_hash is None:
        return RevokeOutcome.NEVER_ISSUED
    item = _read_key(keys, row.key_hash)
    if item is None:
        return RevokeOutcome.ABSENT
    outcome = _classify(item, row.launch_id)
    if outcome is not None:
        return outcome
    if _write(keys, row, row.key_hash, item, now, course_end):
        return RevokeOutcome.REVOKED
    # The condition failed: the item read again says why, and no second write is made.
    outcome = _classify(_read_key(keys, row.key_hash), row.launch_id)
    if outcome is None:
        raise ExpiryMoved("the key's expiry moved between its read and the write")
    return outcome


def revoke_host_key(
    request: HostRequest, *, hosts: Any, keys: Any, clock: WallClock, course_end: datetime.date
) -> RevokeOutcome:
    """Revokes the key of the row the request names, when it is a host's key of that launch and the
    row is `ending`; its outcome, and one log line.

    `hosts` and `keys` are table resources of the AWS SDK, `clock` gives the time of the revocation
    and of the line, and `course_end` is the course's last day, which the retention of the item's
    expiry counts from. An error is logged by its class, and `RevocationFailed`, naming that class
    only and chaining nothing, is raised in its place: the revocation had no outcome.
    """
    wall = clock.wall()
    row: HostRow | None = None
    line: dict[str, object] = {"event": "revocation", "name": request.name, "time": int(wall)}
    failure: str | None = None
    outcome: RevokeOutcome | None = None
    try:
        with host_command._quiet_sdk():  # the one counter of the SDK's levels, shared with the enrolment
            item = hosts.get_item(Key=host_row_key(request.github_id, request.name), ConsistentRead=True).get("Item")
            read = None if item is None else HostRow.from_item(item)
            # Only a row of that launch is named in the line.
            row = read if read is not None and read.launch_id == request.launch_id else None
            outcome = _revoke(request, read, keys=keys, now=int(wall), course_end=course_end)
    except Exception as error:  # noqa: BLE001 - any error is raised again as its class only, never its message
        failure = _class_of(error)
    if failure is not None or outcome is None:
        line.update(_row_fields(row), outcome=None, error=failure)
        LOGGER.info(json.dumps(line, sort_keys=True))
        # Raised outside the handler of the error, so that the runtime's report of it chains nothing:
        # the original error's message may hold the key's hash.
        raise RevocationFailed(failure)
    line.update(_row_fields(row), outcome=outcome.value)
    LOGGER.info(json.dumps(line, sort_keys=True))
    return outcome


def _row_fields(row: HostRow | None) -> dict[str, object]:
    return {"alias": None if row is None else row.alias, "instance_id": None if row is None else row.instance_id}
