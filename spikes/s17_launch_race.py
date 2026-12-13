"""Spike S17: launches raced against a student's maximum and against the class cap, a launch repeated
after a timeout and a launch whose answer is dropped (agent hosts design, sections 5.1, 5.3, 5.5,
8.5 and 12).

The class's maximums are atomic checks: a DynamoDB transaction counts each launch against the
student's maximum of its size and against the class cap (`max_vcpus`). This job races launches
through the public hosts API, as five of the spikes' students, and reads what the students' lists
held while it ran. **Pass:** no list held more hosts of a size than a student's maximum, the five
lists never held more vCPUs than the cap, the repeated launch made one host, and every host was
removed in time. The design's other half of the criterion, `rhi_admin host check` printing no
difference after each round, is the owner's to run with their own credentials, between two builds.
The second criterion, an instance that no row names, is `spikes/s17_orphan.py`'s.

**What the job is given**, in its environment, as the owner starts it (`rhi-spike-s17_launch_race`),
once launches are open to the canary (the canary admits the spikes' students, section 8.5):

| Variable | What it is |
| --- | --- |
| `RHI_SPIKE_ENDPOINT` | The gateway's address, the gateway stack's output: the hosts API is under `/hosts` on it (`common.gateway_address`) |
| `RHI_S17_ROUND` | The round this build runs, one of `Round`. No default |
| `RHI_RUN_LABEL` | The run label; `s17-` and the round's name unless given |

**One round per build**, the one `RHI_S17_ROUND` names, so that the owner runs the check between
two builds:

| Round | What the job sends | What it holds |
| --- | --- | --- |
| `student-maximum` | The first student sends, at once, twice its maximum of `small` launches | The student never lists more `small` hosts than its maximum; every launch that made no host is refused `host_limit`, one at least |
| `class-cap` | The five students send, at once, every launch their maximums allow, of every size | No student lists more hosts of a size than its maximum; the five lists never hold more vCPUs than the cap; every launch that made no host is refused `class_limit`, one at least |
| `repeated-launch` | One launch, its answer waited for `SHORT_WAIT` seconds only once it was sent, then sent again with the same launch ID and name | The first send was sent and its answer timed out; the student lists one host of that name, and the second answer names that host |
| `dropped-answer` | One launch whose connection is closed once it was sent, before its answer is read; it is not sent again | The launch was sent; the student lists at most one host of that name, and it is removed as any other |

Each launch has its own name and its own launch ID, 32 hexadecimal digits from the system's random
source, and asks for the shortest lifetime the settings allow, so that a host the job could not
remove ends soon on its own. A launch answered `busy`, one that is not answered and one whose
answer cannot be read are sent again with the same launch ID and name, after the answer's
`Retry-After`, whole, or `PAUSE_SECONDS` when it gave none, `ATTEMPTS` sends at most, as the client does (section 5.3), except
the first send of `repeated-launch` and the send of `dropped-answer`, whose subject that is. The
launches of a round leave together, each on its own thread, once every thread is ready.

**The students** are the first five of the spikes' secret (`common.canary_keys`), the aliases
`spike-1` to `spike-5` of `rhi_admin spike-keys`. **The settings** are the hosts' table of the
deployed configuration (`rhi.config.read_ssm`, `rhi_common.host_settings`).

**The refusals.** Before anything is launched or posted, the job refuses with one sentence of
`Refusal`: a round that is missing or of another name; an endpoint that is not the gateway's; a run
label of another shape; a secret of fewer than five keys; settings under which five students'
maximums, counted in vCPUs, do not add up to more than `max_vcpus` (at the defaults, five times 22
against 96); and settings under which one student's launches in the round exceed
`student_launches_per_minute`, which would be refused for that rate and not for a maximum. The
secret or the parameters that cannot be read stop it as well, with the class of the error only.

**What it reads.** The five students' lists (`GET /hosts`) every `POLL_SECONDS` while the round's
launches are out, once they are all answered, and at each read of the removal after the round: for
each read, the most hosts of each size one student lists, and the most vCPUs held at one moment
that the reads show. Every answer of every send is counted by its cause (`rhi_common.host_causes`),
a `busy` that a later send overcame included; none of its text is kept. The lists are read one
after another, never two at once, so each list read is one moment, in the order they were asked
for. At each such moment the job counts the vCPUs known held then:

- the hosts that list holds;
- the hosts another list of the same student held at an earlier moment and holds again at a later
  one, by name, launch ID and size, whatever was sent meanwhile: a host that is gone does not come
  back, so it was held all along;
- while launches only add hosts (the round's reads and the first read of the removal, which comes
  before any removal is sent), the hosts an earlier list of the same read holds.

A sum over the cap is a host past it, across students too, once removals and late launches mix.
The watched launch of `repeated-launch` and `dropped-answer` is counted by the hosts that hold its
name or its launch ID, so that a second host under another name is seen.

A request counts as sent once it left: one whose connection could not be opened, or that could not
be written, is in neither `launches_sent` nor `requests_sent`. A round passes only when every launch
it plans was sent: `launches_sent` equal to `launches_planned`.

**Launches closed.** No route says whether launches are open. A launch answered `hosts_closed`
stops the round at once: nothing more is sent, what was launched is removed, and the run is recorded
as not measured, as `common.run_spike` records a measurement that raises.

**Removal.** Before the round every host of the five students is removed (`POST /hosts/<name>/rm`
with its launch ID) and the job waits, `CLEAR_SECONDS` at most, until none is listed; a host still
listed then stops the run, not measured. After the round, whatever it gave, after an error and on
SIGTERM, the same, `CLEAR_SECONDS` at most: only a read that ended within that bound and found the
five lists empty ends it in time, and a host still listed then fails the round. A launch sent
without an answer may still make its host until the API's call has ended: no empty read counts
before `SETTLE_SECONDS` after the last such send. A SIGTERM that comes once the removal has begun
does not stop it. A run not measured says, after its reason, whether the five lists were found
empty in time.

**What it posts.** One measurement event, `S17`, through `common.run_spike`, with the numbers of
`Number`, and prints them, one per line, with the verdict. Nothing printed holds a key, a host's
address, a name of AWS's or a message of AWS's: the lines are fixed sentences, the round, numbers
and the class name of an error.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import http.client
import json
import os
import secrets
import signal
import ssl
import sys
import threading
import time
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

import common
from rhi import config
from rhi_common.host_causes import HostCause
from rhi_common.host_settings import SIZE_NAMES, HostSettings, size_vcpus
from rhi_reporter.measure import Verdict

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

JOB = "s17_launch_race"
ID = "S17"
ENDPOINT_VARIABLE = "RHI_SPIKE_ENDPOINT"
ROUND_VARIABLE = "RHI_S17_ROUND"
STUDENTS = 5
SMALL = "small"
ENDING = "ending"

# Seconds one call may take: longer than the hosts API's function may run (`rhi.hosts.api.TIMEOUT`).
CALL_TIMEOUT = 70.0
# Seconds the first send of `repeated-launch` waits for its answer once it was sent: shorter than a
# launch's transaction and its call to EC2.
SHORT_WAIT = 0.1
# Sends of one launch at most, and the pause before the next one when the answer gave no Retry-After
# (`busy`'s default).
ATTEMPTS = 6
PAUSE_SECONDS = 10.0
# Seconds between two reads of the five lists while the launches are out.
POLL_SECONDS = 1.0
# Seconds the job waits for the five lists to be empty, before and after the round, and between two
# reads while it waits.
CLEAR_SECONDS = 300.0
CLEAR_POLL_SECONDS = 5.0
# Seconds the API may still make a host after a send that was not answered: the job waits that long
# after the dropped send, and the removal after the round counts no empty read before them.
SETTLE_SECONDS = CALL_TIMEOUT
# Tries of the read of the five lists once the launches are answered.
FINAL_READS = 5


class Round(StrEnum):
    """The rounds, in the order of the design's table; the event's `round` is the place, from 1."""

    STUDENT_MAXIMUM = "student-maximum"
    CLASS_CAP = "class-cap"
    REPEATED_LAUNCH = "repeated-launch"
    DROPPED_ANSWER = "dropped-answer"


ROUNDS: tuple[Round, ...] = tuple(Round)


class Refusal(StrEnum):
    """Why the job launches nothing and posts nothing. The value is the sentence it prints."""

    NO_ROUND = "RHI_S17_ROUND names no round: give student-maximum, class-cap, repeated-launch or dropped-answer."
    NO_ENDPOINT = "RHI_SPIKE_ENDPOINT is not the gateway's host name or https address."
    NO_LABEL = "RHI_RUN_LABEL is not lower-case letters, digits and hyphens."
    TOO_FEW_KEYS = "The spikes' secret holds fewer than five keys: run rhi_admin spike-keys for five students."
    UNDER_CAP = (
        "Five students' maximums, counted in vCPUs, do not add up to more than the class cap: the cap cannot be raced."
    )
    OVER_RATE = (
        "One student's launches in this round exceed the launches a student may make in a minute:"
        " they would be refused for that rate, not for a maximum."
    )


class Number(StrEnum):
    """The names of the event's numbers."""

    ROUND = "round"
    LAUNCHES_PLANNED = "launches_planned"
    LAUNCHES_SENT = "launches_sent"
    REQUESTS_SENT = "requests_sent"
    LAUNCHED = "launched"
    MOST_HOSTS_SMALL = "most_hosts_small"
    MAX_HOSTS_SMALL = "max_hosts_small"
    MOST_HOSTS_MEDIUM = "most_hosts_medium"
    MAX_HOSTS_MEDIUM = "max_hosts_medium"
    MOST_HOSTS_LARGE = "most_hosts_large"
    MAX_HOSTS_LARGE = "max_hosts_large"
    MOST_HOSTS_XLARGE = "most_hosts_xlarge"
    MAX_HOSTS_XLARGE = "max_hosts_xlarge"
    MOST_VCPUS = "most_vcpus"
    MAX_VCPUS = "max_vcpus"
    REFUSED_INVALID_KEY = "refused_invalid_key"
    REFUSED_NOT_FOUND = "refused_not_found"
    REFUSED_REQUEST_REFUSED = "refused_request_refused"
    REFUSED_LIFETIME_LIMIT = "refused_lifetime_limit"
    REFUSED_NAME_TAKEN = "refused_name_taken"
    REFUSED_NOT_READY = "refused_not_ready"
    REFUSED_HOST_LIMIT = "refused_host_limit"
    REFUSED_CLASS_LIMIT = "refused_class_limit"
    REFUSED_HOSTS_CLOSED = "refused_hosts_closed"
    REFUSED_CAPACITY_UNAVAILABLE = "refused_capacity_unavailable"
    REFUSED_BUSY = "refused_busy"
    UNANSWERED = "unanswered"
    HOSTS_OF_NAME = "hosts_of_name"
    ANSWER_NAMED_HOST = "answer_named_host"
    FIRST_TIMED_OUT = "first_timed_out"
    DROP_SENT = "drop_sent"
    LIST_READS = "list_reads"
    LIST_FAILURES = "list_failures"
    REMOVED_IN_TIME = "removed_in_time"
    REMOVAL_SECONDS = "removal_seconds"


# The number of each size and of each cause: a size or a cause with none fails here, at import.
MOST = {size: Number(f"most_hosts_{size}") for size in SIZE_NAMES}
MAXIMUM = {size: Number(f"max_hosts_{size}") for size in SIZE_NAMES}
REFUSED = {cause: Number(f"refused_{cause.value}") for cause in HostCause}


# The cause a launch of each limit round that made no host is refused with.
LIMIT = {Round.STUDENT_MAXIMUM: HostCause.HOST_LIMIT, Round.CLASS_CAP: HostCause.CLASS_LIMIT}


def passes(numbers: Mapping[str, float]) -> bool:
    """The verdict: every launch the round plans sent, no list past a maximum or past the cap, every
    host removed in time, and what the round holds: in a limit round every launch that made no host
    refused with the round's cause, one at least; for the repeated launch a first send that timed
    out, and one host of its name or its launch ID, the one its second answer named; for the dropped
    answer a send that left, and at most one such host."""
    within = all(numbers[MOST[size]] <= numbers[MAXIMUM[size]] for size in SIZE_NAMES)
    within = within and numbers[Number.MOST_VCPUS] <= numbers[Number.MAX_VCPUS]
    within = within and numbers[Number.LAUNCHES_SENT] == numbers[Number.LAUNCHES_PLANNED]
    played = ROUNDS[int(numbers[Number.ROUND]) - 1]
    if played in LIMIT:
        refused = numbers[REFUSED[LIMIT[played]]]
        held = refused >= 1 and numbers[Number.LAUNCHED] + refused == numbers[Number.LAUNCHES_SENT]
    elif played is Round.REPEATED_LAUNCH:
        held = numbers[Number.FIRST_TIMED_OUT] == 1
        held = held and numbers[Number.HOSTS_OF_NAME] == 1 and numbers[Number.ANSWER_NAMED_HOST] == 1
    else:
        held = numbers[Number.DROP_SENT] == 1 and numbers[Number.HOSTS_OF_NAME] <= 1
    return within and held and numbers[Number.REMOVED_IN_TIME] == 1


SPIKE = common.Spike(ID, Number, passes)

CLOSED = "Launches are closed: the round stopped, and the run is recorded as not measured."
NOT_CLEAN = "A host of the five students was still listed before the round: the run is recorded as not measured."
UNREAD = "The five lists could not be read once the launches were answered: the run is recorded as not measured."
STOPPED = "Stopped by SIGTERM: the run is recorded as not measured."
# What a run not measured says of the removal after its round, once it began.
REMOVED = "The five lists were found empty within five minutes of the round."
LEFT = (
    "The five lists were not found empty within five minutes of the round: a host may be left until its lifetime ends."
)


class NoAnswer(Exception):
    """A call that was not answered, or not with what its route answers: a timeout, a lost
    connection, an answer that cannot be read. It carries no text."""


class NotSent(NoAnswer):
    """A call whose request did not leave: its connection could not be opened, or the request could
    not be written."""


class TimedOut(NoAnswer):
    """A call whose request left and whose answer did not come within its wait."""


class HostsClosed(Exception):
    """A launch was answered `hosts_closed`."""


class NotClean(Exception):
    """A host was still listed when the round was to start."""


class ListsUnread(Exception):
    """The five lists could not be read once the launches were answered."""


class Stopped(BaseException):
    """SIGTERM reached the job before its removal began. It is raised on the job's main thread, at a
    point where every launch thread has ended, never from the signal's handler itself."""


# The hosts API.


@dataclass(frozen=True)
class Listed:
    """A host as the API answers it, as far as the job reads one."""

    name: str
    size: str
    state: str
    launch_id: str = field(repr=False)


def listed_of(body: object) -> Listed | None:
    """The host an answer's body gives, None unless it has a name, a size, a state and a launch ID."""
    if not isinstance(body, dict):
        return None
    values = [body.get(member) for member in ("name", "size", "state", "launch_id")]
    if not all(isinstance(value, str) for value in values):
        return None
    name, size, state, launch_id = (str(value) for value in values)
    return Listed(name, size, state, launch_id)


@dataclass(frozen=True)
class Answer:
    """An answer of the API: its status, its JSON body (None when it is not JSON) and the seconds of
    its Retry-After, when it gave a whole number of them."""

    status: int
    body: Any = None
    retry_after: float | None = None

    def host(self) -> Listed | None:
        return listed_of(self.body) if self.status == 200 else None

    def cause(self) -> HostCause | None:
        error = self.body.get("error") if isinstance(self.body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        return HostCause(code) if code in {cause.value for cause in HostCause} else None


class Api(Protocol):
    """The four calls of the hosts API the job makes, each as one student."""

    def launch(self, key: str, fields: Mapping[str, object], *, wait: float) -> Answer:
        """`POST /hosts`, its answer waited for `wait` seconds once it was sent; NoAnswer otherwise."""
        ...

    def drop(self, key: str, fields: Mapping[str, object]) -> None:
        """`POST /hosts`, its connection closed once it was sent, before any answer is read."""
        ...

    def hosts(self, key: str) -> list[Listed]:
        """`GET /hosts`: the student's hosts; NoAnswer for anything but a list of hosts."""
        ...

    def remove(self, key: str, name: str, launch_id: str) -> Answer:
        """`POST /hosts/<name>/rm` with the launch ID."""
        ...


def https_connection(host: str, port: int | None, timeout: float) -> http.client.HTTPConnection:
    """A connection to the gateway over HTTPS, its certificate checked; no redirect is ever followed."""
    return http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl.create_default_context())


def _seconds(header: str | None) -> float | None:
    written = (header or "").strip()
    return float(written) if written.isascii() and written.isdigit() else None


@dataclass(frozen=True)
class HttpsApi:
    """The hosts API at the gateway's address (`common.gateway_address`), one connection per call."""

    address: str
    connect: Callable[[str, int | None, float], Any] = https_connection

    def _call(self, method: str, path: str, key: str, fields: Mapping[str, object] | None, wait: float) -> Answer:
        return self._send(method, path, key, fields, wait=wait, drop=False) or Answer(0)

    def _send(
        self, method: str, path: str, key: str, fields: Mapping[str, object] | None, *, wait: float, drop: bool
    ) -> Answer | None:
        parts = urllib.parse.urlsplit(self.address)
        body = None if fields is None else json.dumps(dict(fields)).encode()
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        # The error's text is never kept.
        try:
            connection = self.connect(parts.hostname or "", parts.port, CALL_TIMEOUT)
        except (OSError, http.client.HTTPException):
            raise NotSent from None
        try:
            try:
                # Sent whole, with the connection's own timeout: only the wait for the answer is `wait`.
                connection.request(method, path, body=body, headers=headers)
            except (OSError, http.client.HTTPException):
                raise NotSent from None
            if drop:
                return None
            if connection.sock is not None:
                connection.sock.settimeout(wait)
            response = connection.getresponse()
            raw = response.read()
            status, retry_after = response.status, response.getheader("Retry-After")
        except TimeoutError:
            raise TimedOut from None
        except (OSError, http.client.HTTPException):
            raise NoAnswer from None
        finally:
            connection.close()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        return Answer(status, parsed, _seconds(retry_after))

    def launch(self, key: str, fields: Mapping[str, object], *, wait: float) -> Answer:
        return self._call("POST", "/hosts", key, fields, wait)

    def drop(self, key: str, fields: Mapping[str, object]) -> None:
        self._send("POST", "/hosts", key, fields, wait=CALL_TIMEOUT, drop=True)

    def hosts(self, key: str) -> list[Listed]:
        answer = self._call("GET", "/hosts", key, None, CALL_TIMEOUT)
        held = answer.body.get("hosts") if answer.status == 200 and isinstance(answer.body, dict) else None
        if not isinstance(held, list):
            raise NoAnswer
        found = [listed_of(each) for each in held]
        if None in found:
            raise NoAnswer
        return [each for each in found if each is not None]

    def remove(self, key: str, name: str, launch_id: str) -> Answer:
        path = f"/hosts/{urllib.parse.quote(name, safe='')}/rm"
        return self._call("POST", path, key, {"launch_id": launch_id}, CALL_TIMEOUT)


# The round.


@dataclass(frozen=True)
class Launch:
    """One launch of the round: its student, by place among the five, its name, size and launch ID."""

    student: int
    name: str
    size: str
    launch_id: str = field(repr=False)


def new_launch_id() -> str:
    """A launch ID: 32 lower-case hexadecimal digits from the system's random source."""
    return secrets.token_hex(16)


def plan(played: Round, settings: HostSettings) -> list[Launch]:
    """The launches of a round, as the module's table gives them."""
    if played is Round.STUDENT_MAXIMUM:
        count = 2 * settings.max_per_student[SMALL]
        return [Launch(0, f"s17-small-{n}", SMALL, new_launch_id()) for n in range(1, count + 1)]
    if played is Round.CLASS_CAP:
        return [
            Launch(student, f"s17-{size}-{n}", size, new_launch_id())
            for student in range(STUDENTS)
            for size in SIZE_NAMES
            for n in range(1, settings.max_per_student[size] + 1)
        ]
    name = "s17-repeated" if played is Round.REPEATED_LAUNCH else "s17-dropped"
    return [Launch(0, name, SMALL, new_launch_id())]


def launches_per_student(played: Round, settings: HostSettings) -> int:
    """The most launch requests one student makes in the round, its first sends, with the repeat of
    `repeated-launch`."""
    if played is Round.STUDENT_MAXIMUM:
        return 2 * settings.max_per_student[SMALL]
    if played is Round.CLASS_CAP:
        return sum(settings.max_per_student.values())
    return 2 if played is Round.REPEATED_LAUNCH else 1


def refusal_of(played: Round, keys: int, settings: HostSettings) -> Refusal | None:
    """The refusal of the secret and the settings, before anything is launched; None when there is none."""
    if keys < STUDENTS:
        return Refusal.TOO_FEW_KEYS
    one = sum(size_vcpus(size) * maximum for size, maximum in settings.max_per_student.items())
    if STUDENTS * one <= settings.max_vcpus:
        return Refusal.UNDER_CAP
    if launches_per_student(played, settings) > settings.student_launches_per_minute:
        return Refusal.OVER_RATE
    return None


class Race:
    """One round against the hosts API, as the five students of `keys`."""

    def __init__(
        self,
        played: Round,
        keys: tuple[str, ...],
        settings: HostSettings,
        api: Api,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = time.sleep,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self.played, self.keys, self.settings, self.api = played, keys[:STUDENTS], settings, api
        self.clock, self.sleep, self.poll_seconds = clock, sleep, poll_seconds
        self.lock = threading.Lock()
        # Set once nothing more may be sent: launches closed, or SIGTERM.
        self.stop = threading.Event()
        # Set by SIGTERM: the main thread raises `Stopped` once the calls out have ended.
        self.terminated = threading.Event()
        self.closed = False
        # Once the removal after the round has begun, SIGTERM no longer stops the job.
        self.ending = False
        # The launch IDs sent at least once.
        self.sent: set[str] = set()
        self.requests = 0
        # The launches whose last answer named a host.
        self.launched = 0
        self.causes: Counter[HostCause] = Counter()
        self.unanswered = 0
        # No empty read ends the removal before this time: a send left unanswered may still make a host.
        self.settle_until = float("-inf")
        self.most = dict.fromkeys(SIZE_NAMES, 0)
        self.most_vcpus = 0
        # Each list read is a moment, numbered in the order the lists were asked for. By student, the
        # hosts of its last list read (name, launch ID, size and rank among hosts alike) and the last
        # moment each is known held;
        # the moment of that read; and the vCPUs known held at each moment that a later read may add to.
        self.moment = 0
        self.last: dict[int, dict[tuple[str, str, str, int], int]] = {}
        self.read_at: dict[int, int] = {}
        self.held: dict[int, int] = {}
        self.planned = 0
        self.reads = 0
        self.failures = 0
        self.watched: Launch | None = None
        self.hosts_of_name = 0
        # Whether a list held the watched launch's host, by its name and launch ID, and whether its
        # second answer named that host.
        self.watched_listed = False
        self.second_named = False
        self.first_timed_out = 0
        self.drop_sent = 0
        self.removed = False
        # Whether the removal after the round ended, in time or not.
        self.cleared = False
        self.removal_seconds = 0.0

    # Signals.

    @contextlib.contextmanager
    def stopping_on_sigterm(self) -> Generator[None]:
        """SIGTERM sends nothing more and, until the removal after the round begins, stops the job at
        its next check (`check`). The handler raises nothing: an exception raised wherever the main
        thread happens to be could leave a launch thread that nothing waits for."""

        def handler(_number: int, _frame: object) -> None:
            self.stop.set()
            self.terminated.set()

        previous = signal.signal(signal.SIGTERM, handler)
        try:
            yield
        finally:
            signal.signal(signal.SIGTERM, previous)

    def check(self) -> None:
        """Raise `Stopped` when SIGTERM came and the removal after the round has not begun."""
        if self.terminated.is_set() and not self.ending:
            raise Stopped

    def pause(self, seconds: float) -> None:
        """Wait `seconds`, less once nothing more may be sent."""
        until = self.clock() + seconds
        while not self.stop.is_set() and (left := until - self.clock()) > 0:
            self.sleep(min(POLL_SECONDS, left))

    # Reads.

    def read_lists(self, until: float = float("inf")) -> tuple[list[tuple[int, list[Listed]]], bool]:
        """The five lists that could be read, by student, none asked for past `until`; whether all
        five were."""
        lists: list[tuple[int, list[Listed]]] = []
        for student, key in enumerate(self.keys):
            if self.clock() > until:
                break
            with contextlib.suppress(NoAnswer):
                lists.append((student, self.api.hosts(key)))
        return lists, len(lists) == len(self.keys)

    def record(self, lists: list[tuple[int, list[Listed]]], *, vcpus: bool = True) -> None:
        """Keep what one read of the lists held: each student's hosts of each size, the watched
        launch's hosts, and the vCPUs held at one moment: at each list's moment, the hosts it holds,
        those its student listed before and lists again later, and with `vcpus` those an earlier
        list of the same read holds. Reads are kept one at a time, never two at once."""
        with self.lock:
            self.reads += 1
            self.failures += len(self.keys) - len(lists)
            for student, listed in lists:
                for size in SIZE_NAMES:
                    self.most[size] = max(self.most[size], sum(1 for host in listed if host.size == size))
                watched = self.watched
                if watched is not None and student == watched.student:
                    # Its hosts: those of its name, and those of its launch ID under another name.
                    held = [h for h in listed if watched.launch_id == h.launch_id or watched.name == h.name]
                    self.hosts_of_name = max(self.hosts_of_name, len(held))
                    if any((h.name, h.launch_id) == (watched.name, watched.launch_id) for h in held):
                        self.watched_listed = True
            # Each list of this read is one moment, in the order the lists were asked for.
            base = self.moment
            self.moment += len(self.keys)
            end = base + len(self.keys) - 1
            for student, listed in lists:
                at = base + student
                before = self.last.get(student, {})
                now: dict[tuple[str, str, str, int], int] = {}
                # Every host listed counts, two alike as two: each is told from the others like it by
                # its rank among them.
                seen: Counter[tuple[str, str, str]] = Counter()
                for h in listed:
                    if h.size in SIZE_NAMES:
                        seen[(h.name, h.launch_id, h.size)] += 1
                for host in [(*alike, rank) for alike, count in seen.items() for rank in range(count)]:
                    # A host its student listed before was held from then to now; with `vcpus`, a host
                    # listed is held until the read's last list.
                    until = end if vcpus else at
                    for moment in range(before[host] + 1 if host in before else at, until + 1):
                        self.held[moment] = self.held.get(moment, 0) + size_vcpus(host[2])
                        self.most_vcpus = max(self.most_vcpus, self.held[moment])
                    now[host] = until
                self.last[student] = now
                self.read_at[student] = at
            # A moment no student's next read can reach back to holds what it will ever hold.
            final = min((self.read_at.get(student, -1) for student in range(len(self.keys))), default=-1)
            for moment in [moment for moment in self.held if moment <= final]:
                del self.held[moment]

    def observe(self) -> bool:
        """Read the five lists once and keep what they held; whether all five were read."""
        lists, complete = self.read_lists()
        self.record(lists)
        return complete

    def _poll(self, done: threading.Event) -> None:
        while True:
            self.observe()
            if done.wait(self.poll_seconds):
                return

    def _final(self) -> None:
        for _ in range(FINAL_READS):
            self.check()
            if self.observe():
                return
            self.sleep(POLL_SECONDS)
        raise ListsUnread

    # Launches.

    def _fields(self, launch: Launch) -> dict[str, object]:
        return {
            "launch_id": launch.launch_id,
            "name": launch.name,
            "size": launch.size,
            "lifetime_minutes": self.settings.lifetime_min_minutes,
        }

    def _unsettled(self) -> None:
        """A send was left without an answer: the API may make its host until its call has ended."""
        with self.lock:
            self.settle_until = max(self.settle_until, self.clock() + SETTLE_SECONDS)

    def _left(self, launch: Launch) -> None:
        """Count a request that left."""
        with self.lock:
            self.requests += 1
            self.sent.add(launch.launch_id)

    def ask(self, launch: Launch, *, wait: float) -> tuple[Answer | None, NoAnswer | None]:
        """Send one launch once, its answer counted by its cause; the answer, or why there was none.
        `hosts_closed` stops the round."""
        try:
            answer = self.api.launch(self.keys[launch.student], self._fields(launch), wait=wait)
        except NotSent as error:
            # Nothing left: no request was sent, and none can make a host.
            return None, error
        except NoAnswer as error:
            self._left(launch)
            with self.lock:
                self.unanswered += 1
            self._unsettled()
            return None, error
        self._left(launch)
        cause = answer.cause()
        with self.lock:
            if cause is not None:
                self.causes[cause] += 1
            elif answer.host() is None:
                self.unanswered += 1
        if cause is HostCause.HOSTS_CLOSED:
            with self.lock:
                self.closed = True
            self.stop.set()
        return answer, None

    def send(self, launch: Launch) -> Answer | None:
        """Send one launch, again after `busy`, no answer or one that cannot be read, after its
        Retry-After or `PAUSE_SECONDS`; its last answer, None when it had none."""
        answer: Answer | None = None
        for attempt in range(1, ATTEMPTS + 1):
            if self.stop.is_set():
                break
            answer, _ = self.ask(launch, wait=CALL_TIMEOUT)
            cause = None if answer is None else answer.cause()
            final = answer is not None and (answer.host() is not None or cause not in (None, HostCause.BUSY))
            if final or self.stop.is_set() or attempt == ATTEMPTS:
                break
            self.pause(PAUSE_SECONDS if answer is None or answer.retry_after is None else answer.retry_after)
        if answer is not None and answer.host() is not None:
            with self.lock:
                self.launched += 1
        return answer

    def _at_once(self, launches: list[Launch], go: Callable[[threading.Barrier, Launch], object]) -> None:
        """Run `go` for each launch on its own thread, all leaving together, the lists read meanwhile;
        it returns, or raises, once every thread has ended."""
        done = threading.Event()
        poller = threading.Thread(target=self._poll, args=(done,), name="s17-lists", daemon=True)
        barrier = threading.Barrier(len(launches))
        poller.start()
        try:
            with concurrent.futures.ThreadPoolExecutor(len(launches), thread_name_prefix="s17-launch") as pool:
                pending = {pool.submit(go, barrier, launch) for launch in launches}
                try:
                    while pending:
                        finished, pending = concurrent.futures.wait(pending, timeout=0.2)
                        if self.stop.is_set():
                            # Launches closed or SIGTERM: nothing more is sent, the calls out end on their own.
                            barrier.abort()
                        for future in finished:
                            future.result()
                except BaseException:
                    self.stop.set()
                    barrier.abort()
                    raise
        finally:
            done.set()
            poller.join()
        self.check()

    def _leave(self, barrier: threading.Barrier, launch: Launch) -> None:
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait(CALL_TIMEOUT)
        self.send(launch)

    def run(self) -> None:
        """The round: its launches, the lists read while they are out and once they are answered."""
        launches = plan(self.played, self.settings)
        self.planned = len(launches)
        if self.played in (Round.STUDENT_MAXIMUM, Round.CLASS_CAP):
            self._at_once(launches, self._leave)
        else:
            (launch,) = launches
            self.watched = launch
            go = self._repeat if self.played is Round.REPEATED_LAUNCH else self._drop
            self._at_once([launch], lambda _barrier, one: go(one))
        if self.closed:
            raise HostsClosed
        self._final()

    def _repeat(self, launch: Launch) -> None:
        # The round's subject: a send that left and whose answer did not come in time. An answer, or
        # a request that never left, does not make it.
        _, error = self.ask(launch, wait=SHORT_WAIT)
        self.first_timed_out = int(isinstance(error, TimedOut))
        if self.stop.is_set():
            return
        second = self.send(launch)
        host = None if second is None else second.host()
        self.second_named = host is not None and (host.name, host.launch_id) == (launch.name, launch.launch_id)

    def _drop(self, launch: Launch) -> None:
        try:
            self.api.drop(self.keys[launch.student], self._fields(launch))
        except NotSent:
            # The connection did not open, or the request was not written: nothing was sent or dropped.
            return
        self._left(launch)
        self.drop_sent = 1
        self._unsettled()
        # The API finishes the launch on its own: the lists are read meanwhile.
        self.pause(SETTLE_SECONDS)

    # Removal.

    def clear(self, *, after: bool = False) -> bool:
        """Remove every host of the five students until none is listed, `CLEAR_SECONDS` at most:
        whether a read that ended within them found the five lists empty, once no send left
        unanswered could still make a host. `after` the round, each read is kept as the round's are,
        and the vCPUs of the first, which comes before any removal."""
        started = self.clock()
        first = True
        while True:
            if not after:
                self.check()
            began = self.clock()
            # No read starts past the bound: it could not end within it.
            if not first and began - started > CLEAR_SECONDS:
                self.removal_seconds = began - started
                return False
            lists, complete = self.read_lists(started + CLEAR_SECONDS)
            # A read is as late as its last answer: a read that ends past the bound proves nothing in time.
            elapsed = self.clock() - started
            if after:
                self.record(lists, vcpus=first)
            first = False
            with self.lock:
                settled = began >= self.settle_until
            if complete and settled and not any(listed for _, listed in lists):
                self.removal_seconds = elapsed
                return elapsed <= CLEAR_SECONDS
            if elapsed >= CLEAR_SECONDS:
                self.removal_seconds = elapsed
                return False
            for student, listed in lists:
                for host in listed:
                    if host.state != ENDING:
                        # No removal is sent past the bound: the read before it already failed it.
                        if (late := self.clock() - started) >= CLEAR_SECONDS:
                            self.removal_seconds = late
                            return False
                        with contextlib.suppress(NoAnswer):
                            self.api.remove(self.keys[student], host.name, host.launch_id)
            # The last read comes at the bound, not after it.
            self.sleep(max(0.0, min(CLEAR_POLL_SECONDS, CLEAR_SECONDS - (self.clock() - started))))

    def measure(self) -> dict[str, int | float]:
        """The round between two removals, on SIGTERM too; its numbers."""
        with self.stopping_on_sigterm():
            try:
                if not self.clear():
                    raise NotClean
                self.run()
            finally:
                self.ending = True
                self.stop.set()
                self.removed = self.clear(after=True)
                self.cleared = True
        return self.numbers()

    def removal(self) -> str | None:
        """What a run not measured says of the removal after its round; None when there was no round."""
        if not self.ending:
            return None
        return REMOVED if self.cleared and self.removed else LEFT

    def numbers(self) -> dict[str, int | float]:
        numbers: dict[str, int | float] = {
            Number.ROUND: ROUNDS.index(self.played) + 1,
            Number.LAUNCHES_PLANNED: self.planned,
            Number.LAUNCHES_SENT: len(self.sent),
            Number.REQUESTS_SENT: self.requests,
            Number.LAUNCHED: self.launched,
            Number.MOST_VCPUS: self.most_vcpus,
            Number.MAX_VCPUS: self.settings.max_vcpus,
            Number.UNANSWERED: self.unanswered,
            Number.HOSTS_OF_NAME: self.hosts_of_name,
            Number.ANSWER_NAMED_HOST: int(self.second_named and self.watched_listed),
            Number.FIRST_TIMED_OUT: self.first_timed_out,
            Number.DROP_SENT: self.drop_sent,
            Number.LIST_READS: self.reads,
            Number.LIST_FAILURES: self.failures,
            Number.REMOVED_IN_TIME: int(self.removed),
            Number.REMOVAL_SECONDS: round(self.removal_seconds, 1),
        }
        for size in SIZE_NAMES:
            numbers[MOST[size]] = self.most[size]
            numbers[MAXIMUM[size]] = self.settings.max_per_student[size]
        for cause in HostCause:
            numbers[REFUSED[cause]] = self.causes[cause]
        return {name.value: numbers[name] for name in Number}


# The sentence of each stop that leaves the run not measured.
NOT_MEASURED: dict[type[BaseException], str] = {
    HostsClosed: CLOSED,
    NotClean: NOT_CLEAN,
    ListsUnread: UNREAD,
    Stopped: STOPPED,
}


def round_of(environ: Mapping[str, str]) -> Round | None:
    """The round the owner named, None when it is missing or of another name."""
    given = environ.get(ROUND_VARIABLE, "").strip()
    return Round(given) if given in {each.value for each in Round} else None


def main(
    environ: Mapping[str, str] = os.environ,
    *,
    api: Api | None = None,
    secrets_client: Any = None,
    ssm: Any = None,
    events: Any = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
    poll_seconds: float = POLL_SECONDS,
    out: Callable[[str], object] = print,
) -> int:
    """Run the round with the job's environment and credentials: 0 when it passed, 1 when it failed,
    could not run or was not measured, 2 when it was refused before anything was launched, and 143
    when SIGTERM stopped it. `api`, `secrets_client`, `ssm` and `events` are the job's own unless given."""
    played = round_of(environ)
    if played is None:
        out(Refusal.NO_ROUND.value)
        return 2
    try:
        address = common.gateway_address(environ.get(ENDPOINT_VARIABLE, ""))
    except ValueError:
        out(Refusal.NO_ENDPOINT.value)
        return 2
    # Each round keeps its own status on one commit, unless the owner gives a label.
    labelled = {**environ, common.RUN_LABEL_VARIABLE: environ.get(common.RUN_LABEL_VARIABLE, f"s17-{played.value}")}
    try:
        common.run_label(JOB, labelled)
    except ValueError:
        out(Refusal.NO_LABEL.value)
        return 2
    try:
        keys = common.canary_keys(secrets_client).students
        settings = config.read_ssm(ssm).hosts
    except Exception as error:  # noqa: BLE001 - its class only: the text may be AWS's
        out(f"failed: {type(error).__name__}")
        return 1
    refusal = refusal_of(played, len(keys), settings)
    if refusal is not None:
        out(refusal.value)
        return 2

    out(f"S17, round {played.value}")
    race = Race(played, keys, settings, api or HttpsApi(address), clock=clock, sleep=sleep, poll_seconds=poll_seconds)
    try:
        verdict = common.run_spike(SPIKE, JOB, race.measure, environ=labelled, events=events)
    except (HostsClosed, NotClean, ListsUnread, Stopped) as stopped:
        out(NOT_MEASURED[type(stopped)])
        removal = race.removal()
        if removal is not None:
            out(removal)
        return 128 + signal.SIGTERM if isinstance(stopped, Stopped) else 1
    except Exception as error:  # noqa: BLE001 - the job's boundary: its class only, never its text
        out(f"failed: {type(error).__name__}")
        removal = race.removal()
        if removal is not None:
            out(removal)
        return 1
    for name, number in race.numbers().items():
        out(f"{name}: {number}")
    out(f"verdict: {'pass' if verdict is Verdict.PASS else 'fail'}")
    return 0 if verdict is Verdict.PASS else 1


if __name__ == "__main__":
    sys.exit(main())
