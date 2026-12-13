"""The agent hosts' series in Managed Prometheus (agent hosts, section 7): each series' name, kind
and labels, for the three functions that send them and for the Hosts dashboard, as
`rhi_common.engine_metrics` names the engines'.

| Series | Kind | Labels | Sent by |
| --- | --- | --- | --- |
| `rhi_hosts_hosts` | gauge | `size`, `state` | sweeper |
| `rhi_hosts_student_hosts` | gauge | `alias`, `size` | sweeper |
| `rhi_hosts_vcpus_in_use` | gauge | | sweeper |
| `rhi_hosts_vcpus_cap` | gauge | | sweeper |
| `rhi_hosts_seats` | gauge | `state` | sweeper |
| `rhi_hosts_oldest_instance_age_seconds` | gauge | | sweeper |
| `rhi_hosts_count_difference` | gauge | `count` | sweeper |
| `rhi_hosts_sweeper_last_completed_run_seconds` | gauge | | sweeper |
| `rhi_hosts_sweeper_incomplete_runs_total` | counter | | sweeper |
| `rhi_hosts_failed_starts_total` | counter | `size` | sweeper |
| `rhi_hosts_launches_total` | counter | `size`, `process` | hosts API |
| `rhi_hosts_refusals_total` | counter | `cause`, `process` | hosts API |
| `rhi_hosts_connections_total` | counter | `size`, `process` | hosts API |
| `rhi_hosts_launch_to_ready_seconds` | gauge | `size`, `process` | host issuer |
| `rhi_hosts_enrolment_seconds` | gauge | `size`, `process` | host issuer |
| `rhi_hosts_enrolment_attempts_total` | counter | `outcome`, `process` | host issuer |

**Labels.** Every label but `alias` and `process` takes its values from a fixed vocabulary, which
`SPECS` gives with each series: the sizes of `rhi_common.host_settings`, the states of a row or of a
seat and the causes of `rhi_common.host_records` and `rhi_common.host_causes`, the outcomes of the
host issuer's enrolment attempt (`rhi_issuer.host_enrol.Outcome`, spelled here as a bundle of the
hosts API cannot import the issuer's package; its tests hold the two equal), and the three numbers
of `rhi_common.host_counts`. No label carries text from AWS, a key, a hash, an instance or an
address. `alias` is on `rhi_hosts_student_hosts` alone, the one series per student, which exists
only in Prometheus and never in CloudWatch (section 7).

**One process, one series.** The hosts API runs up to ten invocations at once and the host issuer
is invoked asynchronously: each of their series carries `process`, `PROCESS`, a random value made
once when the process imports this module. The sweeper runs one invocation at a time and its
series carry none. `Counters` keeps a process's counters as the scaler keeps its decisions: a
counter counts from the process's start, a series first sent starts with a zero one millisecond
before its first value, until a push of it lands, and the process's timestamps only grow, by at
least a millisecond a push.

**A push** goes to the workspace's remote-write address, `RHI_REMOTE_WRITE_URL`, signed with the
function's own credentials (`rhi_common.remote_write`). One that fails, from the variable to the
POST, is logged with the fixed sentence `PUSH_FAILED` and the error's class, and changes nothing
else of the invocation (`push`).
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostState, SeatState
from rhi_common.host_settings import SIZE_NAMES
from rhi_common.remote_write import Series

HOSTS = "rhi_hosts_hosts"
STUDENT_HOSTS = "rhi_hosts_student_hosts"
VCPUS_IN_USE = "rhi_hosts_vcpus_in_use"
VCPUS_CAP = "rhi_hosts_vcpus_cap"
SEATS = "rhi_hosts_seats"
OLDEST_INSTANCE_AGE = "rhi_hosts_oldest_instance_age_seconds"
COUNT_DIFFERENCE = "rhi_hosts_count_difference"
LAST_COMPLETED_RUN = "rhi_hosts_sweeper_last_completed_run_seconds"
INCOMPLETE_RUNS = "rhi_hosts_sweeper_incomplete_runs_total"
FAILED_STARTS = "rhi_hosts_failed_starts_total"
LAUNCHES = "rhi_hosts_launches_total"
REFUSALS = "rhi_hosts_refusals_total"
CONNECTIONS = "rhi_hosts_connections_total"
LAUNCH_TO_READY = "rhi_hosts_launch_to_ready_seconds"
ENROLMENT = "rhi_hosts_enrolment_seconds"
ENROLMENT_ATTEMPTS = "rhi_hosts_enrolment_attempts_total"

# The variable that holds the workspace's remote-write address, in each of the three functions.
REMOTE_WRITE_URL_VARIABLE = "RHI_REMOTE_WRITE_URL"
# The logger of a push that failed, the same for the three functions, and its fixed sentence.
LOGGER = logging.getLogger("rhi_common.host_metrics")
LOGGER.setLevel(logging.INFO)
PUSH_FAILED = "The hosts' metrics of this invocation were not pushed to Managed Prometheus."


class Kind(StrEnum):
    GAUGE = "gauge"
    COUNTER = "counter"


class Sender(StrEnum):
    """The function that sends a series."""

    SWEEPER = "sweeper"
    HOSTS_API = "hosts_api"
    HOST_ISSUER = "host_issuer"


class Count(StrEnum):
    """The three numbers of the comparison of the counts with the rows (`rhi_common.host_counts`)."""

    CLASS = "class"
    STUDENTS = "students"
    STUDENTS_DIFFERING = "students_differing"


# The host issuer's enrolment outcomes, `rhi_issuer.host_enrol.Outcome`'s fixed list.
OUTCOMES: tuple[str, ...] = (
    "enrolled",
    "not_launching",
    "instance_refused",
    "send_refused",
    "send_failed",
    "undeliverable",
    "delivery_timed_out",
    "execution_timed_out",
    "cancelled",
    "script_failed",
    "malformed",
    "no_result",
    "other",
    "not_on_roster",
    "generation_moved",
    "key_exists",
    "row_changed",
    "request_refused",
)
# The outcomes of an attempt that did not fail: every other attempt is a failed one.
NOT_FAILED: frozenset[str] = frozenset({"enrolled", "not_launching", "instance_refused"})

# The labels whose values come from no vocabulary: a student's alias, a process's random value.
ALIAS = "alias"
PROCESS_LABEL = "process"
SIZES: tuple[str, ...] = SIZE_NAMES
HOST_STATES: tuple[str, ...] = tuple(state.value for state in HostState)
SEAT_STATES: tuple[str, ...] = tuple(state.value for state in SeatState)
CAUSES: tuple[str, ...] = tuple(cause.value for cause in HostCause)
COUNTS: tuple[str, ...] = tuple(count.value for count in Count)


@dataclass(frozen=True)
class Spec:
    """One series: its kind, its labels in order, who sends it, and each label's vocabulary; a label
    with none (`alias`, `process`) is absent from `vocabularies`."""

    name: str
    kind: Kind
    labels: tuple[str, ...]
    sender: Sender
    vocabularies: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: MappingProxyType({}))


def _spec(name: str, kind: Kind, sender: Sender, **labels: tuple[str, ...] | None) -> Spec:
    vocabularies = {label: words for label, words in labels.items() if words is not None}
    return Spec(name, kind, tuple(labels), sender, MappingProxyType(vocabularies))


_GAUGE, _COUNTER = Kind.GAUGE, Kind.COUNTER
_SWEEPER, _API, _ISSUER = Sender.SWEEPER, Sender.HOSTS_API, Sender.HOST_ISSUER
SPECS: Mapping[str, Spec] = MappingProxyType(
    {
        spec.name: spec
        for spec in (
            _spec(HOSTS, _GAUGE, _SWEEPER, size=SIZES, state=HOST_STATES),
            _spec(STUDENT_HOSTS, _GAUGE, _SWEEPER, alias=None, size=SIZES),
            _spec(VCPUS_IN_USE, _GAUGE, _SWEEPER),
            _spec(VCPUS_CAP, _GAUGE, _SWEEPER),
            _spec(SEATS, _GAUGE, _SWEEPER, state=SEAT_STATES),
            _spec(OLDEST_INSTANCE_AGE, _GAUGE, _SWEEPER),
            _spec(COUNT_DIFFERENCE, _GAUGE, _SWEEPER, count=COUNTS),
            _spec(LAST_COMPLETED_RUN, _GAUGE, _SWEEPER),
            _spec(INCOMPLETE_RUNS, _COUNTER, _SWEEPER),
            _spec(FAILED_STARTS, _COUNTER, _SWEEPER, size=SIZES),
            _spec(LAUNCHES, _COUNTER, _API, size=SIZES, process=None),
            _spec(REFUSALS, _COUNTER, _API, cause=CAUSES, process=None),
            _spec(CONNECTIONS, _COUNTER, _API, size=SIZES, process=None),
            _spec(LAUNCH_TO_READY, _GAUGE, _ISSUER, size=SIZES, process=None),
            _spec(ENROLMENT, _GAUGE, _ISSUER, size=SIZES, process=None),
            _spec(ENROLMENT_ATTEMPTS, _COUNTER, _ISSUER, outcome=OUTCOMES, process=None),
        )
    }
)

# This process's value of the label `process`, made once when the process starts.
PROCESS = secrets.token_hex(8)

Labels = tuple[tuple[str, str], ...]


@dataclass
class Counters:
    """The counters one process has counted, by series and labels, and its last timestamp."""

    counts: dict[tuple[str, Labels], int] = field(default_factory=dict)
    # The series this process has not sent yet: their first push starts them with a zero.
    unsent: set[tuple[str, Labels]] = field(default_factory=set)
    last_milliseconds: int | None = None

    def add(self, name: str, labels: Labels = (), by: int = 1) -> None:
        """Counts `by` more on the series, which starts at 0 for the process."""
        key = (name, labels)
        if key not in self.counts:
            self.counts[key] = 0
            self.unsent.add(key)
        self.counts[key] += by

    def stamp(self, milliseconds: int) -> int:
        """The timestamp for a push at `milliseconds`: later than every push before it."""
        if self.last_milliseconds is not None and milliseconds <= self.last_milliseconds:
            milliseconds = self.last_milliseconds + 1
        self.last_milliseconds = milliseconds
        return milliseconds

    def series(self, milliseconds: int) -> list[Series]:
        """Every counter at the stamped time `milliseconds`, a series not yet sent starting with a
        zero one millisecond before. A series stays unsent until a push of it lands (`sent`)."""
        out = []
        for key, value in sorted(self.counts.items()):
            samples: tuple[tuple[float, int], ...] = ((float(value), milliseconds),)
            if key in self.unsent:
                samples = ((0.0, milliseconds - 1), *samples)
            out.append(Series(key[0], key[1], samples))
        return out

    def sent(self, series: Iterable[Series]) -> None:
        """Marks the counters among `series`, whose push landed, as sent: their zero is behind them."""
        self.unsent.difference_update((one.name, one.labels) for one in series)


def gauge(name: str, labels: Labels, value: float, milliseconds: int) -> Series:
    """One sample of a gauge."""
    return Series(name, labels, ((float(value), milliseconds),))


class Writer(Protocol):
    def push(self, series: Iterable[Series]) -> None: ...


def push(series: Sequence[Series], writer: Callable[[], Writer], counters: Counters | None = None) -> bool:
    """Pushes the series with the writer `writer` makes, and marks them sent on `counters` when the
    push lands; whatever fails, the writer's making included, is logged on `LOGGER` as `PUSH_FAILED`
    with the error's class alone, leaves the counters unsent, and gives `False`."""
    try:
        writer().push(series)
    except Exception as error:  # noqa: BLE001 - a lost push only leaves a gap: the invocation's work and answer stand
        line = {"event": "hosts_metrics", "message": PUSH_FAILED, "error": type(error).__name__}
        LOGGER.warning(json.dumps(line, sort_keys=True))
        return False
    if counters is not None:
        counters.sent(series)
    return True
