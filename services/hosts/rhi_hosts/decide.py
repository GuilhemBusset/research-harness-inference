"""The sweeper's decision: what one run does to the rows, the instances and the seats (agent hosts,
section 5.1, "The sweeper").

`decide` is a function of its inputs alone, as the scaler's is (`rhi_scaler.decide`). It calls
nothing and reads no clock: the time is `Inputs.now`, whole seconds since the epoch. The run that
reads AWS and the hosts table into the inputs, and carries the decision out, is the sweeper's edge.

**The inputs** are what a run read. A value a read did not return is unknown, never absent: a seat
missing from `interfaces`, a hash missing from `keys`, a student missing from `generations`, and
`class_record` at `None`. `keys` maps a hash to `None` when the keys table had no record of it,
which counts as revoked only when that read is complete. `reads` says which of the four reads,
the hosts table, the instances, the network interfaces and the keys table, returned every page and
no error.

**The rules**, section 5.1's table:

| Case | Rule |
| --- | --- |
| End or latest end passed (`rhi_common.hosts.past_end`), or created before the cutoff | End the row |
| `launching` and not `ready` within `ready_timeout_minutes` | End it, and count a failed start for its size |
| Generation not the student's current one; `ready` with its key missing, revoked or expired | End it |
| Its instance stopping, stopped, shutting down or terminated | End it |
| `launching` with an instance | Ask the host issuer for an enrolment attempt |
| `launching` with no instance, older than `launch_grace_minutes` | Write the instance that carries its launch ID; with none in two complete reads, take the row and its counts back |
| `ending` | Ask for its key's revocation and terminate its instance; once the key is revoked or never issued and the instance shutting down or terminated, delete the row with its counts |
| An instance no row names, older than the launch grace | Terminate it, `no_row` |
| An instance launched more than `LATEST_END` ago | Terminate it, `eight_hours` |
| A draining seat | Free it, with its student's record, once no row names it and no network interface is in its group, in two complete reads `seat_drain_minutes` apart |
| A read incomplete | Nothing that rests on an absence from that read; the run is incomplete |

An `ending` row whose instance EC2 does not list is deleted only at a complete read more than
`ending_row_hours` after its `ending_since`, the complete read before it not listing it either.

**A row's instance** is the one it names, listed or not: an `ending` row asks again to terminate
the one it names that EC2 does not list. A row that names none has every listed instance that
carries its launch ID and that no other row names, which only a complete read of the hosts table
shows: each of them can end it, and none is terminated for want of a row. With that read
incomplete, they are a sighting of the row's launch and no more: none is written to it, ends it or
is terminated by its end. The first launched of them is written to a `launching` row, and the others are
named by no row once a run reads the row naming it: a write is conditional, and the hosts API may
have placed another of them first. An instance any row names is never terminated for want of a row, whatever
the order of the rows. An instance that carries a row's launch ID and that another row names is
not that row's to act on, and still a sighting of its launch: the row's instance is not absent.
An instance is written to one row at most: the instances of a launch ID that several rows naming
none carry are written to none of them. An `ending` row terminates no instance that a row read `launching` or
`ready` names or finds, even one this run ends, as the end may be refused; it waits for it to go.

**One end, one reason.** Only a `launching` or `ready` row is ended, with the first reason of
`EndReason`'s order, and gets no other rule of a row in that run. The rules of an instance hold
whatever its row says.

**Two complete reads.** A row's mark `unseen_since` and a seat's `empty_since` are set at the first
complete read that finds the absence, and acted on at a later one. A sighting, from any read,
clears them, in the run that ends a row too; an incomplete read sets none and acts on none.

**What rests on an absence**, and the read it needs complete: taking back a `launching` row, and
deleting an `ending` row, for want of an instance (the instances); terminating for want of a row,
and taking as a row's an instance that carries its launch ID, for want of another row naming it
(the hosts table); freeing a seat (the hosts table and the network interfaces); ending a `ready`
host because its key's record is missing, ending a host for its generation, and deleting an
`ending` row because its key's record is missing (the keys table).

**The writes** carry their conditions: an end and a deletion the row's launch ID, state and
version, an end also its time, which the row keeps as `ending_since`; an instance's write the
launch ID and `launching`, on the condition that the row names no instance; a freed seat its
state, holder and mark. A mark is a note: the launch ID and the state, or a seat's state and
holder, and no version; as it carries the state the run read, the run writes a row's marks before
its end. Every list of the decision is sorted.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from rhi_common.host_records import ClassRecord, HostRow, HostState, Seat, SeatState, StudentRecord
from rhi_common.host_requests import HostAction, HostRequest
from rhi_common.host_settings import HostSettings, size_vcpus
from rhi_common.hosts import LATEST_END_SECONDS, MINUTE_SECONDS, past_end
from rhi_common.students import StudentKey

HOUR_SECONDS = 60 * MINUTE_SECONDS


class InstanceState(StrEnum):
    """An instance's state, as EC2 names it."""

    PENDING = "pending"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    SHUTTING_DOWN = "shutting-down"
    TERMINATED = "terminated"


# An instance seen leaving ends its host; one shutting down or terminated is gone.
LEAVING = frozenset(
    {InstanceState.STOPPING, InstanceState.STOPPED, InstanceState.SHUTTING_DOWN, InstanceState.TERMINATED}
)
GONE = frozenset({InstanceState.SHUTTING_DOWN, InstanceState.TERMINATED})


class EndReason(StrEnum):
    """Why a row is ended, in the order of section 5.1's table: the first that holds is the one."""

    END = "end"
    LATEST_END = "latest_end"
    CUTOFF = "cutoff"
    READY_TIMEOUT = "ready_timeout"
    GENERATION = "generation"
    KEY = "key"
    INSTANCE_LEAVING = "instance_leaving"


class TerminationReason(StrEnum):
    """Why an instance is terminated, in the order that names one reason for it."""

    ENDING = "ending"
    NO_ROW = "no_row"
    EIGHT_HOURS = "eight_hours"


@dataclass(frozen=True)
class Instance:
    """An instance that carries the tag `rhi-host`: the tag's launch ID, and EC2's state, launch
    time, private address (`None` when EC2 gave none) and zone."""

    instance_id: str
    launch_id: str
    state: InstanceState
    launched_at: int
    private_address: str | None
    zone: str


@dataclass(frozen=True)
class Reads:
    """Whether each read was complete: every page, and no error."""

    hosts_table: bool = True
    instances: bool = True
    network_interfaces: bool = True
    keys_table: bool = True


@dataclass(frozen=True)
class Inputs:
    """What one run read, the settings and the time."""

    rows: tuple[HostRow, ...]
    students: tuple[StudentRecord, ...]
    seats: tuple[Seat, ...]
    class_record: ClassRecord | None
    instances: tuple[Instance, ...]
    # For each draining seat, how many network interfaces EC2 lists in its group.
    interfaces: Mapping[int, int]
    # For each hash a `ready` or `ending` row names, its record, or `None` when none was found.
    keys: Mapping[str, StudentKey | None]
    # For each student with a row, the revocation generation.
    generations: Mapping[int, int]
    settings: HostSettings
    now: int
    reads: Reads


@dataclass(frozen=True)
class End:
    """Move the row to `ending`, with `ending_since`, if it still has that launch, state and version."""

    github_id: int
    name: str
    launch_id: str
    state: HostState
    version: int
    ending_since: int
    reason: EndReason


@dataclass(frozen=True)
class InstanceWrite:
    """Write the instance to the row, if it still has that launch and state and names no instance."""

    github_id: int
    name: str
    launch_id: str
    state: HostState
    instance_id: str
    private_address: str
    zone: str


@dataclass(frozen=True)
class Termination:
    instance_id: str
    reason: TerminationReason


@dataclass(frozen=True)
class Deletion:
    """Delete the row, if it still has that launch, state and version, and give back in the same
    transaction one host of its size from its student's record and its vCPUs from the class's."""

    github_id: int
    name: str
    launch_id: str
    state: HostState
    version: int
    size: str
    vcpus: int


@dataclass(frozen=True)
class SeatFreed:
    """Free the seat, if it still has that state, holder and mark, and delete its holder's record
    (`student`, as read, or `None` when there was none)."""

    number: int
    state: SeatState
    holder: int
    empty_since: int
    student: StudentRecord | None


@dataclass(frozen=True)
class RowMark:
    """Write `unseen_since` (`None` clears it), if the row still has that launch and state."""

    github_id: int
    name: str
    launch_id: str
    state: HostState
    unseen_since: int | None


@dataclass(frozen=True)
class SeatMark:
    """Write `empty_since` (`None` clears it), if the seat still has that state and holder."""

    number: int
    state: SeatState
    holder: int
    empty_since: int | None


@dataclass(frozen=True)
class Decision:
    """What the run does. Each list is sorted: by student and name, instance ID or seat number."""

    ends: tuple[End, ...] = ()
    instance_writes: tuple[InstanceWrite, ...] = ()
    enrolments: tuple[HostRequest, ...] = ()
    revocations: tuple[HostRequest, ...] = ()
    terminations: tuple[Termination, ...] = ()
    deletions: tuple[Deletion, ...] = ()
    seats_freed: tuple[SeatFreed, ...] = ()
    row_marks_set: tuple[RowMark, ...] = ()
    row_marks_cleared: tuple[RowMark, ...] = ()
    seat_marks_set: tuple[SeatMark, ...] = ()
    seat_marks_cleared: tuple[SeatMark, ...] = ()
    # Failed starts by size, as (size, count), by size.
    failed_starts: tuple[tuple[str, int], ...] = ()
    incomplete: bool = False


_UNKNOWN = object()


def _key_revoked(row: HostRow, inputs: Inputs) -> bool:
    """Whether the row's key is known to be revoked: its record says so, or a complete read found none."""
    record = inputs.keys.get(row.key_hash, _UNKNOWN) if row.key_hash is not None else _UNKNOWN
    if record is None:
        return inputs.reads.keys_table
    return isinstance(record, StudentKey) and record.revoked_at is not None


def _key_expired(row: HostRow, inputs: Inputs) -> bool:
    record = inputs.keys.get(row.key_hash) if row.key_hash is not None else None
    return record is not None and inputs.now >= record.expires_at


def _end_reason(row: HostRow, inputs: Inputs, instances: tuple[Instance, ...]) -> EndReason | None:
    """The first reason to end a `launching` or `ready` row, or `None`."""
    now = inputs.now
    if past_end(row, now):
        # The row with its latest end at its end: whether its end itself has passed.
        end_passed = past_end(dataclasses.replace(row, latest_end=row.ends_at), now)
        return EndReason.END if end_passed else EndReason.LATEST_END
    cutoff = None if inputs.class_record is None else inputs.class_record.cutoff
    if cutoff is not None and row.created_at < cutoff:
        return EndReason.CUTOFF
    timeout = inputs.settings.ready_timeout_minutes * MINUTE_SECONDS
    if row.state is HostState.LAUNCHING and now - row.created_at >= timeout:
        return EndReason.READY_TIMEOUT
    current = inputs.generations.get(row.github_id)
    if inputs.reads.keys_table and current is not None and current != row.generation:
        return EndReason.GENERATION
    if row.state is HostState.READY and (_key_revoked(row, inputs) or _key_expired(row, inputs)):
        return EndReason.KEY
    if any(instance.state in LEAVING for instance in instances):
        return EndReason.INSTANCE_LEAVING
    return None


def _row_order(item: End | InstanceWrite | HostRequest | Deletion | RowMark) -> tuple[int, str]:
    return item.github_id, item.name


def _mark(row: HostRow, unseen_since: int | None) -> RowMark:
    return RowMark(row.github_id, row.name, row.launch_id, row.state, unseen_since)


def _request(row: HostRow, action: HostAction) -> HostRequest:
    return HostRequest(github_id=row.github_id, name=row.name, launch_id=row.launch_id, action=action)


def _deletion(row: HostRow) -> Deletion:
    return Deletion(row.github_id, row.name, row.launch_id, row.state, row.version, row.size, size_vcpus(row.size))


def decide(inputs: Inputs) -> Decision:
    """The decision of one run, from what it read."""
    now, settings, reads = inputs.now, inputs.settings, inputs.reads
    grace = settings.launch_grace_minutes * MINUTE_SECONDS

    # The listed instances, and those of each launch ID, the first launched first.
    listed = {instance.instance_id: instance for instance in inputs.instances}
    by_launch: dict[str, list[Instance]] = {}
    for instance in sorted(inputs.instances, key=lambda each: (each.launched_at, each.instance_id)):
        by_launch.setdefault(instance.launch_id, []).append(instance)

    # The instances a row names outright: no other row finds them by its launch ID.
    written = {row.instance_id for row in inputs.rows if row.instance_id is not None}

    def instances_of(row: HostRow) -> tuple[Instance, ...]:
        """The row's listed instances: the one it names, or those that carry its launch ID. Only a
        complete read of the hosts table shows that no other row names one of the latter."""
        if row.instance_id is not None:
            return (listed[row.instance_id],) if row.instance_id in listed else ()
        if not reads.hosts_table:
            return ()
        return tuple(each for each in by_launch.get(row.launch_id, []) if each.instance_id not in written)

    def sighted(row: HostRow) -> tuple[Instance, ...]:
        """What a complete read lists of the row's launch: its instance, or any that carries its launch ID."""
        if row.instance_id is not None:
            return instances_of(row)
        return tuple(by_launch.get(row.launch_id, []))

    ends: list[End] = []
    writes: list[InstanceWrite] = []
    enrolments: list[HostRequest] = []
    revocations: list[HostRequest] = []
    terminations: dict[str, TerminationReason] = {}
    deletions: list[Deletion] = []
    marks_set: list[RowMark] = []
    marks_cleared: list[RowMark] = []
    failed: Counter[str] = Counter()
    # The instances a row names, read or found by its launch ID: none is terminated for want of a row.
    # Gathered whole before any is checked, so the order of the rows changes nothing.
    named: set[str] = set(written)

    # Each row's reason to end, before any rule: which rows stay `launching` or `ready` in this run.
    reasons: dict[tuple[int, str], EndReason | None] = {}
    for row in inputs.rows:
        ending = row.state is HostState.ENDING
        reasons[(row.github_id, row.name)] = None if ending else _end_reason(row, inputs, instances_of(row))

    # An instance is written to one row at most: the instances of a launch ID that several rows
    # naming none carry are no one row's to write, and stay a sighting of each of them.
    unplaced = Counter(row.launch_id for row in inputs.rows if row.instance_id is None)

    def to_write(row: HostRow) -> Instance | None:
        """The instance the rule of a `launching` row with no instance writes to it."""
        if row.state is not HostState.LAUNCHING or row.instance_id is not None or now - row.created_at <= grace:
            return None
        if reasons[(row.github_id, row.name)] is not None or unplaced[row.launch_id] > 1:
            return None
        found = instances_of(row)
        return found[0] if found and found[0].private_address is not None else None

    # The instances a row read `launching` or `ready` holds: every one it names or finds. An `ending`
    # row terminates none of them. An end or a write of this run is conditional and may be refused,
    # so neither lets an instance go before a later run reads the row it made.
    held = {
        each.instance_id for row in inputs.rows if row.state is not HostState.ENDING for each in instances_of(row)
    } | {row.instance_id for row in inputs.rows if row.state is not HostState.ENDING and row.instance_id is not None}

    for row in inputs.rows:
        instances = instances_of(row)
        seen = sighted(row)
        claimed = {instance.instance_id for instance in instances}
        # A sighting clears the row's mark, whatever else the run does to the row.
        if row.unseen_since is not None and seen:
            marks_cleared.append(_mark(row, None))
        # The four reasons to end, for a row not already ending; an ended row gets no other rule.
        if row.state is not HostState.ENDING:
            reason = reasons[(row.github_id, row.name)]
            if reason is not None:
                ends.append(End(row.github_id, row.name, row.launch_id, row.state, row.version, now, reason))
                if reason is EndReason.READY_TIMEOUT:
                    failed[row.size] += 1
                named.update(claimed)
                continue

        if row.state is HostState.LAUNCHING and row.instance_id is not None:
            enrolments.append(_request(row, HostAction.ENROL))
        elif row.state is HostState.LAUNCHING and now - row.created_at > grace:
            if instances:
                first = to_write(row)
                if first is not None and first.private_address is not None:
                    # The first launched is written to the row. The others are named by no row only
                    # once a later run reads the row naming it: until then, the write may lose its
                    # condition to another that placed one of them, and each stays the row's.
                    writes.append(
                        InstanceWrite(
                            row.github_id,
                            row.name,
                            row.launch_id,
                            row.state,
                            first.instance_id,
                            first.private_address,
                            first.zone,
                        )
                    )
            elif reads.instances and not seen:
                if row.unseen_since is None:
                    marks_set.append(_mark(row, now))
                elif now > row.unseen_since:
                    deletions.append(_deletion(row))
        elif row.state is HostState.ENDING:
            key_done = row.key_hash is None or _key_revoked(row, inputs)
            if not key_done:
                revocations.append(_request(row, HostAction.REVOKE))
            for instance in instances:
                if instance.state not in GONE and instance.instance_id not in held:
                    terminations.setdefault(instance.instance_id, TerminationReason.ENDING)
            # The instance the row names, unlisted: EC2 not knowing it proves nothing, so it is asked again.
            if row.instance_id is not None and row.instance_id not in listed and row.instance_id not in held:
                terminations.setdefault(row.instance_id, TerminationReason.ENDING)
            if seen:
                # A row that names no instance knows it has every one only from a complete read.
                gone = all(each.state in GONE for each in seen) and (row.instance_id is not None or reads.instances)
            else:
                # An absence counts as the end only after `ending_row_hours`, in two complete reads.
                ending_since = row.ending_since if row.ending_since is not None else now
                long_ending = now - ending_since > settings.ending_row_hours * HOUR_SECONDS
                seen_before = row.unseen_since is not None and now > row.unseen_since
                gone = reads.instances and seen_before and long_ending
                if reads.instances and row.unseen_since is None:
                    marks_set.append(_mark(row, now))
            if key_done and gone:
                deletions.append(_deletion(row))
        named.update(claimed)

    # The rules of an instance, whatever its row says, after those of an `ending` row.
    for instance in sorted(inputs.instances, key=lambda each: each.instance_id):
        if instance.state in GONE or instance.instance_id in terminations:
            continue
        age = now - instance.launched_at
        if reads.hosts_table and instance.instance_id not in named and age > grace:
            terminations[instance.instance_id] = TerminationReason.NO_ROW
        elif age > LATEST_END_SECONDS:
            terminations[instance.instance_id] = TerminationReason.EIGHT_HOURS

    # The draining seats.
    seats_named = {row.seat for row in inputs.rows}
    students = {student.github_id: student for student in inputs.students}
    freed: list[SeatFreed] = []
    seat_marks_set: list[SeatMark] = []
    seat_marks_cleared: list[SeatMark] = []
    drain = settings.seat_drain_minutes * MINUTE_SECONDS
    for seat in inputs.seats:
        if seat.state is not SeatState.DRAINING or seat.holder is None:
            continue
        count = inputs.interfaces.get(seat.number)
        if seat.number in seats_named or (count is not None and count > 0):
            if seat.empty_since is not None:
                seat_marks_cleared.append(SeatMark(seat.number, seat.state, seat.holder, None))
            continue
        if not (reads.hosts_table and reads.network_interfaces and count == 0):
            continue
        if seat.empty_since is None:
            seat_marks_set.append(SeatMark(seat.number, seat.state, seat.holder, now))
        elif now - seat.empty_since >= drain:
            freed.append(SeatFreed(seat.number, seat.state, seat.holder, seat.empty_since, students.get(seat.holder)))

    return Decision(
        ends=tuple(sorted(ends, key=_row_order)),
        instance_writes=tuple(sorted(writes, key=_row_order)),
        enrolments=tuple(sorted(enrolments, key=_row_order)),
        revocations=tuple(sorted(revocations, key=_row_order)),
        terminations=tuple(Termination(name, terminations[name]) for name in sorted(terminations)),
        deletions=tuple(sorted(deletions, key=_row_order)),
        seats_freed=tuple(sorted(freed, key=lambda each: each.number)),
        row_marks_set=tuple(sorted(marks_set, key=_row_order)),
        row_marks_cleared=tuple(sorted(marks_cleared, key=_row_order)),
        seat_marks_set=tuple(sorted(seat_marks_set, key=lambda each: each.number)),
        seat_marks_cleared=tuple(sorted(seat_marks_cleared, key=lambda each: each.number)),
        failed_starts=tuple(sorted(failed.items())),
        incomplete=not (reads.hosts_table and reads.instances and reads.network_interfaces and reads.keys_table),
    )
