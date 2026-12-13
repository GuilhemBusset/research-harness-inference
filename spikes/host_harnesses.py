"""The harnesses on a host: each of the four completes one request against the mock pool from a
host, as a student would start it there (agent hosts design, sections 6.3, 8.5 and 14).

Phase H2 asks for each of the four harnesses configured on a host and completing one request
against the mock pool from it. The verification sends one request from a host with `curl`, which
proves the key and the path; this exercise proves the harnesses' configuration, once, by hand,
before phase H2 ends. It is not a pipeline job.

**How it runs.** On the owner's machine, from a checkout, with the owner's own credentials, while
launches are open to the canary and a session of the mock pool is booked:

    uv run --locked python spikes/host_harnesses.py --endpoint <endpoint>

It acts as the first of the spikes' students, whose key it reads from the spikes' secret with those
credentials (`common.canary_keys`): `canary` admits them (section 8.5). It runs this checkout's CLI
(`python -m rhi_cli`, with `client/` on its `PYTHONPATH`) in a home of its own, a temporary
`XDG_CONFIG_HOME` whose `rhi/` folder holds the endpoint and that key as the CLI keeps them
(`rhi_cli.store`), so it touches no other installation of the CLI, and its SSH key pair and known
hosts go with that home.

**The steps.**

1. It reads the mock pool's state from the gateway's status with that key (`common.Gateway`), and
   stops with `NOT_SERVING` unless the pool is `ready`: nothing is launched.
2. `rhi host up --size small --for 10m --name <name>` launches one host and waits for `ready`. The
   name is made here, `NAME_PREFIX` and six random hexadecimal digits, so that the removal knows it
   whatever happened to the launch.
3. For each harness, in the order of `HARNESSES`, `rhi host ssh <name> -- bash -ic '<command>'`.
   The shell is interactive, so the login script has run as at a student's login (the key in
   `RHI_API_KEY`, Codex's profile written). The command is the harness's one-shot form with one
   short prompt, `PROMPT`, as spike S3 gives each one (`s3_harness_task.command_of`), and the
   harness's own option for its model naming the pool `mock`, the gateway's name for it; nothing
   else of the harness's configuration on the host is set or changed (`command_of`), but for one
   thing OpenCode needs. OpenCode answers only for a model its provider entry declares, and a
   host's entry declares the default pool alone, the one students use. So OpenCode's command also
   gives it, in `OPENCODE_CONFIG_CONTENT`, which OpenCode merges into its configuration, the pool
   `mock` among the models of the provider `rhi` (`OPENCODE_POOL`): the host's file is untouched,
   and the address and the key are still the entry's. `ssh` hands
   the host's shell its command as one line, so the command after `-ic` is quoted for that shell.
   A harness passes when its command exits 0 and prints a non-empty answer within
   `HARNESS_SECONDS`.
4. `rhi host rm <name>`, whatever happened before, and once more after an interruption (`SIGINT`,
   `SIGTERM` or `SIGHUP`), including one that arrives during the first removal.

**What it prints**, on its standard output: one line per harness, its name and `pass` or `fail`,
then `verdict pass` when the four passed and `verdict fail` otherwise, on every path once a launch
was tried: a harness that did not run (the host never became ready, a command could not start, the
run was interrupted) fails, and a removal that fails is not said, since the host ends by itself.
A run stopped before any launch prints one fixed sentence instead. Nothing a harness, the CLI or
the host printed is shown: each command's output is captured and only its emptiness read. No key
and no address of the deployment is printed. It exits 0 on a pass, 1 on a fail, 2 when it could
not start and 130 when interrupted.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shlex
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, TextIO

REPO = Path(__file__).resolve().parents[1]
# `common` imports two of the services' packages and this exercise imports the CLI's, which are
# installed nowhere: their roots go on the path, as for the tests, since the owner's command sets no
# `PYTHONPATH`.
CLIENT = REPO / "client"
for _root in (REPO / "services" / "common", REPO / "services" / "reporter", CLIENT):
    if str(_root) not in sys.path:
        sys.path.append(str(_root))

import common
from rhi_cli import harness as login_files
from rhi_cli import store

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence

# The mock pool, by the gateway's name for it, and the one state of the status in which it serves.
POOL = "mock"
READY = "ready"
# The host: its size and its length, the shortest that covers the four harnesses.
SIZE = "small"
LIFETIME = "10m"
NAME_PREFIX = "harnesses-"
HARNESSES = ("claude", "codex", "opencode", "pi")
PROMPT = "Reply with one word: ready."
# The provider name the guide's OpenCode and Pi entries, and Codex's profile, are written under.
PROVIDER = login_files.NAME
# What OpenCode's command merges into its configuration: the pool among the models of the provider,
# which a host's entry does not declare (step 3).
OPENCODE_POOL = json.dumps({"provider": {PROVIDER: {"models": {POOL: {}}}}}, separators=(",", ":"))
# Seconds: a harness's whole run, the launch with its wait (the CLI's own wait is ten minutes),
# and one removal.
HARNESS_SECONDS = 180.0
UP_SECONDS = 15 * 60.0
RM_SECONDS = 120.0
# What ends a process group that outlived its time or was interrupted, and what waits for its pipes.
REAP_SECONDS = 10.0
SIGNALS = (signal.SIGTERM, *((signal.SIGHUP,) if hasattr(signal, "SIGHUP") else ()))

PASS = "pass"
FAIL = "fail"
NOT_AN_ENDPOINT = "The endpoint is not a host name or an https address: nothing was run."
NO_KEY = "The spikes' students' keys cannot be read: run the exercise with the owner's credentials."
NOT_SERVING = "The mock pool cannot serve: book a session of it, then run the exercise again."

# One command's run: its exit status and what it printed on its standard output.
type Ran = tuple[int, str]
# Runs a command with an environment and a time limit; `subprocess.TimeoutExpired` past the limit.
type Runner = Callable[[Sequence[str], Mapping[str, str], float], Ran]


def command_of(harness: str) -> list[str]:
    """The words of `harness`'s one-shot form with `PROMPT`, its model named `POOL` by its own option."""
    if harness == "claude":
        return ["claude", "-p", PROMPT, "--model", POOL]
    if harness == "codex":
        # The profile is how Codex knows the endpoint (student guide, section 3), and `exec` refuses
        # a folder outside a git repository, as a host's home is, without the check skipped.
        return ["codex", "exec", "--profile", login_files.NAME, "--skip-git-repo-check", "--model", POOL, PROMPT]
    if harness == "opencode":
        return [
            "env",
            f"OPENCODE_CONFIG_CONTENT={OPENCODE_POOL}",
            "opencode",
            "run",
            "--model",
            f"{PROVIDER}/{POOL}",
            PROMPT,
        ]
    if harness == "pi":
        return ["pi", "--print", "--provider", PROVIDER, "--model", POOL, PROMPT]
    raise ValueError("not one of the four harnesses")


def rhi(*words: str) -> list[str]:
    """The command line of this checkout's CLI with `words`."""
    return [sys.executable, "-m", "rhi_cli", *words]


def ssh_of(name: str, harness: str) -> list[str]:
    """`rhi host ssh <name> -- bash -ic <command>`, the command quoted for the host's shell, which
    `ssh` gives the words after the host's alias as one line."""
    return rhi("host", "ssh", name, "--", "bash", "-ic", shlex.quote(shlex.join(command_of(harness))))


def new_name() -> str:
    """A host's name of this exercise: a DNS label the hosts API takes."""
    return NAME_PREFIX + secrets.token_hex(3)


def make_home(home: Path, endpoint: str, key: str) -> dict[str, str]:
    """Write into `home` what `rhi login` would keep there, the endpoint and the key (`rhi_cli.store`),
    and return the environment that makes the CLI use it."""
    folder = home / "rhi"
    folder.mkdir(mode=0o700)
    (folder / store.CONFIG_FILE).write_text(json.dumps({"endpoint": endpoint, "installation": None}), encoding="utf-8")
    fd = os.open(folder / store.KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, key.encode("utf-8"))
    finally:
        os.close(fd)
    paths = [str(CLIENT), *filter(None, [os.environ.get("PYTHONPATH")])]
    return {**os.environ, "XDG_CONFIG_HOME": str(home), "PYTHONPATH": os.pathsep.join(paths)}


def run_quietly(argv: Sequence[str], environment: Mapping[str, str], seconds: float) -> Ran:
    """Run a command in a process group of its own, with nothing to read, its output captured: what it
    printed on its standard output, and its status. Past `seconds`, or on an interruption, the whole
    group is killed, `ssh` started by the CLI included, and the exception goes on."""
    process = subprocess.Popen(
        list(argv),
        env=dict(environment),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        printed, _ = process.communicate(timeout=seconds)
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            process.communicate(timeout=REAP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        raise
    return process.returncode, printed


def ran(run: Runner, argv: Sequence[str], environment: Mapping[str, str], seconds: float) -> Ran | None:
    """`argv`'s status and output, or `None` when it could not start or outlived `seconds`."""
    try:
        return run(argv, environment, seconds)
    except (OSError, subprocess.SubprocessError):
        return None


def passed(run: Runner, environment: Mapping[str, str], name: str, harness: str) -> bool:
    """Whether `harness` on the host exits 0 with a non-empty answer within `HARNESS_SECONDS`."""
    result = ran(run, ssh_of(name, harness), environment, HARNESS_SECONDS)
    return result is not None and result[0] == 0 and bool(result[1].strip())


def remove(run: Runner, environment: Mapping[str, str], name: str, *, again: bool) -> bool:
    """`rhi host rm <name>`, and once more when `again` or when an interruption cuts the first: whether
    an interruption arrived during them. A removal that fails is not said: the host ends by itself
    at the end of its `LIFETIME`."""
    interrupted = False
    tries = 2 if again else 1
    made = 0
    while made < tries:
        made += 1
        try:
            ran(run, rhi("host", "rm", name), environment, RM_SECONDS)
        except KeyboardInterrupt:
            interrupted, tries = True, 2
    return interrupted


def exercise(
    endpoint: str,
    *,
    read_key: Callable[[], str],
    state_of: Callable[[str, str], str],
    run: Runner = run_quietly,
    out: TextIO | None = None,
) -> int:
    """The four steps against the gateway at `endpoint`; the exit status."""
    stream = out or sys.stdout

    def say(line: str) -> None:
        print(line, file=stream, flush=True)

    try:
        address = common.gateway_address(endpoint)
    except ValueError:
        say(NOT_AN_ENDPOINT)
        return 2
    try:
        key = read_key()
    except Exception:  # noqa: BLE001 - whatever the SDK raises would repeat AWS's text: one fixed sentence
        say(NO_KEY)
        return 2
    if state_of(address, key) != READY:
        say(NOT_SERVING)
        return 2
    # From the launch on, the output is one line per harness and the verdict, whatever happens: a
    # harness that did not run, because the host never became ready or the run was cut, fails.
    results: list[bool] = []
    with tempfile.TemporaryDirectory(prefix="rhi-harnesses-") as home:
        environment = make_home(Path(home), address, key)
        name = new_name()
        finished = False
        try:
            up = ran(run, rhi("host", "up", "--size", SIZE, "--for", LIFETIME, "--name", name), environment, UP_SECONDS)
            for harness in HARNESSES if up is not None and up[0] == 0 else ():
                results.append(passed(run, environment, name, harness))
                say(f"{harness} {PASS if results[-1] else FAIL}")
            finished = True
        except KeyboardInterrupt:
            pass
        finally:
            cut = remove(run, environment, name, again=not finished)
    for harness in HARNESSES[len(results) :]:
        say(f"{harness} {FAIL}")
    verdict = len(results) == len(HARNESSES) and all(results)
    say(f"verdict {PASS if verdict else FAIL}")
    if not finished or cut:
        return 130
    return 0 if verdict else 1


def _interrupt(_number: int, _frame: object) -> NoReturn:
    raise KeyboardInterrupt


@contextmanager
def interruptions() -> Generator[None]:
    """`SIGTERM` and `SIGHUP` raised as `SIGINT` is, so that each ends the run through the removal."""
    before = {number: signal.signal(number, _interrupt) for number in SIGNALS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def first_student() -> str:
    """The first of the spikes' students' keys, read with the owner's credentials."""
    return common.canary_keys().students[0]


def pool_state(address: str, key: str) -> str:
    """The mock pool's state in the gateway's status, read with `key`; empty when it cannot be read."""
    return common.Gateway(address, POOL, key).state()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Each of the four harnesses on a host, against the mock pool.")
    parser.add_argument("--endpoint", required=True, help="the gateway's host name or https address")
    arguments = parser.parse_args(argv)
    with interruptions():
        return exercise(arguments.endpoint, read_key=first_student, state_of=pool_state)


if __name__ == "__main__":
    sys.exit(main())
