"""Arm and verify one attempt's fixed expiry, provider-independently (docs/design/external-coursework-gpus.md,
section 5, "Loss of AWS or a site"; docs/runbooks/provider-trials-expiry.md).

Powering off WSL ends its timers, so a trial may create a GPU only once a cleanup path that runs
without this host is armed and shown to work. That path is a provider-native facility or the
site-local reconciler (`cleanup.py`) on an isolated CPU management host, reached through the
attempt's channel (`channel.py`).

**The binding.** A `Binding` is what the owner approved, known to both ends beforehand: the
attempt, its generation, the plan's digest, the isolated scope and the latest deadline the plan
allows (its absolute expiry). An `Authorization` is the controller's one pre-create guard,
signed as the channel's `arm` message: the binding, a random nonce, its issue time and the fixed
absolute deadline. There is one per attempt: no renewal, no extension.

**`arm`** (on WSL) refuses, before writing anything, a cleanup path that is local-only, or whose
cleanup identity is broader than the attempt's owned resources without a constrained interface
whose scope was demonstrated: that site stays unsupported. It then sends the authorization and
waits, for `ARM_WAIT` at most, for the cleanup path's `armed`, signed with that path's own key
(which WSL does not hold: the channel refuses a peer key that is its own), echoing the nonce and
the deadline, naming a remote mechanism and reporting an enumeration of the scope, showing only
the attempt's, that succeeded after the authorization was issued. Without it, or when it is read
only once the deadline has passed, nothing is armed and the create must not be sent.

**`verify`** (at the cleanup path) accepts an `arm` message only when it is signed by the
controller's key, bound to the binding (attempt, generation, plan, scope), issued within
`PROOF_MAX_AGE` and `CLOCK_SKEW` of now, with a deadline no later than the binding allows and
still ahead (`authorization-expired` for good once it is not), and when no authorization was
accepted before: the same nonce again is a replay, and another deadline an extension. Each refusal
has a fixed `Refusal` code.

`RemoteGuard` adapts this to the controller's `ExpiryGuard`; its `disarm` sends the signed
`cancel`, which makes the cleanup path reconcile at once.
"""

from __future__ import annotations

import dataclasses
import secrets
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from . import channel as channels
from .controller import CLOCK_SKEW, PROOF_MAX_AGE, Clock, ExpiryProof

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from . import plan as plans
    from .channel import Channel, Envelope

ARM_WAIT = timedelta(seconds=50)  # within the controller's GUARD_MAX
POLL_SECONDS = 5


class Mechanism(StrEnum):
    PROVIDER_NATIVE = "provider-native"
    MANAGEMENT_HOST = "management-host"
    LOCAL = "local"  # a watchdog on the operator's host: never enough


REMOTE = frozenset({Mechanism.PROVIDER_NATIVE, Mechanism.MANAGEMENT_HOST})


class IdentityScope(StrEnum):
    OWNED_ONLY = "owned-only"  # may enumerate and retire the attempt's resources, nothing else
    BROAD = "broad"  # the provider's minimum role reaches further


class Code(StrEnum):
    UNSUPPORTED = "cleanup-unsupported"
    NOT_ARMED = "cleanup-not-armed"
    FORGED = "authorization-forged"
    WRONG_ATTEMPT = "authorization-wrong-attempt"
    WRONG_GENERATION = "authorization-wrong-generation"
    WRONG_SCOPE = "authorization-wrong-scope"
    STALE = "authorization-stale"
    EXTENDED = "authorization-extended"
    REPLAYED = "authorization-replayed"
    EXPIRED = "authorization-expired"


class Refusal(Exception):
    def __init__(self, code: Code) -> None:
        super().__init__(code.value)
        self.code = code


@dataclasses.dataclass(frozen=True)
class CleanupPath:
    mechanism: Mechanism
    identity: IdentityScope
    constrained_interface: bool = False  # a constrained cleanup interface whose scope was demonstrated

    @property
    def supported(self) -> bool:
        demonstrated = self.constrained_interface is True  # never a value that merely reads as true
        return self.mechanism in REMOTE and (self.identity == IdentityScope.OWNED_ONLY or demonstrated)


@dataclasses.dataclass(frozen=True)
class Binding:
    attempt: str
    generation: int
    plan_digest: str
    scope: str
    latest_deadline: datetime

    @classmethod
    def from_plan(cls, plan: plans.Plan, generation: int) -> Binding:
        return cls(plan.attempt, generation, plan.digest, plan.scope, plan.expires_at)


@dataclasses.dataclass(frozen=True)
class Authorization:
    attempt: str
    generation: int
    plan_digest: str
    scope: str
    nonce: str
    issued_at: datetime
    deadline: datetime
    sequence: int = 0  # the channel's, once sent or received

    def body(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        del data["sequence"]
        return {**data, "issued_at": self.issued_at.isoformat(), "deadline": self.deadline.isoformat()}

    @classmethod
    def from_envelope(cls, envelope: Envelope) -> Authorization:
        body = envelope.body
        texts = ("attempt", "plan_digest", "scope", "nonce", "issued_at", "deadline")
        if (
            set(body) != {*texts, "generation"}
            or not all(type(body[k]) is str for k in texts)
            or type(body["generation"]) is not int
        ):
            raise Refusal(Code.FORGED)
        try:
            issued, deadline = datetime.fromisoformat(body["issued_at"]), datetime.fromisoformat(body["deadline"])
        except ValueError:
            raise Refusal(Code.FORGED) from None
        if issued.tzinfo is None or deadline.tzinfo is None:
            raise Refusal(Code.FORGED)
        return cls(
            body["attempt"],
            body["generation"],
            body["plan_digest"],
            body["scope"],
            body["nonce"],
            issued,
            deadline,
            envelope.sequence,
        )


def verify(
    envelope: Envelope, *, key: Ed25519PublicKey, binding: Binding, now: datetime, accepted: Authorization | None = None
) -> Authorization:
    """The authorization `envelope` carries, if the cleanup path may hold it now; `Refusal` if not.
    `accepted` is the one already held, if any: nothing replaces it."""
    if envelope.sender != channels.CONTROLLER or envelope.kind != "arm" or not channels.authentic(envelope, key):
        raise Refusal(Code.FORGED)
    auth = Authorization.from_envelope(envelope)
    if auth.attempt != binding.attempt or envelope.attempt != binding.attempt:
        raise Refusal(Code.WRONG_ATTEMPT)
    if auth.generation != binding.generation or envelope.generation != binding.generation:
        raise Refusal(Code.WRONG_GENERATION)
    if (auth.scope, auth.plan_digest) != (binding.scope, binding.plan_digest):
        raise Refusal(Code.WRONG_SCOPE)
    if accepted is not None:
        same = (auth.nonce, auth.sequence) == (accepted.nonce, accepted.sequence)
        raise Refusal(Code.REPLAYED if same or auth.deadline == accepted.deadline else Code.EXTENDED)
    if auth.deadline > binding.latest_deadline:
        raise Refusal(Code.EXTENDED)
    if now >= auth.deadline:
        raise Refusal(Code.EXPIRED)  # for good: an expired attempt is never revived
    if not now - PROOF_MAX_AGE <= auth.issued_at <= now + CLOCK_SKEW or auth.deadline <= auth.issued_at:
        raise Refusal(Code.STALE)
    return auth


def issued_at(envelope: Envelope) -> datetime:
    """When an `arm` message says it was issued; `Refusal` if it is malformed."""
    return Authorization.from_envelope(envelope).issued_at


def acknowledges(envelope: Envelope, auth: Authorization, now: datetime) -> bool:
    """Whether a message the channel accepted from the cleanup path proves it armed for `auth`
    and working: the nonce and deadline echoed, a remote mechanism, and an enumeration of the
    scope that succeeded after the authorization was issued."""
    body = envelope.body
    try:
        enumerated = datetime.fromisoformat(body["enumerated_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        envelope.sender == channels.CLEANUP
        and envelope.kind == "armed"
        and body.get("nonce") == auth.nonce
        and body.get("deadline") == auth.deadline.isoformat()
        and body.get("mechanism") in set(REMOTE)
        and body.get("enumeration") == "ok"
        and enumerated.tzinfo is not None
        and auth.issued_at - CLOCK_SKEW <= enumerated <= now + CLOCK_SKEW
    )


def arm(
    channel: Channel, binding: Binding, path: CleanupPath, deadline: datetime, clock: Clock, wait: timedelta = ARM_WAIT
) -> Authorization:
    """Send the attempt's one authorization and return it once the remote cleanup path proves it
    armed; `Refusal` otherwise, with nothing armed as far as the create is concerned."""
    if not path.supported or channel.role != channels.CONTROLLER:
        raise Refusal(Code.UNSUPPORTED)
    if channel.sent("arm"):
        raise Refusal(Code.REPLAYED)  # one per attempt: no renewal
    if deadline > binding.latest_deadline:
        raise Refusal(Code.EXTENDED)
    issued = clock.now()
    auth = Authorization(
        binding.attempt, binding.generation, binding.plan_digest, binding.scope, secrets.token_hex(16), issued, deadline
    )
    sent = channel.send("arm", auth.body())
    auth = dataclasses.replace(auth, sequence=sent.sequence)
    while True:
        channel.flush()  # an arm the mailbox did not take yet
        now = clock.now()
        if any(acknowledges(e, auth, now) for e in channel.receive(channels.CLEANUP)):
            if clock.now() >= auth.deadline:
                raise Refusal(Code.EXPIRED)  # proven armed too late: nothing may be created on it
            return auth
        if now >= issued + wait:
            raise Refusal(Code.NOT_ARMED)
        clock.sleep(min(POLL_SECONDS, (issued + wait - now).total_seconds()))


def cancel(channel: Channel) -> bool:
    """Ask the cleanup path to reconcile now: signed, and bound to the attempt's authorization.
    There is one cancellation: asked again, it writes what the mailbox did not take yet, the
    same message under the same sequence. Whether it is in the mailbox now."""
    arms = channel.sent("arm")
    if arms and not channel.sent("cancel"):
        channel.send("cancel", {"nonce": arms[0].body["nonce"]})
    return channel.flush() and bool(channel.sent("cancel"))


class RemoteGuard:
    """The controller's `ExpiryGuard`, armed through the channel."""

    def __init__(self, channel: Channel, binding: Binding, path: CleanupPath, clock: Clock) -> None:
        self.channel, self.binding, self.path, self.clock = channel, binding, path, clock

    def arm(self, attempt: str, generation: int, expires_at: datetime) -> ExpiryProof:
        if (attempt, generation) != (self.binding.attempt, self.binding.generation):
            raise Refusal(Code.WRONG_ATTEMPT)
        auth = arm(self.channel, self.binding, self.path, expires_at, self.clock)
        return ExpiryProof(auth.attempt, auth.generation, auth.sequence, auth.issued_at, auth.deadline)

    def disarm(self, attempt: str) -> None:
        if attempt == self.binding.attempt:
            cancel(self.channel)
