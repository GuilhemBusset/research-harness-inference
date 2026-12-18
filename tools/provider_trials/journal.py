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
allocating, and nothing was ever seen of it), and deleted (the create's operation has ended, each
resource it is known to have made is confirmed gone by the provider's lookup by identity, and a
listing taken after the deletes shows nothing). A delete sent is only an intent (`deleting`); its
confirmation is separate (`gone`). `conclude` decides between them from what the cleaner found,
and a timeout, an empty list or a delete sent never releases one, nor does anything while the
provider shows the create still pending. A cancellation before dispatch is also allowed from the submission marker,
by the process that wrote it and has not called the create (`revoke_marker`). An attempt that
stays unresolved is released only by the operator's resolution after checking the provider's
records (`resolve`), and never while the cleaner's last answer showed the create still pending,
something of the attempt still listed, or a resource of it not confirmed gone.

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
    from collections.abc import Generator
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
_FIELDS = frozenset({"reason", "resource", "guard", "dispatched_at", "evidence", "summary", "deleting", "gone", "observed", "listed"})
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
    deleting: tuple[str, ...] = ()  # the resources a delete was sent for, recorded before it was sent: an intent
    gone: tuple[str, ...] = ()  # the resources the provider's lookup by identity confirmed gone
    observed: str | None = None  # the cleaner's last answered lookup of the create (an OperationStatus)
    listed: int | None = None  # how many resources of the attempt its last listing showed

    @property
    def outstanding(self) -> bool:
        return self.phase in OUTSTANDING

    @property
    def known(self) -> frozenset[str]:
        """Every resource the attempt is known to have made: the reply's, and each a delete was sent for."""
        return frozenset({*self.deleting, *([self.resource] if self.resource is not None else [])})

    @property
    def resolvable(self) -> bool:
        """Whether the operator's word may release it: unresolved, and the cleaner's last answers
        show neither a create still pending, nor anything of the attempt still listed, nor a known
        resource not confirmed gone."""
        return (
            self.phase == Phase.UNRESOLVED
            and self.observed != OperationStatus.PENDING
            and not self.listed
            and self.known <= set(self.gone)
        )


def _encode(trial: Trial) -> dict[str, Any]:
    data = dataclasses.asdict(trial)
    data["history"] = [list(step) for step in trial.history]
    data["deleting"] = list(trial.deleting)
    data["gone"] = list(trial.gone)
    return data


def _decode(data: dict[str, Any]) -> Trial:
    provider = None if data["provider"] is None else Provider(data["provider"])
    history = tuple((str(phase), str(at)) for phase, at in data["history"])
    if not isinstance(data.get("deleting", []), list) or not isinstance(data.get("gone", []), list):
        raise TypeError("a malformed record")
    deleting, gone = tuple(data.get("deleting", [])), tuple(data.get("gone", []))
    values: dict[str, Any] = {
        **data, "provider": provider, "phase": Phase(data["phase"]), "history": history, "deleting": deleting, "gone": gone
    }
    trial = Trial(**values)
    if type(trial.generation) is not int or type(trial.cancel_requested) is not bool:
        raise TypeError("a malformed record")
    texts = (trial.ref, trial.attempt, trial.digest, trial.plan, *trial.deleting, *trial.gone)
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
    if trial.phase == Phase.DELETED and (not trial.known or not trial.known <= set(trial.gone)):
        return False
    return not (trial.phase == Phase.REJECTED and (trial.resource is not None or trial.deleting or trial.gone))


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

    def conclude(self, ref: str, operation: OperationStatus, listed_empty: bool, now: datetime) -> Trial:
        """Release the attempt only on conclusive evidence, from a listing (`listed_empty`) the
        caller took after every delete it recorded: rejected, when the provider's record says so and
        nothing of the attempt was ever seen; deleted, when the create's operation has ended (its
        record says it succeeded, or a resource of it was seen and sent a delete, and the record does
        not say pending), every resource known to be the attempt's is confirmed gone (`gone`), and
        nothing is listed. A success never seen, a delete sent but not confirmed, or a create the
        provider still shows pending stays outstanding: an empty list may only be late, and a
        returned identifier may name what is still being made. Anything else leaves it as it is."""

        def change(trial: Trial) -> Trial:
            if trial.phase not in _CONCLUDES_FROM or not listed_empty or operation == OperationStatus.PENDING:
                return trial
            if operation == OperationStatus.REJECTED and not (trial.known or trial.gone):
                return self._step(trial, Phase.REJECTED, now)
            ended = operation == OperationStatus.SUCCEEDED or (operation == OperationStatus.UNKNOWN and trial.deleting)
            if ended and trial.known and trial.known <= set(trial.gone):
                return self._step(trial, Phase.DELETED, now)
            return trial

        return self._change(ref, change)

    def revoke_marker(self, ref: str, now: datetime, reason: str) -> Trial:
        """Withdraw the submission marker before the create was called: only the process that
        wrote it, and checked again after writing it, knows that nothing was sent."""

        def change(trial: Trial) -> Trial:
            if trial.phase != Phase.SUBMITTING or trial.resource is not None or trial.deleting or trial.gone:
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
        cleaner's last answers show the create pending, something of the attempt listed, or a known
        resource not confirmed gone."""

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
