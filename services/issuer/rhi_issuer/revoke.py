"""Revoking keys: `rhi revoke` and `rhi revoke --all` (system design, section 6.4).

A key is revoked by one write: a conditional `UpdateItem` that sets `revoked_at` on its key item,
on condition that the item is a student's key and is not revoked yet. The item stays, and the
gateway refuses a key whose item carries `revoked_at`, once its 60-second lookup cache has expired.
The revocation also holds the item's expiry to the course end plus 90 days (`rhi_common.retention`):
a key item is personal data. When the item's expiry is already earlier, that write's condition
fails and a second one, with the same condition otherwise, revokes the key without touching it.

- `revoke_key` revokes the key it is given and no other. A key that is malformed is refused
  before any table is read; one that is unknown or already revoked fails the write's condition,
  so nothing changes. An agent host's key fails it too: its write's condition also asks that the
  item is not of kind host, since a host ends by `rhi host rm`, not by a key that revokes itself
  (agent-hosts design, section 6.3). All four are `Refusal.INVALID_KEY`, one fixed answer that
  does not say which of them it was.
- `revoke_all` revokes every key of a student, its hosts' keys too, read with a consistent scan
  of the keys table, so a key stored a moment before is not missed while the index by student
  catches up. Each is revoked by that same write, without the condition on the kind; a key
  revoked in the meantime keeps its own time.

Before it reads a key, `revoke_all` raises the student's revocation generation by one, with
`raise_generation` (agent-hosts design, section 6.3; `rhi_common.students.RevocationGeneration`):
a host launched before the revocation, which has no key yet, is then never given one, and the
sweeper ends it. When the raise fails, nothing is revoked. `rhi revoke --all` (the issuer's
`POST /auth/revoke-all`), a removal from the roster and the admin's revocation reach this one
function; the erase makes the same update, `generation_raise`, in a transaction with its own guard
(`rhi_admin.privacy`).

This module logs nothing, and a key is never written: only its SHA-256 names its item.
"""

from __future__ import annotations

import datetime
from typing import Any

from botocore.exceptions import ClientError

from rhi_common import retention
from rhi_common.keys import is_valid_key, key_hash
from rhi_common.students import GENERATION, KIND, KeyKind, generation_key
from rhi_common.tables import BY_STUDENT, EXPIRES_AT, KEYS
from rhi_issuer.redeem import Refusal, Refused
from rhi_issuer.rules import every_key


def generation_raise(github_id: int, course_end: datetime.date) -> dict[str, Any]:
    """The parts of the update that raises the student's revocation generation by one, less the table's name.

    DynamoDB's `ADD` counts an absent item, or an absent count, as 0. The update also sets the
    item's expiry to the course end plus 90 days (`rhi_common.retention`): its key holds the
    student's GitHub ID.
    """
    return {
        "Key": generation_key(github_id),
        "UpdateExpression": "ADD #generation :one SET #expires = :expires",
        "ExpressionAttributeNames": {"#generation": GENERATION, "#expires": EXPIRES_AT},
        "ExpressionAttributeValues": {":one": 1, ":expires": retention.expires_at(course_end)},
    }


def raise_generation(github_id: int, *, keys: Any, course_end: datetime.date) -> int:
    """Raises the student's revocation generation by one, in one `UpdateItem`; the new generation."""
    answer = keys.update_item(**generation_raise(github_id, course_end), ReturnValues="UPDATED_NEW")
    return int(answer["Attributes"][GENERATION])


def _mark_revoked(hashed: str, now: int, keys: Any, course_end: datetime.date, *, refuse_host: bool = False) -> bool:
    """Sets `revoked_at` on the key item under that SHA-256; `False` when there is no such unrevoked key.

    With `refuse_host`, a host's key is no such key either: each write's condition asks that the
    item has no kind or another than host, so a host's key is left as it is.

    The write also holds the item's expiry to the course end plus 90 days (`rhi_common.retention`),
    so that a key written again after the course end was moved earlier expires by the new date. A
    write sets the lower expiry only on condition that the item has none or a later one; when not, a
    second write revokes the key and leaves its earlier expiry. Each write is one conditional
    `UpdateItem`, so no expiry is ever raised.
    """
    # A key item names its student; a missing item, or the lock of a login, does not.
    condition = "attribute_exists(#student) AND attribute_not_exists(#revoked)"
    names = {"#student": KEYS.index(BY_STUDENT).partition_key.name, "#revoked": "revoked_at"}
    values: dict[str, Any] = {":now": now}
    if refuse_host:
        # An item with no kind is a student's key.
        condition += " AND (attribute_not_exists(#kind) OR #kind <> :host)"
        names["#kind"] = KIND
        values[":host"] = KeyKind.HOST.value
    later = {
        "UpdateExpression": "SET #revoked = :now, #expires = :expires",
        # An item with no expiry is given one: only an earlier expiry is left as it is.
        "ConditionExpression": f"{condition} AND (attribute_not_exists(#expires) OR #expires > :expires)",
        "ExpressionAttributeNames": {**names, "#expires": EXPIRES_AT},
        "ExpressionAttributeValues": {**values, ":expires": retention.expires_at(course_end)},
    }
    earlier = {
        "UpdateExpression": "SET #revoked = :now",
        "ConditionExpression": condition,
        "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": values,
    }
    for update in (later, earlier):
        try:
            keys.update_item(Key={KEYS.partition_key.name: hashed}, **update)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            continue
        return True
    return False


def revoke_key(key: object, *, keys: Any, now: int, course_end: datetime.date) -> None:
    """Revokes that key and no other; `Refused` with `Refusal.INVALID_KEY` when it is malformed, unknown, revoked or a host's.

    `keys` is the keys table, as the table resource of the AWS SDK, `now` the time of the
    revocation in whole seconds since the epoch, and `course_end` the course's end date, which
    the key item's expiry is held to.
    """
    if not isinstance(key, str) or not is_valid_key(key):
        raise Refused(Refusal.INVALID_KEY)
    if not _mark_revoked(key_hash(key), now, keys, course_end, refuse_host=True):
        raise Refused(Refusal.INVALID_KEY)


def revoke_all(github_id: int, *, keys: Any, now: int, course_end: datetime.date) -> int:
    """Revokes every key of the student that is not revoked yet, its hosts' keys too; how many this call revoked.

    The student's revocation generation is raised first; when that write fails, no key is read or revoked.
    """
    raise_generation(github_id, keys=keys, course_end=course_end)
    return sum(
        _mark_revoked(record.key_hash, now, keys, course_end)
        for record in every_key(github_id, keys)
        if record.revoked_at is None
    )
