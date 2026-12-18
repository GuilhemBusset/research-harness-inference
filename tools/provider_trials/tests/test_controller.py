"""The controller drives one trial to cleanup or a durable unresolved state, and creates nothing
unless every admission check passes. Time and the provider are fakes (`conftest.Bench`)."""

from __future__ import annotations

import dataclasses
import json
import stat
import types
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from provider_trials import controller
from provider_trials import plan as plans
from provider_trials.controller import Crash
from provider_trials.journal import Journal, Phase
from provider_trials.results import Code, Outcome, Stage

if TYPE_CHECKING:
    from collections.abc import Callable

Bench = Any  # conftest.Bench: a fixture, not importable by name
START = datetime(2027, 1, 1, tzinfo=UTC)  # where the bench's clock starts

# What a refused admission may still do: read the site, and arm or disarm the guard.
PROTECTIVE = {"probe", "arm", "disarm"}


def test_a_trial_runs_every_stage_once_and_ends_with_its_resource_confirmed_gone(bench: Bench) -> None:
    ref = bench.approve().ref
    report = bench.run()
    assert report.summary is not None and report.trial is not None
    assert report.summary.outcome == Outcome.PASSED
    assert (report.summary.created, report.summary.deleted) == (1, 1)
    assert [s.stage for s in report.summary.stages] == [Stage.PREFLIGHT, Stage.CREATE, Stage.BOOT, Stage.ENGINE, Stage.CLEANUP]
    assert bench.creates == 1
    calls = bench.cloud.calls
    order = [calls.index(name) for name in ("probe", "arm", "create", "ready", "check", "delete")]
    assert order == sorted(order)
    assert calls[-1] == "disarm" and calls[-2] == "list"  # the last list found nothing, then the guard was disarmed
    assert not bench.cloud.live
    trial = bench.journal.get(ref)
    assert trial.phase == Phase.DELETED
    assert trial.evidence is not None and trial.summary is not None
    evidence = bench.state / "runs" / trial.evidence
    assert stat.S_IMODE(evidence.stat().st_mode) == 0o600
    assert json.loads(evidence.read_text())["deleted"] == 1
    assert json.loads(trial.summary)["outcome"] == "passed"
    # Bounded by fake time: readiness, the check and cleanup took minutes, not the hour allowed.
    assert bench.clock.now() - START < timedelta(minutes=10)


def _no_hooks(bench: Bench) -> Callable[[str], Any]:
    return lambda name: object()


def _no_guard(bench: Bench) -> Callable[[str], Any]:
    hooks = bench.cloud.hooks
    return lambda name: types.SimpleNamespace(hooks=lambda plan: dataclasses.replace(hooks(plan), guard=None))


def _absent(bench: Bench) -> Callable[[str], Any]:
    def importer(name: str) -> Any:
        raise ImportError(name)

    return importer


@pytest.mark.parametrize("module", [_absent, _no_hooks, _no_guard], ids=["absent", "no-hooks", "no-guard"])
def test_a_missing_or_incomplete_trial_module_creates_nothing(bench: Bench, module: Callable[[Bench], Callable[[str], Any]]) -> None:
    ref = bench.approve().ref
    report = controller.run(controller.Provider.UPCLOUD, journal=bench.journal, state=bench.state, importer=module(bench), clock=bench.clock)
    assert [d.code for d in report.diagnostics] == [Code.TRIAL_UNAVAILABLE]
    assert bench.creates == 0 and bench.cloud.calls == []
    # Absent: checked before the approval is consumed. Incomplete: consumed, released undispatched.
    assert bench.journal.get(ref).phase in (Phase.PENDING, Phase.CANCELLED_BEFORE_DISPATCH)
    assert not bench.journal.get(ref).outstanding


@pytest.mark.parametrize("pending", [0, 2])
def test_no_single_approval_creates_nothing(bench: Bench, pending: int) -> None:
    approved = [bench.approve(attempt=f"attempt-000{n}").ref for n in range(pending)]
    bench.approve(provider="nebius", attempt="attempt-0100")  # another provider's approval is not a candidate
    report = bench.run()
    assert [d.code for d in report.diagnostics] == [Code.APPROVAL_MISSING if not pending else Code.APPROVAL_AMBIGUOUS]
    assert bench.creates == 0 and bench.cloud.calls == []
    assert all(bench.journal.get(ref).phase == Phase.PENDING for ref in approved)


def _past_expiry(bench: Bench) -> None:
    bench.clock.moment = START + timedelta(days=2)


REFUSALS: dict[str, tuple[dict[str, Any], Callable[[Bench], None] | dict[str, Any], Code]] = {
    "expired plan": ({}, _past_expiry, Code.PLAN_EXPIRED),
    "no room for duration and cleanup": ({"expires_at": START + timedelta(minutes=70)}, {}, Code.PLAN_EXPIRED),
    "changed plan": ({"digest": "sha256:" + "1" * 64}, {}, Code.PLAN_CHANGED),
    "changed shape": ({}, {"shape": "gpu-2"}, Code.PLAN_CHANGED),
    "changed price": ({}, {"price": 2.5}, Code.PLAN_CHANGED),
    "changed billing increment": ({}, {"increment": 60}, Code.PLAN_CHANGED),
    "unapproved write": ({}, {"writes": frozenset({"create-server", "create-volume"})}, Code.WRITE_UNAPPROVED),
    "implicit create retries": ({}, {"create_retries": 3}, Code.WRITE_UNAPPROVED),
    "another scope": ({}, {"reported_scope": "another-project"}, Code.SCOPE_UNSAFE),
    "another site": ({}, {"site": "site-2"}, Code.SCOPE_UNSAFE),
    "scope not isolated": ({}, {"isolated": False}, Code.SCOPE_UNSAFE),
    "scope holds foreign resources": ({}, {"foreign": 1}, Code.SCOPE_UNSAFE),
    "site unreadable": ({}, {"on": {"probe": lambda: (_ for _ in ()).throw(OSError())}}, Code.SITE_UNVERIFIED),
    "guard bound to another attempt": ({}, {"proof_attempt": "attempt-9999"}, Code.GUARD_STALE),
    "guard issued long ago": ({}, {"proof_issued_offset": -timedelta(minutes=10)}, Code.GUARD_STALE),
    "guard issued ahead of the clock": ({}, {"proof_issued_offset": timedelta(minutes=5)}, Code.GUARD_STALE),
    "guard expired before dispatch": ({}, {"proof_lifetime": timedelta(seconds=30), "arm_seconds": 60}, Code.GUARD_STALE),
    # Issued 90 s before dispatch and valid for 61 minutes: it would lapse before the hour's deadline.
    "guard lapses before the run's deadline": ({}, {"proof_lifetime": timedelta(minutes=61), "arm_seconds": 90}, Code.GUARD_STALE),
    "guard beyond the plan's expiry": ({}, {"proof_lifetime": timedelta(days=3)}, Code.GUARD_STALE),
    "uncertain charge": ({}, {"categories": frozenset({"instance", "storage", "snapshots"})}, Code.COST_UNCERTAIN),
    "estimate over ceiling": ({"spend_ceiling_usd": 3.5}, {}, Code.ESTIMATE_EXCEEDED),
    "rounded increments over ceiling": ({"max_duration_minutes": 61, "spend_ceiling_usd": 5.0}, {}, Code.ESTIMATE_EXCEEDED),
}


@pytest.mark.parametrize(("plan", "site", "code"), REFUSALS.values(), ids=REFUSALS.keys())
def test_a_refused_admission_creates_nothing_and_only_guards_and_journals(
    bench: Bench, plan: dict[str, Any], site: Callable[[Bench], None] | dict[str, Any], code: Code
) -> None:
    ref = bench.approve(**plan).ref
    if callable(site):
        site(bench)
    else:
        for key, value in site.items():
            setattr(bench.cloud, key, value)
    report = bench.run()
    assert code in [d.code for d in report.diagnostics]
    assert bench.creates == 0
    assert set(bench.cloud.calls) <= PROTECTIVE
    assert ("arm" in bench.cloud.calls) == ("disarm" in bench.cloud.calls)
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.CANCELLED_BEFORE_DISPATCH, code.value)


def _cancel_on(bench: Bench, ref: str, name: str) -> None:
    bench.cloud.on[name] = lambda: Journal(bench.state).request_cancel(ref, bench.clock.now())


ENDINGS: dict[str, tuple[dict[str, Any], dict[str, Any], Code]] = {
    "readiness timeout": ({}, {"ready_after": 3 * 3600}, Code.READINESS_TIMEOUT),
    "maximum duration during readiness": ({"max_duration_minutes": 10}, {"ready_after": 3600}, Code.DEADLINE_REACHED),
    "maximum duration during the check": ({"max_duration_minutes": 10}, {"check_seconds": 900}, Code.DEADLINE_REACHED),
    "failing check": ({}, {"check_passes": False}, Code.CHECK_FAILED),
    "cancel during readiness": ({}, {"cancel": "ready"}, Code.CANCELLED),
    "cancel during the check": ({}, {"cancel": "check"}, Code.CANCELLED),
}


@pytest.mark.parametrize(("plan", "cloud", "code"), ENDINGS.values(), ids=ENDINGS.keys())
def test_a_trial_that_stops_early_still_ends_deleted(bench: Bench, plan: dict[str, Any], cloud: dict[str, Any], code: Code) -> None:
    ref = bench.approve(**plan).ref
    for key, value in cloud.items():
        _cancel_on(bench, ref, value) if key == "cancel" else setattr(bench.cloud, key, value)
    report = bench.run()
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.DELETED, code.value)
    assert report.summary is not None and report.summary.outcome != Outcome.PASSED
    assert (report.summary.created, report.summary.deleted) == (1, 1)
    assert bench.creates == 1 and not bench.cloud.live


def test_cleanup_runs_after_the_launch_credential_expired(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.cloud.launch_expires = START + timedelta(minutes=2)  # expires during the check
    bench.run()
    assert bench.journal.get(ref).phase == Phase.DELETED and not bench.cloud.live


BLOCKED: dict[str, dict[str, Any]] = {
    "changed project": {"scope_changed": True},
    "a listing in another scope": {"foreign_listing": True},
    "expired cleanup access": {"cleanup_expires": START},
}


@pytest.mark.parametrize("blocked", BLOCKED.values(), ids=BLOCKED.keys())
def test_blocked_cleanup_stays_unresolved_and_deletes_nowhere_else(bench: Bench, blocked: dict[str, Any]) -> None:
    ref = bench.approve().ref

    def block() -> None:
        for key, value in blocked.items():
            setattr(bench.cloud, key, value)

    bench.cloud.on["check"] = block
    report = bench.run()
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.UNRESOLVED, Code.CLEANUP_BLOCKED.value)
    assert "delete" not in bench.cloud.calls and bench.cloud.live
    assert report.summary is not None and report.summary.outcome == Outcome.CLEANUP_PENDING
    assert bench.reconcile(ref).phase == Phase.UNRESOLVED  # still blocked: still unresolved


def test_a_resource_that_does_not_go_stays_unresolved_after_the_cleanup_deadline(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.cloud.delete_sticks = True
    report = bench.run()
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.UNRESOLVED, Code.CLEANUP_UNRESOLVED.value)
    assert report.summary is not None and report.summary.outcome == Outcome.CLEANUP_PENDING
    bench.cloud.delete_sticks = False
    assert bench.reconcile(ref).phase == Phase.DELETED


# A restart: the process dies inside a stage, and a new controller picks the attempt up from the
# journal, after both the plan and the launch credential have expired.
RESTARTS = {
    "preflight": ("probe", Phase.CONSUMED, Phase.CANCELLED_BEFORE_DISPATCH),
    "readiness": ("ready", Phase.CREATED, Phase.DELETED),
    "synthetic check": ("check", Phase.READY, Phase.DELETED),
    "shutdown": ("delete", Phase.CLEANUP_PENDING, Phase.DELETED),
}


@pytest.mark.parametrize(("hook", "left", "ended"), RESTARTS.values(), ids=RESTARTS.keys())
def test_a_restart_after_any_stage_reaches_cleanup_with_the_cleaner_alone(bench: Bench, hook: str, left: Phase, ended: Phase) -> None:
    ref = bench.approve().ref

    def crash() -> None:
        raise Crash

    bench.cloud.on[hook] = crash
    with pytest.raises(Crash):
        bench.run()
    assert bench.journal.get(ref).phase == left
    bench.cloud.on.clear()
    bench.clock.moment = START + timedelta(days=3)
    bench.cloud.launch_expires = START + timedelta(hours=1)
    calls = len(bench.cloud.calls)
    assert bench.reconcile(ref).phase == ended
    assert "create" not in bench.cloud.calls[calls:] and bench.creates <= 1
    assert not bench.cloud.live


def test_the_ceiling_bounds_the_running_time_to_whole_increments_it_can_pay(bench: Bench) -> None:
    plan, _ = plans.parse_table({**bench.plan, "billing_increment_seconds": 600, "spend_ceiling_usd": 4.0})
    assert plan is not None
    # $2.00 left after $1.00 of other charges and $1.00 of cleanup: six ten-minute increments at $2/h.
    assert plans.billable_seconds(plan) == 3600
    assert plans.estimate(plan) == 4.0
