"""A trial's one expiry is armed only through a remote cleanup path that proves itself, and the
cleanup path holds only the one authorization the controller signed for this attempt."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from provider_trials import controller, expiry
from provider_trials import plan as plans
from provider_trials.channel import CLEANUP, CONTROLLER, Envelope, seal
from provider_trials.expiry import Authorization, CleanupPath, Code, IdentityScope, Mechanism, Refusal

Sites = Any  # conftest.Sites: a fixture, not importable by name
START = datetime(2027, 1, 1, tzinfo=UTC)  # where the clock starts
DEADLINE = START + timedelta(hours=1)
ATTEMPT = "attempt-0001"  # the bench plan's
REMOTE = CleanupPath(Mechanism.MANAGEMENT_HOST, IdentityScope.OWNED_ONLY)
NONCE = "ab" * 16


def envelope(sites: Sites, signer: Ed25519PrivateKey | None = None, sequence: int = 1, **changes: Any) -> Envelope:
    b = sites.binding
    auth = Authorization(b.attempt, b.generation, b.plan_digest, b.scope, NONCE, START, DEADLINE)
    body = dataclasses.replace(auth, **changes).body()
    return seal(Envelope(b.attempt, b.generation, CONTROLLER, sequence, "arm", body), signer or sites.keys[CONTROLLER])


def check(sites: Sites, sent: Envelope, accepted: Authorization | None = None, now: Any = START) -> Authorization:
    return expiry.verify(
        sent, key=sites.keys[CONTROLLER].public_key(), binding=sites.binding, now=now, accepted=accepted
    )


def test_the_controllers_authorization_for_this_attempt_verifies(sites: Sites) -> None:
    auth = check(sites, envelope(sites))
    assert (auth.attempt, auth.nonce, auth.deadline) == (ATTEMPT, NONCE, DEADLINE)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"signer": Ed25519PrivateKey.generate()}, Code.FORGED),
        ({"issued_at": START - timedelta(minutes=10)}, Code.STALE),
        ({"issued_at": START + timedelta(minutes=5)}, Code.STALE),
        ({"scope": "another-project"}, Code.WRONG_SCOPE),
        ({"plan_digest": "sha256:" + "f" * 64}, Code.WRONG_SCOPE),
        ({"generation": 2}, Code.WRONG_GENERATION),
        ({"attempt": "attempt-0002"}, Code.WRONG_ATTEMPT),
        ({"deadline": START + timedelta(days=2)}, Code.EXTENDED),
    ],
)
def test_an_authorization_that_is_not_this_attempts_or_not_fresh_is_refused(
    sites: Sites, change: dict[str, Any], code: Code
) -> None:
    with pytest.raises(Refusal) as refused:
        check(sites, envelope(sites, **change))
    assert refused.value.code == code


def test_a_tampered_body_breaks_the_signature(sites: Sites) -> None:
    sent = envelope(sites)
    tampered = dataclasses.replace(sent, body={**sent.body, "deadline": (DEADLINE + timedelta(hours=1)).isoformat()})
    with pytest.raises(Refusal, match=Code.FORGED.value):
        check(sites, tampered)


def test_once_held_an_authorization_is_never_replayed_extended_or_revived(sites: Sites) -> None:
    held = check(sites, envelope(sites))
    later = START + timedelta(minutes=1)
    with pytest.raises(Refusal, match=Code.REPLAYED.value):
        check(sites, envelope(sites), accepted=held, now=later)
    extended = envelope(sites, sequence=2, nonce="cd" * 16, issued_at=later, deadline=DEADLINE + timedelta(hours=1))
    with pytest.raises(Refusal, match=Code.EXTENDED.value):
        check(sites, extended, accepted=held, now=later)
    renewed = envelope(sites, sequence=2, nonce="cd" * 16, issued_at=later)
    with pytest.raises(Refusal, match=Code.REPLAYED.value):
        check(sites, renewed, accepted=held, now=later)
    late = envelope(sites, issued_at=DEADLINE - timedelta(seconds=10))
    with pytest.raises(Refusal, match=Code.EXPIRED.value):
        check(sites, late, now=DEADLINE)


@pytest.mark.parametrize(
    "path",
    [
        CleanupPath(Mechanism.LOCAL, IdentityScope.OWNED_ONLY),
        CleanupPath(Mechanism.MANAGEMENT_HOST, IdentityScope.BROAD),
        CleanupPath(Mechanism.PROVIDER_NATIVE, IdentityScope.BROAD, constrained_interface=False),
    ],
)
def test_a_local_watchdog_or_a_broad_cleanup_identity_is_unsupported(sites: Sites, path: CleanupPath) -> None:
    with pytest.raises(Refusal, match=Code.UNSUPPORTED.value):
        expiry.arm(sites.channel(CONTROLLER), sites.binding, path, DEADLINE, sites.clock)
    assert sites.mailbox.names(f"{ATTEMPT}/g1/{CONTROLLER}/") == ()  # nothing was sent


def test_a_timer_on_this_host_alone_arms_nothing(sites: Sites) -> None:
    with pytest.raises(Refusal, match=Code.NOT_ARMED.value):
        sites.arm()  # nobody at the site answers


def test_an_acknowledgement_this_host_signed_arms_nothing(sites: Sites) -> None:
    """A watchdog on this host writes "armed" in the cleanup path's place, with a key it holds."""
    local = Ed25519PrivateKey.generate()
    wsl = sites.channel(CONTROLLER)

    def watchdog() -> None:
        sent = wsl.sent("arm")
        if sent and not sites.mailbox.names(wsl.prefix(CLEANUP)):
            now = sites.clock.now().isoformat()
            body = {
                "nonce": sent[0].body["nonce"],
                "deadline": DEADLINE.isoformat(),
                "mechanism": "management-host",
                "enumeration": "ok",
                "enumerated_at": now,
            }
            sites.mailbox.put(
                wsl.prefix(CLEANUP) + "00000001.json",
                seal(Envelope(ATTEMPT, 1, CLEANUP, 1, "armed", body), local).to_bytes(),
            )

    sites.clock.others[:] = [watchdog]
    with pytest.raises(Refusal, match=Code.NOT_ARMED.value):
        expiry.arm(wsl, sites.binding, REMOTE, DEADLINE, sites.clock)
    assert sites.mailbox.names(wsl.prefix(CLEANUP))  # it was there, and did not count


@pytest.mark.parametrize("failure", ["local", "enumeration"])
def test_a_cleanup_path_that_is_local_or_cannot_enumerate_arms_nothing(sites: Sites, failure: str) -> None:
    sites.scope.failing = failure == "enumeration"
    sites.start_helper(CleanupPath(Mechanism.LOCAL, IdentityScope.OWNED_ONLY) if failure == "local" else REMOTE)
    with pytest.raises(Refusal, match=Code.NOT_ARMED.value):
        sites.arm()


def test_an_armed_remote_guard_gives_the_controller_proof_it_admits_once(sites: Sites, bench: Any) -> None:
    sites.start_helper()
    plan, _ = plans.parse_table(bench.plan)
    assert plan is not None
    guard = expiry.RemoteGuard(
        sites.channel(CONTROLLER),
        sites.binding,
        expiry.CleanupPath(Mechanism.PROVIDER_NATIVE, IdentityScope.BROAD, True),
        sites.clock,
    )
    proof = guard.arm(ATTEMPT, controller.GENERATION, DEADLINE)
    assert controller.proof_checks(plan, proof, sites.clock.now(), DEADLINE - timedelta(minutes=20)) == []
    with pytest.raises(Refusal, match=Code.REPLAYED.value):
        guard.arm(ATTEMPT, controller.GENERATION, DEADLINE + timedelta(minutes=5))
    guard.disarm(ATTEMPT)
    assert [e.kind for e in sites.channel(CONTROLLER).sent("cancel")] == ["cancel"]


def test_a_health_check_that_shows_another_attempts_resource_arms_nothing(sites: Sites) -> None:
    sites.scope.leaky = True  # the scope's isolation boundary does not hold
    sites.start_helper()
    with pytest.raises(Refusal, match=Code.NOT_ARMED.value):
        sites.arm()
    assert sites.helper.status()["flags"] == ["ownership-uncertain"]  # and the owner is told at once


def test_a_cleanup_key_that_is_the_controllers_own_is_refused(sites: Sites) -> None:
    sites.keys[CLEANUP] = sites.keys[CONTROLLER]
    with pytest.raises(ValueError, match="own key"):
        sites.channel(CONTROLLER)
    with pytest.raises(ValueError, match="own key"):
        sites.start_helper()


def test_an_acknowledgement_read_after_the_deadline_arms_nothing(sites: Sites) -> None:
    sites.start_helper()
    deadline = START + timedelta(seconds=8)
    sites.clock.others.append(lambda: setattr(sites.clock, "moment", sites.clock.now() + timedelta(seconds=5)))
    with pytest.raises(Refusal, match=Code.EXPIRED.value):
        sites.arm(deadline)  # acknowledged at 5 seconds, read at 10
