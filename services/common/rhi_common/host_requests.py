"""What the hosts API and the sweeper ask the host issuer: which row to look at, and what to do
with it (agent hosts, section 5.1, "The enrolment"; section 6.3, "Its end").

The host issuer believes nothing its caller says except which row to look at: the student's GitHub
ID, the host's name and the launch ID. A request carries those three and its action, `enrol` (one
enrolment attempt) or `revoke` (the revocation of the host's key), and nothing else.

The callers' bundle holds `rhi_common` and not the issuer's package, so the request's form is
fixed here: an event is a JSON object of exactly four members, `github_id` (a whole number, zero or
more), `name` (a host's name, `rhi_common.hosts.is_name`), `launch_id` (a launch ID,
`rhi_common.hosts.is_launch_id`) and `action`. `to_event` builds one from a request, and
`from_event` reads one back, refusing any other form with a `RequestError` that names no value of
the event.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from rhi_common.hosts import is_launch_id, is_name

GITHUB_ID = "github_id"
NAME = "name"
LAUNCH_ID = "launch_id"
ACTION = "action"
MEMBERS = frozenset({GITHUB_ID, NAME, LAUNCH_ID, ACTION})


class HostAction(StrEnum):
    """What the host issuer is asked to do with the row."""

    ENROL = "enrol"
    REVOKE = "revoke"


class RequestError(ValueError):
    """An event that is not a request of the form above."""


def _github_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


@dataclass(frozen=True)
class HostRequest:
    """Which row to look at, by its student and its name, the launch it must be, and the action."""

    github_id: int
    name: str
    launch_id: str
    action: HostAction

    def __post_init__(self) -> None:
        if not _github_id(self.github_id):
            raise RequestError(f"`{GITHUB_ID}` is not a whole number, zero or more")
        if not is_name(self.name):
            raise RequestError(f"`{NAME}` is not a host's name")
        if not is_launch_id(self.launch_id):
            raise RequestError(f"`{LAUNCH_ID}` is not a launch ID")
        if not isinstance(self.action, HostAction):
            raise RequestError(f"`{ACTION}` is not an action of the host issuer")


def to_event(request: HostRequest) -> dict[str, str | int]:
    """The event of a request: a JSON object of its four members."""
    return {
        GITHUB_ID: request.github_id,
        NAME: request.name,
        LAUNCH_ID: request.launch_id,
        ACTION: request.action.value,
    }


def from_event(event: object) -> HostRequest:
    """The request an event holds; a `RequestError` for an event of any other form."""
    if not isinstance(event, Mapping) or set(event) != MEMBERS:
        raise RequestError("the event is not an object of exactly the request's four members")
    action = event[ACTION]
    if not isinstance(action, str) or action not in {member.value for member in HostAction}:
        raise RequestError(f"`{ACTION}` is not an action of the host issuer")
    return HostRequest(
        github_id=event[GITHUB_ID],
        name=event[NAME],
        launch_id=event[LAUNCH_ID],
        action=HostAction(action),
    )
