"""Spike S17's job: launches raced through the hosts API as five of the spikes' students, against
stand-ins for the API, the spikes' secret, the configuration's parameters and the measurement bus,
with no network.
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import signal
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

import common
import s17_launch_race as race
from rhi import config
from rhi_common.host_causes import HostCause
from rhi_common.host_settings import HostSettings, size_vcpus
from rhi_common.keys import generate_key
from rhi_common.spike_keys import SpikeKeys
from rhi_reporter.measure import BUS_VARIABLE, Run, Verdict, decode, read_event
from s17_launch_race import Answer, Listed, NoAnswer, Number

if TYPE_CHECKING:
    from collections.abc import Mapping

EXAMPLE = config.load({"RHI_CONFIG": "example"})


class Hosts:
    """Stands for the hosts API: each student's hosts, with its maximums, the class cap and the
    launch IDs kept as the API keeps them, or broken where a test asks: `past_maximum` and
    `past_cap` launches admitted past the rule, a repeat that makes a second host (`double`),
    `hosts_closed` after `closed_after` launches, `busy` for the first ones, the two limits' causes
    swapped (`swapped`), hosts listed under another name than the one they were launched and
    answered with (`listed_renamed`), answers that name another host than the one launched
    (`answered_renamed`), a launch of the name `never_sent` that never leaves, the host of a timed-out send
    held under another name, so that its repeat makes a second one (`moved`), a small host more once the
    first removal comes (`late_host`), or for a student who held none (`late_elsewhere`), removals
    that each take `removal_takes` seconds, removals that take only after `removed_after` seconds, and
    launches whose host is listed a second after it was made, their answer lost (`slow`). An
    answer waited for less than a call's whole time comes too late, unless `at_once`, or does not
    leave with `unsent`; a removed host is listed once, ending, then is gone."""

    def __init__(
        self,
        settings: HostSettings,
        clock: Clock,
        *,
        past_maximum: int = 0,
        past_cap: int = 0,
        double: bool = False,
        closed_after: int | None = None,
        busy: int = 0,
        during_launch: Any = None,
        swapped: bool = False,
        at_once: bool = False,
        unsent: bool = False,
        listed_renamed: bool = False,
        answered_renamed: bool = False,
        never_sent: str | None = None,
        moved: bool = False,
        late_host: bool = False,
        late_elsewhere: bool = False,
        removal_takes: float = 0.0,
        removed_after: float | None = None,
        slow: bool = False,
    ) -> None:
        self.settings, self.clock = settings, clock
        self.past_maximum, self.past_cap, self.double = past_maximum, past_cap, double
        self.closed_after, self.busy, self.during_launch = closed_after, busy, during_launch
        self.swapped, self.at_once, self.unsent, self.moved = swapped, at_once, unsent, moved
        self.listed_renamed, self.answered_renamed, self.never_sent = listed_renamed, answered_renamed, never_sent
        self.late_host, self.late_elsewhere, self.removal_takes = late_host, late_elsewhere, removal_takes
        self.removed_after, self.slow = removed_after, slow
        self.lock = threading.Lock()
        self.rows: dict[str, list[Listed]] = {}
        # The time from which each launch ID's host is listed, for `slow`.
        self.shown: dict[str, float] = {}
        # Each launch call, dropped ones too: its student's key, its fields and whether it was dropped.
        self.calls: list[tuple[str, dict[str, Any], bool]] = []
        # Each launch call's time, by launch ID.
        self.times: dict[str, list[float]] = {}
        self.lists = 0
        self.removals = 0
        # Each removal's time.
        self.removed_at: list[float] = []

    @staticmethod
    def _answer(host: Listed) -> Answer:
        return Answer(200, {"name": host.name, "size": host.size, "state": host.state, "launch_id": host.launch_id})

    @staticmethod
    def _refused(cause: HostCause) -> Answer:
        return Answer(cause.status, {"error": {"code": cause.value, "message": cause.sentence}}, cause.retry_after)

    def _limit(self, cause: HostCause) -> Answer:
        swap = {HostCause.HOST_LIMIT: HostCause.CLASS_LIMIT, HostCause.CLASS_LIMIT: HostCause.HOST_LIMIT}
        return self._refused(swap[cause] if self.swapped else cause)

    def _launch(self, key: str, fields: Mapping[str, Any], dropped: bool) -> Answer:
        with self.lock:
            self.calls.append((key, dict(fields), dropped))
            self.times.setdefault(fields["launch_id"], []).append(self.clock())
            if self.during_launch is not None:
                self.during_launch()
            if self.closed_after is not None and len(self.calls) > self.closed_after:
                return self._refused(HostCause.HOSTS_CLOSED)
            if self.busy:
                self.busy -= 1
                busy = self._refused(HostCause.BUSY)
                return dataclasses.replace(busy, retry_after=self.settings.retry_after_busy_seconds)
            rows = self.rows.setdefault(key, [])
            name, size, launch_id = fields["name"], fields["size"], fields["launch_id"]
            same = [host for host in rows if host.name == name]
            if same and not (self.double and same[0].launch_id == launch_id):
                return self._answer(same[0]) if same[0].launch_id == launch_id else self._refused(HostCause.NAME_TAKEN)
            if sum(host.size == size for host in rows) >= self.settings.max_per_student[size]:
                if not self.past_maximum:
                    return self._limit(HostCause.HOST_LIMIT)
                self.past_maximum -= 1
            held = sum(size_vcpus(host.size) for hosts in self.rows.values() for host in hosts)
            if held + size_vcpus(size) > self.settings.max_vcpus:
                if not self.past_cap:
                    return self._limit(HostCause.CLASS_LIMIT)
                self.past_cap -= 1
            host = Listed(name, size, "launching", launch_id)
            rows.append(host)
            self.shown[launch_id] = self.clock() + (1 if self.slow else 0)
            return self._answer(host)

    def launch(self, key: str, fields: Mapping[str, Any], *, wait: float) -> Answer:
        if (self.unsent and wait < race.CALL_TIMEOUT) or fields["name"] == self.never_sent:
            raise race.NotSent
        answer = self._launch(key, fields, dropped=False)
        if self.answered_renamed and answer.status == 200:
            answer = dataclasses.replace(answer, body={**answer.body, "name": "other"})
        if self.slow or (wait < race.CALL_TIMEOUT and not self.at_once):
            if self.moved:
                with self.lock:
                    rows = self.rows[key]
                    rows[-1] = dataclasses.replace(rows[-1], name="moved")
            raise race.TimedOut
        return answer

    def drop(self, key: str, fields: Mapping[str, Any]) -> None:
        if self.unsent:
            raise race.NotSent
        self._launch(key, fields, dropped=True)

    def hosts(self, key: str) -> list[Listed]:
        with self.lock:
            self.lists += 1
            listed = [host for host in self.rows.get(key, []) if self.shown.get(host.launch_id, 0) <= self.clock()]
            self.rows[key] = [
                host for host in self.rows.get(key, []) if host not in listed or host.state != race.ENDING
            ]
            if self.listed_renamed:
                return [dataclasses.replace(host, name="other") for host in listed]
            return listed

    def remove(self, key: str, name: str, launch_id: str) -> Answer:
        with self.lock:
            self.removals += 1
            self.removed_at.append(self.clock())
            self.clock.sleep(self.removal_takes)
            rows = self.rows.setdefault(key, [])
            if self.removals == 1 and (self.late_host or self.late_elsewhere):
                late = rows if self.late_host else next(held for held in self.rows.values() if not held)
                late.append(Listed("late", "small", "launching", secrets.token_hex(16)))
                self.shown[late[-1].launch_id] = self.clock()
            if self.removed_after is None or self.clock() > self.removed_after:
                # A host listed under another name is removed by its launch ID.
                self.rows[key] = [
                    dataclasses.replace(h, state=race.ENDING)
                    if h.launch_id == launch_id and (h.name == name or self.listed_renamed)
                    else h
                    for h in rows
                ]
            return Answer(200, {})

    def left(self) -> int:
        return sum(len(hosts) for hosts in self.rows.values())

    def launches(self) -> list[dict[str, Any]]:
        return [fields for _, fields, dropped in self.calls if not dropped]


class Secrets:
    """Stands for Secrets Manager: the spikes' secret, of `count` keys."""

    def __init__(self, count: int) -> None:
        self.keys = SpikeKeys(students=tuple(generate_key() for _ in range(count)))

    def get_secret_value(self, *, SecretId: str) -> dict[str, str]:
        return {"SecretString": self.keys.to_json()}


class Parameters:
    """Stands for SSM: the example's parameters, with the hosts' table of `settings`."""

    def __init__(self, settings: HostSettings) -> None:
        self.texts = config.ssm_texts(dataclasses.replace(EXAMPLE, hosts=settings))

    def get_parameters_by_path(self, **_request: Any) -> dict[str, Any]:
        return {"Parameters": [{"Name": name, "Type": "String", "Value": text} for name, text in self.texts.items()]}


class Bus:
    """Stands for EventBridge: the entries it was given."""

    def __init__(self) -> None:
        self.entries: list[dict[str, str]] = []

    def put_events(self, *, Entries: list[dict[str, str]]) -> dict[str, Any]:
        self.entries += Entries
        return {"FailedEntryCount": 0}

    def runs(self) -> list[Run]:
        return [run for entry in self.entries for run in decode(read_event({"detail": json.loads(entry["Detail"])}))]


class Clock:
    """A clock that only a sleep moves."""

    def __init__(self) -> None:
        self.now = 0.0
        self.lock = threading.Lock()

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        with self.lock:
            self.now += seconds


@dataclasses.dataclass
class Ran:
    code: int
    hosts: Hosts
    bus: Bus
    lines: list[str]
    keys: tuple[str, ...]

    def run(self) -> Run:
        (run,) = self.bus.runs()
        return run


def terminating() -> Any:
    """A stand-in's hook that sends the job SIGTERM during its first launch."""
    sent: list[bool] = []

    def terminate() -> None:
        if not sent:
            sent.append(True)
            os.kill(os.getpid(), signal.SIGTERM)
            # The stand-in holds its lock meanwhile: the job's handler runs before any other launch.
            time.sleep(0.2)

    return terminate


def run_round(
    played: str | None,
    *,
    settings: HostSettings | None = None,
    keys: int = 5,
    label: str | None = None,
    **broken: Any,
) -> Ran:
    settings = HostSettings() if settings is None else settings
    bus, secret, clock, lines = Bus(), Secrets(keys), Clock(), []
    hosts = Hosts(settings, clock, **broken)
    environ = {
        race.ENDPOINT_VARIABLE: "hosts.example.com",
        BUS_VARIABLE: "rhi-measurements",
        common.COMMIT_VARIABLE: secrets.token_hex(20),
    }
    if played is not None:
        environ[race.ROUND_VARIABLE] = played
    if label is not None:
        environ[common.RUN_LABEL_VARIABLE] = label
    code = race.main(
        environ,
        api=hosts,
        secrets_client=secret,
        ssm=Parameters(settings),
        events=bus,
        clock=clock,
        sleep=clock.sleep,
        poll_seconds=0.001,
        out=lines.append,
    )
    printed = "\n".join(lines)
    assert not [key for key in secret.keys.students if key in printed]
    return Ran(code, hosts, bus, lines, secret.keys.students)


def test_student_maximum_sends_twice_the_maximum_and_holds_it() -> None:
    ran = run_round("student-maximum")
    launches = ran.hosts.launches()
    assert len(launches) == 6 and {key for key, _, _ in ran.hosts.calls} == {ran.keys[0]}
    assert {fields["size"] for fields in launches} == {"small"}
    assert len({fields["name"] for fields in launches}) == len({fields["launch_id"] for fields in launches}) == 6
    run = ran.run()
    assert (run.label, run.verdict, ran.code) == ("s17-student-maximum", Verdict.PASS, 0)
    numbers = run.numbers
    assert (numbers[Number.MOST_HOSTS_SMALL], numbers[Number.MAX_HOSTS_SMALL]) == (3, 3)
    assert (numbers[Number.REFUSED_HOST_LIMIT], numbers[Number.LAUNCHES_SENT], numbers[Number.REMOVED_IN_TIME]) == (
        3,
        6,
        1,
    )
    assert ran.hosts.left() == 0 and ran.hosts.removals == 3


def test_class_cap_sends_every_launch_the_maximums_allow_and_holds_the_cap() -> None:
    ran = run_round("class-cap")
    launches = ran.hosts.calls
    assert len(launches) == 30 and len({fields["launch_id"] for _, fields, _ in launches}) == 30
    for key in ran.keys:
        sizes = sorted(fields["size"] for held, fields, _ in launches if held == key)
        assert sizes == ["large", "medium", "medium", "small", "small", "small"]
    run = ran.run()
    assert (run.label, run.verdict, ran.code) == ("s17-class-cap", Verdict.PASS, 0)
    numbers = run.numbers
    assert numbers[Number.MOST_VCPUS] <= numbers[Number.MAX_VCPUS] == 96
    assert numbers[Number.REFUSED_CLASS_LIMIT] >= 1 and numbers[Number.REFUSED_HOST_LIMIT] == 0
    assert all(numbers[race.MOST[size]] <= numbers[race.MAXIMUM[size]] for size in race.MOST)
    assert ran.hosts.left() == 0


def test_repeated_launch_sends_the_same_launch_again_and_makes_one_host() -> None:
    ran = run_round("repeated-launch")
    first, second = ran.hosts.launches()
    assert first == second and first["name"] == "s17-repeated"
    run = ran.run()
    assert (run.label, run.verdict, ran.code) == ("s17-repeated-launch", Verdict.PASS, 0)
    numbers = run.numbers
    assert (numbers[Number.HOSTS_OF_NAME], numbers[Number.ANSWER_NAMED_HOST], numbers[Number.FIRST_TIMED_OUT]) == (
        1,
        1,
        1,
    )
    assert ran.hosts.left() == 0


def test_dropped_answer_is_sent_once_and_its_host_removed() -> None:
    ran = run_round("dropped-answer")
    assert [dropped for _, _, dropped in ran.hosts.calls] == [True]
    run = ran.run()
    assert (run.label, run.verdict, ran.code) == ("s17-dropped-answer", Verdict.PASS, 0)
    assert (run.numbers[Number.HOSTS_OF_NAME], run.numbers[Number.REQUESTS_SENT]) == (1, 1)
    assert ran.hosts.left() == 0 and ran.hosts.removals == 1


def test_busy_is_sent_again_with_the_same_launch_id_after_its_retry_after_and_counted() -> None:
    ran = run_round("repeated-launch", busy=2, settings=HostSettings(retry_after_busy_seconds=90))
    launches = ran.hosts.launches()
    # The first send is the round's subject and is not repeated, its busy unread; the second is, after
    # its busy's whole Retry-After.
    assert len(launches) == 3 and len({json.dumps(fields, sort_keys=True) for fields in launches}) == 1
    (_, second, third), run = next(iter(ran.hosts.times.values())), ran.run()
    assert third - second >= 90
    assert (run.verdict, run.numbers[Number.REFUSED_BUSY]) == (Verdict.PASS, 1)


@pytest.mark.parametrize("played", ["student-maximum", "class-cap"])
def test_a_limit_round_refused_for_the_other_limit_fails(played: str) -> None:
    ran = run_round(played, swapped=True)
    assert (ran.run().verdict, ran.code, ran.hosts.left()) == (Verdict.FAIL, 1, 0)


@pytest.mark.parametrize(
    ("played", "broken", "number"),
    [
        ("repeated-launch", {"at_once": True}, Number.FIRST_TIMED_OUT),
        ("repeated-launch", {"unsent": True}, Number.FIRST_TIMED_OUT),
        ("repeated-launch", {"listed_renamed": True}, Number.ANSWER_NAMED_HOST),
        ("repeated-launch", {"answered_renamed": True}, Number.ANSWER_NAMED_HOST),
        ("dropped-answer", {"unsent": True}, Number.DROP_SENT),
    ],
)
def test_a_round_that_did_not_make_its_subject_fails(played: str, broken: dict[str, Any], number: Number) -> None:
    # A first send answered at once or never sent, a listed host of another name than the one
    # launched and answered, an answer that names another host than the listed one, a drop never sent.
    ran = run_round(played, **broken)
    run = ran.run()
    assert (run.verdict, run.numbers[number], run.numbers[Number.REMOVED_IN_TIME]) == (Verdict.FAIL, 0, 1)
    # Only the requests that left are counted as sent.
    sent = {fields["launch_id"] for _, fields, _ in ran.hosts.calls}
    assert (run.numbers[Number.REQUESTS_SENT], run.numbers[Number.LAUNCHES_SENT]) == (len(ran.hosts.calls), len(sent))


def test_a_host_past_the_maximum_seen_while_removing_fails_and_is_removed() -> None:
    ran = run_round("student-maximum", late_host=True)
    run = ran.run()
    assert (run.verdict, run.numbers[Number.MOST_HOSTS_SMALL], ran.hosts.left()) == (Verdict.FAIL, 4, 0)


def test_one_list_past_the_cap_seen_while_removing_fails() -> None:
    # One small host fits the cap; the student who holds it lists a second once removals began.
    settings = HostSettings(max_vcpus=2, max_per_student={"small": 2, "medium": 0, "large": 0, "xlarge": 0})
    ran = run_round("class-cap", settings=settings, late_host=True)
    run = ran.run()
    assert (run.verdict, run.numbers[Number.MOST_VCPUS], ran.hosts.left()) == (Verdict.FAIL, 4, 0)


@pytest.mark.parametrize("played", ["student-maximum", "class-cap"])
def test_a_limit_round_with_a_planned_launch_never_sent_fails(played: str) -> None:
    run = run_round(played, never_sent="s17-small-1").run()
    numbers = run.numbers
    assert run.verdict is Verdict.FAIL and numbers[Number.LAUNCHES_SENT] < numbers[Number.LAUNCHES_PLANNED]


def test_hosts_two_reads_in_a_row_list_past_the_cap_across_students_fail() -> None:
    # Four students hold one small host each, the cap; a fifth's appears at the first removal, and the
    # five stay listed for two reads in a row before any removal takes.
    settings = HostSettings(max_vcpus=8, max_per_student={"small": 1, "medium": 0, "large": 0, "xlarge": 0})
    ran = run_round("class-cap", settings=settings, late_elsewhere=True, removed_after=10)
    run = ran.run()
    assert (run.verdict, run.numbers[Number.MOST_VCPUS], ran.hosts.left()) == (Verdict.FAIL, 10, 0)


def test_a_host_read_before_others_still_listed_from_the_read_before_counts_with_them() -> None:
    # Four students hold one small host each, the cap. The first student's host appears at the first
    # removal; the next read finds it first, then the four others still listed, ending.
    settings = HostSettings(max_vcpus=8, max_per_student={"small": 1, "medium": 0, "large": 0, "xlarge": 0})
    hosts = Hosts(settings, Clock(), late_elsewhere=True)
    keys = tuple(generate_key() for _ in range(5))
    hosts.rows[keys[0]] = []
    for key in keys[1:]:
        hosts.rows[key] = [Listed("one", "small", "launching", race.new_launch_id())]
    played = race.Race(race.Round.CLASS_CAP, keys, settings, hosts, clock=hosts.clock, sleep=hosts.clock.sleep)
    assert played.clear(after=True) and played.numbers()[Number.MOST_VCPUS] == 10


def test_no_removal_is_sent_and_no_list_asked_for_past_five_minutes() -> None:
    hosts = Hosts(HostSettings(), Clock(), removed_after=float("inf"), removal_takes=70)
    keys = tuple(generate_key() for _ in range(5))
    for key in keys:
        hosts.rows[key] = [Listed("one", "small", "launching", race.new_launch_id())]
    unread, asked = hosts.hosts, []

    def read(key: str) -> list[Listed]:
        asked.append(hosts.clock())
        return unread(key)

    hosts.hosts = read
    played = race.Race(race.Round.CLASS_CAP, keys, hosts.settings, hosts, clock=hosts.clock, sleep=hosts.clock.sleep)
    assert not played.clear(after=True)
    assert hosts.removed_at and max(hosts.removed_at) < race.CLEAR_SECONDS
    assert max(asked) <= race.CLEAR_SECONDS


def test_a_second_host_of_the_repeated_launch_under_another_name_fails() -> None:
    ran = run_round("repeated-launch", moved=True)
    run = ran.run()
    assert (run.verdict, run.numbers[Number.HOSTS_OF_NAME], ran.hosts.left()) == (Verdict.FAIL, 2, 0)


def test_lists_read_in_part_past_the_cap_count_against_it() -> None:
    hosts = Hosts(HostSettings(max_vcpus=8), Clock())
    keys = tuple(generate_key() for _ in range(5))
    for key in keys[:2]:
        hosts.rows[key] = [Listed("one", "large", "launching", race.new_launch_id())]
    unread = hosts.hosts

    def read(key: str) -> list[Listed]:
        if key == keys[-1]:
            raise NoAnswer
        return unread(key)

    hosts.hosts = read
    played = race.Race(race.Round.CLASS_CAP, keys, hosts.settings, hosts)
    assert not played.observe() and played.numbers()[Number.MOST_VCPUS] == 16


def test_a_read_that_ends_past_five_minutes_does_not_prove_the_removal() -> None:
    hosts = Hosts(HostSettings(), Clock(), removed_after=float("inf"))
    keys = tuple(generate_key() for _ in range(5))
    for key in keys:
        hosts.rows[key] = [Listed("one", "small", "launching", race.new_launch_id())]
    unread, asked = hosts.hosts, []

    def read(key: str) -> list[Listed]:
        asked.append(hosts.clock())
        # From 295 seconds on, each list is found empty, two seconds after it was asked for.
        if hosts.clock() >= race.CLEAR_SECONDS - race.CLEAR_POLL_SECONDS:
            hosts.rows[key] = []
            hosts.clock.sleep(2)
        return unread(key)

    hosts.hosts = read
    played = race.Race(race.Round.CLASS_CAP, keys, hosts.settings, hosts, clock=hosts.clock, sleep=hosts.clock.sleep)
    assert not played.clear(after=True) and played.removal_seconds > race.CLEAR_SECONDS
    # The read begun before the bound asks for no list past it.
    assert max(asked) <= race.CLEAR_SECONDS


def test_two_hosts_alike_in_one_list_count_as_two() -> None:
    # A retry the API admitted twice: one student lists two small hosts of one name and launch ID.
    settings = HostSettings(max_vcpus=2, max_per_student={"small": 3, "medium": 0, "large": 0, "xlarge": 0})
    hosts = Hosts(settings, Clock())
    keys = tuple(generate_key() for _ in range(5))
    launch_id = race.new_launch_id()
    hosts.rows[keys[0]] = [Listed("one", "small", "launching", launch_id) for _ in range(2)]
    played = race.Race(race.Round.CLASS_CAP, keys, settings, hosts)
    played.observe()
    numbers = played.numbers()
    assert (numbers[Number.MOST_HOSTS_SMALL], numbers[Number.MOST_VCPUS]) == (2, 4)


@pytest.mark.parametrize(
    ("broken", "code", "sentence"),
    [
        ({"closed_after": 2}, 1, race.CLOSED),
        ({"during_launch": terminating()}, 128 + signal.SIGTERM, race.STOPPED),
    ],
)
def test_a_stopped_round_whose_hosts_stay_listed_says_so(broken: dict[str, Any], code: int, sentence: str) -> None:
    ran = run_round("student-maximum", removed_after=2 * race.CLEAR_SECONDS, **broken)
    assert (ran.code, ran.lines[-2:], ran.run().verdict) == (code, [sentence, race.LEFT], Verdict.NOT_MEASURED)
    assert ran.hosts.left() > 0


def test_a_host_still_listed_at_five_minutes_fails_the_round() -> None:
    run = run_round("student-maximum", removed_after=race.CLEAR_SECONDS).run()
    assert (run.verdict, run.numbers[Number.REMOVED_IN_TIME]) == (Verdict.FAIL, 0)
    assert run.numbers[Number.REMOVAL_SECONDS] == race.CLEAR_SECONDS


@pytest.mark.parametrize(
    ("played", "broken", "number"),
    [
        ("student-maximum", {"past_maximum": 1}, Number.MOST_HOSTS_SMALL),
        ("class-cap", {"past_cap": 1}, Number.MOST_VCPUS),
        ("repeated-launch", {"double": True}, Number.HOSTS_OF_NAME),
    ],
)
def test_one_host_too_many_fails_the_verdict_and_every_host_is_removed(
    played: str, broken: dict[str, Any], number: Number
) -> None:
    ran = run_round(played, **broken)
    run = ran.run()
    assert (run.verdict, ran.code) == (Verdict.FAIL, 1)
    limits = {Number.MOST_HOSTS_SMALL: 3, Number.MOST_VCPUS: 96, Number.HOSTS_OF_NAME: 1}
    assert run.numbers[number] > limits[number]
    assert ran.hosts.left() == 0 and run.numbers[Number.REMOVED_IN_TIME] == 1


@pytest.mark.parametrize(
    ("played", "settings", "keys", "refusal"),
    [
        (None, None, 5, race.Refusal.NO_ROUND),
        ("another-round", None, 5, race.Refusal.NO_ROUND),
        ("class-cap", None, 4, race.Refusal.TOO_FEW_KEYS),
        (
            "class-cap",
            HostSettings(max_per_student={"small": 3, "medium": 2, "large": 0, "xlarge": 0}),
            5,
            race.Refusal.UNDER_CAP,
        ),
        ("class-cap", HostSettings(student_launches_per_minute=5), 5, race.Refusal.OVER_RATE),
        ("student-maximum", HostSettings(student_launches_per_minute=5), 5, race.Refusal.OVER_RATE),
    ],
)
def test_refused_before_any_launch_and_nothing_posted(
    played: str | None, settings: HostSettings | None, keys: int, refusal: race.Refusal
) -> None:
    ran = run_round(played, settings=settings, keys=keys)
    assert (ran.code, ran.lines) == (2, [refusal.value])
    assert (ran.hosts.calls, ran.hosts.lists, ran.bus.entries) == ([], 0, [])


def test_hosts_closed_stops_the_round_removes_its_hosts_and_is_not_measured() -> None:
    ran = run_round("student-maximum", closed_after=2)
    assert (ran.code, ran.lines[-2:]) == (1, [race.CLOSED, race.REMOVED])
    # Each launch was sent once at most: nothing is sent again once launches are closed.
    assert len(ran.hosts.calls) <= 6
    run = ran.run()
    assert (run.label, run.verdict, run.numbers) == ("s17-student-maximum", Verdict.NOT_MEASURED, {})
    assert ran.hosts.left() == 0 and ran.hosts.removals == 2


def test_the_owner_s_run_label_replaces_the_round_s() -> None:
    assert run_round("class-cap", label="again").run().label == "again"


def test_sigterm_stops_the_round_and_every_host_is_removed() -> None:
    before = signal.getsignal(signal.SIGTERM)
    ran = run_round("class-cap", during_launch=terminating())
    assert (ran.code, ran.lines[-2:]) == (128 + signal.SIGTERM, [race.STOPPED, race.REMOVED])
    assert ran.run().verdict is Verdict.NOT_MEASURED
    assert ran.hosts.left() == 0 and ran.hosts.removals >= 1
    # Nothing was sent again once SIGTERM came, and the job gave the signal back.
    assert len(ran.hosts.calls) <= 30
    assert signal.getsignal(signal.SIGTERM) == before


def test_sigterm_during_an_unanswered_launch_removes_the_host_it_makes_later() -> None:
    ran = run_round("repeated-launch", slow=True, during_launch=terminating())
    assert (ran.code, ran.lines[-2:]) == (128 + signal.SIGTERM, [race.STOPPED, race.REMOVED])
    assert ran.hosts.left() == 0 and ran.hosts.removals == 1


def test_the_https_api_drops_its_connection_and_times_out_without_keeping_text() -> None:
    class Connection:
        def __init__(self) -> None:
            self.sock: Any = None
            self.asked: list[str] = []

        def request(self, method: str, path: str, **_given: Any) -> None:
            self.asked.append(f"{method} {path}")

        def getresponse(self) -> Any:
            self.asked.append("answer")
            raise TimeoutError("a text that must not travel")

        def close(self) -> None:
            self.asked.append("close")

    made: list[Connection] = []

    def connect(host: str, port: int | None, timeout: float) -> Connection:
        assert (host, port, timeout) == ("hosts.example.com", None, race.CALL_TIMEOUT)
        made.append(Connection())
        return made[-1]

    api = race.HttpsApi("https://hosts.example.com", connect)
    api.drop(generate_key(), {"launch_id": "0" * 32})
    assert made[-1].asked == ["POST /hosts", "close"]
    with pytest.raises(NoAnswer) as unanswered:
        api.launch(generate_key(), {"launch_id": "0" * 32}, wait=race.SHORT_WAIT)
    assert made[-1].asked == ["POST /hosts", "answer", "close"] and not str(unanswered.value)
