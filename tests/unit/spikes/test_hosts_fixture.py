"""What the spikes run by hand share (`spikes/hosts_fixture.py`): the fixture found or refused, the
launch call and its attempts, the wait that checks where the instance is, every launched instance
ended on every path, and what is printed.

Stand-ins answer for EC2, Systems Manager and the SDK's session, and three small programs on a
temporary `PATH` for `ssh`, `ssh-keygen` and `session-manager-plugin`. The stand-ins have no method
the module should not call, so such a call fails the test, and no request leaves the process. The
clock and the sleep are the test's: nothing waits. Where the SDK's own behaviour matters, its
retries, its reading of an answer and what it logs, the launch call goes through a client of the
pinned SDK whose network is a stand-in too.
"""

from __future__ import annotations

import ast
import hashlib
import logging
import os
import pty
import re
import select
import signal
import subprocess
import sys
import termios
import threading
import time
import warnings
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import parse_qs

import pytest
from botocore import UNSIGNED
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.credentials import CredentialProvider, DeferredRefreshableCredentials
from botocore.exceptions import ClientError, CredentialRetrievalError, ReadTimeoutError
from botocore.httpsession import URLLib3Session
from botocore.session import Session

import hosts_fixture
from hosts_fixture import Cause, Interrupted, LaunchEnded, Refusal, Refused

REPO = Path(__file__).resolve().parents[3]
REGION = "xx-nowhere-7"


def constants(module: str) -> dict[str, Any]:
    """The constants a module of the app assigns, read from its source: importing it starts the CDK."""
    tree = ast.parse((REPO / module).read_text(encoding="utf-8"))
    return {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


LAUNCH_TEMPLATE_NAME = constants("src/rhi/hosts/launch_template.py")["LAUNCH_TEMPLATE_NAME"]
DOCUMENT_NAME = constants("src/rhi/hosts/enrolment.py")["DOCUMENT_NAME"]


def an_id(kind: str, name: str) -> str:
    """A stand-in ID, made when the tests run: it has the shape of EC2's and names nothing."""
    return f"{kind}-" + hashlib.sha256(name.encode()).hexdigest()[:17]


NETWORK, ELSEWHERE = an_id("vpc", "the stage"), an_id("vpc", "another")
SEATS = {1: an_id("sg", "seat 1"), 2: an_id("sg", "seat 2")}
BUILD_GROUP = an_id("sg", "the image's build")
# The private subnets, listed out of the order of their zones, which is the order of a launch.
SUBNETS = [an_id("subnet", f"private {zone}") for zone in "abc"]
PUBLIC_ADDRESS = "198.51.100.23"
# What the service says with an error: a sentence of its own, which names an instance and an address.
NAMED = an_id("i", "an instance the service names")
MESSAGE = f"The request was refused by the service, which said so at length: {NAMED} at {PUBLIC_ADDRESS}."
# What stands for the session token of the owner's credentials, which the SDK sends with each call.
TOKEN = "a-stand-in-for-the-token-of-a-session"


def tags(**values: str) -> list[dict[str, str]]:
    return [{"Key": key.replace("_", "-"), "Value": value} for key, value in values.items()]


def refusal(code: str, status: int = 400, message: str = MESSAGE) -> ClientError:
    """An error EC2 answers with: its code, the HTTP status, and a message of its own."""
    answer: Any = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(answer, "RunInstances")


def send(number: int) -> None:
    """A real signal to this process, whose handler runs before this returns."""
    os.kill(os.getpid(), number)
    for _ in range(200):
        time.sleep(0.01)
    raise AssertionError("the signal interrupted nothing")


class Lost:
    """An attempt EC2 accepts while the SDK reports `error`: an instance starts, and no ID returns."""

    def __init__(self, error: Exception) -> None:
        self.error = error


class Ec2:
    """The stage's fixture and its instances. `answers` holds what the next launch calls answer
    in place of an instance; `reported` changes what a read by ID says of an instance."""

    def __init__(self) -> None:
        self.log: list[tuple[str, dict[str, Any]]] = []
        self.templates = [{"LaunchTemplateName": LAUNCH_TEMPLATE_NAME}]
        self.groups = [
            {"GroupId": BUILD_GROUP, "VpcId": NETWORK, "Tags": tags(Name="build")},
            *({"GroupId": group, "VpcId": NETWORK, "Tags": tags(rhi_seat=str(seat))} for seat, group in SEATS.items()),
        ]
        private, public = {"aws-cdk:subnet-name": "Private"}, {"aws-cdk:subnet-name": "Public"}
        self.subnets = [
            {
                "SubnetId": an_id("subnet", "public a"),
                "VpcId": NETWORK,
                "AvailabilityZone": "a",
                "Tags": tags(**public),
            },
            {"SubnetId": an_id("subnet", "far"), "VpcId": ELSEWHERE, "AvailabilityZone": "a", "Tags": tags(**private)},
            *(
                {
                    "SubnetId": SUBNETS[index],
                    "VpcId": NETWORK,
                    "AvailabilityZone": "abc"[index],
                    "Tags": tags(**private),
                }
                for index in (2, 0, 1)
            ),
        ]
        self.instances: dict[str, dict[str, Any]] = {}
        self.answers: list[Any] = []
        self.reported: Any = lambda instance: instance
        self.reads_before_running = 2
        # The seconds for which EC2 does not show yet, to a read or to a termination, an instance
        # it has just started, by the clock of the `World`.
        self.shown_after = 0.0
        self.clock: Any = lambda: 0.0
        self.shown_at: dict[str, float] = {}
        self.failing_terminations = 0
        # Whether a read by tag answers with every instance, whatever the filters asked.
        self.unfiltered = False
        self.during: dict[str, Any] = {}

    def _called(self, method: str, arguments: dict[str, Any]) -> None:
        self.log.append((method, arguments))
        if method in self.during:
            self.during.pop(method)()

    def calls(self, method: str) -> list[dict[str, Any]]:
        return [arguments for name, arguments in self.log if name == method]

    def alive(self) -> list[str]:
        return [
            name for name, instance in self.instances.items() if instance["State"]["Name"] in ("pending", "running")
        ]

    def shown(self, name: str) -> bool:
        return self.clock() >= self.shown_at.get(name, 0.0)

    def known(self, name: str) -> None:
        """What EC2 answers of an instance it does not show yet."""
        if not self.shown(name):
            raise refusal("InvalidInstanceID.NotFound", message=f"{MESSAGE} {name}")

    def hold(self, name: str, launch_id: str, state: str = "running") -> str:
        """An instance that was there before the script started. Its ID."""
        instance = an_id("i", name)
        self.instances[instance] = {"InstanceId": instance, "State": {"Name": state}, "Tags": tags(rhi_host=launch_id)}
        return instance

    @staticmethod
    def _matches(resource: dict[str, Any], filters: list[dict[str, Any]]) -> bool:
        held = {tag["Key"]: tag["Value"] for tag in resource.get("Tags", [])}
        for each in filters:
            name, values = each["Name"], each["Values"]
            if name == "tag-key":
                matched = any(key in values for key in held)
            elif name.startswith("tag:"):
                matched = any(fnmatchcase(held.get(name[4:], ""), value) for value in values)
            else:
                value = {
                    "vpc-id": resource.get("VpcId"),
                    "launch-template-name": resource.get("LaunchTemplateName"),
                    "instance-state-name": resource.get("State", {}).get("Name"),
                }[name]
                matched = value in values
            if not matched:
                return False
        return True

    def describe_launch_templates(self, *, Filters: list[dict[str, Any]]) -> dict[str, Any]:
        self._called("describe_launch_templates", {"Filters": Filters})
        return {"LaunchTemplates": [each for each in self.templates if self._matches(each, Filters)]}

    def describe_security_groups(self, *, Filters: list[dict[str, Any]]) -> dict[str, Any]:
        self._called("describe_security_groups", {"Filters": Filters})
        return {"SecurityGroups": [each for each in self.groups if self._matches(each, Filters)]}

    def describe_subnets(self, *, Filters: list[dict[str, Any]], NextToken: str | None = None) -> dict[str, Any]:
        self._called("describe_subnets", {"Filters": Filters})
        found = [each for each in self.subnets if self._matches(each, Filters)]
        # Two pages: the module reads every one.
        return {"Subnets": found[1:]} if NextToken else {"Subnets": found[:1], "NextToken": "more"}

    def run_instances(self, **parameters: Any) -> dict[str, Any]:
        self._called("run_instances", parameters)
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        (interface,) = parameters["NetworkInterfaces"]
        name = an_id("i", f"host {len(self.instances)}")
        self.instances[name] = instance = {
            "InstanceId": name,
            "State": {"Name": "pending"},
            "SubnetId": interface["SubnetId"],
            "SecurityGroups": [{"GroupId": group} for group in interface["Groups"]],
            "PrivateIpAddress": f"10.0.{len(self.instances)}.77",
            "NetworkInterfaces": [
                {"SubnetId": interface["SubnetId"], "Groups": [{"GroupId": group} for group in interface["Groups"]]}
            ],
            "Tags": parameters["TagSpecifications"][0]["Tags"],
        }
        self.shown_at[name] = self.clock() + self.shown_after
        if "started" in self.during:
            self.during.pop("started")()
        if isinstance(answer, Lost):
            raise answer.error
        return {"Instances": [dict(instance)]}

    def describe_instances(
        self, *, InstanceIds: list[str] | None = None, Filters: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        self._called("describe_instances", {"InstanceIds": InstanceIds, "Filters": Filters})
        if InstanceIds is None:
            assert Filters is not None
            found = [
                dict(each)
                for name, each in self.instances.items()
                if self.shown(name) and (self.unfiltered or self._matches(each, Filters))
            ]
            return {"Reservations": [{"Instances": found}]}
        (name,) = InstanceIds
        self.known(name)
        instance = self.instances[name]
        if instance["State"]["Name"] == "pending":
            instance["reads"] = instance.get("reads", 0) + 1
            if instance["reads"] > self.reads_before_running:
                instance["State"] = {"Name": "running"}
        return {"Reservations": [{"Instances": [self.reported(dict(instance))]}]}

    def terminate_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]:
        self._called("terminate_instances", {"InstanceIds": InstanceIds})
        if self.failing_terminations:
            self.failing_terminations -= 1
            raise refusal("UnauthorizedOperation", 403, message=f"{MESSAGE} {InstanceIds[0]}")
        for name in InstanceIds:
            self.known(name)
            if self.instances[name]["State"]["Name"] != "terminated":
                self.instances[name]["State"] = {"Name": "shutting-down"}
        return {}


class Body(BytesIO):
    """What an answer on the wire holds, as the SDK reads it."""

    def stream(self, *_: object, **__: object) -> Any:
        yield self.read()


class Wired(Ec2):
    """The same stage, whose launch calls go through a client of the pinned SDK: the SDK's own
    handling of an answer, its retries included, is then part of what a test sees. The stand-in
    answers each request the SDK sends, in place of the network. `wire` holds the subnet and the
    client token of each request, and `garbled` what an answer the SDK cannot read holds in place
    of the instance EC2 started. With a `token`, the client signs each request as a session whose
    token it is, and `tokens` holds the one each request carried."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, token: str | None = None) -> None:
        super().__init__()
        self.wire: list[tuple[str, str]] = []
        self.tokens: list[str] = []
        self.garbled: str | None = None
        self.asked: dict[str, Any] = {}
        session = Session()
        if token is not None:
            session.set_credentials("a-stand-in-key", "a-stand-in-for-what-signs", token)
        unsigned = None if token else Config(signature_version=UNSIGNED)
        self.sdk = session.create_client("ec2", region_name=REGION, config=unsigned)
        self.meta = self.sdk.meta
        monkeypatch.setattr(URLLib3Session, "send", lambda _transport, request: self.answer(request))

    def run_instances(self, **parameters: Any) -> dict[str, Any]:
        self.asked = parameters
        return self.sdk.run_instances(**parameters)

    def answer(self, request: Any) -> AWSResponse:
        body = request.body if isinstance(request.body, str) else request.body.decode()
        sent = {key: value for key, (value,) in parse_qs(body).items()}
        assert sent["Action"] == "RunInstances"
        self.wire.append((sent["NetworkInterface.1.SubnetId"], sent["ClientToken"]))
        carried = request.headers.get("X-Amz-Security-Token", b"")
        self.tokens.append(carried.decode() if isinstance(carried, bytes) else carried)
        try:
            (instance,) = super().run_instances(**self.asked)["Instances"]
        except ClientError as error:
            status = error.response["ResponseMetadata"]["HTTPStatusCode"]
            code, message = error.response["Error"]["Code"], error.response["Error"]["Message"]
            answer = (
                f"<Response><Errors><Error><Code>{code}</Code><Message>{message}</Message></Error></Errors></Response>"
            )
        else:
            status = 200
            answer = self.garbled or (
                "<RunInstancesResponse><instancesSet><item>"
                f"<instanceId>{instance['InstanceId']}</instanceId>"
                "</item></instancesSet></RunInstancesResponse>"
            )
        return AWSResponse(request.url, status, {}, Body(answer.encode()))


class Ssm:
    def __init__(self) -> None:
        # The enrolment document, and the stage's other one.
        self.documents = [DOCUMENT_NAME, "rhi-host-ssh"]

    def list_documents(self, *, Filters: list[dict[str, Any]]) -> dict[str, Any]:
        wanted = {each["Key"]: each["Values"] for each in Filters}
        assert wanted["Owner"] == ["Self"]
        return {"DocumentIdentifiers": [{"Name": name} for name in self.documents if name in wanted["Name"]]}


class World:
    """One account as a script sees it: the stand-ins, the SDK's session and the clock."""

    def __init__(
        self, programs: Path, *, plugin: str | None = "1.2.764.0", without: str = "", ec2: Ec2 | None = None
    ) -> None:
        for program in programs.iterdir():
            program.unlink()
        lines = {"ssh": "exit 0", "ssh-keygen": "exit 0", hosts_fixture.PLUGIN: f"echo {plugin}"}
        for name, line in lines.items():
            if name != without and (name != hosts_fixture.PLUGIN or plugin is not None):
                (programs / name).write_text(f"#!/bin/sh\n{line}\n")
                (programs / name).chmod(0o755)
        self.ssm = Ssm()
        self.region: str | None = REGION
        self.credentials: object | None = object()
        self.now = 0.0
        self.sleeps: list[float] = []
        self.ec2 = Ec2() if ec2 is None else ec2
        self.ec2.clock = self.clock

    # The SDK's session.

    @property
    def region_name(self) -> str | None:
        return self.region

    def get_credentials(self) -> object | None:
        return self.credentials

    def client(self, service: str) -> Any:
        return {"ec2": self.ec2, "ssm": self.ssm}[service]

    # The clock.

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def script(self, spike: str = "S12") -> hosts_fixture.Script:
        return hosts_fixture.Script(spike, session=self, clock=self.clock, sleep=self.sleep)

    def main(self, *arguments: str) -> int:
        return hosts_fixture.main(arguments, session=self, clock=self.clock, sleep=self.sleep)

    def launch_ids(self) -> list[str]:
        """The launch ID of each launch call, read from the tag it asked for."""
        return [call["TagSpecifications"][0]["Tags"][0]["Value"] for call in self.ec2.calls("run_instances")]


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder that is the whole `PATH`: a `World` puts the three programs in it."""
    folder = tmp_path / "programs"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    return folder


def ended(world: World, size: str = "small") -> LaunchEnded:
    """How a launch that is expected to end with no host ended."""
    with pytest.raises(LaunchEnded) as caught, world.script() as script:
        script.wait_running(script.launch(size))
    return caught.value


def test_the_launch_call(programs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The names a script looks for are the stack's, and the seats it expects are the fixture's.
    assert hosts_fixture.LAUNCH_TEMPLATE_NAME == LAUNCH_TEMPLATE_NAME
    assert hosts_fixture.DOCUMENT_NAME == DOCUMENT_NAME
    assert hosts_fixture.SEATS == constants("src/rhi/hosts/stack.py")["SEATS"] == len(SEATS)
    assert hosts_fixture.SEAT_TAG == constants("src/rhi/hosts/seats.py")["SEAT_TAG"]
    assert hosts_fixture.HOST_TAG == constants("src/rhi/hosts/connect.py")["HOST_TAG"]
    assert hosts_fixture.PRIVATE == constants("src/rhi/network/vpc.py")["PRIVATE"]
    assert hosts_fixture.ZONES == constants("src/rhi/network/vpc.py")["ZONES"] == len(SUBNETS)

    # One call, with exactly these parameters, then a read of the state every second.
    world = World(programs)
    with world.script() as script:
        assert script.fixture == hosts_fixture.Fixture(seats=SEATS, subnets=SUBNETS)
        host = script.launch("medium", seat=2)
        assert world.ec2.calls("describe_instances")[-1]["InstanceIds"] is None, "the launch does not wait"
        script.wait_running(host)
        assert world.ec2.instances[host.instance]["State"]["Name"] == "running"
    assert re.fullmatch(r"spike-s12-[0-9a-f]{32}", host.launch_id)
    assert world.ec2.calls("run_instances") == [
        {
            "LaunchTemplate": {"LaunchTemplateName": "rhi-host", "Version": "$Latest"},
            "InstanceType": "m7i-flex.xlarge",
            "NetworkInterfaces": [
                {"DeviceIndex": 0, "SubnetId": SUBNETS[0], "Groups": [SEATS[2]], "AssociatePublicIpAddress": False}
            ],
            "TagSpecifications": [{"ResourceType": "instance", "Tags": tags(rhi_host=host.launch_id, rhi_seat="2")}],
            "ClientToken": f"{host.launch_id}-1",
            "MinCount": 1,
            "MaxCount": 1,
        }
    ]
    assert world.sleeps == [1.0, 1.0]
    assert hosts_fixture.SIZES == {
        "small": "m7i-flex.large",
        "medium": "m7i-flex.xlarge",
        "large": "m7i-flex.2xlarge",
        "xlarge": "m7i-flex.4xlarge",
    }

    # No capacity in a zone: the next subnet, with the next ordinal and so a new token. EC2 says so
    # as an error of the service, which the SDK would send again by itself, to the same subnet: the
    # second time, the calls go through the SDK's own client, and each attempt is one request.
    for wired in (None, Wired(monkeypatch)):
        world = World(programs, ec2=wired)
        world.ec2.answers = [refusal("InsufficientInstanceCapacity", 500)]
        with world.script() as script:
            host = script.launch()
            script.wait_running(host)
        first, second = world.ec2.calls("run_instances")
        assert [call["NetworkInterfaces"][0]["SubnetId"] for call in (first, second)] == SUBNETS[:2]
        assert [call["ClientToken"] for call in (first, second)] == [f"{host.launch_id}-1", f"{host.launch_id}-2"]
        assert {key: value for key, value in first.items() if key not in ("NetworkInterfaces", "ClientToken")} == {
            key: value for key, value in second.items() if key not in ("NetworkInterfaces", "ClientToken")
        }
        assert (host.subnet, first["InstanceType"]) == (SUBNETS[1], "m7i-flex.large")
        if wired is not None:
            assert wired.wire == [(SUBNETS[0], f"{host.launch_id}-1"), (SUBNETS[1], f"{host.launch_id}-2")]

    # Through the SDK's client too, an answer whose result is unknown is one request, and the end.
    wired = Wired(monkeypatch)
    wired.answers = [refusal("InternalError", 500)]
    assert ended(World(programs, ec2=wired)).cause is Cause.LAUNCH_FAILED
    assert [subnet for subnet, _ in wired.wire] == SUBNETS[:1]

    # How a launch ends with no host: the answers, the cause, and the calls it took.
    no_capacity = refusal("InsufficientInstanceCapacity", 500)
    for answers, cause, calls in (
        ([no_capacity, no_capacity, no_capacity], Cause.CAPACITY_UNAVAILABLE, 3),
        ([refusal("VcpuLimitExceeded")], Cause.CAPACITY_UNAVAILABLE, 1),
        ([refusal("InstanceLimitExceeded")], Cause.CAPACITY_UNAVAILABLE, 1),
        ([refusal("InvalidParameterCombination")], Cause.LAUNCH_FAILED, 1),
        # A request EC2 calls unsupported is not a zone without capacity.
        ([refusal("Unsupported")], Cause.LAUNCH_FAILED, 1),
        # A result that is unknown: no other zone is tried, where a second instance could start.
        ([refusal("InternalError", 500)], Cause.LAUNCH_FAILED, 1),
        ([ReadTimeoutError(endpoint_url="https://ec2.example.com")], Cause.LAUNCH_FAILED, 1),
    ):
        world = World(programs)
        world.ec2.answers = list(answers)
        assert ended(world).cause is cause, answers
        assert len(world.ec2.calls("run_instances")) == calls, answers
        assert not world.ec2.instances

    # An instance EC2 reports elsewhere than asked is terminated.
    for misplaced in (
        {"SubnetId": SUBNETS[2]},
        {"SecurityGroups": [{"GroupId": SEATS[2]}]},
        {"SecurityGroups": [{"GroupId": SEATS[1]}, {"GroupId": BUILD_GROUP}]},
        {"PublicIpAddress": PUBLIC_ADDRESS},
        {"NetworkInterfaces": [{"SubnetId": SUBNETS[0], "Groups": [{"GroupId": SEATS[1]}, {"GroupId": SEATS[2]}]}]},
    ):
        world = World(programs)
        world.ec2.reported = lambda instance, misplaced=misplaced: instance | misplaced
        assert ended(world).cause is Cause.PLACEMENT_WRONG, misplaced
        (instance,) = world.ec2.instances
        assert world.ec2.calls("terminate_instances")[0] == {"InstanceIds": [instance]}, misplaced
        assert not world.ec2.alive()

    # So is one that never runs.
    world = World(programs)
    world.ec2.reads_before_running = 10**6
    assert ended(world).cause is Cause.LAUNCH_FAILED
    assert world.now >= hosts_fixture.RUNNING_TIMEOUT
    assert not world.ec2.alive()

    # No launch at all, and the refusal's sentence, when anything a script needs is missing.
    def missing(change: Any = None, **machine: Any) -> Refusal:
        world = World(programs, **machine)
        if change is not None:
            change(world)
        with pytest.raises(Refused) as caught, world.script():
            raise AssertionError("a script that was refused ran")
        assert not world.ec2.calls("run_instances")
        assert not world.ec2.calls("terminate_instances")
        return caught.value.refusal

    def far_seat(world: World) -> None:
        world.ec2.groups[1]["VpcId"] = ELSEWHERE

    def fourth_zone(world: World, *groups: str) -> None:
        for group in groups:
            subnet = {"SubnetId": an_id("subnet", f"{group} d"), "VpcId": NETWORK, "AvailabilityZone": "d"}
            world.ec2.subnets.append(subnet | {"Tags": tags(**{"aws-cdk:subnet-name": group})})

    assert missing(lambda world: world.ec2.templates.clear()) is Refusal.NO_FIXTURE
    assert missing(lambda world: world.ssm.documents.remove(DOCUMENT_NAME)) is Refusal.NO_FIXTURE
    assert missing(lambda world: world.ec2.groups.__delitem__(slice(1, None))) is Refusal.NO_FIXTURE
    # The fixture has two seats: one of them alone is a part missing, whichever it is.
    assert missing(lambda world: world.ec2.groups.pop(1)) is Refusal.NO_FIXTURE
    assert missing(lambda world: world.ec2.groups.pop(2)) is Refusal.NO_FIXTURE
    assert missing(lambda world: world.ec2.subnets.__delitem__(slice(2, None))) is Refusal.NO_FIXTURE
    # The VPC has a private subnet in each of its three zones: two of them are a part missing.
    assert missing(lambda world: world.ec2.subnets.pop()) is Refusal.NO_FIXTURE
    # So is a fourth zone of the VPC, which a public subnet shows, with no private subnet.
    assert missing(lambda world: fourth_zone(world, "Public")) is Refusal.NO_FIXTURE
    assert missing(far_seat) is Refusal.NO_FIXTURE
    assert missing(plugin=None) is Refusal.NO_PLUGIN
    assert missing(plugin="1.2.763.9") is Refusal.NO_PLUGIN
    assert missing(plugin="no version") is Refusal.NO_PLUGIN
    assert missing(without="ssh") is Refusal.NO_SSH
    assert missing(without="ssh-keygen") is Refusal.NO_SSH
    assert missing(lambda world: setattr(world, "credentials", None)) is Refusal.NO_CREDENTIALS
    assert missing(lambda world: setattr(world, "region", None)) is Refusal.NO_CREDENTIALS
    # A later plugin is compared number by number, and is not missing.
    with World(programs, plugin="1.10.0.0").script():
        pass
    # A VPC of four zones with a private subnet in each is whole: a launch has four subnets to try.
    world = World(programs)
    fourth_zone(world, "Public", "Private")
    with world.script() as script:
        assert script.fixture.subnets == [*SUBNETS, an_id("subnet", "Private d")]


def test_every_launched_instance_is_terminated(programs: Path) -> None:
    # After a script that returns.
    world = World(programs)
    with world.script() as script:
        script.wait_running(script.launch())
        script.launch("large", seat=2)
        assert len(world.ec2.alive()) == 2
    assert len(world.ec2.instances) == 2
    assert not world.ec2.alive()
    assert script.left == 0

    # After one that raises.
    world = World(programs)
    with pytest.raises(ZeroDivisionError), world.script() as script:
        script.launch()
        raise ZeroDivisionError
    assert len(world.ec2.instances) == 1
    assert not world.ec2.alive()

    # After one that a signal interrupts: during the launch call, once EC2 has started the instance
    # and before the script holds its ID, and during the wait. The handlers are then as before.
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        for moment in ("started", "describe_instances"):
            world = World(programs)
            before = signal.getsignal(number)
            with pytest.raises(Interrupted) as interrupted, world.script() as script:
                world.ec2.during[moment] = lambda number=number: send(number)
                script.wait_running(script.launch())
            assert interrupted.value.signal == number
            assert len(world.ec2.instances) == 1, (number, moment)
            assert not world.ec2.alive(), (number, moment)
            assert signal.getsignal(number) is before

    # A second signal, while the hosts are ended, does not stop the ending.
    world = World(programs)
    with pytest.raises(Interrupted), world.script() as script:
        script.launch()
        script.launch()
        world.ec2.during["terminate_instances"] = lambda: os.kill(os.getpid(), signal.SIGINT)
        send(signal.SIGTERM)
    assert len(world.ec2.instances) == 2
    assert not world.ec2.alive()

    # A call EC2 accepted while the SDK reported a timeout: the script holds no ID, makes no other
    # attempt, and still ends the instance, which EC2 does not show for its first 20 seconds.
    world = World(programs)
    world.ec2.answers = [Lost(ReadTimeoutError(endpoint_url="https://ec2.example.com"))]
    world.ec2.shown_after = 20.0
    with pytest.raises(LaunchEnded) as lost, world.script() as script:
        script.launch()
    assert lost.value.cause is Cause.LAUNCH_FAILED
    assert len(world.ec2.calls("run_instances")) == 1
    assert len(world.ec2.instances) == 1
    assert not world.ec2.alive()

    # EC2 does not show at once an instance it has started, to a read or to a termination. A script
    # that ends before it does still ends the instance: one that returns at once, one that waits,
    # and one a signal interrupts in the launch call.
    world = World(programs)
    world.ec2.shown_after = 20.0
    with world.script() as script:
        script.launch()
    assert (len(world.ec2.instances), world.ec2.alive(), script.left) == (1, [], 0)

    world = World(programs)
    world.ec2.shown_after = 20.0
    with world.script() as script:
        script.wait_running(script.launch())
        assert world.now >= 20.0
    assert (len(world.ec2.instances), world.ec2.alive(), script.left) == (1, [], 0)

    world = World(programs)
    world.ec2.shown_after = 20.0
    with pytest.raises(Interrupted), world.script() as script:
        world.ec2.during["started"] = lambda: send(signal.SIGINT)
        script.launch()
    assert (len(world.ec2.instances), world.ec2.alive(), script.left) == (1, [], 0)

    # A call that takes long, and that EC2 accepts at its last moment: the patience counts from the
    # end of the call, whether a signal or the SDK's timeout ended it.
    for lost in (None, Lost(ReadTimeoutError(endpoint_url="https://ec2.example.com"))):
        world = World(programs)
        world.ec2.shown_after = 20.0
        world.ec2.answers = [lost]
        world.ec2.during["run_instances"] = lambda world=world: world.sleep(hosts_fixture.LAUNCH_GRACE - 10.0)
        if lost is None:
            world.ec2.during["started"] = lambda: send(signal.SIGINT)
        with pytest.raises(LaunchEnded if lost else Interrupted), world.script() as script:
            script.launch()
        assert (len(world.ec2.instances), world.ec2.alive(), script.left) == (1, [], 0), lost

    # The patience has an end, the launch grace, after which the instance is counted as left.
    world = World(programs)
    world.ec2.shown_after = float("inf")
    with world.script() as script:
        script.launch()
    assert script.left == 1
    assert hosts_fixture.LAUNCH_GRACE <= world.now < 2 * hosts_fixture.LAUNCH_GRACE

    # A termination EC2 refuses at first is tried again.
    world = World(programs)
    world.ec2.failing_terminations = 2
    with world.script() as script:
        script.launch()
    assert not world.ec2.alive()
    assert script.left == 0

    # What an earlier run of the script left is terminated at the next start, before the launch.
    # An instance of another prefix, a host with no prefix and a terminated one are left alone,
    # even by a read that answers with more than its filters asked.
    for unfiltered in (False, True):
        world = World(programs)
        world.ec2.unfiltered = unfiltered
        leftover = world.ec2.hold("leftover", "spike-s12-" + "0" * 32)
        others = [
            world.ec2.hold("another spike", "spike-s13-" + "1" * 32),
            world.ec2.hold("a longer id", "spike-s1-" + "2" * 32),
            world.ec2.hold("a student's host", "3" * 32),
            world.ec2.hold("gone", "spike-s12-" + "4" * 32, state="terminated"),
        ]
        with world.script("S12") as script:
            assert world.ec2.calls("terminate_instances") == [{"InstanceIds": [leftover]}]
            assert not world.ec2.calls("run_instances")
            script.launch()
        assert world.ec2.instances[leftover]["State"]["Name"] == "shutting-down"
        assert [world.ec2.instances[other]["State"]["Name"] for other in others] == ["running"] * 3 + ["terminated"]
        asked = {name for call in world.ec2.calls("terminate_instances") for name in call["InstanceIds"]}
        assert not asked & set(others)

    # A leftover that cannot be ended: nothing is launched.
    world = World(programs)
    world.ec2.hold("leftover", "spike-s12-" + "0" * 32)
    world.ec2.failing_terminations = 10**6
    with pytest.raises(Refused) as refused, world.script("S12"):
        raise AssertionError("a script that was refused ran")
    assert refused.value.refusal is Refusal.NOT_SWEPT
    assert not world.ec2.calls("run_instances")


def test_nothing_identifying_is_printed(
    programs: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sentences = {
        *Refusal,
        *(getattr(hosts_fixture, name) for name in ("READY", "INTERRUPTED", "NOT_ENDED", "UNSETTLED", "NO_ARGUMENT")),
    }
    step = re.compile(
        r"(machine|fixture|earlier hosts|launch|running|hosts): "
        r"(ok|refused|capacity_unavailable|launch_failed|placement_wrong|\d+ ended) in \d+\.\d s( \([A-Za-z]+\))?"
    )

    def printed(world: World) -> list[str]:
        """What a run printed, which holds nothing of what the stand-ins answered with."""
        captured = capsys.readouterr()
        text = captured.out + captured.err
        secrets = {
            REGION,
            MESSAGE,
            NAMED,
            PUBLIC_ADDRESS,
            NETWORK,
            BUILD_GROUP,
            *SEATS.values(),
            *SUBNETS,
            *world.launch_ids(),
        }
        for instance in world.ec2.instances.values():
            secrets |= {instance["InstanceId"], instance.get("PrivateIpAddress", MESSAGE)}
        assert not [secret for secret in secrets if secret in text]
        lines = text.splitlines()
        assert lines
        assert not [line for line in lines if line not in sentences and not step.fullmatch(line)]
        return lines

    # A launch by a spike's script, with a leftover.
    world = World(programs)
    world.ec2.hold("leftover", "spike-s12-" + "0" * 32)
    with world.script() as script:
        host = script.launch()
        script.wait_running(host)
        assert host.instance not in repr(host)
        assert host.launch_id not in repr(host)
    lines = printed(world)
    assert [line.partition(" in ")[0] for line in lines] == [
        "machine: ok",
        "fixture: ok",
        "earlier hosts: 1 ended",
        "launch: ok",
        "running: ok",
        "hosts: 1 ended",
    ]

    # Run alone: each step with its outcome and its seconds, the host terminated, exit 0.
    world = World(programs)
    assert world.main() == 0
    assert len(world.ec2.instances) == 1
    assert not world.ec2.alive()
    assert world.ec2.calls("run_instances")[0]["InstanceType"] == "m7i-flex.large"
    lines = printed(world)
    assert "running: ok in 2.0 s" in lines
    assert lines[-2:] == ["hosts: 1 ended in 0.0 s", hosts_fixture.READY]

    # Failures, whose answers carry an instance's ID, an address, the launch ID and a message. An
    # error of the SDK is printed as its class name.
    world = World(programs)
    world.ec2.during["run_instances"] = lambda: world.ec2.answers.append(
        refusal("InvalidParameterCombination", message=f"{MESSAGE} {world.launch_ids()[0]}")
    )
    assert world.main() == 1
    assert "launch: launch_failed in 0.0 s (ClientError)" in printed(world)

    world = World(programs)
    world.ec2.answers = [refusal("InsufficientInstanceCapacity", 500)] * 3
    assert world.main() == 1
    assert "launch: capacity_unavailable in 0.0 s (ClientError)" in printed(world)

    # An answer the SDK cannot read is an error of the launch too, whose class is no error of the
    # SDK's own bases. What the answer held is not printed, and the instance EC2 started is ended.
    wired = Wired(monkeypatch)
    wired.garbled = f"<RunInstancesResponse {MESSAGE}"
    world = World(programs, ec2=wired)
    assert world.main() == 1
    assert printed(world)[-2:] == [
        "launch: launch_failed in 0.0 s (ResponseParserError)",
        "hosts: 1 ended in 0.0 s",
    ]
    assert len(wired.instances) == 1
    assert not wired.alive()

    # What the SDK writes to its loggers of an error, its message and its traceback, reaches no
    # handler the script has set: here, credentials that cannot be refreshed to sign the call.
    class Stale(CredentialProvider):
        def load(self) -> DeferredRefreshableCredentials:
            return DeferredRefreshableCredentials(refresh, "fixture")

    def refresh() -> NoReturn:
        raise CredentialRetrievalError(provider="fixture", error_msg=MESSAGE)

    sent: list[object] = []
    monkeypatch.setattr(URLLib3Session, "send", lambda *request: sent.append(request))
    session = Session()
    session.get_component("credential_provider").insert_before("env", Stale())
    world = World(programs)
    world.ec2.run_instances = session.create_client("ec2", region_name=REGION).run_instances
    logging_was = logging.root.manager.disable
    handler = logging.StreamHandler()
    logging.getLogger().addHandler(handler)
    try:
        assert world.main() == 1
    finally:
        logging.getLogger().removeHandler(handler)
    assert "launch: launch_failed in 0.0 s (CredentialRetrievalError)" in printed(world)
    assert not sent, "a call that cannot be signed is not sent"

    # The SDK also logs each request it sends, with the session's token, on a logger of its own
    # that may have its own handler and level, whatever its parents have: nothing reaches it, nor
    # the recorder of a warning given during a call. Afterwards both are as the script had them.
    wired = Wired(monkeypatch, token=TOKEN)
    wired.during["describe_instances"] = lambda: warnings.warn(MESSAGE, stacklevel=1)
    world = World(programs, ec2=wired)
    logged = StringIO()
    handler = logging.StreamHandler(logged)
    endpoint = logging.getLogger("botocore.endpoint")
    level = endpoint.level
    endpoint.setLevel(logging.DEBUG)
    endpoint.addHandler(handler)
    try:
        with warnings.catch_warnings(record=True) as warned:
            warnings.simplefilter("always")
            assert world.main() == 0
            warnings.warn("a warning of the script's own, after the run", stacklevel=1)
        endpoint.debug("a line of the script's own, after the run")
    finally:
        endpoint.removeHandler(handler)
        endpoint.setLevel(level)
    assert wired.tokens == [TOKEN], "the request was signed as the session"
    assert logged.getvalue().splitlines() == ["a line of the script's own, after the run"]
    assert [str(warning.message) for warning in warned] == ["a warning of the script's own, after the run"]
    assert logging.root.manager.disable == logging_was
    printed(world)

    world = World(programs)
    world.ec2.reported = lambda instance: instance | {"PublicIpAddress": PUBLIC_ADDRESS}
    assert world.main() == 1
    assert "running: placement_wrong in 2.0 s" in printed(world)

    # A host that cannot be ended: the step names the class of the SDK's error, and no more of it.
    world = World(programs)
    world.ec2.failing_terminations = 10**6
    assert world.main() == 1
    assert printed(world)[-2:] == ["hosts: 0 ended in 4.0 s (ClientError)", hosts_fixture.NOT_ENDED]

    world = World(programs)
    world.ec2.hold("leftover", "spike-fixture-" + "0" * 32)
    world.ec2.failing_terminations = 10**6
    assert world.main() == 1
    assert printed(world)[-2:] == ["earlier hosts: refused in 4.0 s (ClientError)", Refusal.NOT_SWEPT]
    assert not world.ec2.calls("run_instances")

    world = World(programs)
    world.ec2.answers = [Lost(ReadTimeoutError(endpoint_url="https://ec2.example.com"))]
    world.ec2.shown_after = float("inf")
    assert world.main() == 1
    lines = printed(world)
    assert "launch: launch_failed in 0.0 s (ReadTimeoutError)" in lines
    assert lines[-2:] == ["hosts: 0 ended in 120.0 s", hosts_fixture.UNSETTLED]

    # An argument the command does not take is refused, and not repeated: it may be anything.
    world = World(programs)
    for argument in (PUBLIC_ADDRESS, f"--region={REGION}"):
        with pytest.raises(SystemExit) as refused:
            world.main(argument)
        assert refused.value.code == 2
        assert printed(world) == [hosts_fixture.NO_ARGUMENT]
    assert not world.ec2.log

    world = World(programs)
    world.ec2.describe_launch_templates = lambda **_: (_ for _ in ()).throw(refusal("UnauthorizedOperation", 403))
    assert world.main() == 1
    assert printed(world)[-2:] == ["fixture: refused in 0.0 s (ClientError)", Refusal.UNREAD]

    world = World(programs, plugin=None)
    assert world.main() == 1
    assert printed(world) == ["machine: refused in 0.0 s", Refusal.NO_PLUGIN]

    world = World(programs)
    world.ec2.during["started"] = lambda: send(signal.SIGINT)
    assert world.main() == 128 + signal.SIGINT
    assert not world.ec2.alive()
    assert printed(world)[-2:] == ["hosts: 1 ended in 0.0 s", hosts_fixture.INTERRUPTED]


def test_an_mfa_code_is_asked_hidden_or_not_at_all(
    programs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK's default chain, on a profile whose role asks for an MFA code, and a terminal."""
    device = "arn:aws:iam::123456789012:mfa/example"
    code = "135790"
    config = tmp_path / "config"
    config.write_text(
        f"[profile owner]\nregion = {REGION}\nrole_arn = arn:aws:iam::123456789012:role/example\n"
        f"mfa_serial = {device}\nsource_profile = example\n"
        "[profile example]\naws_access_key_id = example\naws_secret_access_key = example\n"
    )
    for name in [name for name in os.environ if name.startswith("AWS_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_PROFILE", "owner")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    World(programs)

    # The service refuses the role, at length, in place of the network.
    sent: list[dict[str, str]] = []

    def answer(_transport: object, request: Any) -> AWSResponse:
        sent.append({key: value for key, (value,) in parse_qs(request.body).items()})
        refused = f"<ErrorResponse><Error><Code>AccessDenied</Code><Message>{MESSAGE}</Message></Error></ErrorResponse>"
        return AWSResponse(request.url, 403, {}, Body(refused.encode()))

    monkeypatch.setattr(URLLib3Session, "send", answer)
    terminal, slave = pty.openpty()
    monkeypatch.setattr(hosts_fixture, "TERMINAL", os.ttyname(slave))

    def run() -> tuple[str, list[str]]:
        """What a run alone wrote to the terminal, and what it printed."""
        assert hosts_fixture.main([], clock=lambda: 0.0) == 1
        shown = b""
        while select.select([terminal], [], [], 0)[0]:
            shown += os.read(terminal, 1024)
        captured = capsys.readouterr()
        text = captured.out + captured.err
        assert not [secret for secret in (device, code, MESSAGE, REGION) if secret in text + shown.decode()]
        return shown.decode(), text.splitlines()

    def typing() -> None:
        asked.append(os.read(terminal, 1024).decode())
        os.write(terminal, f"{code}\n".encode())

    try:
        # The code is asked with the module's own prompt, read with the echo off, and given to the
        # SDK alone: the terminal shows nothing of it, and nothing of the device.
        asked: list[str] = []
        typist = threading.Thread(target=typing, daemon=True)
        typist.start()
        shown, lines = run()
        typist.join(timeout=10)
        assert asked == [hosts_fixture.MFA_PROMPT]
        assert shown == "\r\n"
        assert [(call["Action"], call["SerialNumber"], call["TokenCode"]) for call in sent] == [
            ("AssumeRole", device, code)
        ]
        assert lines[-2:] == ["fixture: refused in 0.0 s (ClientError)", Refusal.UNREAD]
        assert termios.tcgetattr(slave)[3] & termios.ECHO, "the terminal is left as it was"

        # A terminal whose echo cannot be turned off, and no terminal: nothing is asked, read or sent.
        del sent[:]
        with monkeypatch.context() as patch:
            patch.setattr(termios, "tcsetattr", lambda *_: (_ for _ in ()).throw(termios.error(25, MESSAGE)))
            assert run() == ("", ["machine: ok in 0.0 s", "fixture: refused in 0.0 s", Refusal.NO_HIDDEN_ENTRY])
        monkeypatch.setattr(hosts_fixture, "TERMINAL", str(tmp_path / "no terminal"))
        assert run() == ("", ["machine: ok in 0.0 s", "fixture: refused in 0.0 s", Refusal.NO_HIDDEN_ENTRY])
        assert not sent
    finally:
        os.close(terminal)
        os.close(slave)


def test_help_needs_no_credentials() -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    asked = subprocess.run(
        [sys.executable, "spikes/hosts_fixture.py", "--help"],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert asked.returncode == 0, asked.stderr
    assert "S12" in asked.stdout
