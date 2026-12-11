"""The sweeper's decision (`rhi_hosts.decide`): each rule of section 5.1's table, each pair that
meets, the two complete reads and the incomplete ones, with no AWS and no clock."""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest

import rhi_hosts.decide
from rhi_common.host_records import ClassRecord, HostRow, HostState, Launches, Seat, SeatState, StudentRecord
from rhi_common.host_requests import HostAction, HostRequest
from rhi_common.host_settings import HostSettings
from rhi_common.students import KeyKind, StudentKey
from rhi_hosts.decide import (
    Decision,
    Deletion,
    End,
    EndReason,
    Inputs,
    Instance,
    InstanceState,
    InstanceWrite,
    Reads,
    RowMark,
    SeatFreed,
    SeatMark,
    Termination,
    TerminationReason,
    decide,
)

NOW = 1_800_000_000
MINUTE = 60
HOUR = 3600
RUNNING = InstanceState.RUNNING
LAUNCHING, READY, ENDING = HostState.LAUNCHING, HostState.READY, HostState.ENDING
OPEN = ClassRecord(vcpus_in_use=0, launches=Launches.OPEN, cutoff=None)


def launch(n: int) -> str:
    return f"{n:032x}"


def hashed(n: int) -> str:
    return f"{n:064x}"


def row(
    n: int,
    state: HostState = LAUNCHING,
    *,
    created_at: int = NOW - 5 * MINUTE,
    ends_at: int | None = None,
    latest_end: int | None = None,
    instance: str | None = None,
    keyed: bool = False,
    generation: int = 0,
    ending_since: int | None = None,
    unseen_since: int | None = None,
    seat: int = 1,
) -> HostRow:
    """Student `n`'s host `h<n>`, of launch `n`; a ready row is keyed under hash `n`."""
    keyed = keyed or state is READY
    return HostRow(
        github_id=n,
        name=f"h{n}",
        alias="otter",
        launch_id=launch(n),
        size="small",
        state=state,
        version=3,
        created_at=created_at,
        ends_at=created_at + HOUR if ends_at is None else ends_at,
        latest_end=created_at + 8 * HOUR if latest_end is None else latest_end,
        seat=seat,
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        instance_id=instance,
        private_address=None if instance is None else "10.0.0.1",
        zone=None if instance is None else "us-east-1a",
        generation=generation,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=hashed(n) if keyed else None,
        ssh_host_key="ssh-ed25519 AAAAexample" if keyed else None,
        ending_since=(NOW - MINUTE if ending_since is None else ending_since) if state is ENDING else None,
        unseen_since=unseen_since,
        expires_at=NOW + 100 * 24 * HOUR,
    )


def instance(name: str, n: int, state: InstanceState = RUNNING, *, launched_at: int = NOW - 4 * MINUTE) -> Instance:
    """An instance of launch `n`."""
    return Instance(name, launch(n), state, launched_at, "10.0.0.1", "us-east-1a")


def key(n: int, *, revoked: bool = False, expires_at: int = NOW + HOUR) -> StudentKey:
    """The host key under hash `n`, of student `n` and launch `n`."""
    return StudentKey(
        key_hash=hashed(n),
        github_id=n,
        alias="otter",
        installation=None,
        issued_at=NOW - HOUR,
        expires_at=expires_at,
        revoked_at=NOW - MINUTE if revoked else None,
        concurrency_limit=3,
        kind=KeyKind.HOST,
        launch_id=launch(n),
    )


def draining(number: int, holder: int, empty_since: int | None = None) -> Seat:
    return Seat(number, SeatState.DRAINING, holder, empty_since, NOW + 100 * 24 * HOUR)


def student(github_id: int, seat: int) -> StudentRecord:
    return StudentRecord(github_id, {}, seat, (), NOW + 100 * 24 * HOUR)


def world(
    rows: tuple[HostRow, ...] = (),
    instances: tuple[Instance, ...] = (),
    *,
    seats: tuple[Seat, ...] = (),
    students: tuple[StudentRecord, ...] = (),
    interfaces: dict[int, int] | None = None,
    keys: dict[str, StudentKey | None] | None = None,
    generations: dict[int, int] | None = None,
    class_record: ClassRecord | None = OPEN,
    now: int = NOW,
    reads: Reads | None = None,
) -> Inputs:
    """A run's inputs. Unless given: each keyed row's key valid, and each student at generation 0."""
    return Inputs(
        rows=rows,
        students=students,
        seats=seats,
        class_record=class_record,
        instances=instances,
        interfaces={} if interfaces is None else interfaces,
        keys={r.key_hash: key(r.github_id) for r in rows if r.key_hash} if keys is None else keys,
        generations={r.github_id: 0 for r in rows} if generations is None else generations,
        settings=HostSettings(),
        now=now,
        reads=Reads() if reads is None else reads,
    )


def end(r: HostRow, reason: EndReason, at: int = NOW) -> End:
    return End(r.github_id, r.name, r.launch_id, r.state, r.version, at, reason)


def deletion(r: HostRow) -> Deletion:
    return Deletion(r.github_id, r.name, r.launch_id, r.state, r.version, "small", 2)


def mark(r: HostRow, at: int | None) -> RowMark:
    return RowMark(r.github_id, r.name, r.launch_id, r.state, at)


def request(r: HostRow, action: HostAction) -> HostRequest:
    return HostRequest(github_id=r.github_id, name=r.name, launch_id=r.launch_id, action=action)


def write(r: HostRow, found: Instance) -> InstanceWrite:
    return InstanceWrite(r.github_id, r.name, r.launch_id, LAUNCHING, found.instance_id, "10.0.0.1", "us-east-1a")


def terminate(name: str, reason: TerminationReason) -> Termination:
    return Termination(name, reason)


def _past_end_or_cutoff() -> tuple[Inputs, Decision]:
    at_end = row(1, ends_at=NOW)
    # Past its latest end alone: an end after the latest end, which no write makes, shows the reason.
    at_latest = row(2, created_at=NOW - 8 * HOUR, ends_at=NOW + HOUR, latest_end=NOW)
    before_cutoff = row(3)
    rows = (at_end, at_latest, before_cutoff)
    cutoff = ClassRecord(vcpus_in_use=6, launches=Launches.OPEN, cutoff=NOW - MINUTE)
    reasons = (EndReason.END, EndReason.LATEST_END, EndReason.CUTOFF)
    return world(rows, class_record=cutoff), Decision(ends=tuple(map(end, rows, reasons)))


def _ready_timeout() -> tuple[Inputs, Decision]:
    late = row(1, created_at=NOW - 10 * MINUTE, instance="instance-a")
    found = instance("instance-a", 1, launched_at=NOW - 9 * MINUTE)
    return world((late,), (found,)), Decision(ends=(end(late, EndReason.READY_TIMEOUT),), failed_starts=(("small", 1),))


def _generation_or_key() -> tuple[Inputs, Decision]:
    stale = row(1, generation=0)
    missing, revoked, expired = (row(n, READY, instance=f"instance-{n}") for n in (2, 3, 4))
    rows = (stale, missing, revoked, expired)
    keys = {hashed(2): None, hashed(3): key(3, revoked=True), hashed(4): key(4, expires_at=NOW)}
    inputs = world(
        rows, tuple(instance(f"instance-{n}", n) for n in (2, 3, 4)), keys=keys, generations={1: 1, 2: 0, 3: 0, 4: 0}
    )
    reasons = (EndReason.GENERATION, EndReason.KEY, EndReason.KEY, EndReason.KEY)
    return inputs, Decision(ends=tuple(map(end, rows, reasons)))


def _instance_leaving() -> tuple[Inputs, Decision]:
    states = (InstanceState.STOPPING, InstanceState.STOPPED, InstanceState.SHUTTING_DOWN, InstanceState.TERMINATED)
    rows = tuple(row(n, READY, instance=f"instance-{n}") for n in range(1, 5))
    instances = tuple(instance(f"instance-{n}", n, state) for n, state in zip(range(1, 5), states, strict=True))
    return world(rows, instances), Decision(ends=tuple(end(r, EndReason.INSTANCE_LEAVING) for r in rows))


def _launching_with_instance() -> tuple[Inputs, Decision]:
    starting = row(1, instance="instance-a")
    inputs = world((starting,), (instance("instance-a", 1),))
    return inputs, Decision(enrolments=(request(starting, HostAction.ENROL),))


def _launching_without_instance() -> tuple[Inputs, Decision]:
    found, unseen, first_unseen = row(1), row(2, unseen_since=NOW - MINUTE), row(3)
    listed = instance("instance-a", 1, launched_at=NOW - 2 * MINUTE)
    inputs = world((found, unseen, first_unseen), (listed,))
    return inputs, Decision(
        instance_writes=(write(found, listed),), deletions=(deletion(unseen),), row_marks_set=(mark(first_unseen, NOW),)
    )


def _ending_row() -> tuple[Inputs, Decision]:
    running = row(1, ENDING, instance="instance-1", keyed=True)
    revoked = row(2, ENDING, instance="instance-2", keyed=True)
    never_issued = row(3, ENDING, instance="instance-3")
    instances = (
        instance("instance-1", 1),
        instance("instance-2", 2, InstanceState.TERMINATED),
        instance("instance-3", 3, InstanceState.SHUTTING_DOWN),
    )
    keys = {hashed(1): key(1), hashed(2): key(2, revoked=True)}
    return world((running, revoked, never_issued), instances, keys=keys), Decision(
        revocations=(request(running, HostAction.REVOKE),),
        terminations=(terminate("instance-1", TerminationReason.ENDING),),
        deletions=(deletion(revoked), deletion(never_issued)),
    )


def _unnamed_instance() -> tuple[Inputs, Decision]:
    old, young = instance("instance-a", 1), instance("instance-b", 2, launched_at=NOW - 2 * MINUTE)
    return world((), (old, young)), Decision(terminations=(terminate("instance-a", TerminationReason.NO_ROW),))


def _eight_hours() -> tuple[Inputs, Decision]:
    # A ready row whose end is far off says nothing to the rule.
    host = row(1, READY, instance="instance-a")
    old = instance("instance-a", 1, launched_at=NOW - 8 * HOUR - 1)
    return world((host,), (old,)), Decision(terminations=(terminate("instance-a", TerminationReason.EIGHT_HOURS),))


def _draining_seat() -> tuple[Inputs, Decision]:
    record = student(7, 1)
    seats = (draining(1, 7, empty_since=NOW - 10 * MINUTE), draining(2, 8))
    inputs = world(seats=seats, students=(record,), interfaces={1: 0, 2: 0})
    return inputs, Decision(
        seats_freed=(SeatFreed(1, SeatState.DRAINING, 7, NOW - 10 * MINUTE, record),),
        seat_marks_set=(SeatMark(2, SeatState.DRAINING, 8, NOW),),
    )


def _incomplete_read() -> tuple[Inputs, Decision]:
    unseen = row(1, unseen_since=NOW - MINUTE)
    return world((unseen,), reads=Reads(instances=False)), Decision(incomplete=True)


RULES: dict[str, Callable[[], tuple[Inputs, Decision]]] = {
    "end_latest_end_or_cutoff_passed": _past_end_or_cutoff,
    "launching_not_ready_within_ready_timeout": _ready_timeout,
    "generation_not_current_or_key_missing_revoked_or_expired": _generation_or_key,
    "instance_stopping_stopped_shutting_down_or_terminated": _instance_leaving,
    "launching_with_an_instance": _launching_with_instance,
    "launching_row_with_no_instance_older_than_the_launch_grace": _launching_without_instance,
    "ending_row": _ending_row,
    "instance_no_row_names_older_than_the_launch_grace": _unnamed_instance,
    "instance_launched_more_than_eight_hours_ago": _eight_hours,
    "draining_seat": _draining_seat,
    "read_failed_or_not_every_page": _incomplete_read,
}


@pytest.mark.parametrize("case", list(RULES))
def test_each_rule(case: str) -> None:
    inputs, expected = RULES[case]()
    assert decide(inputs) == expected


def _several_reasons() -> tuple[Inputs, Decision]:
    # Past its end, timed out and of another generation: `end`, and no failed start.
    everything = row(1, created_at=NOW - 20 * MINUTE, ends_at=NOW, generation=0)
    # Timed out and of another generation: `ready_timeout`, a failed start.
    timed_out = row(2, created_at=NOW - 20 * MINUTE, generation=0)
    inputs = world((everything, timed_out), generations={1: 1, 2: 1})
    return inputs, Decision(
        ends=(end(everything, EndReason.END), end(timed_out, EndReason.READY_TIMEOUT)), failed_starts=(("small", 1),)
    )


def _ending_and_a_reason() -> tuple[Inputs, Decision]:
    ending = row(1, ENDING, ends_at=NOW - HOUR, instance="instance-a", keyed=True, ending_since=NOW - 30 * MINUTE)
    inputs = world((ending,), (instance("instance-a", 1),), keys={hashed(1): key(1, revoked=True)})
    return inputs, Decision(terminations=(terminate("instance-a", TerminationReason.ENDING),))


def _row_and_eight_hours() -> tuple[Inputs, Decision]:
    host = row(1, READY, created_at=NOW - 8 * HOUR - 10, instance="instance-a")
    old = instance("instance-a", 1, launched_at=NOW - 8 * HOUR - 5)
    return world((host,), (old,)), Decision(
        ends=(end(host, EndReason.END),), terminations=(terminate("instance-a", TerminationReason.EIGHT_HOURS),)
    )


def _reason_and_launching_with_instance() -> tuple[Inputs, Decision]:
    starting = row(1, ends_at=NOW, instance="instance-a")
    return world((starting,), (instance("instance-a", 1),)), Decision(ends=(end(starting, EndReason.END),))


def _reason_and_found_instance() -> tuple[Inputs, Decision]:
    late = row(1, created_at=NOW - 11 * MINUTE)
    found = instance("instance-a", 1, launched_at=NOW - 10 * MINUTE)
    return world((late,), (found,)), Decision(ends=(end(late, EndReason.READY_TIMEOUT),), failed_starts=(("small", 1),))


def _found_instance_past_grace() -> tuple[Inputs, Decision]:
    starting = row(1)
    found = instance("instance-a", 1, launched_at=NOW - 4 * MINUTE)
    return world((starting,), (found,)), Decision(instance_writes=(write(starting, found),))


def _ending_and_eight_hours() -> tuple[Inputs, Decision]:
    ending = row(1, ENDING, created_at=NOW - 9 * HOUR, instance="instance-a")
    old = instance("instance-a", 1, launched_at=NOW - 9 * HOUR)
    return world((ending,), (old,)), Decision(terminations=(terminate("instance-a", TerminationReason.ENDING),))


def _unnamed_and_eight_hours() -> tuple[Inputs, Decision]:
    old = instance("instance-a", 1, launched_at=NOW - 9 * HOUR)
    return world((), (old,)), Decision(terminations=(terminate("instance-a", TerminationReason.NO_ROW),))


def _ending_shutting_down_key_not_revoked() -> tuple[Inputs, Decision]:
    ending = row(1, ENDING, instance="instance-a", keyed=True)
    inputs = world((ending,), (instance("instance-a", 1, InstanceState.SHUTTING_DOWN),))
    return inputs, Decision(revocations=(request(ending, HostAction.REVOKE),))


def _marked_seat_named_by_a_row() -> tuple[Inputs, Decision]:
    host = row(7, READY, instance="instance-a", seat=1)
    seat = draining(1, 7, empty_since=NOW - 20 * MINUTE)
    inputs = world((host,), (instance("instance-a", 7),), seats=(seat,), interfaces={1: 0})
    return inputs, Decision(seat_marks_cleared=(SeatMark(1, SeatState.DRAINING, 7, None),))


def _incomplete_and_each_absence() -> tuple[Inputs, Decision]:
    rows = (
        row(1, unseen_since=NOW - MINUTE),  # a take-back
        row(2, ENDING, ending_since=NOW - 3 * HOUR, unseen_since=NOW - HOUR),  # an absent instance's end
        row(3, READY, instance="instance-3"),  # a missing key
        row(4, generation=0, created_at=NOW - MINUTE),  # another generation
        row(5, unseen_since=None),  # a mark to set
        row(6, ENDING, instance="instance-6", keyed=True),  # a deletion, its key's record missing
    )
    instances = (
        instance("instance-3", 3),
        instance("instance-6", 6, InstanceState.TERMINATED),
        instance("instance-x", 9),  # no row names it
    )
    reads = Reads(hosts_table=False, instances=False, network_interfaces=False, keys_table=False)
    inputs = world(
        rows,
        instances,
        seats=(draining(9, 99, empty_since=NOW - HOUR),),
        interfaces={9: 0},
        keys={hashed(3): None, hashed(6): None},
        generations={n: 0 for n in range(1, 7)} | {4: 1},
        reads=reads,
    )
    # The key that an incomplete read did not find may still be valid: its revocation is asked.
    return inputs, Decision(revocations=(request(rows[5], HostAction.REVOKE),), incomplete=True)


PAIRS: dict[str, Callable[[], tuple[Inputs, Decision]]] = {
    "several_reasons_to_end_on_one_row": _several_reasons,
    "an_ending_row_and_a_reason_to_end": _ending_and_a_reason,
    "a_launching_or_ready_row_and_its_instance_past_eight_hours": _row_and_eight_hours,
    "a_reason_to_end_and_a_launching_host_with_an_instance": _reason_and_launching_with_instance,
    "a_reason_to_end_and_a_launching_row_whose_instance_ec2_lists": _reason_and_found_instance,
    "a_launching_row_with_no_instance_and_its_instance_past_the_grace": _found_instance_past_grace,
    "an_ending_row_and_its_instance_past_eight_hours": _ending_and_eight_hours,
    "an_instance_no_row_names_past_eight_hours": _unnamed_and_eight_hours,
    "an_ending_row_shutting_down_and_its_key_not_revoked": _ending_shutting_down_key_not_revoked,
    "a_draining_seat_with_a_mark_and_a_row_that_names_it": _marked_seat_named_by_a_row,
    "an_incomplete_read_and_each_rule_that_rests_on_an_absence": _incomplete_and_each_absence,
}


@pytest.mark.parametrize("case", list(PAIRS))
def test_each_pair(case: str) -> None:
    inputs, expected = PAIRS[case]()
    assert decide(inputs) == expected


def test_a_row_that_names_no_instance_has_every_instance_of_its_launch() -> None:
    starting, ending = row(1), row(2, ENDING)
    instances = (
        instance("instance-1a", 1, launched_at=NOW - 4 * MINUTE),
        instance("instance-1b", 1, launched_at=NOW - 3 * MINUTE),
        instance("instance-2a", 2),
        instance("instance-2b", 2, InstanceState.SHUTTING_DOWN),
    )
    decision = decide(world((starting, ending), instances))
    # The first launched is written to the launching row; the other stays the row's until a run
    # reads the write. Every instance of the ending row is its own: terminated unless already
    # going, and the row stays while one runs.
    assert decision == Decision(
        instance_writes=(write(starting, instances[0]),),
        terminations=(terminate("instance-2a", TerminationReason.ENDING),),
    )
    # The write read back: the other is named by no row.
    written = dataclasses.replace(row(1, instance="instance-1a"), seat=2)
    assert decide(world((written,), instances[:2])) == Decision(
        enrolments=(request(written, HostAction.ENROL),),
        terminations=(terminate("instance-1b", TerminationReason.NO_ROW),),
    )
    # The hosts API placed the other first, and the write lost its condition: the placed one stays.
    placed = dataclasses.replace(written, instance_id="instance-1b")
    assert decide(world((placed,), instances[:2])) == Decision(
        enrolments=(request(placed, HostAction.ENROL),),
        terminations=(terminate("instance-1a", TerminationReason.NO_ROW),),
    )
    going = dataclasses.replace(instances[2], state=InstanceState.TERMINATED)
    gone = decide(world((ending,), (going, instances[3])))
    assert gone == Decision(deletions=(deletion(ending),))
    # Not while a read of the instances may have missed one of them.
    assert decide(world((ending,), (going, instances[3]), reads=Reads(instances=False))) == Decision(incomplete=True)
    # Unwritten, every instance of the launch is the row's: each can end it, none is named by no row.
    at_end = row(1, ends_at=NOW)
    assert decide(world((at_end,), instances[:2])) == Decision(ends=(end(at_end, EndReason.END),))
    leaving = dataclasses.replace(instances[1], state=InstanceState.STOPPING)
    assert decide(world((starting,), (instances[0], leaving))) == Decision(
        ends=(end(starting, EndReason.INSTANCE_LEAVING),)
    )


def test_an_instance_a_row_names_is_no_other_rows_to_take_or_to_leave_to_no_row() -> None:
    # Two rows of one launch: one names the later instance, the other names none and finds the earlier.
    placed = dataclasses.replace(row(1, instance="instance-later"), launch_id=launch(2), seat=2)
    unplaced = row(2, seat=3)
    earlier = instance("instance-earlier", 2, launched_at=NOW - 4 * MINUTE)
    later = instance("instance-later", 2, launched_at=NOW - 3 * MINUTE)
    expected = Decision(enrolments=(request(placed, HostAction.ENROL),), instance_writes=(write(unplaced, earlier),))
    for rows in ((placed, unplaced), (unplaced, placed)):
        assert decide(world(rows, (earlier, later))) == expected
    # Whichever comes first, the instance the placed row names is never the unplaced row's.
    first = dataclasses.replace(later, launched_at=NOW - 5 * MINUTE)
    for rows in ((placed, unplaced), (unplaced, placed)):
        decision = decide(world(rows, (earlier, first)))
        assert decision.instance_writes == (write(unplaced, earlier),) and decision.terminations == ()


def test_an_incomplete_hosts_read_gives_no_row_an_instance_by_its_launch_id() -> None:
    # The row that names the instance may be one the incomplete read did not return.
    shared = instance("instance-shared", 1)
    unplaced, ending = row(1, unseen_since=NOW - MINUTE), row(1, ENDING, unseen_since=NOW - MINUTE)
    leaving = dataclasses.replace(shared, state=InstanceState.STOPPING)
    partial = Reads(hosts_table=False)
    # Not written, not terminated, ending nothing: a sighting still, its mark cleared and nothing taken back.
    assert decide(world((unplaced,), (shared,), reads=partial)) == Decision(
        row_marks_cleared=(mark(unplaced, None),), incomplete=True
    )
    assert decide(world((ending,), (shared,), reads=partial)) == Decision(
        row_marks_cleared=(mark(ending, None),), incomplete=True
    )
    assert decide(world((unplaced,), (leaving,), reads=partial)).ends == ()
    # With the read complete and no row naming it, the instance is the row's.
    assert decide(world((unplaced,), (shared,))).instance_writes == (write(unplaced, shared),)
    assert decide(world((ending,), (shared,))).terminations == (terminate("instance-shared", TerminationReason.ENDING),)


def test_an_ending_row_asks_again_to_terminate_the_instance_it_names_that_ec2_does_not_list() -> None:
    ending = row(1, ENDING, instance="instance-a")
    asked = terminate("instance-a", TerminationReason.ENDING)
    assert decide(world((ending,))) == Decision(terminations=(asked,), row_marks_set=(mark(ending, NOW),))
    assert decide(world((ending,), reads=Reads(instances=False))) == Decision(terminations=(asked,), incomplete=True)


def test_an_instance_of_a_rows_launch_that_another_row_names_is_a_sighting_of_it() -> None:
    shared = instance("instance-shared", 2)
    placed = dataclasses.replace(row(1, instance=shared.instance_id), seat=2)
    long_ending = row(2, ENDING, ending_since=NOW - 2 * HOUR - 1, unseen_since=NOW - MINUTE, seat=3)
    unseen = row(2, created_at=NOW - 5 * MINUTE, unseen_since=NOW - MINUTE, seat=3)
    for absent in (long_ending, unseen):
        # Not the row's to act on, and the row's launch not absent: its mark cleared, nothing deleted.
        decision = decide(world((placed, absent), (shared,)))
        assert decision == Decision(
            enrolments=(request(placed, HostAction.ENROL),), row_marks_cleared=(mark(absent, None),)
        )


def test_an_instance_two_rows_of_one_launch_would_take_is_written_to_neither_nor_ended_under_the_other() -> None:
    first = row(1, created_at=NOW - 5 * MINUTE, ends_at=NOW + 5 * MINUTE, seat=2)
    second = dataclasses.replace(row(2, created_at=NOW - 3 * MINUTE, seat=3), launch_id=first.launch_id)
    shared = instance("instance-shared", 1)
    # Neither row is given it: it stays a sighting of both, and no row's to terminate.
    assert decide(world((first, second), (shared,))) == Decision()
    # The first ended at its end: still neither's to write, and the ending row's rule leaves alone
    # the instance the second, still launching, finds.
    ended = dataclasses.replace(first, state=ENDING, ending_since=NOW + 5 * MINUTE)
    assert decide(world((ended, second), (shared,), now=NOW + 5 * MINUTE)) == Decision()
    # Rows that both name it, as an earlier write may have left them: the same.
    placed = {"instance_id": shared.instance_id, "private_address": "10.0.0.1", "zone": "us-east-1a"}
    named = tuple(dataclasses.replace(r, **placed) for r in (ended, second))
    assert decide(world(named, (shared,), now=NOW + 5 * MINUTE)).terminations == ()
    # The second timed out in this run: its end may be refused, by a write that made it ready, so
    # the instance stays until a run reads the second ending.
    timed_out = tuple(dataclasses.replace(r, created_at=NOW - 10 * MINUTE) for r in named)
    decision = decide(world(timed_out, (shared,), now=NOW + 5 * MINUTE))
    assert decision.ends == (end(timed_out[1], EndReason.READY_TIMEOUT, NOW + 5 * MINUTE),)
    assert decision.terminations == ()
    # Once the second is read ending too, the instance goes.
    both = (ended, dataclasses.replace(second, state=ENDING, ending_since=NOW))
    assert decide(world(both, (shared,), now=NOW + 5 * MINUTE)).terminations == (
        terminate("instance-shared", TerminationReason.ENDING),
    )


def _carry(inputs: Inputs, decision: Decision) -> Inputs:
    """The next run's inputs: the marks the decision wrote, on the rows and the seats."""
    marks = {(m.github_id, m.name): m.unseen_since for m in (*decision.row_marks_set, *decision.row_marks_cleared)}
    seat_marks = {m.number: m.empty_since for m in (*decision.seat_marks_set, *decision.seat_marks_cleared)}
    rows = tuple(
        dataclasses.replace(r, unseen_since=marks[(r.github_id, r.name)]) if (r.github_id, r.name) in marks else r
        for r in inputs.rows
    )
    seats = tuple(
        dataclasses.replace(s, empty_since=seat_marks[s.number]) if s.number in seat_marks else s for s in inputs.seats
    )
    return dataclasses.replace(inputs, rows=rows, seats=seats)


def _run(inputs: Inputs, now: int, **changes: object) -> tuple[Inputs, Decision]:
    """One run at `now`, with complete reads unless `changes` say otherwise, and the inputs of the next."""
    this = dataclasses.replace(inputs, **{"now": now, "reads": Reads(), **changes})
    decision = decide(this)
    return _carry(this, decision), decision


def test_two_complete_reads() -> None:
    assert HostSettings().seat_drain_minutes == 10 and HostSettings().ending_row_hours == 2

    # A launching row with no instance: marked at the first complete read, kept through an
    # incomplete one, taken back at a later complete one, or cleared by a sighting.
    starting = row(1, created_at=NOW - 3 * MINUTE)
    marked, first = _run(world((starting,)), NOW)
    assert first == Decision(row_marks_set=(mark(starting, NOW),))
    kept, partial = _run(marked, NOW + MINUTE, reads=Reads(instances=False))
    assert partial == Decision(incomplete=True)
    assert kept.rows[0].unseen_since == NOW
    _, later = _run(kept, NOW + 2 * MINUTE)
    assert later == Decision(deletions=(deletion(kept.rows[0]),))
    sighting = instance("instance-a", 1, launched_at=NOW - 2 * MINUTE)
    cleared, seen = _run(kept, NOW + 2 * MINUTE, instances=(sighting,))
    assert seen == Decision(
        instance_writes=(write(kept.rows[0], sighting),), row_marks_cleared=(mark(kept.rows[0], None),)
    )
    assert cleared.rows[0].unseen_since is None
    # A sighting in the run that ends the row clears the mark too: the absences after it start anew.
    passed = dataclasses.replace(kept, rows=(dataclasses.replace(kept.rows[0], ends_at=NOW + 2 * MINUTE),))
    ended, seen = _run(passed, NOW + 2 * MINUTE, instances=(sighting,))
    assert seen == Decision(
        ends=(end(passed.rows[0], EndReason.END, NOW + 2 * MINUTE),), row_marks_cleared=(mark(passed.rows[0], None),)
    )
    ending = dataclasses.replace(ended.rows[0], state=ENDING, ending_since=NOW + 2 * MINUTE)
    _, absent = _run(dataclasses.replace(ended, rows=(ending,)), NOW + 2 * MINUTE + 7201, instances=())
    assert absent == Decision(row_marks_set=(mark(ending, NOW + 2 * MINUTE + 7201),))

    # A draining seat: marked, kept through an incomplete read, cleared by an interface, and freed
    # 600 seconds after its mark, not 599.
    seat_world = world(seats=(draining(1, 7),), interfaces={1: 0})
    marked, first = _run(seat_world, NOW)
    assert first == Decision(seat_marks_set=(SeatMark(1, SeatState.DRAINING, 7, NOW),))
    kept, partial = _run(marked, NOW + 5 * MINUTE, reads=Reads(network_interfaces=False))
    assert partial == Decision(incomplete=True) and kept.seats[0].empty_since == NOW
    _, seen = _run(kept, NOW + 6 * MINUTE, interfaces={1: 1})
    assert seen == Decision(seat_marks_cleared=(SeatMark(1, SeatState.DRAINING, 7, None),))
    _, early = _run(kept, NOW + 599)
    assert early == Decision()
    _, freed = _run(kept, NOW + 600)
    assert freed == Decision(seats_freed=(SeatFreed(1, SeatState.DRAINING, 7, NOW, None),))

    # An ending row whose instance EC2 does not list: marked, then counted as ended only more than
    # 7200 seconds after `ending_since`.
    since = NOW - 2 * HOUR
    ending = row(1, ENDING, ending_since=since)
    marked, first = _run(world((ending,)), since + MINUTE)
    assert first == Decision(row_marks_set=(mark(ending, since + MINUTE),))
    _, at_two_hours = _run(marked, since + 7200)
    assert at_two_hours == Decision()
    _, after = _run(marked, since + 7201)
    assert after == Decision(deletions=(deletion(ending),))


def _every_absence() -> Inputs:
    """A run in which every effect that rests on an absence holds, with a row past its end and an
    instance past eight hours."""
    rows = (
        row(1, unseen_since=NOW - MINUTE),  # taken back
        row(2),  # marked unseen
        row(3, ENDING, ending_since=NOW - 3 * HOUR, unseen_since=NOW - HOUR),  # deleted, its instance absent
        row(4, ENDING),  # marked unseen
        row(5, READY, instance="instance-5"),  # ended, its key's record missing
        row(6, created_at=NOW - MINUTE),  # ended, for its generation
        row(7, ENDING, instance="instance-7", keyed=True),  # deleted, its key's record missing
        row(8, ends_at=NOW),  # ended, its end passed
        row(9, READY, instance="instance-old"),  # its instance past eight hours
    )
    instances = (
        instance("instance-5", 5),
        instance("instance-7", 7, InstanceState.TERMINATED),
        instance("instance-old", 9, launched_at=NOW - 9 * HOUR),
        instance("instance-stray", 20),  # no row names it
    )
    keys: dict[str, StudentKey | None] = {hashed(5): None, hashed(7): None, hashed(9): key(9)}
    return world(
        rows,
        instances,
        seats=(draining(30, 30, empty_since=NOW - HOUR), draining(31, 31)),
        students=(student(30, 30),),
        interfaces={30: 0, 31: 0},
        keys=keys,
        generations={n: 0 for n in range(1, 10)} | {6: 1},
    )


ABSENCES = {
    "instances": {
        "deletions": [
            deletion(row(1, unseen_since=NOW - MINUTE)),
            deletion(row(3, ENDING, ending_since=NOW - 3 * HOUR)),
        ],
        "row_marks_set": [mark(row(2), NOW), mark(row(4, ENDING), NOW)],
    },
    "hosts_table": {
        "terminations": [terminate("instance-stray", TerminationReason.NO_ROW)],
        "seats_freed": [SeatFreed(30, SeatState.DRAINING, 30, NOW - HOUR, student(30, 30))],
        "seat_marks_set": [SeatMark(31, SeatState.DRAINING, 31, NOW)],
    },
    "network_interfaces": {
        "seats_freed": [SeatFreed(30, SeatState.DRAINING, 30, NOW - HOUR, student(30, 30))],
        "seat_marks_set": [SeatMark(31, SeatState.DRAINING, 31, NOW)],
    },
    "keys_table": {
        "ends": [end(row(5, READY, instance="instance-5"), EndReason.KEY), end(row(6), EndReason.GENERATION)],
        "deletions": [deletion(row(7, ENDING))],
    },
}


@pytest.mark.parametrize("read", list(ABSENCES))
def test_an_incomplete_read_changes_nothing_that_rests_on_an_absence(read: str) -> None:
    inputs = _every_absence()
    complete = decide(inputs)
    withheld = ABSENCES[read]
    for name, effects in withheld.items():
        assert all(effect in getattr(complete, name) for effect in effects), name
    assert not complete.incomplete

    partial = decide(dataclasses.replace(inputs, reads=dataclasses.replace(Reads(), **{read: False})))
    assert partial.incomplete
    for field in dataclasses.fields(Decision):
        if field.name == "incomplete":
            continue
        kept = tuple(each for each in getattr(complete, field.name) if each not in withheld.get(field.name, ()))
        if read == "keys_table" and field.name == "revocations":
            # A key's record that an incomplete read did not find may still be valid: it is asked again.
            kept = (request(row(7, ENDING), HostAction.REVOKE),)
        assert getattr(partial, field.name) == kept, field.name
    # What rests on what was read still happens.
    assert end(row(8, ends_at=NOW), EndReason.END) in partial.ends
    assert terminate("instance-old", TerminationReason.EIGHT_HOURS) in partial.terminations


def test_the_decision_is_a_function_of_its_inputs_alone() -> None:
    source = Path(rhi_hosts.decide.__file__).read_text()
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    roots = {name.split(".")[0] for name in imported}
    assert not roots & {"boto3", "botocore", "time", "datetime", "calendar", "zoneinfo"}
    inputs = _every_absence()
    assert decide(inputs) == decide(inputs)
