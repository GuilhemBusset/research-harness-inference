"""The rules of a host's name, lifetime and end, and what each change of its row names (agent
hosts, sections 5.1, 5.3, 5.5 and 5.6).

As a session's bounds are in `rhi_common.sessions`, a host's are here, so that the hosts API, the
sweeper and the admin CLI hold a host to the same rules. Nothing here calls anything: a function
takes the row that was read (`rhi_common.host_records.HostRow`), the time `now` in whole seconds
since the epoch and the `HostSettings` whose bounds it applies.

**Names.** A host's name is a DNS label in lower case: 1 to 63 lower-case ASCII letters, digits
and hyphens, neither the first nor the last a hyphen, and not `self`, the route of a host's own
end. A launch that names no host is given the first free of `h1`, `h2` and so on. A launch ID is
32 lower-case hexadecimal characters, what `secrets.token_hex(16)` gives.

**Lifetime.** A length is a whole number of minutes: one that is not, or is not above zero, is
`request_refused`; one under `lifetime_min_minutes` or longer than `LATEST_END` is
`lifetime_limit`. A launch ends its length after `now`, `lifetime_default_minutes` when it asks
none, and its latest end is `LATEST_END` after `now`. An end has passed once `now` is at or after
it.

**Changes.** No write to a row is blind. `moved` (`rhi host set`) and `removed` (`rhi host rm`)
return a `Change`: the row to write, at the version after the one read, and what its write names,
the launch ID, the state and the version read, and for `moved` that the end read is after `now`
and that the new end is not after the latest end. The write fails if another writer got there
first.

**Launches a minute.** A student may make `student_launches_per_minute` launches in any 60
seconds, counted over the times their student record keeps.

Every refusal is a `HostRefusal`, which carries one cause of `rhi_common.host_causes` and no
other text.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostRow, HostState
from rhi_common.host_settings import LATEST_END, HostSettings

MINUTE_SECONDS = 60
LATEST_END_SECONDS = int(LATEST_END.total_seconds())

_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_LAUNCH_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)
_OWN_ROUTE = "self"


class HostRefusal(ValueError):
    """A request the rules refuse; its only argument is the cause the API answers with."""

    def __init__(self, cause: HostCause) -> None:
        super().__init__(cause)
        self.cause = cause


@dataclass(frozen=True)
class Change:
    """A row to write, and what its write names: it fails unless the stored row still has the
    launch ID, the state and the version read and, where they are set, an end after `ends_after`
    and a latest end that `row.ends_at`, the new end, is not after: `new_end_not_after`."""

    row: HostRow
    launch_id: str
    state: HostState
    version: int
    ends_after: int | None
    new_end_not_after: int | None


def is_name(name: object) -> bool:
    """Whether `name` may name a host: a DNS label in lower case, other than `self`."""
    return isinstance(name, str) and name != _OWN_ROUTE and _NAME.fullmatch(name) is not None


def is_launch_id(value: object) -> bool:
    """Whether `value` is a launch ID: 32 lower-case hexadecimal characters."""
    return isinstance(value, str) and _LAUNCH_ID.fullmatch(value) is not None


def first_free_name(names: Iterable[str]) -> str:
    """The first of `h1`, `h2` and so on that none of the student's rows is named."""
    taken = set(names)
    return next(name for name in (f"h{n}" for n in itertools.count(1)) if name not in taken)


def _whole_minutes(minutes: object) -> int:
    """The length asked for, or `request_refused` when it is not a whole number above zero."""
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    return minutes


def _bounded_seconds(minutes: int, settings: HostSettings) -> int:
    """The length in seconds, or `lifetime_limit` when it is under the minimum or over `LATEST_END`."""
    seconds = minutes * MINUTE_SECONDS
    if minutes < settings.lifetime_min_minutes or seconds > LATEST_END_SECONDS:
        raise HostRefusal(HostCause.LIFETIME_LIMIT)
    return seconds


def launch_ends(now: int, minutes: object, settings: HostSettings) -> tuple[int, int]:
    """The end and the latest end of a host launched at `now` for `minutes`, or for
    `lifetime_default_minutes` when `minutes` is `None`."""
    asked = settings.lifetime_default_minutes if minutes is None else minutes
    return now + _bounded_seconds(_whole_minutes(asked), settings), now + LATEST_END_SECONDS


def past_end(row: HostRow, now: int) -> bool:
    """Whether the host's end, or its latest end, has passed at `now`."""
    return now >= row.ends_at or now >= row.latest_end


def _done(row: HostRow, now: int) -> bool:
    return row.state is HostState.ENDING or past_end(row, now)


def moved(
    row: HostRow,
    now: int,
    settings: HostSettings,
    *,
    minutes: object = None,
    latest: bool = False,
) -> Change:
    """The change that puts the host's end `minutes` after `now`, or at its latest end when
    `latest` is asked (`--max`); exactly one of the two is given. A malformed request is refused
    first, then a host that is ending or whose end has passed, and only then a length out of the
    bounds."""
    if (minutes is None) == (not latest):
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    asked = None if latest else _whole_minutes(minutes)
    if _done(row, now):
        raise HostRefusal(HostCause.NOT_READY)
    new_end = row.latest_end if asked is None else now + _bounded_seconds(asked, settings)
    if new_end > row.latest_end:
        raise HostRefusal(HostCause.LIFETIME_LIMIT)
    written = dataclasses.replace(row, ends_at=new_end, version=row.version + 1)
    return Change(written, row.launch_id, row.state, row.version, ends_after=now, new_end_not_after=row.latest_end)


def removed(row: HostRow, now: int) -> Change | None:
    """The change that puts the host's end at `now`, or `None` for a host that is ending or whose
    end has passed: there is nothing to write."""
    if _done(row, now):
        return None
    written = dataclasses.replace(row, ends_at=now, version=row.version + 1)
    return Change(written, row.launch_id, row.state, row.version, ends_after=None, new_end_not_after=None)


def _recent(recent_launches: Sequence[int], now: int) -> tuple[int, ...]:
    """The launches made less than 60 seconds before `now`, the second of `now` included."""
    return tuple(at for at in recent_launches if 0 <= now - at < MINUTE_SECONDS)


def launch_allowed(recent_launches: Sequence[int], now: int, settings: HostSettings) -> bool:
    """Whether the student may launch at `now`: fewer than `student_launches_per_minute` launches
    in the last 60 seconds."""
    return len(_recent(recent_launches, now)) < settings.student_launches_per_minute


def recent_launches_after(recent_launches: Sequence[int], now: int) -> tuple[int, ...]:
    """The times the student record keeps after a launch at `now`: those less than 60 seconds old,
    and `now`."""
    return (*_recent(recent_launches, now), now)
