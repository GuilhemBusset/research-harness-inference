"""The trials' journal: the approvals and the one outstanding attempt, for both providers
(docs/design/external-coursework-gpus.md, sections 3.1 and 3.3).

**Where.** One folder, `trials/`, in the operator's state folder (0700, its files 0600). The
caller names the state folder, and the CLI takes it from the operator's account entry, never from
the environment (`__main__.operator_state`), so every command of the operator reads the same
journal. It holds `journal.json` (the state), `initialized` (written before the first state), and
two lock files. A second marker, `trials.initialized`, is written beside the folder, in the state
folder itself, before the first state: losing the whole `trials/` folder shows too.

**Transitions.** Each change reads the state, checks it and writes it whole under an exclusive
`flock` of `lock`: to a file beside it, flushed, renamed over it, and the folder flushed. Two
callers, in two processes or two threads, see one another's changes in order. A driver (a run or
a reconcile) also holds `driver.lock` for as long as it acts: a second one is refused
(`attempt-busy`), and `status` and `cancel` never wait for it.

**Records.** One record per approval, named by a random private reference (`ref`). It holds the
frozen plan and its digest, then the attempt's phase. `consume` selects exactly one pending
approval for a provider and consumes it for good, and only while no attempt is outstanding, for
either provider. `Phase` lists the phases. Only three release an attempt and admit the next:
cancelled before dispatch (nothing was submitted), rejected (the provider refused without
allocating, and nothing was ever seen of it), and deleted (the original create is settled, each
resource known to be the attempt's is confirmed gone, and a later listing shows nothing). A
cancellation before dispatch is also allowed from the submission marker, by the process that wrote
it and has not called the create (`revoke_marker`).

**What the cleaner found** is recorded as it answers (`observe`), and `conclude` decides from the
record alone, so a restart decides from the same facts:

- `seen`: every identity the provider showed as the attempt's, in a listing or a lookup. It is
  recorded before anything else is asked about it and never forgotten, so a lookup that fails
  later cannot lose it.
- `deleting`: a delete was sent. That is an intent, not a deletion.
- `gone`: the provider's lookup no longer finds a resource it once showed. An absence observed
  for an identity the provider never showed (one a create's reply named before it was allocated)
  proves no deletion and is kept apart (`absent`): the resource may still arrive. An absence
  recorded before the create's record last changed is confirmed again after it.
- `observed` and `made`: the original create's record, and the identity it names as what the
  create made. A record that says something (pending, succeeded, rejected) is kept until another
  that says something replaces it: one that cannot be read or is not found (`unknown`) erases
  nothing, so a create the provider once showed pending stays pending, across failures and
  restarts, until its record says how it ended. The create is settled only on a record that says
  it ended: rejected, or succeeded with what the create made identified, by its reply or by its
  record, and each such identity shown by the provider. A reply that names a resource does not
  say the create ended: until its record was read, the create may still be running, and may make
  its resource again after everything looked gone. Deleting something else of the attempt (a
  volume) settles nothing, and neither does a success that names no resource: what it made may
  only be missing from a late listing.
- `listed`: the last listing's count, valid only while nothing was found, deleted or learned
  about the create after it. A listing that also showed what is not the attempt's (`mixed`)
  leaves no count, and what it showed of the attempt is remembered like any other.

A timeout, an empty list or a delete sent never releases an attempt, nor does anything while the
create's record was never readable or last showed it still pending. An attempt that stays
unresolved is released only by the operator's resolution after checking the provider's records
(`resolve`), and never while that record showed the create still pending, something of the attempt
still listed, or a resource the provider showed not confirmed gone. A create whose record this
host could never read is released by that resolution alone.

**Damage.** Once a marker exists, a missing `trials/` folder or `journal.json`, an unreadable one,
or one whose records contradict themselves (a phase that is not where the record's history leads,
a step no transition allows, a provider or attempt other than the frozen plan's, two outstanding
attempts, a record collection that is not a list, or no record at all) refuses everything (`journal-damaged`): nothing is overwritten and no create is
admitted. `recover_after_loss` keeps the damaged file aside and starts again, once the operator
has reconciled against the provider's records.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import itertools
import json
import os
import re
import secrets
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from .results import Code, Provider, in_work_tree, private_folder

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable
    from datetime import datetime
    from pathlib import Path

SCHEMA_VERSION = 1
FOLDER = "trials"
_JOURNAL, _MARKER, _LOCK, _DRIVER = "journal.json", "initialized", "lock", "driver.lock"
OUTER_MARKER = "trials.initialized"  # in the state folder, beside `trials/`
_REF = re.compile(r"[0-9a-f]{16}")


class Phase(StrEnum):
    PENDING = "pending"  # approved, not consumed
    WITHDRAWN = "withdrawn"  # cancelled while pending: it never runs
    CONSUMED = "consumed"  # the approval is used up; nothing was submitted
    SUBMITTING = "submitting"  # the marker, written before the one create
    CREATED = "created"
    READY = "ready"
    CLEANUP_PENDING = "cleanup-pending"
    UNRESOLVED = "unresolved"
    CANCELLED_BEFORE_DISPATCH = "cancelled-before-dispatch"
    REJECTED = "rejected"
    DELETED = "deleted"
    RESOLVED = "resolved-by-operator"


class OperationStatus(StrEnum):
    """What the provider's record of the original create says, looked up by the attempt's identity."""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"  # conclusively, without allocating anything
    UNKNOWN = "unknown"  # not found, or not readable: proves nothing


OUTSTANDING = frozenset(
    {Phase.CONSUMED, Phase.SUBMITTING, Phase.CREATED, Phase.READY, Phase.CLEANUP_PENDING, Phase.UNRESOLVED}
)
# Released by what the system itself saw; RESOLVED is released by the operator's word.
CLEAN = frozenset({Phase.CANCELLED_BEFORE_DISPATCH, Phase.REJECTED, Phase.DELETED})
_STEPS = {
    Phase.PENDING: {Phase.CONSUMED, Phase.WITHDRAWN},
    Phase.CONSUMED: {Phase.SUBMITTING, Phase.CANCELLED_BEFORE_DISPATCH},
    Phase.SUBMITTING: {Phase.CREATED, Phase.CLEANUP_PENDING, Phase.UNRESOLVED},
    Phase.CREATED: {Phase.READY, Phase.CLEANUP_PENDING, Phase.UNRESOLVED},
    Phase.READY: {Phase.CLEANUP_PENDING, Phase.UNRESOLVED},
    Phase.CLEANUP_PENDING: {Phase.UNRESOLVED},
    Phase.UNRESOLVED: {Phase.UNRESOLVED},
}
_CONCLUDES_FROM = frozenset({Phase.SUBMITTING, Phase.CLEANUP_PENDING, Phase.UNRESOLVED})
# Every step a record's history may hold: `advance`'s, and the releases of `conclude`,
# `revoke_marker` and `resolve`.
_HISTORY_STEPS = {
    phase: {*_STEPS.get(phase, set())}
    | ({Phase.REJECTED, Phase.DELETED} if phase in _CONCLUDES_FROM else set())
    | ({Phase.CANCELLED_BEFORE_DISPATCH} if phase == Phase.SUBMITTING else set())
    | ({Phase.RESOLVED} if phase == Phase.UNRESOLVED else set())
    for phase in Phase
}
_FIELDS = frozenset({"reason", "resource", "guard", "dispatched_at", "evidence", "summary"})  # the cleaner's answers go through `observe`
_SETS = ("seen", "deleting", "gone", "absent", "made")
# What a record says when it says something: an `unknown` that follows erases none of these.
_AFFIRMED = frozenset({OperationStatus.PENDING, OperationStatus.SUCCEEDED, OperationStatus.REJECTED})
_ENDED = frozenset({OperationStatus.SUCCEEDED, OperationStatus.REJECTED})  # a record that says how the create ended
_TEXT_FIELDS = ("reason", "resource", "guard", "dispatched_at", "evidence", "summary", "observed")


class JournalError(Exception):
    def __init__(self, code: Code) -> None:
        super().__init__(code.value)
        self.code = code


@dataclasses.dataclass(frozen=True)
class Trial:
    ref: str
    provider: Provider | None  # None only for the record of a lost journal's resolution
    attempt: str  # the attempt's immutable identity, from the plan
    generation: int
    digest: str
    plan: str  # the frozen plan, as canonical JSON text
    phase: Phase
    cancel_requested: bool = False
    reason: str | None = None  # a results.Code value
    resource: str | None = None  # the provider's identity of the created resource
    guard: str | None = None  # the expiry proof, as JSON text
    dispatched_at: str | None = None
    evidence: str | None = None  # the private evidence's file name, under runs/
    summary: str | None = None  # the rendered summary
    history: tuple[tuple[str, str], ...] = ()  # (phase, ISO time)
    seen: tuple[str, ...] = ()  # every identity the provider showed as the attempt's, listed or looked up
    deleting: tuple[str, ...] = ()  # the resources a delete was sent for, recorded before it was sent: an intent
    gone: tuple[str, ...] = ()  # the resources the provider showed and its lookup by identity no longer finds
    absent: tuple[str, ...] = ()  # named by the create's reply or record, never shown, not found by a lookup: no proof
    made: tuple[str, ...] = ()  # the identities the create's record named as what it made
    observed: str | None = None  # the create's last record that said something (an OperationStatus); unknown until one did
    listed: int | None = None  # the last listing's count; None once something was found, deleted or learned after it

    @property
    def outstanding(self) -> bool:
        return self.phase in OUTSTANDING

    @property
    def known(self) -> frozenset[str]:
        """Every resource that is or may be the attempt's: the reply's, the create's record's, and
        each the provider showed."""
        return frozenset({*self.seen, *self.deleting, *self.primary})

    @property
    def primary(self) -> frozenset[str]:
        """What the create itself made, as its reply or its record names it."""
        return frozenset({*self.made, *([self.resource] if self.resource is not None else [])})

    @property
    def settled(self) -> bool:
        """Whether the original create has ended and what it made is accounted for: its record says
        it was rejected; or its record says it succeeded, what it made is named, and the provider
        showed each such identity. A record never read says nothing: the reply's identity alone
        does not show that the create ended. Another resource of the attempt proves nothing of
        it, and a success that names nothing leaves what it made unknown."""
        if self.observed == OperationStatus.REJECTED:
            return True
        return self.observed == OperationStatus.SUCCEEDED and bool(self.primary) and self.primary <= set(self.seen)

    @property
    def resolvable(self) -> bool:
        """Whether the operator's word may release it: unresolved, and the cleaner's answers show
        neither a create still pending by its last readable record, nor anything of the attempt
        still listed, nor a resource that its last lookup did not answer for or still found."""
        return (
            self.phase == Phase.UNRESOLVED
            and self.observed != OperationStatus.PENDING
            and not self.listed
            and self.known <= {*self.gone, *self.absent}
        )


def _encode(trial: Trial) -> dict[str, Any]:
    data = dataclasses.asdict(trial)
    data["history"] = [list(step) for step in trial.history]
    for name in _SETS:
        data[name] = list(getattr(trial, name))
    return data


def _decode(data: dict[str, Any]) -> Trial:
    provider = None if data["provider"] is None else Provider(data["provider"])
    history = tuple((str(phase), str(at)) for phase, at in data["history"])
    if not all(isinstance(data.get(name, []), list) for name in _SETS):
        raise TypeError("a malformed record")
    sets = {name: tuple(data.get(name, [])) for name in _SETS}
    values: dict[str, Any] = {**data, "provider": provider, "phase": Phase(data["phase"]), "history": history, **sets}
    trial = Trial(**values)
    if type(trial.generation) is not int or type(trial.cancel_requested) is not bool:
        raise TypeError("a malformed record")
    texts = (trial.ref, trial.attempt, trial.digest, trial.plan, *(v for name in _SETS for v in getattr(trial, name)))
    if not all(type(v) is str for v in texts) or not all(getattr(trial, f) is None or type(getattr(trial, f)) is str for f in _TEXT_FIELDS):
        raise TypeError("a malformed record")
    if not (trial.listed is None or type(trial.listed) is int) or not (trial.observed is None or trial.observed in set(OperationStatus)):
        raise TypeError("a malformed record")
    return trial


def _consistent(trial: Trial) -> bool:
    """Whether a record agrees with itself: its history is a path the transitions allow and ends
    at its phase, its provider and attempt are its frozen plan's, and a release has its evidence."""
    if not _REF.fullmatch(trial.ref) or not trial.history:
        return False
    phases = [step[0] for step in trial.history]
    if any(p not in set(Phase) for p in phases) or phases[-1] != trial.phase:
        return False
    if trial.provider is None:  # the record of a lost journal's resolution, and nothing else
        return phases == [Phase.RESOLVED] and (trial.attempt, trial.plan, trial.digest) == (f"lost-{trial.ref}", "{}", "")
    if phases[0] != Phase.PENDING or any(Phase(b) not in _HISTORY_STEPS[Phase(a)] for a, b in itertools.pairwise(phases)):
        return False
    try:
        frozen = json.loads(trial.plan)
    except ValueError:
        return False
    if not isinstance(frozen, dict) or (frozen.get("provider"), frozen.get("attempt")) != (trial.provider.value, trial.attempt):
        return False
    # Only what the provider showed is ever sent a delete or confirmed gone.
    if not {*trial.deleting, *trial.gone} <= set(trial.seen) or set(trial.absent) & set(trial.seen):
        return False
    if trial.phase == Phase.DELETED and not (trial.settled and trial.known and trial.known <= set(trial.gone)):
        return False
    return not (trial.phase == Phase.REJECTED and (trial.known or trial.absent))


def _validated(trials: list[Trial]) -> list[Trial]:
    unique = len({t.ref for t in trials}) == len({t.attempt for t in trials}) == len(trials)
    if not unique or sum(t.outstanding for t in trials) > 1 or not all(_consistent(t) for t in trials):
        raise JournalError(Code.JOURNAL_DAMAGED)
    return trials


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_whole(path: Path, text: str) -> None:
    beside = path.with_name(path.name + ".tmp")
    fd = os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(fd)
    os.replace(beside, path)
    _sync(path.parent)


class Journal:
    def __init__(self, state: Path, uid: int | None = None) -> None:
        self.state = state
        self.folder = state / FOLDER
        self.uid = os.getuid() if uid is None else uid

    # The files.

    def _ready_folder(self, *, recovering: bool = False) -> None:
        try:
            if not private_folder(self.state.lstat(), self.uid) or in_work_tree(self.state):
                raise JournalError(Code.STATE_UNSAFE)
            if not os.path.lexists(self.folder):
                if os.path.lexists(self.state / OUTER_MARKER) and not recovering:
                    raise JournalError(Code.JOURNAL_DAMAGED)  # initialized, and the whole folder is gone
                self.folder.mkdir(mode=0o700)
                _sync(self.state)
            if not private_folder(self.folder.lstat(), self.uid):
                raise JournalError(Code.STATE_UNSAFE)
        except OSError as error:
            raise JournalError(Code.STATE_UNSAFE) from error

    @contextlib.contextmanager
    def _locked(self, name: str = _LOCK, *, wait: bool = True, recovering: bool = False) -> Generator[None]:
        self._ready_folder(recovering=recovering)
        fd = os.open(self.folder / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise JournalError(Code.ATTEMPT_BUSY) from None
            yield
        finally:
            os.close(fd)  # closing the descriptor releases its lock

    def _read(self) -> list[Trial]:
        path = self.folder / _JOURNAL
        if not path.exists():
            if (self.folder / _MARKER).exists() or (self.state / OUTER_MARKER).exists():
                raise JournalError(Code.JOURNAL_DAMAGED)
            return []
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["schema_version"] != SCHEMA_VERSION:
                raise JournalError(Code.JOURNAL_DAMAGED)
            records = saved["trials"]
            # Written with its first record and never shortened: an empty or malformed collection is damage.
            if not isinstance(records, list) or not records:
                raise JournalError(Code.JOURNAL_DAMAGED)
            trials = [_decode(item) for item in records]
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
            raise JournalError(Code.JOURNAL_DAMAGED) from error
        return _validated(trials)

    def _write(self, trials: list[Trial]) -> None:
        if not (self.state / OUTER_MARKER).exists():  # before the first state: from now on, its loss shows
            _write_whole(self.state / OUTER_MARKER, "initialized\n")
        if not (self.folder / _MARKER).exists():
            _write_whole(self.folder / _MARKER, "initialized\n")
        saved = {"schema_version": SCHEMA_VERSION, "trials": [_encode(t) for t in trials]}
        _write_whole(self.folder / _JOURNAL, json.dumps(saved, indent=1, sort_keys=True) + "\n")

    def _change(self, ref: str, change: Any) -> Trial:
        """Apply `change(trial) -> Trial` to the record `ref`, under the lock, and save it."""
        with self._locked():
            trials = self._read()
            index = next((i for i, t in enumerate(trials) if t.ref == ref), None)
            if index is None:
                raise JournalError(Code.UNKNOWN_REFERENCE)
            trials[index] = change(trials[index])
            self._write(trials)
            return trials[index]

    @staticmethod
    def _step(trial: Trial, phase: Phase, now: datetime, **fields: Any) -> Trial:
        return dataclasses.replace(trial, phase=phase, history=(*trial.history, (phase.value, now.isoformat())), **fields)

    # What callers do.

    def trials(self) -> tuple[Trial, ...]:
        with self._locked():
            return tuple(self._read())

    def get(self, ref: str) -> Trial:
        found = [t for t in self.trials() if t.ref == ref]
        if not found:
            raise JournalError(Code.UNKNOWN_REFERENCE)
        return found[0]

    @contextlib.contextmanager
    def driving(self) -> Generator[None]:
        """Held by the one run or reconcile acting on the provider; a second is refused."""
        with self._locked(_DRIVER, wait=False):
            yield

    def approve(self, provider: Provider, attempt: str, plan_json: str, digest: str, now: datetime) -> Trial:
        """Record one pending approval of a frozen plan. An attempt identity is approved once, ever."""
        with self._locked():
            trials = self._read()
            if any(t.attempt == attempt for t in trials):
                raise JournalError(Code.APPROVAL_AMBIGUOUS)
            trial = Trial(secrets.token_hex(8), provider, attempt, 1, digest, plan_json, Phase.PENDING)
            trial = self._step(trial, Phase.PENDING, now)
            self._write([*trials, trial])
            return trial

    def consume(self, provider: Provider, now: datetime) -> Trial:
        """Consume the one pending approval for `provider`, for good, or refuse."""
        with self._locked():
            trials = self._read()
            if any(t.outstanding for t in trials):
                raise JournalError(Code.ATTEMPT_OUTSTANDING)
            pending = [i for i, t in enumerate(trials) if t.provider == provider and t.phase == Phase.PENDING]
            if len(pending) != 1:
                raise JournalError(Code.APPROVAL_MISSING if not pending else Code.APPROVAL_AMBIGUOUS)
            trials[pending[0]] = self._step(trials[pending[0]], Phase.CONSUMED, now)
            self._write(trials)
            return trials[pending[0]]

    def advance(self, ref: str, phase: Phase | None, now: datetime, **fields: Any) -> Trial:
        """Record facts (`fields`) and, with `phase`, an allowed step. Releasing steps other than a
        cancellation before dispatch go through `conclude` or `resolve`."""
        if set(fields) - _FIELDS:
            raise ValueError("not a field a step records")

        def change(trial: Trial) -> Trial:
            if phase is None:
                return dataclasses.replace(trial, **fields)
            if phase not in _STEPS.get(trial.phase, set()):
                raise JournalError(Code.ATTEMPT_OUTSTANDING if trial.outstanding else Code.UNKNOWN_REFERENCE)
            return self._step(trial, phase, now, **fields)

        return self._change(ref, change)

    def observe(
        self,
        ref: str,
        *,
        operation: OperationStatus | None = None,
        made: str | None = None,
        listed: Iterable[str] | None = None,
        mixed: bool = False,
        present: Iterable[str] = (),
        absent: Iterable[str] = (),
        deleting: Iterable[str] = (),
    ) -> Trial:
        """Record what the cleaner answered, each answer before the cleaner is asked anything else:
        the create's record (`operation`, and `made`, the identity it names as what the create
        made), the listing (`listed`: the identities it showed as the attempt's; `mixed` when it
        also showed what is not the attempt's), then the lookups by identity (`present`, `absent`)
        and the deletes about to be sent (`deleting`). Leave out what did not answer: nothing
        recorded is erased by a call that failed.

        Everything shown is remembered (`seen`). An absence counts as a deletion (`gone`) only for
        an identity the provider showed before, and for no other: one that a reply named and no
        listing or lookup ever showed may not be allocated yet. A record that proves nothing
        (`unknown`) never replaces one that said something: neither one that settled the create,
        nor one that showed it pending, which only a record of how it ended replaces. A mixed
        listing leaves no count for `conclude` or `resolve` to rest on. When the create's record changes
        (a pending create ends), the absences recorded before it are dropped and asked again: only
        an absence confirmed after the create's last known state counts. A listing's count stands
        only until something is found, a delete is sent or the create's record changes: `conclude`
        needs a listing taken after all of that."""
        shown, found, missing, sent = set(listed or ()), set(present), set(absent), set(deleting)

        def change(trial: Trial) -> Trial:
            if not trial.outstanding:
                raise JournalError(Code.UNKNOWN_REFERENCE)
            seen = {*trial.seen, *shown, *found}
            if not sent <= seen:
                raise ValueError("a delete is recorded only for a resource the provider showed")
            confirmed, observed, count = {*trial.gone}, trial.observed, trial.listed
            if operation is not None and not (operation == OperationStatus.UNKNOWN and observed in _AFFIRMED):
                if operation != observed:  # what was found gone or listed before the record changed is asked again
                    confirmed, count = set(), None
                observed = operation.value
            named = {*trial.made, *([made] if operation is not None and made is not None else [])}
            gone = ((confirmed - shown) | (missing & seen)) - found
            if found or sent or mixed:
                count = None
            elif listed is not None:
                count = len(shown)
            return dataclasses.replace(
                trial,
                seen=tuple(sorted(seen)),
                deleting=tuple(sorted({*trial.deleting, *sent})),
                gone=tuple(sorted(gone)),
                absent=tuple(sorted({*trial.absent, *missing} - seen)),
                made=tuple(sorted(named)),
                observed=observed,
                listed=count,
            )

        return self._change(ref, change)

    def conclude(self, ref: str, now: datetime) -> Trial:
        """Release the attempt only on conclusive evidence, all of it in the record (`observe`):
        the last listing showed nothing and nothing was found, deleted or learned about the create
        since; the provider's record of the create says how it ended; and then either it was
        rejected and nothing of the attempt was ever seen, or the create is settled
        (`Trial.settled`) and every resource known to be the attempt's is confirmed gone. A success
        never seen or naming nothing, a delete sent but not confirmed, an absence of what was never
        shown, a resource whose lookup did not answer, or a create not known to have ended (its
        record pending, or never readable) stays outstanding: an empty list may only be late, and a
        returned identifier may name what is still being made. Anything else leaves it as it is."""

        def change(trial: Trial) -> Trial:
            if trial.phase not in _CONCLUDES_FROM or trial.listed != 0 or trial.observed not in _ENDED:
                return trial
            if trial.observed == OperationStatus.REJECTED and not (trial.known or trial.absent):
                return self._step(trial, Phase.REJECTED, now)
            if trial.settled and trial.known and trial.known <= set(trial.gone):
                return self._step(trial, Phase.DELETED, now)
            return trial

        return self._change(ref, change)

    def revoke_marker(self, ref: str, now: datetime, reason: str) -> Trial:
        """Withdraw the submission marker before the create was called: only the process that
        wrote it, and checked again after writing it, knows that nothing was sent."""

        def change(trial: Trial) -> Trial:
            if trial.phase != Phase.SUBMITTING or trial.known or trial.absent:
                raise JournalError(Code.ATTEMPT_OUTSTANDING)
            return self._step(trial, Phase.CANCELLED_BEFORE_DISPATCH, now, reason=reason)

        return self._change(ref, change)

    def request_cancel(self, ref: str, now: datetime) -> Trial:
        """A pending approval is withdrawn; an outstanding attempt is asked to shut down."""

        def change(trial: Trial) -> Trial:
            if trial.phase == Phase.PENDING:
                return self._step(trial, Phase.WITHDRAWN, now)
            return dataclasses.replace(trial, cancel_requested=True) if trial.outstanding else trial

        return self._change(ref, change)

    def resolve(self, ref: str, now: datetime) -> Trial:
        """The operator's resolution of an unresolved attempt, after checking the provider's
        operation history and inventory (docs/runbooks/provider-trials.md). Refused while the
        create's last readable record shows it pending, or the cleaner's last answers show something of the attempt listed, or a
        resource the provider showed not confirmed gone."""

        def change(trial: Trial) -> Trial:
            if not trial.resolvable:  # not unresolved, or the provider still shows it pending or listed
                raise JournalError(Code.ATTEMPT_OUTSTANDING if trial.outstanding else Code.UNKNOWN_REFERENCE)
            return self._step(trial, Phase.RESOLVED, now)

        return self._change(ref, change)

    def damaged(self) -> bool:
        try:
            self.trials()
        except JournalError as error:
            if error.code == Code.JOURNAL_DAMAGED:
                return True
            raise
        return False

    def recover_after_loss(self, ref: str, now: datetime) -> None:
        """After the journal was lost or damaged and the operator reconciled the attempt `ref`
        against the provider's records: keep the damaged file aside, never deleted, and start a
        journal that records that resolution."""
        with self._locked(recovering=True):
            try:
                self._read()
            except JournalError as error:
                if error.code != Code.JOURNAL_DAMAGED:
                    raise
            else:
                raise JournalError(Code.UNKNOWN_REFERENCE)  # nothing is damaged: reconcile it instead
            path = self.folder / _JOURNAL
            if os.path.lexists(path):
                os.replace(path, self.folder / f"{_JOURNAL}.damaged-{secrets.token_hex(4)}")
            lost = Trial(ref, None, f"lost-{ref}", 0, "", "{}", Phase.RESOLVED, reason=Code.JOURNAL_DAMAGED.value)
            self._write([self._step(lost, Phase.RESOLVED, now)])
