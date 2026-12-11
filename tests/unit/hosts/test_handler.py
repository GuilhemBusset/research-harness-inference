"""The hosts API's function (`rhi_hosts.handler`): what it reads from its environment, with the tables
moto creates and the doubles of tests/unit/hosts/conftest.py, and no AWS credentials."""

from __future__ import annotations

import json
from typing import Any

import pytest

from rhi_common.host_settings import HostSettings, parse_host_settings
from rhi_hosts import handler
from rhi_hosts.handler import from_environment, read_seats, read_subnets

SETTINGS_TABLE = {"retry_after_busy_seconds": 17, "student_launches_per_minute": 1, "enrolment_interval_seconds": 9}


@pytest.fixture
def environment(world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    handler._dynamodb.cache_clear()
    handler._client.cache_clear()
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
    handler._dynamodb.cache_clear()
    handler._client.cache_clear()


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
