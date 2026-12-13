"""The exercise of the four harnesses on a host (`spikes/host_harnesses.py`): the pool read first,
the launch, each harness's command line, the verdicts, the removal on every path and what is
printed. The CLI is stood in by a runner that records each command and answers as the test says,
and the gateway and the spikes' secret by two functions: nothing leaves the process.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import shlex
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Self

import pytest

import host_harnesses as exercise

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

PLANTED = "planted-student-marker-0123456789abcdef"  # the student's key the exercise must never print
ENDPOINT = "inference.example.com"
ADDRESS = "https://inference.example.com"
PRINTED = "printed-by-the-harness-marker"
CLI = [sys.executable, "-m", "rhi_cli"]
EXPECTED = {
    "claude": ["claude", "-p", exercise.PROMPT, "--model", "mock"],
    "codex": ["codex", "exec", "--profile", "rhi", "--skip-git-repo-check", "--model", "mock", exercise.PROMPT],
    "opencode": [
        "env",
        'OPENCODE_CONFIG_CONTENT={"provider":{"rhi":{"models":{"mock":{}}}}}',
        "opencode",
        "run",
        "--model",
        "rhi/mock",
        exercise.PROMPT,
    ],
    "pi": ["pi", "--print", "--provider", "rhi", "--model", "mock", exercise.PROMPT],
}

type Answer = tuple[int, str] | BaseException


class Cli:
    """Stands for the CLI: records each command line, its environment and its limit, with what the
    home held at the first call, and answers each step as the test says (exit 0 with `PRINTED` by
    default). A step is `up`, `rm` or a harness's name."""

    def __init__(self, **answers: Answer | list[Answer]) -> None:
        self.answers = {step: answer if isinstance(answer, list) else [answer] for step, answer in answers.items()}
        self.calls: list[tuple[list[str], dict[str, str], float]] = []
        self.home: dict[str, object] = {}

    def step(self, argv: Sequence[str]) -> str:
        words = list(argv[len(CLI) :])
        if words[1] == "ssh":
            return next(h for h, form in EXPECTED.items() if shlex.split(shlex.split(" ".join(words[4:]))[2]) == form)
        return words[1]

    def __call__(self, argv: Sequence[str], environment: Mapping[str, str], seconds: float) -> tuple[int, str]:
        assert list(argv[: len(CLI)]) == CLI
        if not self.calls:
            folder = Path(environment["XDG_CONFIG_HOME"]) / "rhi"
            key_file = folder / "key"
            self.home = {
                "config": json.loads((folder / "config.json").read_text(encoding="utf-8")),
                "key": key_file.read_text(encoding="utf-8"),
                "mode": stat.S_IMODE(key_file.stat().st_mode),
            }
        self.calls.append((list(argv), dict(environment), seconds))
        queue = self.answers.get(self.step(argv), [])
        answer = queue.pop(0) if queue else (0, f"{PRINTED}\n")
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def steps(self) -> list[str]:
        return [self.step(argv) for argv, _, _ in self.calls]


def run(cli: Cli, state: str = "ready", read_key: Callable[[], str] = lambda: PLANTED) -> tuple[int, list[str], list]:
    """The exercise's status, its output's lines, and each read of the pool (address, key)."""
    reads: list[tuple[str, str]] = []

    def state_of(address: str, key: str) -> str:
        reads.append((address, key))
        return state

    out = io.StringIO()
    status = exercise.exercise(ENDPOINT, read_key=read_key, state_of=state_of, run=cli, out=out)
    return status, out.getvalue().splitlines(), reads


ALL_PASS = [*(f"{h} pass" for h in EXPECTED), "verdict pass"]


@pytest.mark.parametrize("state", ["", "warming", "unavailable"])
def test_a_pool_that_cannot_serve_stops_the_exercise_before_any_launch(state: str) -> None:
    cli = Cli()
    status, lines, reads = run(cli, state)
    assert (status, lines, cli.calls) == (2, [exercise.NOT_SERVING], [])
    assert reads == [(ADDRESS, PLANTED)]


def test_unreadable_keys_stop_the_exercise_with_a_fixed_sentence() -> None:
    def no_key() -> str:
        raise RuntimeError(f"text of AWS {PLANTED}")

    cli = Cli()
    assert run(cli, read_key=no_key)[:2] == (2, [exercise.NO_KEY])
    assert cli.calls == []


def test_the_steps_run_in_order_in_a_home_of_their_own_and_each_harness_once_by_its_one_shot_form() -> None:
    cli = Cli()
    status, lines, _ = run(cli)
    assert (status, lines) == (0, ALL_PASS)
    assert cli.steps() == ["up", "claude", "codex", "opencode", "pi", "rm"]

    up, *harnesses, rm = [argv[len(CLI) :] for argv, _, _ in cli.calls]
    name = up[up.index("--name") + 1]
    assert up == ["host", "up", "--size", "small", "--for", "10m", "--name", name]
    assert rm == ["host", "rm", name]
    for words, (harness, form) in zip(harnesses, EXPECTED.items(), strict=True):
        assert words[:6] == ["host", "ssh", name, "--", "bash", "-ic"], harness
        # What the host's shell reads: ssh hands it the words after the alias as one line.
        remote = shlex.split(" ".join(words[4:]))
        assert remote[:2] == ["bash", "-ic"] and len(remote) == 3, harness
        assert shlex.split(remote[2]) == form, harness
    assert [seconds for _, _, seconds in cli.calls[1:5]] == [180.0] * 4

    homes = {environment["XDG_CONFIG_HOME"] for _, environment, _ in cli.calls}
    assert len(homes) == 1 and homes != {os.environ.get("XDG_CONFIG_HOME")}
    assert cli.home == {"config": {"endpoint": ADDRESS, "installation": None}, "key": PLANTED, "mode": 0o600}
    assert not Path(homes.pop()).exists()


TIMED_OUT = subprocess.TimeoutExpired(["ssh"], 180.0)


@pytest.mark.parametrize("harness", list(EXPECTED))
@pytest.mark.parametrize("answer", [(1, f"{PRINTED}\n"), (0, ""), (0, " \n"), TIMED_OUT], ids=str)
def test_a_non_zero_exit_an_empty_answer_or_three_minutes_fail_that_harness_and_the_verdict(
    harness: str, answer: Answer
) -> None:
    cli = Cli(**{harness: answer})
    status, lines, _ = run(cli)
    assert status == 1
    assert lines == [*(f"{h} {'fail' if h == harness else 'pass'}" for h in EXPECTED), "verdict fail"]
    assert cli.steps()[-1] == "rm" and cli.steps().count("rm") == 1


HARNESSES = list(EXPECTED)
CUT = KeyboardInterrupt()


@pytest.mark.parametrize(
    ("answers", "steps", "status", "failing"),
    [
        ({"up": (1, PRINTED)}, ["up", "rm"], 1, HARNESSES),
        ({"up": OSError("cannot start")}, ["up", "rm"], 1, HARNESSES),
        ({"up": subprocess.TimeoutExpired(["rhi"], 900.0)}, ["up", "rm"], 1, HARNESSES),
        ({"codex": OSError("cannot start")}, ["up", *HARNESSES, "rm"], 1, ["codex"]),
        ({"rm": (1, PRINTED)}, ["up", *HARNESSES, "rm"], 0, []),
        ({"rm": OSError("cannot start")}, ["up", *HARNESSES, "rm"], 0, []),
        ({"up": CUT}, ["up", "rm", "rm"], 130, HARNESSES),
        ({"claude": CUT}, ["up", "claude", "rm", "rm"], 130, HARNESSES),
        ({"pi": CUT}, ["up", *HARNESSES, "rm", "rm"], 130, ["pi"]),
        ({"rm": [CUT, (0, "")]}, ["up", *HARNESSES, "rm", "rm"], 130, []),
    ],
    ids=[
        "up-fails",
        "up-cannot-start",
        "up-outlives",
        "ssh-cannot-start",
        "rm-fails",
        "rm-cannot-start",
        "cut-in-up",
        "cut-in-a-harness",
        "cut-in-the-last-harness",
        "cut-in-rm",
    ],
)
def test_after_a_launch_the_host_is_removed_and_the_output_is_the_four_lines_and_the_verdict(
    answers: dict, steps: list[str], status: int, failing: list[str]
) -> None:
    cli = Cli(**answers)
    got, lines, _ = run(cli)
    assert cli.steps() == steps
    name = cli.calls[0][0][-1]
    assert all(argv[len(CLI) :] == ["host", "rm", name] for argv, _, _ in cli.calls if "rm" in argv)
    verdict = "fail" if failing else "pass"
    assert (got, lines) == (
        status,
        [*(f"{h} {'fail' if h in failing else 'pass'}" for h in EXPECTED), f"verdict {verdict}"],
    )


def test_a_truncated_status_is_a_pool_that_cannot_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    class Truncated:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            raise http.client.IncompleteRead(b"{", 40)

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: Truncated())
    cli = Cli()
    out = io.StringIO()
    status = exercise.exercise(ENDPOINT, read_key=lambda: PLANTED, state_of=exercise.pool_state, run=cli, out=out)
    assert (status, out.getvalue().splitlines(), cli.calls) == (2, [exercise.NOT_SERVING], [])


def test_the_output_holds_the_four_lines_and_the_verdict_alone() -> None:
    cli = Cli(up=(0, f"{PRINTED} {PLANTED} {ADDRESS}"), opencode=(3, f"{PRINTED} {PLANTED}"))
    _, lines, _ = run(cli)
    assert lines == [f"{h} {'fail' if h == 'opencode' else 'pass'}" for h in EXPECTED] + ["verdict fail"]
    text = "\n".join(lines)
    assert all(marker not in text for marker in (PRINTED, PLANTED, ENDPOINT, "example.com"))


def test_a_command_prints_nothing_through_and_is_killed_whole_past_its_limit(capfd: pytest.CaptureFixture) -> None:
    script = f"echo {PRINTED}; echo {PRINTED} >&2; read line; echo read-$?"
    status, printed = exercise.run_quietly(["sh", "-c", script], os.environ, 30)
    assert (status, printed.split()) == (0, [PRINTED, "read-1"])
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        exercise.run_quietly(["sh", "-c", "sleep 30 & wait"], os.environ, 0.5)
    assert time.monotonic() - started < 10
    assert capfd.readouterr() == ("", "")
