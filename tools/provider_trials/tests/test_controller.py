"""The controller drives one trial to cleanup or a durable unresolved state, and creates nothing
unless every admission check passes. Time and the provider are fakes (`conftest.Bench`)."""

from __future__ import annotations

import dataclasses
import json
import stat
import time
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
    # The last list found nothing and the lookup confirmed the server gone; then the guard was disarmed.
    assert calls[-3:] == ["list", "lookup", "disarm"]
    assert not bench.cloud.live
    trial = bench.journal.get(ref)
    assert trial.phase == Phase.DELETED
    assert trial.evidence is not None and trial.summary is not None
    evidence = bench.state / "runs" / trial.evidence
    assert stat.S_IMODE(evidence.stat().st_mode) == 0o600
    assert json.loads(evidence.read_text())["deleted"] == 1
    assert json.loads(trial.summary)["outcome"] == "passed"
    cleanup = report.summary.stages[-1]
    assert cleanup.end_s > cleanup.start_s  # cleanup's own time: a delete, then a later listing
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
    "no write declared": ({}, {"writes": frozenset()}, Code.WRITE_UNAPPROVED),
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
    # $2/h by the minute: one minute costs $0.0333..., and $2 more is reserved; $2.033333 is short of it.
    "first increment unaffordable": (
        {"max_duration_minutes": 1, "billing_increment_seconds": 60, "spend_ceiling_usd": 2.033333},
        {"increment": 60},
        Code.ESTIMATE_EXCEEDED,
    ),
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


def _suspend_after(bench: Bench, monkeypatch: pytest.MonkeyPatch, written: Phase, then: Callable[[str], None]) -> None:
    """Run `then(ref)` right after the journal records `written`: a host suspended, or a cancel, there."""
    advance = bench.journal.advance

    def suspended(ref: str, phase: Phase | None, *args: Any, **kwargs: Any) -> Any:
        trial = advance(ref, phase, *args, **kwargs)
        if phase == written:
            then(ref)
        return trial

    monkeypatch.setattr(bench.journal, "advance", suspended)


SUSPENSIONS = {
    # The host slept past the plan's expiry and the guard's.
    "past the plan's expiry": ({}, 2 * 86400, Code.PLAN_EXPIRED),
    # Plan and guard still valid, but a one-minute trial has no execution time left.
    "past the create's deadline": ({"max_duration_minutes": 1}, 75, Code.DEADLINE_REACHED),
}


def _before_the_create_thread(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ref: str, then: Callable[[Callable[[], object], float], Any], phase: Phase = Phase.SUBMITTING
) -> None:
    """Hand the create's own call, and no other, to `then(call, seconds)` in place of `bounded`.
    With `phase` READY, the first call after readiness is recorded: the one that starts the check."""
    bounded, handed = controller.bounded, []

    def intercepted(call: Callable[[], object], seconds: float) -> tuple[bool, object]:
        if handed or Journal(bench.state).get(ref).phase != phase:
            return bounded(call, seconds)
        handed.append(call)
        return then(call, seconds)

    monkeypatch.setattr(controller, "bounded", intercepted)


@pytest.mark.parametrize("where", ["while the marker is written", "before the create's thread runs"])
@pytest.mark.parametrize(("plan", "seconds", "code"), SUSPENSIONS.values(), ids=SUSPENSIONS.keys())
def test_a_suspension_before_the_create_is_called_creates_nothing_once_out_of_time(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], seconds: int, code: Code, where: str
) -> None:
    ref = bench.approve(**plan).ref
    if where == "while the marker is written":
        _suspend_after(bench, monkeypatch, Phase.SUBMITTING, lambda ref: bench.clock.sleep(seconds))
    else:  # every check on the controller's thread has passed; the thread that sends starts late
        bounded = controller.bounded
        _before_the_create_thread(bench, monkeypatch, ref, lambda call, limit: (bench.clock.sleep(seconds), bounded(call, limit))[1])
    report = bench.run(journal=bench.journal)
    assert code in [d.code for d in report.diagnostics]
    assert "create" not in bench.cloud.calls and bench.cloud.calls[-1] == "disarm"
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.CANCELLED_BEFORE_DISPATCH, code.value)


def test_a_create_whose_thread_never_ran_by_its_deadline_is_never_sent_afterwards(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = bench.approve().ref
    held: list[Callable[[], object]] = []
    _before_the_create_thread(bench, monkeypatch, ref, lambda call, limit: (held.append(call), (False, None))[1])
    bench.run(journal=bench.journal)
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.CANCELLED_BEFORE_DISPATCH, Code.DEADLINE_REACHED.value)
    with pytest.raises(controller.Unsent):  # the thread gets to run at last, well within the plan's time
        held[0]()
    assert "create" not in bench.cloud.calls


@pytest.mark.parametrize("event", ["cancel", "suspend", "never runs"])
def test_a_check_whose_thread_runs_late_is_never_sent_once_cancelled_or_out_of_time(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    # Every check on the controller's thread has passed; the thread that sends the check starts late.
    ref = bench.approve(max_duration_minutes=1).ref
    bench.cloud.ready_after = 0
    bounded = controller.bounded
    held: list[Callable[[], object]] = []

    def then(call: Callable[[], object], limit: float) -> tuple[bool, object]:
        if event == "never runs":  # not by the check's deadline: abandoned
            held.append(call)
            return False, None
        if event == "cancel":
            bench.journal.request_cancel(ref, bench.clock.now())
        else:
            bench.clock.sleep(75)
        return bounded(call, limit)

    _before_the_create_thread(bench, monkeypatch, ref, then, Phase.READY)
    bench.run(journal=bench.journal)
    for call in held:  # the thread gets to run at last
        with pytest.raises(controller.Unsent):
            call()
    trial = bench.journal.get(ref)
    code = Code.CANCELLED if event == "cancel" else Code.DEADLINE_REACHED
    assert "check" not in bench.cloud.calls
    assert (trial.phase, trial.reason) == (Phase.DELETED, code.value) and not bench.cloud.live


@pytest.mark.parametrize("event", ["cancel", "suspend"])
def test_the_check_never_starts_once_cancelled_or_out_of_time_after_readiness_is_recorded(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    ref = bench.approve(max_duration_minutes=1).ref
    bench.cloud.ready_after = 0

    def then(ref: str) -> None:
        if event == "cancel":
            bench.journal.request_cancel(ref, bench.clock.now())
        else:
            bench.clock.sleep(75)

    _suspend_after(bench, monkeypatch, Phase.READY, then)
    bench.run(journal=bench.journal)
    assert "check" not in bench.cloud.calls
    trial = bench.journal.get(ref)
    code = Code.CANCELLED if event == "cancel" else Code.DEADLINE_REACHED
    assert (trial.phase, trial.reason) == (Phase.DELETED, code.value) and not bench.cloud.live


def test_a_plan_must_approve_the_writes_every_trial_makes(bench: Bench) -> None:
    plan, found = plans.parse_table({**bench.plan, "approved_writes": ["create-server"]})
    assert plan is None and [d.code for d in found] == [Code.WRITE_UNAPPROVED]


LATE_READINESS: dict[str, tuple[dict[str, Any], dict[str, Any], Code]] = {
    "cancelled as it became ready": ({}, {"ready_after": 0, "cancel": "ready"}, Code.CANCELLED),
    "ready only at the deadline": ({"max_duration_minutes": 1}, {"ready_after": 60}, Code.DEADLINE_REACHED),
}


@pytest.mark.parametrize(("plan", "cloud", "code"), LATE_READINESS.values(), ids=LATE_READINESS.keys())
def test_readiness_never_starts_the_check_once_cancelled_or_out_of_time(
    bench: Bench, plan: dict[str, Any], cloud: dict[str, Any], code: Code
) -> None:
    ref = bench.approve(**plan).ref
    for key, value in cloud.items():
        _cancel_on(bench, ref, value) if key == "cancel" else setattr(bench.cloud, key, value)
    bench.run()
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.DELETED, code.value)
    assert "check" not in bench.cloud.calls


def test_a_hanging_check_never_holds_shutdown_past_the_deadline(bench: Bench) -> None:
    bench.approve(max_duration_minutes=1)
    bench.cloud.ready_after, bench.cloud.check_seconds = 0, 3600
    seen: dict[str, datetime] = {}
    for name in ("create", "delete"):
        bench.cloud.on[name] = lambda name=name: seen.setdefault(name, bench.clock.now())
    bench.run()
    assert seen["delete"] - seen["create"] <= timedelta(minutes=1)
    assert not bench.cloud.live


def test_a_stalled_worker_call_never_holds_shutdown_past_the_check_deadline(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    # Real time: the worker's result call itself blocks, and the controller must not wait on it.
    bench.clock = bench.cloud.clock = controller.SystemClock()
    bench.approve(expires_at=datetime.now(UTC) + timedelta(days=1))
    monkeypatch.setattr(controller, "CHECK_MAX", timedelta(seconds=0.25))
    monkeypatch.setattr(controller, "POLL_SECONDS", 0.05)
    bench.cloud.ready_after = bench.cloud.arm_seconds = 0
    seen: dict[str, float] = {}
    bench.cloud.on["check"] = lambda: seen.setdefault("check", time.monotonic())
    bench.cloud.on["result"] = lambda: time.sleep(2)
    bench.cloud.on["delete"] = lambda: seen.setdefault("delete", time.monotonic())
    bench.run()
    assert seen["delete"] - seen["check"] < 1.5
    assert not bench.cloud.live


@pytest.mark.parametrize("stalled", ["create", "list"])
def test_a_stalled_provider_call_never_holds_the_controller_past_its_deadline(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, stalled: str
) -> None:
    # Real time: the provider's call itself blocks. It is abandoned at its deadline, never repeated.
    bench.clock = bench.cloud.clock = controller.SystemClock()
    ref = bench.approve(expires_at=datetime.now(UTC) + timedelta(days=1)).ref
    monkeypatch.setattr(controller, "READINESS_MAX", timedelta(seconds=1))
    monkeypatch.setattr(controller, "CLEANUP_MAX", timedelta(seconds=0.5))
    monkeypatch.setattr(controller, "POLL_SECONDS", 0.05)
    bench.cloud.ready_after = bench.cloud.arm_seconds = bench.cloud.check_seconds = 0
    bench.cloud.on[stalled] = lambda: time.sleep(6)
    began = time.monotonic()
    bench.run()
    assert time.monotonic() - began < 4
    trial = bench.journal.get(ref)
    assert trial.phase == Phase.UNRESOLVED and bench.cloud.armed  # nothing proves it clean
    assert bench.cloud.calls.count("create") == 1


def test_a_stalled_guard_never_holds_cleanup_past_its_deadline(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    # Real time: the guard's disarm blocks after the server is confirmed gone.
    bench.clock = bench.cloud.clock = controller.SystemClock()
    ref = bench.approve(expires_at=datetime.now(UTC) + timedelta(days=1)).ref
    monkeypatch.setattr(controller, "CLEANUP_MAX", timedelta(seconds=0.5))
    monkeypatch.setattr(controller, "POLL_SECONDS", 0.05)
    bench.cloud.ready_after = bench.cloud.arm_seconds = bench.cloud.check_seconds = 0
    seen: dict[str, float] = {}
    bench.cloud.on["delete"] = lambda: seen.setdefault("delete", time.monotonic())
    bench.cloud.on["disarm"] = lambda: time.sleep(6)
    report = bench.run()
    assert time.monotonic() - seen["delete"] < 3
    assert bench.journal.get(ref).phase == Phase.DELETED and report.summary is not None


@pytest.mark.parametrize(("phase", "call"), [(Phase.SUBMITTING, "create"), (Phase.READY, "check")])
def test_a_slow_cancellation_read_never_lets_a_call_go_out_past_its_deadline(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, phase: Phase, call: str
) -> None:
    ref = bench.approve(max_duration_minutes=1).ref
    bench.cloud.ready_after = 0
    get = bench.journal.get

    def slow(ref: str) -> Any:  # the read right before the call takes longer than the time left
        trial = get(ref)
        if trial.phase == phase:
            bench.clock.sleep(75)
        return trial

    monkeypatch.setattr(bench.journal, "get", slow)
    bench.run(journal=bench.journal)
    assert call not in bench.cloud.calls and not bench.cloud.live
    assert bench.journal.get(ref).reason == Code.DEADLINE_REACHED.value


def test_an_unreadable_operation_record_still_cleans_up_by_inventory_and_releases_nothing(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.cloud.on["operation"] = lambda: (_ for _ in ()).throw(TimeoutError())
    report = bench.run()
    # The create's reply named the server: it is deleted. Nothing says the create ended, so the
    # attempt stays owned and guarded.
    trial = bench.journal.get(ref)
    assert not bench.cloud.live and trial.gone == ("server-1",)
    assert trial.phase == Phase.UNRESOLVED and bench.cloud.armed
    assert report.summary is not None and report.summary.outcome == Outcome.CLEANUP_PENDING
    del bench.cloud.on["operation"]  # the record is readable again, and says the create succeeded
    assert bench.reconcile(ref).phase == Phase.DELETED and not bench.cloud.armed


def test_a_reply_naming_another_scope_or_attempt_is_never_used(bench: Bench) -> None:
    ref = bench.approve().ref
    create = bench.cloud.create

    def misdirected(request: controller.CreateRequest) -> controller.Resource:
        return dataclasses.replace(create(request), scope="another-project", attempt="attempt-0002")

    bench.cloud.create = misdirected
    bench.run()
    assert not {"ready", "check"} & set(bench.cloud.calls)
    trial = bench.journal.get(ref)
    # The original attempt is reconciled by its own identity, and its server deleted in its scope.
    assert (trial.phase, trial.reason, trial.resource) == (Phase.DELETED, Code.CREATE_UNCERTAIN.value, None)
    assert not bench.cloud.live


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


@pytest.mark.parametrize("delete", ["times out", "returns"])
def test_a_delete_the_provider_has_not_confirmed_never_reads_as_clean(bench: Bench, delete: str) -> None:
    ref = bench.approve().ref
    bench.cloud.delete_sticks = True
    if delete == "times out":
        bench.cloud.on["delete"] = lambda: (_ for _ in ()).throw(TimeoutError())
    listing, stale = bench.cloud.list_owned, [()]

    def lagging(attempt: str) -> Any:  # one empty listing right after the first delete
        return stale.pop() if bench.cloud.calls.count("delete") == 1 and stale else listing(attempt)

    bench.cloud.list_owned = lagging
    report = bench.run()
    trial = bench.journal.get(ref)
    assert bench.cloud.live and trial.outstanding and trial.phase == Phase.UNRESOLVED
    assert trial.deleting and not trial.gone  # the intent, never taken for the confirmation
    assert report.summary is not None and report.summary.outcome == Outcome.CLEANUP_PENDING
    assert bench.cloud.armed  # the provider-side guard stays until the deletion is confirmed
    with pytest.raises(controller.JournalError):
        bench.journal.resolve(ref, bench.clock.now())  # nor may the operator's word release it


def _reused_identity(bench: Bench, scope: str | None) -> list[controller.Resource]:
    """During the check, the server's identity comes to name another attempt's resource, in the
    plan's scope or, with `scope`, in the project the provider now reports."""
    foreign: list[controller.Resource] = []

    def switch() -> None:
        ident = next(iter(bench.cloud.live))
        if scope is not None:
            bench.cloud.scope = scope
        foreign.append(controller.Resource(ident, bench.cloud.scope, "other-attempt"))
        bench.cloud.live = {ident: foreign[0]}
        bench.cloud.operations.clear()

    bench.cloud.on["check"] = switch
    return foreign


@pytest.mark.parametrize("scope", [None, "other-project"], ids=["same scope", "changed project"])
def test_cleanup_never_deletes_a_resource_that_is_no_longer_the_attempts(bench: Bench, scope: str | None) -> None:
    ref = bench.approve().ref
    foreign = _reused_identity(bench, scope)
    bench.run()
    assert foreign and list(bench.cloud.live.values()) == foreign and "delete" not in bench.cloud.calls
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.UNRESOLVED, Code.CLEANUP_BLOCKED.value)


def test_a_delete_never_removes_what_its_identity_came_to_name_after_the_lookup(bench: Bench) -> None:
    ref = bench.approve().ref
    cloud = bench.cloud
    replaced: list[controller.Resource] = []

    def reuse() -> None:  # between the lookup that found the attempt's server and the delete taking effect
        ident = next(iter(cloud.live))
        replaced.append(controller.Resource(ident, cloud.scope, "other-attempt"))
        cloud.live[ident] = replaced[-1]

    cloud.on["delete"] = reuse
    bench.run()
    assert len(replaced) == 1 and list(cloud.live.values()) == replaced  # the other attempt's is kept
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.UNRESOLVED, Code.CLEANUP_BLOCKED.value) and cloud.armed


def test_a_resource_that_does_not_go_stays_unresolved_after_the_cleanup_deadline(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = bench.approve().ref
    bench.cloud.delete_sticks = True
    monkeypatch.setattr(controller, "POLL_SECONDS", 420)  # a poll interval that does not divide the cleanup window
    report = bench.run()
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.reason) == (Phase.UNRESOLVED, Code.CLEANUP_UNRESOLVED.value)
    assert report.summary is not None and report.summary.outcome == Outcome.CLEANUP_PENDING
    cleanup = report.summary.stages[-1]
    assert cleanup.end_s - cleanup.start_s == controller.CLEANUP_MAX.total_seconds()  # no poll sleeps past it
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
    # As written, not as binary fractions: $0.30 of charges fits a $0.30 room exactly.
    tenths, _ = plans.parse_table({**bench.plan, "charges": {"storage": 0.1, "network": 0.2, "helper": 0.0, "other": 0.0}, "spend_ceiling_usd": 3.3})
    assert tenths is not None and not plans.exceeds(tenths, 3.3) and plans.exceeds(tenths, 3.299999)
