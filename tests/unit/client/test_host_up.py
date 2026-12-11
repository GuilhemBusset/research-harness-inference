"""`rhi host up`, against a stand-in of the hosts API, on the test's clock and in a temporary home.

The stand-in (`HostsApi`, below) finds each request's route with the API's own table and answers
with the API's own bodies (`rhi_hosts.api.host_body`, `rhi_common.host_causes.render`), so the
client reads what the hosts API writes. Its clock is the CLI's: a call takes `latency` seconds, and
the CLI's sleep moves it.
"""

from __future__ import annotations

import itertools
import json
import re
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import pytest

from rhi_cli import host, login, main, store
from rhi_common.host_causes import HostCause, render
from rhi_common.host_records import HostRow, HostState
from rhi_common.hosts import first_free_name, is_launch_id
from rhi_common.keys import generate_key
from rhi_hosts import routes
from rhi_hosts.api import LAUNCH_MEMBERS, host_body

ENDPOINT = "https://example.com"
# 2027-01-15 08:00 UTC; a host ends an hour after it.
NOW = 1_800_000_000
PLACED = {
    "instance_id": "i-1234567890abcdef0",
    "private_address": "192.0.2.10",
    "zone": "zone-a",
    "key_hash": "ab" * 32,
    "ssh_host_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample",
}


def row(name: str, launch_id: str, state: HostState) -> HostRow:
    placed = PLACED if state is not HostState.LAUNCHING else dict.fromkeys(PLACED)
    return HostRow(
        github_id=4242,
        name=name,
        alias="otter",
        launch_id=launch_id,
        size="small",
        state=state,
        version=1,
        created_at=NOW,
        ends_at=NOW + 3600,
        latest_end=NOW + 8 * 3600,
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


@dataclass(frozen=True)
class Sent:
    method: str
    path: str
    body: dict[str, Any]
    at: float


@dataclass
class HostsApi:
    """The launch and the read of a host, to the stored key alone.

    `script` answers the launches in turn: `accept`, `no_answer` (the call raises), `not_json`, or a
    cause's name; once it is empty every launch is accepted. A host accepted at `t` is `ready` from
    `t + ready_after` (never when None), and from `t + ends_after` it is `ending` or gone (`ends_as`).
    """

    script: list[str] = field(default_factory=list)
    ready_after: float | None = 30
    ends_after: float | None = None
    ends_as: str = "gone"
    latency: float = 0
    now: float = 0
    key: str = field(default_factory=generate_key)

    def __post_init__(self) -> None:
        self.calls: list[Sent] = []
        self.hosts: dict[str, tuple[str, float]] = {}

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0
        self.now += seconds

    def clock(self) -> float:
        return self.now

    def launches(self) -> list[Sent]:
        return [sent for sent in self.calls if sent.method == "POST"]

    def __call__(self, call: login.Call) -> tuple[int, Any]:
        assert call.url.startswith(ENDPOINT + "/")
        sent = Sent(call.method, call.url.removeprefix(ENDPOINT), dict(call.fields or {}), self.now)
        self.calls.append(sent)
        self.now += self.latency
        if (call.headers or {}).get("Authorization") != f"Bearer {self.key}":
            return error(HostCause.INVALID_KEY)
        matched = routes.match(sent.method, sent.path)
        if matched is not None and matched[0] is routes.LAUNCH:
            return self.launch(sent.body)
        if matched is not None and matched[0] is routes.READ and matched[1] is not None:
            return self.read(matched[1], sent.at)
        return error(HostCause.NOT_FOUND)

    def launch(self, body: dict[str, Any]) -> tuple[int, Any]:
        what = self.script.pop(0) if self.script else "accept"
        if what == "no_answer":
            raise login.LoginError("example.com could not be reached: check the address and your connection.")
        if what == "not_json":
            return 502, None
        if what != "accept":
            return error(HostCause(what))
        name = body.get("name") or first_free_name(self.hosts)
        self.hosts[name] = (body["launch_id"], self.now)
        return 200, host_body(row(name, body["launch_id"], HostState.LAUNCHING))

    def read(self, name: str, at: float) -> tuple[int, Any]:
        if name not in self.hosts:
            return error(HostCause.NOT_FOUND)
        launch_id, accepted = self.hosts[name]
        if self.ends_after is not None and at - accepted >= self.ends_after:
            if self.ends_as == "gone":
                return error(HostCause.NOT_FOUND)
            return 200, host_body(row(name, launch_id, HostState.ENDING))
        ready = self.ready_after is not None and at - accepted >= self.ready_after
        return 200, host_body(row(name, launch_id, HostState.READY if ready else HostState.LAUNCHING))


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
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An empty store in a temporary home, and an empty keychain."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    before = keyring.get_keyring()
    keyring.set_keyring(MemoryKeychain())
    yield tmp_path / "rhi"
    keyring.set_keyring(before)


@pytest.fixture
def two_hours_ahead_of_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "UTC-2")
        time.tzset()
        yield
    time.tzset()


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """`rhi host up <arguments>` through `main`, logged in to the stand-in, on its clock.

    Its exit status, its output and its errors; the key is in no line of either.
    """

    def running(api: HostsApi, *arguments: str) -> tuple[int, list[str], list[str]]:
        store.save_config(store.Config(endpoint=ENDPOINT, installation=secrets.token_urlsafe(32)))
        store.save_key(api.key)
        monkeypatch.setattr(login, "http_transport", api)
        monkeypatch.setattr(time, "sleep", api.sleep)
        monkeypatch.setattr(time, "monotonic", api.clock)
        code = main.main(["host", "up", *arguments])
        out, err = capsys.readouterr()
        assert api.key not in out + err
        return code, out.splitlines(), err.splitlines()

    return running


@pytest.mark.usefixtures("two_hours_ahead_of_utc")
def test_a_launch_prints_the_accepted_and_ready_lines_each_with_its_time(run) -> None:
    api = HostsApi(ready_after=30, latency=2)
    code, out, err = run(api, "--name", "web", "--for", "1h30m")
    assert (code, err) == (0, [])
    accepted, ready = out
    assert accepted.startswith("web:") and re.search(r"accepted in 2s\b", accepted)
    # Accepted at 2s; ready from the read sent 30 seconds later, answered 2 seconds after that.
    assert ready.startswith("web:") and re.search(r"ready in 32s\b", ready)
    assert "11:00 +0200" in ready  # the host's end, 09:00 UTC, in the machine's time zone
    (launch,) = api.launches()
    assert launch.path == "/hosts"
    assert launch.body == {
        "launch_id": launch.body["launch_id"],
        "name": "web",
        "size": "small",
        "lifetime_minutes": 90,
    }
    reads = [sent for sent in api.calls if sent.method == "GET"]
    assert {sent.path for sent in reads} == {"/hosts/web"}
    assert [later.at - earlier.at for earlier, later in itertools.pairwise(reads)] == [3] * (len(reads) - 1)
    assert reads[0].at == 2 + 3


@pytest.mark.parametrize("ends_as", ["gone", "ending"])
def test_a_host_that_ends_while_it_starts_stops_the_wait(run, ends_as: str) -> None:
    api = HostsApi(ready_after=None, ends_after=20, ends_as=ends_as)
    code, out, err = run(api)
    assert code == 1
    assert len(out) == 1 and out[0].startswith("h1:")
    (line,) = err
    assert "h1 ended before it was ready" in line
    if ends_as == "gone":
        assert f"not_found: {HostCause.NOT_FOUND.sentence}" in line
    assert api.calls[-1].at == 21  # the first read at or after 20 seconds, and none after it


def test_a_host_not_ready_after_ten_minutes_stops_the_wait(run) -> None:
    api = HostsApi(ready_after=None, latency=1)
    code, out, err = run(api, "--name", "slow")
    assert code == 1
    assert len(out) == 1
    (line,) = err
    assert "slow is not ready 10 minutes after its launch" in line
    assert max(sent.at for sent in api.calls) < 600


def test_a_refusal_is_printed_as_its_cause_and_sentence(run) -> None:
    api = HostsApi(script=["hosts_closed"])
    code, out, err = run(api, "--name", "web")
    assert (code, out) == (1, [])
    assert err == [f"rhi host up: web: hosts_closed: {HostCause.HOSTS_CLOSED.sentence}"]
    assert len(api.calls) == 1


def test_a_request_sent_again_carries_the_same_launch_id(run) -> None:
    # Each answer takes four seconds; the next request goes ten seconds after it.
    api = HostsApi(script=["busy", "not_json", "no_answer", "accept"], ready_after=0, latency=4)
    code, _, err = run(api, "--name", "web")
    assert (code, err) == (0, [])
    launches = api.launches()
    assert [sent.at for sent in launches] == [0, 14, 28, 42]
    assert len({sent.body["launch_id"] for sent in launches}) == 1
    assert all(sent.body == launches[0].body for sent in launches)

    api = HostsApi(script=["busy"] * 100, latency=4)
    code, out, err = run(api, "--name", "web")
    assert (code, out) == (1, [])
    assert f"busy: {HostCause.BUSY.sentence}" in err[0]
    launches = api.launches()
    assert len({sent.body["launch_id"] for sent in launches}) == 1
    assert all(sent.at < 600 for sent in launches) and launches[-1].at + 4 + 10 >= 600


def test_count_is_not_all_or_nothing(run) -> None:
    api = HostsApi(script=["accept", "host_limit", "accept"], ready_after=6)
    code, out, err = run(api, "--name", "runner", "--count", "3")
    assert code == 1
    launches = api.launches()
    assert [sent.body["name"] for sent in launches] == ["runner-1", "runner-2", "runner-3"]
    assert len({sent.body["launch_id"] for sent in launches}) == 3
    ready = [line for line in out if "ready in" in line]
    assert [line.split(":")[0] for line in ready] == ["runner-1", "runner-3"]
    assert err == [f"rhi host up: runner-2: host_limit: {HostCause.HOST_LIMIT.sentence}"]


def test_count_without_a_name_leaves_each_name_to_the_api(run) -> None:
    api = HostsApi(ready_after=0)
    code, out, _ = run(api, "--count", "2")
    assert code == 0
    assert all("name" not in sent.body for sent in api.launches())
    assert [line.split(":")[0] for line in out if "ready in" in line] == ["h1", "h2"]


@pytest.mark.parametrize(("written", "minutes"), [("90m", 90), ("2h", 120), ("1h30m", 90), ("9h", 540), ("5m", 5)])
def test_a_length_is_read_as_whole_minutes_and_its_bounds_left_to_the_api(written: str, minutes: int) -> None:
    assert host.length_minutes(written) == minutes


@pytest.mark.parametrize("written", ["", "abc", "1.5h", "30s", "90", "m", "1h 30m", "-1h"])
def test_a_length_it_cannot_read_is_refused_before_any_call(run, written: str) -> None:
    api = HostsApi()
    with pytest.raises(SystemExit) as exit:
        run(api, "--for", written)
    assert exit.value.code == 2
    assert api.calls == []


def test_the_client_holds_to_the_api(run) -> None:
    table = {(route.method, route.path) for route in routes.TABLE}
    assert host.LAUNCH_ROUTE == (routes.LAUNCH.method, routes.LAUNCH.path)
    assert host.READ_ROUTE == (routes.READ.method, routes.READ.path)
    assert {host.LAUNCH_ROUTE, host.READ_ROUTE} <= table

    api = HostsApi(ready_after=6)
    assert run(api, "--name", "web", "--for", "2h")[0] == 0
    for sent in api.calls:
        matched = routes.match(sent.method, sent.path)
        assert matched is not None and matched[0] in (routes.LAUNCH, routes.READ)
    for sent in api.launches():
        assert set(sent.body) <= LAUNCH_MEMBERS
        assert is_launch_id(sent.body["launch_id"])

    assert set(host.LAUNCH_FIELDS) == LAUNCH_MEMBERS
    assert set(host.HOST_FIELDS) == set(host_body(row("web", host.new_launch_id(), HostState.READY)))
    assert all(is_launch_id(host.new_launch_id()) for _ in range(100))
    assert {HostCause(cause) for cause in host.CAUSES} == {HostCause.BUSY, HostCause.NOT_FOUND}
