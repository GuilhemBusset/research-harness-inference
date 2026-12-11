"""The hosts API's list, `set`, `rm` and a host's own end (`rhi_hosts.api`), against a hosts table
and a keys table that moto creates and a double of the Lambda client (tests/unit/hosts/conftest.py),
with no AWS credentials and no network."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from typing import Any

import pytest

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostRow, HostState, StudentRecord
from rhi_common.students import KeyKind
from rhi_hosts.api import CHANGE_ATTEMPTS, host_body

HOUR = 3600
LOG_FIELDS = {"act", "alias", "name", "size", "instance_id", "private_address", "time"}


def put(
    world: Any,
    name: str,
    *,
    github_id: int | None = None,
    launch: str | None = None,
    state: HostState = HostState.LAUNCHING,
    ends_at: int | None = None,
    placed: bool = False,
) -> HostRow:
    """A row stored in the hosts table, launched a minute ago for an hour."""
    placed = placed or state is HostState.READY
    row = HostRow(
        github_id=world.student if github_id is None else github_id,
        name=name,
        alias=world.alias,
        launch_id=launch or world.launch_id(),
        size="small",
        state=state,
        version=3,
        created_at=world.now - 60,
        ends_at=world.now + HOUR if ends_at is None else ends_at,
        latest_end=world.now - 60 + 8 * HOUR,
        seat=1,
        attempt=1,
        attempt_subnet=world.zones[0][1],
        instance_id="i-0000abcd" if placed else None,
        private_address="10.0.0.7" if placed else None,
        zone=world.zones[0][0] if placed else None,
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash="ab" * 32 if state is HostState.READY else None,
        ssh_host_key="ssh-ed25519 AAAA" if state is HostState.READY else None,
        ending_since=world.now - 30 if state is HostState.ENDING else None,
        unseen_since=None,
        expires_at=world.now + 10**7,
    )
    world.hosts.put_item(Item=row.to_item())
    return row


def change(world: Any, api: Any, key: str, act: str, name: str, body: object) -> tuple[int, Any]:
    return world.answered(api.answer(world.event("POST", f"/hosts/{name}/{act}", key, body)))


def refused(answered: tuple[int, Any], cause: HostCause) -> bool:
    status, body = answered
    return (status, body["error"]["code"]) == (cause.status, cause.value)


def stored(world: Any, name: str) -> dict[str, Any]:
    return world.hosts.get_item(Key=world.row(name).key(), ConsistentRead=True)["Item"]


def test_list(world: Any) -> None:
    api = world.api()
    key = world.key()
    for name in ("web", "alpha", "h2"):
        put(world, name)
    put(world, "other", github_id=4343)
    record = StudentRecord(github_id=world.student, hosts={"small": 3}, seat=1, recent_launches=(), expires_at=1)
    world.hosts.put_item(Item=record.to_item())

    status, body = world.answered(api.answer(world.event("GET", "/hosts", key)))
    assert status == 200
    assert [host["name"] for host in body["hosts"]] == ["alpha", "h2", "web"]
    for host in body["hosts"]:
        assert host == world.answered(api.answer(world.event("GET", f"/hosts/{host['name']}", key)))[1]

    nobody = world.key(github_id=5555)
    assert world.answered(api.answer(world.event("GET", "/hosts", nobody))) == (200, {"hosts": []})


def test_set(world: Any) -> None:
    api = world.api()
    key = world.key()
    row = put(world, "web")

    for body, end in (
        ({"lifetime_minutes": 30}, world.now + 30 * 60),
        ({"lifetime_minutes": 120}, world.now + 120 * 60),
        ({"max": True}, row.latest_end),
    ):
        before = world.row("web")
        status, host = change(world, api, key, "set", "web", {"launch_id": row.launch_id, **body})
        after = world.row("web")
        assert (after.ends_at, after.version) == (end, before.version + 1)
        assert (status, host) == (200, host_body(after))

    put(world, "ending", state=HostState.ENDING)
    put(world, "passed", ends_at=world.now)
    for name in ("ending", "passed"):
        answered = change(
            world, api, key, "set", name, {"launch_id": world.row(name).launch_id, "lifetime_minutes": 60}
        )
        assert refused(answered, HostCause.NOT_READY)

    for minutes in (world.api().settings.lifetime_min_minutes - 1, 8 * 60):
        answered = change(world, api, key, "set", "web", {"launch_id": row.launch_id, "lifetime_minutes": minutes})
        assert refused(answered, HostCause.LIFETIME_LIMIT)

    kept = stored(world, "web")
    for body in (
        {"launch_id": row.launch_id, "lifetime_minutes": 60, "max": True},
        {"launch_id": row.launch_id},
        {"launch_id": row.launch_id, "max": False},
        {"launch_id": row.launch_id, "lifetime_minutes": "60"},
        {"launch_id": row.launch_id, "lifetime_minutes": True},
        {"launch_id": row.launch_id, "lifetime_minutes": 0},
        {"launch_id": row.launch_id, "lifetime_minutes": 60, "name": "web"},
        {"lifetime_minutes": 60},
        [row.launch_id],
        "{",
    ):
        assert refused(change(world, api, key, "set", "web", body), HostCause.REQUEST_REFUSED)

    for name, launch in (("web", world.launch_id()), ("nothing", row.launch_id)):
        answered = change(world, api, key, "set", name, {"launch_id": launch, "max": True})
        assert refused(answered, HostCause.NOT_FOUND)
    assert stored(world, "web") == kept


def test_rm(world: Any) -> None:
    api = world.api()
    key = world.key()
    row = put(world, "web")
    world.clock.at = world.now + 100
    status, host = change(world, api, key, "rm", "web", {"launch_id": row.launch_id})
    after = world.row("web")
    assert (after.ends_at, after.version) == (world.now + 100, row.version + 1)
    assert (status, host) == (200, host_body(after))

    # A second rm: the end has passed, nothing is written, and the host is answered as it stands.
    kept = stored(world, "web")
    world.clock.at = world.now + 200
    assert change(world, api, key, "rm", "web", {"launch_id": row.launch_id}) == (200, host_body(after))
    assert stored(world, "web") == kept

    # The host has gone and a new one has its name: the old launch ID ends nothing.
    new = put(world, "web")
    assert refused(change(world, api, key, "rm", "web", {"launch_id": row.launch_id}), HostCause.NOT_FOUND)
    assert world.row("web") == new

    for body in ({}, {"launch_id": new.launch_id, "max": True}, {"launch_id": "web"}, "[]"):
        assert refused(change(world, api, key, "rm", "web", body), HostCause.REQUEST_REFUSED)
    assert world.row("web") == new


class Meddling:
    """The hosts table, where each of the first `times` calls of `update_item` is preceded by
    `meddle`, another writer's change of the row between the read and the write."""

    def __init__(self, table: Any, meddle: Callable[[], object], times: int = 1) -> None:
        self._table, self._meddle, self.times, self.writes = table, meddle, times, 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._table, name)

    def update_item(self, **call: Any) -> Any:
        self.writes += 1
        if self.times > 0:
            self.times -= 1
            self._meddle()
        return self._table.update_item(**call)


def test_a_change_in_between(world: Any) -> None:
    key = world.key()
    row = put(world, "web", placed=True)

    def ready() -> None:
        found = world.row("web")
        moved = dataclasses.replace(
            found, state=HostState.READY, version=found.version + 1, key_hash="cd" * 32, ssh_host_key="ssh-ed25519 B"
        )
        world.hosts.put_item(Item=moved.to_item())

    table = Meddling(world.hosts, ready)
    status, host = change(world, world.api(hosts=table), key, "set", "web", {"launch_id": row.launch_id, "max": True})
    after = world.row("web")
    assert (status, host["state"], host["ends_at"]) == (200, "ready", row.latest_end)
    assert (table.writes, after.state, after.ends_at, after.version) == (2, HostState.READY, row.latest_end, 5)

    other = put(world, "other", placed=True)

    def ending() -> None:
        found = world.row("other")
        moved = dataclasses.replace(found, state=HostState.ENDING, version=found.version + 1, ending_since=world.now)
        world.hosts.put_item(Item=moved.to_item())

    table = Meddling(world.hosts, ending)
    answered = change(world, world.api(hosts=table), key, "set", "other", {"launch_id": other.launch_id, "max": True})
    assert refused(answered, HostCause.NOT_READY)
    assert (world.row("other").ends_at, table.writes) == (other.ends_at, 1)

    # A row that changes before every write: `busy` after the named number of attempts.
    third = put(world, "third")

    def bump() -> None:
        found = world.row("third")
        world.hosts.put_item(Item=dataclasses.replace(found, version=found.version + 1).to_item())

    for act, body in (("set", {"lifetime_minutes": 30}), ("rm", {})):
        table = Meddling(world.hosts, bump, times=CHANGE_ATTEMPTS)
        answered = change(world, world.api(hosts=table), key, act, "third", {"launch_id": third.launch_id, **body})
        assert refused(answered, HostCause.BUSY)
        assert (table.writes, world.row("third").ends_at) == (CHANGE_ATTEMPTS, third.ends_at)
    # Only the first `set`, which wrote, asked the sweeper for a run.
    assert len(world.functions.calls) == 1


def sweeper_asked(world: Any) -> int:
    calls = [call for _, call in world.functions.calls if call["FunctionName"] == world.sweeper]
    assert all(call["InvocationType"] == "Event" for call in calls)
    return len(calls)


def test_the_sweeper_is_asked(world: Any) -> None:
    api = world.api()
    key = world.key()
    web, done = put(world, "web"), put(world, "done", state=HostState.ENDING)

    change(world, api, key, "set", "web", {"launch_id": web.launch_id, "lifetime_minutes": 30})
    assert sweeper_asked(world) == 1
    change(world, api, key, "rm", "web", {"launch_id": web.launch_id})
    assert sweeper_asked(world) == 2

    api.answer(world.event("GET", "/hosts", key))
    api.answer(world.event("GET", "/hosts/web", key))
    api.answer(world.event("GET", "/hosts/self", world.key(kind=KeyKind.HOST, launch=web.launch_id)))
    change(world, api, key, "set", "web", {"launch_id": web.launch_id, "max": True})  # not_ready
    change(world, api, key, "set", "web", {"launch_id": web.launch_id})  # request_refused
    assert change(world, api, key, "rm", "done", {"launch_id": done.launch_id})[0] == 200  # nothing written
    assert sweeper_asked(world) == 2

    # An invocation that fails leaves the answer as it is.
    other = put(world, "other")
    world.functions.fail = True
    answered = change(world, api, key, "set", "other", {"launch_id": other.launch_id, "max": True})
    after = world.row("other")
    assert answered == (200, host_body(after))
    assert after.ends_at == other.latest_end


def test_self(world: Any) -> None:
    api = world.api()
    row = put(world, "web")
    put(world, "db")
    put(world, "web", github_id=4343, launch=world.launch_id())
    host_key = world.key(kind=KeyKind.HOST, launch=row.launch_id)

    answered = world.answered(api.answer(world.event("GET", "/hosts/self", host_key)))
    assert answered == (200, {"name": "web", "ends_at": row.ends_at, "latest_end": row.latest_end})

    student = world.answered(api.answer(world.event("GET", "/hosts/self", world.key())))
    assert refused(student, HostCause.NOT_FOUND)

    for method, path in (("GET", "/hosts"), ("POST", "/hosts/web/set"), ("POST", "/hosts/web/rm")):
        answered = world.answered(api.answer(world.event(method, path, host_key, {"launch_id": row.launch_id})))
        assert refused(answered, HostCause.INVALID_KEY)
    assert world.row("web") == row

    world.hosts.delete_item(Key=row.key())
    assert refused(world.answered(api.answer(world.event("GET", "/hosts/self", host_key))), HostCause.NOT_FOUND)


def test_one_line_per_change(world: Any, capsys: pytest.CaptureFixture[str]) -> None:
    api = world.api()
    key = world.key()
    web, bare = put(world, "web", placed=True), put(world, "bare")
    world.clock.at = world.now + 5
    change(world, api, key, "set", "web", {"launch_id": web.launch_id, "lifetime_minutes": 30})
    change(world, api, key, "rm", "bare", {"launch_id": bare.launch_id})

    api.answer(world.event("GET", "/hosts", key))
    api.answer(world.event("GET", "/hosts/self", world.key(kind=KeyKind.HOST, launch=web.launch_id)))
    change(world, api, key, "set", "web", {"launch_id": web.launch_id, "lifetime_minutes": 1})  # lifetime_limit
    change(world, api, key, "rm", "web", {"launch_id": world.launch_id()})  # not_found
    change(world, api, key, "rm", "bare", {"launch_id": bare.launch_id})  # nothing written

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    common = {"alias": world.alias, "size": "small", "time": world.now + 5}
    assert lines == [
        {"act": "set", "name": "web", "instance_id": web.instance_id, "private_address": web.private_address, **common},
        {"act": "rm", "name": "bare", **common},
    ]
    assert set(lines[0]) == LOG_FIELDS
    assert set(lines[1]) == LOG_FIELDS - {"instance_id", "private_address"}
