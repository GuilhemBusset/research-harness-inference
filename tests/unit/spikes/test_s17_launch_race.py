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
    `hosts_closed` after `closed_after` launches, `busy` for the first ones. An answer waited for less
    than a call's whole time comes too late; a removed host is listed once, ending, then is gone."""

    def __init__(
        self,
        settings: HostSettings,
        *,
        past_maximum: int = 0,
        past_cap: int = 0,
        double: bool = False,
        closed_after: int | None = None,
        busy: int = 0,
        during_launch: Any = None,
    ) -> None:
        self.settings = settings
        self.past_maximum, self.past_cap, self.double = past_maximum, past_cap, double
        self.closed_after, self.busy, self.during_launch = closed_after, busy, during_launch
        self.lock = threading.Lock()
        self.rows: dict[str, list[Listed]] = {}
        # Each launch call, dropped ones too: its student's key, its fields and whether it was dropped.
        self.calls: list[tuple[str, dict[str, Any], bool]] = []
        self.lists = 0
        self.removals = 0

    @staticmethod
    def _answer(host: Listed) -> Answer:
        return Answer(200, {"name": host.name, "size": host.size, "state": host.state, "launch_id": host.launch_id})

    @staticmethod
    def _refused(cause: HostCause) -> Answer:
        return Answer(cause.status, {"error": {"code": cause.value, "message": cause.sentence}}, cause.retry_after)

    def _launch(self, key: str, fields: Mapping[str, Any], dropped: bool) -> Answer:
        with self.lock:
            self.calls.append((key, dict(fields), dropped))
            if self.during_launch is not None:
                self.during_launch()
            if self.closed_after is not None and len(self.calls) > self.closed_after:
                return self._refused(HostCause.HOSTS_CLOSED)
            if self.busy:
                self.busy -= 1
                return self._refused(HostCause.BUSY)
            rows = self.rows.setdefault(key, [])
            name, size, launch_id = fields["name"], fields["size"], fields["launch_id"]
            same = [host for host in rows if host.name == name]
            if same and not (self.double and same[0].launch_id == launch_id):
                return self._answer(same[0]) if same[0].launch_id == launch_id else self._refused(HostCause.NAME_TAKEN)
            if sum(host.size == size for host in rows) >= self.settings.max_per_student[size]:
                if not self.past_maximum:
                    return self._refused(HostCause.HOST_LIMIT)
                self.past_maximum -= 1
            held = sum(size_vcpus(host.size) for hosts in self.rows.values() for host in hosts)
            if held + size_vcpus(size) > self.settings.max_vcpus:
                if not self.past_cap:
                    return self._refused(HostCause.CLASS_LIMIT)
                self.past_cap -= 1
            host = Listed(name, size, "launching", launch_id)
            rows.append(host)
            return self._answer(host)

    def launch(self, key: str, fields: Mapping[str, Any], *, wait: float) -> Answer:
        answer = self._launch(key, fields, dropped=False)
        if wait < race.CALL_TIMEOUT:
            raise NoAnswer
        return answer

    def drop(self, key: str, fields: Mapping[str, Any]) -> None:
        self._launch(key, fields, dropped=True)

    def hosts(self, key: str) -> list[Listed]:
        with self.lock:
            self.lists += 1
            listed = list(self.rows.get(key, []))
            self.rows[key] = [host for host in listed if host.state != race.ENDING]
            return listed

    def remove(self, key: str, name: str, launch_id: str) -> Answer:
        with self.lock:
            self.removals += 1
            rows = self.rows.get(key, [])
            ended = [
                dataclasses.replace(h, state=race.ENDING) if (h.name, h.launch_id) == (name, launch_id) else h
                for h in rows
            ]
            self.rows[key] = ended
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


def run_round(
    played: str | None,
    *,
    settings: HostSettings | None = None,
    keys: int = 5,
    label: str | None = None,
    **broken: Any,
) -> Ran:
    settings = HostSettings() if settings is None else settings
    hosts, bus, secret, clock, lines = Hosts(settings, **broken), Bus(), Secrets(keys), Clock(), []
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


def test_busy_is_sent_again_with_the_same_launch_id() -> None:
    ran = run_round("repeated-launch", busy=2)
    launches = ran.hosts.launches()
    # The first send is the round's subject and is not repeated; the second is, after each busy.
    assert len(launches) == 3 and len({json.dumps(fields, sort_keys=True) for fields in launches}) == 1
    assert ran.run().verdict is Verdict.PASS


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
    assert (ran.code, ran.lines[-1]) == (1, race.CLOSED)
    # Each launch was sent once at most: nothing is sent again once launches are closed.
    assert len(ran.hosts.calls) <= 6
    run = ran.run()
    assert (run.label, run.verdict, run.numbers) == ("s17-student-maximum", Verdict.NOT_MEASURED, {})
    assert ran.hosts.left() == 0 and ran.hosts.removals == 2


def test_the_owner_s_run_label_replaces_the_round_s() -> None:
    assert run_round("class-cap", label="again").run().label == "again"


def test_sigterm_stops_the_round_and_every_host_is_removed() -> None:
    def terminate() -> None:
        if not sent:
            sent.append(True)
            os.kill(os.getpid(), signal.SIGTERM)
            # The stand-in holds its lock meanwhile: the job's handler runs before any other launch.
            time.sleep(0.2)

    sent: list[bool] = []
    before = signal.getsignal(signal.SIGTERM)
    ran = run_round("class-cap", during_launch=terminate)
    assert (ran.code, ran.lines[-1]) == (128 + signal.SIGTERM, race.STOPPED)
    assert ran.run().verdict is Verdict.NOT_MEASURED
    assert ran.hosts.left() == 0 and ran.hosts.removals >= 1
    # Nothing was sent again once SIGTERM came, and the job gave the signal back.
    assert len(ran.hosts.calls) <= 30
    assert signal.getsignal(signal.SIGTERM) == before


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
