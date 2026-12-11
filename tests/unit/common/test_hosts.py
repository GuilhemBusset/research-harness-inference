"""The rules of a host's name, lifetime and end (`rhi_common.hosts`)."""

from __future__ import annotations

import contextlib
import dataclasses
import secrets
from collections.abc import Generator

import pytest

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostRow, HostState
from rhi_common.host_settings import HostSettings
from rhi_common.hosts import (
    HostRefusal,
    first_free_name,
    is_launch_id,
    is_name,
    launch_allowed,
    launch_ends,
    moved,
    past_end,
    recent_launches_after,
    removed,
)

NOW = 1_800_000_000
SETTINGS = HostSettings()
LAUNCHING = HostRow(
    github_id=4242,
    name="web",
    alias="otter",
    launch_id="0123456789abcdef0123456789abcdef",
    size="small",
    state=HostState.LAUNCHING,
    version=2,
    created_at=NOW - 600,
    ends_at=NOW + 3000,
    latest_end=NOW - 600 + 8 * 3600,
    seat=3,
    attempt=1,
    attempt_subnet="subnet-1",
    instance_id=None,
    private_address=None,
    zone=None,
    generation=0,
    enrolment_command=None,
    enrolment_asked_at=None,
    key_hash=None,
    ssh_host_key=None,
    ending_since=None,
    unseen_since=None,
    expires_at=NOW + 86400,
)
READY = dataclasses.replace(
    LAUNCHING,
    state=HostState.READY,
    instance_id="i-1",
    private_address="192.0.2.10",
    zone="zone-a",
    key_hash="ab" * 32,
    ssh_host_key="ssh-ed25519 AAAAexample",
)
ENDING = dataclasses.replace(READY, state=HostState.ENDING, ending_since=NOW - 5)


@contextlib.contextmanager
def _refused(cause: HostCause) -> Generator[None]:
    """A refusal that carries `cause` and no other text."""
    with pytest.raises(HostRefusal) as refusal:
        yield
    assert refusal.value.args == (cause,)
    assert refusal.value.cause is cause


def test_names() -> None:
    for name in ("h1", "web", "runner-2", "a" * 63):
        assert is_name(name), name
    for name in ("", "a" * 64, "Web", "-web", "web-", "web_1", "web.1", "self", "web\n", None):
        assert not is_name(name), name
    assert first_free_name([]) == "h1"
    assert first_free_name(["h1", "web"]) == "h2"
    assert first_free_name(["h1", "h3"]) == "h2"
    assert is_launch_id(secrets.token_hex(16))
    for value in ("a" * 31, "a" * 33, "A" * 32, "g" * 32, 32):
        assert not is_launch_id(value), value


def test_launch_ends() -> None:
    assert launch_ends(NOW, None, SETTINGS) == (NOW + 3600, NOW + 8 * 3600)
    assert launch_ends(NOW, 10, SETTINGS) == (NOW + 600, NOW + 8 * 3600)
    assert launch_ends(NOW, 480, SETTINGS) == (NOW + 8 * 3600, NOW + 8 * 3600)
    for minutes in (9, 481):
        with _refused(HostCause.LIFETIME_LIMIT):
            launch_ends(NOW, minutes, SETTINGS)
    for minutes in (0, -5, 10.5, "60", True):
        with _refused(HostCause.REQUEST_REFUSED):
            launch_ends(NOW, minutes, SETTINGS)
    assert not past_end(LAUNCHING, LAUNCHING.ends_at - 1)
    assert past_end(LAUNCHING, LAUNCHING.ends_at)
    late = dataclasses.replace(LAUNCHING, ends_at=LAUNCHING.latest_end + 60)
    assert not past_end(late, late.latest_end - 1)
    assert past_end(late, late.latest_end)


def test_moved() -> None:
    assert moved(READY, NOW, SETTINGS, minutes=20).row.ends_at == NOW + 1200 < READY.ends_at
    assert moved(READY, NOW, SETTINGS, minutes=120).row.ends_at == NOW + 7200 > READY.ends_at
    assert moved(READY, NOW, SETTINGS, latest=True).row.ends_at == READY.latest_end
    with _refused(HostCause.NOT_READY):
        moved(READY, READY.ends_at, SETTINGS, minutes=60)
    with _refused(HostCause.NOT_READY):
        moved(ENDING, NOW, SETTINGS, minutes=60)
    near_latest = dataclasses.replace(READY, latest_end=NOW + 60 * 60 - 1)
    with _refused(HostCause.LIFETIME_LIMIT):
        moved(near_latest, NOW, SETTINGS, minutes=60)
    with _refused(HostCause.LIFETIME_LIMIT):
        moved(READY, NOW, SETTINGS, minutes=9)
    with _refused(HostCause.REQUEST_REFUSED):
        moved(READY, NOW, SETTINGS)
    with _refused(HostCause.REQUEST_REFUSED):
        moved(READY, NOW, SETTINGS, minutes=60, latest=True)
    with _refused(HostCause.REQUEST_REFUSED):
        moved(READY, NOW, SETTINGS, minutes=0)


@pytest.mark.parametrize("minutes", [9, 481])
def test_ended_host_refuses_a_move_before_its_bounds(minutes: int) -> None:
    for row, now in ((READY, READY.ends_at), (ENDING, NOW)):
        with _refused(HostCause.NOT_READY):
            moved(row, now, SETTINGS, minutes=minutes)


def test_removed() -> None:
    for row in (LAUNCHING, READY):
        change = removed(row, NOW)
        assert change is not None
        assert change.row.ends_at == NOW
        assert change.row.state is row.state
    assert removed(ENDING, NOW) is None
    assert removed(READY, READY.ends_at + 1) is None


def test_each_change_names_its_conditions() -> None:
    change = moved(READY, NOW, SETTINGS, minutes=30)
    assert change.row.version == READY.version + 1
    assert (change.launch_id, change.state, change.version) == (READY.launch_id, READY.state, READY.version)
    assert (change.ends_after, change.new_end_not_after) == (NOW, READY.latest_end)
    change = removed(LAUNCHING, NOW)
    assert change is not None
    assert change.row.version == LAUNCHING.version + 1
    assert (change.launch_id, change.state, change.version) == (
        LAUNCHING.launch_id,
        LAUNCHING.state,
        LAUNCHING.version,
    )
    assert (change.ends_after, change.new_end_not_after) == (None, None)


def test_launch_limit() -> None:
    six = tuple(NOW - 59 + second for second in range(6))
    assert launch_allowed(six[:5], NOW, SETTINGS)
    assert not launch_allowed(six, NOW, SETTINGS)
    assert launch_allowed(six, NOW + 1, SETTINGS)
    assert not launch_allowed((*six[1:], NOW), NOW, SETTINGS)
    assert recent_launches_after((NOW - 61, NOW - 60, NOW - 59, NOW - 1), NOW) == (NOW - 59, NOW - 1, NOW)
