"""The hosts API's function (`rhi_hosts.handler`): what it reads from its environment, with the tables
moto creates and the doubles of tests/unit/hosts/conftest.py, and no AWS credentials."""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import os
from collections.abc import Iterable, Iterator, Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.credentials import ReadOnlyCredentials
from botocore.exceptions import ClientError

from rhi_common import host_metrics
from rhi_common.host_metrics import Counters
from rhi_common.host_records import HostState
from rhi_common.host_settings import HostSettings, parse_host_settings
from rhi_common.remote_write import Series
from rhi_hosts import handler, metrics
from rhi_hosts.handler import from_environment, read_seats, read_subnets

SETTINGS_TABLE = {"retry_after_busy_seconds": 17, "student_launches_per_minute": 1, "enrolment_interval_seconds": 9}


@pytest.fixture
def environment(world: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    caches = (handler._dynamodb, handler._client, handler._runtime, handler._sessions)
    for cache in caches:
        cache.cache_clear()
    values = {
        "RHI_HOSTS_TABLE": world.hosts.name,
        "RHI_KEYS_TABLE": world.keys.name,
        "RHI_COURSE_END": world.course_end.isoformat(),
        "RHI_HOST_LAUNCH_TEMPLATE": world.template,
        "RHI_HOST_SEATS": json.dumps({str(number): group for number, group in world.seats.items()}),
        "RHI_HOST_SUBNETS": json.dumps([list(pair) for pair in world.zones]),
        "RHI_HOST_ISSUER_FUNCTION": world.host_issuer,
        "RHI_SWEEPER_FUNCTION": world.sweeper,
        "RHI_HOSTS_SETTINGS": json.dumps(SETTINGS_TABLE),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    yield world
    for cache in caches:
        cache.cache_clear()


def test_the_settings_reach_the_routes(environment: Any) -> None:
    world = environment
    api = from_environment(ec2=world.ec2, functions=world.functions, clock=world.clock)
    assert api.settings == parse_host_settings(SETTINGS_TABLE) != HostSettings()
    assert (api.seats, tuple(api.zones), api.launch_template_id) == (world.seats, world.zones, world.template)
    assert (api.host_issuer_function, api.sweeper_function, api.course_end) == (
        world.host_issuer,
        world.sweeper,
        world.course_end,
    )
    key = world.key()
    first = api.answer(world.event("POST", "/hosts", key, {"launch_id": world.launch_id()}))
    assert first["statusCode"] == 200
    # One launch a minute, and the busy answer's Retry-After, are the variable's.
    second = api.answer(world.event("POST", "/hosts", key, {"launch_id": world.launch_id()}))
    assert (second["statusCode"], second["headers"]["Retry-After"]) == (503, "17")
    # The entry point answers a request with no key without any call.
    assert handler.handler(world.event("GET", "/hosts/web"), None)["statusCode"] == 401


class Recording:
    """The environment, each variable read recorded."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self.values, self.read = dict(values), set[str]()

    def __getitem__(self, name: str) -> str:
        self.read.add(name)
        return self.values[name]

    def get(self, name: str, default: str | None = None) -> str | None:
        self.read.add(name)
        return self.values.get(name, default)


def test_the_connect_clients_come_from_the_runtime(environment: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    variables = Recording(os.environ)
    monkeypatch.setattr(handler, "os", SimpleNamespace(environ=variables))
    api = from_environment(clock=environment.clock)
    # The handler reads the variables it read before the route, and no other.
    assert variables.read == {
        "RHI_HOSTS_TABLE",
        "RHI_KEYS_TABLE",
        "RHI_COURSE_END",
        "RHI_HOST_LAUNCH_TEMPLATE",
        "RHI_HOST_SEATS",
        "RHI_HOST_SUBNETS",
        "RHI_HOST_ISSUER_FUNCTION",
        "RHI_SWEEPER_FUNCTION",
        "RHI_HOSTS_SETTINGS",
    }
    assert api.instance_connect.meta.service_model.service_name == "ec2-instance-connect"
    assert api.instance_connect.meta.region_name == api.region == environment.region
    # The credentials are the runtime's, read once per call, and the session client is made of a set.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "example-token")
    handler._runtime.cache_clear()
    found = api.credentials()
    assert found == ReadOnlyCredentials(
        "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "example-token"
    )
    ssm = api.sessions(found)
    assert ssm.meta.service_model.service_name == "ssm"
    assert ssm.meta.region_name == environment.region
    assert ssm._request_signer._credentials.get_frozen_credentials() == found


def test_read_seats_reads_every_seat() -> None:
    text = '{"1": "sg-1234567890abcdef0", "2": "sg-0abcdef1234567890", "12": "sg-0000000a"}'
    assert read_seats(text) == {1: "sg-1234567890abcdef0", 2: "sg-0abcdef1234567890", 12: "sg-0000000a"}


@pytest.mark.parametrize(
    "seats",
    [
        {"0": "sg-0000000a"},
        {"-1": "sg-0000000a"},
        {"1.5": "sg-0000000a"},
        {"01": "sg-0000000a"},
        {"a": "sg-0000000a"},
        {" 1": "sg-0000000a"},
        {"1": "subnet-0000000a"},
        {"1": ""},
        {"1": 7},
        {},
        [["1", "sg-0000000a"]],
    ],
)
def test_read_seats_refuses_anything_else(seats: object) -> None:
    with pytest.raises(ValueError, match="RHI_HOST_SEATS"):
        read_seats(json.dumps(seats))


def test_read_subnets_keeps_the_zones_in_order() -> None:
    pairs = [["us-east-1c", "subnet-0000000c"], ["us-east-1a", "subnet-0000000a"]]
    assert read_subnets(json.dumps(pairs)) == (("us-east-1c", "subnet-0000000c"), ("us-east-1a", "subnet-0000000a"))


MALFORMED = {
    "RHI_HOSTS_TABLE": ["", "a b"],
    "RHI_KEYS_TABLE": ["", "keys/table"],
    "RHI_COURSE_END": ["", "2027-13-01", "tomorrow"],
    "RHI_HOST_LAUNCH_TEMPLATE": ["", "lt-xyz", "template"],
    "RHI_HOST_SEATS": ["", "{", '{"0": "sg-0000000a"}', '{"1": "sg-xyz"}'],
    "RHI_HOST_SUBNETS": [
        "",
        "{}",
        "[]",
        '[["us-east-1a"]]',
        '[["us-east-1a", "net-a"]]',
        '[["zone a", "subnet-0000000a"]]',
        '[["us-east-1a", "subnet-0000000a"], ["us-east-1a", "subnet-0000000b"]]',
        '{"us-east-1a": "subnet-0000000a"}',
    ],
    "RHI_HOST_ISSUER_FUNCTION": ["", "a function"],
    "RHI_SWEEPER_FUNCTION": ["", "x" * 65],
    "RHI_HOSTS_SETTINGS": ["", "[]", '{"unknown": 1}', '{"max_vcpus": 0}', '{"family": "t3"}'],
}


@pytest.mark.parametrize("variable", sorted(MALFORMED))
def test_each_variable_absent_or_malformed_raises(
    environment: Any, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    world = environment
    monkeypatch.delenv(variable)
    with pytest.raises(KeyError, match=variable):
        from_environment(ec2=world.ec2, functions=world.functions)
    for value in MALFORMED[variable]:
        monkeypatch.setenv(variable, value)
        with pytest.raises(ValueError):
            from_environment(ec2=world.ec2, functions=world.functions)


class Writer:
    """A remote writer that records each push, or raises at each with `refuse`."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.pushed: list[list[Series]] = []
        self.refuse = refuse

    def push(self, series: Iterable[Series]) -> None:
        self.pushed.append(list(series))
        if self.refuse:
            raise ConnectionError("text-from-aws")


def test_a_launch_pushes_its_counts_and_a_failed_push_changes_no_answer(
    environment: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    world = environment
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(metrics, "API_COUNTERS", Counters())
    served: list[tuple[Any, Any]] = []
    real = from_environment

    class Recorded:
        def __init__(self) -> None:
            self.api = real(ec2=world.ec2, functions=world.functions, clock=world.clock)

        def serve(self, event: Mapping[str, Any], **told: Any) -> Any:
            served.append(self.api.serve(event, **told))
            return served[-1]

    monkeypatch.setattr(handler, "from_environment", Recorded)
    key = world.key()
    refusing, writing = Writer(refuse=True), Writer()

    # A launch whose push fails: the row is written and the answer is the API's.
    launched = handler.handler(world.event("POST", "/hosts", key, {"launch_id": world.launch_id()}), None, writer=lambda: refusing)
    assert launched is served[-1][0] and launched["statusCode"] == 200
    assert world.row(json.loads(launched["body"])["name"]) is not None
    (failure,) = [json.loads(r.getMessage()) for r in caplog.records if r.name == host_metrics.LOGGER.name]
    assert failure == {"event": "hosts_metrics", "message": host_metrics.PUSH_FAILED, "error": "ConnectionError"}

    # A read changes no count and pushes nothing; the next launch, refused, pushes both counts.
    handler.handler(world.event("GET", "/hosts", key), None, writer=lambda: writing)
    assert writing.pushed == []
    refused = handler.handler(world.event("POST", "/hosts", key, {"launch_id": world.launch_id()}), None, writer=lambda: writing)
    assert refused is served[-1][0] and refused["statusCode"] == 503
    (pushed,) = writing.pushed
    counts = {(one.name, one.labels): one.samples[-1][0] for one in pushed}
    process = ("process", host_metrics.PROCESS)
    assert counts == {
        (host_metrics.LAUNCHES, (("size", "small"), process)): 1,
        (host_metrics.REFUSALS, (("cause", "busy"), process)): 1,
    }
    # The first push of the launches did not land: the one that does still starts with their zero.
    assert all(one.samples[0][0] == 0.0 and len(one.samples) == 2 for one in pushed)
    assert all("text-from-aws" not in r.getMessage() for r in caplog.records)


def test_a_launch_that_landed_counts_when_a_later_write_raises(environment: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    world = environment
    monkeypatch.setattr(metrics, "API_COUNTERS", Counters())
    hosts = world.raising(world.hosts, "AccessDeniedException", "update_item")
    monkeypatch.setattr(handler, "from_environment", lambda: world.api(hosts=hosts))
    writing = Writer()
    event = world.event("POST", "/hosts", world.key(), {"launch_id": world.launch_id(), "name": "web"})

    with pytest.raises(ClientError) as raised:
        handler.handler(event, None, writer=lambda: writing)
    assert raised.value.response["Error"]["Code"] == "AccessDeniedException"
    row = world.row("web")
    assert row is not None
    (pushed,) = writing.pushed
    assert [(one.name, one.samples[-1][0]) for one in pushed] == [(host_metrics.LAUNCHES, 1.0)]
    assert dict(pushed[0].labels)["size"] == row.size



def test_a_failed_push_after_a_connection_changes_no_answer(
    environment: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    world = environment
    caplog.set_level(logging.INFO)
    api, key = world.api(), world.key()
    api.answer(world.event("POST", "/hosts", key, {"launch_id": world.launch_id(), "name": "web", "size": "medium"}))
    ready = dataclasses.replace(
        world.row("web"), state=HostState.READY, key_hash="ab" * 32, ssh_host_key="ssh-ed25519 AAAAexample"
    )
    world.hosts.put_item(Item=ready.to_item())
    monkeypatch.setattr(metrics, "API_COUNTERS", Counters())
    served: list[Any] = []

    class Recorded:
        def serve(self, event: Mapping[str, Any], **told: Any) -> Any:
            served.append(api.serve(event, **told))
            return served[-1]

    monkeypatch.setattr(handler, "from_environment", Recorded)
    wire = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4) + bytes(32)
    public = "ssh-ed25519 " + base64.b64encode(wire).decode()
    connect = world.event("POST", "/hosts/web/connect", key, {"public_key": public})
    refusing = Writer(refuse=True)

    answer = handler.handler(connect, None, writer=lambda: refusing)
    # The push was tried, with the connection, and raised: the answer is the route's, session and all.
    assert [[one.name for one in series] for series in refusing.pushed] == [[host_metrics.CONNECTIONS]]
    assert answer is served[-1][0] and answer["statusCode"] == 200 and "session" in json.loads(answer["body"])
    (failure,) = [json.loads(r.getMessage()) for r in caplog.records if r.name == host_metrics.LOGGER.name]
    assert failure == {"event": "hosts_metrics", "message": host_metrics.PUSH_FAILED, "error": "ConnectionError"}
