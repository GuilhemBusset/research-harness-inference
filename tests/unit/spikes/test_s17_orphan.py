"""Spike S17's second criterion: an instance that no row names, ended within two minutes of its
grace, against stand-ins for the shared module's run, EC2 and the configuration's parameters.
"""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from typing import Any, Self

import pytest

import hosts_fixture
import s17_orphan
from rhi import config

INSTANCE = "i-1234567890abcdef0"
ADDRESS = "10.0.0.12"
LAUNCHED = datetime.datetime(2026, 1, 5, 9, 0, tzinfo=datetime.UTC)
# The default grace, two minutes, and two minutes more.
BOUND = 240.0


class Parameters:
    """Stands for SSM: the example's parameters."""

    def get_parameters_by_path(self, **_request: Any) -> dict[str, Any]:
        texts = config.ssm_texts(config.load({"RHI_CONFIG": "example"}))
        return {"Parameters": [{"Name": name, "Type": "String", "Value": text} for name, text in texts.items()]}


class World:
    """The shared module's run, EC2 and both clocks: the launch's answer comes five seconds after
    EC2's launch time, and EC2 reports the instance ended `ended_after` seconds after that time,
    or never; a termination ends it at once."""

    def __init__(self, ended_after: float | None, *, taken: bool = True) -> None:
        self.ended_after, self.taken = ended_after, taken
        self.wall = LAUNCHED.timestamp() + 5
        self.terminated: list[str] = []
        self.clients = SimpleNamespace(ec2=self, ssm=Parameters())

    # The shared module's `Script`.

    def __call__(self, spike: str, **_given: Any) -> World:
        assert spike == "S17"
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def launch(self, size: str) -> hosts_fixture.Host:
        assert size == "small"
        return hosts_fixture.Host(size, 1, launch_id="spike-s17-" + "0" * 32, instance=INSTANCE, subnet="", group="")

    def terminate(self, instance: str) -> bool:
        if self.taken:
            self.terminated.append(instance)
        return self.taken

    # EC2.

    def describe_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]:
        assert InstanceIds == [INSTANCE]
        age = self.wall - LAUNCHED.timestamp()
        ended = self.terminated or (self.ended_after is not None and age >= self.ended_after)
        reported = {
            "InstanceId": INSTANCE,
            "State": {"Name": "terminated" if ended else "running"},
            "LaunchTime": LAUNCHED,
            "PrivateIpAddress": ADDRESS,
        }
        return {"Reservations": [{"Instances": [reported]}]}

    # Both clocks.

    def clock(self) -> float:
        return self.wall

    def sleep(self, seconds: float) -> None:
        self.wall += seconds


def run(ended_after: float | None, *, taken: bool = True) -> tuple[int, World, list[str]]:
    world, lines = World(ended_after, taken=taken), []
    code = s17_orphan.main([], script=world, out=lines.append, clock=world.clock, wall=world.clock, sleep=world.sleep)
    printed = "\n".join(lines)
    assert INSTANCE not in printed and ADDRESS not in printed
    return code, world, lines


def test_an_instance_ended_within_the_grace_and_two_minutes_passes() -> None:
    code, world, lines = run(ended_after=200)
    assert (code, world.terminated, lines[-1]) == (0, [], s17_orphan.PASSED)
    assert "ended: 200 s after its launch; the bound is 240 s" in lines


def test_an_instance_ended_later_fails_counted_from_its_launch_time() -> None:
    # Within the bound counted from the launch's answer, five seconds late; past it from EC2's launch time.
    code, world, lines = run(ended_after=BOUND + 2)
    assert (code, world.terminated, lines[-1]) == (1, [], s17_orphan.LATE)


def test_an_instance_still_running_is_terminated_by_the_script_which_fails() -> None:
    code, world, lines = run(ended_after=None)
    assert (code, world.terminated, lines[-1]) == (1, [INSTANCE], s17_orphan.TERMINATED)
    # A minute after the bound, counted from EC2's launch time.
    assert world.wall - LAUNCHED.timestamp() == pytest.approx(BOUND + s17_orphan.LATE_SECONDS)


def test_a_termination_ec2_does_not_take_is_told_apart() -> None:
    code, _, lines = run(ended_after=None, taken=False)
    assert (code, lines[-1]) == (1, s17_orphan.NOT_TAKEN)
