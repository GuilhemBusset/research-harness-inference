"""`rhi-host-expiry` (services/hosts/image/; docs/design/agent-hosts.md, sections 4.3, 5.1 and 5.6):
a host powers itself off eight hours and five minutes after its launch, and a reboot does not start
the count again; before that, it asks the hosts API for its end and warns ten and two minutes
before it.

The program is loaded by its path, which is no package, and a start of it runs here as on a host,
with the stand-ins of tests/unit/engine/test_boot.py: a loopback server that answers as the
instance metadata does and refuses a read that carries no session token, a temporary root, and a
`systemctl` and a `wall` on the PATH that record their calls. A loopback stand-in of the hosts API
refuses a call without the host's key as a bearer token. The clock is the test's, and so is the
sleep.
install.sh is not run: its step runs with an `install` and a `systemctl` that say what they were
asked, and tests/container/test_hosts_image_install.py runs the script.
"""

from __future__ import annotations

import ast
import configparser
import importlib.util
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from rhi_cli import store

REPO = Path(__file__).resolve().parents[3]
FOLDER = REPO / "services" / "hosts" / "image"
PROGRAM, UNIT = FOLDER / "rhi_host_expiry.py", FOLDER / "rhi-host-expiry.service"

# The instance IDs of AWS's documentation, and the form of a time in an identity document.
FIRST, SECOND = "i-1234567890abcdef0", "i-0abcdef1234567890"
FORM = "%Y-%m-%dT%H:%M:%SZ"
LAUNCH = datetime(2026, 3, 1, 9, 0, 0, tzinfo=UTC)
LIFE = timedelta(hours=8, minutes=5)


def load() -> Any:
    spec = importlib.util.spec_from_file_location("rhi_host_expiry", PROGRAM)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes
    return module


expiry = load()


class Metadata(ThreadingHTTPServer):
    """The instance metadata, as IMDSv2 serves it: a session token first, then reads that carry it."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), MetadataRequest)
        self.token = secrets.token_urlsafe(24)
        # What the identity document's path answers; with None, it answers that there is none.
        self.document: str | None = None
        self.reads = 0


class Answering(BaseHTTPRequestHandler):
    def answer(self, status: int, body: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        """Nothing: the server's log is not the test's output."""


class MetadataRequest(Answering):
    def do_PUT(self) -> None:
        assert isinstance(self.server, Metadata)
        asked = self.path == "/latest/api/token" and self.headers.get("X-aws-ec2-metadata-token-ttl-seconds")
        self.answer(200, self.server.token) if asked else self.answer(400)

    def do_GET(self) -> None:
        assert isinstance(self.server, Metadata)
        if self.headers.get("X-aws-ec2-metadata-token") != self.server.token:
            self.answer(401)
            return
        self.server.reads += 1
        found = self.path == "/latest/dynamic/instance-identity/document" and self.server.document is not None
        self.answer(200, self.server.document or "") if found else self.answer(404)


class Rebooted(Exception):
    """The host is rebooted while the program waits."""


def reboot(seconds: float) -> None:
    raise Rebooted


def no_wait(seconds: float) -> None:
    raise AssertionError(f"the program waited {seconds} s")


class Host:
    """A temporary root, the stand-ins, and the clock, which only a wait of the program moves."""

    def __init__(self, folder: Path, metadata: Metadata) -> None:
        self.root, self.log, self.wall_log = folder / "root", folder / "systemctl.log", folder / "wall.log"
        self.file = self.root / expiry.STATE.relative_to("/")
        self.metadata, self.url = metadata, f"http://127.0.0.1:{metadata.server_address[1]}"
        self.clock_file = folder / "clock"
        self.clock = LAUNCH
        # At each wait: the clock, and how many calls systemctl had recorded by then.
        self.waits: list[tuple[datetime, int]] = []
        self.root.mkdir()
        (folder / "bin").mkdir()
        systemctl = folder / "bin" / "systemctl"
        systemctl.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >>{shlex.quote(str(self.log))}\n", encoding="utf-8")
        systemctl.chmod(0o755)
        # A call of wall: the clock, the arguments and the message it read, on one line.
        wall = folder / "bin" / "wall"
        clock, log = shlex.quote(str(self.clock_file)), shlex.quote(str(self.wall_log))
        wall.write_text(
            f"#!/bin/sh\n{{ printf '%s|%s|' \"$(cat {clock})\" \"$*\"; tr '\\n' ' '; printf '\\n'; }} >>{log}\n",
            encoding="utf-8",
        )
        wall.chmod(0o755)

    @property
    def clock(self) -> datetime:
        return self._clock

    @clock.setter
    def clock(self, now: datetime) -> None:
        self._clock = now
        self.clock_file.write_text(now.strftime(FORM), encoding="utf-8")

    def boot(self, instance: str, launched: datetime, now: datetime) -> None:
        """A boot of `instance` at `now`: its identity document says it was launched at `launched`."""
        self.metadata.document = json.dumps({"instanceId": instance, "pendingTime": launched.strftime(FORM)})
        self.clock = now

    def start(self, sleep: Callable[[float], None] | None = None, url: str | None = None) -> int:
        return expiry.start(metadata=url or self.url, root=self.root, now=lambda: self.clock, sleep=sleep or self.wait)

    def wait(self, seconds: float) -> None:
        self.waits.append((self.clock, len(self.calls())))
        self.clock += timedelta(seconds=seconds)

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def walls(self) -> list[tuple[datetime, str, str]]:
        """Each call of wall: the clock, its arguments and its message."""
        lines = self.wall_log.read_text(encoding="utf-8").splitlines() if self.wall_log.exists() else []
        return [(at(clock), args, message) for clock, args, message in (line.split("|", 2) for line in lines)]

    def cli_folder(self, monkeypatch: pytest.MonkeyPatch) -> Path:
        """The CLI's folder of the user ubuntu, as rhi_cli.store names it for that user's home."""
        with monkeypatch.context() as patched:
            patched.setenv("HOME", str(self.root / "home" / "ubuntu"))
            patched.delenv("XDG_CONFIG_HOME", raising=False)
            return store.config_dir()

    @staticmethod
    def enrol(folder: Path, key: str, endpoint: str) -> None:
        """What rhi-host-enrol leaves: the endpoint's address in the configuration, and the key."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / store.CONFIG_FILE).write_text(json.dumps({"endpoint": endpoint, "installation": None}), "utf-8")
        (folder / store.KEY_FILE).write_text(key, encoding="utf-8")

    def held(self) -> dict[str, str]:
        return json.loads(self.file.read_text(encoding="utf-8"))


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Host]:
    metadata = Metadata()
    threading.Thread(target=metadata.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    yield Host(tmp_path, metadata)
    metadata.shutdown()
    metadata.server_close()


def at(text: str) -> datetime:
    return datetime.strptime(text, FORM).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("launched", "end"),
    [
        ("2026-03-10T09:00:00Z", "2026-03-10T17:05:00Z"),
        ("2026-03-10T15:54:59Z", "2026-03-10T23:59:59Z"),
        ("2026-03-10T15:55:00Z", "2026-03-11T00:00:00Z"),
        ("2026-04-30T22:30:10Z", "2026-05-01T06:35:10Z"),
        ("2027-02-28T16:00:00Z", "2027-03-01T00:05:00Z"),
        ("2028-02-28T16:00:00Z", "2028-02-29T00:05:00Z"),
        ("2026-12-31T23:59:59Z", "2027-01-01T08:04:59Z"),
    ],
)
def test_the_power_off_time_is_eight_hours_and_five_minutes_after_the_pending_time(launched: str, end: str) -> None:
    # Whatever else the document holds: the time is a function of its pendingTime alone.
    for document in ({"pendingTime": launched}, {"pendingTime": launched, "instanceId": FIRST, "region": None}):
        time = expiry.poweroff_time(document)
        assert time == at(end)
        assert time.utcoffset() == timedelta(0)


# What a pendingTime may not be: not a text, not in the document's form, or no time of the calendar.
MALFORMED = (None, 1773133200, ["2026-03-10T09:00:00Z"], "", "2026-03-10", "2026-03-10T09:00:00")
MALFORMED += ("2026-03-10T09:00:00+00:00", "2026-03-10T09:00:00.000Z", "2026-03-10 09:00:00Z", "2026-03-10T09:00Z")
MALFORMED += ("2026-3-10T09:00:00Z", "2026-03-10T09:00:00Z\n", " 2026-03-10T09:00:00Z", "2026-03-10T09:00:00Z and more")
MALFORMED += ("2026-02-30T09:00:00Z", "2026-13-01T09:00:00Z", "2026-03-10T24:00:00Z", "2026-03-10T09:60:00Z")
MALFORMED += ("2026-03-10T09:00:60Z", "0000-03-10T09:00:00Z", "9999-12-31T23:59:59Z", "２０２６-03-10T09:00:00Z")
MISSING = ({}, {"instanceId": FIRST}, {"pendingtime": "2026-03-10T09:00:00Z"})


@pytest.mark.parametrize("document", [*MISSING, *({"pendingTime": value} for value in MALFORMED)], ids=repr)
def test_a_document_with_no_well_formed_pending_time_is_refused(document: dict[str, object]) -> None:
    with pytest.raises(expiry.Refusal):
        expiry.poweroff_time(document)


def test_the_time_survives_a_reboot_and_the_host_powers_off_at_it(host: Host) -> None:
    end = LAUNCH + LIFE
    # The stand-in is IMDSv2 only: it answers no read that comes without the token.
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback, whatever proxy is set
    with pytest.raises(urllib.error.HTTPError) as refused:
        direct.open(f"{host.url}/latest/dynamic/instance-identity/document", timeout=10)
    assert refused.value.code == 401
    assert host.metadata.reads == 0

    # The first boot: the file holds the instance and its time, under /var/lib.
    host.boot(FIRST, launched=LAUNCH, now=LAUNCH + timedelta(minutes=2))
    with pytest.raises(Rebooted):
        host.start(reboot)
    assert host.metadata.reads == 1
    assert host.file.is_relative_to(host.root / "var/lib")
    assert host.held() == {"instance_id": FIRST, "poweroff_time": end.strftime(FORM)}
    written = host.file.read_bytes()

    # A reboot three hours later, after which the document gives a later pendingTime: the time is kept.
    host.boot(FIRST, launched=LAUNCH + timedelta(hours=3), now=LAUNCH + timedelta(hours=3, minutes=1))
    with pytest.raises(Rebooted):
        host.start(reboot)
    assert host.file.read_bytes() == written
    assert host.calls() == []

    # Left running: one power-off, when the clock reaches the time the file holds and not before.
    assert host.start() == 0
    assert host.calls() == ["poweroff"]
    assert host.clock == end
    assert host.waits
    assert all(clock < end and made == 0 for clock, made in host.waits)

    # A start after the time: the power-off at once.
    host.clock = end + timedelta(minutes=20)
    assert host.start(no_wait) == 0
    assert host.calls() == ["poweroff", "poweroff"]
    assert host.file.read_bytes() == written

    # Another instance finds this file, as a host finds one a build left in the image: replaced.
    later = LAUNCH + timedelta(days=1)
    host.boot(SECOND, launched=later, now=later + timedelta(minutes=2))
    with pytest.raises(Rebooted):
        host.start(reboot)
    assert host.held() == {"instance_id": SECOND, "poweroff_time": (later + LIFE).strftime(FORM)}
    assert [path.name for path in host.file.parent.iterdir()] == [host.file.name]

    # The document cannot be read: no file, no power-off, and a failure, whatever the clock says.
    host.file.unlink()
    host.file.parent.rmdir()
    host.clock = later + timedelta(days=1)
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        nobody = f"http://127.0.0.1:{closed.getsockname()[1]}"
    unreadable = (None, "", "not JSON", "[]", '"a text"', json.dumps({"pendingTime": LAUNCH.strftime(FORM)}))
    unreadable += tuple(json.dumps({"instanceId": FIRST, "pendingTime": value}) for value in (None, "yesterday"))
    for document in unreadable:
        host.metadata.document = document
        assert host.start(no_wait) == 1, document
        assert not host.file.parent.exists(), document
    assert host.start(no_wait, url=nobody) == 1
    assert not host.file.parent.exists()
    # Two power-offs in all, the two above, and never a halt.
    assert host.calls() == ["poweroff", "poweroff"]


@pytest.mark.parametrize("left", ["not JSON", "[]", json.dumps({"instance_id": FIRST}), None])
def test_a_file_that_is_not_the_programs_does_not_keep_the_host_running(host: Host, left: str | None) -> None:
    # Whatever is where the file goes, the host powers off at its time: a file the program did
    # not write is replaced, and a file that cannot be written is done without.
    if left is None:
        host.file.parent.parent.mkdir(parents=True)
        host.file.parent.write_text("a file, where the folder goes", encoding="utf-8")
    else:
        host.file.parent.mkdir(parents=True)
        host.file.write_text(left, encoding="utf-8")
    host.boot(FIRST, launched=LAUNCH, now=LAUNCH + timedelta(hours=1))

    assert host.start() == 0
    assert host.calls() == ["poweroff"]
    assert host.clock == LAUNCH + LIFE
    assert all(made == 0 for _, made in host.waits)
    if left is not None:
        assert host.held() == {"instance_id": FIRST, "poweroff_time": (LAUNCH + LIFE).strftime(FORM)}


P = LAUNCH + LIFE  # the stored power-off time
E = at("2026-03-01T13:00:00Z")  # an end learned from the API
MINUTE = timedelta(minutes=1)
A = expiry.Act


def test_an_ask_is_due_five_minutes_after_the_last_and_at_once_before_the_first() -> None:
    now = E - 30 * MINUTE
    assert expiry.next_act(now, E, set(), now - 5 * MINUTE, P) == (A.ASK, now)
    assert expiry.next_act(now, E, set(), now - 2 * MINUTE, P) == (A.ASK, now + 3 * MINUTE)
    assert expiry.next_act(now, E, set(), None, P) == (A.ASK, now)


def test_the_ten_minute_warning_is_due_ten_minutes_before_the_end() -> None:
    now = E - 10 * MINUTE
    assert expiry.next_act(now, E, set(), now - MINUTE, P) == (A.WARN_TEN, now)
    assert expiry.next_act(now - 3 * MINUTE, E, set(), now - 4 * MINUTE, P) == (A.WARN_TEN, now)


def test_the_two_minute_warning_is_due_two_minutes_before_the_end() -> None:
    now = E - 2 * MINUTE
    assert expiry.next_act(now, E, {(E, A.WARN_TEN)}, now - MINUTE, P) == (A.WARN_TWO, now)
    # Once written, no warning is due again for that end.
    written = {(E, A.WARN_TEN), (E, A.WARN_TWO)}
    assert expiry.next_act(now, E, written, now - MINUTE, P) == (A.ASK, now + 4 * MINUTE)


def test_when_both_warnings_are_due_at_once_only_the_two_minute_one_is() -> None:
    now = E - MINUTE
    assert expiry.next_act(now, E, set(), now - MINUTE, P) == (A.WARN_TWO, E - 2 * MINUTE)
    assert expiry.next_act(now, E, {(E, A.WARN_TWO)}, now - MINUTE, P) == (A.ASK, now + 4 * MINUTE)


def test_an_end_moved_later_after_the_ten_minute_warning_gets_its_own_warnings() -> None:
    later = E + 30 * MINUTE
    written = {(E, A.WARN_TEN)}
    assert expiry.next_act(later - 10 * MINUTE, later, written, later - 11 * MINUTE, P) == (
        A.WARN_TEN,
        later - 10 * MINUTE,
    )
    written.add((later, A.WARN_TEN))
    assert expiry.next_act(later - 2 * MINUTE, later, written, later - 3 * MINUTE, P) == (
        A.WARN_TWO,
        later - 2 * MINUTE,
    )


def test_no_warning_is_due_once_the_end_has_passed() -> None:
    now = E + MINUTE
    assert expiry.next_act(now, E, set(), now - MINUTE, P) == (A.ASK, now + 4 * MINUTE)
    assert expiry.next_act(now, E, {(E, A.WARN_TEN)}, now - MINUTE, now + MINUTE) == (A.POWEROFF, now + MINUTE)


def test_with_no_end_known_only_asks_and_the_power_off_are_due() -> None:
    now = E
    assert expiry.next_act(now, None, set(), now - MINUTE, P) == (A.ASK, now + 4 * MINUTE)
    assert expiry.next_act(now, None, set(), now - MINUTE, now + MINUTE) == (A.POWEROFF, now + MINUTE)


def test_the_power_off_comes_at_the_stored_time_whatever_the_end_and_whatever_else_is_due() -> None:
    later = P + 8 * MINUTE  # its ten-minute warning was due two minutes ago, and the ask is overdue
    assert expiry.next_act(P, later, set(), P - 6 * MINUTE, P) == (A.POWEROFF, P)
    assert expiry.next_act(P + MINUTE, later, set(), P - 6 * MINUTE, P) == (A.POWEROFF, P)
    assert expiry.next_act(P - MINUTE, P + 30 * MINUTE, set(), P - 2 * MINUTE, P) == (A.POWEROFF, P)


class HostsApi(ThreadingHTTPServer):
    """The hosts API's GET /hosts/self: it refuses a call without the key as a bearer token, and
    otherwise answers what `answer` gives for the host's clock."""

    def __init__(self, host: Host, key: str, answer: Callable[[datetime], tuple[int, str]]) -> None:
        super().__init__(("127.0.0.1", 0), HostsApiRequest)
        self.host, self.key, self.answer_at = host, key, answer
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self.asks: list[datetime] = []
        self.refused = 0


class HostsApiRequest(Answering):
    def do_GET(self) -> None:
        assert isinstance(self.server, HostsApi)
        if self.headers.get("Authorization") != f"Bearer {self.server.key}":
            self.server.refused += 1
            self.answer(401, '{"error": "unauthorized"}')
        elif self.path != "/hosts/self":
            self.answer(404)
        else:
            self.server.asks.append(self.server.host.clock)
            self.answer(*self.server.answer_at(self.server.host.clock))


def ends(end: datetime) -> tuple[int, str]:
    return 200, json.dumps({"name": "web", "ends_at": int(end.timestamp()), "latest_end": int(P.timestamp())})


def test_it_asks_for_its_end_and_warns(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setenv("no_proxy", "*")  # loopback, whatever proxy is set
    key = "rhi-" + secrets.token_urlsafe(32)
    moved, later = at("2026-03-01T14:00:00Z"), P + 55 * MINUTE

    def answer(clock: datetime) -> tuple[int, str]:
        if clock == at("2026-03-01T13:32:00Z"):
            return 500, '{"error": "internal"}'
        if clock == at("2026-03-01T13:37:00Z"):
            return 200, "not JSON"
        if clock < at("2026-03-01T12:52:00Z"):
            return ends(E)
        return ends(moved) if clock < at("2026-03-01T14:02:00Z") else ends(later)

    api = HostsApi(host, key, answer)
    threading.Thread(target=api.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError) as refused:
            direct.open(f"{api.url}/hosts/self", timeout=10)
        assert refused.value.code == 401
        api.refused = 0

        # Booted at 09:02 with no key: enrolled at 09:10, so the first ask is the one of 09:12.
        folder = host.cli_folder(monkeypatch)
        enrolled = at("2026-03-01T09:10:00Z")

        def sleep(seconds: float) -> None:
            host.wait(seconds)
            if host.clock >= enrolled and not folder.exists():
                host.enrol(folder, key, api.url)

        host.boot(FIRST, launched=LAUNCH, now=LAUNCH + 2 * MINUTE)
        assert host.start(sleep) == 0
    finally:
        api.shutdown()
        api.server_close()

    first = at("2026-03-01T09:12:00Z")
    assert api.asks == [first + 5 * MINUTE * n for n in range(95)]
    assert api.asks[-1] < P <= api.asks[-1] + 5 * MINUTE
    assert api.refused == 0
    # The ten-minute warning of the first end; then the end moved, and the error answers left it.
    walls = host.walls()
    assert [clock for clock, _, _ in walls] == [E - 10 * MINUTE, moved - 10 * MINUTE, moved - 2 * MINUTE]
    for (_, args, message), minutes in zip(walls, (10, 10, 2), strict=True):
        assert args == ""
        assert f" {minutes} minutes" in message
        assert "Nothing on it is kept" in message
    # One power-off, at the stored time, though the API's end was later.
    assert host.calls() == ["poweroff"]
    assert host.clock == P
    assert all(made == 0 for _, made in host.waits)
    assert host.held()["poweroff_time"] == P.strftime(FORM)
    written = capsys.readouterr()
    assert written.out == ""
    assert written.err.splitlines() == [
        f"rhi-host-expiry: the host ends at {end.strftime(FORM)}." for end in (E, moved, later)
    ]
    assert key not in written.err + host.wall_log.read_text(encoding="utf-8") + host.log.read_text(encoding="utf-8")


def test_an_ask_left_unanswered_does_not_delay_the_power_off(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "*")
    with socket.socket() as silent:  # takes the call and never answers
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        host.enrol(host.cli_folder(monkeypatch), "rhi-key", f"http://127.0.0.1:{silent.getsockname()[1]}")
        host.boot(FIRST, launched=LAUNCH, now=P - timedelta(seconds=1))
        started = time.monotonic()
        assert host.start() == 0
        assert time.monotonic() - started < expiry.ANSWER_SECONDS / 2
    assert host.calls() == ["poweroff"]
    assert host.clock == P


def test_a_stalled_ask_does_not_hold_back_a_warning(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    # Of the acts already due, a warning comes before an ask.
    assert expiry.next_act(E - 9 * MINUTE, E, set(), E - 16 * MINUTE, P) == (A.WARN_TEN, E - 10 * MINUTE)
    # The first ask learns an end whose ten-minute warning falls one second after the next ask, and
    # three seconds before the power-off; that ask stalls for as long as it is given.
    start = P - timedelta(minutes=5, seconds=3)
    end = start + timedelta(minutes=15, seconds=1)
    given: list[float] = []

    def ask_end(folder: Path, seconds: float) -> datetime | None:
        given.append(seconds)
        if len(given) == 1:
            return end
        host.clock += timedelta(seconds=seconds)
        return None

    monkeypatch.setattr(expiry, "ask_end", ask_end)
    host.boot(FIRST, launched=LAUNCH, now=start)
    assert host.start() == 0
    assert given == [expiry.ANSWER_SECONDS, 1.0]
    assert [clock for clock, _, _ in host.walls()] == [end - 10 * MINUTE]
    assert host.calls() == ["poweroff"]


def test_a_warning_written_late_gives_the_minutes_left(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    # The first answer comes five minutes before the end, when the ten-minute warning is due
    # already: it is written at once, and says the five minutes that are left.
    end = P - 30 * MINUTE
    monkeypatch.setattr(expiry, "ask_end", lambda folder, seconds: end)
    host.boot(FIRST, launched=LAUNCH, now=end - 5 * MINUTE)
    assert host.start() == 0
    walls = host.walls()
    assert [clock for clock, _, _ in walls] == [end - 5 * MINUTE, end - 2 * MINUTE]
    assert [" 5 minutes" in walls[0][2], " 2 minutes" in walls[1][2]] == [True, True]
    assert " 30 seconds" not in walls[0][2]
    assert expiry.minutes_left(end - timedelta(seconds=30), end) == "1 minute"
    assert expiry.minutes_left(end - timedelta(minutes=9, seconds=59), end) == "10 minutes"


def test_a_start_after_another_does_not_write_a_warning_again(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(expiry, "ask_end", lambda folder, seconds: E)
    host.boot(FIRST, launched=LAUNCH, now=E - 10 * MINUTE)

    def restart(seconds: float) -> None:
        if host.walls():
            raise Rebooted
        host.wait(seconds)

    with pytest.raises(Rebooted):
        host.start(restart)
    assert [clock for clock, _, _ in host.walls()] == [E - 10 * MINUTE]
    # The unit starts the program again a minute later: the same end, the ten-minute warning kept
    # as written, the two-minute one written at its time.
    host.clock = E - 9 * MINUTE
    assert host.start() == 0
    assert [clock for clock, _, _ in host.walls()] == [E - 10 * MINUTE, E - 2 * MINUTE]
    # Another instance does not take this one's warnings as its own.
    host.boot(SECOND, launched=LAUNCH, now=E - 10 * MINUTE)
    with pytest.raises(Rebooted):
        host.start(reboot)
    assert [clock for clock, _, _ in host.walls()][2:] == [E - 10 * MINUTE]


def test_a_warning_wall_failed_to_write_is_written_by_the_next_start(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(expiry, "ask_end", lambda folder, seconds: E)
    wall = host.wall_log.parent / "bin" / "wall"
    working = wall.read_text(encoding="utf-8")
    wall.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    host.boot(FIRST, launched=LAUNCH, now=E - 10 * MINUTE)
    with pytest.raises(Rebooted):
        host.start(reboot)
    # The unit starts the program again a minute later, with wall working: the ten-minute warning
    # is still due, and written with the nine minutes left.
    wall.write_text(working, encoding="utf-8")
    host.clock = E - 9 * MINUTE
    assert host.start() == 0
    walls = host.walls()
    assert [clock for clock, _, _ in walls] == [E - 9 * MINUTE, E - 2 * MINUTE]
    assert " 9 minutes" in walls[0][2]


def test_a_stalled_write_of_the_warnings_does_not_delay_the_power_off(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The two-minute warning is due half a second before the power-off, and the disk then stalls.
    expiry.store_time(host.file, FIRST, P)
    host.boot(FIRST, launched=LAUNCH, now=P)
    monkeypatch.setattr(expiry, "ask_end", lambda folder, seconds: P + MINUTE)
    monkeypatch.setattr(os, "fsync", lambda descriptor: time.sleep(5))
    started = time.monotonic()

    def clock() -> datetime:
        return P - timedelta(seconds=0.5 - (time.monotonic() - started))

    assert expiry.start(metadata=host.url, root=host.root, now=clock, sleep=time.sleep) == 0
    assert time.monotonic() - started < 2
    assert [" 2 minutes" in message for _, _, message in host.walls()] == [True]
    assert host.calls() == ["poweroff"]


class Answers(ThreadingHTTPServer):
    """Answers every GET with `status`, and a redirect to `location` when it is set; records whether
    each call carried an Authorization header."""

    def __init__(self, status: int, location: str = "") -> None:
        super().__init__(("127.0.0.1", 0), AnswersRequest)
        self.status, self.location, self.authorized = status, location, list[bool]()
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()


class AnswersRequest(Answering):
    def do_GET(self) -> None:
        assert isinstance(self.server, Answers)
        self.server.authorized.append("Authorization" in self.headers)
        body = json.dumps({"ends_at": int(E.timestamp())})
        self.send_response(self.server.status)
        if self.server.location:
            self.send_header("Location", self.server.location + "/hosts/self")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())


def test_only_a_200_of_the_configured_address_gives_an_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "*")
    servers = [Answers(200)]
    servers += [Answers(302, location=servers[0].url), Answers(202)]
    try:
        for server, learned in zip(servers, (E, None, None), strict=True):
            Host.enrol(tmp_path, "rhi-key", server.url)
            assert expiry.ask_end(tmp_path, 5) == learned
        # The redirect is not followed: its target never saw the key.
        assert [server.authorized for server in servers] == [[True], [True], [True]]
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def test_what_wall_and_systemctl_write_stays_out_of_its_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    for name in ("wall", "systemctl"):
        failing = tmp_path / name
        failing.write_text(f"#!/bin/sh\necho '{name}: /dev/pts/99' ; echo '{name}: /dev/pts/99' >&2\nexit 1\n")
        failing.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    expiry.warn(E - 10 * MINUTE, E, 5)
    assert expiry.poweroff() == 1
    written = capfd.readouterr()
    assert written.out == ""
    assert written.err.splitlines() == ["rhi-host-expiry: wall failed.", "rhi-host-expiry: systemctl poweroff failed."]


def test_the_program_imports_only_the_standard_library() -> None:
    # Ubuntu 24.04, the hosts' system, has Python 3.12, and the unit runs the program on it.
    tree = ast.parse(PROGRAM.read_text(encoding="utf-8"), feature_version=(3, 12))
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    }
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported
    assert imported <= sys.stdlib_module_names


def unit() -> configparser.ConfigParser:
    parsed = configparser.ConfigParser(interpolation=None)
    parsed.optionxform = str  # ty: ignore[invalid-assignment] the documented way to keep the keys' case
    parsed.read_string(UNIT.read_text(encoding="utf-8"))
    return parsed


def test_the_unit_runs_the_program_as_root_at_every_boot_and_again_whenever_it_exits() -> None:
    parsed = unit()
    assert parsed["Install"]["WantedBy"] == "multi-user.target"
    assert not [key for key in parsed["Unit"] if key.startswith(("Condition", "Assert"))]
    assert "network-online.target" in parsed["Unit"]["After"].split()
    # Ordered after it, and asking for it: nothing else of a host need want the network online.
    assert "network-online.target" in parsed["Unit"]["Wants"].split()
    # Root, which systemd gives a system unit that names no user.
    assert not {"User", "Group", "DynamicUser"} & set(parsed["Service"])
    # A service that lasts, started again however it exits and however often it has.
    assert parsed["Service"].get("Type", "simple") == "simple"
    assert parsed["Service"]["Restart"] == "always"
    assert parsed["Unit"]["StartLimitIntervalSec"] == "0"


def test_install_puts_the_program_where_the_unit_runs_it_and_enables_the_unit_without_starting_it(
    tmp_path: Path,
) -> None:
    script = (FOLDER / "install.sh").read_text(encoding="utf-8")
    # The script's step, with an `install` that says what it was asked and keeps the file it was
    # given, and a `systemctl` that says what it was asked.
    step = script.split("# --- rhi-host-expiry", 1)[1].split("\n# --- ", 1)[0].partition("\n")[2]
    before = f"""set -euo pipefail; shopt -s inherit_errexit; here='{FOLDER}' work='{tmp_path}'
install() {{ echo "install ${{*:1:$#-2}} ${{*: -1}}"; cp "${{@: -2:1}}" "$work/$(basename "${{*: -1}}")"; }}
systemctl() {{ echo "systemctl $*"; }}
"""
    ended = subprocess.run(["bash", "-c", before + step], capture_output=True, text=True, check=False)
    assert ended.returncode == 0, ended.stderr
    # The system's python3, which the step before makes the CLI's environment from.
    python = re.search(r"^uv venv --python (\S+) \S+$", script, re.MULTILINE)
    assert python is not None
    interpreter, program = shlex.split(unit()["Service"]["ExecStart"])
    assert interpreter == python[1]
    # Root's, for every user to read. Enabled, and nothing else asked of systemd: no start.
    assert ended.stdout.splitlines() == [
        f"install --owner root --group root --mode 0644 {program}",
        "install --owner root --group root --mode 0644 /etc/systemd/system/rhi-host-expiry.service",
        "systemctl enable rhi-host-expiry.service",
    ]
    assert (tmp_path / Path(program).name).read_bytes() == PROGRAM.read_bytes()
    assert (tmp_path / UNIT.name).read_bytes() == UNIT.read_bytes()


def test_ty_checks_the_program() -> None:
    # Its folder is no package root, so ty reads it only where ty.toml names it.
    checked = tomllib.loads((REPO / "ty.toml").read_text(encoding="utf-8"))["src"]["include"]
    assert PROGRAM.relative_to(REPO).as_posix() in checked
