"""The sweeper's and the hosts API's series in Managed Prometheus (agent hosts, section 7); their
names, kinds and labels are `rhi_common.host_metrics`'.

**The sweeper** sends its series at the end of every run, from what the run read and decided
(`rhi_hosts.sweeper.SweeperRun`) and the run's time: `sweeper_series` is a function of those and
of the counters its process has counted. A gauge that rests on a read that was incomplete is not
sent in that run, so that a partial read never shows as a fall:

| Series | Rests on |
| --- | --- |
| `rhi_hosts_hosts`, `rhi_hosts_student_hosts`, `rhi_hosts_seats` | The hosts table's read |
| `rhi_hosts_vcpus_in_use` | The hosts table's read, and the class record it found |
| `rhi_hosts_oldest_instance_age_seconds` | The instances' read |
| `rhi_hosts_count_difference` | The comparison, made only from a complete read of the hosts table |
| `rhi_hosts_sweeper_last_completed_run_seconds` | A completed run: sent by that run alone |
| `rhi_hosts_vcpus_cap` | No read: the settings' `max_vcpus`, sent at every run |

`rhi_hosts_hosts` has one series for each size and each state, 0 included; `rhi_hosts_seats` one
for each seat state, over the deployment's seats alone, a seat with no item counting as free, as a
launch reads it: the item of a seat the deployment no longer has counts nowhere.
The two counters count the incomplete runs and the failed starts by size, each from 0 at the
process's start for every size.

**The hosts API** counts, for its process, the launches whose row was written by size, the
launch requests refused by cause and the connections opened by the host's size, from the
`LaunchOutcome` that `HostsApi.serve` gives (`api_series`), and sends them only when a count
changed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from typing import TYPE_CHECKING

from rhi_common import host_metrics
from rhi_common.host_metrics import Counters, Labels, gauge
from rhi_common.host_records import SeatState
from rhi_hosts.cloudwatch import oldest_instance_age

if TYPE_CHECKING:
    # The sweeper and the API's handler import this module: their types are named for the checker alone.
    from rhi_common.remote_write import Series
    from rhi_hosts.api import LaunchOutcome
    from rhi_hosts.sweeper import SweeperRun

# The counters of this process: the sweeper's, and the hosts API's.
SWEEPER_COUNTERS = Counters()
API_COUNTERS = Counters()


def sweeper_series(
    run: SweeperRun, counters: Counters, milliseconds: int, *, seat_numbers: Collection[int]
) -> list[Series]:
    """Counts the run, and returns every series to send for it at the time `milliseconds`.

    `seat_numbers` is every seat of the deployment, from the seats' variable.
    """
    inputs, reads = run.inputs, run.inputs.reads
    stamp = counters.stamp(milliseconds)
    out = [gauge(host_metrics.VCPUS_CAP, (), inputs.settings.max_vcpus, stamp)]
    if reads.hosts_table:
        rows = Counter((row.size, row.state.value) for row in inputs.rows)
        out += [
            gauge(host_metrics.HOSTS, (("size", size), ("state", state)), rows[size, state], stamp)
            for size in host_metrics.SIZES
            for state in host_metrics.HOST_STATES
        ]
        students = Counter((row.alias, row.size) for row in inputs.rows)
        out += [
            gauge(host_metrics.STUDENT_HOSTS, (("alias", alias), ("size", size)), held, stamp)
            for (alias, size), held in sorted(students.items())
        ]
        states = {seat.number: seat.state for seat in inputs.seats}
        seats = Counter(states.get(number, SeatState.FREE).value for number in set(seat_numbers))
        out += [gauge(host_metrics.SEATS, (("state", state),), seats[state], stamp) for state in host_metrics.SEAT_STATES]
        if inputs.class_record is not None:
            out.append(gauge(host_metrics.VCPUS_IN_USE, (), inputs.class_record.vcpus_in_use, stamp))
    if reads.instances:
        out.append(gauge(host_metrics.OLDEST_INSTANCE_AGE, (), oldest_instance_age(inputs), stamp))
    if run.comparison is not None:
        differences = {
            host_metrics.Count.CLASS: run.comparison.class_difference,
            host_metrics.Count.STUDENTS: run.comparison.students_difference,
            host_metrics.Count.STUDENTS_DIFFERING: run.comparison.differing_counts,
        }
        out += [gauge(host_metrics.COUNT_DIFFERENCE, (("count", c.value),), n, stamp) for c, n in differences.items()]
    if run.completed:
        out.append(gauge(host_metrics.LAST_COMPLETED_RUN, (), inputs.now, stamp))
    counters.add(host_metrics.INCOMPLETE_RUNS, by=0 if run.completed else 1)
    failed = dict(run.decision.failed_starts)
    for size in host_metrics.SIZES:
        counters.add(host_metrics.FAILED_STARTS, (("size", size),), by=failed.get(size, 0))
    return out + counters.series(stamp)


def api_series(outcome: LaunchOutcome | None, counters: Counters, milliseconds: int) -> list[Series]:
    """Counts a launch's or a connection's outcome for this process, and returns its counters at
    the time `milliseconds`; nothing when no count changed (an event that is neither a launch nor a
    connection opened, or a repeat)."""
    process: Labels = (("process", host_metrics.PROCESS),)
    changed = False
    if outcome is not None and outcome.connected_size is not None:
        counters.add(host_metrics.CONNECTIONS, (("size", outcome.connected_size), *process))
        changed = True
    if outcome is not None and outcome.landed_size is not None:
        counters.add(host_metrics.LAUNCHES, (("size", outcome.landed_size), *process))
        changed = True
    if outcome is not None and outcome.refusal is not None:
        counters.add(host_metrics.REFUSALS, (("cause", outcome.refusal.value), *process))
        changed = True
    return counters.series(counters.stamp(milliseconds)) if changed else []
