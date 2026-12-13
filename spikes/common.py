"""What the validation spikes share (system design, sections 7.1, 8.4 and 12).

A spike is a short experiment with a pass condition. One that needs AWS runs as a pipeline job,
and each job is one module of this folder, which is on the import path: a spike imports this
module as `common`. Nothing here changes a pool: a spike reaches a pool through the gateway, as a
canary student, and reads what it measures from the Prometheus workspace. A job that runs on the
mock pool books that pool itself, through `scripts/pipeline/booking.py` (system design, section 12).

**Timing.** `Stopwatch` and `timed` count seconds on the monotonic clock.

**Samples.** `percentile` gives any percentile of samples and `median` the 50th. A percentile
that falls between two samples is interpolated between them, as Prometheus's own
`quantile_over_time` does, so a spike and a dashboard give one number for the same samples.

**The workspace.** `Workspace.read_series` runs a range query, and `Workspace.read_samples` an
instant query of a range selector, which answers each series' samples as they were scraped, each
with a request signed with SigV4 for the service `aps`; both return each series as its labels and
its samples.

**The canary students.** `canary_keys` reads their keys from the spikes' secret
(`rhi_common.spike_keys`), one key for each student.

**The gateway.** `Gateway` asks the gateway about one pool as a canary student: the pool's state in
the status. `gateway_address` makes its address from the gateway stack's output. The
canary key goes to the gateway over HTTPS only: an address of any other scheme is refused before
anything is sent, and the key is sent with no redirect the gateway answers.

**The session.** A job that needs GPU instances runs in a session the owner has booked for it, and
starts no machine: a request sent outside a session is answered that there is none. The owner
gives what the run needs when starting the build (`needs_of`): `RHI_SPIKE_INSTANCES`, the instances
it needs in service, 1 unless given, and `RHI_SPIKE_RUN_MINUTES`, how long it lasts, which has no
default. Before it sends anything the job calls `require_session`, which reads two items of the
pool-state table (`pool_state_table`, the table `RHI_SPIKE_POOL_STATE_TABLE` names): the pool's
session and the scaler's note. It passes when the session is active (`rhi_common.sessions`), the
note reads at least those instances in service, and the session ends no earlier than the run's
length from now. Otherwise it raises `SessionRefused` with one of three fixed reasons (`Refusal`):
`no-session`, `too-few-instances`, `session-too-short`.

**Posting.** A job cannot post a commit status. `run_spike` hands one run's numbers to the reporter
as the measurement event of `rhi_reporter.measure`, on the bus the variable `RHI_MEASUREMENT_BUS`
names, for the commit CodeBuild gives in `CODEBUILD_RESOLVED_SOURCE_VERSION`. A spike declares
itself as a `Spike`: its id, the enumeration of its numbers' names, and its pass condition as a
function of the numbers, from which the run's verdict follows.

**The run label.** One event is one run, and its label keeps two runs of one measurement apart.
The label is the variable `RHI_RUN_LABEL`, which the owner sets when starting the job; without
it, the job's name with its underscores replaced by hyphens (`s3-harness-task` for the job
`s3_harness_task`), so that two jobs never share a label by default. A label that is not lower-case
letters, digits and hyphens stops the job before it measures anything.

A spike that raises before it has its numbers still sends one event, with the verdict error and
no number, and the job then fails as it would have. No error raised here repeats text from AWS.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from rhi_common import sessions, spike_keys
from rhi_common.records import NOTE_RECORD, SESSION_RECORD, ScalerNote, Session
from rhi_reporter.measure import BUS_VARIABLE, Verdict, measurement_event

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

COMMIT_VARIABLE = "CODEBUILD_RESOLVED_SOURCE_VERSION"
RUN_LABEL_VARIABLE = "RHI_RUN_LABEL"
# What the owner gives a job that runs in a booked session: the stage's pool-state table, the pools
# stack's output; the instances the run needs in service; and the minutes the run lasts.
POOL_STATE_TABLE_VARIABLE = "RHI_SPIKE_POOL_STATE_TABLE"
INSTANCES_VARIABLE = "RHI_SPIKE_INSTANCES"
RUN_MINUTES_VARIABLE = "RHI_SPIKE_RUN_MINUTES"
DEFAULT_INSTANCES = 1

# The name Managed Prometheus signs its requests under.
SIGNING_SERVICE = "aps"
# How long one read of the workspace may take.
QUERY_TIMEOUT_SECONDS = 30
# Seconds: how long one answer of the gateway, its status, may take.
STATUS_TIMEOUT = 30

_RUN_LABEL = re.compile(r"[a-z0-9-]+")

type Numbers = Mapping[str, int | float]


# Timing.


class Stopwatch:
    """Counts seconds from the moment it is made, on a clock that never goes back."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started = clock()

    def seconds(self) -> float:
        """The seconds since the stopwatch was made."""
        return self._clock() - self._started


def timed[Result](action: Callable[[], Result], clock: Callable[[], float] = time.monotonic) -> tuple[Result, float]:
    """What `action` returns, and the seconds it took."""
    watch = Stopwatch(clock)
    result = action()
    return result, watch.seconds()


# Samples.


def percentile(samples: Iterable[float], percent: float) -> float:
    """The value `percent` percent of the samples are at or below, interpolated between the two
    samples it falls between. ValueError for no sample, a sample that is not a number, or a
    percentage outside 0 to 100."""
    ordered = sorted(samples)
    if not ordered or any(math.isnan(sample) for sample in ordered):
        raise ValueError("a percentile needs one sample or more, each a number")
    if not 0 <= percent <= 100:
        raise ValueError("a percentage is from 0 to 100")
    rank = (len(ordered) - 1) * percent / 100
    below = math.floor(rank)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (rank - below)


def median(samples: Iterable[float]) -> float:
    """The 50th percentile of the samples."""
    return percentile(samples, 50)


# The workspace.


@dataclass(frozen=True)
class Series:
    """One series of a query's answer: its labels, the name among them, and its samples (time in seconds, value)."""

    labels: Mapping[str, str]
    samples: tuple[tuple[float, float], ...]

    def values(self) -> list[float]:
        """The values of the samples, in the order of their times."""
        return [value for _, value in self.samples]


def send_with_urllib(url: str, headers: Mapping[str, str], body: bytes) -> bytes:
    """POSTs the body and returns the answer's; an answer that is not 2xx raises."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    with urllib.request.urlopen(request, timeout=QUERY_TIMEOUT_SECONDS) as answer:
        return answer.read()


@dataclass(frozen=True)
class Workspace:
    """The Prometheus workspace at the query address `url`, read with requests that the credentials
    given sign for the region given."""

    url: str
    region: str
    credentials: Any
    send: Callable[[str, Mapping[str, str], bytes], bytes] = send_with_urllib

    def read_series(self, query: str, *, start: float, end: float, step: float) -> list[Series]:
        """Every series the range query `query` returns from `start` to `end`, times in seconds since
        the epoch, one sample each `step` seconds. ValueError for an answer that is not a range query's."""
        return self._ask("query_range", {"query": query, "start": repr(start), "end": repr(end), "step": repr(step)})

    def read_samples(self, query: str, *, at: float) -> list[Series]:
        """Every series the range selector `query` (`name{...}[range]`) holds at `at`, time in seconds
        since the epoch: the samples scraped within its range, at the times they were scraped, which
        no stale marker is among. ValueError for an answer that holds anything else."""
        return self._ask("query", {"query": query, "time": repr(at)})

    def _ask(self, path: str, form: Mapping[str, str]) -> list[Series]:
        url = f"{self.url.rstrip('/')}/api/v1/{path}"
        body = urlencode(form).encode()
        request = AWSRequest(
            method="POST", url=url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        SigV4Auth(self.credentials, SIGNING_SERVICE, self.region).add_auth(request)
        return series_of(self.send(url, dict(request.headers.items()), body))


def series_of(answer: bytes | str) -> list[Series]:
    """The series an answer to a range query, or to an instant query of a range selector, holds, in
    the format of the Prometheus HTTP API. ValueError, which repeats nothing of the answer, for any
    other answer."""
    refusal = ValueError("the workspace's answer is not the result of a range query")
    try:
        held = json.loads(answer)
        if held["status"] != "success" or held["data"]["resultType"] != "matrix":
            raise refusal
        return [
            Series(
                labels={str(name): str(value) for name, value in one["metric"].items()},
                samples=tuple((float(at), float(value)) for at, value in one["values"]),
            )
            for one in held["data"]["result"]
        ]
    except (ValueError, TypeError, KeyError, AttributeError):
        # Whatever the parser or a missing field raised would quote the answer: it does not travel.
        raise refusal from None


# The canary students.


def canary_keys(secrets: Any = None) -> spike_keys.SpikeKeys:
    """The canary students' keys, from the spikes' secret. `secrets` is a Secrets Manager client of
    the AWS SDK; without it, one made with the job's own credentials."""
    return spike_keys.read(boto3.client("secretsmanager") if secrets is None else secrets)


# The gateway.


def gateway_address(endpoint: str) -> str:
    """The gateway's HTTPS address from `endpoint`: the gateway stack's output, a host name, or an
    `https://` address. ValueError for any other: the canary key is sent over HTTPS only."""
    address = endpoint.strip()
    if "://" not in address:
        address = f"https://{address}"
    parts = urllib.parse.urlsplit(address)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("the gateway's address is not a host name or an https address")
    return address.rstrip("/")


@dataclass(frozen=True)
class Gateway:
    """The gateway at `endpoint` (`gateway_address`), asked about the pool `pool` as the canary
    student of `key`."""

    endpoint: str
    pool: str
    key: str = field(repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "endpoint", gateway_address(self.endpoint))

    def _ask(self, method: str, path: str, body: bytes | None = None) -> Any:
        headers = {"Content-Type": "application/json"}
        request = urllib.request.Request(self.endpoint + path, data=body, headers=headers, method=method)
        # Sent with this request only: urllib does not copy it onto a redirect, so the key never
        # follows the gateway's answer to another address, of any scheme.
        request.add_unredirected_header("Authorization", f"Bearer {self.key}")
        with urllib.request.urlopen(request, timeout=STATUS_TIMEOUT) as answer:
            return json.loads(answer.read())

    def state(self) -> str:
        """The pool's state as the status gives it; empty when the status could not be read."""
        try:
            pools = self._ask("GET", "/status")["pools"]
            return next(str(record["state"]) for record in pools if record["model"] == self.pool)
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, StopIteration):
            return ""


# The session.


class Refusal(StrEnum):
    """Why a job may not run in the pool's session: the three reasons, and no other text."""

    NO_SESSION = "no-session"
    TOO_FEW_INSTANCES = "too-few-instances"
    SESSION_TOO_SHORT = "session-too-short"


class SessionRefused(Exception):
    """The pool's session does not carry the run: `reason` says why, and is the error's whole text."""

    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class Needs:
    """What a run needs of the pool's session: instances in service, and minutes."""

    instances: int
    run_minutes: int


def _whole(environ: Mapping[str, str], variable: str, default: int | None = None) -> int:
    written = environ.get(variable, "").strip()
    if not written and default is not None:
        return default
    # ASCII digits only: `int` takes more than a whole number written plainly.
    if not (written.isascii() and written.isdigit() and int(written) >= 1):
        raise ValueError(f"{variable} is a whole number of one or more")
    return int(written)


def needs_of(environ: Mapping[str, str]) -> Needs:
    """What the owner said the run needs: `RHI_SPIKE_INSTANCES`, 1 unless given, and
    `RHI_SPIKE_RUN_MINUTES`. ValueError when the minutes are not given, or when either is not a
    whole number of one or more: the job does not start."""
    return Needs(_whole(environ, INSTANCES_VARIABLE, DEFAULT_INSTANCES), _whole(environ, RUN_MINUTES_VARIABLE))


def pool_state_table(environ: Mapping[str, str]) -> Any:
    """The pool-state table `RHI_SPIKE_POOL_STATE_TABLE` names, read with the job's own credentials."""
    return boto3.Session().resource("dynamodb").Table(environ[POOL_STATE_TABLE_VARIABLE])


def require_session(
    table: Any, pool: str, *, instances: int, run_minutes: int, session_max_hours: int, now: Callable[[], float]
) -> None:
    """Passes when the pool's session carries a run of `run_minutes` on `instances` instances from
    now on; `SessionRefused` otherwise, with the first of the reasons that holds:

    - `no-session`: the pool's session record is not active, or there is none;
    - `too-few-instances`: the scaler's note reads fewer than `instances` in service, or there is none;
    - `session-too-short`: the session ends before `run_minutes` from now. Its end is the one
      every reader takes (`rhi_common.sessions.end`), at most `session_max_hours` long.

    `table` is the pool-state table, a DynamoDB table of the AWS SDK; both items are read strongly
    consistent, and nothing is written or sent. `now` is the clock, in seconds since the epoch: it
    is read once both items have been, so that the time the reads took is not counted as the
    session's."""

    def read(record: str) -> Any:
        return table.get_item(Key={"pool": pool, "record": record}, ConsistentRead=True).get("Item")

    held, noted = read(SESSION_RECORD), read(NOTE_RECORD)
    at = now()
    session = None if held is None else Session.from_item(held)
    if session is None or not sessions.is_active(session, int(at), session_max_hours=session_max_hours):
        raise SessionRefused(Refusal.NO_SESSION)
    in_service = 0 if noted is None else ScalerNote.from_item(noted).in_service
    if in_service < instances:
        raise SessionRefused(Refusal.TOO_FEW_INSTANCES)
    if sessions.end(session, session_max_hours=session_max_hours) < at + run_minutes * 60:
        raise SessionRefused(Refusal.SESSION_TOO_SHORT)


# Posting.


@dataclass(frozen=True)
class Spike:
    """What a spike declares: its id (`rhi_reporter.measure.IDS`), the enumeration of the names of
    its numbers, and its pass condition, which is given the numbers of a run and says whether they pass."""

    measurement: str
    names: type[StrEnum]
    passes: Callable[[Numbers], bool]

    def verdict(self, numbers: Numbers) -> Verdict:
        """Pass or fail: what the pass condition makes of these numbers."""
        return Verdict.PASS if self.passes(numbers) else Verdict.FAIL


def run_label(job: str, environ: Mapping[str, str]) -> str:
    """The label of this run of the job `job`: `RHI_RUN_LABEL` when it is set, and only without it
    the job's name with its underscores replaced by hyphens. ValueError for a label of another shape,
    which an empty one is."""
    label = environ.get(RUN_LABEL_VARIABLE, job.replace("_", "-"))
    if not _RUN_LABEL.fullmatch(label):
        raise ValueError("the run label is not lower-case letters, digits and hyphens")
    return label


def _send(events: Any, entry: Mapping[str, str]) -> None:
    answer = events.put_events(Entries=[entry])
    if answer.get("FailedEntryCount"):
        raise RuntimeError("the measurement bus did not take the event")


def run_spike(
    spike: Spike,
    job: str,
    measure: Callable[[], Numbers],
    *,
    environ: Mapping[str, str] | None = None,
    events: Any = None,
) -> Verdict:
    """Runs `measure`, which returns the numbers of one run of the spike under their declared
    names, and sends them with their verdict as one measurement event; returns the verdict.

    `job` is the job's name, the module's. `environ` is the job's environment, the process's own
    unless given, and `events` an EventBridge client of the AWS SDK, made with the job's own
    credentials unless given.

    The run label, the bus, the commit and the spike's declaration are checked before `measure`
    is called: ValueError, with nothing measured and nothing sent, when one is missing or of
    another shape. When `measure` raises, or returns what is not the declared names with finite
    numbers, one event is sent with the verdict error and no number, and the error is raised again.
    """
    environ = os.environ if environ is None else environ
    label = run_label(job, environ)
    bus, commit = environ.get(BUS_VARIABLE), environ.get(COMMIT_VARIABLE)
    if not bus or not commit:
        raise ValueError("the measurement bus or the commit is not in the job's environment")
    names = [name.value for name in spike.names]

    def event(verdict: Verdict, numbers: Numbers) -> dict[str, str]:
        return measurement_event(spike.measurement, label, verdict, numbers, names=names, commit=commit, bus=bus)

    # Built before anything is measured: it refuses an id, a commit or a name of another shape.
    not_measured = event(Verdict.NOT_MEASURED, {})
    if events is None:
        events = boto3.client("events")
    try:
        numbers = dict(measure())
        verdict = spike.verdict(numbers)
        entry = event(verdict, numbers)
    except BaseException:
        # Whatever ends the measurement, an exit included: the run is recorded as not measured.
        _send(events, not_measured)
        raise
    _send(events, entry)
    return verdict
