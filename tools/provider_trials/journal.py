"""The trials' journal: the approvals and the one outstanding attempt, for both providers
(docs/design/external-coursework-gpus.md, sections 3.1 and 3.3).

**Where.** One folder, `trials/`, in the operator's state folder (0700, its files 0600). The
caller names the state folder, and the CLI takes it from the operator's account entry, never from
the environment (`__main__.operator_state`), so every command of the operator reads the same
journal. It holds `journal.json` (the state), `initialized` (written before the first state), and
two lock files.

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
allocating, and nothing is listed), and deleted (the create is final and nothing is listed).
`conclude` decides between them from what the cleaner found, and a timeout or an empty list alone
never releases one. An attempt that stays unresolved is released only by the operator's
resolution after checking the provider's records (`resolve`).

**Damage.** Once `initialized` exists, a missing or unreadable `journal.json` refuses everything
(`journal-damaged`): nothing is overwritten and no create is admitted. `recover_after_loss` keeps
the damaged file aside and starts again, once the operator has reconciled against the provider's
records.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import os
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
_FIELDS = frozenset({"reason", "resource", "guard", "dispatched_at", "evidence", "summary"})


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

    @property
    def outstanding(self) -> bool:
        return self.phase in OUTSTANDING


def _encode(trial: Trial) -> dict[str, Any]:
    data = dataclasses.asdict(trial)
    data["history"] = [list(step) for step in trial.history]
    return data


def _decode(data: dict[str, Any]) -> Trial:
    provider = None if data["provider"] is None else Provider(data["provider"])
    history = tuple((str(phase), str(at)) for phase, at in data["history"])
    values: dict[str, Any] = {**data, "provider": provider, "phase": Phase(data["phase"]), "history": history}
    trial = Trial(**values)
    if type(trial.generation) is not int or type(trial.cancel_requested) is not bool:
        raise TypeError("a malformed record")
    return trial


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

    def _ready_folder(self) -> None:
        try:
            if not private_folder(self.state.lstat(), self.uid) or in_work_tree(self.state):
                raise JournalError(Code.STATE_UNSAFE)
            if not os.path.lexists(self.folder):
                self.folder.mkdir(mode=0o700)
                _sync(self.state)
            if not private_folder(self.folder.lstat(), self.uid):
                raise JournalError(Code.STATE_UNSAFE)
        except OSError as error:
            raise JournalError(Code.STATE_UNSAFE) from error

    @contextlib.contextmanager
    def _locked(self, name: str = _LOCK, *, wait: bool = True) -> Generator[None]:
        self._ready_folder()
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
            if (self.folder / _MARKER).exists():
                raise JournalError(Code.JOURNAL_DAMAGED)
            return []
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["schema_version"] != SCHEMA_VERSION:
                raise JournalError(Code.JOURNAL_DAMAGED)
            return [_decode(item) for item in saved["trials"]]
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise JournalError(Code.JOURNAL_DAMAGED) from error

    def _write(self, trials: list[Trial]) -> None:
        if not (self.folder / _MARKER).exists():  # before the first state: from now on, its loss shows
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
        """Release the attempt only on conclusive evidence: nothing of it is listed, and the
        original create is final (succeeded, so what it made is gone) or was conclusively rejected.
        Anything else leaves it as it is."""

        def change(trial: Trial) -> Trial:
            if trial.phase not in _CONCLUDES_FROM or not listed_empty:
                return trial
            if operation == OperationStatus.REJECTED and trial.resource is None:
                return self._step(trial, Phase.REJECTED, now)
            if operation == OperationStatus.SUCCEEDED:
                return self._step(trial, Phase.DELETED, now)
            return trial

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
        operation history and inventory (docs/runbooks/provider-trials.md)."""

        def change(trial: Trial) -> Trial:
            if trial.phase != Phase.UNRESOLVED:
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
        with self._locked():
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
