"""The site-local reconciler deletes the attempt's own resources at its expiry without the
controller, survives its own restart, and calls a result clean only once the provider shows it."""

from __future__ import annotations

import dataclasses
import stat
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from http.client import IncompleteRead
from typing import Any

import pytest

from provider_trials import channel, cleanup, controller, expiry
from provider_trials.channel import CLEANUP, CONTROLLER, MailboxError
from provider_trials.cleanup import ATTENTION_AFTER, Flag, Result
from provider_trials.journal import OperationStatus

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


def test_a_create_that_succeeds_after_its_resource_looked_gone_is_never_behind_a_clean_result(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.scope.status = OperationStatus.PENDING  # shown while its create is still pending
    sites.clock.sleep(15)
    del sites.scope.live["server-1"]  # and no longer shown when the deadline comes
    advance(sites, DEADLINE)
    assert sites.helper.result == Result.PENDING and sites.scope.deletes == []
    sites.scope.create("server-1")  # the create ends: it succeeded, and what it made is there
    with monkeypatch.context() as patch:
        patch.setattr(sites.scope, "list_owned", lambda attempt: ())  # the listing is late
        sites.clock.sleep(15)
    assert sites.helper.result == Result.PENDING  # the absence found while it was pending proves nothing now
    assert sites.scope.deletes == ["server-1"]
    assert advance(sites, DEADLINE + timedelta(minutes=1))[-1] == Result.CLEAN
    assert set(sites.scope.live) == {"other-1"}
    published = [e.body["result"] for e in sites.channel(CONTROLLER).receive(CLEANUP) if e.kind == "reconciled"]
    assert published.count("clean") == 1 and published[-1] == "clean"


def test_a_resource_listed_again_after_it_was_confirmed_gone_is_deleted_again(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.scope.status = OperationStatus.PENDING
    advance(sites, DEADLINE + timedelta(seconds=15))
    assert sites.scope.deletes == ["server-1"] and "server-1" not in sites.scope.live
    sites.scope.live["server-1"] = controller.Resource("server-1", sites.scope.scope, "attempt-0001")
    advance(sites, DEADLINE + timedelta(seconds=45))  # the create's record says nothing new
    assert sites.scope.deletes == ["server-1", "server-1"] and sites.helper.result == Result.PENDING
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


def test_an_identity_shown_as_another_attempts_before_the_deadline_stays_the_owners(sites: Sites) -> None:
    armed(sites)
    sites.scope.status, sites.scope.made = OperationStatus.SUCCEEDED, "server-1"  # the create's record names it,
    sites.scope.live["server-1"] = controller.Resource("server-1", sites.scope.scope, "another-attempt")  # not ours
    sites.clock.sleep(15)
    assert sites.helper.result == Result.ATTENTION and sites.helper.flags == (Flag.OWNERSHIP_UNCERTAIN,)
    published = [e.body for e in sites.channel(CONTROLLER).receive(CLEANUP) if e.kind == "reconciled"]
    assert [(body["result"], body["flags"]) for body in published] == [("attention", ["ownership-uncertain"])]
    del sites.scope.live["server-1"]  # it is gone when the deadline comes: what was seen is still kept
    sites.start_helper()
    advance(sites, DEADLINE + timedelta(minutes=1))
    assert sites.helper.result == Result.ATTENTION and Flag.OWNERSHIP_UNCERTAIN in sites.helper.flags
    assert sites.scope.deletes == [] and set(sites.scope.live) == {"other-1"}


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
    assert published and all(
        {"nonce", "result", "flags", "cause"} <= set(body) <= {"nonce", "result", "flags", "cause", "retired"}
        for body in published
    )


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
    published = [e.body for e in wsl.receive(CLEANUP) if e.kind == "reconciled"]
    assert published[-1]["cause"] == "cancel"  # never mistaken for an expiry


def test_an_armed_helper_deletes_at_the_deadline_while_the_mailbox_is_down_and_delivers_later(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.clock.others[:] = []  # the helper is down when the create's record appears
    sites.clock.sleep((DEADLINE - sites.clock.now()).total_seconds())

    def offline(name: str, data: bytes) -> None:
        raise MailboxError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(sites.mailbox, "put", offline)
        for _ in range(3):  # restarted each time, and each time nothing it sends is taken
            sites.start_helper().tick()
            sites.clock.others[:] = []
            sites.clock.sleep(15)
        assert sites.scope.deletes == ["server-1"] and sites.helper.result == Result.CLEAN
    sites.start_helper()
    sites.clock.sleep(15)
    reports = sites.channel(CONTROLLER).receive(CLEANUP)
    assert [e.kind for e in reports] == ["armed", "bind-operation", "bind-vm", "reconciled", "reconciled"]
    assert [e.body["result"] for e in reports if e.kind == "reconciled"] == ["pending", "clean"]
    # Its own deletion, due by the deadline alone: what an independent expiry rehearsal must show.
    assert (reports[-1].body["cause"], reports[-1].body["retired"]) == ("deadline", ["server-1"])
    assert set(sites.scope.live) == {"other-1"}


def test_a_helper_restarted_with_an_unsupported_path_deletes_nothing_until_a_supported_one_runs(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    broad = expiry.CleanupPath(expiry.Mechanism.MANAGEMENT_HOST, expiry.IdentityScope.BROAD)
    sites.start_helper(broad)
    advance(sites, DEADLINE + timedelta(minutes=1))
    assert sites.scope.deletes == [] and sites.helper.result == Result.ATTENTION
    assert Flag.CLEANUP_UNSUPPORTED in sites.helper.flags
    sites.start_helper()  # the owner restores the owned-only cleanup path
    assert advance(sites, DEADLINE + timedelta(minutes=2))[-1] == Result.CLEAN
    assert set(sites.scope.live) == {"other-1"}


def test_a_cancellation_kept_through_a_mailbox_outage_is_delivered_when_asked_again(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    armed(sites)
    sites.scope.create("server-1")

    def offline(name: str, data: bytes) -> None:
        raise MailboxError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(sites.mailbox, "put", offline)
        assert expiry.cancel(sites.channel(CONTROLLER)) is False
    assert expiry.cancel(sites.channel(CONTROLLER)) is True  # WSL restarted, and asks again
    assert advance(sites, START + timedelta(minutes=2))[-1] == Result.CLEAN
    assert sites.scope.deletes == ["server-1"]
    wsl = sites.channel(CONTROLLER)
    assert [e.kind for e in wsl.sent("arm") + wsl.sent("cancel")] == ["arm", "cancel"]


def test_a_clean_result_saved_before_its_publication_is_published_after_a_restart(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    armed(sites)
    helper = sites.helper
    sites.scope.create("server-1")
    advance(sites, DEADLINE)
    assert helper.result == Result.PENDING
    send = helper.channel.send

    def crash(kind: str, body: dict[str, Any]) -> channel.Envelope:
        if kind == "reconciled" and body["result"] == "clean":
            raise controller.Crash
        return send(kind, body)

    monkeypatch.setattr(helper.channel, "send", crash)
    with pytest.raises(controller.Crash):
        sites.clock.sleep(15)
    assert helper.result == Result.CLEAN
    sites.start_helper()
    sites.clock.sleep(15)
    published = [e.body["result"] for e in sites.channel(CONTROLLER).receive(CLEANUP) if e.kind == "reconciled"]
    assert published[-1] == "clean"


def test_a_mailbox_whose_answers_break_off_does_not_stop_cleanup_at_expiry(sites: Sites) -> None:
    armed(sites)
    sites.scope.create("server-1")
    sites.clock.others[:] = []
    sites.clock.sleep((DEADLINE - sites.clock.now()).total_seconds())

    class BrokenOff:
        status = 200

        def read(self) -> bytes:
            raise IncompleteRead(b"")

    for _ in range(2):
        helper = sites.start_helper()
        helper.channel.mailbox = channel.ObjectStoreMailbox(
            "https://objects.example.com", "region-1", "bucket", ("id", "secret"), lambda r, t: nullcontext(BrokenOff())
        )
        helper.tick()
    assert sites.scope.deletes == ["server-1"] and set(sites.scope.live) == {"other-1"}


def test_after_the_controller_deletes_its_own_server_the_helper_confirms_it_clean(
    sites: Sites, bench: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.clock = bench.cloud.clock = sites.clock
    bench.cloud.residual = lambda attempt: False
    config = sites.configure(CLEANUP, "cleanup", 'mechanism = "management-host"\nidentity = "owned-only"')
    helper = cleanup.build(config, sites.clock, bench.importer)
    sites.clock.others[:] = [helper.tick]
    guard = expiry.RemoteGuard(sites.channel(CONTROLLER), sites.binding, helper.path, sites.clock)
    hooks = bench.cloud.hooks
    monkeypatch.setattr(bench.cloud, "hooks", lambda plan: dataclasses.replace(hooks(plan), guard=guard))
    bench.approve()
    report = bench.run()  # the whole trial on WSL: create, check, delete, confirm, cancel
    assert report.summary is not None and report.summary.deleted == 1 and not bench.cloud.live
    sites.clock.sleep(60)
    assert helper.result == Result.CLEAN, helper.status()


@pytest.mark.parametrize("residual", ["answered", "missing"])
def test_a_configured_helper_is_clean_only_once_the_providers_cleaner_shows_no_residual_charge(
    sites: Sites, bench: Any, residual: str
) -> None:
    bench.cloud.clock = sites.clock
    if residual == "answered":
        bench.cloud.residual = lambda attempt: False  # the trial module's cleaner reads the bill
    config = sites.configure(CLEANUP, "cleanup", 'mechanism = "management-host"\nidentity = "owned-only"')
    helper = cleanup.build(config, sites.clock, bench.importer)
    sites.clock.others[:] = [helper.tick]
    sites.arm()
    bench.cloud._make(sites.binding.attempt)
    sites.clock.sleep((DEADLINE - sites.clock.now()).total_seconds())
    sites.clock.sleep(15)
    assert "server-1" not in bench.cloud.live
    assert helper.result == (Result.CLEAN if residual == "answered" else Result.PENDING)
    assert (Flag.RESIDUAL_CHARGES in helper.flags) == (residual == "missing")


def test_the_helper_command_runs_from_its_configuration_and_fails_closed(
    sites: Sites, bench: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(lines: str = 'identity = "owned-only"', importer: Any = bench.importer, **digest: str) -> int:
        config = sites.configure(CLEANUP, "cleanup", f'mechanism = "management-host"\n{lines}', **digest)
        return cleanup.main(["once", "--config", str(config)], sites.clock, importer=importer)

    assert run() == 0
    config = sites.root / "site-cleanup" / "site.toml"
    assert cleanup.main(["status", "--config", str(config)], sites.clock, importer=bench.importer) == 0
    assert capsys.readouterr().out == "reconciled pending -\nresult pending flags - deadline - last-enumeration -\n"

    def missing(name: str) -> Any:
        raise ImportError(name)

    assert run(importer=missing) == 2
    assert run(digest="sha256:" + "f" * 64) == 2
    assert run('identity = "broad"\nconstrained_interface = "false"') == 2  # a text is never a demonstration
    assert capsys.readouterr().err == (
        "error trial-unavailable trial\nerror helper-config-invalid ValueError\nerror helper-config-invalid TypeError\n"
    )
