"""The hosts smoke test (tests/smoke/deployed/test_hosts.py) launches a small host for the minimum
lifetime, waits for it to read ready and for its absence within their bounds, removes it with its
launch ID, asks `busy` again with the same launch ID for at most two minutes, leaves the reason of
each cause that says it did not run and skips, fails on every other answer, and removes the host in
a final step whatever happened. Between ready and the removal it connects to the host with
`rhi host ssh` in a home of its own, within two minutes, and runs a command that calls the mock pool
with the host's key; each way that fails has its own line. A stand-in answers as the hosts API
would, with the answers of `rhi_common.host_causes`, a clock that only `sleep` moves stands for
time, and another stands for the CLI's child process: no account, no network, no host.
"""

from __future__ import annotations

import itertools
import json
import os
import runpy
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from rhi_cli import store
from rhi_common.host_causes import HostCause, render

SMOKE = Path(__file__).resolve().parents[1] / "smoke" / "deployed" / "test_hosts.py"
NAME, LAUNCH_ID = "verify-0a1b2c3d", "0123456789abcdef" * 2
READY_TIMEOUT, LIFETIME = 10, 15
START = 1000.0
ENDPOINT, CANARY_KEY = "https://example.com", "rhi-canary-key-of-the-test"
# The build's own homes, which the child must not see.
BUILD = {"HOME": "/build/home", "XDG_CONFIG_HOME": "/build/config", "XDG_DATA_HOME": "/build/data", "PATH": "/build/bin"}
# What a stood-in child prints, which no failure line may hold.
PLANTED = "planted-by-the-child"

with warnings.catch_warnings():  # the smoke tests' mark is registered by their own conftest
    warnings.simplefilter("ignore", pytest.PytestUnknownMarkWarning)
    HOSTS = runpy.run_path(str(SMOKE))


def host(state: str, launch_id: str = LAUNCH_ID) -> httpx.Response:
    return httpx.Response(200, json={"name": NAME, "size": "small", "state": state, "launch_id": launch_id})


def listed(*names: str) -> httpx.Response:
    rows = [row(name, LAUNCH_ID if name == NAME else "f" * 32) for name in names]
    return httpx.Response(200, json={"hosts": rows})


def row(name: object, launch_id: object) -> dict[str, object]:
    return {"name": name, "size": "small", "state": "ending", "launch_id": launch_id}


def error(cause: HostCause) -> httpx.Response:
    answer = render(cause)
    return httpx.Response(answer.status, headers=dict(answer.headers), content=answer.body)


class Api:
    """The hosts API as the test reaches it: each route answers from its own list, in order, the
    last answer again once the list is used up, `took` seconds after it was asked. It records each
    request: the time it was asked, the method, the path and the body."""

    def __init__(
        self,
        *,
        launch: Sequence[httpx.Response] = (host("launching"),),
        read: Sequence[httpx.Response] = (host("launching"), host("ready")),
        rm: Sequence[httpx.Response] = (host("ending"), error(HostCause.NOT_FOUND)),
        hosts: Sequence[httpx.Response] = (listed(NAME), listed()),
        took: float = 0.0,
    ) -> None:
        self.took = took
        self.answers = {"launch": list(launch), "read": list(read), "rm": list(rm), "list": list(hosts)}
        self.now = START
        self.calls: list[tuple[float, str, str, Any]] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0
        self.now += seconds

    def request(self, method: str, path: str, **arguments: Any) -> httpx.Response:
        assert set(arguments) <= {"json"}
        self.calls.append((self.now, method, path, arguments.get("json")))
        route = {
            ("POST", "/hosts"): "launch",
            ("GET", "/hosts"): "list",
            ("GET", f"/hosts/{NAME}"): "read",
            ("POST", f"/hosts/{NAME}/rm"): "rm",
        }[(method, path)]
        queue = self.answers[route]
        self.now += self.took
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def made(self, method: str, path: str) -> list[tuple[float, Any]]:
        return [(at, body) for at, m, p, body in self.calls if (m, p) == (method, path)]

    def order(self) -> list[str]:
        """The requests in order, each repeat of the one before it folded into it."""
        steps = [f"{method} {path}" for _, method, path, _ in self.calls]
        return [step for at, step in enumerate(steps) if at == 0 or steps[at - 1] != step]


class Child:
    """The CLI's child process, stood in: it records, in `api`'s requests as `SSH <name>`, each run,
    with its command line, its environment, its bound and what the CLI's store held in the home it
    was given, and exits `code` having printed `out`, and `PLANTED` on its error stream, or outlives
    its bound when `code` is None."""

    def __init__(self, api: Api, code: int | None = 0, out: str = "200\n") -> None:
        self.api, self.code, self.out = api, code, out
        self.runs: list[dict[str, Any]] = []

    def __call__(self, argv: Sequence[str], env: Mapping[str, str], seconds: float) -> subprocess.CompletedProcess[str]:
        self.api.calls.append((self.api.now, "SSH", argv[5], None))
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("XDG_CONFIG_HOME", env["XDG_CONFIG_HOME"])
            key_mode = stat.S_IMODE((store.config_dir() / store.KEY_FILE).stat().st_mode)
            held = (store.load_config().endpoint, store.load_key_file(), key_mode)
        self.runs.append({"argv": list(argv), "env": dict(env), "seconds": seconds, "held": held})
        if self.code is None:
            raise subprocess.TimeoutExpired(list(argv), seconds, output=PLANTED, stderr=PLANTED)
        return subprocess.CompletedProcess(list(argv), self.code, self.out, PLANTED)


def lifecycle(api: Api, tmp_path: Path, child: Child | None = None) -> Path:
    """The smoke test's steps against `api`, connecting with `child`; the file its reason goes to."""
    reason = tmp_path / "build" / "hosts-not-run"
    settings = HOSTS["Settings"](reason_file=reason, ready_timeout_minutes=READY_TIMEOUT, lifetime_min_minutes=LIFETIME)
    connection = HOSTS["Connection"](endpoint=ENDPOINT, key=CANARY_KEY, environ=BUILD, run=child or Child(api))
    HOSTS["lifecycle"](
        HOSTS["Api"](api.request, api.sleep, api.time), settings, name=NAME, launch_id=LAUNCH_ID, connection=connection
    )
    return reason


def fails(api: Api, tmp_path: Path, match: str) -> None:
    """The steps fail with `match`, leave no reason, and the final step removes the host."""
    with pytest.raises(AssertionError, match=match):
        lifecycle(api, tmp_path)
    assert not (tmp_path / "build" / "hosts-not-run").exists()
    assert api.calls[-1][1:] == ("POST", f"/hosts/{NAME}/rm", {"launch_id": LAUNCH_ID})


READY = ["POST /hosts", f"GET /hosts/{NAME}", f"SSH {NAME}"]
LAUNCHED = [*READY, f"POST /hosts/{NAME}/rm", "GET /hosts", f"POST /hosts/{NAME}/rm"]


def test_a_small_host_at_the_minimum_lifetime_is_launched_seen_ready_removed_seen_gone_and_removed_again(
    tmp_path: Path,
) -> None:
    api = Api(read=[host("launching")] * 3 + [host("ready")], hosts=[listed(NAME, "other")] * 2 + [listed("other")])
    reason = lifecycle(api, tmp_path)

    assert api.order() == LAUNCHED and not reason.exists()
    ((_, launch),) = api.made("POST", "/hosts")
    assert launch == {"launch_id": LAUNCH_ID, "name": NAME, "size": "small", "lifetime_minutes": LIFETIME}
    # Both removals, the step's and the final one, name the launch ID; the final one is not found.
    assert [body for _, body in api.made("POST", f"/hosts/{NAME}/rm")] == [{"launch_id": LAUNCH_ID}] * 2
    # The client's poll: a read every 3 seconds until ready, then a list every 3 seconds until gone.
    for polled in (api.made("GET", f"/hosts/{NAME}"), api.made("GET", "/hosts")):
        times = [at for at, _ in polled]
        assert len(times) >= 3 and {after - before for before, after in itertools.pairwise(times)} == {3.0}


def test_busy_is_asked_again_with_the_same_launch_after_its_retry_after_for_two_minutes_at_most(
    tmp_path: Path,
) -> None:
    busy = error(HostCause.BUSY)
    assert busy.headers["Retry-After"] == "10"
    api = Api(launch=[busy, busy, host("launching")])
    lifecycle(api, tmp_path)
    launches = api.made("POST", "/hosts")
    assert [at for at, _ in launches] == [START, START + 10, START + 20]
    assert len({json.dumps(body, sort_keys=True) for _, body in launches}) == 1
    assert api.order() == LAUNCHED

    # Always busy: asked again until the next attempt would be past the two minutes, then it fails.
    api = Api(launch=[busy])
    fails(api, tmp_path, "busy")
    launches = api.made("POST", "/hosts")
    assert launches[-1][0] - START <= 120 < launches[-1][0] - START + 10
    assert api.order() == ["POST /hosts", f"POST /hosts/{NAME}/rm"]


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        (HostCause.HOSTS_CLOSED, "hosts-closed"),
        (HostCause.CLASS_LIMIT, "class-limit"),
        (HostCause.CAPACITY_UNAVAILABLE, "no-capacity"),
    ],
)
def test_a_launch_refused_for_a_cause_that_says_the_test_did_not_run_leaves_its_reason_and_skips(
    tmp_path: Path, cause: HostCause, reason: str
) -> None:
    # The host was never launched: the final removal is not found, which is ignored.
    api = Api(launch=[error(cause)], rm=[error(HostCause.NOT_FOUND)])
    with pytest.raises(pytest.skip.Exception, match=reason):
        lifecycle(api, tmp_path)
    assert (tmp_path / "build" / "hosts-not-run").read_text(encoding="utf-8") == f"{reason}\n"
    assert api.order() == ["POST /hosts", f"POST /hosts/{NAME}/rm"]


@pytest.mark.parametrize(
    "answer",
    [
        error(HostCause.HOST_LIMIT),
        error(HostCause.REQUEST_REFUSED),
        error(HostCause.LIFETIME_LIMIT),
        error(HostCause.NAME_TAKEN),
        error(HostCause.INVALID_KEY),
        error(HostCause.NOT_FOUND),
        httpx.Response(502, text="Bad gateway"),
    ],
    ids=lambda answer: str(answer.status_code) + " " + answer.text[:30],
)
def test_any_other_answer_to_the_launch_fails_the_test(tmp_path: Path, answer: httpx.Response) -> None:
    fails(Api(launch=[answer]), tmp_path, "the launch was answered")


@pytest.mark.parametrize(
    ("read", "match", "waits_out"),
    [
        ([host("launching")], "did not read ready in 10 minutes", True),
        ([host("launching"), host("ending")], "ending before it read ready", False),
        ([host("launching"), error(HostCause.NOT_FOUND)], "gone before it read ready", False),
        ([error(HostCause.BUSY)], "a read of the host was answered 503 busy", False),
        ([host("launching"), host("ready", "f" * 32)], "answered another host", False),
    ],
    ids=["never ready", "ending first", "gone first", "a read refused", "another launch ready"],
)
def test_a_host_that_does_not_read_ready_fails_the_test_and_is_removed(
    tmp_path: Path, read: list[httpx.Response], match: str, waits_out: bool
) -> None:
    api = Api(read=read)
    fails(api, tmp_path, match)
    assert api.order() == ["POST /hosts", f"GET /hosts/{NAME}", f"POST /hosts/{NAME}/rm"]
    # No read after the configuration's ready_timeout_minutes and two minutes more, and, for a host
    # that never reads ready, reads until the last poll that bound allows.
    reads = [at for at, _ in api.made("GET", f"/hosts/{NAME}")]
    assert reads[-1] - reads[0] <= (READY_TIMEOUT + 2) * 60
    if waits_out:
        assert reads[-1] - reads[0] > (READY_TIMEOUT + 2) * 60 - 3


def test_a_removal_refused_fails_the_test_and_the_final_step_removes_the_host(tmp_path: Path) -> None:
    api = Api(rm=[error(HostCause.BUSY), host("ending")])
    fails(api, tmp_path, "the removal was answered 503 busy")
    assert api.order() == [*READY, f"POST /hosts/{NAME}/rm"]
    assert len(api.made("POST", f"/hosts/{NAME}/rm")) == 2


@pytest.mark.parametrize(
    ("hosts", "match", "waits_out"),
    [
        ([listed(NAME)], "still listed 300 seconds", True),
        ([error(HostCause.BUSY)], "the list of hosts was answered 503", False),
        # A host alone, or a body with no list, does not show the host absent.
        ([host("ending")], "the list of hosts was answered with no list", False),
        ([httpx.Response(200, json={"hosts": None})], "the list of hosts was answered with no list", False),
        # Its launch ID listed under another name, or a row that cannot be told apart, is no absence.
        ([httpx.Response(200, json={"hosts": [row("other", LAUNCH_ID)]})], "still listed 300 seconds", True),
        ([httpx.Response(200, json={"hosts": [row(None, LAUNCH_ID)]})], "a row with no name or no launch ID", False),
        ([httpx.Response(200, json={"hosts": [row("other", None)]})], "a row with no name or no launch ID", False),
    ],
    ids=["listed for good", "a list refused", "a host for a list", "no list", "its launch ID", "no name", "no ID"],
)
def test_a_host_not_shown_gone_within_five_minutes_fails_the_test_and_is_removed(
    tmp_path: Path, hosts: list[httpx.Response], match: str, waits_out: bool
) -> None:
    api = Api(hosts=hosts)
    fails(api, tmp_path, match)
    assert api.order() == LAUNCHED
    assert len(api.made("POST", f"/hosts/{NAME}/rm")) == 2
    lists = [at for at, _ in api.made("GET", "/hosts")]
    assert lists[-1] - lists[0] <= 300
    if waits_out:
        assert lists[-1] - lists[0] > 300 - 3


@pytest.mark.parametrize(
    ("read", "hosts"),
    [
        # Reads every 3 seconds up to the bound of 12 minutes: the last is asked at 720 seconds.
        ([host("launching")] * 240 + [host("ready")], (listed(),)),
        # Lists every 3 seconds up to the bound of 300 seconds: the last is asked at 300 seconds.
        ((host("ready"),), [listed(NAME)] * 100 + [listed()]),
    ],
    ids=["ready", "gone"],
)
def test_a_poll_counts_the_time_its_requests_take(
    tmp_path: Path, read: Sequence[httpx.Response], hosts: Sequence[httpx.Response]
) -> None:
    # Answered at once, the last answer, asked on the bound, passes.
    lifecycle(Api(read=read, hosts=hosts), tmp_path)

    # Answered a second after it was asked, each poll still starts 3 seconds after the one before,
    # and the same last answer, received past the bound, fails the test.
    api = Api(read=read, hosts=hosts, took=1.0)
    fails(api, tmp_path, "did not read ready|still listed")
    for polled in (api.made("GET", f"/hosts/{NAME}"), api.made("GET", "/hosts")):
        times = [at for at, _ in polled]
        assert {after - before for before, after in itertools.pairwise(times)} <= {3.0}


def test_busy_is_not_asked_again_after_a_wait_that_woke_past_two_minutes(tmp_path: Path) -> None:
    class Late(Api):
        def sleep(self, seconds: float) -> None:
            super().sleep(seconds + (0.1 if self.now + seconds - START == 120 else 0))

    api = Late(launch=[error(HostCause.BUSY)])
    fails(api, tmp_path, "busy after 120 seconds")
    assert [at - START for at, _ in api.made("POST", "/hosts")] == [10.0 * n for n in range(12)]


def test_the_final_removal_ignores_only_that_the_host_is_not_found(tmp_path: Path) -> None:
    # After a pass, a final removal refused for another cause fails the test.
    api = Api(rm=[host("ending"), error(HostCause.BUSY)])
    with pytest.raises(AssertionError, match="the final removal was answered 503 busy"):
        lifecycle(api, tmp_path)


def test_the_test_needs_the_step_s_variables() -> None:
    settings_of: Callable[[dict[str, str]], Any] = HOSTS["settings_of"]
    given = {
        "RHI_VERIFY_HOSTS_REASON_FILE": "/tmp/reason",
        "RHI_VERIFY_READY_TIMEOUT_MINUTES": "12",
        "RHI_VERIFY_LIFETIME_MIN_MINUTES": "10",
    }
    settings = settings_of(given)
    assert (settings.reason_file, settings.ready_timeout_minutes, settings.lifetime_min_minutes) == (
        Path("/tmp/reason"),
        12,
        10,
    )
    for variable in given:
        with pytest.raises(AssertionError, match=variable):
            settings_of({**given, variable: ""})


def test_after_ready_the_cli_connects_with_rhi_host_ssh_in_a_home_of_its_own(tmp_path: Path) -> None:
    api = Api()
    child = Child(api)
    lifecycle(api, tmp_path, child)
    assert api.order() == LAUNCHED
    ((run,),) = [child.runs]
    # The CLI as a student runs it, through the interpreter that runs the tests, with the host's
    # name and the command after --, within two minutes.
    assert run["argv"] == [sys.executable, "-m", "rhi_cli", "host", "ssh", NAME, "--", HOSTS["remote_command"](ENDPOINT)]
    assert run["seconds"] == 120
    # A temporary folder of its own as XDG_CONFIG_HOME, which held the endpoint and the canary's key
    # in the CLI's file, which only its owner can read; no home of the build's, and it is gone after.
    env, config_home = run["env"], Path(run["env"]["XDG_CONFIG_HOME"])
    assert run["held"] == (ENDPOINT, CANARY_KEY, 0o600)
    assert config_home.is_relative_to(tempfile.gettempdir()) and not config_home.exists()
    assert Path(env["HOME"]).is_relative_to(tempfile.gettempdir())
    assert not {value for name, value in env.items() if name in ("HOME",) or name.startswith("XDG_")} & set(BUILD.values())
    assert set(env) - set(BUILD) == {"PYTHONPATH"} and env["PATH"] == BUILD["PATH"]
    # The CLI is imported from the repository whatever folder the child runs in.
    assert (Path(env["PYTHONPATH"].split(os.pathsep)[0]) / "rhi_cli" / "__main__.py").is_file()
    # The test's own process is left as it was.
    assert os.environ.get("XDG_CONFIG_HOME") != str(config_home)


@pytest.mark.parametrize(
    ("code", "out", "line"),
    [
        (255, f"{PLANTED}\n", "the connection to the host failed: rhi host ssh exited 255"),
        (0, "503\n", "the call from the host answered 503, not 200"),
        (0, f"{PLANTED}\n200\n", "the call from the host answered no status, not 200"),
        (None, "200\n", "the connection to the host outlived two minutes"),
    ],
    ids=["exit status", "status", "no status", "two minutes"],
)
def test_a_connection_that_does_not_pass_fails_with_its_own_line_and_the_host_is_removed(
    tmp_path: Path, code: int | None, out: str, line: str
) -> None:
    api = Api()
    child = Child(api, code, out)
    with pytest.raises(pytest.fail.Exception) as failed:
        lifecycle(api, tmp_path, child)
    assert str(failed.value) == line and PLANTED not in line
    assert failed.value.__cause__ is None and failed.value.__context__ is None
    assert child.runs[0]["seconds"] == 120
    # No step's removal, and no wait for the host's absence: the final removal alone, after the connection.
    assert api.order() == [*READY, f"POST /hosts/{NAME}/rm"]
    assert api.calls[-1][1:] == ("POST", f"/hosts/{NAME}/rm", {"launch_id": LAUNCH_ID})


def test_the_command_on_the_host_calls_the_mock_pool_once_with_the_key_rhi_token_prints(tmp_path: Path) -> None:
    host_key = "rhi-key-of-the-host"
    command = HOSTS["remote_command"](ENDPOINT)
    assert host_key not in command
    # The host's programs, stood in: rhi token prints the host's key; curl records its words, one
    # per line, and prints what --write-out asks for, the status 200.
    tools, calls = tmp_path / "tools", tmp_path / "curl-calls"
    tools.mkdir()
    (tools / "rhi").write_text(f'#!/bin/sh\n[ "$*" = token ] && echo {host_key}\n', encoding="utf-8")
    (tools / "curl").write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(str(calls))}.$$\nprintf 200\n", encoding="utf-8"
    )
    for tool in tools.iterdir():
        tool.chmod(0o755)
    ran = subprocess.run(
        ["/bin/sh", "-c", command],
        env={"PATH": f"{tools}:/usr/bin:/bin"},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (ran.returncode, ran.stdout) == (0, "200")
    (made,) = tmp_path.glob("curl-calls.*")  # one request
    *words, url = made.read_text(encoding="utf-8").splitlines()
    assert url == f"{ENDPOINT}/v1/messages"
    # Every option but --silent takes a value; none asks again or follows a redirect.
    assert words.count("--silent") == 1
    words.remove("--silent")
    pairs = list(zip(words[::2], words[1::2], strict=True))
    assert not any(name.startswith("--retry") or name in ("--location", "-L") for name, _ in pairs)
    options, headers = dict(pairs), [value for name, value in pairs if name == "--header"]
    assert f"Authorization: Bearer {host_key}" in headers
    body = json.loads(options["--data"])
    assert body["model"] == "mock" and body["messages"]
    # The answer's body goes nowhere: the status alone is printed.
    assert options["--output"] == "/dev/null" and options["--write-out"] == "%{http_code}"


def test_a_child_that_outlives_its_bound_is_killed_with_its_group(tmp_path: Path) -> None:
    run_bounded: Callable[..., subprocess.CompletedProcess[str]] = HOSTS["run_bounded"]
    env = {"PATH": os.environ["PATH"]}
    ran = run_bounded(["/bin/sh", "-c", "echo 503; echo noise >&2; exit 3"], env, 10)
    assert (ran.returncode, ran.stdout, ran.stderr) == (3, "503\n", "noise\n")
    # A child whose own child holds its pipes, as ssh and the proxy would: both are killed at the
    # bound, and the call returns.
    pid_file = tmp_path / "grandchild"
    holder = f"sleep 60 & echo $! > {shlex.quote(str(pid_file))}; wait"
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded(["/bin/sh", "-c", holder], env, 1)
    assert time.monotonic() - started < 30
    grandchild = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _alive(grandchild):
        time.sleep(0.05)
    assert not _alive(grandchild)


def _alive(pid: int) -> bool:
    """Whether `pid` is a process that has not ended: gone, or ended and not yet reaped, it is not."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()
    except (FileNotFoundError, ProcessLookupError):  # gone before, or while, its status was read
        return False
    return fields[0] not in ("Z", "X")
