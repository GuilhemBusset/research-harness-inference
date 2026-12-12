"""A small host launched, seen ready, removed and seen gone (agent hosts, sections 5.1, 5.3 and 8.2).

With the canary's key and through the hosts API's routes at the endpoint the smoke tests are given,
as a student's `rhi host up` and `rhi host rm` would:

1. `POST /hosts` with the size `small`, the configuration's `lifetime_min_minutes`, a name and a
   launch ID made for this run. An answer `busy` is asked again with the same body, after its
   `Retry-After`, for at most `BUSY_SECONDS`; after that, `busy` fails the test.
2. `GET /hosts/<name>` every `POLL_SECONDS` until the host reads `ready`, for at most the
   configuration's `ready_timeout_minutes` and `READY_GRACE_SECONDS` more: the sweeper ends a host
   that is not ready by then. A host that reads `ending`, or is gone, before `ready` fails the test.
3. `POST /hosts/<name>/rm` with its launch ID.
4. `GET /hosts` every `POLL_SECONDS` until no row is the host, by its name or by its launch ID, for
   at most `GONE_SECONDS`; a row with no name or no launch ID shows nothing and fails the test:
   the sweeper deletes an `ending` row once EC2 reports its instance shutting down, and that is the
   bound of the sweeper's own alarm.

Whatever happens once the launch was asked, a final step removes the host by its name and launch
ID, and ignores an answer that it is not found: the host has the minimum lifetime in any case.

**When it does not run.** A launch refused because launches are closed, the class is at its cap or
AWS had no capacity is neither a failure nor a pass: the test writes the reason, one line of
`REASONS`, to the file `RHI_VERIFY_HOSTS_REASON_FILE` names, and is skipped. The verification's
script fails a skip of this test that left no such reason (`scripts/pipeline/verify.py`). Any
other answer fails the test, `host_limit` among them, which says that an earlier run left hosts.

The test never opens launches and never changes the cap: it calls no route of the instructor's.
The verification step gives, beside the variables of `../conftest.py` and `conftest.py`:

| Variable | Holds |
| --- | --- |
| `RHI_VERIFY_HOSTS_REASON_FILE` | The file the reason the test did not run is left in |
| `RHI_VERIFY_READY_TIMEOUT_MINUTES` | The configuration's `ready_timeout_minutes` |
| `RHI_VERIFY_LIFETIME_MIN_MINUTES` | The configuration's `lifetime_min_minutes` |
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from rhi_common.host_causes import HostCause

HOSTS_REASON_FILE_VARIABLE = "RHI_VERIFY_HOSTS_REASON_FILE"
READY_TIMEOUT_MINUTES_VARIABLE = "RHI_VERIFY_READY_TIMEOUT_MINUTES"
LIFETIME_MIN_MINUTES_VARIABLE = "RHI_VERIFY_LIFETIME_MIN_MINUTES"

SIZE = "small"
READY = "ready"
ENDING = "ending"
# The client's poll, and the waits' bounds.
POLL_SECONDS = 3.0
BUSY_SECONDS = 120.0
READY_GRACE_SECONDS = 120.0
GONE_SECONDS = 300.0
MINUTE_SECONDS = 60
# The causes of a refused launch that say the test did not run, each with the reason it leaves.
REASONS: dict[str, str] = {
    HostCause.HOSTS_CLOSED: "hosts-closed",
    HostCause.CLASS_LIMIT: "class-limit",
    HostCause.CAPACITY_UNAVAILABLE: "no-capacity",
}


class NotRun(Exception):
    """The launch was refused for a cause of `REASONS`; the argument is its reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Api:
    """The hosts API as the test reaches it: `request` makes one request with the canary's key
    (`Stack.request`), `sleep` waits that many seconds and `clock` gives the time in seconds."""

    request: Callable[..., httpx.Response]
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Settings:
    """What the step gives the test: the reason's file, and the two settings of the configuration."""

    reason_file: Path
    ready_timeout_minutes: int
    lifetime_min_minutes: int


def settings_of(environ: Mapping[str, str]) -> Settings:
    """The settings the environment gives; a missing or malformed one fails the test by its name."""

    def whole(variable: str) -> int:
        value = environ.get(variable, "")
        assert value.isascii() and value.isdigit() and int(value) > 0, f"{variable} is not a whole number above zero"
        return int(value)

    named = environ.get(HOSTS_REASON_FILE_VARIABLE)
    assert named, f"{HOSTS_REASON_FILE_VARIABLE} is unset or empty: the hosts test needs it"
    return Settings(
        reason_file=Path(named),
        ready_timeout_minutes=whole(READY_TIMEOUT_MINUTES_VARIABLE),
        lifetime_min_minutes=whole(LIFETIME_MIN_MINUTES_VARIABLE),
    )


def cause_of(answer: httpx.Response) -> str | None:
    """The cause an error answer names, `None` for any other answer."""
    try:
        code = answer.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None
    return code if isinstance(code, str) else None


def _retry_after(answer: httpx.Response) -> float:
    """The seconds `Retry-After` gives, `busy`'s own when it gives none that can be read."""
    value = answer.headers.get("Retry-After", "")
    return float(value) if value.isascii() and value.isdigit() else float(HostCause.BUSY.retry_after or 0)


def _refused(what: str, answer: httpx.Response) -> str:
    return f"{what} was answered {answer.status_code} {cause_of(answer) or 'with no cause'}"


def launch(api: Api, *, name: str, launch_id: str, minutes: int) -> Mapping[str, Any]:
    """Launches a small host of `name` for `minutes`, under `launch_id`; the host the API answers.
    `busy` is asked again with the same body after its `Retry-After`, for at most `BUSY_SECONDS`
    from the first request, counted again after each wait. A cause of `REASONS` raises `NotRun`;
    any other answer fails."""
    body = {"launch_id": launch_id, "name": name, "size": SIZE, "lifetime_minutes": minutes}
    until = api.clock() + BUSY_SECONDS
    late = f"the launch was still answered busy after {BUSY_SECONDS:.0f} seconds"
    while True:
        answer = api.request("POST", "/hosts", json=body)
        if answer.status_code == 200:
            host = answer.json()
            assert _is_launch(host, name, launch_id), "the launch answered another host"
            return host
        cause = cause_of(answer)
        if cause in REASONS:
            raise NotRun(REASONS[cause])
        assert cause == HostCause.BUSY, _refused("the launch", answer)
        wait = _retry_after(answer)
        assert api.clock() + wait <= until, late
        api.sleep(wait)
        assert api.clock() <= until, late


def _is_launch(host: object, name: str, launch_id: str) -> bool:
    """Whether `host` is the API's answer for the host of `name` launched under `launch_id`."""
    return isinstance(host, dict) and host.get("name") == name and host.get("launch_id") == launch_id


def _poll(api: Api, *, path: str, seconds: float, late: str, done: Callable[[httpx.Response], bool]) -> None:
    """Reads `path` every `POLL_SECONDS`, counted from the start of the read before, until `done`
    takes an answer, for at most `seconds`: an answer received after that, or a wait that wakes
    after it, fails with `late`, as `done` fails an answer it refuses."""
    until = api.clock() + seconds
    while True:
        asked = api.clock()
        answer = api.request("GET", path)
        assert api.clock() <= until, late
        if done(answer):
            return
        assert asked + POLL_SECONDS <= until, late
        api.sleep(max(0.0, asked + POLL_SECONDS - api.clock()))
        assert api.clock() <= until, late


def wait_until_ready(api: Api, *, name: str, launch_id: str, ready_timeout_minutes: int) -> None:
    """Reads the host every `POLL_SECONDS` until it reads `ready`, for at most `ready_timeout_minutes`
    and `READY_GRACE_SECONDS` more. A host that reads `ending` or is gone before that fails, and so
    does an answer for a host of another launch."""

    def ready(answer: httpx.Response) -> bool:
        assert cause_of(answer) != HostCause.NOT_FOUND, "the host was gone before it read ready"
        assert answer.status_code == 200, _refused("a read of the host", answer)
        host = answer.json()
        assert _is_launch(host, name, launch_id), "a read of the host answered another host"
        assert host.get("state") != ENDING, "the host read ending before it read ready"
        return host.get("state") == READY

    _poll(
        api,
        path=f"/hosts/{name}",
        seconds=ready_timeout_minutes * MINUTE_SECONDS + READY_GRACE_SECONDS,
        late=f"the host did not read ready in {ready_timeout_minutes} minutes",
        done=ready,
    )


def remove(api: Api, *, name: str, launch_id: str) -> None:
    """Ends the host of `name` and `launch_id` now."""
    answer = api.request("POST", f"/hosts/{name}/rm", json={"launch_id": launch_id})
    assert answer.status_code == 200, _refused("the removal", answer)


def wait_until_gone(api: Api, *, name: str, launch_id: str) -> None:
    """Lists the hosts every `POLL_SECONDS` until neither `name` nor `launch_id` is listed, for at most
    `GONE_SECONDS`. Only a list whose every row carries its name and launch ID can show the host absent."""

    def gone(answer: httpx.Response) -> bool:
        assert answer.status_code == 200, _refused("the list of hosts", answer)
        body = answer.json()
        hosts = body.get("hosts") if isinstance(body, dict) else None
        assert isinstance(hosts, list) and all(isinstance(host, dict) for host in hosts), (
            "the list of hosts was answered with no list"
        )
        assert all(isinstance(host.get("name"), str) and isinstance(host.get("launch_id"), str) for host in hosts), (
            "the list of hosts holds a row with no name or no launch ID"
        )
        return not any(host["name"] == name or host["launch_id"] == launch_id for host in hosts)

    _poll(
        api,
        path="/hosts",
        seconds=GONE_SECONDS,
        late=f"the host was still listed {GONE_SECONDS:.0f} seconds after its removal",
        done=gone,
    )


def remove_at_last(api: Api, *, name: str, launch_id: str) -> None:
    """The final step: removes the host of `name` and `launch_id`, and ignores that it is not found."""
    answer = api.request("POST", f"/hosts/{name}/rm", json={"launch_id": launch_id})
    assert answer.status_code == 200 or cause_of(answer) == HostCause.NOT_FOUND, _refused("the final removal", answer)


def lifecycle(api: Api, settings: Settings, *, name: str, launch_id: str) -> None:
    """The four steps, then the final removal whatever became of them. A launch refused for a cause
    of `REASONS` leaves its reason in the settings' file, and skips the test."""
    try:
        try:
            launch(api, name=name, launch_id=launch_id, minutes=settings.lifetime_min_minutes)
        except NotRun as not_run:
            settings.reason_file.parent.mkdir(parents=True, exist_ok=True)
            settings.reason_file.write_text(not_run.reason + "\n", encoding="utf-8")
            raise pytest.skip.Exception(f"the hosts test did not run: {not_run.reason}") from None
        wait_until_ready(api, name=name, launch_id=launch_id, ready_timeout_minutes=settings.ready_timeout_minutes)
        remove(api, name=name, launch_id=launch_id)
        wait_until_gone(api, name=name, launch_id=launch_id)
    finally:
        remove_at_last(api, name=name, launch_id=launch_id)


@pytest.mark.smoke_id("host-lifecycle")
def test_a_small_host_is_launched_ready_removed_and_gone(stack: Any) -> None:
    settings = settings_of(os.environ)
    name, launch_id = f"verify-{secrets.token_hex(4)}", secrets.token_hex(16)
    lifecycle(Api(stack.request), settings, name=name, launch_id=launch_id)
