"""One trial, driven to completion without a person (docs/design/external-coursework-gpus.md,
sections 3.1-3.3 and 5; docs/runbooks/provider-trials.md, "Run one trial").

**The provider interface.** A provider's trial module (`upcloud_trial`, `nebius_trial`) exposes
`hooks(plan) -> Hooks`: typed hooks bound to the plan's scope and credentials. On a helper (the
reconciler, the relay) the module is also given that site's configuration: `hooks(plan, site=...)`.

- `SiteProbe.probe`: reads the scope's identity and isolation, what it already holds, the
  shape, its price and billing increment, and the charge categories it bills. A read. A probe
  that raises `Refused` refuses the run with that diagnostic, before the guard is armed.
- `ExpiryGuard.arm` and `disarm`: the provider-side cleanup that deletes the attempt's resources
  at its expiry, without this host. `arm` returns an `ExpiryProof` bound to the attempt and its
  generation. Each call of the probe or the guard is awaited for `GUARD_MAX` at most: a site that
  does not answer is not verified, a guard that does not is no proof, and a disarm that does not
  is left, since an armed guard with nothing to delete is harmless.
- `Launcher.create`: the one create. The module declares `create_retries = 0`: no implicit retry,
  in an SDK or elsewhere. A `Rejected` is the provider's conclusive refusal. Any other exception,
  or no reply by the create's deadline, is a lost reply: the call is abandoned, never repeated.
  `Unsent`, raised by the module before it sends anything (a gate of its own that no longer holds
  at the moment of sending), withdraws the marker: the attempt is cancelled before dispatch.
- `WorkerChannel.ready`, `check` and `result`: readiness; starting the one synthetic check, which
  returns at once; and its result, `None` while it runs. The controller polls them on its own
  clock, and each call is bounded by the stage's deadline: a call that has not returned by then is
  abandoned to a daemon thread, so a worker that hangs never holds shutdown past a deadline.
- `Cleaner.operation`, `list_owned`, `lookup` and `delete`: the original create's record (a
  `CreateRecord`: its status and, once the provider knows it, the identifier of what it made), the
  resources labelled with the attempt's identity, one resource as the provider describes it now
  (`None` when the provider conclusively has no such resource), and its deletion. They are bound to
  the plan's scope and use the cleanup credential alone, so they work after launch authority
  expires. `operation` answers `unknown` when the provider has no readable record: that proves
  nothing, and never replaces a record that said the create was pending. A `Resource.ident` is the provider's immutable identifier, never a name that can be
  given again. `delete` is conditional at the provider, at the point of deletion: it removes the
  resource only while that identifier still names, in the plan's scope, a resource of this attempt
  (a delete by immutable identifier, or one with a precondition on its label), and otherwise
  removes nothing and raises `NotOwned`. An earlier lookup does not establish that. A
  `ScopeChanged`, an `AccessExpired` or a `NotOwned` stops cleanup, which never goes to another
  scope and never deletes what is not the attempt's. An operation record that cannot be read is an
  unknown outcome: the inventory is still listed and what it shows is still deleted, but the
  attempt is not released until the record says how the create ended. Each call is bounded by the
  cleanup deadline, like the worker's.

The module also declares `writes`, the write operations it performs. It must declare, and the plan
must approve, at least `plan.REQUIRED_WRITES`, and the plan must approve each it declares.

**The sequence** (`run`): consume the one pending approval (journal), preflight, arm cleanup,
re-check at dispatch, persist the submission marker, re-check once more (a suspension while the
marker was written may have outlived the plan or the guard), one create, the reply's resource
checked against the plan's scope and the attempt, readiness, the synthetic check, result
collection, shutdown and inventory reconciliation, then the private evidence and the summary
(`results`). The create is sent only while its own deadline is still ahead, and its reply is
awaited until that deadline and no longer. The thread that sends it reads the clock again as its
last act before the call: a host suspended before that thread ran sends nothing once the plan,
the guard or the create's deadline is past, and a thread that had not reached the call by the
deadline never makes it. In both cases nothing was sent and the marker is withdrawn. The request
carries the deadline for the module to refuse a send that it would itself delay past it. The
synthetic check is sent the same way (`_dispatch`): its thread reads the cancellation and then the
clock as its last acts, and sends nothing once cancelled, past the check's deadline or abandoned. Every wait and every provider call has a deadline. A
stage gets at most its own bound (`READINESS_MAX`, `CHECK_MAX`, `CLEANUP_MAX`), and none before
cleanup goes past the run's deadline: the earliest of the maximum duration, the absolute expiry
less the cleanup window, and the moment the next billing increment would take the spend past the
ceiling with the cleanup allowance reserved. Before the create and, once readiness is journaled,
before the check, the cancellation is read first and the clock after it: however long that read
took, the deadlines are checked on the time at which the call is sent. That ceiling limits
admission and starts shutdown early, but it is no hard billing cap: a provider outage can still
incur charges. A trial whose evidence cannot be written has no summary and does not pass.

**Preflight** refuses, before anything is created: an expired plan, or one that does not leave room
for its maximum duration and cleanup; a changed plan (another digest than the approval's, or a
site that reports another shape, price or increment); an unapproved write or an implicit retry;
an unsafe scope (another scope or site, not isolated, or holding resources this attempt does not
own); stale guard evidence (another attempt or generation, issued too long ago or ahead of the
clock, beyond the plan's expiry, or, at the moment of dispatch, already expired or due to lapse
before the run's deadline, whatever delay followed the arming); an uncertain cost (a category
the plan does not bound); and an estimate past the plan's ceiling or `config.py`'s caps. A
refusal leaves the attempt cancelled before dispatch, and only the journal and the guard are
touched.

**Cleanup** (`settle`, also `reconcile`) works in passes. A pass reads the original create's
record, then the attempt's inventory, and records each answer in the journal (`journal.observe`)
before the provider is asked anything else: a create the provider showed pending and an identity
it showed once are never forgotten, whatever fails afterwards. A listing that also shows what is
not the plan's scope's and the attempt's blocks the pass, and nothing is deleted on it, but what
it showed of the attempt is recorded first.
It then looks up by identity every resource known from the journal (the create's reply, each one
ever listed or found) and not confirmed gone. A resource that is not the plan's scope's and the
attempt's is never deleted: cleanup stops, blocked. What is still there is deleted, each delete
recorded before it is sent, and the delete itself is bound to that ownership (`Cleaner.delete`). A
lookup that does not answer leaves its resource unconfirmed and the others are still handled. The
journal alone decides what an absence proves and when the attempt is released
(`journal.conclude`): an absence is a deletion only for what the provider showed before, and the
release needs the create settled (ended by its own record, which a reply that names a resource
does not replace, and what it made named by its reply or its record and shown by the provider),
every known resource confirmed gone, and a listing taken after all of it that shows nothing. Until then, and at its deadline, the attempt stays outstanding:
cleanup pending or unresolved, with the cleaner's last answers recorded for the operator's
resolution, and the guard armed. Nothing in cleanup waits past its deadline: not a call of the
cleaner, not the sleep between two passes, and not the disarming of the guard after a release.

`FakeClock` and `FakeCloud` at the end stand in for time and a provider in tests and rehearsals.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from . import config
from . import plan as plans
from .journal import CLEAN, Journal, JournalError, OperationStatus, Phase, Trial
from .results import (
    Code,
    Diagnostic,
    Field,
    Outcome,
    PrivateEvidence,
    Provider,
    Stage,
    StageRecord,
    Summary,
    render,
    summarize,
    write_evidence,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import ModuleType

TRIALS = {Provider.UPCLOUD: "upcloud_trial", Provider.NEBIUS: "nebius_trial"}
GENERATION = 1
POLL_SECONDS = 15
READINESS_MAX = timedelta(minutes=20)
CHECK_MAX = timedelta(minutes=15)
CLEANUP_MAX = timedelta(minutes=15)
GUARD_MAX = timedelta(minutes=1)  # one call of the site probe or of the guard
PROOF_MAX_AGE = timedelta(minutes=2)
CLOCK_SKEW = timedelta(seconds=30)
INSTANCE_CHARGE = "instance"


# The provider interface.


class Rejected(Exception):
    """The provider refused the create conclusively, without allocating anything."""


class ScopeChanged(Exception):
    """The scope is no longer the plan's: cleanup must not go anywhere else."""


class AccessExpired(Exception):
    """The credential this hook uses no longer works."""


class NotOwned(Exception):
    """At the point of deletion, the identifier no longer names a resource of the attempt in the
    plan's scope: nothing was deleted."""


BLOCKED = (ScopeChanged, AccessExpired, NotOwned)  # cleanup stops: it never acts on anything else


@dataclasses.dataclass(frozen=True)
class SiteReport:
    scope: str
    site: str
    shape: str
    unit_price_usd_per_hour: float
    billing_increment_seconds: int
    isolated: bool
    foreign_resources: int  # resources in the scope that carry no label of this attempt
    charge_categories: frozenset[str]


@dataclasses.dataclass(frozen=True)
class ExpiryProof:
    attempt: str
    generation: int
    sequence: int
    issued_at: datetime
    expires_at: datetime


@dataclasses.dataclass(frozen=True)
class CreateRequest:
    attempt: str
    generation: int
    scope: str
    site: str
    shape: str
    image_digest: str
    model_revision: str
    deadline: datetime


@dataclasses.dataclass(frozen=True)
class Resource:
    ident: str  # the provider's immutable identifier
    scope: str
    attempt: str


@dataclasses.dataclass(frozen=True)
class CheckResult:
    passed: bool
    detail: str = ""  # what the worker said: private


class SiteProbe(Protocol):
    def probe(self) -> SiteReport: ...


class ExpiryGuard(Protocol):
    def arm(self, attempt: str, generation: int, expires_at: datetime) -> ExpiryProof: ...
    def disarm(self, attempt: str) -> None: ...


class Launcher(Protocol):
    def create(self, request: CreateRequest) -> Resource: ...


class WorkerChannel(Protocol):
    def ready(self, resource: Resource) -> bool: ...
    def check(self, resource: Resource, deadline: datetime) -> None: ...
    def result(self, resource: Resource) -> CheckResult | None: ...


@dataclasses.dataclass(frozen=True)
class CreateRecord:
    """The provider's record of the original create, found by the attempt's identity."""

    status: OperationStatus
    resource: str | None = None  # the immutable identifier of what the create made, when the record names it


class Cleaner(Protocol):
    def operation(self, attempt: str) -> CreateRecord: ...
    def list_owned(self, attempt: str) -> tuple[Resource, ...]: ...
    def lookup(self, ident: str) -> Resource | None: ...
    def delete(self, resource: Resource) -> None: ...


@dataclasses.dataclass(frozen=True)
class Hooks:
    probe: SiteProbe
    guard: ExpiryGuard
    launcher: Launcher
    channel: WorkerChannel
    cleaner: Cleaner
    writes: frozenset[str]
    create_retries: int


_METHODS = {
    "probe": ("probe",),
    "guard": ("arm", "disarm"),
    "launcher": ("create",),
    "channel": ("ready", "check", "result"),
    "cleaner": ("operation", "list_owned", "lookup", "delete"),
}


class Clock(Protocol):
    def now(self) -> datetime: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class Unsent(Exception):
    """The create was not called: out of time on the thread that was about to send it."""

    def __init__(self, found: list[Diagnostic]) -> None:
        super().__init__(found[0].code.value)
        self.found = found


class Refused(Exception):
    def __init__(self, code: Code, field: Field | None = None) -> None:
        super().__init__(code.value)
        self.diagnostic = Diagnostic(code, field)


@dataclasses.dataclass(frozen=True)
class Report:
    trial: Trial | None
    summary: Summary | None = None
    diagnostics: tuple[Diagnostic, ...] = ()


def bounded(call: Callable[[], object], seconds: float) -> tuple[bool, object]:
    """Call `call` for at most `seconds` of real time: `(True, answer)`, or `(False, None)` when it
    has not returned by then, in which case it is left to finish, or not, in a daemon thread.
    What it raises is raised here."""
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["answer"] = call()
        except BaseException as error:  # noqa: BLE001 - handed to the caller, whatever it is
            box["error"] = error

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(max(seconds, 0.0))
    if worker.is_alive():
        return False, None
    error = box.get("error")
    if isinstance(error, BaseException):
        raise error
    return True, box.get("answer")


# The trial modules: a fixed table, imported only when needed.


def load_module(provider: Provider, importer: Callable[[str], ModuleType]) -> ModuleType:
    try:
        module = importer(f"{__package__ or 'provider_trials'}.{TRIALS[provider]}")
    except ImportError:
        raise Refused(Code.TRIAL_UNAVAILABLE, Field.TRIAL) from None
    if not callable(getattr(module, "hooks", None)):
        raise Refused(Code.TRIAL_UNAVAILABLE, Field.TRIAL)
    return module


def make_hooks(module: ModuleType, plan: plans.Plan, site: dict[str, object] | None = None) -> Hooks:
    """The module's hooks for the plan (and, on a helper, its site's configuration); a module
    without every hook, the guard included, fails closed."""
    try:
        hooks = module.hooks(plan) if site is None else module.hooks(plan, site=site)
    except Exception:  # noqa: BLE001 - a module that cannot build its hooks has none
        raise Refused(Code.TRIAL_UNAVAILABLE, Field.TRIAL) from None
    complete = isinstance(hooks, Hooks) and all(
        callable(getattr(getattr(hooks, part, None), method, None)) for part, names in _METHODS.items() for method in names
    )
    if not complete:
        raise Refused(Code.TRIAL_UNAVAILABLE, Field.GUARD)
    return hooks


def frozen_plan(trial: Trial) -> plans.Plan:
    """The plan an approval froze, refused if it no longer has the approved digest."""
    try:
        canonical = json.loads(trial.plan)
    except ValueError:
        raise Refused(Code.PLAN_CHANGED, Field.PLAN) from None
    plan, _ = plans.parse_table(canonical)
    if plan is None or plan.digest != trial.digest or plans.digest(canonical) != trial.digest:
        raise Refused(Code.PLAN_CHANGED, Field.PLAN)
    return plan


# Preflight.


def static_checks(plan: plans.Plan, now: datetime) -> list[Diagnostic]:
    """What needs no provider: the plan's time, and its worst case against its bounds."""
    found = []
    if now >= plan.expires_at or now + timedelta(minutes=plan.max_duration_minutes) + CLEANUP_MAX > plan.expires_at:
        found.append(Diagnostic(Code.PLAN_EXPIRED, Field.PLAN))
    # Exact: the worst case as written, never rounded down to fit, and at least one increment paid for.
    over = plans.exceeds(plan, plan.spend_ceiling_usd) or plans.exceeds(plan, config.TOTAL_MAX_USD)
    if over or plans.billable_seconds(plan) == 0 or plan.unit_price_usd_per_hour > config.HOURLY_MAX_USD:
        found.append(Diagnostic(Code.ESTIMATE_EXCEEDED, Field.PLAN))
    if plan.max_duration_minutes > config.DEADLINE_MAX_MINUTES:
        found.append(Diagnostic(Code.ESTIMATE_EXCEEDED, Field.PLAN))
    return sorted(set(found))


def site_checks(plan: plans.Plan, report: SiteReport) -> list[Diagnostic]:
    found = []
    if report.scope != plan.scope or report.site != plan.site or not report.isolated or report.foreign_resources:
        found.append(Diagnostic(Code.SCOPE_UNSAFE, Field.SCOPE))
    reported = (report.shape, report.unit_price_usd_per_hour, report.billing_increment_seconds)
    if reported != (plan.shape, plan.unit_price_usd_per_hour, plan.billing_increment_seconds):
        found.append(Diagnostic(Code.PLAN_CHANGED, Field.PLAN))
    if not report.charge_categories <= {INSTANCE_CHARGE, *plan.charges}:
        found.append(Diagnostic(Code.COST_UNCERTAIN, Field.PLAN))
    return found


def proof_checks(plan: plans.Plan, proof: ExpiryProof, now: datetime, run_deadline: datetime) -> list[Diagnostic]:
    """The guard's evidence as it stands at dispatch, `now`, whatever delay came after arming: bound
    to this attempt, recently issued, and still valid, from now until the run's deadline at least,
    so that what the create makes is guarded for as long as it may run."""
    bound = (proof.attempt, proof.generation) == (plan.attempt, GENERATION)
    fresh = now - PROOF_MAX_AGE <= proof.issued_at <= now + CLOCK_SKEW
    valid = now < proof.expires_at and run_deadline <= proof.expires_at <= plan.expires_at
    return [] if bound and fresh and valid else [Diagnostic(Code.GUARD_STALE, Field.GUARD)]


def preflight(plan: plans.Plan, hooks: Hooks, now: datetime) -> list[Diagnostic]:
    found = static_checks(plan, now)
    if hooks.create_retries != 0 or not plans.REQUIRED_WRITES <= hooks.writes <= plan.approved_writes:
        found.append(Diagnostic(Code.WRITE_UNAPPROVED, Field.TRIAL))
    if found:
        return sorted(set(found))
    try:
        answered, report = bounded(hooks.probe.probe, GUARD_MAX.total_seconds())
    except Refused as refusal:  # the probe's own reason, from its fixed vocabulary
        return [refusal.diagnostic]
    except Exception:  # noqa: BLE001 - whatever it was, the site is not verified
        answered, report = False, None
    if not answered or not isinstance(report, SiteReport):
        return [Diagnostic(Code.SITE_UNVERIFIED, Field.SITE)]
    return sorted(set(site_checks(plan, report)))


# The run.


class _Driver:
    def __init__(self, journal: Journal, trial: Trial, plan: plans.Plan, hooks: Hooks, clock: Clock) -> None:
        self.journal, self.trial, self.plan, self.hooks, self.clock = journal, trial, plan, hooks, clock
        self.stages: list[StageRecord] = []
        self.started = clock.now()
        self.cleanup_started = self.started
        self.check_detail = ""

    def _record(self, stage: Stage, outcome: Outcome, started: datetime, detail: str = "") -> None:
        self.stages.append(StageRecord(stage, outcome, started, self.clock.now(), 1, child_output=detail))

    def _advance(self, phase: Phase | None, **fields: str | None) -> None:
        self.trial = self.journal.advance(self.trial.ref, phase, self.clock.now(), **fields)

    def _cancelled(self) -> bool:
        return self.journal.get(self.trial.ref).cancel_requested

    def _refuse(self, found: list[Diagnostic], armed: bool) -> Report:
        """Before dispatch: release the attempt, and disarm what was armed. Nothing else is touched."""
        if armed:
            _disarm(self.hooks, self.plan)
        reason = found[0].code.value if found else Code.CANCELLED.value
        self._advance(Phase.CANCELLED_BEFORE_DISPATCH, reason=reason)
        return Report(self.trial, None, tuple(found) or (Diagnostic(Code.CANCELLED, Field.TRIAL),))

    def run(self, state: Path) -> Report:
        found = preflight(self.plan, self.hooks, self.started)
        if found or self._cancelled():
            return self._refuse(found, armed=False)
        self._record(Stage.PREFLIGHT, Outcome.PASSED, self.started)
        guard_until = min(self.clock.now() + timedelta(minutes=self.plan.max_duration_minutes) + CLEANUP_MAX, self.plan.expires_at)
        try:
            _, proof = bounded(lambda: self.hooks.guard.arm(self.plan.attempt, GENERATION, guard_until), GUARD_MAX.total_seconds())
        except Exception:  # noqa: BLE001 - no proof is stale evidence
            proof = None
        if not isinstance(proof, ExpiryProof):  # none in time either: it may still be armed, so it is disarmed
            return self._refuse([Diagnostic(Code.GUARD_STALE, Field.GUARD)], armed=True)
        self._advance(None, guard=json.dumps(dataclasses.asdict(proof), default=str))
        # Immediately before the one create: cancellation, then the time and the guard as they stand
        # at the moment of dispatch itself.
        if self._cancelled():
            return self._refuse([], armed=True)
        dispatched = self.clock.now()
        found = static_checks(self.plan, dispatched) + proof_checks(self.plan, proof, dispatched, self._run_deadline(dispatched))
        if found:
            return self._refuse(found, armed=True)
        self._advance(Phase.SUBMITTING, dispatched_at=dispatched.isoformat())
        # Once more after the marker: writing it may have been suspended past the plan, the guard,
        # or the create's own deadline. The cancellation is read first, and the clock after it:
        # nothing that can wait stands between this time check and the create.
        cancelled = self._cancelled()
        now = self.clock.now()
        found = self._out_of_time(proof, dispatched, now)
        if found or cancelled:
            return self._unsend(found)
        try:
            resource = self._create(proof, dispatched, now)
        except Unsent as unsent:
            return self._unsend(unsent.found)
        if resource is not None:
            self._serve(resource, dispatched)
        self.cleanup_started = self.clock.now()
        settle(self.journal, self.trial.ref, self.plan, self.hooks, self.clock)
        return self._finish(state)

    def _out_of_time(self, proof: ExpiryProof, dispatched: datetime, now: datetime) -> list[Diagnostic]:
        """Why the create may no longer be sent at `now`, the plan's reason first: the plan or the
        guard no longer covers it, or its own deadline has come."""
        found = static_checks(self.plan, now) + proof_checks(self.plan, proof, now, self._run_deadline(dispatched))
        if now >= self._create_deadline(dispatched):
            found.append(Diagnostic(Code.DEADLINE_REACHED, Field.PLAN))
        return found

    def _unsend(self, found: list[Diagnostic]) -> Report:
        """After the marker and before the create was called: nothing was sent, and this process
        alone knows it. Disarm, and withdraw the marker."""
        _disarm(self.hooks, self.plan)
        reason = found[0].code if found else Code.CANCELLED
        self.trial = self.journal.revoke_marker(self.trial.ref, self.clock.now(), reason.value)
        return Report(self.trial, None, tuple(sorted(set(found))) or (Diagnostic(Code.CANCELLED, Field.TRIAL),))

    def _create(self, proof: ExpiryProof, dispatched: datetime, now: datetime) -> Resource | None:
        """The one create. The caller checked `now` against its deadline; the thread that sends it
        reads the clock again as its last act before the call, so a host suspended before that
        thread ran sends nothing once out of time (`Unsent`). Its reply is awaited until the
        create's deadline: without one by then, the call is abandoned and the reply is lost,
        unless the thread had not reached the call, in which case it never will."""
        p = self.plan
        deadline = self._create_deadline(dispatched)
        request = CreateRequest(p.attempt, GENERATION, p.scope, p.site, p.shape, p.image_digest, p.model_revision, deadline)
        try:
            replied, resource = self._dispatch(
                lambda: self.hooks.launcher.create(request),
                lambda: self._out_of_time(proof, dispatched, self.clock.now()),
                (deadline - now).total_seconds(),
            )
            if not replied:
                raise TimeoutError
        except Unsent:
            raise
        except Rejected:
            self._record(Stage.CREATE, Outcome.DENIED, dispatched)
            self._advance(Phase.CLEANUP_PENDING, reason=Code.CREATE_REJECTED.value)
            return None
        except Exception:  # noqa: BLE001 - a lost reply: the attempt stays owned until reconciled
            self._record(Stage.CREATE, Outcome.UNKNOWN, dispatched)
            self._advance(Phase.CLEANUP_PENDING, reason=Code.CREATE_UNCERTAIN.value)
            return None
        if not isinstance(resource, Resource) or (resource.scope, resource.attempt) != (p.scope, p.attempt) or not isinstance(resource.ident, str):
            # Not the plan's scope or not this attempt: never used, never deleted. The original attempt
            # is reconciled by its own identity instead.
            self._record(Stage.CREATE, Outcome.UNKNOWN, dispatched)
            self._advance(Phase.CLEANUP_PENDING, reason=Code.CREATE_UNCERTAIN.value)
            return None
        self._record(Stage.CREATE, Outcome.PASSED, dispatched)
        self._advance(Phase.CREATED, resource=resource.ident)
        return resource

    def _dispatch(self, call: Callable[[], object], late: Callable[[], list[Diagnostic]], seconds: float) -> tuple[bool, object]:
        """Send `call` at most once and await it for `seconds`, as `bounded` does. The thread that
        sends it asks `late()` as its last act before the call (`late` reads the clock last): once
        that finds a reason, nothing is sent. A thread that had not reached the call when the wait
        ended never makes it either. In both cases `Unsent` is raised, there or here."""
        gate = threading.Lock()  # held to decide, once, whether the call goes out
        sent = abandoned = False

        def send() -> object:
            nonlocal sent
            found = late()
            with gate:
                if abandoned or found:
                    raise Unsent(found or [Diagnostic(Code.DEADLINE_REACHED, Field.PLAN)])
                sent = True
            return call()

        replied, answer = bounded(send, seconds)
        if not replied:
            with gate:
                abandoned = not sent
            if abandoned:
                raise Unsent([Diagnostic(Code.DEADLINE_REACHED, Field.PLAN)])
        return replied, answer

    def _create_deadline(self, dispatched: datetime) -> datetime:
        return min(dispatched + READINESS_MAX, self._run_deadline(dispatched))

    def _run_deadline(self, dispatched: datetime) -> datetime:
        return min(
            dispatched + timedelta(minutes=self.plan.max_duration_minutes),
            self.plan.expires_at - CLEANUP_MAX,
            dispatched + timedelta(seconds=plans.billable_seconds(self.plan)),
        )

    def _stop(self, stage: Stage, started: datetime, code: Code, outcome: Outcome, detail: str = "") -> None:
        self._record(stage, outcome, started, detail)
        self._advance(Phase.CLEANUP_PENDING, reason=code.value)

    def _wait(self, poll: Callable[[], object], deadline: datetime) -> object | None:
        """Poll until `poll` answers (not None, not False), cancellation, or `deadline`; never sleep
        past the deadline, and never wait on one call past it either. An answer that raises is no
        answer yet."""
        while True:
            remaining = (deadline - self.clock.now()).total_seconds()
            if remaining <= 0 or self._cancelled():
                return None
            try:
                _, answer = bounded(poll, remaining)
            except Exception:  # noqa: BLE001 - not there yet, as far as anyone can tell
                answer = None
            if answer is not None and answer is not False:
                return answer
            if self._cancelled() or self.clock.now() >= deadline:
                return None
            self.clock.sleep(min(POLL_SECONDS, (deadline - self.clock.now()).total_seconds()))

    def _serve(self, resource: Resource, dispatched: datetime) -> None:
        run_deadline = self._run_deadline(dispatched)
        ready_deadline = min(dispatched + READINESS_MAX, run_deadline)
        started = self.clock.now()
        ready = self._wait(lambda: self.hooks.channel.ready(resource), ready_deadline)
        # Ready or not, cancellation and time are checked before the workload starts.
        if self._cancelled():
            return self._stop(Stage.BOOT, started, Code.CANCELLED, Outcome.CANCELLED)
        now = self.clock.now()
        if not ready or now >= ready_deadline:
            code = Code.DEADLINE_REACHED if now >= run_deadline or ready_deadline >= run_deadline else Code.READINESS_TIMEOUT
            return self._stop(Stage.BOOT, started, code, Outcome.FAILED)
        self._record(Stage.BOOT, Outcome.PASSED, started)
        self._advance(Phase.READY)
        # Writing READY may have waited, and so may reading the cancellation: that read first, then
        # the clock, right before the workload.
        cancelled = self._cancelled()
        started = self.clock.now()
        if cancelled:
            return self._stop(Stage.ENGINE, started, Code.CANCELLED, Outcome.CANCELLED)
        check_deadline = min(started + CHECK_MAX, run_deadline)
        if started >= check_deadline:
            return self._stop(Stage.ENGINE, started, Code.DEADLINE_REACHED, Outcome.FAILED)

        def late() -> list[Diagnostic]:
            """On the thread that sends the check, however late it runs: the cancellation, then the clock."""
            if self._cancelled():
                return [Diagnostic(Code.CANCELLED, Field.TRIAL)]
            return [Diagnostic(Code.DEADLINE_REACHED, Field.PLAN)] if self.clock.now() >= check_deadline else []

        try:
            start = functools.partial(self.hooks.channel.check, resource, check_deadline)
            began, _ = self._dispatch(start, late, (check_deadline - started).total_seconds())
        except Unsent as unsent:  # nothing was sent: the workload never started
            code = unsent.found[0].code
            return self._stop(Stage.ENGINE, started, code, Outcome.CANCELLED if code == Code.CANCELLED else Outcome.FAILED)
        except Exception:  # noqa: BLE001 - a check that did not start did not pass
            return self._stop(Stage.ENGINE, started, Code.CHECK_FAILED, Outcome.FAILED)
        if not began:
            return self._stop(Stage.ENGINE, started, Code.DEADLINE_REACHED, Outcome.FAILED)
        answer = self._wait(lambda: self.hooks.channel.result(resource), check_deadline)
        result = answer if isinstance(answer, CheckResult) else None
        self.check_detail = result.detail if result else ""
        if self._cancelled():
            return self._stop(Stage.ENGINE, started, Code.CANCELLED, Outcome.CANCELLED, self.check_detail)
        if result is None or self.clock.now() > check_deadline:
            return self._stop(Stage.ENGINE, started, Code.DEADLINE_REACHED, Outcome.FAILED, self.check_detail)
        if not result.passed:
            return self._stop(Stage.ENGINE, started, Code.CHECK_FAILED, Outcome.FAILED, result.detail)
        self._record(Stage.ENGINE, Outcome.PASSED, started, result.detail)
        return self._advance(Phase.CLEANUP_PENDING)

    def _finish(self, state: Path) -> Report:
        """Result collection: the private evidence, then the summary built from it."""
        self.trial = self.journal.get(self.trial.ref)
        clean = self.trial.phase in CLEAN
        ended = self.clock.now()
        cleanup = Outcome.PASSED if clean else Outcome.CLEANUP_PENDING
        self.stages.append(StageRecord(Stage.CLEANUP, cleanup, self.cleanup_started, ended, 1))
        # A resource that was made, or may have been: an outstanding attempt counts as one not yet deleted.
        created = 1 if self.trial.resource or self.trial.outstanding or self.trial.phase == Phase.DELETED else 0
        p = self.plan
        evidence = PrivateEvidence(
            provider=p.provider,
            started_at=self.started,
            scope=p.scope,
            hardware={"site": p.site, "shape": p.shape},
            release={"image_digest": p.image_digest, "model_revision": p.model_revision},
            settings={"attempt": p.attempt, "max_duration_minutes": p.max_duration_minutes, "ref": self.trial.ref},
            costs={"estimate_usd": plans.estimate(p), "ceiling_usd": p.spend_ceiling_usd, "unit_price_usd_per_hour": p.unit_price_usd_per_hour},
            cleanup={"phase": self.trial.phase.value, "reason": self.trial.reason, "resource": self.trial.resource},
            origin="provider-api",
            stages=tuple(self.stages),
            created=created,
            deleted=created if self.trial.phase == Phase.DELETED else 0,
        )
        try:
            name = write_evidence(evidence, state).name
        except (OSError, ValueError):
            # No evidence, no summary: a trial whose result was not kept does not pass. The cleanup
            # state stays as the journal recorded it.
            return Report(self.trial, None, (Diagnostic(Code.STATE_UNSAFE, Field.STATE),))
        summary = summarize(evidence)
        self._advance(None, evidence=name, summary=render(summary))
        return Report(self.trial, summary, ())


def _disarm(hooks: Hooks, plan: plans.Plan, seconds: float | None = None) -> None:
    """Disarm the guard, waiting at most `seconds` (`GUARD_MAX` when not given). With no time left
    it is not asked at all, and one that does not answer is left: an armed guard with nothing to
    delete is harmless, and lapses at its own expiry."""
    seconds = GUARD_MAX.total_seconds() if seconds is None else min(seconds, GUARD_MAX.total_seconds())
    if seconds <= 0:
        return
    try:
        bounded(lambda: hooks.guard.disarm(plan.attempt), seconds)
    except Exception:  # noqa: BLE001, S110 - as above: harmless
        pass


def settle(journal: Journal, ref: str, plan: plans.Plan, hooks: Hooks, clock: Clock) -> Trial:
    """Shutdown and inventory reconciliation, by the attempt's identity and with the cleaner alone,
    until the journal concludes or the cleanup deadline leaves the attempt unresolved."""
    trial = journal.get(ref)
    if trial.phase == Phase.CONSUMED:  # no marker: nothing was submitted
        _disarm(hooks, plan)
        return journal.advance(ref, Phase.CANCELLED_BEFORE_DISPATCH, clock.now(), reason=Code.CANCELLED.value)
    if trial.phase in (Phase.SUBMITTING, Phase.CREATED, Phase.READY):
        trial = journal.advance(ref, Phase.CLEANUP_PENDING, clock.now())
    if not trial.outstanding:
        return trial
    cleaner = hooks.cleaner
    deadline = clock.now() + CLEANUP_MAX

    def ask(call: Callable[[], object]) -> tuple[bool, object]:
        """One call of the cleaner, never awaited past the cleanup deadline: whether it answered,
        and its answer. What blocks cleanup is raised; anything else it raises is no answer."""
        remaining = (deadline - clock.now()).total_seconds()
        if remaining <= 0:
            return False, None
        try:
            return bounded(call, remaining)
        except BLOCKED:
            raise
        except Exception:  # noqa: BLE001 - an unreadable answer proves nothing
            return False, None

    def owned(resource: object) -> bool:
        mine = isinstance(resource, Resource) and (resource.scope, resource.attempt) == (plan.scope, plan.attempt)
        return mine and isinstance(resource.ident, str)

    def sweep() -> Trial:
        """One pass: the create's record, the inventory, each known resource by its identity, the
        deletes, and the journal's conclusion when the whole pass answered and found nothing."""
        answered, record = ask(lambda: cleaner.operation(plan.attempt))
        record = CreateRecord(record) if isinstance(record, OperationStatus) else record  # a bare status names nothing
        known = answered and isinstance(record, CreateRecord) and isinstance(record.status, OperationStatus)
        operation = record.status if known else None
        made = record.resource if known and isinstance(record.resource, str) else None
        # Before the provider is asked anything else: a create it showed pending stays recorded
        # as pending, whatever the next call does.
        trial = journal.observe(ref, operation=operation, made=made)
        answered, listing = ask(lambda: cleaner.list_owned(plan.attempt))
        listed = tuple(listing) if answered and isinstance(listing, tuple) else None
        mine = None if listed is None else [r.ident for r in listed if owned(r)]
        foreign = listed is not None and mine is not None and len(mine) != len(listed)
        # Before anything is asked about them: what the provider showed of the attempt is kept,
        # whatever fails next and whatever else the listing showed.
        trial = journal.observe(ref, listed=mine, mixed=foreign)
        if foreign:
            raise ScopeChanged  # the listing is not the attempt's alone: nothing is deleted on it
        present: dict[str, Resource] = {}
        absent: set[str] = set()
        unread = listed is None
        blocked: Exception | None = None
        for ident in sorted(trial.known - set(trial.gone)):
            try:
                answered, current = ask(functools.partial(cleaner.lookup, ident))
            except BLOCKED as error:
                blocked = error
                break
            if not answered:
                unread = True  # neither there nor gone, as far as anyone can tell
            elif current is None:
                absent.add(ident)
            elif not isinstance(current, Resource) or current.ident != ident or not owned(current):
                blocked = ScopeChanged()  # the identity now names something that is not the attempt's
                break
            else:
                present[ident] = current
        # Before the deletes are sent: the intent, and what the lookups found. A blocked pass
        # records what it found and sends none.
        trial = journal.observe(ref, present=present, absent=absent, deleting=() if blocked else present)
        if blocked is not None:
            raise blocked
        for resource in present.values():
            ask(functools.partial(cleaner.delete, resource))  # sent or not, the next lookup tells
        if not unread and not present and not listed:
            trial = journal.conclude(ref, clock.now())
        return trial

    while True:
        try:
            trial = sweep()
        except BLOCKED:
            return journal.advance(ref, Phase.UNRESOLVED, clock.now(), reason=Code.CLEANUP_BLOCKED.value)
        remaining = (deadline - clock.now()).total_seconds()
        if not trial.outstanding:
            _disarm(hooks, plan, remaining)
            return trial
        if remaining <= 0:
            return journal.advance(ref, Phase.UNRESOLVED, clock.now(), reason=Code.CLEANUP_UNRESOLVED.value)
        clock.sleep(min(POLL_SECONDS, remaining))


def run(
    provider: Provider,
    *,
    journal: Journal,
    state: Path,
    importer: Callable[[str], ModuleType],
    clock: Clock,
) -> Report:
    """`run PROVIDER`: the trial module first (no journal change without it), then the one
    pending approval, consumed for good, and the whole sequence. A refusal is reported, never raised."""
    try:
        module = load_module(provider, importer)
    except Refused as refusal:
        return Report(None, None, (refusal.diagnostic,))
    try:
        with journal.driving():
            trial = journal.consume(provider, clock.now())
            try:
                plan = frozen_plan(trial)
                hooks = make_hooks(module, plan)
            except Refused as refusal:
                trial = journal.advance(trial.ref, Phase.CANCELLED_BEFORE_DISPATCH, clock.now(), reason=refusal.diagnostic.code.value)
                return Report(trial, None, (refusal.diagnostic,))
            return _Driver(journal, trial, plan, hooks, clock).run(state)
    except JournalError as error:
        return Report(None, None, (Diagnostic(error.code, Field.JOURNAL),))


def reconcile(ref: str, *, journal: Journal, importer: Callable[[str], ModuleType], clock: Clock) -> Trial:
    """Pick up an outstanding attempt from the journal and settle it with the cleaner. Neither the
    launch authority nor the plan's expiry is checked: this works after both are gone."""
    with journal.driving():
        trial = journal.get(ref)
        if not trial.outstanding or trial.provider is None:
            return trial
        module = load_module(trial.provider, importer)
        plan = frozen_plan(trial)
        return settle(journal, ref, plan, make_hooks(module, plan), clock)


# Fakes: time and a provider, for tests and offline rehearsals.


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.moment = start

    def now(self) -> datetime:
        return self.moment

    def sleep(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


class Crash(BaseException):
    """A process that dies where it stands: no `except Exception` catches it."""


@dataclasses.dataclass
class FakeCloud:
    """One provider's scope, scriptable. Every hook records its call in `calls` and first runs
    `on[name]`, if any (a crash, a cancellation); `on["create:after"]` runs once a create landed."""

    clock: Clock
    scope: str = "trials-project"
    site: str = "site-1"
    shape: str = "gpu-1"
    price: float = 2.0
    increment: int = 3600
    reported_scope: str | None = None
    isolated: bool = True
    foreign: int = 0
    categories: frozenset[str] = frozenset({INSTANCE_CHARGE, "storage", "network"})
    writes: frozenset[str] = frozenset({"create-server", "delete-server", "arm-expiry"})
    create_retries: int = 0
    create_mode: str = "ok"  # ok, reject, lose (lands after `late_after` seconds), vanish
    late_after: float = 120
    ready_after: float = 90
    check_passes: bool = True
    check_seconds: float = 60
    arm_seconds: float = 1
    proof_attempt: str | None = None
    proof_issued_offset: timedelta = timedelta()
    proof_lifetime: timedelta | None = None
    launch_expires: datetime | None = None
    cleanup_expires: datetime | None = None
    scope_changed: bool = False
    foreign_listing: bool = False
    delete_sticks: bool = False
    on: dict[str, Callable[[], None]] = dataclasses.field(default_factory=dict)
    calls: list[str] = dataclasses.field(default_factory=list)
    creates: int = 0
    live: dict[str, Resource] = dataclasses.field(default_factory=dict)
    created_at: dict[str, datetime] = dataclasses.field(default_factory=dict)
    operations: dict[str, OperationStatus] = dataclasses.field(default_factory=dict)
    made: dict[str, str] = dataclasses.field(default_factory=dict)  # what each attempt's create made
    lands_at: dict[str, datetime] = dataclasses.field(default_factory=dict)
    armed: set[str] = dataclasses.field(default_factory=set)
    check_started: dict[str, datetime] = dataclasses.field(default_factory=dict)

    bound: str | None = None  # the scope the cleaner was built for: the plan's

    def hooks(self, plan: plans.Plan, site: object = None) -> Hooks:
        del site
        self.bound = plan.scope
        return Hooks(self, self, self, self, self, self.writes, self.create_retries)

    def _enter(self, name: str) -> None:
        self.calls.append(name)
        if name in self.on:
            self.on[name]()

    def _expired(self, moment: datetime | None) -> bool:
        return moment is not None and self.clock.now() >= moment

    def _land(self) -> None:
        for attempt, at in list(self.lands_at.items()):
            if self.clock.now() >= at:
                del self.lands_at[attempt]
                self._make(attempt)

    def _make(self, attempt: str) -> Resource:
        resource = Resource(f"server-{len(self.created_at) + 1}", self.scope, attempt)
        self.live[resource.ident], self.created_at[resource.ident] = resource, self.clock.now()
        self.operations[attempt], self.made[attempt] = OperationStatus.SUCCEEDED, resource.ident
        return resource

    def _cleanup_access(self) -> None:
        if self.scope_changed or (self.bound is not None and self.scope != self.bound):
            raise ScopeChanged
        if self._expired(self.cleanup_expires):
            raise AccessExpired

    def probe(self) -> SiteReport:
        self._enter("probe")
        scope = self.reported_scope or self.scope
        foreign = self.foreign + len(self.live)  # before a create, whatever the scope holds is not this attempt's
        return SiteReport(scope, self.site, self.shape, self.price, self.increment, self.isolated, foreign, self.categories)

    def arm(self, attempt: str, generation: int, expires_at: datetime) -> ExpiryProof:
        self._enter("arm")
        issued = self.clock.now() + self.proof_issued_offset
        until = issued + self.proof_lifetime if self.proof_lifetime is not None else expires_at
        self.armed.add(attempt)
        self.clock.sleep(self.arm_seconds)
        return ExpiryProof(self.proof_attempt or attempt, generation, 1, issued, until)

    def disarm(self, attempt: str) -> None:
        self._enter("disarm")
        self.armed.discard(attempt)

    def create(self, request: CreateRequest) -> Resource:
        self._enter("create")
        if self._expired(self.launch_expires):
            raise AccessExpired
        self.creates += 1
        if self.create_mode == "reject":
            self.operations[request.attempt] = OperationStatus.REJECTED
            raise Rejected
        if self.create_mode == "lose":
            self.operations[request.attempt] = OperationStatus.PENDING
            self.lands_at[request.attempt] = self.clock.now() + timedelta(seconds=self.late_after)
            raise TimeoutError
        if self.create_mode == "vanish":
            raise TimeoutError
        resource = self._make(request.attempt)
        if "create:after" in self.on:
            self.on["create:after"]()
        return resource

    def ready(self, resource: Resource) -> bool:
        self._enter("ready")
        return resource.ident in self.live and self.clock.now() >= self.created_at[resource.ident] + timedelta(seconds=self.ready_after)

    def check(self, resource: Resource, deadline: datetime) -> None:
        self._enter("check")
        self.check_started[resource.ident] = self.clock.now()

    def result(self, resource: Resource) -> CheckResult | None:
        """`None` until the check has run for `check_seconds`, however long that is."""
        self._enter("result")
        started = self.check_started.get(resource.ident)
        if started is None or self.clock.now() < started + timedelta(seconds=self.check_seconds):
            return None
        return CheckResult(self.check_passes and resource.ident in self.live, "synthetic check transcript")

    def operation(self, attempt: str) -> CreateRecord:
        self._enter("operation")
        self._cleanup_access()
        self._land()
        status = self.operations.get(attempt, OperationStatus.UNKNOWN)
        return CreateRecord(status, self.made.get(attempt) if status == OperationStatus.SUCCEEDED else None)

    def list_owned(self, attempt: str) -> tuple[Resource, ...]:
        self._enter("list")
        self._cleanup_access()
        self._land()
        owned = tuple(r for r in self.live.values() if r.attempt == attempt)
        if self.foreign_listing:
            return tuple(dataclasses.replace(r, scope="another-project") for r in owned)
        return owned

    def lookup(self, ident: str) -> Resource | None:
        """The resource by its identity, whoever owns it, as a provider's get would answer."""
        self._enter("lookup")
        self._cleanup_access()
        self._land()
        return self.live.get(ident)

    def delete(self, resource: Resource) -> None:
        """Conditional, as the interface requires: only while the identifier still names that
        resource of that attempt in that scope, when the delete takes effect."""
        self._enter("delete")
        self._cleanup_access()
        current = self.live.get(resource.ident)
        if current is not None and current != resource:
            raise NotOwned
        if not self.delete_sticks:
            self.live.pop(resource.ident, None)
