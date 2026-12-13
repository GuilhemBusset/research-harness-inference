"""The scaler's metrics, sent to Managed Prometheus by signed remote write (system design, 7.1).

What the fleet dashboard shows of the scaler (section 7.2), per pool, on every run:

| Series | Kind | Labels | Value |
| --- | --- | --- | --- |
| `rhi_scaler_desired_capacity` | gauge | `pool` | The desired capacity the run decided |
| `rhi_scaler_instances_in_service` | gauge | `pool` | The instances in service the run read |
| `rhi_scaler_decisions_total` | counter | `pool`, `reason` | The decisions made with that reason |
| `rhi_scaler_session_active` | gauge | `pool` | 1 while the pool's session is active; 0 otherwise |
| `rhi_scaler_instances_requested` | gauge | `pool` | What the pool's session asks for now, 0 while none is active |
| `rhi_scaler_instances_waiting` | gauge | `pool` | The instances asked of AWS that have not come: the desired capacity less those starting and in service |
| `rhi_scaler_waiting_seconds` | gauge | `pool` | How long the pool has waited for them, 0 while nothing waits |
| `rhi_scaler_instances_starting` | gauge | `pool` | The instances starting the run read |
| `rhi_scaler_instances_draining` | gauge | `pool` | The instances draining the run read |
| `rhi_scaler_session_starts_at_seconds` | gauge | `pool` | The start of the pool's session, in seconds since the epoch |
| `rhi_scaler_session_ends_at_seconds` | gauge | `pool` | Its end (`rhi_common.sessions.end`), in seconds since the epoch |
| `rhi_scaler_launch_failure` | gauge | `pool`, `cause` | 1 for the cause in force, 0 for the other three |

What waits, since when and why (section 5.4) is the pool's note, as the run wrote it
(`rhi_scaler.aws_io.supply_note`): the series and the note hold the same numbers. The two series
of the session's window are sent while the pool's session has not ended, booked or active, and not
for a pool whose session has ended or that has none. The cause has one series for each of the four
words of `rhi_common.records.LaunchFailure`, on every run, so that a cause that ends reads 0
rather than stays at its last 1: at most one of the four is 1, and none is while nothing waits or
no launch has failed.

Every series carries the pool's label: the scaler sends none for the whole system. The only labels
are the pool's name, the decision's reason and the cause of a failed launch, the last two from
fixed vocabularies (`rhi_scaler.model.Reason`, `rhi_common.records.LaunchFailure`): no metric can
carry a student, or text from AWS.

The function keeps nothing between runs but what its process holds, so the counter counts from
the process's start, and Prometheus reads a smaller value as a restart (as it does for any
process). A series a process sends for the first time starts with a zero one millisecond before
its first value, so that the first decision of a process is counted by `increase()` too.

The samples carry the run's time in milliseconds, not the decision clock's whole second: two runs
in one second would otherwise send two values of a counter at one timestamp, and Prometheus keeps
only the first. Within a process the timestamps only grow, by at least a millisecond a run.

Remote write, its encoding and its signed sender are `rhi_common.remote_write`'s, shared with the
functions of the agent hosts; they are imported here, and named from here as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from rhi_common import sessions
from rhi_common.records import LaunchFailure, ScalerNote
from rhi_common.remote_write import RemoteWriter, Series, decode, encode
from rhi_scaler.model import Decision, Inputs, PoolInputs

DESIRED_CAPACITY = "rhi_scaler_desired_capacity"
INSTANCES_IN_SERVICE = "rhi_scaler_instances_in_service"
DECISIONS = "rhi_scaler_decisions_total"
GAUGES = (DESIRED_CAPACITY, INSTANCES_IN_SERVICE)
SESSION_ACTIVE = "rhi_scaler_session_active"
INSTANCES_REQUESTED = "rhi_scaler_instances_requested"
INSTANCES_WAITING = "rhi_scaler_instances_waiting"
WAITING_SECONDS = "rhi_scaler_waiting_seconds"
INSTANCES_STARTING = "rhi_scaler_instances_starting"
INSTANCES_DRAINING = "rhi_scaler_instances_draining"
# What each pool's note gives on every run, with the pool's label.
SUPPLY_GAUGES = (
    SESSION_ACTIVE,
    INSTANCES_REQUESTED,
    INSTANCES_WAITING,
    WAITING_SECONDS,
    INSTANCES_STARTING,
    INSTANCES_DRAINING,
)
# The window of a pool's session, sent while the session has not ended.
SESSION_STARTS_AT = "rhi_scaler_session_starts_at_seconds"
SESSION_ENDS_AT = "rhi_scaler_session_ends_at_seconds"
# Why the pool's last launch failed: one series for each cause, with the labels pool and cause.
LAUNCH_FAILURE = "rhi_scaler_launch_failure"

# The handler and the tests take the remote write from here as before it moved to `rhi_common`.
__all__ = [
    "DECISIONS",
    "DESIRED_CAPACITY",
    "GAUGES",
    "INSTANCES_DRAINING",
    "INSTANCES_IN_SERVICE",
    "INSTANCES_REQUESTED",
    "INSTANCES_STARTING",
    "INSTANCES_WAITING",
    "LAUNCH_FAILURE",
    "SESSION_ACTIVE",
    "SESSION_ENDS_AT",
    "SESSION_STARTS_AT",
    "SUPPLY_GAUGES",
    "WAITING_SECONDS",
    "DecisionCounts",
    "RemoteWriter",
    "Series",
    "decode",
    "encode",
    "fleet_series",
    "supply_gauges",
]


@dataclass
class DecisionCounts:
    """The decisions this process has made, by pool and reason."""

    counts: dict[tuple[str, str], int] = field(default_factory=dict)
    # The timestamp of this process's last run, so that no two runs share one.
    last_milliseconds: int | None = None

    def add(self, pool: str, reason: str) -> None:
        self.counts[(pool, reason)] = self.counts.get((pool, reason), 0) + 1

    def stamp(self, milliseconds: int) -> int:
        """The timestamp for a run at `milliseconds`: later than every run before it."""
        if self.last_milliseconds is not None and milliseconds <= self.last_milliseconds:
            milliseconds = self.last_milliseconds + 1
        self.last_milliseconds = milliseconds
        return milliseconds


def supply_gauges(pool: PoolInputs, note: ScalerNote, now: int, session_max_hours: int) -> dict[str, int]:
    """What one pool's note and session give at the time `now`, by series: what the pool was asked
    and what waits, and the session's window while the session has not ended."""
    session = pool.session
    gauges = {
        SESSION_ACTIVE: int(sessions.is_active(session, now, session_max_hours=session_max_hours)),
        INSTANCES_REQUESTED: note.requested,
        INSTANCES_WAITING: note.waiting,
        WAITING_SECONDS: 0 if note.waiting_since is None else max(0, now - note.waiting_since),
        INSTANCES_STARTING: note.starting,
        INSTANCES_DRAINING: note.draining,
    }
    if session is not None and now < sessions.end(session, session_max_hours=session_max_hours):
        gauges[SESSION_STARTS_AT] = session.starts_at
        gauges[SESSION_ENDS_AT] = sessions.end(session, session_max_hours=session_max_hours)
    return gauges


def fleet_series(
    inputs: Inputs,
    decision: Decision,
    counts: DecisionCounts,
    milliseconds: int | None = None,
    *,
    notes: Mapping[str, ScalerNote],
) -> list[Series]:
    """Counts this run's decisions, and returns every series to send for it, pool by pool.

    `milliseconds` is the run's time; without it, the decision clock's second. `notes` holds each
    pool's note as the run wrote it (`rhi_scaler.aws_io.apply`): what the pool was asked, what
    waits and why.
    """
    milliseconds = counts.stamp(inputs.now * 1000 if milliseconds is None else milliseconds)
    read_pools = {pool.config.name: pool for pool in inputs.pools}
    out: list[Series] = []
    for pool in decision.pools:
        read, note = read_pools[pool.pool], notes[pool.pool]
        gauges = {
            DESIRED_CAPACITY: pool.desired,
            INSTANCES_IN_SERVICE: len(read.supply.in_service),
            **supply_gauges(read, note, inputs.now, inputs.session_max_hours),
        }
        out.extend(
            Series(name, (("pool", pool.pool),), ((float(value), milliseconds),)) for name, value in gauges.items()
        )
        out.extend(
            Series(
                LAUNCH_FAILURE,
                (("pool", pool.pool), ("cause", cause.value)),
                ((1.0 if note.launch_failure is cause else 0.0, milliseconds),),
            )
            for cause in LaunchFailure
        )
        first = (pool.pool, pool.reason.value) not in counts.counts
        counts.add(pool.pool, pool.reason.value)
        for (name, reason), value in sorted(counts.counts.items()):
            if name != pool.pool:
                continue
            samples = ((float(value), milliseconds),)
            if first and reason == pool.reason.value:
                samples = ((0.0, milliseconds - 1), *samples)
            out.append(Series(DECISIONS, (("pool", name), ("reason", reason)), samples))
    return out
