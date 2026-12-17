"""What a provider trial shows is allow-listed: the private evidence's free text (identifiers, times
of day, provider messages, secrets, child output, unknown fields) never reaches a summary or a
diagnostic, and a summary or a diagnostic outside the vocabulary is refused."""

from __future__ import annotations

import dataclasses
import json
import stat
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from provider_trials.results import (
    SCHEMA_VERSION,
    Code,
    Diagnostic,
    Field,
    Outcome,
    PrivateEvidence,
    Provider,
    Stage,
    StageRecord,
    parse_summary,
    render,
    summarize,
    write_evidence,
)

START = datetime(2026, 12, 17, 13, 45, 7, tzinfo=UTC)
# What may be in the private evidence and must be in nothing shown.
CANARIES = {
    "identifier": "i-0123456789abcdef0",  # hygiene: allow resource-id (a canary that must not escape)
    "uuid": "3f2b9c1e-8d4a-4f6b-9e21-7c5d0a1b2c3d",
    "host": "gpu-7.canary.example.com",
    "time of day": "13:45",
    "date": "2026-12-17",
    "provider message": "QuotaExceeded canary-provider-message",
    "secret": "canary-secret-value-9d2e",
    "child output": "canary-child-stdout",
    "unknown field": "canary_unknown_field",
}


def _evidence(created: int = 1, deleted: int = 1, outcome: Outcome = Outcome.PASSED) -> PrivateEvidence:
    def at(minutes: int) -> datetime:
        return START + timedelta(minutes=minutes)

    return PrivateEvidence(
        provider=Provider.NEBIUS,
        started_at=START,
        scope=CANARIES["uuid"],
        hardware={"gpu": "canary-gpu", "host": CANARIES["host"]},
        release={"image": "sha256:" + "0" * 64},
        settings={"token": CANARIES["secret"], CANARIES["unknown field"]: "x"},
        costs={"usd": 1.25},
        cleanup={"resource": CANARIES["identifier"]},
        origin="provider-api",
        stages=(
            StageRecord(Stage.QUOTA, Outcome.PASSED, at(0), at(1), 1, CANARIES["provider message"]),
            StageRecord(Stage.CREATE, outcome, at(1), at(9), 3, "", CANARIES["child output"]),
        ),
        created=created,
        deleted=deleted,
    )


def test_a_summary_holds_the_allow_listed_fields_and_nothing_of_the_evidence() -> None:
    shown = render(summarize(_evidence(outcome=Outcome.NO_CAPACITY)))
    assert not [name for name, canary in CANARIES.items() if canary in shown]
    data = json.loads(shown)
    assert data == {
        "schema": SCHEMA_VERSION,
        "provider": "nebius",
        "outcome": "no_capacity",
        "created": 1,
        "deleted": 1,
        "stages": [
            {"stage": "quota", "outcome": "passed", "start_s": 0, "end_s": 60, "attempts": 1},
            {"stage": "create", "outcome": "no_capacity", "start_s": 60, "end_s": 540, "attempts": 3},
        ],
    }


@pytest.mark.parametrize(
    ("created", "deleted", "outcome", "expected"),
    [
        (2, 1, Outcome.PASSED, Outcome.CLEANUP_PENDING),
        (1, 1, Outcome.DENIED, Outcome.DENIED),
        (0, 0, Outcome.UNSUPPORTED, Outcome.UNSUPPORTED),
        (1, 1, Outcome.UNKNOWN, Outcome.UNKNOWN),
        (1, 1, Outcome.PASSED, Outcome.PASSED),
    ],
)
def test_the_run_s_outcome_is_a_fixed_one(created: int, deleted: int, outcome: Outcome, expected: Outcome) -> None:
    assert summarize(_evidence(created, deleted, outcome)).outcome == expected


def _shown() -> dict[str, Any]:
    return json.loads(render(summarize(_evidence())))


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(message=CANARIES["provider message"]),  # an unknown field
        lambda d: d.update(outcome="exploded"),  # an outcome outside the vocabulary
        lambda d: d.update(provider="aws"),
        lambda d: d.update(schema=SCHEMA_VERSION + 1),
        lambda d: d["stages"][0].update(host=CANARIES["host"]),
        lambda d: d["stages"][0].update(start_s=CANARIES["time of day"]),
        lambda d: d["stages"][0].update(end_s=-1),
        lambda d: d["stages"][0].update(attempts=1.5),
        lambda d: d.pop("created"),
    ],
)
def test_a_summary_outside_the_allow_list_is_refused(change: Any) -> None:
    data = _shown()
    change(data)
    with pytest.raises(ValueError):
        parse_summary(data)


def test_a_summary_built_by_hand_is_checked_on_the_way_out() -> None:
    summary = summarize(_evidence())
    with pytest.raises(ValueError):
        render(dataclasses.replace(summary, outcome=CANARIES["provider message"]))


def test_a_diagnostic_is_only_the_vocabulary() -> None:
    assert Diagnostic(Code.BOUND_INVALID, Field.DEADLINE_MINUTES).render() == "error bound-invalid deadline_minutes"
    with pytest.raises(TypeError):
        Diagnostic(CANARIES["provider message"])  # ty: ignore[invalid-argument-type] - free text is refused
    with pytest.raises(TypeError):
        Diagnostic(Code.UNKNOWN_FIELD, CANARIES["unknown field"])  # ty: ignore[invalid-argument-type] - the same


def test_nothing_of_a_profile_an_argument_or_a_child_escapes_through_the_diagnostics(machine: Any) -> None:
    # Child output that would quote the checkout or the clock is compared, never shown.
    machine.child("git", 1, f"fatal: {CANARIES['child output']} {CANARIES['time of day']}\n")
    machine.child("timedatectl", 1, f"{CANARIES['child output']} {CANARIES['date']}\n")
    profile = machine.profile(
        scope=CANARIES["uuid"] + " " + CANARIES["provider message"],
        site=f"https://{CANARIES['host']}/",
        shape=CANARIES["identifier"] + "/" + CANARIES["time of day"],
        credential_file=CANARIES["secret"],
        **{CANARIES["unknown field"]: CANARIES["secret"]},
    )
    outputs = [
        machine.cli("doctor", "--profile", profile)[1],
        machine.cli("probe", "upcloud", "--profile", profile)[1],
        machine.cli("doctor", "--profile", profile, "--token", CANARIES["secret"])[1],
        machine.cli("doctor", "--profile", f"https://{CANARIES['host']}/{CANARIES['identifier']}")[1],
        machine.cli("doctor", CANARIES["unknown field"], "--profile", profile)[1],
    ]
    joined = "\n".join(outputs)
    assert not [name for name, canary in CANARIES.items() if canary in joined]
    assert str(machine.root) not in joined  # nor a path, which may name the machine's user
    assert {"error checkout-modified checkout", "error missing-prerequisite clock"} <= set(outputs[0].splitlines())
    assert {"error unknown-field profile", "error url-value-refused site"} <= set(outputs[0].splitlines())
    assert "error credential-inline-refused credential_file" in outputs[0].splitlines()


def test_the_evidence_is_written_privately_and_never_replaced(tmp_path: Any) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    state.chmod(0o700)
    first, second = write_evidence(_evidence(), state), write_evidence(_evidence(), state)
    assert first != second
    assert stat.S_IMODE(first.stat().st_mode) == 0o600
    assert stat.S_IMODE(first.parent.stat().st_mode) == 0o700
    assert json.loads(first.read_text(encoding="utf-8"))["cleanup"] == {"resource": CANARIES["identifier"]}
    state.chmod(0o755)
    with pytest.raises(PermissionError):
        write_evidence(_evidence(), state)


def test_no_evidence_is_written_into_a_git_work_tree(tmp_path: Any) -> None:
    state = tmp_path / "state"
    (state / "runs" / ".git").mkdir(parents=True)
    for folder in (state, state / "runs"):
        folder.chmod(0o700)
    with pytest.raises(PermissionError):
        write_evidence(_evidence(), state)
    assert not list(state.rglob("*.json"))
