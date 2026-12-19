"""The site-local reconciler deletes the attempt's own resources at its expiry without the
controller, survives its own restart, and calls a result clean only once the provider shows it."""

from __future__ import annotations

import dataclasses
import json
import stat
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives import serialization

from provider_trials import channel, cleanup, expiry
from provider_trials.channel import CLEANUP, CONTROLLER
from provider_trials.cleanup import ATTENTION_AFTER, Flag, Result
from provider_trials.journal import OperationStatus

if TYPE_CHECKING:
    from pathlib import Path

Sites = Any  # conftest.Sites: a fixture, not importable by name
START = datetime(2027, 1, 1, tzinfo=UTC)
DEADLINE = START + timedelta(hours=1)  # conftest's


def advance(sites: Sites, until: datetime) -> list[Result]:
    """Let time pass to `until`, the reconciler ticking every 15 seconds: each result it gave."""
    seen = []
    while sites.clock.now() < until:
        sites.clock.sleep(15)
        seen.append(sites.helper.result)
    return seen


def armed(sites: Sites) -> expiry.Authorization:
    sites.start_helper()
    return sites.arm()


def test_with_the_controller_gone_the_attempts_resources_are_deleted_at_the_deadline(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.scope.create("disk-1", made=False)
    # WSL powers off: no cancel and no other message from it from here on.
    assert set(advance(sites, DEADLINE - timedelta(seconds=15))) == {Result.PENDING}
    assert sites.scope.deletes == []
    sites.clock.sleep(15)
    assert sites.helper.result == Result.PENDING  # deletes sent, nothing confirmed yet
    assert sorted(sites.scope.deletes) == ["disk-1", "server-1"]
    sites.clock.sleep(15)
    assert sites.helper.result == Result.CLEAN
    assert set(sites.scope.live) == {"other-1"}  # the unrelated resource is untouched


def test_a_create_that_lands_after_an_empty_inventory_is_caught(sites: Sites) -> None:
    armed(sites)
    sites.scope.status = OperationStatus.PENDING  # the create's reply was lost
    sites.scope.lands = (DEADLINE + timedelta(minutes=5), "server-1")
    assert set(advance(sites, DEADLINE + timedelta(minutes=5) - timedelta(seconds=15))) == {Result.PENDING}
    assert Flag.OPERATION_UNSETTLED in sites.helper.flags  # an empty listing proves nothing yet
    results = advance(sites, DEADLINE + timedelta(minutes=6))
    assert sites.scope.deletes == ["server-1"]
    assert results[-1] == Result.CLEAN and set(results[: results.index(Result.CLEAN)]) == {Result.PENDING}
    assert set(sites.scope.live) == {"other-1"}


def test_a_restarted_reconciler_resumes_from_its_private_state(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.scope.removal["server-1"] = timedelta(minutes=2)
    advance(sites, DEADLINE)
    assert sites.scope.deletes == ["server-1"] and sites.helper.result == Result.PENDING
    folder = sites.root / "helper"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in folder.iterdir())
    sites.start_helper()  # a crash and a restart: a new process on the same folder
    results = advance(sites, DEADLINE + timedelta(minutes=3))
    assert Result.CLEAN in results and Result.ATTENTION not in results
    assert set(sites.scope.live) == {"other-1"}
    assert len(sites.mailbox.names(sites.channel(CONTROLLER).prefix(CONTROLLER))) == 1


def test_a_provider_api_failure_keeps_the_result_pending_then_asks_the_owner(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    advance(sites, DEADLINE - timedelta(seconds=15))
    sites.scope.failing = True
    assert set(advance(sites, DEADLINE + ATTENTION_AFTER - timedelta(seconds=15))) == {Result.PENDING}
    assert Flag.ENUMERATION_FAILED in sites.helper.flags
    advance(sites, DEADLINE + ATTENTION_AFTER + timedelta(seconds=15))
    assert sites.helper.result == Result.ATTENTION and Flag.ENUMERATION_FAILED in sites.helper.flags
    assert sites.scope.deletes == []
    sites.scope.failing = False  # the API recovers: passes go on until it is verified
    assert advance(sites, DEADLINE + ATTENTION_AFTER + timedelta(minutes=1))[-1] == Result.CLEAN
    assert set(sites.scope.live) == {"other-1"}


def test_a_disk_whose_deletion_is_delayed_keeps_the_result_pending(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.scope.create("disk-1", made=False)
    sites.scope.removal["disk-1"] = timedelta(minutes=10)
    pending = advance(sites, DEADLINE + timedelta(minutes=10) - timedelta(seconds=15))
    assert set(pending[-30:]) == {Result.PENDING}
    assert Flag.DELETION_UNAPPLIED in sites.helper.flags and "server-1" not in sites.scope.live
    assert advance(sites, DEADLINE + timedelta(minutes=11))[-1] == Result.CLEAN
    assert set(sites.scope.live) == {"other-1"}


def test_a_listing_that_shows_another_attempts_resource_deletes_nothing(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.scope.leaky = True  # the provider's label filter no longer holds
    advance(sites, DEADLINE + timedelta(minutes=2))
    assert sites.helper.result == Result.ATTENTION and Flag.OWNERSHIP_UNCERTAIN in sites.helper.flags
    assert sites.scope.deletes == [] and set(sites.scope.live) == {"other-1", "server-1"}


@pytest.mark.parametrize("charges", ["accruing", "unreadable"])
def test_residual_or_unknown_charges_are_the_owners(sites: Sites, charges: str) -> None:
    sites.charges = type("Charges", (), {"residual": lambda self, attempt: True})() if charges == "accruing" else None
    armed(sites)
    sites.scope.create("server-1")
    advance(sites, DEADLINE + timedelta(minutes=1))
    assert sites.helper.result == (Result.ATTENTION if charges == "accruing" else Result.PENDING)
    advance(sites, DEADLINE + ATTENTION_AFTER + timedelta(seconds=15))
    assert sites.helper.result == Result.ATTENTION and Flag.RESIDUAL_CHARGES in sites.helper.flags


@pytest.mark.parametrize(("api", "state"), [("answers", "kept"), ("fails", "kept"), ("answers", "lost")])
def test_after_expiry_reconciliation_neither_restores_launch_nor_moves_the_deadline(
    sites: Sites, api: str, state: str
) -> None:
    auth = armed(sites)
    sites.scope.create("server-1")
    sites.clock.others[:] = []  # the helper is down through the deadline
    sites.clock.sleep((DEADLINE + timedelta(hours=3) - sites.clock.now()).total_seconds())
    sites.scope.failing = api == "fails"
    helper = sites.start_helper(folder=sites.root / "rebuilt" if state == "lost" else None)
    advance(sites, sites.clock.now() + ATTENTION_AFTER + timedelta(minutes=1))
    assert helper.result == (Result.CLEAN if api == "answers" else Result.ATTENTION)
    assert set(sites.scope.live) == ({"other-1"} if api == "answers" else {"other-1", "server-1"})
    armed_messages = [e for e in sites.channel(CONTROLLER).receive(CLEANUP) if e.kind == "armed"]
    assert len(armed_messages) == 1  # the expired authorization was never acknowledged again
    # The controller asks again, for a later deadline: refused, and the deadline stays.
    wsl = sites.channel(CONTROLLER)
    with pytest.raises(expiry.Refusal):
        expiry.arm(
            wsl,
            sites.binding,
            expiry.CleanupPath(expiry.Mechanism.MANAGEMENT_HOST, expiry.IdentityScope.OWNED_ONLY),
            DEADLINE + timedelta(hours=5),
            sites.clock,
        )
    renewal = dataclasses.replace(
        auth, nonce="ef" * 16, issued_at=sites.clock.now(), deadline=DEADLINE + timedelta(hours=5)
    )
    wsl.send("arm", renewal.body())
    sites.clock.sleep(15)
    assert helper.status()["deadline"] == DEADLINE.isoformat() and helper.authorization == auth
    assert expiry.Code.EXTENDED.value in helper.s["refusals"]
    # The original authorization is expired for good, and the cleanup path cannot sign another.
    with pytest.raises(expiry.Refusal, match=expiry.Code.EXPIRED.value):
        expiry.verify(
            wsl.sent("arm")[0], key=sites.keys[CONTROLLER].public_key(), binding=sites.binding, now=sites.clock.now()
        )
    with pytest.raises(PermissionError):
        helper.channel.send("arm", renewal.body())
    published = [e.body for e in wsl.receive(CLEANUP) if e.kind == "reconciled"]
    assert published and all(set(body) == {"nonce", "result", "flags"} for body in published)


def test_only_a_cancellation_of_this_authorization_reconciles_before_the_deadline(sites: Sites) -> None:
    auth = armed(sites)
    sites.scope.create("server-1")
    wsl = sites.channel(CONTROLLER)
    wsl.send("cancel", {"nonce": "00" * 16})  # signed, but not for this authorization
    advance(sites, START + timedelta(minutes=5))
    assert sites.scope.deletes == []
    wsl.send("cancel", {"nonce": auth.nonce})
    assert advance(sites, START + timedelta(minutes=6))[-1] == Result.CLEAN
    assert sites.helper.status()["deadline"] == DEADLINE.isoformat() and set(sites.scope.live) == {"other-1"}


def test_the_helper_command_runs_from_its_configuration_and_fails_closed_without_a_cleaner(
    sites: Sites, bench: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = ["[trial]"] + [
        f"{k} = {v.isoformat() if isinstance(v, datetime) else json.dumps(v)}"
        for k, v in bench.plan.items()
        if k != "charges"
    ]
    plan = tmp_path / "plan.toml"
    plan.write_text(
        "\n".join([*lines, "[trial.charges]", *(f"{k} = {v}" for k, v in bench.plan["charges"].items())]) + "\n"
    )
    key = tmp_path / "cleanup.pem"
    key.write_bytes(
        sites.keys[CLEANUP].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    key.chmod(0o600)

    def configure(digest: str) -> Path:
        config = tmp_path / "helper.toml"
        config.write_text(
            f'[channel]\nrole = "cleanup"\nattempt = "attempt-0001"\ngeneration = 1\nstate = "{sites.root / "helper"}"\n'
            f'signing_key = "{key}"\n[channel.peers]\ncontroller = "{channel.public_text(sites.keys[CONTROLLER].public_key())}"\n'
            f'[mailbox]\ndirectory = "{sites.mailbox.root}"\n[cleanup]\nplan = "{plan}"\nplan_digest = "{digest}"\n'
            'mechanism = "management-host"\nidentity = "owned-only"\n'
        )
        config.chmod(0o600)
        return config

    config = configure(sites.binding.plan_digest)
    assert cleanup.main(["once", "--config", str(config)], sites.clock, importer=bench.importer) == 0
    assert cleanup.main(["status", "--config", str(config)], sites.clock, importer=bench.importer) == 0
    assert capsys.readouterr().out == "reconciled pending -\nresult pending flags - deadline - last-enumeration -\n"

    def missing(name: str) -> Any:
        raise ImportError(name)

    assert cleanup.main(["once", "--config", str(config)], sites.clock, importer=missing) == 2
    assert (
        cleanup.main(["once", "--config", str(configure("sha256:" + "f" * 64))], sites.clock, importer=bench.importer)
        == 2
    )
    assert capsys.readouterr().err == "error trial-unavailable trial\nerror helper-config-invalid ValueError\n"
