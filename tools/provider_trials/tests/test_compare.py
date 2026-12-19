"""The comparison of the two trials: by provider and stage, in fixed words only, and never a ranking
of partial, synthetic, mismatched or still billable evidence. Every private value written into the
evidence below is a canary that must never be printed."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from provider_trials import compare, rehearsal, upcloud
from provider_trials.controller import FakeClock
from provider_trials.results import Outcome, PrivateEvidence, Provider, Stage, StageRecord, write_evidence
from provider_trials.tests.test_upcloud import FakeApi, _probe, _supply

START = datetime(2027, 1, 1, tzinfo=UTC)
SHAPES = {Provider.UPCLOUD: "GPU-16xCPU-80GB-1xRTXPRO6000", Provider.NEBIUS: "1gpu-24vcpu-218gb"}
CANARIES = ("scope-canary", "zone-canary", "attempt-canary", "c0ffee", "server-canary", "message-canary", "output-canary", "3.1337", "7.4242")
CANARIES += tuple(SHAPES.values()) + ("1111", "2222")
PASSED = {stage: Outcome.PASSED for stage in compare.TRIAL_STAGES}


def evidence(provider: Provider, outcomes: dict[Stage, Outcome] | None = None, **changes: Any) -> PrivateEvidence:
    """A real trial's evidence as the controller writes it, every private value a canary."""
    records = tuple(
        StageRecord(stage, outcome, START, START + timedelta(minutes=5), 1, "message-canary", "output-canary")
        for stage, outcome in (PASSED if outcomes is None else outcomes).items()
    )
    values: dict[str, Any] = {
        "provider": provider,
        "started_at": START,
        "scope": "scope-canary",
        "hardware": {"site": "zone-canary", "shape": SHAPES[provider]},
        "release": {"image_digest": "sha256:" + "1" * 64, "model_revision": "2" * 40},
        "settings": {"attempt": "attempt-canary", "max_duration_minutes": 60, "ref": "c0ffee" * 2},
        "costs": {"estimate_usd": 3.1337, "ceiling_usd": 7.4242, "unit_price_usd_per_hour": 3.1337},
        "cleanup": {"phase": "deleted", "reason": None, "resource": "server-canary"},
        "origin": "provider-api",
        "stages": records,
        "created": 1,
        "deleted": 1,
    }
    return PrivateEvidence(**{**values, **changes})


@pytest.fixture
def state(tmp_path: Path) -> Path:
    folder = tmp_path / "state"
    folder.mkdir(mode=0o700)
    return folder


def run(capsys: pytest.CaptureFixture[str], *argv: str | Path) -> tuple[int, list[str]]:
    """`compare` on the command line, its output checked: fixed words only, and no canary."""
    code = compare.main([str(word) for word in argv])
    out = capsys.readouterr().out
    assert not [canary for canary in CANARIES if canary in out]
    assert set(out.split()) <= compare.VOCABULARY
    return code, out.splitlines()


def both(capsys: pytest.CaptureFixture[str], state: Path, upcloud: PrivateEvidence, nebius: PrivateEvidence) -> tuple[int, list[str]]:
    return run(capsys, "--upcloud", write_evidence(upcloud, state), "--nebius", write_evidence(nebius, state))


def findings(lines: list[str]) -> set[str]:
    return {line.removeprefix("finding ") for line in lines if line.startswith("finding ")}


def test_two_compatible_reports_are_comparable_and_not_ranked(capsys: pytest.CaptureFixture[str], state: Path) -> None:
    code, lines = both(capsys, state, evidence(Provider.UPCLOUD), evidence(Provider.NEBIUS))
    assert code == 0 and lines[-2:] == ["ranking none", "verdict comparable"]
    for p in Provider:
        assert [f"stage {p} {stage} observed" for stage in compare.TRIAL_STAGES] == [line for line in lines if line.startswith(f"stage {p} ")]
        assert {f"hardware {p} rtx-pro-6000 1", f"cleanup {p} settled", f"charges {p} bounded-estimate"} <= set(lines)
    assert findings(lines) == set()
    assert [line for line in lines if line.startswith("unproven ")] == [f"unproven {item}" for item in compare.UNPROVEN]


@pytest.mark.parametrize(
    ("nebius", "category", "expected"),
    [
        (None, None, {"nebius report-missing"}),
        ({Stage.PREFLIGHT: Outcome.NO_CAPACITY, Stage.CLEANUP: Outcome.PASSED}, "no-supply", {"nebius incomplete-evidence", "nebius hardware-unmeasured"}),
        ({Stage.PREFLIGHT: Outcome.UNSUPPORTED, Stage.CLEANUP: Outcome.PASSED}, "unsupported", {"nebius incomplete-evidence", "nebius hardware-unmeasured"}),
        ({Stage.PREFLIGHT: Outcome.PASSED, Stage.CREATE: Outcome.DENIED, Stage.CLEANUP: Outcome.PASSED}, "denied", {"nebius incomplete-evidence"}),
    ],
)
def test_a_missing_or_blocked_site_leaves_the_comparison_incomplete(
    capsys: pytest.CaptureFixture[str], state: Path, nebius: dict[Stage, Outcome] | None, category: str | None, expected: set[str]
) -> None:
    argv: list[str | Path] = ["--upcloud", write_evidence(evidence(Provider.UPCLOUD), state)]
    if nebius is not None:
        blocked = evidence(Provider.NEBIUS, nebius, created=0, deleted=0, cleanup={"phase": "rejected"})
        argv += ["--nebius", write_evidence(blocked, state)]
    code, lines = run(capsys, *argv)
    assert code == 1 and lines[-1] == "verdict not-comparable" and findings(lines) == expected
    assert "stage upcloud engine observed" in lines  # the site that ran is still shown as it ran
    if category:
        assert any(line.startswith("stage nebius ") and line.endswith(f" {category}") for line in lines)
        assert "stage nebius engine unmeasured" in lines  # a stage that never ran is unmeasured, never failed


def test_a_real_probes_shortage_is_kept_and_not_synthetic(capsys: pytest.CaptureFixture[str], machine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A site blocked before its GPU run has only its read-only probe's evidence: its shortage is
    shown as observed at the provider, and its untried stages as unmeasured."""
    api = FakeApi()
    api.responses["/device/availability"] = _supply(0)
    monkeypatch.setattr(upcloud, "_send", api)
    _probe(machine, image_digest="sha256:" + "1" * 64)
    (path,) = (machine.host.state / "runs").iterdir()
    capsys.readouterr()
    code, lines = run(capsys, "--upcloud", path)
    shown = [line for line in lines if line.startswith("stage upcloud ")]
    assert code == 1 and "evidence upcloud read-only-probe" in lines
    assert shown == ["stage upcloud preflight observed", "stage upcloud quota no-supply"] + [f"stage upcloud {s} unmeasured" for s in compare.TRIAL_STAGES[1:]]
    assert {"cleanup upcloud nothing-created", "charges upcloud nothing-created"} <= set(lines)
    assert findings(lines) == {"upcloud incomplete-evidence", "upcloud settings-unrecorded", "nebius report-missing"}


@pytest.mark.parametrize(
    ("stage", "outcome", "line"),
    [
        (Stage.RELEASE, Outcome.FAILED, "stage upcloud release failed"),  # a stage a trial does not usually record
        (Stage.ENGINE, Outcome.FAILED, "stage upcloud engine failed"),  # a second record of a stage that passed
        (Stage.CLEANUP, Outcome.CLEANUP_PENDING, "cleanup upcloud unresolved"),  # pending, whatever the phase says
    ],
)
def test_no_recorded_failure_or_pending_cleanup_is_hidden(
    capsys: pytest.CaptureFixture[str], state: Path, stage: Stage, outcome: Outcome, line: str
) -> None:
    clean = evidence(Provider.UPCLOUD)
    extra = StageRecord(stage, outcome, START, START, 1)
    code, lines = both(capsys, state, dataclasses.replace(clean, stages=(*clean.stages, extra)), evidence(Provider.NEBIUS))
    assert code == 1 and line in lines and "upcloud incomplete-evidence" in findings(lines)
    assert "cleanup upcloud settled" not in lines or stage != Stage.CLEANUP


def test_the_rehearsals_own_evidence_is_synthetic_whatever_its_origin(capsys: pytest.CaptureFixture[str], machine: Any) -> None:
    """The offline rehearsal runs the real controller, so its evidence says `provider-api`: it is
    still told apart, and its simulated stages qualify nothing."""
    clock = FakeClock(START)
    assert rehearsal.main(["approve"], host=machine.host, clock=clock, ask=lambda prompt: None) == 0
    assert rehearsal.main(["run"], host=machine.host, clock=clock, ask=lambda prompt: None) == 0
    (path,) = (machine.host.state / rehearsal.FOLDER / "runs").iterdir()
    assert json.loads(path.read_text())["origin"] == "provider-api"
    capsys.readouterr()
    code, lines = run(capsys, "--upcloud", path)
    assert code == 1 and "upcloud synthetic-evidence" in findings(lines)
    # Copied out of the rehearsal's folder, it is still the rehearsal's; and a fixture's origin is no trial's.
    state = machine.root / "elsewhere"
    state.mkdir(mode=0o700)
    data = json.loads(path.read_text())
    moved = dataclasses.replace(evidence(Provider.UPCLOUD), scope=data["scope"], settings=data["settings"], release=data["release"])
    for synthetic in (moved, evidence(Provider.UPCLOUD, origin="offline-fixture")):
        code, lines = both(capsys, state, synthetic, evidence(Provider.NEBIUS))
        assert code == 1 and findings(lines) >= {"upcloud synthetic-evidence"}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"release": {"image_digest": "sha256:" + "3" * 64, "model_revision": "2" * 40}}, "both release-mismatch"),
        ({"settings": {"attempt": "attempt-canary", "max_duration_minutes": 45, "ref": "c0ffee"}}, "both settings-mismatch"),
        ({"hardware": {"site": "zone-canary", "shape": "GPU-16xCPU-80GB-1xL40S"}}, "both hardware-mismatch"),
        ({"hardware": {"site": "zone-canary", "shape": "GPU-32xCPU-160GB-2xRTXPRO6000"}}, "both hardware-mismatch"),
        ({"hardware": {"site": "zone-canary", "shape": "1xCPU-2GB"}}, "upcloud hardware-unmeasured"),
        ({"release": {"image_digest": "sha256:" + "1" * 64}}, "upcloud release-unrecorded"),
    ],
)
def test_mismatched_or_missing_pins_are_findings(capsys: pytest.CaptureFixture[str], state: Path, changes: dict[str, Any], expected: str) -> None:
    code, lines = both(capsys, state, evidence(Provider.UPCLOUD, **changes), evidence(Provider.NEBIUS))
    assert code == 1 and findings(lines) == {expected}


def test_a_stopped_but_billable_resource_is_neither_torn_down_nor_bounded(capsys: pytest.CaptureFixture[str], state: Path) -> None:
    # The server stopped and was not deleted: its disk still bills, whatever the stage claims.
    stopped = evidence(Provider.UPCLOUD, deleted=0, cleanup={"phase": "unresolved", "reason": "cleanup-unresolved", "resource": "server-canary"})
    code, lines = both(capsys, state, stopped, evidence(Provider.NEBIUS))
    assert code == 1 and {"stage upcloud cleanup unmeasured", "cleanup upcloud unresolved", "charges upcloud unknown"} <= set(lines)
    assert findings(lines) == {"upcloud cleanup-unresolved", "upcloud charges-unknown", "upcloud incomplete-evidence"}


@pytest.mark.parametrize("phase", ["unresolved", "cleanup-pending", "resolved-by-operator"])
def test_an_unresolved_create_is_never_shown_as_resolved(capsys: pytest.CaptureFixture[str], state: Path, phase: str) -> None:
    lost = evidence(
        Provider.NEBIUS,
        {Stage.PREFLIGHT: Outcome.PASSED, Stage.CREATE: Outcome.UNKNOWN, Stage.CLEANUP: Outcome.CLEANUP_PENDING},
        deleted=0,
        cleanup={"phase": phase, "reason": "create-uncertain", "resource": None},
    )
    code, lines = both(capsys, state, evidence(Provider.UPCLOUD), lost)
    assert code == 1 and {"stage nebius create unmeasured", "stage nebius cleanup unmeasured", "cleanup nebius unresolved"} <= set(lines)
    assert {"nebius cleanup-unresolved", "nebius charges-unknown"} <= findings(lines)


@pytest.mark.parametrize(
    "changes",
    [
        {"created": 0, "deleted": 0, "cleanup": {"phase": "rejected", "reason": "create-rejected", "resource": None}},
        {"created": 0, "deleted": 0},  # deleted, with nothing made
        {"cleanup": {"phase": "rejected", "reason": "create-rejected", "resource": None}},  # refused, with something made
    ],
)
def test_passing_stages_that_contradict_the_allocation_are_not_a_trial(
    capsys: pytest.CaptureFixture[str], state: Path, changes: dict[str, Any]
) -> None:
    code, lines = both(capsys, state, evidence(Provider.UPCLOUD, **changes), evidence(Provider.NEBIUS))
    assert code == 1 and lines[-1] == "verdict not-comparable" and "upcloud incomplete-evidence" in findings(lines)
    assert "stage upcloud engine observed" not in lines or "cleanup upcloud unresolved" in lines


def test_a_damaged_or_another_providers_file_is_unreadable(capsys: pytest.CaptureFixture[str], state: Path) -> None:
    damaged = state / "damaged.json"
    damaged.write_text('{"scope": "scope-canary"')
    clean = evidence(Provider.NEBIUS)
    malformed = dataclasses.replace(clean, stages=(dataclasses.replace(clean.stages[0], stage=[]),))  # a damaged file
    others = (write_evidence(evidence(Provider.UPCLOUD), state), write_evidence(malformed, state))
    for path in (damaged, *others, state / "absent.json"):
        code, lines = run(capsys, "--nebius", path, "--upcloud", write_evidence(evidence(Provider.UPCLOUD), state))
        assert code == 1 and "site nebius unreadable" in lines and findings(lines) == {"nebius report-unreadable"}
    # Values of another shape elsewhere are only findings, in fixed words.
    odd = evidence(Provider.NEBIUS, origin=["provider-api"], created="1")  # a damaged file
    code, lines = run(capsys, "--nebius", write_evidence(odd, state))
    assert code == 1 and {"nebius synthetic-evidence", "nebius cleanup-unresolved"} <= findings(lines)
    huge = evidence(Provider.NEBIUS, costs={"estimate_usd": 10**309, "ceiling_usd": 1})  # no float holds it
    code, lines = run(capsys, "--nebius", write_evidence(huge, state))
    assert code == 1 and "charges nebius unknown" in lines and "nebius charges-unknown" in findings(lines)


@pytest.mark.parametrize(
    ("argv", "line"),
    [
        (["--upcloud"], "error usage-refused"),
        (["--upcloud", "a.json", "--upcloud", "b.json"], "error usage-refused"),
        (["a.json"], "error usage-refused"),
        (["--upcloud", "https://example.com/a.json"], "error url-argument-refused"),
        (["--token", "a"], "error credential-argument-refused"),
        (["--nebius", "key=value"], "error credential-argument-refused"),
    ],
)
def test_the_command_line_takes_only_the_two_files(capsys: pytest.CaptureFixture[str], argv: list[str], line: str) -> None:
    assert compare.main(argv) == 2
    assert capsys.readouterr().out.splitlines() == [line, compare.USAGE]
    assert compare.parse_argv(["--upcloud=u.json", "--nebius", "n.json"]) == {Provider.UPCLOUD: Path("u.json"), Provider.NEBIUS: Path("n.json")}
