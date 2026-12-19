"""The provider-trial guides' commands, as an operator types them: every one reaches its module's
own parser, and the owner's walkthrough runs offline end to end with fake providers, on the
stand-in host (`machine`) and the fake clock and clouds (`bench`), with no credential.

A command is read from a line of a code block or from an inline code span of a guide: a
`python -m tools.provider_trials...` invocation wherever it stands (behind `uv run`, `sudo`,
`env` or a unit's `ExecStart`), or a guide's shorthand for one (`WRAPPERS`), with `helper <user>
<module> <arguments>` from the expiry guide. An inline span with no arguments names a command and
is not one. Placeholders (`<...>`, `$name`, `~`, absolute paths) are given values under the test's
temporary folder, so nothing outside it is read or written."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from provider_trials import channel, cleanup, compare, rehearsal, upcloud_trial, worker
from provider_trials.__main__ import Command, main, parse_argv
from provider_trials.controller import FakeClock
from provider_trials.results import Diagnostic

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

RUNBOOKS = Path(__file__).resolve().parents[3] / "docs" / "runbooks"
GUIDES = ("provider-trials.md", "provider-trials-upcloud.md", "provider-trials-nebius.md", "provider-trials-expiry.md", "provider-trials-worker.md")
PACKAGE = "tools.provider_trials"
MODULE = re.compile(r"tools\.provider_trials(?:\.[a-z_]+)?")
# Where a guide writes a shorthand for a module: UpCloud's "Run one private GPU trial" (`trials`,
# `trial`) and this guide's "Rehearse a disconnect and a restart" (`rehearsal status "$ref"`).
WRAPPERS = {
    "provider-trials-upcloud.md": {"trials": PACKAGE, "trial": f"{PACKAGE}.upcloud_trial"},
    "provider-trials.md": {"rehearsal": f"{PACKAGE}.rehearsal"},
}
# The expiry guide's step 3 runs the reconciler bare to show that its environment is complete:
# it prints the usage line and exits 2, as documented.
REFUSED = {(f"{PACKAGE}.cleanup", ())}
REF = "0123456789abcdef"
SHAPES = {"upcloud": "GPU-16xCPU-80GB-1xRTXPRO6000", "nebius": "1gpu-24vcpu-218gb"}


@dataclasses.dataclass(frozen=True)
class Documented:
    module: str
    argv: tuple[str, ...]


def snippets(text: str) -> Iterator[tuple[str, bool]]:
    """Each line of each code block, a `\\` continuing it, then each inline code span of the
    prose; with whether it is a span."""
    fence, pending, prose = "", "", []
    for line in text.splitlines():
        stripped = line.strip()
        if not fence:
            if stripped.startswith(("```", "~~~")):
                fence = stripped[:3]
            else:
                prose.append(line)
            continue
        if stripped and set(stripped) == {fence[0]}:
            fence = ""
            continue
        pending += stripped
        if pending.endswith("\\"):
            pending = pending[:-1] + " "
            continue
        yield pending, False
        pending = ""
    for span in re.findall(r"`([^`]+)`", "\n".join(prose)):
        yield " ".join(span.split()), True


def _invocation(words: list[str], wrappers: dict[str, str]) -> Documented | None:
    if "-m" in words and len(words) > words.index("-m") + 1 and MODULE.fullmatch(words[words.index("-m") + 1]):
        at = words.index("-m") + 1
        return Documented(words[at], tuple(words[at + 1 :]))
    while words and re.match(r"[A-Za-z_]\w*=", words[0]):
        words = words[1:]
    if len(words) > 2 and words[0] == "helper" and MODULE.fullmatch(words[2]):
        return Documented(words[2], tuple(words[3:]))
    if words and words[0] in wrappers:
        return Documented(wrappers[words[0]], tuple(words[1:]))
    return None


def documented(guide: str) -> list[Documented]:
    """The guide's commands of the provider trials, as the shell splits them."""
    found = []
    for snippet, inline in snippets((RUNBOOKS / guide).read_text(encoding="utf-8")):
        text = re.sub(r"<[^<>]+>", lambda m: "@ref@" if m[0] == "<ref>" else "@placeholder@", snippet)
        lexer = shlex.shlex(text, posix=True, punctuation_chars="|&;()<>")
        lexer.whitespace_split, lexer.commenters = True, "#"
        try:
            words = list(lexer)
        except ValueError:  # prose that is no shell
            continue
        segment: list[str] = []
        redirected = False  # the word after a redirection is its file, not an argument
        for word in [*words, ";"]:
            if redirected or (set(word) <= set("<>&") and set(word) & set("<>")):
                redirected = not redirected
                continue
            if not set(word) <= set("|&;()"):
                segment.append(word)
                continue
            command = _invocation(segment, WRAPPERS.get(guide, {}))
            segment = []
            if command is not None and (command.argv or not inline):
                found.append(command)
    return found


def expand(word: str, tmp: Path) -> str:
    """A word's value as the operator's shell would give it, every place under `tmp`."""
    word = word.replace("@ref@", REF).replace("$ref", REF).replace("@placeholder@", str(tmp / "placeholder"))
    word = re.sub(r"\$\{?\w+\}?", str(tmp / "value"), word)
    if word.startswith("~"):
        return str(tmp / "home") + word[1:]
    return str(tmp) + word if word.startswith("/") else word


def _no_module(name: str) -> Any:
    raise ImportError(name)


def accepted(command: Documented, tmp: Path, capsys: pytest.CaptureFixture[str]) -> bool:
    """Whether the module's own parser takes the words. The modules that parse inside `main` are
    run: what they do then fails on the temporary placeholders, but never with their usage line."""
    argv = [expand(word, tmp) for word in command.argv]
    parsers: dict[str, Callable[[list[str]], bool]] = {
        PACKAGE: lambda a: isinstance(parse_argv(a), Command),
        f"{PACKAGE}.compare": lambda a: not isinstance(compare.parse_argv(a), Diagnostic),
        f"{PACKAGE}.rehearsal": lambda a: rehearsal.parse(a) is not None,
    }
    if command.module in parsers:
        return parsers[command.module](argv)
    runs: dict[str, tuple[Callable[[list[str]], object], str]] = {
        f"{PACKAGE}.channel": (lambda a: channel.main(a, clock=FakeClock(datetime.now().astimezone()), importer=_no_module), channel.USAGE),
        f"{PACKAGE}.cleanup": (lambda a: cleanup.main(a, clock=FakeClock(datetime.now().astimezone()), importer=_no_module), cleanup.USAGE),
        f"{PACKAGE}.upcloud_trial": (lambda a: upcloud_trial.main(a, path=lambda: tmp / "upcloud-site.toml"), upcloud_trial.USAGE),
        f"{PACKAGE}.worker": (lambda a: worker.main(a, repo=tmp), worker.USAGE),
    }
    run, usage = runs[command.module]
    capsys.readouterr()
    with contextlib.suppress(Exception):
        run(argv)
    captured = capsys.readouterr()
    return usage not in captured.out + captured.err


@pytest.mark.parametrize("guide", GUIDES)
def test_every_documented_command_is_one_its_module_parses(guide: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commands = documented(guide)
    assert commands, "the guide shows no command of the provider trials"
    refused = [c for c in commands if accepted(c, tmp_path, capsys) == ((c.module, c.argv) in REFUSED)]
    assert refused == []


def test_the_guides_reach_every_command_line_of_the_trials(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    modules = {command.module for guide in GUIDES for command in documented(guide)}
    assert modules == {PACKAGE, *(f"{PACKAGE}.{name}" for name in ("compare", "rehearsal", "channel", "cleanup", "upcloud_trial", "worker"))}
    assert not [module for module in modules if accepted(Documented(module, ("frobnicate",)), tmp_path, capsys)]


def _plan_file(folder: Path, plan: dict[str, Any]) -> Path:
    fields = [f"{k} = {v.isoformat() if isinstance(v, datetime) else json.dumps(v)}" for k, v in plan.items() if k != "charges"]
    path = folder / f"{plan['provider']}-plan.toml"
    path.write_text("\n".join(["[trial]", *fields, "[trial.charges]", *(f"{k} = {v}" for k, v in plan["charges"].items())]) + "\n")
    path.chmod(0o600)
    return path


def test_the_owner_walkthrough_runs_offline_with_fake_providers(machine: Any, bench: Any, capsys: pytest.CaptureFixture[str]) -> None:
    def cli(*argv: str | Path, answer: str | None = None) -> tuple[int, str]:
        capsys.readouterr()
        code = main([str(w) for w in argv], host=machine.host, importer=bench.importer, clock=bench.clock, ask=lambda prompt: answer)
        return code, capsys.readouterr().out

    assert cli("doctor", "--profile", machine.profile("upcloud"))[0] == 0
    # The rehearsal first, in its own folder.
    clock = FakeClock(bench.clock.now())
    assert rehearsal.main(["approve"], host=machine.host, clock=clock, ask=lambda prompt: None) == 0
    assert rehearsal.main(["run"], host=machine.host, clock=clock, ask=lambda prompt: None) == 0
    (rehearsed,) = (machine.host.state / rehearsal.FOLDER / "runs").iterdir()
    # Then one trial per provider, each through plan, approve, run and status, on its fake provider.
    evidence = {}
    for number, (provider, shape) in enumerate(SHAPES.items(), start=1):
        bench.clouds[provider].shape = shape
        plan = {**bench.plan, "provider": provider, "attempt": f"attempt-000{number}", "shape": shape, "image_digest": "sha256:" + "1" * 64}
        path = _plan_file(machine.private, plan)
        code, out = cli("plan", "--plan", path)
        assert code == 0, out
        digest = next(line.split()[1] for line in out.splitlines() if line.startswith("digest "))
        code, out = cli("approve", "--plan", path, answer=digest)
        ref = next(line.split()[1] for line in out.splitlines() if line.startswith("trial "))
        assert code == 0, out
        code, out = cli("run", provider)
        assert code == 0, out
        code, out = cli("status", ref)
        evidence[provider] = machine.host.state / next(line.split()[1] for line in out.splitlines() if line.startswith("evidence "))
    # The comparison, as the walkthrough writes it, over the two trials, then with the rehearsal's in place of one.
    (shown,) = [c for c in documented("provider-trials.md") if c.module == f"{PACKAGE}.compare" and "$upcloud_evidence" in c.argv]
    for upcloud, verdict, code in ((evidence["upcloud"], "verdict comparable", 0), (rehearsed, "verdict not-comparable", 1)):
        files = {"$upcloud_evidence": str(upcloud), "$nebius_evidence": str(evidence["nebius"])}
        capsys.readouterr()
        assert compare.main([files.get(word, word) for word in shown.argv]) == code
        lines = capsys.readouterr().out.splitlines()
        assert lines[-2:] == ["ranking none", verdict]
    assert "finding upcloud synthetic-evidence" in lines
