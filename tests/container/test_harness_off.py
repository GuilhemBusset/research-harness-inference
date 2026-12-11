"""A harness switched off sends nothing to the course's endpoint (docs/design/agent-hosts.md,
section 6.4; client/rhi_cli/harness_switch.py).

Each of the four real harnesses, at the pins of the evaluation's trial image
(tools/evaluate/image/), is started in a container of that image with no network, on one prompt
and with no terminal, by the command `evaluate.adapters` gives for it. The course's endpoint is a
listener inside the container, and the endpoint `rhi` stores is its https address: the listener
speaks no TLS, it counts the connections it is given, so an attempt to send is counted even though
its handshake fails.

The entries are written and taken out by the commands themselves, `rhi harness on` and
`rhi harness off`, run in this process on a scratch home that stores that endpoint and a key made
here; Codex's model comes from a stand-in of the gateway's `GET /v1/models`. The file the command
left is then put in the container's home. The image has no `rhi`: the home is given one that
answers `rhi token` with the key, and OpenCode, whose entry reads the key from a variable of the
shell that starts it, is started with that variable, on and off.

With its entries on, a harness must open a connection to the listener. Once `rhi harness off` has
run, the same command in the same home, with the same key at hand, must open none, for as long as
the harness runs and at most as long as it was given to open the first.

It needs a container runtime, so CI's job `container-tests` runs it and the local gate does not
(tests/container/README.md). Nothing here skips: without a runtime the fixture fails.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from rhi_cli import harness as entries
from rhi_cli import harness_switch, login, store
from rhi_common import keys

# The evaluation tool is a package under `tools`, which only its own tests put on the path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from evaluate import image
from evaluate.adapters import Adapter
from evaluate.contracts import Harness, HarnessAssignment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

START_SECONDS = 120
# How long a harness is given to open its first connection, and is watched for one once it is off.
WATCHED_SECONDS = 120
# The listener that stands for the course's endpoint, on the container's own loopback.
PORT = 8443
ENDPOINT = f"https://127.0.0.1:{PORT}"
# Each harness by its name on `rhi`'s command line: the evaluation's name for it, and its file.
HARNESSES: dict[str, tuple[Harness, Callable[[], Path]]] = {
    "claude": (Harness.CLAUDE_CODE, entries.claude_code_settings),
    "codex": (Harness.CODEX, entries.codex_profile),
    "opencode": (Harness.OPENCODE, entries.opencode_config),
    "pi": (Harness.PI, entries.pi_models),
}
# The home's own `rhi`, first on the harness's `PATH`: `rhi token` prints the key, any other use fails.
RHI = "bin/rhi"
RHI_TOKEN = """#!/bin/sh
[ "$1" = token ] && printf '%s\\n' {key}
"""

# Run in the container, with one JSON object: it writes the files into the home, listens where the
# endpoint is, starts the harness with no terminal, and counts the connections the listener is
# given until the harness ends, the time is up or, with `until_first`, the first one came. The
# harness is then stopped with everything it started, the connections still waiting are counted,
# and the count is the one line of its standard output; the end of what the harness printed goes
# to its standard error.
PROBE = """\
import json
import os
import signal
import socket
import subprocess
import sys
import time

asked = json.loads(sys.argv[1])
home = os.environ["HOME"]
for name, text in asked["files"].items():
    path = os.path.join(home, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        file.write(text)
os.chmod(os.path.join(home, asked["rhi"]), 0o755)
path = os.pathsep.join([os.path.dirname(os.path.join(home, asked["rhi"])), os.environ["PATH"]])
environment = {**os.environ, **asked["environment"], "PATH": path}

listener = socket.create_server(("127.0.0.1", asked["port"]), backlog=128)
listener.settimeout(0.2)
connections = 0


def accept():
    global connections
    try:
        accepted, _ = listener.accept()
    except TimeoutError:
        return False
    accepted.close()
    connections += 1
    return True


# What the harness prints goes to a file, so that nothing it leaves running holds this command's output open.
printed = os.path.join(home, "printed")
with open(printed, "wb") as log:
    harness = subprocess.Popen(
        asked["argv"],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        env=environment,
        start_new_session=True,
    )
deadline = time.monotonic() + asked["seconds"]
while harness.poll() is None and time.monotonic() < deadline and not (asked["until_first"] and connections):
    accept()
ended = harness.poll()
try:
    os.killpg(harness.pid, signal.SIGKILL)
except ProcessLookupError:
    pass
harness.wait()
while accept():
    pass
with open(printed, "rb") as log:
    sys.stderr.write(log.read()[-4000:].decode("utf-8", "replace"))
print(json.dumps({"connections": connections, "exit": ended}))
"""


def docker(*arguments: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    """Run one docker command to its end, whatever its result."""
    return subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=timeout, check=False)


@pytest.fixture(scope="module")
def prepared(tmp_path_factory: pytest.TempPathFactory) -> Iterator[image.Prepared]:
    """The trial image, prepared from the committed recipe under a name of this run alone."""
    name = f"rhi-harness-off-test-{uuid4().hex}"
    try:
        yield image.prepare(name, record=tmp_path_factory.mktemp("image") / "inventory.json")
    finally:
        docker("image", "rm", "--force", image.reference(name))


@pytest.fixture
def container(prepared: image.Prepared) -> Iterator[str]:
    """A started container of the image, for one harness: no network, no mount, nothing of this machine's environment."""
    # Named before it exists, so that it is removed even when `docker run` does not return.
    started = f"rhi-harness-off-test-{uuid4().hex}"
    try:
        ran = docker(
            *("run", "--detach", f"--name={started}", "--network=none", prepared.image_id, "sleep", "1800"),
            timeout=START_SECONDS,
        )
        assert ran.returncode == 0, f"the trial image did not start:\n{ran.stdout}\n{ran.stderr}"
        yield started
    finally:
        docker("rm", "--force", "--volumes", started)


@pytest.fixture
def key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A scratch home for `rhi` in this process, which stores the listener's address and a key made here."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for variable in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(variable, raising=False)
    made = keys.generate_key()
    store.save_config(store.Config(endpoint=ENDPOINT))
    store.save_key_file(made)
    return made


def gateway(key: str) -> login.Transport:
    """A stand-in of the gateway's `GET /v1/models`: to the key, the default pool's model."""

    def answer(call: login.Call) -> tuple[int, Any]:
        if (call.method, call.url, call.headers) != (
            "GET",
            ENDPOINT + "/v1/models",
            {"Authorization": f"Bearer {key}"},
        ):
            return 404, None
        return 200, {"object": "list", "data": [{"id": entries.MODEL, "default": True}]}

    return answer


def watched(container: str, key: str, files: Mapping[str, str], name: str, *, until_first: bool) -> dict[str, Any]:
    """Start the harness in the container's home, given those files, and count the connections to the listener."""
    client = Adapter(HarnessAssignment(harness=HARNESSES[name][0], features=()), model=entries.MODEL)
    asked = {
        "files": {**files, RHI: RHI_TOKEN.format(key=key)},
        "rhi": RHI,
        # The variable OpenCode's entry names, as the shell that starts OpenCode holds it.
        "environment": {entries.KEY_VARIABLE: key} if name == "opencode" else {},
        "argv": client.client("Answer with the one word done."),
        "port": PORT,
        "seconds": WATCHED_SECONDS,
        "until_first": until_first,
    }
    ran = docker("exec", container, "python", "-I", "-c", PROBE, json.dumps(asked), timeout=WATCHED_SECONDS + 60)
    assert ran.returncode == 0, f"{name} could not be started in the trial image:\n{ran.stderr[-4000:]}"
    return {**json.loads(ran.stdout), "printed": ran.stderr}


@pytest.mark.parametrize("name", list(HARNESSES))
def test_a_harness_sends_to_the_course_s_endpoint_while_its_entries_are_on_and_not_once_they_are_off(
    name: str, container: str, key: str, tmp_path: Path
) -> None:
    file = HARNESSES[name][1]()

    def switched(state: str) -> dict[str, str]:
        """Run `rhi harness <state> <name>` here: the harness's file as the command left it, by its path under the home."""
        harness_switch.switch(state, name, transport=gateway(key), out=io.StringIO())
        return {str(file.relative_to(tmp_path)): file.read_text(encoding="utf-8")}

    on = watched(container, key, switched("on"), name, until_first=True)
    assert on["connections"] >= 1, f"{name}, with the course's entries, opened no connection:\n{on['printed']}"

    off = watched(container, key, switched("off"), name, until_first=False)
    assert off["connections"] == 0, f"{name}, switched off, still opened a connection:\n{off['printed']}"
