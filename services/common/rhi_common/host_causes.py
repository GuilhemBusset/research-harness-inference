"""The eleven causes of an error the hosts API produces, and its answer (agent hosts, section 5.3).

Students paste errors into public issues, so no error carries text from AWS or from an exception
(system design, section 5.3). An error of the hosts API names one cause of this list instead, and
says one sentence, written here and nowhere else. Each cause has the HTTP status of the design's
table. Four causes are the gateway's own (`rhi_common.causes`), with its names and statuses; their
sentences here say what they mean for hosts, so the two lists stay apart.

Three causes ask the client to come back, with a `Retry-After` header: `retry_after` is the number
of seconds, and it is `None` for the eight others. The three numbers are the defaults of the
design's section 17; whoever renders an error may give others for these three.

The limit of launches a student may make in a minute has no cause of its own: it is answered
`busy`, whose sentence says the request can be repeated, not why it could not be completed.

A sentence holds no number and no name of the deployment: limits, sizes and delays are
configuration, and a sentence is the same in every deployment.

The answer's body is the issuer's shape, `{"error": {"code", "message"}}`, which the `rhi` client
prints as `<code>: <message>` with no copy of a sentence of its own. Rendering reads no
configuration and no network: it is a pure function of its arguments.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Self


class HostCause(StrEnum):
    """Why the hosts API did not do what was asked; the value is the name the error carries."""

    status: int
    retry_after: int | None
    sentence: str

    def __new__(cls, name: str, status: int, retry_after: int | None, sentence: str) -> Self:
        cause = str.__new__(cls, name)
        cause._value_ = name
        cause.status = status
        cause.retry_after = retry_after
        cause.sentence = sentence
        return cause

    INVALID_KEY = (
        "invalid_key",
        401,
        None,
        "The API key is missing or is not valid, or this key does not open this route.",
    )
    NOT_FOUND = ("not_found", 404, None, "There is no such route, or you have no host of that name.")
    REQUEST_REFUSED = (
        "request_refused",
        400,
        None,
        "The request was refused: its body, a name, a size, a length or a launch ID is malformed.",
    )
    LIFETIME_LIMIT = (
        "lifetime_limit",
        400,
        None,
        "The end asked for is past the longest a host may last, or the length is under the shortest allowed.",
    )
    NAME_TAKEN = (
        "name_taken",
        409,
        None,
        "You already have a host of that name, from another launch: choose another name.",
    )
    NOT_READY = ("not_ready", 409, 5, "The host is not ready yet, or is ending: retry in a moment.")
    HOST_LIMIT = (
        "host_limit",
        429,
        None,
        "You are at your maximum of hosts of that size: remove one before launching another.",
    )
    CLASS_LIMIT = ("class_limit", 503, None, "The class is at its cap of hosts, or no seat is free.")
    HOSTS_CLOSED = ("hosts_closed", 503, None, "Launches of hosts are closed.")
    CAPACITY_UNAVAILABLE = (
        "capacity_unavailable",
        503,
        60,
        "AWS has no machine of that size in any zone, or the account's quota is reached: retry later.",
    )
    # Also the answer to the limit of launches a minute: the sentence names no single reason.
    BUSY = (
        "busy",
        503,
        10,
        "The platform could not complete the request now: the same command can be repeated in a moment.",
    )


# The causes that ask the client to come back: the only ones whose seconds a caller may give.
_CARRIES_RETRY_AFTER = frozenset(cause for cause in HostCause if cause.retry_after is not None)


@dataclass(frozen=True)
class HostAnswer:
    """An error of the hosts API as a whole HTTP answer: the status, the headers and the JSON body."""

    status: int
    headers: Mapping[str, str]
    body: bytes


def render(cause: HostCause, retry_after: Mapping[HostCause, int] | None = None) -> HostAnswer:
    """The answer for one cause.

    `retry_after` replaces the default seconds of the `Retry-After` header, for the causes it
    names. It may name only the causes that carry the header, with seconds that are not negative:
    anything else is a `ValueError`, so that no caller can add the header to a cause the design
    gives none.
    """
    headers = {"Content-Type": "application/json"}
    seconds = _retry_after_seconds(cause, retry_after or {})
    if seconds is not None:
        headers["Retry-After"] = str(seconds)
    body = json.dumps({"error": {"code": cause.value, "message": cause.sentence}}, separators=(",", ":"))
    return HostAnswer(status=cause.status, headers=headers, body=body.encode("ascii"))


def _retry_after_seconds(cause: HostCause, given: Mapping[HostCause, int]) -> int | None:
    for named, seconds in given.items():
        if named not in _CARRIES_RETRY_AFTER:
            raise ValueError("Retry-After was given for a cause that carries none")
        if seconds < 0:
            raise ValueError("Retry-After was given a negative number of seconds")
    return given.get(cause, cause.retry_after)
