"""The sweeper's series, from what a run read and decided and its time, and the hosts API's counters
for one process: built from values, and from the route `connect` served against moto's tables and
the doubles of tests/unit/hosts/conftest.py, with no AWS."""

from __future__ import annotations

import base64
import dataclasses
import json
import secrets
from collections.abc import Callable, Iterable
from types import MappingProxyType
from typing import Any

import pytest
from botocore.exceptions import ClientError

from rhi_common import host_metrics
from rhi_common.host_causes import HostCause
from rhi_common.host_metrics import Counters
from rhi_common.host_records import ClassRecord, HostRow, HostState, Launches, Seat, SeatState
from rhi_common.host_settings import HostSettings
from rhi_common.remote_write import Series
from rhi_common.students import KeyKind
from rhi_hosts import handler, metrics
from rhi_hosts.api import LaunchOutcome
from rhi_hosts.decide import Decision, Inputs, Instance, InstanceState, Reads
from rhi_hosts.metrics import api_series, sweeper_series
from rhi_hosts.sweeper import Comparison, SweeperRun

NOW = 1_800_000_000
MS = NOW * 1000 + 250
SETTINGS = HostSettings(max_vcpus=40)
ALIASES = ("otter", "heron")


def row(n: int, alias: str, size: str, state: HostState) -> HostRow:
    instance = f"i-{n:08x}" if state is not HostState.LAUNCHING else None
    keyed = state is not HostState.LAUNCHING
    return HostRow(
        github_id=100 + ALIASES.index(alias),
        name=f"h{n}",
        alias=alias,
        launch_id=f"{n:032x}",
        size=size,
        state=state,
        version=2,
        created_at=NOW - 600,
        ends_at=NOW + 3000,
        latest_end=NOW + 8 * 3600,
        seat=1 + ALIASES.index(alias),
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        instance_id=instance,
        private_address=None if instance is None else "10.0.0.1",
        zone=None if instance is None else "us-east-1a",
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=f"{n:064x}" if keyed else None,
        ssh_host_key="ssh-ed25519 AAAAexample" if keyed else None,
        ending_since=NOW - 60 if state is HostState.ENDING else None,
        unseen_since=None,
        expires_at=NOW + 100 * 86_400,
    )


ROWS = (
    row(1, "otter", "small", HostState.READY),
    row(2, "otter", "small", HostState.LAUNCHING),
    row(3, "otter", "medium", HostState.READY),
    row(4, "heron", "small", HostState.ENDING),
)
SEATS = (Seat(1, SeatState.HELD, 100, None, NOW + 86_400), Seat(2, SeatState.DRAINING, 101, None, NOW + 86_400))
INSTANCES = (
    Instance("i-00000001", "a", InstanceState.RUNNING, NOW - 390, "10.0.0.1", "us-east-1a"),
    Instance("i-00000002", "b", InstanceState.TERMINATED, NOW - 9 * 3600, None, "us-east-1a"),
)


COMPLETE = Reads()


def a_run(reads: Reads = COMPLETE, *, failed_starts: tuple[tuple[str, int], ...] = (("small", 2),)) -> SweeperRun:
    complete = all(vars(reads).values())
    inputs = Inputs(
        rows=ROWS if reads.hosts_table else ROWS[:1],
        students=(),
        seats=SEATS,
        class_record=ClassRecord(vcpus_in_use=12, launches=Launches.OPEN, cutoff=None) if reads.hosts_table else None,
        instances=INSTANCES,
        interfaces=MappingProxyType({}),
        keys=MappingProxyType({}),
        generations=MappingProxyType({}),
        settings=SETTINGS,
        now=NOW,
        reads=reads,
    )
    return SweeperRun(
        inputs=inputs,
        decision=Decision(failed_starts=failed_starts, incomplete=not complete),
        failed_acts=MappingProxyType({}),
        completed=complete,
        comparison=Comparison(4, -1, 3) if reads.hosts_table else None,
        read_errors=MappingProxyType({}),
    )


def values(series: list[Series], name: str) -> dict[tuple[tuple[str, str], ...], float]:
    """The last value of each series of that name, by its labels."""
    return {one.labels: one.samples[-1][0] for one in series if one.name == name}


def test_a_completed_run() -> None:
    series = sweeper_series(a_run(), Counters(), MS, seat_numbers=range(1, 5))

    hosts = values(series, host_metrics.HOSTS)
    assert len(hosts) == len(host_metrics.SIZES) * len(host_metrics.HOST_STATES)
    assert {labels: n for labels, n in hosts.items() if n} == {
        (("size", "small"), ("state", "ready")): 1,
        (("size", "small"), ("state", "launching")): 1,
        (("size", "medium"), ("state", "ready")): 1,
        (("size", "small"), ("state", "ending")): 1,
    }
    assert values(series, host_metrics.STUDENT_HOSTS) == {
        (("alias", "heron"), ("size", "small")): 1,
        (("alias", "otter"), ("size", "medium")): 1,
        (("alias", "otter"), ("size", "small")): 2,
    }
    # Seats 3 and 4 have no item: they are free.
    assert values(series, host_metrics.SEATS) == {(("state", "free"),): 2, (("state", "held"),): 1, (("state", "draining"),): 1}
    assert values(series, host_metrics.VCPUS_IN_USE) == {(): 12}
    assert values(series, host_metrics.VCPUS_CAP) == {(): SETTINGS.max_vcpus}
    assert values(series, host_metrics.OLDEST_INSTANCE_AGE) == {(): 390}
    assert values(series, host_metrics.COUNT_DIFFERENCE) == {
        (("count", "class"),): 4,
        (("count", "students"),): -1,
        (("count", "students_differing"),): 3,
    }
    assert values(series, host_metrics.LAST_COMPLETED_RUN) == {(): NOW}
    assert values(series, host_metrics.INCOMPLETE_RUNS) == {(): 0}
    failed = values(series, host_metrics.FAILED_STARTS)
    assert failed == {(("size", size),): (2 if size == "small" else 0) for size in host_metrics.SIZES}
    assert {one.samples[-1][1] for one in series} == {MS}


def test_only_the_deployments_seats_count() -> None:
    # Seat 2 has an item but the deployment no longer has it: a launch cannot take it.
    seats = values(sweeper_series(a_run(), Counters(), MS, seat_numbers=(1, 3)), host_metrics.SEATS)
    assert seats == {(("state", "free"),): 1, (("state", "held"),): 1, (("state", "draining"),): 0}


def test_no_live_instance_is_age_zero() -> None:
    run = a_run()
    run = dataclasses.replace(run, inputs=dataclasses.replace(run.inputs, instances=INSTANCES[1:]))
    assert values(sweeper_series(run, Counters(), MS, seat_numbers=()), host_metrics.OLDEST_INSTANCE_AGE) == {(): 0}


# The gauges that rest on each read.
RESTING = {
    "hosts_table": {
        host_metrics.HOSTS,
        host_metrics.STUDENT_HOSTS,
        host_metrics.SEATS,
        host_metrics.VCPUS_IN_USE,
        host_metrics.COUNT_DIFFERENCE,
    },
    "instances": {host_metrics.OLDEST_INSTANCE_AGE},
    "network_interfaces": set(),
    "keys_table": set(),
}


@pytest.mark.parametrize("incomplete", sorted(RESTING))
def test_an_incomplete_read_withholds_its_gauges(incomplete: str) -> None:
    counters = Counters()
    sweeper_series(a_run(), counters, MS, seat_numbers=range(1, 3))
    series = sweeper_series(a_run(Reads(**{incomplete: False})), counters, MS + 60_000, seat_numbers=range(1, 3))

    sent = {one.name for one in series}
    gauges = {name for name, spec in host_metrics.SPECS.items() if spec.kind is host_metrics.Kind.GAUGE}
    gauges &= {name for name, spec in host_metrics.SPECS.items() if spec.sender is host_metrics.Sender.SWEEPER}
    assert sent & gauges == gauges - RESTING[incomplete] - {host_metrics.LAST_COMPLETED_RUN}
    assert values(series, host_metrics.INCOMPLETE_RUNS) == {(): 1}
    # The counters go on from the first run: two failed starts more.
    assert values(series, host_metrics.FAILED_STARTS)[(("size", "small"),)] == 4


def test_the_counters_start_with_a_zero_and_time_only_grows() -> None:
    counters = Counters()
    first = sweeper_series(a_run(), counters, MS, seat_numbers=())
    # The first push did not land: the zeros are sent again, before the later value.
    again = sweeper_series(a_run(), counters, MS, seat_numbers=())
    counters.sent(again)
    landed = sweeper_series(a_run(), counters, MS, seat_numbers=())
    (incomplete,) = [one for one in first if one.name == host_metrics.INCOMPLETE_RUNS]
    assert incomplete.samples == ((0.0, MS - 1), (0.0, MS))
    (incomplete,) = [one for one in again if one.name == host_metrics.INCOMPLETE_RUNS]
    assert incomplete.samples == ((0.0, MS), (0.0, MS + 1))
    assert all(len(one.samples) == 1 and one.samples[0][1] == MS + 2 for one in landed)


def test_the_api_counts_for_its_process_from_zero() -> None:
    counters = Counters()
    assert api_series(None, counters, MS) == []
    assert api_series(LaunchOutcome(None, None), counters, MS) == []

    first = api_series(LaunchOutcome("small", None), counters, MS)
    process = ("process", host_metrics.PROCESS)
    assert first == [Series(host_metrics.LAUNCHES, (("size", "small"), process), ((0.0, MS - 1), (1.0, MS)))]
    counters.sent(first)

    # EC2 refused a launch whose row landed: both count.
    second = api_series(LaunchOutcome("small", HostCause.CAPACITY_UNAVAILABLE), counters, MS)
    assert values(second, host_metrics.LAUNCHES) == {(("size", "small"), process): 2}
    assert values(second, host_metrics.REFUSALS) == {(("cause", "capacity_unavailable"), process): 1}
    (refusal,) = [one for one in second if one.name == host_metrics.REFUSALS]
    assert refusal.samples == ((0.0, MS), (1.0, MS + 1))


def test_every_label_is_of_its_vocabulary_and_only_one_names_a_student() -> None:
    counters = Counters()
    series = sweeper_series(a_run(), counters, MS, seat_numbers=range(1, 5))
    series += api_series(LaunchOutcome("medium", HostCause.NAME_TAKEN), Counters(), MS)
    series += api_series(LaunchOutcome(None, None, connected_size="large"), Counters(), MS)
    assert host_metrics.CONNECTIONS in {one.name for one in series}
    for one in series:
        spec = host_metrics.SPECS[one.name]
        assert tuple(name for name, _ in one.labels) == spec.labels
        for name, value in one.labels:
            if name in spec.vocabularies:
                assert value in spec.vocabularies[name]
            elif name == "alias":
                assert one.name == host_metrics.STUDENT_HOSTS
            else:
                assert (name, value) == ("process", host_metrics.PROCESS)
        aliases = {value for name, value in one.labels if name != "alias"} & set(ALIASES)
        assert not aliases


# The route `connect`, served by the function's entry point with the world of tests/unit/hosts/conftest.py.


def student_key() -> str:
    """A student's public key in the form the route takes."""
    wire = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4) + secrets.token_bytes(32)
    return "ssh-ed25519 " + base64.b64encode(wire).decode()


class Writer:
    """A remote writer that records each push."""

    def __init__(self) -> None:
        self.pushed: list[list[Series]] = []

    def push(self, series: Iterable[Series]) -> None:
        self.pushed.append(list(series))


def connected(
    world: Any, monkeypatch: pytest.MonkeyPatch, *, key: str | None = None, name: str = "h1", public: str | None = None
) -> tuple[Any, list[list[Series]]]:
    """The answer of the handler to a connect, and what it pushed."""
    monkeypatch.setattr(handler, "from_environment", world.api)
    writer = Writer()
    body = {"public_key": public or student_key()}
    event = world.event("POST", f"/hosts/{name}/connect", world.key() if key is None else key, body)
    return handler.handler(event, None, writer=lambda: writer, clock=world.clock), writer.pushed


@pytest.fixture
def hosts(world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The world with the student's ready medium host `h1`, a launching `h2` and an ending `h4`."""
    monkeypatch.setattr(metrics, "API_COUNTERS", Counters())
    for name, one in {"h1": ROWS[2], "h2": ROWS[1], "h4": ROWS[3]}.items():
        put = dataclasses.replace(one, github_id=world.student, alias=world.alias, name=name)
        world.hosts.put_item(Item=put.to_item())
    return world


def test_a_connection_opened_counts_one_of_its_hosts_size_from_zero(
    hosts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer, pushed = connected(hosts, monkeypatch)
    assert answer["statusCode"] == 200
    labels = (("size", "medium"), ("process", host_metrics.PROCESS))
    ms = hosts.now * 1000
    assert pushed == [[Series(host_metrics.CONNECTIONS, labels, ((0.0, ms - 1), (1.0, ms)))]]


def test_a_connection_carries_only_its_size_and_process(hosts: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    public = student_key()
    answer, pushed = connected(hosts, monkeypatch, public=public)
    (series,) = pushed[0]
    assert tuple(label for label, _ in series.labels) == ("size", "process")
    assert host_metrics.SPECS[host_metrics.CONNECTIONS].labels == ("size", "process")
    assert dict(series.labels)["size"] in host_metrics.SIZES
    row, body = hosts.row("h1"), json.loads(answer["body"])
    secret = {row.alias, row.name, row.instance_id, row.private_address, row.ssh_host_key, row.launch_id, public}
    secret |= set(body["session"].values())
    assert not {value for _, value in series.labels} & secret


# Each connect refused: its cause, and the keyword arguments of `connected`.
REFUSED: dict[str, tuple[HostCause, Callable[[Any], dict[str, Any]]]] = {
    "body": (HostCause.REQUEST_REFUSED, lambda world: {"public": "ssh-rsa AAAA"}),
    "malformed key": (HostCause.INVALID_KEY, lambda world: {"key": "not-a-key"}),
    "host's key": (HostCause.INVALID_KEY, lambda world: {"key": world.key(kind=KeyKind.HOST)}),
    "no such host": (HostCause.NOT_FOUND, lambda world: {"name": "unknown"}),
    "launching": (HostCause.NOT_READY, lambda world: {"name": "h2"}),
    "ending": (HostCause.NOT_READY, lambda world: {"name": "h4"}),
}


@pytest.mark.parametrize("refusal", sorted(REFUSED))
def test_a_refusal_counts_no_connection(hosts: Any, monkeypatch: pytest.MonkeyPatch, refusal: str) -> None:
    cause, asked = REFUSED[refusal]
    answer, pushed = connected(hosts, monkeypatch, **asked(hosts))
    assert (json.loads(answer["body"])["error"]["code"], pushed) == (cause.value, [])


def test_a_busy_answer_and_a_raised_error_count_no_connection(hosts: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    hosts.connect.refuse = {"StartSession": "ThrottlingException"}
    answer, pushed = connected(hosts, monkeypatch)
    assert (answer["statusCode"], pushed) == (503, [])
    hosts.connect.refuse = {"StartSession": "AccessDeniedException"}
    with pytest.raises(ClientError):
        connected(hosts, monkeypatch)
    assert metrics.API_COUNTERS.counts == {}
