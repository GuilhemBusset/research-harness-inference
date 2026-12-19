"""The site-local reconciler of one disposable trial (docs/design/external-coursework-gpus.md,
sections 3.3 and 5; docs/runbooks/provider-trials-expiry.md), run on the isolated CPU management
host or as the provider-native job:

    uv run --locked python -m tools.provider_trials.cleanup {watch | once | status} --config <helper.toml>

**Independent of the controller.** It never reads the controller's journal. What it knows comes
from the channel (`channel.py`: the one authorization and an authenticated cancellation, which
`expiry.verify` checks) and from the provider's cleanup-only hooks (`controller.Cleaner`:
the create's record, the attempt's labelled inventory, a lookup and a conditional delete), bound
to the isolated scope and used with the cleanup credential alone. It holds no create hook and
signs no authorization: no result of it, `attention` included, grants or extends permission to
launch, and the deadline it holds never changes.

**When.** Each `tick` first writes what the mailbox did not take before (`Channel.flush`): a
message is kept before it is written, so nothing here waits on the mailbox, and an observation
it did not take is delivered, in order, once it answers. It then reads the controller's messages:
an `arm` it verifies is held for good, and answered with `armed` only after an enumeration of the
scope succeeds and shows nothing that is not the attempt's (its health), and, for a cleaner that
answers `identity()`, naming the account its own credential authenticates as (`account`); a
cleaner that says what it applies to the attempt (`coverage`, a digest) has it sent in `armed`
too. It then reads the
create's record and publishes the operation as it becomes known (`bind-operation`), and the VM
(`bind-vm`, with what the cleaner's `describe(vm)` answers, such as the VM's private address and
bootstrap key: a cleaner that has `describe` binds nothing it does not answer for) once the
provider has shown it, under the identity the record names, as this attempt's in the plan's scope: a VM the record names and the provider shows as something else's is never
bound, so nothing checked on it counts for the attempt. From the deadline, or from an
authenticated cancellation, each tick is a reconciliation pass. A cleanup path that is not supported (`expiry.CleanupPath.supported`: a
local one, or a broad identity without a demonstrated constrained interface) makes no provider
call at all, on any tick, whatever it held before a restart: the attempt is `attention` with
`cleanup-unsupported` until the helper runs again with a supported path.

**A pass** lists the attempt's inventory, looks up by identity every resource ever known of the
attempt and not confirmed gone, records the deletes before sending them, and sends each one. Only
a resource proven owned is deleted: the provider shows it in the plan's scope and labelled with
this attempt, under its immutable identifier, and the delete is conditional at the provider. A
listing that also shows what is not the attempt's deletes nothing. For a cleaner that answers
`deletions(attempt)` (each delete the provider took from it: the resource, the provider's
operation and the account its credential authenticated as), each one is published once as
`deleting`, after the delete, or at the next tick if it could not be then: the controller follows
that operation at the provider itself before it releases the attempt, and a rehearsal counts only
deletes sent under the verified cleanup account. It keeps passing, so a late
create is still caught, until the result is verified: the create's record says it ended (rejected,
or succeeded naming what it made, which the provider showed), every known resource is confirmed
gone, and a listing taken after the deletes shows nothing. An absence counts only as of the
create's last known state: when its record changes (a pending create ends), every absence found
before is dropped and each known resource is looked up again, and a resource shown again is no
longer gone, so a create that succeeds after its resource looked gone is deleted, not certified.

**The result** is kept in a private state folder (0700, files 0600, written whole after each
observation and before each delete), so a restarted reconciler resumes from the same facts, and it
is published to the mailbox as `reconciled`, with why the passes began (`cause`: the deadline, or
a cancellation) and with `retired`: what this reconciler's own delete
removed, a delete the provider took (and, for a cleaner that answers `retired(ident)`, saw end
successfully) and then found gone, the proof that it, and not another party, removed it: a delete
only intended, not answered, or refused, is none, whatever later removes the resource. A cleaner's
`delete` returns only once the provider accepted the delete it sent. It also names what the
cleaner said it applied to the attempt as each accepted delete was sent (`coverage`, kept with the
delete: only from a cleaner that says one, and only when it was the same for every delete, so a
result names one cleaner's configuration or none). An independent expiry is shown by a `clean`
result whose cause is the deadline and that names what it retired, never by an absence alone. It is
`pending` until verified, `clean` once
verified with no residual charge, and `attention` with fixed `Flag`s when the owner must act:
at once for uncertain ownership (also before the deadline: an identity the create's record names
that the provider shows as something else's is kept, and published, when it is seen), residual
charges or an unsupported path, and, past
`ATTENTION_AFTER` from the time it fell due, for a failed enumeration, an unapplied deletion or an
operation not yet settled. Residual charges are read from the provider's cleaner when it answers
`residual(attempt)` (the trial module's, with the cleanup credential); a cleaner without it, or a
reader that does not answer, is no proof of none. `attention` is not final: passes go on, and only
a verified clean result stops them.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import importlib
import json
import sys
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from . import channel as channels
from . import controller, expiry
from . import plan as plans
from .controller import CLEANUP_MAX, NotOwned, Resource, ScopeChanged, SystemClock
from .journal import OperationStatus, _write_whole

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from .channel import Channel
    from .controller import Cleaner, Clock

ATTENTION_AFTER = CLEANUP_MAX
CALL_SECONDS = 60
TICK_SECONDS = 15
STATE_FILE = "reconciler.json"
_UNCERTAIN = (ScopeChanged, NotOwned)  # the identity no longer names what is the attempt's


class Result(StrEnum):
    PENDING = "pending"
    CLEAN = "clean"
    ATTENTION = "attention"


class Cause(StrEnum):
    """Why the passes began: the authorization's own deadline, or the controller's cancellation."""

    DEADLINE = "deadline"
    CANCEL = "cancel"


class Flag(StrEnum):
    ENUMERATION_FAILED = "enumeration-failed"
    OWNERSHIP_UNCERTAIN = "ownership-uncertain"
    DELETION_UNAPPLIED = "deletion-unapplied"
    RESIDUAL_CHARGES = "residual-charges"
    OPERATION_UNSETTLED = "operation-unsettled"
    CLEANUP_UNSUPPORTED = "cleanup-unsupported"


STICKY = frozenset({Flag.OWNERSHIP_UNCERTAIN, Flag.RESIDUAL_CHARGES})  # only the owner clears these


class ChargeReader(Protocol):
    def residual(self, attempt: str) -> bool: ...  # whether the attempt still accrues charges


def _empty(binding: expiry.Binding) -> dict[str, Any]:
    return {
        "binding": {**dataclasses.asdict(binding), "latest_deadline": binding.latest_deadline.isoformat()},
        "authorization": None,
        "refusals": [],
        "processed": 0,
        "due_at": None,
        "cause": None,
        "observed": None,
        **{name: [] for name in ("seen", "deleting", "deleted", "applied", "gone", "absent", "made", "sticky", "flags")},
        "last_enumeration": None,
        "result": Result.PENDING.value,
    }


class Reconciler:
    def __init__(
        self,
        state: Path,
        *,
        binding: expiry.Binding,
        path: expiry.CleanupPath,
        channel: Channel,
        controller_key: Ed25519PublicKey,
        cleaner: Cleaner,
        clock: Clock,
        charges: ChargeReader | None = None,
    ) -> None:
        if channel.role != channels.CLEANUP:
            raise ValueError("the reconciler signs as the cleanup path")
        self.binding, self.path, self.channel, self.key, self.cleaner, self.clock, self.charges = (
            binding,
            path,
            channel,
            controller_key,
            cleaner,
            clock,
            charges,
        )
        self.file = channels.ensure_private(state) / STATE_FILE
        self.s = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else _empty(binding)
        if self.s["binding"] != _empty(binding)["binding"]:
            raise ValueError("this state is another attempt's")
        self.s.setdefault("deleted", [])  # a state kept before deletes were recorded as answered
        self.s.setdefault("applied", [])
        if self.authorization is not None:
            self._anchor(self.authorization)

    # What is held.

    @property
    def authorization(self) -> expiry.Authorization | None:
        raw = self.s["authorization"]
        if raw is None:
            return None
        times = datetime.fromisoformat(raw["issued_at"]), datetime.fromisoformat(raw["deadline"])
        return expiry.Authorization(
            raw["attempt"], raw["generation"], raw["plan_digest"], raw["scope"], raw["nonce"], *times, raw["sequence"]
        )

    @property
    def result(self) -> Result:
        return Result(self.s["result"])

    @property
    def flags(self) -> tuple[Flag, ...]:
        return tuple(Flag(f) for f in self.s["flags"])

    def _save(self) -> None:
        _write_whole(self.file, json.dumps(self.s, sort_keys=True))

    def _add(self, name: str, *values: str) -> None:
        self.s[name] = sorted({*self.s[name], *values})

    def _shown(self, *idents: str) -> None:
        """The provider showed these as the attempt's: seen, and neither gone nor absent any more."""
        self._add("seen", *idents)
        for name in ("gone", "absent"):
            self.s[name] = sorted(set(self.s[name]) - set(idents))

    def _anchor(self, auth: expiry.Authorization) -> None:
        """Tell a cleaner that needs it when the held authorization was issued: the create, if
        any, came after it (a provider whose ownership proof needs a time, `upcloud_trial`)."""
        authorize = getattr(self.cleaner, "authorize", None)
        if callable(authorize):
            authorize(auth.issued_at)

    def _uncertain(self) -> None:
        """Ownership is uncertain: the owner's from now on, kept at once."""
        self._add("sticky", Flag.OWNERSHIP_UNCERTAIN.value)
        self._save()

    def _ask(self, call: Callable[[], object]) -> tuple[bool, object]:
        """One provider call, bounded: whether it answered, and its answer. What says the identity is
        not the attempt's is raised; anything else it raises is no answer."""
        try:
            return controller.bounded(call, CALL_SECONDS)
        except _UNCERTAIN:
            raise
        except Exception:  # noqa: BLE001 - an unreadable answer proves nothing
            return False, None

    def _owned(self, resource: object) -> bool:
        mine = isinstance(resource, Resource) and (resource.scope, resource.attempt) == (
            self.binding.scope,
            self.binding.attempt,
        )
        return mine and isinstance(resource.ident, str)

    # One tick.

    def tick(self) -> Result:
        self.channel.flush()
        now = self.clock.now()
        self._read_controller(now)
        auth = self.authorization
        if auth is None or self.result == Result.CLEAN:
            if auth is not None:
                self._publish(auth)  # a clean result saved and not yet queued is queued now
            self._save()
            return self.result
        if not self.path.supported:  # no provider call through it, before or after a restart
            self.s["flags"] = sorted({*self.s["sticky"], Flag.CLEANUP_UNSUPPORTED.value})
            self.s["result"] = Result.ATTENTION.value
            self._publish(auth, due=True)
            self._save()
            return self.result
        if Flag.CLEANUP_UNSUPPORTED in self.s["flags"]:  # a supported path again: the passes resume
            self.s["flags"] = sorted(self.s["sticky"])
            self.s["result"] = (Result.ATTENTION if self.s["sticky"] else Result.PENDING).value
        self._announce(auth)  # a delete sent before a restart and not published yet
        self._observe_operation(auth)
        if self.s["due_at"] is None and now >= auth.deadline:
            self.s["due_at"], self.s["cause"] = auth.deadline.isoformat(), Cause.DEADLINE.value
        if self.s["due_at"] is not None:
            self._conclude(now, self._pass(now))
        elif self.s["sticky"]:  # seen before the deadline: the owner's at once, and published
            self.s["flags"], self.s["result"] = sorted(self.s["sticky"]), Result.ATTENTION.value
        self._publish(auth, due=bool(self.s["sticky"]))
        self._save()
        return self.result

    def _read_controller(self, now: datetime) -> None:
        messages = self.channel.receive(channels.CONTROLLER)
        for envelope in messages[self.s["processed"] :]:
            self.s["processed"] += 1
            if envelope.kind == "arm":
                self._take(envelope, now)
            elif (
                envelope.kind == "cancel"
                and (auth := self.authorization)
                and envelope.body.get("nonce") == auth.nonce
                and self.s["due_at"] is None
            ):
                self.s["due_at"], self.s["cause"] = min(now, auth.deadline).isoformat(), Cause.CANCEL.value

    def _take(self, envelope: channels.Envelope, now: datetime) -> None:
        """Hold the authorization if it verifies, then prove the path works before saying armed.
        One that is genuine and only too late (stale or expired: this state was lost, or the
        arm arrived after the controller stopped waiting) is held for reconciliation alone, under
        its own deadline, and never answered with `armed`: nothing may be created on it."""
        try:
            auth = expiry.verify(envelope, key=self.key, binding=self.binding, now=now, accepted=self.authorization)
            late = False
        except expiry.Refusal as refusal:
            self.s["refusals"].append(refusal.code.value)
            if self.authorization is not None or refusal.code not in (expiry.Code.STALE, expiry.Code.EXPIRED):
                return
            try:  # as of its own issue time: everything but its timing checked again
                auth = expiry.verify(envelope, key=self.key, binding=self.binding, now=expiry.issued_at(envelope))
            except expiry.Refusal:
                return
            late = True
        self.s["authorization"] = {**auth.body(), "sequence": auth.sequence}
        self._save()  # held for good before anything else, whatever fails next
        self._anchor(auth)
        if late:
            return
        if not self.path.supported:
            self.s["refusals"].append(expiry.Code.UNSUPPORTED.value)
            return
        answered, listing = self._ask_uncertain(lambda: self.cleaner.list_owned(auth.attempt))
        if not answered or not isinstance(listing, tuple):
            self.s["refusals"].append(Flag.ENUMERATION_FAILED.value)
            return
        if not all(self._owned(r) for r in listing):  # the isolation boundary does not hold: no launch
            self.s["refusals"].append(Flag.OWNERSHIP_UNCERTAIN.value)
            self._uncertain()
            return
        # A cleaner that answers `identity()` names the account its own credential authenticates
        # as, read from the provider now: the controller arms only on the account it verified.
        account: dict[str, str] = {}
        identity = getattr(self.cleaner, "identity", None)
        if callable(identity):
            answered, said = self._ask_uncertain(identity)
            if not answered or not isinstance(said, str) or not said:
                self.s["refusals"].append(Flag.CLEANUP_UNSUPPORTED.value)
                return
            account = {"account": said}
        answered, covered = self._ask(self._coverage)
        if not answered or not isinstance(covered, dict):
            self.s["refusals"].append(Flag.ENUMERATION_FAILED.value)
            return
        when = self.clock.now()
        self.s["last_enumeration"] = when.isoformat()
        self.channel.send(
            "armed",
            {
                "nonce": auth.nonce,
                "deadline": auth.deadline.isoformat(),
                "mechanism": self.path.mechanism.value,
                "enumeration": "ok",
                "enumerated_at": when.isoformat(),
                **account,
                **covered,
            },
        )

    def _coverage(self) -> dict[str, str]:
        """What the cleaner says it applies to the attempt (`coverage`), for a cleaner that says
        it (a provider whose controller checks it before the create, `upcloud_trial`)."""
        said = getattr(self.cleaner, "coverage", None)
        if not callable(said):
            return {}
        value = said()
        if not isinstance(value, str):
            raise TypeError("a coverage is a digest")
        return {"coverage": value}

    def _applied(self) -> tuple[str, ...]:
        """The cleaner's coverage as it stands now, to keep with a delete: nothing from a cleaner
        that says none, and an empty one from a cleaner that does not answer for what it applies."""
        if not callable(getattr(self.cleaner, "coverage", None)):
            return ()
        answered, covered = self._ask_uncertain(self._coverage)
        return (str(covered.get("coverage", "")) if answered and isinstance(covered, dict) else "",)

    def _observe_operation(self, auth: expiry.Authorization) -> None:
        """The create's record, kept as it says something: an unknown erases nothing. When it
        changes (a pending create ends), what was found gone or absent before is dropped, in the
        same write, and asked again: a create that ends may still deliver what looked gone."""
        try:
            answered, record = self._ask(lambda: self.cleaner.operation(auth.attempt))
        except _UNCERTAIN:
            self._uncertain()
            return
        if (
            not answered
            or not isinstance(record, controller.CreateRecord)
            or not isinstance(record.status, OperationStatus)
        ):
            return
        if record.status not in (OperationStatus.UNKNOWN, self.s["observed"]):
            self.s["observed"] = record.status.value
            self.s["gone"], self.s["absent"] = [], []
        if isinstance(record.resource, str):
            self._add("made", record.resource)
        self._save()
        self._witness()
        bound = self.channel.sent("bind-operation")  # what was sent is the channel's to keep and deliver
        if self.s["observed"] and (not bound or bound[-1].body.get("status") != self.s["observed"]):
            self.channel.send("bind-operation", {"nonce": auth.nonce, "status": self.s["observed"]})
        # Only a VM proven owned is the attempt's workload: one the record names and the provider
        # shows as something else's, or never showed, is not bound, and the relay starts nothing on it.
        # A cleaner that answers `describe(vm)` names, read with the cleanup credential, what the
        # relay needs of the VM (its private address, its bootstrap key): the VM is bound only once
        # the provider shows it so.
        vms = {e.body.get("vm") for e in self.channel.sent("bind-vm")}
        describe = getattr(self.cleaner, "describe", None)
        for vm in sorted(set(self.s["made"]) & set(self.s["seen"]) - vms):
            body = {"nonce": auth.nonce, "vm": vm}
            if callable(describe):
                answered, said = self._ask_uncertain(functools.partial(describe, vm))
                if not answered or not isinstance(said, dict) or not all(isinstance(v, str) for v in said.values()):
                    continue
                body = {**{str(k): v for k, v in said.items()}, **body}
            self.channel.send("bind-vm", body)

    def _witness(self) -> None:
        """Look up, while it may still be there, each resource the create's record names and this
        reconciler has not seen: one the provider shows as the attempt's, under that identity, is
        seen, so that a later deletion by the controller is confirmed by its absence. A resource
        never seen stays unproven, however absent. One the provider shows under that identity as
        something else's is uncertain ownership, kept whatever a later lookup finds."""
        for ident in sorted(set(self.s["made"]) - {*self.s["seen"], *self.s["gone"], *self.s["absent"]}):
            answered, current = self._ask_uncertain(functools.partial(self.cleaner.lookup, ident))
            if not answered or current is None:
                continue
            if isinstance(current, Resource) and self._owned(current) and current.ident == ident:
                self._shown(ident)
                self._save()
            else:
                self._uncertain()

    @property
    def _settled(self) -> bool:
        made = set(self.s["made"])
        if self.s["observed"] == OperationStatus.REJECTED:
            return True
        return self.s["observed"] == OperationStatus.SUCCEEDED and bool(made) and made <= set(self.s["seen"])

    def _pass(self, now: datetime) -> bool:
        """One reconciliation pass; whether it verified the inventory clean."""
        transient: set[Flag] = set()
        attempt = self.binding.attempt
        answered, listing = self._ask_uncertain(lambda: self.cleaner.list_owned(attempt))
        listed = answered and isinstance(listing, tuple) and all(isinstance(r, Resource) for r in listing)
        mine = [r.ident for r in listing if self._owned(r)] if listed and isinstance(listing, tuple) else []
        foreign = listed and isinstance(listing, tuple) and len(mine) != len(listing)
        if listed:
            self.s["last_enumeration"] = now.isoformat()
            self._shown(*mine)  # one listed again is no longer gone: it is looked up and deleted
        else:
            transient.add(Flag.ENUMERATION_FAILED)
        if foreign:
            self._add("sticky", Flag.OWNERSHIP_UNCERTAIN.value)
        self._save()  # what it showed of the attempt is kept before anything else is asked
        present: dict[str, Resource] = {}
        unread = not listed
        known = {*self.s["seen"], *self.s["deleting"], *self.s["made"]}
        for ident in sorted(known - set(self.s["gone"])):
            answered, current = self._ask_uncertain(functools.partial(self.cleaner.lookup, ident))
            if answered is None:
                continue
            if not answered:
                unread = True
                transient.add(Flag.ENUMERATION_FAILED)
            elif current is None:
                self._add("gone" if ident in self.s["seen"] else "absent", ident)
            elif not self._owned(current) or not isinstance(current, Resource) or current.ident != ident:
                self._add("sticky", Flag.OWNERSHIP_UNCERTAIN.value)  # never deleted
            else:
                self._shown(ident)
                present[ident] = current
        if set(present) & set(self.s["deleting"]):
            transient.add(Flag.DELETION_UNAPPLIED)
        verified = listed and not mine and not foreign and not unread and not present and self._settled
        verified = verified and known <= set(self.s["gone"])
        if foreign:
            present = {}  # nothing is deleted on a listing that is not the attempt's alone
        self._add("deleting", *present)
        self.s["flags"] = sorted(transient)  # this pass's, until it concludes
        self._save()  # the intent, before the deletes are sent
        auth = self.authorization
        for resource in present.values():
            applied = self._applied()  # what the cleaner applies as this delete is sent
            answered, _ = self._ask_uncertain(functools.partial(self.cleaner.delete, resource))  # the next lookup tells
            if answered is True:  # the provider took this reconciler's own delete
                self._add("deleted", resource.ident)
                self._add("applied", *applied)
                self._save()
            if auth is not None:
                self._announce(auth)  # answered or not: what the cleaner's record says was sent
        return bool(verified)

    def _announce(self, auth: expiry.Authorization) -> None:
        """Publish, once each, the deletes the cleaner's record says the provider took (`deletions`)."""
        deletions = getattr(self.cleaner, "deletions", None)
        if not callable(deletions):
            return
        try:
            sent = deletions(auth.attempt)  # the cleaner's own record: no provider call
        except Exception:  # noqa: BLE001 - an unreadable record announces nothing now
            return
        fields = ("resource", "operation", "account")
        told = {tuple(e.body.get(f) for f in fields) for e in self.channel.sent("deleting")}
        for entry in sent if isinstance(sent, tuple) else ():
            said = tuple(entry.get(f) for f in fields) if isinstance(entry, dict) else ()
            if len(said) == len(fields) and all(isinstance(v, str) for v in said) and said not in told:
                told.add(said)
                self.channel.send("deleting", {"nonce": auth.nonce, **dict(zip(fields, said, strict=True))})

    def _ask_uncertain(self, call: Callable[[], object]) -> tuple[bool | None, object]:
        """As `_ask`, with an uncertain ownership flagged and answered as `(None, None)`."""
        try:
            return self._ask(call)
        except _UNCERTAIN:
            self._uncertain()
            return None, None

    def _conclude(self, now: datetime, verified: bool) -> None:
        transient = {Flag(f) for f in self.s["flags"]}
        if verified:
            answered, residual = (
                (False, None)
                if self.charges is None
                else self._ask_uncertain(functools.partial(self.charges.residual, self.binding.attempt))
            )
            if answered and residual is True:
                self._add("sticky", Flag.RESIDUAL_CHARGES.value)
            elif not answered or residual is not False:
                transient.add(Flag.RESIDUAL_CHARGES)  # unknown: not clean, and the owner's past the window
        sticky = {Flag(f) for f in self.s["sticky"]}
        late = now >= datetime.fromisoformat(self.s["due_at"]) + ATTENTION_AFTER
        if not self._settled:
            transient.add(Flag.OPERATION_UNSETTLED)
        if verified and not sticky and not transient:
            result = Result.CLEAN
        elif sticky or (late and transient) or (late and not verified):
            result = Result.ATTENTION
        else:
            result = Result.PENDING
        self.s["flags"] = sorted(sticky | transient)
        self.s["result"] = result.value

    def _publish(self, auth: expiry.Authorization, *, due: bool = False) -> None:
        published = self.channel.sent("reconciled")
        current: dict[str, Any] = {
            "nonce": auth.nonce,
            "result": self.s["result"],
            "flags": self.s["flags"],
            "cause": self.s.get("cause"),
        }
        retired = self._retired()
        if retired:
            current["retired"] = retired
        if len(self.s["applied"]) == 1 and self.s["applied"][0]:
            current["coverage"] = self.s["applied"][0]
        if (due or self.s["due_at"] is not None) and (not published or published[-1].body != current):
            self._save()
            self.channel.send("reconciled", current)

    def _retired(self) -> list[str]:
        """What this reconciler's own delete removed: a delete the cleaner answered (an intent, or a
        delete it refused, is none), then found gone; and, for a cleaner that answers
        `retired(ident)`, one whose deletion it saw end successfully."""
        own = set(self.s["deleted"]) & set(self.s["gone"])
        confirm = getattr(self.cleaner, "retired", None)
        if callable(confirm):
            own = {ident for ident in own if self._confirmed(confirm, ident)}
        return sorted(own)

    @staticmethod
    def _confirmed(confirm: Callable[[str], object], ident: str) -> bool:
        try:
            return confirm(ident) is True
        except Exception:  # noqa: BLE001 - no answer is no proof
            return False

    def status(self) -> dict[str, Any]:
        auth = self.authorization
        return {
            "result": self.s["result"],
            "flags": self.s["flags"],
            "deadline": None if auth is None else auth.deadline.isoformat(),
            "last_enumeration": self.s["last_enumeration"],
        }


# The helper's command.


def build(config_file: Path, clock: Clock, importer: Callable[[str], Any] = importlib.import_module) -> Reconciler:
    """The reconciler a helper configuration describes: the approved plan (its file, refused unless
    it has the approved digest), the cleanup path, the channel as the cleanup role, and the
    provider's cleaner from its trial module."""
    config = channels.load_config(config_file)
    if config.role != channels.CLEANUP:
        raise ValueError("wrong-role")
    section = config.section["cleanup"]
    plan, _ = plans.load(Path(section["plan"]))
    if plan is None or plan.attempt != config.attempt or plan.digest != section["plan_digest"]:
        raise ValueError("plan-changed")
    binding = expiry.Binding.from_plan(plan, config.generation)
    constrained = section.get("constrained_interface", False)
    if type(constrained) is not bool:
        raise TypeError("constrained_interface is true or false")  # never a text that reads as true
    path = expiry.CleanupPath(
        expiry.Mechanism(section["mechanism"]), expiry.IdentityScope(section["identity"]), constrained
    )
    module = controller.load_module(plan.provider, importer)
    cleaner = controller.make_hooks(module, plan, site=config.section).cleaner
    residual = getattr(cleaner, "residual", None)
    return Reconciler(
        config.state,
        binding=binding,
        path=path,
        channel=config.open(),
        controller_key=channels.load_public(config.peers[channels.CONTROLLER]),
        cleaner=cleaner,
        clock=clock,
        charges=_Charges(residual) if callable(residual) else None,
    )


@dataclasses.dataclass(frozen=True)
class _Charges:
    """The provider cleaner's own `residual(attempt)`, as the charge reader."""

    read: Callable[[str], bool]

    def residual(self, attempt: str) -> bool:
        return self.read(attempt)


USAGE = "usage: python -m tools.provider_trials.cleanup {watch | once | status} --config FILE"


def main(
    argv: Sequence[str], clock: Clock | None = None, importer: Callable[[str], Any] = importlib.import_module
) -> int:
    clock = clock or SystemClock()
    match list(argv):
        case [("watch" | "once" | "status") as command, "--config", file]:
            pass
        case _:
            print(USAGE, file=sys.stderr)
            return 2
    try:
        reconciler = build(Path(file), clock, importer)
    except controller.Refused as refusal:
        print(f"error {refusal.diagnostic.code.value} trial", file=sys.stderr)
        return 2
    except channels.MailboxError:  # a lost state is rebuilt from the mailbox, which did not answer
        print("error mailbox-unavailable channel", file=sys.stderr)
        return 2
    except (OSError, KeyError, ValueError, TypeError) as error:
        print(f"error helper-config-invalid {type(error).__name__}", file=sys.stderr)
        return 2
    if command == "status":
        status = reconciler.status()
        flags, enumerated = ",".join(status["flags"]) or "-", status["last_enumeration"] or "-"
        print(
            f"result {status['result']} flags {flags} deadline {status['deadline'] or '-'} last-enumeration {enumerated}"
        )
        return 0
    last = None
    while True:
        result = reconciler.tick()
        if (result, reconciler.flags) != last:
            last = (result, reconciler.flags)
            print(f"reconciled {result.value} {','.join(reconciler.flags) or '-'}", flush=True)
        if command == "once":
            return 0
        clock.sleep(TICK_SECONDS)


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main(sys.argv[1:]))
