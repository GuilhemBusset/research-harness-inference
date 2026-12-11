"""`rhi host ls`, `set` and `rm`, against a stand-in of the hosts API, on the test's clock and in a temporary home.

The stand-in (`HostsApi`) finds each route with the API's own table, reads each body with the
API's own reader (`rhi_hosts.api.change_request`), applies the API's own rules
(`rhi_common.hosts.moved` and `removed`) and answers with the API's own bodies, so the client reads
what the hosts API writes.
"""

from __future__ import annotations

import json
import secrets
import socket
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import pytest

from rhi_cli import host, login, main, store
from rhi_common.host_causes import HostCause, render
from rhi_common.host_records import HostRow, HostState
from rhi_common.host_settings import HostSettings
from rhi_common.hosts import HostRefusal, moved, removed
from rhi_common.keys import generate_key
from rhi_hosts import routes
from rhi_hosts.api import change_request, host_body

ENDPOINT = "https://example.com"
NOW = 1_800_000_000  # 2027-01-15 08:00 UTC, 10:00 in the test's time zone
PLACED = {
    "instance_id": "i-1234567890abcdef0",
    "private_address": "192.0.2.10",
    "zone": "zone-a",
    "key_hash": "ab" * 32,
    "ssh_host_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample",
}


def row(name: str, ends_in: int = 3600, state: HostState = HostState.READY) -> HostRow:
    """A host launched an hour ago, so its latest end is seven hours from now (15:00 UTC)."""
    placed = dict.fromkeys(PLACED) if state is HostState.LAUNCHING else PLACED
    return HostRow(
        github_id=4242,
        name=name,
        alias="otter",
        launch_id=host.new_launch_id(),
        size="small",
        state=state,
        version=1,
        created_at=NOW - 3600,
        ends_at=NOW + ends_in,
        latest_end=NOW + 7 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        ending_since=NOW if state is HostState.ENDING else None,
        unseen_since=None,
        expires_at=NOW + 100 * 86400,
        **placed,
    )


def error(cause: HostCause) -> tuple[int, Any]:
    answer = render(cause)
    return answer.status, json.loads(answer.body)


def refused(command: str, name: str, cause: HostCause) -> str:
    return f"rhi host {command}: {name}: {cause.value}: {cause.sentence}"


@dataclass(frozen=True)
class Sent:
    method: str
    path: str
    body: dict[str, Any]


@dataclass
class HostsApi:
    """The student's rows; `refuse` answers a change of that name with its cause, `between` runs
    once before the first change is served, and `invalid_key` refuses every call, as a host's key is."""

    rows: dict[str, HostRow]
    refuse: dict[str, HostCause] = field(default_factory=dict)
    between: Callable[[HostsApi], None] | None = None
    invalid_key: bool = False
    key: str = field(default_factory=generate_key)

    def __post_init__(self) -> None:
        self.calls: list[Sent] = []

    def changes(self) -> list[Sent]:
        return [sent for sent in self.calls if sent.method == "POST"]

    def __call__(self, call: login.Call) -> tuple[int, Any]:
        sent = Sent(call.method, call.url.removeprefix(ENDPOINT), dict(call.fields or {}))
        self.calls.append(sent)
        if self.invalid_key or (call.headers or {}).get("Authorization") != f"Bearer {self.key}":
            return error(HostCause.INVALID_KEY)
        matched = routes.match(sent.method, sent.path)
        if matched is not None and matched[0] is routes.LIST:
            return 200, {"hosts": [host_body(self.rows[name]) for name in sorted(self.rows)]}
        route, name = matched if matched is not None else (None, None)
        if route not in (routes.SET, routes.RM) or route is None or name is None:
            return error(HostCause.NOT_FOUND)
        if self.between is not None:
            self.between(self)
            self.between = None
        if name in self.refuse:
            return error(self.refuse[name])
        try:
            request = change_request(route.act, {"body": json.dumps(sent.body)})
            current = self.rows.get(name)
            if current is None or current.launch_id != request.launch_id:
                raise HostRefusal(HostCause.NOT_FOUND)
            if route is routes.SET:
                change = moved(current, NOW, HostSettings(), minutes=request.minutes, latest=request.latest)
            else:
                change = removed(current, NOW)
        except HostRefusal as refusal:
            return error(refusal.cause)
        if change is not None:
            self.rows[name] = change.row
        return 200, host_body(self.rows[name])


class MemoryKeychain(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.entries[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.entries.pop((service, username), None)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """An empty store in a temporary home, an empty keychain, and a machine two hours ahead of UTC."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    before = keyring.get_keyring()
    keyring.set_keyring(MemoryKeychain())
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "UTC-2")
        time.tzset()
        yield
    time.tzset()
    keyring.set_keyring(before)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """`rhi host <arguments>` through `main`, logged in to the stand-in, at `NOW` on the machine's clock.

    Its exit status, its output and its errors; the key is in no line of either. `stored` is the
    key file's text, when the key is stored there rather than as a login stores it.
    """

    def running(api: HostsApi, *arguments: str, stored: str | None = None) -> tuple[int, list[str], list[str]]:
        store.save_config(store.Config(endpoint=ENDPOINT, installation=secrets.token_urlsafe(32)))
        store.save_key(api.key) if stored is None else store.save_key_file(stored)
        monkeypatch.setattr(login, "http_transport", api)
        monkeypatch.setattr(time, "time", lambda: NOW)
        try:
            code = main.main(["host", *arguments])
        except SystemExit as exit:  # the parser's refusal
            assert isinstance(exit.code, int)
            code = exit.code
        out, err = capsys.readouterr()
        assert api.key not in out + err
        return code, out.splitlines(), err.splitlines()

    return running


def test_ls_prints_each_host_and_the_minutes_it_has_left(run) -> None:
    api = HostsApi(
        {
            "web": row("web", ends_in=2 * 3600 + 59),
            "build": row("build", ends_in=600, state=HostState.LAUNCHING),
            "old": row("old", ends_in=-60, state=HostState.ENDING),
        }
    )
    code, out, err = run(api, "ls")
    assert (code, err) == (0, [])
    assert [line.split() for line in out] == [
        ["build", "small", "launching", "-", "10", "min", "left"],
        ["old", "small", "ending", "192.0.2.10", "none", "left"],
        ["web", "small", "ready", "192.0.2.10", "120", "min", "left"],
    ]
    assert [(sent.method, sent.path) for sent in api.calls] == [host.LIST_ROUTE]

    code, out, err = run(HostsApi({}), "ls")
    assert (code, err) == (0, [])
    assert len(out) == 1 and "no host" in out[0]


def test_a_key_file_ending_in_a_line_break_is_sent_without_it_and_never_printed(
    run, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, api = login.http_transport, HostsApi({"web": row("web")})  # the real one, before `run` replaces it
    code, out, err = run(api, "ls", stored=api.key + "\n")
    assert (code, err, len(out)) == (0, [], 1)

    def offline(*_: Any, **__: Any) -> None:
        raise OSError("offline")

    # A key the HTTP client cannot put in a header: the call fails before any connection, keyless.
    monkeypatch.setattr(socket, "create_connection", offline)
    with pytest.raises(login.LoginError) as raised:
        transport(login.Call("GET", ENDPOINT + "/hosts", headers={"Authorization": f"Bearer {api.key}\nX"}))
    assert api.key not in "".join(traceback.format_exception(raised.value))


def test_a_hosts_key_is_refused_and_its_cause_printed(run) -> None:
    for arguments in (["ls"], ["set", "web", "--max"], ["rm", "--all"]):
        code, out, err = run(HostsApi({"web": row("web")}, invalid_key=True), *arguments)
        cause = HostCause.INVALID_KEY
        assert (code, out, err) == (1, [], [f"rhi host {arguments[0]}: {cause.value}: {cause.sentence}"])


@pytest.mark.parametrize(
    ("arguments", "body", "end"),
    [(["--for", "2h"], {"lifetime_minutes": 120}, "12:00 +0200"), (["--max"], {"max": True}, "17:00 +0200")],
)
def test_set_sends_the_listed_launch_id_and_prints_the_new_end(
    run, arguments: list[str], body: dict[str, Any], end: str
) -> None:
    api = HostsApi({"web": row("web"), "db": row("db")})
    listed = api.rows["web"].launch_id
    code, out, err = run(api, "set", "web", *arguments)
    assert (code, err) == (0, [])
    assert [sent.method for sent in api.calls] == ["GET", "POST"]
    assert api.changes() == [Sent("POST", "/hosts/web/set", {"launch_id": listed, **body})]
    (line,) = out
    assert line.startswith("web:") and end in line


@pytest.mark.parametrize(
    ("ends_in", "length", "cause"),
    [(-60, "1h", HostCause.NOT_READY), (3600, "9h", HostCause.LIFETIME_LIMIT)],
)
def test_a_set_the_api_refuses_prints_its_cause(run, ends_in: int, length: str, cause: HostCause) -> None:
    api = HostsApi({"web": row("web", ends_in=ends_in)})
    before = api.rows["web"]
    code, out, err = run(api, "set", "web", "--for", length)
    assert (code, out, err) == (1, [], [refused("set", "web", cause)])
    assert api.rows["web"] == before


def test_rm_ends_the_host_it_listed(run) -> None:
    api = HostsApi({"web": row("web"), "db": row("db")})
    listed = api.rows["web"].launch_id
    code, out, err = run(api, "rm", "web")
    assert (code, err) == (0, [])
    assert api.changes() == [Sent("POST", "/hosts/web/rm", {"launch_id": listed})]
    assert api.rows["web"].ends_at == NOW
    (line,) = out
    assert line.startswith("web:") and "10:00 +0200" in line

    # Another launch takes the name between the list and the call: the new host is not ended.
    replacement = row("web", ends_in=3 * 3600)
    api = HostsApi({"web": row("web")}, between=lambda api: api.rows.update(web=replacement))
    listed = api.rows["web"].launch_id
    code, out, err = run(api, "rm", "web")
    assert (code, out, err) == (1, [], [refused("rm", "web", HostCause.NOT_FOUND)])
    assert api.changes() == [Sent("POST", "/hosts/web/rm", {"launch_id": listed})]
    assert api.rows["web"] == replacement

    # A name the list does not hold, the key among them, is reported and nothing is sent for it.
    api = HostsApi({"web": row("web")})
    code, out, err = run(api, "rm", "ghost", api.key, "web")
    assert code == 1
    assert [line.split(":")[0] for line in out] == ["web"]
    assert [line.split(":")[1].strip() for line in err] == ["ghost", "that name"]
    assert all("names no host" in line for line in err)
    assert [sent.path for sent in api.changes()] == ["/hosts/web/rm"]


def test_all(run) -> None:
    for arguments, act, body in [
        (["set", "--all", "--for", "30m"], "set", {"lifetime_minutes": 30}),
        (["rm", "--all"], "rm", {}),
    ]:
        api = HostsApi({name: row(name) for name in ("a", "b", "c")})
        listed = {name: each.launch_id for name, each in api.rows.items()}
        code, out, err = run(api, *arguments)
        assert (code, err) == (0, [])
        assert [sent.method for sent in api.calls].count("GET") == 1
        assert api.changes() == [
            Sent("POST", f"/hosts/{name}/{act}", {"launch_id": listed[name], **body}) for name in ("a", "b", "c")
        ]
        assert [line.split(":")[0] for line in out] == ["a", "b", "c"]

        api = HostsApi({name: row(name) for name in ("a", "b", "c")}, refuse={"b": HostCause.BUSY})
        code, out, err = run(api, *arguments)
        assert code == 1
        assert len(api.changes()) == 3
        assert [line.split(":")[0] for line in out] == ["a", "c"]
        assert err == [refused(act, "b", HostCause.BUSY)]


@pytest.mark.parametrize(
    "arguments",
    [["set", "web"], ["set", "--for", "1h"], ["set", "web", "--all", "--max"], ["set", "web", "--for", "1h", "--max"]]
    + [["rm"], ["rm", "web", "--all"]],
)
def test_a_command_without_one_target_and_one_end_is_refused_before_any_call(run, arguments: list[str]) -> None:
    api = HostsApi({"web": row("web")})
    assert run(api, *arguments)[0] == 2
    assert api.calls == []
