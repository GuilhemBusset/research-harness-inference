"""rhi_cli.proxy: what `ssh` runs as its proxy command, against a stand-in API and a stand-in plugin.

The stand-in API is a transport that records each call and gives the next of its answers. The
stand-in plugin is a Python script named `session-manager-plugin`, alone on the `PATH`: it answers
`--version`, and in a session counts its start, records its arguments, its environment and the
known-hosts file as it found it, writes a line naming the session and a marker on its error stream,
then SSH's first line and bytes.
The session's ID, address and token are marked strings that no output, error line or file the
proxy wrote may hold.
"""

from __future__ import annotations

import base64
import io
import json
import os
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rhi_cli import host, login, plugin, proxy, ssh_files, store
from rhi_common.host_causes import HostCause, render
from rhi_common.keys import generate_key
from rhi_hosts import routes

CLIENT = Path(__file__).resolve().parents[3] / "client"
ENDPOINT = "https://example.com"
NOW = 1_800_000_000
ENDS_AT = NOW + 42 * 60 + 30
LAUNCH = "c" * 32
START = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)
SESSION = {
    "SessionId": "MARK-SID-session-id",
    "StreamUrl": "wss://stream.example.com/MARK-URL-address",
    "TokenValue": "MARK-TOKEN-token-value",
}
MARKS = ("MARK-SID", "MARK-URL", "MARK-TOKEN")
PLUGIN_ERROR = "written-on-the-plugins-error-stream"
SSH_BYTES = b"SSH-2.0-OpenSSH_9.6\r\n" + bytes(range(256)) + b"\nSSH-again\n"

STAND_IN = """#!{python}
import json, os, signal, sys, time
record, known, mode = {record!r}, {known!r}, open({mode!r}).read()
if sys.argv[1:] == ["--version"]:
    json.dump(sorted(os.environ), open(record + ".version", "w"))
    print("1.2.896.0")
    sys.exit(0)
def ended(number, _frame):
    open(record + ".signal", "w").write(str(number))
    sys.exit(7)
signal.signal(signal.SIGTERM, ended)
open(record + ".started", "a").write("started\\n")
found = open(known).read() if os.path.exists(known) else None
json.dump({{"argv": sys.argv, "env": dict(os.environ), "known": found}}, open(record, "w"))
print({plugin_error!r}, file=sys.stderr, flush=True)
session = json.loads(os.environ.get("AWS_SSM_START_SESSION_RESPONSE", "{{}}"))
out = sys.stdout.buffer
out.write(b"\\nStarting session with SessionId: " + session.get("SessionId", "").encode() + b"\\n")
out.flush()
if mode == "early":
    sys.exit(3)
out.write({ssh!r})
out.flush()
if mode == "fail":
    sys.exit(4)
while mode == "wait":
    time.sleep(0.05)
"""


def made_up_key(fill: int) -> str:
    return "ssh-ed25519 " + base64.b64encode(START + bytes([fill]) * 32).decode("ascii")


PUBLIC = made_up_key(1)
HOST_KEY = made_up_key(2)


def answer(**changed: Any) -> dict[str, Any]:
    body = {
        "name": "web",
        "size": "small",
        "state": "ready",
        "launch_id": LAUNCH,
        "created_at": NOW - 600,
        "ends_at": ENDS_AT,
        "latest_end": NOW + 3600,
        "ssh_host_key": HOST_KEY,
        "session": dict(SESSION),
        "region": "eu-west-3",
    }
    return body | changed


class Api:
    """The stand-in API: each call recorded and given the next answer, the last again once they run
    out; an answer is a status and a body, or an exception raised. With none, the session."""

    def __init__(self, *answers: tuple[int, Any] | Exception) -> None:
        self.answers = list(answers) or [(200, answer())]
        self.calls: list[login.Call] = []
        self.before: Callable[[], object] | None = None

    def __call__(self, call: login.Call) -> tuple[int, Any]:
        given = self.answers[min(len(self.calls), len(self.answers) - 1)]
        self.calls.append(call)
        if self.before is not None:
            self.before()
        if isinstance(given, Exception):
            raise given
        return given


class Setup:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp, self.key = tmp_path, generate_key()
        self.bin, self.records = tmp_path / "bin", tmp_path / "records"
        self.bin.mkdir()
        self.records.mkdir()
        self.record = self.records / "plugin.json"
        self.pauses: list[float] = []
        self.mode = self.records / "mode"
        self.mode.write_text("connect")
        self.logging = tmp_path / "usr-local" / plugin.SEELOG
        self.ssh = tmp_path / "config" / "rhi" / "ssh"
        self.program = self.bin / plugin.PLUGIN
        self.program.write_text(
            STAND_IN.format(
                python=sys.executable,
                record=str(self.record),
                known=str(self.ssh / ssh_files.KNOWN_HOSTS_FILE),
                mode=str(self.mode),
                plugin_error=PLUGIN_ERROR,
                ssh=SSH_BYTES,
            )
        )
        self.program.chmod(0o755)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("PATH", str(self.bin))  # no ssh-keygen: a pair is made only where a test says
        store.save_config(store.Config(endpoint=ENDPOINT, installation="installation"))
        store.save_key_file(self.key)
        self.ssh.mkdir(mode=0o700, exist_ok=True)
        (self.ssh / ssh_files.PRIVATE_FILE).write_text("the private half, never read\n")
        (self.ssh / ssh_files.PUBLIC_FILE).write_text(PUBLIC + " student@example.com\n")
        self.environ = {
            "PATH": str(self.bin),
            "KEPT": "kept",
            "AWS_ACCESS_KEY_ID": "given-to-the-proxy",
            "AWS_SECRET_ACCESS_KEY": "given-to-the-proxy",
            "AWS_PROFILE": "given-to-the-proxy",
        }

    def run(self, api: Api) -> tuple[int, bytes, list[str]]:
        output, err = io.BytesIO(), io.StringIO()
        code = proxy.run(
            "web",
            transport=api,
            wall=lambda: NOW,
            environ=self.environ,
            plugin_logging=self.logging,
            stdin=subprocess.DEVNULL,
            output=output,
            err=err,
            sleep=self.pauses.append,
        )
        return code, output.getvalue(), err.getvalue().splitlines()

    def recorded(self) -> dict[str, Any] | None:
        return json.loads(self.record.read_text()) if self.record.exists() else None

    def plugins(self) -> int:
        """The sessions the stand-in plugin started, `--version` aside."""
        started = self.records / "plugin.json.started"
        return len(started.read_text().splitlines()) if started.exists() else 0

    def written(self) -> bytes:
        """Every file under the test's folder but the stand-in's own record."""
        return b"".join(
            path.read_bytes() for path in self.tmp.rglob("*") if path.is_file() and self.records not in path.parents
        )


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    return Setup(tmp_path, monkeypatch)


def said(*sentences: str) -> list[str]:
    return [proxy.PREFIX + sentence for sentence in sentences]


def no_marks(*texts: str | bytes) -> bool:
    return not any(
        mark in (text.decode("latin-1") if isinstance(text, bytes) else text) for text in texts for mark in MARKS
    )


TIME_LEFT = proxy.PREFIX + f"web ends at {host._when(ENDS_AT)}: 42 minutes left."


# The route and the causes, held to the hosts API.


def test_the_route_and_the_causes_are_the_hosts_apis() -> None:
    method, path = proxy.CONNECT_ROUTE
    assert routes.match(method, path.replace("<name>", "web")) == (routes.CONNECT, "web")
    assert (method, path) == (routes.CONNECT.method, routes.CONNECT.path)
    assert proxy.CAUSES == {cause.value: cause.sentence for cause in HostCause}


# Step 1: nothing is sent before the plugin check and the key pair.


def test_a_missing_plugin_a_logging_configuration_or_no_key_pair_sends_nothing(setup: Setup) -> None:
    setup.logging.parent.mkdir()
    setup.logging.write_text("<seelog/>")
    api = Api()
    assert setup.run(api) == (1, b"", said(plugin.LOGGING_FIXED))
    setup.logging.unlink()

    for name in (ssh_files.PRIVATE_FILE, ssh_files.PUBLIC_FILE):
        (setup.ssh / name).unlink()
    assert setup.run(api) == (1, b"", said(ssh_files.NO_KEYGEN))  # the plugin passed, the pair cannot be made

    setup.program.unlink()
    assert setup.run(api) == (1, b"", said(plugin.MISSING))
    assert api.calls == [] and setup.recorded() is None


# Steps 2 to 6, in a run that connects.


def test_a_connection_hands_the_session_to_the_plugin_in_its_environment_alone(
    setup: Setup, capfd: pytest.CaptureFixture[str]
) -> None:
    api = Api()
    code, output, err = setup.run(api)
    assert (code, output, err) == (0, SSH_BYTES, [TIME_LEFT])
    assert (setup.plugins(), setup.pauses) == (1, [])

    (call,) = api.calls
    assert (call.method, call.url) == ("POST", ENDPOINT + "/hosts/web/connect")
    assert call.headers == {"Authorization": f"Bearer {setup.key}"}
    assert call.fields == {"public_key": PUBLIC}

    record = setup.recorded()
    assert record is not None
    assert record["argv"][1:] == ["AWS_SSM_START_SESSION_RESPONSE", "eu-west-3", "StartSession"]
    environment = record["env"]
    assert json.loads(environment.pop(proxy.SESSION_VARIABLE)) == SESSION
    assert environment.pop(proxy.SWITCH) == "true"
    assert not [name for name in environment if name.startswith("AWS_") and name in setup.environ]
    assert environment["KEPT"] == "kept"
    assert no_marks(" ".join(record["argv"]), json.dumps(environment))
    assert proxy.SESSION_VARIABLE not in os.environ
    # The plugin check's `--version` is not given the proxy's AWS variables either.
    version_environment = json.loads((setup.records / "plugin.json.version").read_text())
    assert "KEPT" in version_environment
    assert not [name for name in version_environment if name.startswith("AWS_")]
    # The host's entry was in the known-hosts file when the plugin started.
    assert record["known"] == f"rhi-web {HOST_KEY} {LAUNCH}\n"

    captured = capfd.readouterr()
    assert no_marks(output, "\n".join(err), captured.out, captured.err, setup.written())
    assert PLUGIN_ERROR not in captured.err + captured.out + "\n".join(err) + output.decode("latin-1")


def test_a_route_failure_with_no_cause_makes_a_new_hand_off_after_a_pause(setup: Setup) -> None:
    api = Api((502, None), (200, answer()))
    assert setup.run(api) == (0, SSH_BYTES, [*said(proxy.AGAIN), TIME_LEFT])
    assert (len(api.calls), setup.plugins(), setup.pauses) == (2, 1, [host.POLL_SECONDS])
    first, second = api.calls
    assert (first.url, first.headers, first.fields) == (second.url, second.headers, second.fields)


@pytest.mark.parametrize("body", [None, {"message": "Internal Server Error"}])
def test_a_route_failure_with_no_cause_that_persists_ends_after_four_hand_offs(setup: Setup, body: Any) -> None:
    api = Api((502, body))
    assert setup.run(api) == (1, b"", said(*[proxy.AGAIN] * 3, proxy.UNREADABLE))
    assert (len(api.calls), setup.plugins(), setup.pauses) == (4, 0, [3] * 3)
    assert host.POLL_SECONDS == 3


def test_the_time_left_counts_whole_minutes_to_the_hosts_end() -> None:
    assert proxy.time_left("web", ENDS_AT, NOW) == f"web ends at {host._when(ENDS_AT)}: 42 minutes left."
    assert proxy.time_left("web", NOW + 61, NOW).endswith(": 1 minute left.")
    assert proxy.time_left("web", NOW - 5, NOW).endswith(": 0 minutes left.")


# Steps 2 and 3: error answers and answers the proxy cannot read.


@pytest.mark.parametrize("cause", list(HostCause))
def test_each_cause_the_route_answers_prints_its_sentence(setup: Setup, cause: HostCause) -> None:
    rendered = render(cause)
    api = Api((rendered.status, json.loads(rendered.body)))
    assert setup.run(api) == (1, b"", said(f"{cause.value}: {cause.sentence}"))
    assert (len(api.calls), setup.pauses, setup.recorded()) == (1, [], None)


def without(body: dict[str, Any], member: str) -> dict[str, Any]:
    return {name: value for name, value in body.items() if name != member}


UNREADABLE_ANSWERS = {
    **{
        f"no-{member}": (200, without(answer(), member))
        for member in ("name", "launch_id", "ends_at", "ssh_host_key", "session", "region")
    },
    **{f"no-{member}": (200, answer(session=without(SESSION, member))) for member in SESSION},
    "rsa-host-key": (200, answer(ssh_host_key="ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQ")),
    "https-stream": (200, answer(session=SESSION | {"StreamUrl": "https://stream.example.com/MARK-URL-address"})),
    "empty-token": (200, answer(session=SESSION | {"TokenValue": ""})),
    "a-fourth-session-member": (200, answer(session=SESSION | {"Extra": "fourth"})),
    "an-end-in-milliseconds": (200, answer(ends_at=ENDS_AT * 1000)),
    "another-host": (200, answer(name="db")),
    "not-json": (200, None),
    "a-list": (200, [answer()]),
    "unknown-cause": (400, {"error": {"code": "made_up", "message": f"echoed {SESSION['TokenValue']}"}}),
    "an-error-with-no-cause": (503, {"message": SESSION["SessionId"]}),
}


@pytest.mark.parametrize(("status", "body"), list(UNREADABLE_ANSWERS.values()), ids=list(UNREADABLE_ANSWERS))
def test_an_answer_the_proxy_cannot_read_prints_its_sentence_and_starts_no_plugin(
    setup: Setup, status: int, body: Any
) -> None:
    api = Api((status, body))
    hand_offs = proxy.HAND_OFFS if status >= 500 else 1  # only a failure with no cause is tried again
    code, output, err = setup.run(api)
    assert (code, output, err) == (1, b"", said(*[proxy.AGAIN] * (hand_offs - 1), proxy.UNREADABLE))
    assert (len(api.calls), setup.recorded()) == (hand_offs, None)
    with pytest.raises(proxy.Refused) as raised:
        proxy.connection("web", status, body)
    assert no_marks("".join(traceback.format_exception(raised.value)))


# Step 4: the known-hosts entry.


def test_a_refused_known_hosts_entry_starts_no_plugin(setup: Setup) -> None:
    known = setup.ssh / ssh_files.KNOWN_HOSTS_FILE
    known.write_text(f"rhi-web {made_up_key(3)} {LAUNCH}\n")
    api = Api()
    assert setup.run(api) == (1, b"", said(ssh_files.CHANGED_KEY))
    assert (len(api.calls), setup.recorded()) == (1, None)


# Step 6: the relay.

PREAMBLE = b"\nStarting session with SessionId: MARK-SID-session-id\nSSHX\nnot SSH-2.0 at its start\nSSH"


@pytest.mark.parametrize("tail", [b"", b"\n"])
def test_the_relay_drops_the_lines_before_sshs_and_passes_every_byte_after_in_chunks_of_every_size(tail: bytes) -> None:
    stream = PREAMBLE + b"\n" + SSH_BYTES + tail
    for size in range(1, len(stream) + 1):
        chunks = [stream[start : start + size] for start in range(0, len(stream), size)]
        read = iter([*chunks, b""])
        assert b"".join(proxy.relayed(lambda _, read=read: next(read))) == SSH_BYTES + tail
    lines = iter([PREAMBLE, b"\n", b""])
    assert b"".join(proxy.relayed(lambda _: next(lines))) == b""


def test_a_signal_reaches_the_plugin_and_the_proxy_ends_with_its_status(setup: Setup) -> None:
    setup.mode.write_text("wait")
    calls = setup.records / "calls"
    proxying = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from rhi_cli import proxy\n"
        "def transport(call):\n"
        f"    open({str(calls)!r}, 'a').write(call.url + '\\n')\n"
        f"    return 200, json.loads({json.dumps(answer())!r})\n"
        f"sys.exit(proxy.run('web', transport=transport, plugin_logging=Path({str(setup.logging)!r})))\n"
    )
    # Only what the child needs: nothing of the runner's environment is handed on, so the plugin records nothing of it.
    environment = {
        "PYTHONPATH": os.pathsep.join(filter(None, [str(CLIENT), os.environ.get("PYTHONPATH")])),
        "PATH": str(setup.bin),
        "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"],
    }
    child = subprocess.Popen(
        [sys.executable, "-c", proxying],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=environment,
    )
    assert child.stdout is not None
    assert child.stdout.read(len(b"SSH-2.0")) == b"SSH-2.0"
    child.send_signal(signal.SIGTERM)
    child.stdout.read()
    assert child.wait(timeout=30) == 7
    assert (setup.records / "plugin.json.signal").read_text() == str(int(signal.SIGTERM))
    assert len(calls.read_text().splitlines()) == 1


@pytest.mark.parametrize(
    ("script", "sentences"),
    [
        ("print('starting')", said(proxy.ENDED_EARLY)),
        ("print('starting'); raise SystemExit(5)", said(proxy.ENDED_EARLY)),
        ("print('SSH-2.0-example'); raise SystemExit(4)", said(proxy.PLUGIN_FAILED)),
        ("print('SSH-2.0-example')", []),
    ],
)
def test_the_proxy_ends_with_the_plugins_status_and_maps_its_failure_to_a_sentence(
    script: str, sentences: list[str]
) -> None:
    started = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
    )
    err = io.StringIO()
    status = proxy.relay(started, io.BytesIO(), err)
    assert (status, err.getvalue().splitlines()) == (started.returncode, sentences)


# Nothing of the session, in a run whose every step fails.


def test_no_failing_step_writes_the_session(setup: Setup, capfd: pytest.CaptureFixture[str]) -> None:
    marked = f"{SESSION['SessionId']} {SESSION['StreamUrl']} {SESSION['TokenValue']}"
    runs: list[tuple[Api, str, int]] = [
        (Api(RuntimeError(marked)), proxy.NO_ANSWER, 1),
        (Api(login.LoginError(marked)), proxy.NO_ANSWER, 1),
        (Api((503, {"error": {"code": "busy", "message": marked}})), f"busy: {HostCause.BUSY.sentence}", 1),
        (Api((200, answer(ssh_host_key=marked))), proxy.UNREADABLE, 1),
        (Api((200, answer(region=marked))), proxy.UNREADABLE, 1),
    ]
    for api, sentence, status in runs:
        assert setup.run(api) == (status, b"", said(sentence))
        assert len(api.calls) == 1

    not_executable = Api()
    not_executable.before = lambda: setup.program.chmod(0o644)
    assert setup.run(not_executable) == (1, b"", [TIME_LEFT, *said(proxy.NOT_STARTED)])
    setup.program.chmod(0o755)

    # A plugin that ends before SSH's first line, then one that ends with an error after it: one call each.
    for mode, ended in (
        ("early", (3, b"", [TIME_LEFT, *said(proxy.ENDED_EARLY)])),
        ("fail", (4, SSH_BYTES, [TIME_LEFT, *said(proxy.PLUGIN_FAILED)])),
    ):
        setup.mode.write_text(mode)
        api = Api()
        assert setup.run(api) == ended
        assert len(api.calls) == 1

    (setup.ssh / ssh_files.KNOWN_HOSTS_FILE).write_text(f"rhi-web {made_up_key(3)} {LAUNCH}\n")
    assert setup.run(Api()) == (1, b"", said(ssh_files.CHANGED_KEY))
    assert setup.pauses == []

    captured = capfd.readouterr()
    assert no_marks(captured.out, captured.err, setup.written())
    assert no_marks(repr(proxy.connection("web", 200, answer())))
