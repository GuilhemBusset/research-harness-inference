"""The trial commands of the operator CLI: a fixed vocabulary, approval by the operator at a
terminal, a run dispatched only to its provider's module, and status, cancel and reconcile by
reference after launch authority has expired. On the stand-in host (`machine`) with the fake
provider and clock (`bench`), which share one state folder."""

from __future__ import annotations

import json
import os
import pwd
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from provider_trials import plan as plans
from provider_trials import rehearsal
from provider_trials.__main__ import STATE_FOLDER, Command, main, operator_state, parse_argv
from provider_trials.controller import Crash, FakeClock
from provider_trials.journal import Phase
from provider_trials.results import Code, Diagnostic, Provider

REF = "0123456789abcdef"
START = datetime(2027, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (["run"], Code.USAGE),
        (["run", "aws"], Code.USAGE),
        (["run", "upcloud", "extra"], Code.USAGE),
        (["run", "upcloud", "--plan", "p.toml"], Code.USAGE),
        (["run", "upcloud", "--image=example"], Code.CREDENTIAL_ARGUMENT),
        (["run", "https://example.com"], Code.URL_ARGUMENT),
        (["status", "not-a-reference"], Code.USAGE),
        (["cancel", REF, REF], Code.USAGE),
        (["approve"], Code.USAGE),
        (["plan", "--profile", "p.toml"], Code.USAGE),
        (["approve", "--plan", "p.toml", "--plan", "q.toml"], Code.USAGE),
    ],
)
def test_the_trial_commands_take_nothing_but_their_fixed_words(argv: list[str], code: Code) -> None:
    assert parse_argv(argv) == Diagnostic(code)


def test_the_trial_commands_parse_their_one_argument() -> None:
    assert parse_argv(["run", "nebius"]) == Command("run", Provider.NEBIUS)
    assert parse_argv(["reconcile", REF]) == Command("reconcile", ref=REF)
    assert parse_argv(["approve", "--plan=p.toml"]) == Command("approve", path=Path("p.toml"))


def test_the_journal_lives_where_the_account_says_whatever_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    expected = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "state" / STATE_FOLDER
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "elsewhere"))
    assert operator_state() == expected


def _plan_file(folder: Path, bench: Any, **changes: Any) -> Path:
    values = {**bench.plan, **changes}
    lines = ["[trial]"]
    for key, value in values.items():
        if key == "expires_at":
            lines.append(f"{key} = {value.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        elif key == "charges":
            lines.append(f"{key} = {{ {', '.join(f'{k} = {v}' for k, v in value.items())} }}")
        elif isinstance(value, str):
            lines.append(f'{key} = "{value}"')
        elif isinstance(value, list):
            lines.append(f"{key} = [{', '.join(f'"{v}"' for v in value)}]")
        else:
            lines.append(f"{key} = {value}")
    path = folder / "plan.toml"
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)
    return path


class Cli:
    def __init__(self, machine: Any, bench: Any, answer: str | None = None) -> None:
        self.machine, self.bench, self.answer = machine, bench, answer

    def __call__(self, *argv: str | Path, importer: Any = None) -> tuple[int, str]:
        self.machine.capsys.readouterr()
        code = main(
            [str(word) for word in argv],
            host=self.machine.host,
            importer=importer or self.bench.importer,
            clock=self.bench.clock,
            ask=lambda prompt: self.answer,
        )
        return code, self.machine.capsys.readouterr().out


@pytest.fixture
def cli(machine: Any, bench: Any) -> Cli:
    return Cli(machine, bench)


def test_plan_shows_the_digest_and_approve_needs_it_retyped_at_a_terminal(cli: Cli, machine: Any, bench: Any) -> None:
    path = _plan_file(machine.private, bench)
    code, out = cli("plan", "--plan", path)
    digest = next(line.split()[1] for line in out.splitlines() if line.startswith("digest "))
    assert code == 0 and "estimate_usd 4.0 ceiling_usd 10.0" in out and out.endswith("plan: passed\n")
    for answer in (None, "sha256:" + "f" * 64):  # no terminal, or another digest
        cli.answer = answer
        code, out = cli("approve", "--plan", path)
        assert (code, "error operator-confirmation-missing plan" in out) == (1, True)
    assert bench.journal.trials() == ()
    cli.answer = digest
    code, out = cli("approve", "--plan", path)
    (trial,) = bench.journal.trials()
    assert code == 0 and out.endswith(f"\ntrial {trial.ref} upcloud pending\n")
    assert trial.digest == digest


@pytest.mark.parametrize(
    ("change", "finding"),
    [
        (lambda path: path.chmod(0o644), "error unsafe-permissions plan"),
        (lambda path: path.rename(path.parent.parent / "checkout" / "plan.toml"), "error tracked-path plan"),
    ],
)
def test_approve_refuses_a_plan_file_that_is_not_private(cli: Cli, machine: Any, bench: Any, change: Any, finding: str) -> None:
    path = _plan_file(machine.private, bench)
    cli.answer = "anything"
    change(path)
    moved = path if path.exists() else machine.host.checkout / "plan.toml"
    code, out = cli("approve", "--plan", moved)
    assert code == 1 and finding in out.splitlines()


def test_plan_refuses_a_charge_without_a_bound(cli: Cli, machine: Any, bench: Any) -> None:
    path = _plan_file(machine.private, bench, charges={"storage": 0.5, "network": 0.5, "helper": 0.0})
    code, out = cli("plan", "--plan", path)
    assert code == 1 and "error cost-uncertain plan" in out.splitlines()


def _missing(name: str) -> Any:
    raise ImportError(name)


def test_run_dispatches_to_its_providers_module_and_fails_closed_without_one(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    assert cli("run", "upcloud", importer=_missing) == (1, "error trial-unavailable trial\n")
    assert bench.journal.get(ref).phase == Phase.PENDING and bench.creates == 0
    code, out = cli("run", "upcloud")
    assert code == 0 and out.startswith(f"trial {ref} upcloud deleted\n") and '"outcome": "passed"' in out


def test_status_cancel_and_reconcile_work_after_launch_authority_expired(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    bench.cloud.on["ready"] = lambda: (_ for _ in ()).throw(Crash())
    with pytest.raises(Crash):
        cli("run", "upcloud")
    bench.cloud.on.clear()
    bench.clock.sleep(timedelta(days=3).total_seconds())
    bench.cloud.launch_expires = bench.clock.now()
    assert cli("status", ref) == (0, f"trial {ref} upcloud created\n")
    assert cli("cancel", ref) == (0, f"trial {ref} upcloud created\ncancel-requested\n")
    code, out = cli("reconcile", ref)
    assert code == 0 and out.startswith(f"trial {ref} upcloud deleted\n")
    assert cli("status", "f" * 16) == (1, "error unknown-reference journal\nstatus: failed\n")


def test_cancel_withdraws_a_pending_approval(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    assert cli("cancel", ref) == (0, f"trial {ref} upcloud withdrawn\n")
    assert cli("run", "upcloud") == (1, "error approval-missing journal\n")
    assert bench.creates == 0


def test_reconcile_records_the_operators_resolution_only_at_a_terminal(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    bench.cloud.create_mode = "vanish"
    cli("run", "upcloud")
    code, out = cli("reconcile", ref)
    assert code == 1 and out.startswith(f"trial {ref} upcloud unresolved\n")
    cli.answer = ref
    code, out = cli("reconcile", ref)
    assert code == 0 and out.startswith(f"trial {ref} upcloud resolved-by-operator\n")


def test_reconcile_never_takes_the_operators_word_over_a_create_the_provider_shows_pending(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    bench.approve(provider="nebius", attempt="attempt-0002")
    bench.cloud.create_mode, bench.cloud.late_after = "lose", 7200  # still scheduled for two hours
    cli("run", "upcloud")
    cli.answer = ref
    code, out = cli("reconcile", ref)
    assert code == 1 and f"trial {ref} upcloud unresolved\n" in out and "observed operation pending listed 0\n" in out
    assert cli("run", "nebius") == (1, "error attempt-outstanding journal\n")
    assert bench.creates == 1
    bench.clock.sleep(7200)  # it lands: reconcile deletes it, and only then does the lock go
    assert cli("reconcile", ref)[1].startswith(f"trial {ref} upcloud deleted\n")
    assert not bench.cloud.live


def test_a_trial_whose_evidence_cannot_be_kept_does_not_pass(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    (bench.state / "runs").touch()  # no folder for the evidence
    code, out = cli("run", "upcloud")
    trial = bench.journal.get(ref)
    assert code == 1 and "error state-unsafe state" in out and "passed" not in out
    assert (trial.phase, trial.evidence, trial.summary) == (Phase.DELETED, None, None)


def test_reconcile_of_a_lost_journal_needs_the_operator(cli: Cli, bench: Any) -> None:
    ref = bench.approve().ref
    (bench.state / "trials" / "journal.json").unlink()
    assert cli("status", ref) == (1, "error journal-damaged journal\nstatus: failed\n")
    assert cli("reconcile", ref) == (1, "error journal-damaged journal\nreconcile: unresolved\n")
    cli.answer = ref
    assert cli("reconcile", ref) == (0, f"error journal-damaged journal\ntrial {ref} - resolved-by-operator\nreason journal-damaged\n")


class _Killed(FakeClock):
    """Time that stops the process for good a minute in, as `wsl --shutdown` would."""

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        if self.moment > START + timedelta(minutes=1):
            raise Crash


def test_an_interrupted_rehearsal_leaves_durable_state_that_reconcile_cleans_up(machine: Any) -> None:
    run = lambda *argv, clock=None: rehearsal.main(list(argv), host=machine.host, clock=clock or FakeClock(START), ask=lambda prompt: None)
    assert run("approve") == 0
    ref = machine.capsys.readouterr().out.split()[1]
    assert run("approve") == 1  # one rehearsal attempt at a time
    with pytest.raises(Crash):
        run("run", clock=_Killed(START))  # killed during readiness
    machine.capsys.readouterr()
    # After the restart: the journal and the fake's inventory are both still on disk.
    inventory = machine.host.state / "rehearsal" / "fake-cloud.json"
    assert run("status", ref) == 0 and machine.capsys.readouterr().out == f"trial {ref} upcloud created\n"
    assert json.loads(inventory.read_text())["live"]
    assert run("reconcile", ref) == 0 and machine.capsys.readouterr().out.startswith(f"trial {ref} upcloud deleted\n")
    assert json.loads(inventory.read_text())["live"] == {} and json.loads(inventory.read_text())["creates"] == 1
    assert not (machine.host.state / "trials").exists()  # the operator's real journal is untouched


def test_the_example_plan_has_every_field_and_only_placeholders_to_fill() -> None:
    example = Path(__file__).resolve().parents[1] / "example-plan.toml"
    _, found = plans.load(example)
    assert found and {d.code for d in found} == {Code.PLACEHOLDER_REFUSED}
