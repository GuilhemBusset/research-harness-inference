"""A small host launched, seen ready, removed and seen gone (agent hosts, sections 5.1, 5.3 and 8.2).

With the canary's key and through the hosts API's routes at the endpoint the smoke tests are given,
as a student's `rhi host up` and `rhi host rm` would:

1. `POST /hosts` with the size `small`, the configuration's `lifetime_min_minutes`, a name and a
   launch ID made for this run. An answer `busy` is asked again with the same body, after its
   `Retry-After`, for at most `BUSY_SECONDS`; after that, `busy` fails the test.
2. `GET /hosts/<name>` every `POLL_SECONDS` until the host reads `ready`, for at most the
   configuration's `ready_timeout_minutes` and `READY_GRACE_SECONDS` more: the sweeper ends a host
   that is not ready by then. A host that reads `ending`, or is gone, before `ready` fails the test.
3. The connection, as a student makes it (section 8.2): the CLI, `python -m rhi_cli` through the
   interpreter that runs the tests, in a home of its own, a temporary folder as `HOME` and another
   as `XDG_CONFIG_HOME` where the CLI's store holds the endpoint and the canary's key in its file
   (a build has no keychain), runs `rhi host ssh <name> -- <command>`, which makes the key pair and
   the known-hosts entry as on a laptop and connects through the proxy (`rhi_cli.proxy`), which
   starts the plugin without any `AWS_` variable of the build's. The command, `remote_command`,
   sends one request for the mock pool to the endpoint's `/v1/messages` with the host's inference
   key, which `rhi token` prints on the host, and prints the HTTP status alone. The connection
   passes when `ssh` exits 0 and the status printed is 200, within `CONNECT_SECONDS`; anything
   else fails the test with one line of `connect`'s own, which holds nothing the child printed but
   the status. What `ssh` and the proxy print goes to the test's own pipes, never to the log.
4. `POST /hosts/<name>/rm` with its launch ID.
5. `GET /hosts` every `POLL_SECONDS` until no row is the host, by its name or by its launch ID, for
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
The verification step gives, beside the variables of `../conftest.py` and `conftest.py`, and a
`PATH` on which `session-manager-plugin` and the build's OpenSSH client are found:

| Variable | Holds |
| --- | --- |
| `RHI_VERIFY_HOSTS_REASON_FILE` | The file the reason the test did not run is left in |
| `RHI_VERIFY_READY_TIMEOUT_MINUTES` | The configuration's `ready_timeout_minutes` |
| `RHI_VERIFY_LIFETIME_MIN_MINUTES` | The configuration's `lifetime_min_minutes` |
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

import rhi_cli
from rhi_cli import store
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
# The bound of the connection's child process, and of the call it makes from the host.
CONNECT_SECONDS = 120.0
CALL_SECONDS = 60
MINUTE_SECONDS = 60
# The pool the call from the host is for, and what it asks.
MOCK_POOL = "mock"
PROMPT = "Say hello."
# The folder that holds the package `rhi_cli`, which the child imports wherever it runs.
CLIENT = Path(rhi_cli.__file__).resolve().parents[1]
# The lines a connection that does not pass fails the test with: nothing the child printed but
# the status, and only when it is one.
CONNECT_EXITED = "the connection to the host failed: rhi host ssh exited {}"
CALL_ANSWERED = "the call from the host answered {}, not 200"
NO_STATUS = "no status"
CONNECT_OUTLIVED = "the connection to the host outlived two minutes"
_STATUS = re.compile(r"[0-9]{3}", re.ASCII)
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


def remote_command(endpoint: str) -> str:
    """The one shell line run on the host: one request for the mock pool to the endpoint's
    `/v1/messages`, with the key `rhi token` prints there, which the shell of the host reads, so
    it is in no word given to `ssh`; it prints the HTTP status alone, and asks nothing again."""
    body = {"model": MOCK_POOL, "max_tokens": 16, "messages": [{"role": "user", "content": PROMPT}]}
    words = [
        "curl",
        "--silent",
        "--output",
        "/dev/null",
        "--write-out",
        "%{http_code}",
        "--max-time",
        str(CALL_SECONDS),
        "--header",
        "content-type: application/json",
        "--data",
        json.dumps(body, separators=(",", ":")),
    ]
    quoted = " ".join(shlex.quote(word) for word in words)
    return f'{quoted} --header "Authorization: Bearer $(rhi token)" {shlex.quote(endpoint + "/v1/messages")}'


def run_bounded(argv: Sequence[str], env: Mapping[str, str], seconds: float) -> subprocess.CompletedProcess[str]:
    """Runs `argv` in `env`, reading /dev/null, its two streams into pipes of its own, in a session
    of its own, so that no terminal is its; what it ran with its exit status and what it printed.
    One that outlives `seconds` is killed with every process of its group, `ssh` and the proxy
    among them, and raises `subprocess.TimeoutExpired`, without what it printed."""
    out, err, timed_out = "", "", False
    with subprocess.Popen(
        list(argv),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    ) as process:
        try:
            out, err = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    # Leaving the block closed the pipes and waited for the child: a process of the group that
    # escaped the kill and holds a pipe does not hold the test.
    if timed_out:
        raise subprocess.TimeoutExpired(list(argv), seconds)
    return subprocess.CompletedProcess(list(argv), process.returncode, out, err)


@dataclass(frozen=True)
class Connection:
    """What the connection is made with: the endpoint the smoke tests are given, the canary's key,
    the build's environment, and `run`, which runs a child process within a bound (`run_bounded`)."""

    endpoint: str
    key: str
    environ: Mapping[str, str] = field(repr=False)
    run: Callable[[Sequence[str], Mapping[str, str], float], subprocess.CompletedProcess[str]] = run_bounded


@contextmanager
def _config_home(folder: Path) -> Generator[None]:
    """`XDG_CONFIG_HOME` is `folder` in this process while the block runs, as it was after."""
    before = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = str(folder)
    try:
        yield
    finally:
        if before is None:
            del os.environ["XDG_CONFIG_HOME"]
        else:
            os.environ["XDG_CONFIG_HOME"] = before


def child_environment(environ: Mapping[str, str], home: Path, config_home: Path) -> dict[str, str]:
    """The build's environment as the child sees it: its own `HOME` and `XDG_CONFIG_HOME`, no other
    folder of the XDG's, and the folder of `rhi_cli` first on `PYTHONPATH`. The rest, `PATH` and
    the build's AWS credentials among it, is the build's: the proxy keeps the latter from the plugin."""
    env = {name: value for name, value in environ.items() if not name.startswith("XDG_")}
    path = [str(CLIENT), *filter(None, [environ.get("PYTHONPATH")])]
    return env | {"HOME": str(home), "XDG_CONFIG_HOME": str(config_home), "PYTHONPATH": os.pathsep.join(path)}


def connect(connection: Connection, *, name: str) -> None:
    """Connects to the host `name` with `rhi host ssh`, in a home of its own, and runs
    `remote_command` there. A child that exits other than 0, a status other than 200 and a child
    that outlives `CONNECT_SECONDS` each fail the test with its own line."""
    with tempfile.TemporaryDirectory(prefix="rhi-verify-home-") as folder:
        home = Path(folder)
        config_home = home / "config"
        with _config_home(config_home):
            store.save_config(store.Config(endpoint=connection.endpoint))
            store.save_key_file(connection.key)
        argv = [sys.executable, "-m", "rhi_cli", "host", "ssh", name, "--", remote_command(connection.endpoint)]
        env = child_environment(connection.environ, home, config_home)
        try:
            ran = connection.run(argv, env, CONNECT_SECONDS)
        except subprocess.TimeoutExpired:
            ran = None
    # Failed outside the handler, so that nothing of the child is chained to the failure.
    if ran is None:
        raise pytest.fail.Exception(CONNECT_OUTLIVED, pytrace=False)
    if ran.returncode != 0:
        raise pytest.fail.Exception(CONNECT_EXITED.format(ran.returncode), pytrace=False)
    status = (ran.stdout or "").strip()
    if status != "200":
        answered = status if _STATUS.fullmatch(status) else NO_STATUS
        raise pytest.fail.Exception(CALL_ANSWERED.format(answered), pytrace=False)


def lifecycle(api: Api, settings: Settings, *, name: str, launch_id: str, connection: Connection) -> None:
    """The five steps, then the final removal whatever became of them. A launch refused for a cause
    of `REASONS` leaves its reason in the settings' file, and skips the test."""
    try:
        try:
            launch(api, name=name, launch_id=launch_id, minutes=settings.lifetime_min_minutes)
        except NotRun as not_run:
            settings.reason_file.parent.mkdir(parents=True, exist_ok=True)
            settings.reason_file.write_text(not_run.reason + "\n", encoding="utf-8")
            raise pytest.skip.Exception(f"the hosts test did not run: {not_run.reason}") from None
        wait_until_ready(api, name=name, launch_id=launch_id, ready_timeout_minutes=settings.ready_timeout_minutes)
        connect(connection, name=name)
        remove(api, name=name, launch_id=launch_id)
        wait_until_gone(api, name=name, launch_id=launch_id)
    finally:
        remove_at_last(api, name=name, launch_id=launch_id)


@pytest.mark.smoke_id("host-lifecycle")
def test_a_small_host_is_launched_ready_connected_to_removed_and_gone(stack: Any) -> None:
    settings = settings_of(os.environ)
    name, launch_id = f"verify-{secrets.token_hex(4)}", secrets.token_hex(16)
    connection = Connection(endpoint=stack.endpoint, key=stack.key, environ=dict(os.environ))
    lifecycle(Api(stack.request), settings, name=name, launch_id=launch_id, connection=connection)
