"""The journal admits one attempt at a time across both providers, consumes each approval once,
and never reads as clean while something the attempt created may still exist. The provider and
time are fakes (`conftest.Bench`)."""

from __future__ import annotations

import json
import threading
from datetime import timedelta
from typing import Any

import pytest

from provider_trials.controller import CLEANUP_MAX, AccessExpired, Crash, CreateRecord, Resource
from provider_trials.journal import CLEAN, Journal, JournalError, OperationStatus, Phase
from provider_trials.results import Code, Outcome, Provider

Bench = Any  # conftest.Bench: a fixture, not importable by name


def _codes(report: Any) -> list[Code]:
    return [d.code for d in report.diagnostics]


def test_concurrent_runs_for_both_providers_create_once(bench: Bench) -> None:
    bench.approve(provider="upcloud", attempt="attempt-0001")
    bench.approve(provider="nebius", attempt="attempt-0002")
    refused = threading.Event()
    for cloud in bench.clouds.values():  # whoever creates waits there until the other has been refused
        cloud.on["create"] = lambda: refused.wait(10)
    gate, reports = threading.Barrier(2), {}

    def caller(provider: str) -> None:
        gate.wait()
        reports[provider] = bench.run(provider, journal=Journal(bench.state))  # its own descriptors
        if reports[provider].summary is None:
            refused.set()

    threads = [threading.Thread(target=caller, args=(p,)) for p in ("upcloud", "nebius")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert bench.creates == 1
    loser = next(r for r in reports.values() if r.summary is None)
    assert _codes(loser)[0] in (Code.ATTEMPT_OUTSTANDING, Code.ATTEMPT_BUSY)


def test_a_consumed_approval_is_never_replayed(bench: Bench) -> None:
    bench.approve()
    assert bench.run().trial.phase == Phase.DELETED
    assert _codes(bench.run()) == [Code.APPROVAL_MISSING]
    with pytest.raises(JournalError) as again:  # the same attempt identity cannot be approved twice
        bench.approve()
    assert again.value.code == Code.APPROVAL_AMBIGUOUS
    assert bench.creates == 1


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_a_lost_journal_refuses_creates_until_reconciled_against_the_provider(bench: Bench, damage: str) -> None:
    ref = bench.approve().ref
    bench.cloud.on["ready"] = lambda: (_ for _ in ()).throw(Crash())
    with pytest.raises(Crash):
        bench.run()
    bench.cloud.on.clear()
    path = bench.state / "trials" / "journal.json"
    if damage == "missing":
        path.unlink()
    else:
        path.write_text("{not json")
    for attempt in (lambda: bench.run(), lambda: bench.run("nebius")):
        assert _codes(attempt()) == [Code.JOURNAL_DAMAGED]
    with pytest.raises(JournalError):
        bench.journal.get(ref)  # no status, so never a clean one
    with pytest.raises(JournalError):
        bench.approve(attempt="attempt-0002")
    assert bench.creates == 1 and bench.cloud.live  # the server the lost journal knew is still there
    if damage == "corrupt":
        assert path.read_text() == "{not json"  # kept as it was
    # The operator's resolution after checking the provider's records reopens the journal; the
    # site's own check still refuses while something of the lost attempt is in the scope.
    bench.journal.recover_after_loss(ref, bench.clock.now())
    assert bench.journal.get(ref).phase == Phase.RESOLVED
    assert damage == "missing" or list((bench.state / "trials").glob("journal.json.damaged-*"))
    bench.approve(attempt="attempt-0002")
    assert _codes(bench.run()) == [Code.SCOPE_UNSAFE]
    assert bench.creates == 1


def test_a_fresh_state_folder_is_empty_not_damaged(bench: Bench) -> None:
    assert _codes(bench.run()) == [Code.APPROVAL_MISSING]
    assert not bench.journal.damaged()


# A crash around dispatch: before the marker, after it but before the call reached the provider,
# and after the provider created the server but before its reply was journaled.
CRASHES = {
    "before the marker": ("arm", Phase.CONSUMED, Phase.CANCELLED_BEFORE_DISPATCH, 0),
    "after the marker": ("create", Phase.SUBMITTING, Phase.UNRESOLVED, 0),
    "after the create": ("create:after", Phase.SUBMITTING, Phase.DELETED, 1),
}


@pytest.mark.parametrize(("hook", "left", "ended", "creates"), CRASHES.values(), ids=CRASHES.keys())
def test_a_crash_around_dispatch_never_creates_twice(bench: Bench, hook: str, left: Phase, ended: Phase, creates: int) -> None:
    ref = bench.approve().ref
    bench.approve(provider="nebius", attempt="attempt-0002")
    bench.cloud.on[hook] = lambda: (_ for _ in ()).throw(Crash())
    with pytest.raises(Crash):
        bench.run()
    bench.cloud.on.clear()
    assert bench.journal.get(ref).phase == left
    assert _codes(bench.run()) == [Code.ATTEMPT_OUTSTANDING]
    assert _codes(bench.run("nebius")) == [Code.ATTEMPT_OUTSTANDING]
    assert bench.reconcile(ref).phase == ended
    assert bench.creates == creates
    assert (ended in CLEAN) == (not bench.journal.get(ref).outstanding)


def test_a_lost_reply_stays_unresolved_through_timeouts_and_empty_lists(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.approve(provider="nebius", attempt="attempt-0002", expires_at=bench.clock.now() + timedelta(days=10))
    bench.cloud.create_mode = "vanish"  # no record of the create, and nothing listed
    report = bench.run()
    assert report.summary.outcome == Outcome.CLEANUP_PENDING
    for _ in range(3):
        bench.clock.sleep(24 * 3600)
        assert bench.reconcile(ref).phase == Phase.UNRESOLVED
    assert bench.cloud.calls.count("list") > 3 and not bench.cloud.live
    assert _codes(bench.run("nebius")) == [Code.ATTEMPT_OUTSTANDING]
    assert bench.creates == 1
    # Only the operator's resolution, after checking the provider's records, releases it.
    bench.journal.resolve(ref, bench.clock.now())
    assert bench.run("nebius").trial.phase == Phase.DELETED


def test_empty_lists_never_conclude_a_create_not_known_to_have_ended_or_never_seen(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.journal.consume(Provider.UPCLOUD, bench.clock.now())
    bench.journal.advance(ref, Phase.SUBMITTING, bench.clock.now())
    # No record, still pending, or succeeded with nothing of it ever shown: an empty list proves nothing.
    for status in (OperationStatus.UNKNOWN, OperationStatus.PENDING, OperationStatus.SUCCEEDED):
        bench.journal.observe(ref, operation=status, listed=[])
        assert bench.journal.conclude(ref, bench.clock.now()).phase == Phase.SUBMITTING


@pytest.mark.parametrize("record", [None, OperationStatus.UNKNOWN], ids=["never asked", "unreadable"])
def test_a_resource_confirmed_gone_never_concludes_a_create_whose_record_never_said_it_ended(bench: Bench, record: Any) -> None:
    ref = bench.approve().ref
    now = bench.clock.now()
    bench.journal.consume(Provider.UPCLOUD, now)
    bench.journal.advance(ref, Phase.SUBMITTING, now)
    bench.journal.advance(ref, Phase.CREATED, now, resource="server-1")  # the reply named it
    bench.journal.advance(ref, Phase.CLEANUP_PENDING, now)
    bench.journal.observe(ref, operation=record, listed=["server-1"])
    bench.journal.observe(ref, absent=["server-1"])
    bench.journal.observe(ref, operation=record, listed=[])
    assert bench.journal.conclude(ref, now).phase == Phase.CLEANUP_PENDING
    bench.journal.observe(ref, operation=OperationStatus.SUCCEEDED, listed=[])
    bench.journal.observe(ref, absent=["server-1"])  # asked again after the record changed
    assert bench.journal.conclude(ref, now).phase == Phase.DELETED


def test_an_absence_recorded_while_the_create_was_pending_is_confirmed_again_once_it_ended(bench: Bench) -> None:
    ref = bench.approve().ref
    now = bench.clock.now()
    bench.journal.consume(Provider.UPCLOUD, now)
    bench.journal.advance(ref, Phase.SUBMITTING, now)
    bench.journal.observe(ref, operation=OperationStatus.PENDING, listed=["server-1"])
    assert bench.journal.observe(ref, absent=["server-1"]).gone == ("server-1",)
    # The create ends: what was found gone before that may have come back with it.
    assert bench.journal.observe(ref, operation=OperationStatus.SUCCEEDED, made="server-1", listed=[]).gone == ()
    assert bench.journal.conclude(ref, now).phase == Phase.SUBMITTING
    bench.journal.observe(ref, absent=["server-1"])
    assert bench.journal.conclude(ref, now).phase == Phase.DELETED


@pytest.mark.parametrize("late", [timedelta(minutes=5), CLEANUP_MAX + timedelta(minutes=5)], ids=["in the window", "after it"])
def test_a_late_success_is_deleted_never_recreated(bench: Bench, late: timedelta) -> None:
    ref = bench.approve().ref
    bench.cloud.create_mode, bench.cloud.late_after = "lose", late.total_seconds()
    report = bench.run()
    trial = bench.journal.get(ref)
    if trial.outstanding:  # still pending when cleanup's deadline came: not clean
        assert trial.phase == Phase.UNRESOLVED and report.summary.outcome == Outcome.CLEANUP_PENDING
        bench.clock.sleep(late.total_seconds())
        trial = bench.reconcile(ref)
    assert trial.phase == Phase.DELETED
    assert bench.cloud.calls.count("create") == 1 and bench.cloud.calls.count("delete") >= 1
    assert not bench.cloud.live


def test_an_empty_listing_never_releases_a_create_it_has_not_seen_deleted(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.approve(provider="nebius", attempt="attempt-0002")
    bench.cloud.create_mode, bench.cloud.late_after = "lose", 0  # the lost create lands at once
    listings = bench.cloud.list_owned
    late = [()]  # the first listing does not show it yet

    def lagging(attempt: str) -> Any:
        return late.pop() if late else listings(attempt)

    bench.cloud.list_owned = lagging
    bench.run()
    # The create succeeded and the first list was empty: only a delete, then an empty list, releases it.
    assert bench.journal.get(ref).phase == Phase.DELETED
    assert "delete" in bench.cloud.calls and not bench.cloud.live
    assert bench.run("nebius").trial.phase == Phase.DELETED
    assert bench.creates == 2  # one per approval


@pytest.mark.parametrize("then", ["its record cannot be read", "inventory access expires at once"])
def test_a_create_once_shown_pending_stays_outstanding_until_its_record_says_how_it_ended(bench: Bench, then: str) -> None:
    trial = bench.approve()
    bench.approve(provider="nebius", attempt="attempt-0002", expires_at=bench.clock.now() + timedelta(days=10))
    cloud = bench.cloud
    # The reply names the server while the provider's record still shows the create pending.
    cloud.on["create:after"] = lambda: cloud.operations.update({trial.attempt: OperationStatus.PENDING})
    record, readable = cloud.operation, [True]

    def once(attempt: str) -> CreateRecord:  # readable one time, then not found
        answer = record(attempt)
        return answer if readable and readable.pop() else CreateRecord(OperationStatus.UNKNOWN)

    def expired() -> None:
        raise AccessExpired

    cloud.operation = once
    if then == "inventory access expires at once":
        cloud.on["list"] = expired  # the call right after the one that showed it pending
    report = bench.run()
    assert bench.journal.get(trial.ref).observed == OperationStatus.PENDING.value
    cloud.on.clear()
    after = bench.reconcile(trial.ref)  # a restart: the server is deleted, the record still unreadable
    assert not cloud.live and after.gone == ("server-1",)
    assert (after.phase, after.observed) == (Phase.UNRESOLVED, OperationStatus.PENDING.value) and cloud.armed
    assert report.summary.outcome == Outcome.CLEANUP_PENDING
    with pytest.raises(JournalError):
        bench.journal.resolve(trial.ref, bench.clock.now())  # nor may the operator's word release it
    assert _codes(bench.run("nebius")) == [Code.ATTEMPT_OUTSTANDING]
    # Only the record of how the create ended, and its server confirmed gone after that, release it.
    cloud.operation = record
    cloud.operations[trial.attempt] = OperationStatus.SUCCEEDED
    assert bench.reconcile(trial.ref).phase == Phase.DELETED and not cloud.armed
    assert bench.creates == 1


def test_a_returned_identity_never_releases_a_create_whose_record_was_not_read_yet(bench: Bench) -> None:
    trial = bench.approve()
    bench.approve(provider="nebius", attempt="attempt-0002", expires_at=bench.clock.now() + timedelta(days=10))
    cloud = bench.cloud
    # The reply names the server while the create is still pending, and its record cannot be read at first.
    cloud.on["create:after"] = lambda: cloud.operations.update({trial.attempt: OperationStatus.PENDING})
    record, unreadable = cloud.operation, [True, True]

    def delayed(attempt: str) -> CreateRecord:
        return CreateRecord(OperationStatus.UNKNOWN) if unreadable and unreadable.pop() else record(attempt)

    cloud.operation = delayed
    report = bench.run()
    # The server was deleted and listed no more before the record was first read: not released on that.
    after = bench.journal.get(trial.ref)
    assert not cloud.live and after.gone == ("server-1",)
    assert (after.phase, after.observed) == (Phase.UNRESOLVED, OperationStatus.PENDING.value) and cloud.armed
    assert report.summary.outcome == Outcome.CLEANUP_PENDING
    assert _codes(bench.run("nebius")) == [Code.ATTEMPT_OUTSTANDING]
    assert bench.creates == 1
    cloud.operations[trial.attempt] = OperationStatus.SUCCEEDED
    assert bench.reconcile(trial.ref).phase == Phase.DELETED and not cloud.armed


def test_a_listing_that_also_shows_a_foreign_resource_loses_nothing_it_showed_of_the_attempt(bench: Bench) -> None:
    trial = bench.approve()
    cloud = bench.cloud
    disk = Resource("disk", cloud.scope, trial.attempt)
    foreign = Resource("other", cloud.scope, "attempt-9999")
    cloud.on["create:after"] = lambda: cloud.live.update(disk=disk, other=foreign)
    listing, first = cloud.list_owned, [True]

    def inventory(attempt: str) -> Any:  # the first listing shows all three; later ones omit the volume
        resources = listing(attempt)
        return (*resources, foreign) if first and first.pop() else tuple(r for r in resources if r != disk)

    cloud.list_owned = inventory
    bench.run()
    blocked = bench.journal.get(trial.ref)
    # Blocked on what is not the attempt's: nothing deleted, and the attempt's own two recorded.
    assert (blocked.phase, blocked.reason) == (Phase.UNRESOLVED, Code.CLEANUP_BLOCKED.value)
    assert "delete" not in cloud.calls and blocked.seen == ("disk", "server-1") and blocked.listed is None
    with pytest.raises(JournalError):
        bench.journal.resolve(trial.ref, bench.clock.now())
    # A restart deletes the volume from the journal's record of it, and never the foreign resource.
    assert bench.reconcile(trial.ref).phase == Phase.DELETED
    assert cloud.live == {"other": foreign} and not cloud.armed


def _asynchronous(cloud: Any) -> None:
    """The create answers with the identity its server will have, before the server exists."""
    submit = cloud.create

    def create(request: Any) -> Resource:
        try:
            return submit(request)
        except TimeoutError:
            return Resource("server-1", request.scope, request.attempt)

    cloud.create = create


def test_a_returned_identity_never_releases_a_create_the_provider_shows_pending(bench: Bench) -> None:
    ref = bench.approve(max_duration_minutes=1).ref
    bench.approve(provider="nebius", attempt="attempt-0002")
    bench.cloud.create_mode, bench.cloud.late_after = "lose", 7200  # still scheduled for two hours
    _asynchronous(bench.cloud)
    bench.run()
    trial = bench.journal.get(ref)
    assert (trial.phase, trial.observed) == (Phase.UNRESOLVED, OperationStatus.PENDING.value)
    assert trial.absent == ("server-1",) and not trial.gone  # not found yet: no proof of a deletion
    assert _codes(bench.run("nebius")) == [Code.ATTEMPT_OUTSTANDING]
    assert bench.creates == 1
    bench.clock.sleep(7200)  # it lands under that identity: deleted, confirmed gone, then released
    assert bench.reconcile(ref).phase == Phase.DELETED and not bench.cloud.live


def test_an_absence_seen_before_allocation_never_stands_for_the_servers_deletion(bench: Bench) -> None:
    ref = bench.approve(max_duration_minutes=1).ref
    cloud = bench.cloud
    cloud.create_mode, cloud.late_after = "lose", 120  # allocated while cleanup is already looking
    _asynchronous(cloud)
    listing, lag = cloud.list_owned, [()]

    def lagging(attempt: str) -> Any:  # the first listing after it is allocated does not show it yet
        resources = listing(attempt)
        return lag.pop() if resources and lag else resources

    cloud.list_owned = lagging
    bench.run()
    # Looked up by its identity again once the create ended, found, deleted and only then released.
    assert not lag and "delete" in cloud.calls and not cloud.live
    assert bench.journal.get(ref).phase == Phase.DELETED and not cloud.armed


def test_deleting_another_resource_of_the_attempt_never_settles_a_lost_create(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.approve(provider="nebius", attempt="attempt-0002", expires_at=bench.clock.now() + timedelta(days=10))
    cloud = bench.cloud
    cloud.create_mode, cloud.late_after = "lose", 7200  # the server arrives two hours after the lost reply
    cloud.on["create"] = lambda: cloud.live.update(disk=Resource("disk", cloud.scope, "attempt-0001"))
    cloud.on["operation"] = lambda: (_ for _ in ()).throw(TimeoutError())  # its record cannot be read
    report = bench.run()
    trial = bench.journal.get(ref)
    assert trial.gone == ("disk",) and "disk" not in cloud.live  # the volume is deleted and confirmed gone
    assert trial.phase == Phase.UNRESOLVED and cloud.armed  # and the create is no more settled for it
    assert report.summary.outcome == Outcome.CLEANUP_PENDING
    assert _codes(bench.run("nebius")) == [Code.ATTEMPT_OUTSTANDING]
    cloud.on.clear()
    bench.clock.sleep(7200)
    assert bench.reconcile(ref).phase == Phase.DELETED and not cloud.live
    assert bench.creates == 1


@pytest.mark.parametrize("named", [True, False], ids=["its record names the server", "its record names nothing"])
def test_a_succeeded_create_is_released_only_once_what_it_made_is_itself_gone(bench: Bench, named: bool) -> None:
    ref = bench.approve().ref
    cloud = bench.cloud
    cloud.create_mode, cloud.late_after = "lose", 0  # the reply is lost and the server made at once
    cloud.on["create"] = lambda: cloud.live.update(disk=Resource("disk", cloud.scope, "attempt-0001"))
    listing, record = cloud.list_owned, cloud.operation
    cloud.list_owned = lambda attempt: tuple(r for r in listing(attempt) if r.ident == "disk")  # no listing shows the server
    if not named:
        cloud.operation = lambda attempt: record(attempt).status
    bench.run()
    trial = bench.journal.get(ref)
    assert trial.observed == OperationStatus.SUCCEEDED.value and "disk" in trial.gone
    if named:  # looked up by the identity the record names, deleted and confirmed gone
        assert trial.phase == Phase.DELETED and not cloud.live
    else:  # the volume's deletion and empty listings say nothing of the server
        assert trial.phase == Phase.UNRESOLVED and cloud.armed and set(cloud.live) == {"server-1"}


def test_a_resource_listed_once_is_never_forgotten_when_its_lookup_fails(bench: Bench) -> None:
    ref = bench.approve().ref
    cloud = bench.cloud
    disk = Resource("disk", cloud.scope, "attempt-0001")
    cloud.on["create:after"] = lambda: cloud.live.update(disk=disk)
    listing, lookup, first = cloud.list_owned, cloud.lookup, [True]

    def inventory(attempt: str) -> Any:  # only the first listing shows the volume
        resources = listing(attempt)
        return resources if first and first.pop() else tuple(r for r in resources if r != disk)

    def unanswered(ident: str) -> Any:
        if ident == disk.ident:
            raise TimeoutError
        return lookup(ident)

    cloud.list_owned, cloud.lookup = inventory, unanswered
    report = bench.run()
    trial = bench.journal.get(ref)
    assert cloud.live == {"disk": disk} and cloud.armed
    assert trial.phase == Phase.UNRESOLVED and "disk" in trial.seen and "disk" not in trial.gone
    assert report.summary.outcome == Outcome.CLEANUP_PENDING
    with pytest.raises(JournalError):
        bench.journal.resolve(ref, bench.clock.now())  # nor may the operator's word release it
    # A restart knows it from the journal, though no listing shows it any more.
    cloud.lookup = lookup
    assert bench.reconcile(ref).phase == Phase.DELETED and not cloud.live


def _edit(bench: Bench, change: Any) -> None:
    path = bench.state / "trials" / "journal.json"
    data = json.loads(path.read_text())
    change(data["trials"])
    path.write_text(json.dumps(data))


def _released_without_history(trials: list[dict[str, Any]]) -> None:
    for record in trials:
        if record["phase"] == "unresolved":
            record["phase"] = "deleted"


def _another_provider(trials: list[dict[str, Any]]) -> None:
    trials[0]["provider"] = "nebius"


@pytest.mark.parametrize("change", [_released_without_history, _another_provider], ids=["phase", "provider"])
def test_a_journal_that_contradicts_itself_refuses_every_create(bench: Bench, change: Any) -> None:
    bench.approve()
    bench.approve(provider="nebius", attempt="attempt-0002")
    if change is _released_without_history:
        bench.cloud.delete_sticks = True  # the first attempt stays unresolved
        bench.run()
    created = bench.creates
    _edit(bench, change)
    for provider in ("upcloud", "nebius"):
        assert _codes(bench.run(provider)) == [Code.JOURNAL_DAMAGED]
    assert bench.creates == created and bench.journal.damaged()


@pytest.mark.parametrize("records", [[], {}, "trial"], ids=["empty list", "object", "text"])
def test_an_initialized_journal_without_its_records_refuses_every_create(bench: Bench, records: Any) -> None:
    bench.approve()
    bench.cloud.delete_sticks = True  # the first attempt stays unresolved, its server live
    bench.run()
    path = bench.state / "trials" / "journal.json"
    data = json.loads(path.read_text())
    data["trials"] = records
    path.write_text(json.dumps(data))
    with pytest.raises(JournalError) as lost:
        bench.approve(provider="nebius", attempt="attempt-0002")
    assert lost.value.code == Code.JOURNAL_DAMAGED
    assert _codes(bench.run("nebius")) == [Code.JOURNAL_DAMAGED]
    assert bench.creates == 1 and bench.cloud.live and json.loads(path.read_text())["trials"] == records  # kept as it was


def test_losing_the_whole_journal_folder_refuses_creates(bench: Bench) -> None:
    ref = bench.approve().ref
    bench.cloud.delete_sticks = True
    bench.run()
    (bench.state / "trials").rename(bench.state / "elsewhere")
    with pytest.raises(JournalError) as lost:
        bench.approve(provider="nebius", attempt="attempt-0002")
    assert lost.value.code == Code.JOURNAL_DAMAGED
    assert _codes(bench.run("nebius")) == [Code.JOURNAL_DAMAGED]
    assert not (bench.state / "trials").exists() and bench.creates == 1
    bench.journal.recover_after_loss(ref, bench.clock.now())  # the operator's, after the provider's records
    assert bench.journal.get(ref).phase == Phase.RESOLVED
