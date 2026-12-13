"""The hosts API's closed route table (agent hosts, sections 5.3 and 6.3).

| Method and path | Act | Opened by |
| --- | --- | --- |
| `POST /hosts` | Launch a host | A student's key |
| `GET /hosts` | List the student's hosts | A student's key |
| `GET /hosts/self` | The host's own end | A host's inference key |
| `GET /hosts/<name>` | Read one host | A student's key |
| `POST /hosts/<name>/set` | Move its end | A student's key |
| `POST /hosts/<name>/rm` | End it now | A student's key |
| `POST /hosts/<name>/connect` | Hand over one session to it | A student's key |

The design names four routes and gives no method or path for list, set and rm: the table follows
the issuer's precedent of a POST to a path that names the act (`POST /auth/revoke`), and so does
`connect`, the hand-off of one session that decision 14 settled (sections 6.1 and 6.2). The
client's copy of these paths is held to this module by a test of its own.

A request is in the table when its method equals an entry's and its path equals the entry's path,
compared as the client sent it, segment by segment: `<name>` stands for one segment that is a
host's name (`rhi_common.hosts.is_name`), and every other segment is compared as it is. Nothing is
decoded, normalized or folded first, so a trailing slash, another letter case or a percent-encoded
spelling is another path and finds nothing. `self` is no host's name, so `/hosts/self` is only the
host's own route.

Nothing here reads configuration or the network.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from rhi_common.hosts import is_name

NAME = "<name>"


class Act(StrEnum):
    """What a route of the table does."""

    LAUNCH = "launch"
    LIST = "list"
    SELF = "self"
    READ = "read"
    SET = "set"
    RM = "rm"
    CONNECT = "connect"


@dataclass(frozen=True)
class Route:
    """One entry of the table: its act, its method, its path, where `<name>` stands for a host's
    name, and whether a host's inference key opens it (a student's key opens every other)."""

    act: Act
    method: str
    path: str
    host_key_opens: bool = False


LAUNCH = Route(Act.LAUNCH, "POST", "/hosts")
LIST = Route(Act.LIST, "GET", "/hosts")
SELF = Route(Act.SELF, "GET", "/hosts/self", host_key_opens=True)
READ = Route(Act.READ, "GET", f"/hosts/{NAME}")
SET = Route(Act.SET, "POST", f"/hosts/{NAME}/set")
RM = Route(Act.RM, "POST", f"/hosts/{NAME}/rm")
CONNECT = Route(Act.CONNECT, "POST", f"/hosts/{NAME}/connect")

TABLE: tuple[Route, ...] = (LAUNCH, LIST, SELF, READ, SET, RM, CONNECT)


def _name_in(pattern: str, path: str) -> tuple[bool, str | None]:
    """Whether the path is the pattern's, and the name its `<name>` segment holds."""
    expected, given = pattern.split("/"), path.split("/")
    if len(expected) != len(given):
        return False, None
    name: str | None = None
    for want, got in zip(expected, given, strict=True):
        if want == NAME:
            if not is_name(got):
                return False, None
            name = got
        elif want != got:
            return False, None
    return True, name


def match(method: object, path: object) -> tuple[Route, str | None] | None:
    """The entry a request is for and the host's name its path holds (`None` for a route with no
    name); `None` when the request is outside the table."""
    if not isinstance(method, str) or not isinstance(path, str):
        return None
    for route in TABLE:
        if route.method != method:
            continue
        found, name = _name_in(route.path, path)
        if found:
            return route, name
    return None
