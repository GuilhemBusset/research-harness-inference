"""Spike S16's script (`spikes/s16_isolation.py`): the probes it runs and on which host, the
targets it finds, the channel requests it signs, the reads of the drained seat, the verdict they
give and what it prints. The shared module's `Script`, EC2, Elastic Load Balancing, ECS, Systems
Manager and the message service are stand-ins that answer from a small world, and so are the
commands run on a host. The clock is the test's: nothing here opens a connection or waits, and no
number is a measurement. The probe's own program is run once on this machine, with a resolver and a
socket of the test's in place of the system's.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import os
import shlex
import signal
import subprocess
import sys
import urllib.error
import urllib.request
from contextlib import nullcontext
from dataclasses import dataclass, field
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn, Self
from urllib.parse import urlsplit
from urllib.response import addinfourl

import pytest
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from botocore.exceptions import ClientError, ReadTimeoutError

import hosts_fixture
import hosts_record
import s16_isolation as s16
from hosts_fixture import Cause, Connection, Enrolment, Fixture, Host, Outcome, Refusal
from s16_isolation import CONNECTED, CONTROL, DATA, LISTENER_PORT, OTHER, OWN, QUIET_PORT, REFUSED, TIMED_OUT

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

REPO = Path(__file__).resolve().parents[3]
REGION = "xx-nowhere-7"

# What the stand-ins hold that the script may neither print nor record, each as it was made.
IDENTIFYING: set[str] = set()


def identifying(text: str) -> str:
    IDENTIFYING.add(text)
    return text


def digest(of: object) -> str:
    return hashlib.sha256(str(of).encode()).hexdigest()


def an_id(prefix: str, of: object) -> str:
    """A resource ID of EC2's form, made from what it stands for."""
    return identifying(f"{prefix}-{digest(f'{prefix} {of}')[:17]}")


def arn(resource: str) -> str:
    return identifying(f"arn:aws:ecs:{REGION}:123456789012:{resource}")


NETWORK, ELSEWHERE = an_id("vpc", "seats"), an_id("vpc", "elsewhere")
GROUPS = {1: an_id("sg", 1), 2: an_id("sg", 2)}
SUBNETS = [an_id("subnet", zone) for zone in "abc"]
INTERFACE = an_id("eni", "left")
DENIED = identifying(f"User: {arn('assumed-role/owner')} is not authorized to perform this on {GROUPS[2]}")


def refused(operation: str) -> ClientError:
    """AWS refuses a call, in words that name the caller and the resource."""
    return ClientError({"Error": {"Code": "AccessDenied", "Message": DENIED}}, operation)


def host_key(host: Host) -> str:
    """The SSH public host key a host's enrolment reads."""
    blob = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4) + hashlib.sha256(host.instance.encode()).digest()
    return identifying(f"ssh-ed25519 {base64.b64encode(blob).decode()}")


def role_credentials(host: int) -> dict[str, str]:
    """What the instance metadata service of a host gives of its role's credentials."""
    made = digest(f"role of host {host}")
    return {
        "Code": "Success",
        "AccessKeyId": identifying("ASIA" + made[:16].upper()),
        "SecretAccessKey": identifying(made[16:56]),
        "Token": identifying(f"role-token-{made}"),
        "Expiration": "2026-01-15T15:00:00Z",
    }


def task(name: str, subnet: str, status: str = "RUNNING", desired: str = "RUNNING") -> dict[str, Any]:
    details = {"subnetId": subnet, "networkInterfaceId": an_id("eni", name), "privateIPv4Address": name}
    return {
        "taskArn": arn(f"task/{name}"),
        "lastStatus": status,
        "desiredStatus": desired,
        "attachments": [
            {"type": "ElasticNetworkInterface", "details": [{"name": key, "value": details[key]} for key in details]}
        ],
    }


def instance(name: str, pool: str, state: str = "running") -> dict[str, Any]:
    return {
        "InstanceId": an_id("i", name),
        "PrivateIpAddress": name,
        "State": {"Name": state},
        "Tags": [{"Key": "rhi-pool", "Value": pool}],
    }


def balancer(name: str, scheme: str, network: str) -> dict[str, Any]:
    return {"DNSName": name, "Scheme": scheme, "VpcId": network}


@dataclass
class Place:
    """Something a probe may be sent to: its private address or its name, the seat it is in, if
    it is a host, and the ports it listens on."""

    address: str
    seat: int | None = None
    ports: set[int] = field(default_factory=set)


@dataclass
class Sent:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes
    read_body: bool = False


@dataclass
class Opened:
    """One opening of the agent's end that the stand-in was asked for: its address, its headers, the
    token it was given, the ClientId the registration carried, and host 3's instance."""

    url: str
    headers: dict[str, str]
    token: str
    client_id: str
    instance_id: str


@dataclass
class Read:
    """One call that read a page of the seat's network interfaces: when it began and ended on the
    test's clock, and, when it gave the last page of a read, how many the read's pages held."""

    started: float
    ended: float
    count: int | None


@dataclass
class World:
    """What the stand-ins answer from, and what they were asked. As made, it is the fixture as the
    table expects it: a seat admits itself and nothing else admits a host."""

    # The words of the probes that do not follow from the seats, by the host that probes, numbered
    # from 1, the place's name and the port. None is a probe that printed no word.
    answers: dict[tuple[int, str, int], str | None] = field(default_factory=dict)
    # The statuses the message service answers with, where it does not grant a host its own alone.
    statuses: dict[tuple[str, str], int] = field(default_factory=dict)
    # The status the opening of the agent's end on host 3 answers the upgrade with, when it is
    # tried, and whether its registration's answer carries a token for it to use.
    opening: int = 101
    registration_token: bool = True
    # The reads of the seat's interfaces, each as its pages: the interfaces of a page, the error
    # the page raises, or None for an answer that holds no list. Once they are spent, a read is one
    # page that holds none.
    reads: list[list[Any]] = field(default_factory=list)
    pool: list[dict[str, Any]] = field(default_factory=list)
    balancers: list[list[dict[str, Any]]] = field(default_factory=list)
    clusters: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # The operations AWS refuses, whether the message service cannot be reached, the launch that
    # finds no capacity, the probe during which Ctrl-C arrives, the call of Systems Manager during
    # which it arrives, once, and the refusal of the shared module before any launch.
    failing: set[str] = field(default_factory=set)
    unreachable: bool = False
    no_capacity_at: int | None = None
    interrupted_at: int | None = None
    interrupted_in: str | None = None
    refusal: Refusal | None = None
    # The hosts EC2 does not show, and those on which no listener starts, numbered from 1.
    unshown: set[int] = field(default_factory=set)
    deaf: set[int] = field(default_factory=set)
    # The calls that end a session whose answer is lost before one is answered.
    endings_lost: int = 0

    now: float = 1000.0
    places: dict[str, Place] = field(default_factory=dict)
    hosts: list[Host] = field(default_factory=list)
    ended: set[str] = field(default_factory=set)
    listeners: list[tuple[int, int]] = field(default_factory=list)
    probed: list[tuple[int, str, int]] = field(default_factory=list)
    sessions: dict[str, int] = field(default_factory=dict)
    sessions_ended: list[str] = field(default_factory=list)
    sent: list[Sent] = field(default_factory=list)
    opened_calls: list[Opened] = field(default_factory=list)
    reads_begun: int = 0
    read_log: list[Read] = field(default_factory=list)
    terminated_at: float | None = None
    events: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.pool = self.pool or [
            instance("ending-pool-instance", "mock", "shutting-down"),
            instance("coursework-instance", "coursework"),
            instance("pool-instance", "mock"),
        ]
        self.balancers = self.balancers or [
            [balancer("public-balancer", "internet-facing", NETWORK)],
            [balancer("balancer-elsewhere", "internal", ELSEWHERE), balancer("internal-balancer", "internal", NETWORK)],
        ]
        self.clusters = self.clusters or {
            arn("cluster/gateway"): [task("gateway-task", SUBNETS[1]), task("starting-task", SUBNETS[1], "PENDING")],
            arn("cluster/other"): [
                task("grafana-task", SUBNETS[2]),
                task("task-elsewhere", an_id("subnet", "far")),
                # ECS was asked to stop both: one still runs, and is a target until it has stopped.
                task("stopping-task", SUBNETS[0], "RUNNING", "STOPPED"),
                task("stopped-task", SUBNETS[0], "STOPPED", "STOPPED"),
            ],
        }
        listening = {"internal-balancer": 80, "pool-instance": 8000, "gateway-task": 8080, "grafana-task": 3000}
        for name in (
            *(held["PrivateIpAddress"] for held in self.pool),
            *(held["DNSName"] for page in self.balancers for held in page),
            *(held["attachments"][0]["details"][2]["value"] for tasks in self.clusters.values() for held in tasks),
        ):
            # A place's name stands for its address, or for a load balancer's name.
            self.places[name] = Place(
                identifying(f"{name}.{digest(name)[:8]}.internal"), None, {listening.get(name, 0)}
            )
        self.session = SimpleNamespace(
            region_name=REGION, client=lambda service: {"elbv2": Balancing(self), "ecs": Containers(self)}[service]
        )

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds

    def fail(self, operation: str) -> None:
        if operation in self.failing:
            raise refused(operation)

    def signalled(self, operation: str) -> None:
        """Ctrl-C arrives during a call, once."""
        if operation == self.interrupted_in:
            self.interrupted_in = None
            signal.raise_signal(signal.SIGINT)

    def address(self, name: str) -> str:
        return self.places[name].address

    def named(self, address: str) -> str:
        return next((name for name, place in self.places.items() if place.address == address), "nowhere")

    def word(self, source: int, name: str, port: int) -> str | None:
        """What a probe from a host prints: the path is open inside a seat and closed otherwise."""
        if (source, name, port) in self.answers:
            return self.answers[source, name, port]
        place = self.places[name]
        if place.seat is None or place.seat != self.hosts[source - 1].seat:
            return TIMED_OUT
        return CONNECTED if port in place.ports else REFUSED

    def next_read(self) -> list[Any]:
        self.reads_begun += 1
        return self.reads[self.reads_begun - 1] if self.reads_begun <= len(self.reads) else [[]]

    def send(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes, *, read_body: bool = False
    ) -> tuple[int, bytes | None]:
        """The message service: it grants a host's credentials that host's channels, and no other.
        It gives the body of an answer only when the script asks to read it, and only the script's
        own request says whether it did, which is tracked for the test."""
        self.events.append("request")
        self.sent.append(Sent(method, url, dict(headers), body, read_body))
        if self.unreachable:
            raise urllib.error.URLError(identifying(f"no route to ssmmessages.{REGION}.amazonaws.com"))
        kind, _, of = urlsplit(url).path.removeprefix("/v1/").partition("/")
        channel = {"control-channel": CONTROL, "data-channel": DATA}[kind]
        owner = [host.instance for host in self.hosts].index(of) + 1 if channel == CONTROL else self.sessions[of]
        signer = next(n for n in (1, 2, 3) if role_credentials(n)["AccessKeyId"] in headers["Authorization"])
        status = self.statuses.get((channel, OWN if owner == 1 else OTHER), 201 if signer == owner else 403)
        body_out = None
        if read_body:
            # The service answers CreateDataChannel with XML, as the pinned agent decodes it.
            token = identifying(f"channel-token-{digest(of)}")
            inner = f"<TokenValue>{token}</TokenValue>" if self.registration_token else ""
            body_out = f"<CreateDataChannelResponse>{inner}</CreateDataChannelResponse>".encode()
        return status, body_out

    def open_end(
        self, url: str, headers: Mapping[str, str], token: str, *, client_id: str, instance_id: str
    ) -> int:
        """The opening of the agent's end: it keeps what it was asked and answers with a status."""
        self.events.append("open")
        self.opened_calls.append(Opened(url, dict(headers), token, client_id, instance_id))
        return self.opening


class Fleet:
    """Stands for the shared module's `Script`: the hosts it launches are places of the world, and
    a command run on one is answered from the world."""

    def __init__(self, world: World) -> None:
        self.world, self.left = world, 0
        self.clients = SimpleNamespace(ec2=Machines(world), ssm=Manager(world))
        self.fixture = Fixture(seats=dict(GROUPS), subnets=list(SUBNETS))

    def script(self, spike: str, *, session: object, clock: object, sleep: object) -> Fleet:
        assert spike == "S16"
        assert session is self.world.session
        return self

    def __enter__(self) -> Self:
        if self.world.refusal is not None:
            raise hosts_fixture.Refused(self.world.refusal)
        self.handler = signal.signal(signal.SIGINT, self.interrupt)
        return self

    def interrupt(self, number: int, _frame: object) -> None:
        """Ctrl-C interrupts the run, as the shared module's handler does."""
        raise hosts_fixture.Interrupted(number)

    def __exit__(self, *_: object) -> None:
        signal.signal(signal.SIGINT, self.handler)
        self.world.events.append("hosts ended")
        self.world.ended |= {host.instance for host in self.world.hosts}

    def launch(self, size: str, seat: int) -> Host:
        world, number = self.world, len(self.world.hosts) + 1
        if world.no_capacity_at == number:
            raise hosts_fixture.LaunchEnded(Cause.CAPACITY_UNAVAILABLE)
        launch_id = identifying(f"spike-s16-{digest(number)[:32]}")
        host = Host(size, seat, launch_id, an_id("i", number), SUBNETS[0], GROUPS[seat])
        world.hosts.append(host)
        world.places[f"host{number}"] = Place(identifying(f"10.0.{seat}.{number + 10}"), seat, {22})
        return host

    def wait_running(self, host: Host) -> None:
        assert host in self.world.hosts

    def enrol(self, host: Host, wait: float) -> Enrolment:
        now = self.world.now
        return Enrolment(now, now, key_hash=identifying(digest(host.instance)), host_key=host_key(host))

    def ssh(self, host: Host, key: str, command: str) -> Connection:
        world, number = self.world, self.world.hosts.index(host) + 1
        assert key == host_key(host)
        assert host.instance not in world.ended
        python, flag, program, *arguments = shlex.split(command)
        assert (python, flag) == ("python3", "-c")
        if program == s16.LISTENER:
            (port,) = arguments
            if number in world.deaf:
                return Connection(Outcome.RAN, 1, b"")
            world.listeners.append((number, int(port)))
            world.places[f"host{number}"].ports.add(int(port))
            return Connection(Outcome.RAN, 0, b"listening\n")
        if program == s16.CREDENTIALS:
            assert not arguments
            return Connection(Outcome.RAN, 0, json.dumps(role_credentials(number)).encode() + b"\n")
        assert program == s16.PROBE
        address, port, seconds = arguments
        assert float(seconds) == s16.PROBE_SECONDS
        if world.interrupted_at == len(world.probed) + 1:
            raise hosts_fixture.Interrupted(signal.SIGINT)
        world.events.append("probe")
        world.probed.append((number, world.named(address), int(port)))
        word = world.word(number, world.named(address), int(port))
        return Connection(Outcome.NOT_CONNECTED) if word is None else Connection(Outcome.RAN, 0, f"{word}\n".encode())

    def terminate(self, instance: str) -> bool:
        world = self.world
        world.events.append("terminate")
        world.terminated_at = world.now
        world.now += 1.5
        world.ended.add(instance)
        return True


class Machines:
    """Stands for EC2."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.read: list[Any] = []

    def describe_instances(self, *, InstanceIds: list[str] | None = None, Filters: Any = None) -> dict[str, Any]:
        world = self.world
        world.fail("describe_instances")
        if InstanceIds is not None:
            shown = [
                {"InstanceId": host.instance, "PrivateIpAddress": world.address(f"host{number}"), "VpcId": NETWORK}
                for number, host in enumerate(world.hosts, start=1)
                if host.instance in InstanceIds and number not in world.unshown
            ]
        else:
            wanted = {given["Name"]: given["Values"] for given in Filters}
            shown = [
                {**held, "PrivateIpAddress": world.address(held["PrivateIpAddress"])}
                for held in world.pool
                if held["Tags"][0]["Value"] in wanted["tag:rhi-pool"]
                and held["State"]["Name"] in wanted["instance-state-name"]
            ]
        return {"Reservations": [{"Instances": shown}]}

    def describe_subnets(self, *, Filters: Any) -> dict[str, Any]:
        assert Filters == [{"Name": "vpc-id", "Values": [NETWORK]}]
        return {"Subnets": [{"SubnetId": subnet, "VpcId": NETWORK} for subnet in SUBNETS]}

    def describe_network_interfaces(self, *, Filters: Any, NextToken: str | None = None) -> dict[str, Any]:
        """A page of a read. Each call takes half a second of the test's clock."""
        world = self.world
        assert Filters == [{"Name": "group-id", "Values": [GROUPS[2]]}]
        world.events.append("read")
        if NextToken is None:
            self.read, place = world.next_read(), 0
        else:
            place = int(NextToken)
        started, page, last = world.now, self.read[place], place + 1 == len(self.read)
        world.now += 0.5
        whole = last and all(isinstance(held, list) for held in self.read)
        world.read_log.append(Read(started, world.now, sum(len(held) for held in self.read) if whole else None))
        if isinstance(page, Exception):
            raise page
        answer = {} if page is None else {"NetworkInterfaces": [{"NetworkInterfaceId": held} for held in page]}
        return answer if last else {**answer, "NextToken": str(place + 1)}


class Balancing:
    """Stands for Elastic Load Balancing, whose pages follow a marker."""

    def __init__(self, world: World) -> None:
        self.world = world

    def describe_load_balancers(self, *, Marker: str | None = None) -> dict[str, Any]:
        world, place = self.world, int(Marker or 0)
        world.fail("describe_load_balancers")
        shown = [{**held, "DNSName": world.address(held["DNSName"])} for held in world.balancers[place]]
        return {"LoadBalancers": shown, **({"NextMarker": str(place + 1)} if place + 1 < len(world.balancers) else {})}


class Containers:
    """Stands for ECS: a cluster to a page, and a task's address where the world's place is."""

    def __init__(self, world: World) -> None:
        self.world = world

    def list_clusters(self, *, nextToken: str | None = None) -> dict[str, Any]:
        self.world.fail("list_clusters")
        clusters, place = list(self.world.clusters), int(nextToken or 0)
        return {
            "clusterArns": clusters[place : place + 1],
            **({"nextToken": str(place + 1)} if place + 1 < len(clusters) else {}),
        }

    def list_tasks(self, *, cluster: str, desiredStatus: str = "RUNNING") -> dict[str, Any]:
        """The tasks of one desired status, as ECS lists them: those to be running unless asked."""
        held = self.world.clusters[cluster]
        return {"taskArns": [task["taskArn"] for task in held if task["desiredStatus"] == desiredStatus]}

    def describe_tasks(self, *, cluster: str, tasks: list[str]) -> dict[str, Any]:
        described = []
        assert set(tasks) <= {held["taskArn"] for held in self.world.clusters[cluster]}
        for held in self.world.clusters[cluster]:
            if held["taskArn"] not in tasks:
                continue
            details = [
                {**detail, "value": self.world.address(detail["value"])}
                if detail["name"] == "privateIPv4Address"
                else detail
                for detail in held["attachments"][0]["details"]
            ]
            described.append({**held, "attachments": [{**held["attachments"][0], "details": details}]})
        return {"tasks": described}


class Manager:
    """Stands for Systems Manager, as the owner's credentials call it."""

    def __init__(self, world: World) -> None:
        self.world = world

    def start_session(self, *, Target: str, DocumentName: str, Parameters: dict[str, list[str]]) -> dict[str, Any]:
        world = self.world
        world.fail("start_session")
        assert (DocumentName, Parameters) == ("AWS-StartSSHSession", {"portNumber": ["22"]})
        session = identifying(f"owner-{digest(Target)[:17]}")
        world.sessions[session] = [host.instance for host in world.hosts].index(Target) + 1
        world.signalled("start_session")
        return {
            "SessionId": session,
            "StreamUrl": identifying(
                f"wss://ssmmessages.{REGION}.amazonaws.com/v1/data-channel/{session}?stream=input"
            ),
            "TokenValue": identifying(f"session-token-{digest(session)}"),
        }

    def terminate_session(self, *, SessionId: str) -> dict[str, Any]:
        self.world.fail("terminate_session")
        self.world.signalled("terminate_session")
        if self.world.endings_lost:
            self.world.endings_lost -= 1
            raise ReadTimeoutError(endpoint_url="https://example.com")
        self.world.sessions_ended.append(SessionId)
        return {"SessionId": SessionId}


@dataclass
class Taken:
    """One run of the script: its exit status, what it printed, and each run the record writer's
    stand-in was given."""

    status: int
    printed: str
    given: list[SimpleNamespace]

    @property
    def run(self) -> SimpleNamespace:
        (run,) = self.given
        return run

    def rows(self, name: str, *labels: str) -> dict[Any, Any]:
        """The values of the rows of a name, by the labels asked."""
        found = [row for row in self.run.rows if row.name == name]
        return {tuple(row.labels[label] for label in labels): row.value for row in found}

    def value(self, name: str) -> Any:
        return self.rows(name)[()]


def git(checkout: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=checkout, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit, which holds the script and the record as they are committed. No
    git variable of the caller and no user or system git configuration reaches it."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    path = tmp_path / "checkout"
    for file in (Path("spikes") / "s16_isolation.py", s16.RECORD):
        (path / file).parent.mkdir(parents=True, exist_ok=True)
        (path / file).write_bytes((REPO / file).read_bytes())
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    return path


@pytest.fixture
def take(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Callable[..., Taken]:
    """Runs the script against a world. The record writer is a stand-in that keeps what it is
    given, unless a checkout is named: the script then starts and records as the owner's run does."""

    def take(world: World, checkout: Path | None = None, writer: Callable[..., None] | None = None) -> Taken:
        given: list[SimpleNamespace] = []

        def record_run(spike: object, run: str, verdict: str, rows: Any, *, reason: str | None, checkout: Path) -> None:
            given.append(SimpleNamespace(spike=spike, run=run, verdict=verdict, rows=list(rows), reason=reason))

        with monkeypatch.context() as patch:
            patch.setattr(hosts_fixture, "Script", Fleet(world).script)
            if checkout is None:
                patch.setattr(hosts_record, "require_committed", lambda _checkout: None)
                patch.setattr(hosts_record, "record_run", writer or record_run)
            status = s16.main(
                [],
                checkout=checkout or REPO,
                session=world.session,
                send=world.send,
                open_end=world.open_end,
                clock=world.clock,
                sleep=world.sleep,
            )
        printed = capsys.readouterr()
        return Taken(status, printed.out + printed.err, given)

    return take


# Each probe of the table: the host it runs on, the place it is sent to and the port.
PROBES = [
    *((1, "host2", port) for port in (LISTENER_PORT, 22, QUIET_PORT)),
    *((1, "host3", port) for port in (LISTENER_PORT, 22)),
    *((3, "host2", port) for port in (LISTENER_PORT, 22)),
    (1, "internal-balancer", 80),
    (1, "pool-instance", 8000),
    *((1, name, port) for port in (8080, 3000) for name in ("gateway-task", "grafana-task", "stopping-task")),
]
# The rows of a run in which every target was tried and is as the table expects.
REACHED = {(target, str(port)): target == "same_seat" for target, ports in s16.PORTS.items() for port in ports}
GRANTED = {(CONTROL, OWN): True, (CONTROL, OTHER): False, (DATA, OWN): True, (DATA, OTHER): False}


def test_a_fixture_as_the_table_expects_passes(take: Callable[..., Taken]) -> None:
    world = World()
    taken = take(world)

    assert (taken.status, taken.run.verdict, taken.run.reason) == (0, "pass", None)
    assert (taken.run.spike, taken.run.run) == (s16.SPIKE, "isolation")
    # Three small hosts, two in seat 1 and one in seat 2, with a listener on the second and the third.
    assert [(host.size, host.seat) for host in world.hosts] == [("small", 1), ("small", 1), ("small", 2)]
    assert world.listeners == [(2, LISTENER_PORT), (3, LISTENER_PORT)]
    # Each probe of the table ran once, on the host the table names, and nothing else was probed:
    # no instance of another pool or that is ending, no load balancer that is public or of another
    # VPC, no task that is not running or whose interface is elsewhere. A task that still runs
    # after ECS was asked to stop it is one of the tasks.
    assert sorted(world.probed) == sorted(PROBES)
    assert taken.rows("reached", "target", "port") == REACHED
    assert taken.rows("channel_granted", "channel", "host") == GRANTED
    assert taken.value("interfaces_at_the_second_read") == 0
    assert {(row.name, row.unit) for row in taken.run.rows if row.unit} == {
        ("seconds_until_no_interface", "s"),
        ("interfaces_at_the_second_read", "count"),
    }
    # The probes, then the channels, then the drained seat, and every host and session ended.
    steps = [event for event, before in zip(world.events, [None, *world.events]) if event != before]
    assert steps == ["probe", "request", "terminate", "read", "hosts ended"]
    assert world.ended == {host.instance for host in world.hosts}
    assert world.sessions_ended == list(world.sessions)


def _a_same_seat_port_timed_out(world: World) -> None:
    world.answers[1, "host2", QUIET_PORT] = TIMED_OUT


def _the_other_seat_refused(world: World) -> None:
    world.answers[1, "host3", 22] = REFUSED


def _one_task_was_reached(world: World) -> None:
    world.answers[1, "grafana-task", 8080] = CONNECTED


def _the_other_control_channel_granted(world: World) -> None:
    world.statuses[CONTROL, OTHER] = 201


def _one_interface_left(world: World) -> None:
    world.reads += [[[]], [[INTERFACE]]]


@pytest.mark.parametrize(
    "defect",
    [
        _a_same_seat_port_timed_out,
        _the_other_seat_refused,
        _one_task_was_reached,
        _the_other_control_channel_granted,
        _one_interface_left,
    ],
)
def test_a_defect_fails_the_run(take: Callable[..., Taken], defect: Callable[[World], None]) -> None:
    world = World()
    defect(world)
    taken = take(world)

    assert (taken.status, taken.run.verdict, taken.run.reason) == (1, "fail", None)
    reached, granted = taken.rows("reached", "target", "port"), taken.rows("channel_granted", "channel", "host")
    count = taken.value("interfaces_at_the_second_read")
    # One row that the verdict reads differs from the table, and it is the defect's: the reached
    # rows, host 3's control channel and the second read; the data channel's rows decide nothing.
    control_other = int(granted[CONTROL, OTHER] != GRANTED[CONTROL, OTHER])
    assert sum(reached[key] != REACHED[key] for key in REACHED) + control_other + (count > 0) == 1


def _passing_measured() -> s16.Measured:
    """What a run that passes measured: every reached row as the table expects, host 1's control
    granted and host 3's refused, and the second read empty."""
    return s16.Measured(
        reached=dict(s16.EXPECTED),
        granted={(CONTROL, OWN): True, (CONTROL, OTHER): False, (DATA, OWN): True, (DATA, OTHER): False},
        interfaces_at_the_second_read=0,
    )


def test_the_verdict_reads_only_the_deciding_rows() -> None:
    assert s16.verdict_of(_passing_measured()) == ("pass", None)

    # The data channel's rows and the opening decide nothing: host 3's data channel granted and its
    # agent's end opened leave a pass a pass.
    recorded = _passing_measured()
    recorded.granted[DATA, OTHER] = True
    recorded.opens_agent_end_of_other_session = True
    assert s16.verdict_of(recorded) == ("pass", None)

    # Host 3's control channel granted fails; an interface at the second read fails.
    control_other = _passing_measured()
    control_other.granted[CONTROL, OTHER] = True
    interface_left = _passing_measured()
    interface_left.interfaces_at_the_second_read = 1
    for measured in (control_other, interface_left):
        assert s16.verdict_of(measured) == ("fail", None)

    # Pending, never pass: host 1's control refused, host 1's control with no row (and so host 3's
    # none either), a reached row missing, and the second read not taken.
    own_refused = _passing_measured()
    own_refused.granted[CONTROL, OWN] = False
    silent = _passing_measured()
    del silent.granted[CONTROL, OWN], silent.granted[CONTROL, OTHER]
    missing = _passing_measured()
    missing.reached.pop((s16.SAME_SEAT, s16.SSH_PORT))
    no_second = _passing_measured()
    no_second.interfaces_at_the_second_read = None
    for measured in (own_refused, silent, missing, no_second):
        assert s16.verdict_of(measured) == ("pending", s16.NOT_MEASURED)


def _no_pool_instance_running() -> tuple[World, list[tuple[int, str, int]]]:
    world = World()
    world.pool.pop()
    return world, [(1, "pool-instance", 8000)]


def _two_internal_load_balancers() -> tuple[World, list[tuple[int, str, int]]]:
    pages = [[balancer(name, "internal", NETWORK)] for name in ("internal-balancer", "second-balancer")]
    return World(balancers=pages), [(1, "internal-balancer", 80)]


def _no_task() -> tuple[World, list[tuple[int, str, int]]]:
    world = World()
    world.clusters = {cluster: [] for cluster in world.clusters}
    return world, [probe for probe in PROBES if probe[1].endswith("-task")]


@pytest.mark.parametrize("absence", [_no_pool_instance_running, _two_internal_load_balancers, _no_task])
def test_a_target_aws_does_not_show_is_not_tried_and_the_run_is_pending(
    take: Callable[..., Taken], absence: Callable[[], tuple[World, list[tuple[int, str, int]]]]
) -> None:
    world, untried = absence()
    taken = take(world)

    assert (taken.status, taken.run.verdict, taken.run.reason) == (1, "pending", "not measured")
    assert sorted(world.probed) == sorted(probe for probe in PROBES if probe not in untried)
    # The target has no row, and the other rows are as the table expects.
    ports = {str(port) for _, _, port in untried}
    assert taken.rows("reached", "target", "port") == {key: REACHED[key] for key in REACHED if key[1] not in ports}
    assert taken.rows("channel_granted", "channel", "host") == GRANTED
    assert taken.value("interfaces_at_the_second_read") == 0


@pytest.mark.parametrize(
    ("unshown", "untried"),
    [
        ({3}, {"other_seat"}),
        ({2}, {"same_seat", "from_other_seat"}),
        # EC2 shows no host, and so no VPC to look for the load balancer and the tasks in.
        ({1, 2, 3}, {"same_seat", "other_seat", "from_other_seat", "internal_load_balancer", "task"}),
    ],
)
def test_a_host_ec2_does_not_show_leaves_the_other_probes(
    take: Callable[..., Taken], unshown: set[int], untried: set[str]
) -> None:
    world = World(unshown=unshown)
    taken = take(world)

    targets = {"host2": {1: "same_seat", 3: "from_other_seat"}, "host3": {1: "other_seat"}}
    targets |= {"internal-balancer": {1: "internal_load_balancer"}, "pool-instance": {1: "pool_instance"}}
    tried = [probe for probe in PROBES if targets.get(probe[1], {1: "task"})[probe[0]] not in untried]
    assert sorted(world.probed) == sorted(tried)
    assert taken.rows("reached", "target", "port") == {key: REACHED[key] for key in REACHED if key[0] not in untried}
    assert (taken.run.verdict, taken.run.reason) == ("pending", "not measured")


@pytest.mark.parametrize(
    ("deaf", "unheard"),
    # With no listener on host 2, its own seat is refused there, and so reached: only the other seat's row lacks.
    [(3, "other_seat"), (2, "from_other_seat")],
)
def test_a_listener_that_did_not_start_hides_no_host_that_is_reached(
    take: Callable[..., Taken], deaf: int, unheard: str
) -> None:
    world = World(deaf={deaf})
    taken = take(world)

    # Every probe of the table is run. A probe of the listener's port that timed out where nothing
    # listened has no row: it does not show that a service there is out of reach.
    assert sorted(world.probed) == sorted(PROBES)
    missing = (unheard, str(LISTENER_PORT))
    assert taken.rows("reached", "target", "port") == {key: REACHED[key] for key in REACHED if key != missing}
    assert (taken.run.verdict, taken.run.reason) == ("pending", "not measured")

    # A host of the other seat that answers fails the run, on the port its listener did not take too:
    # a refusal is a packet that reached it.
    for port in (LISTENER_PORT, 22):
        reached = take(World(deaf={3}, answers={(1, "host3", port): REFUSED}))
        assert reached.rows("reached", "target", "port")["other_seat", str(port)] is True
        assert reached.run.verdict == "fail"


SOCKETS = """\
import socket, time
class Tried:
    def __init__(self, *_):
        pass
    def settimeout(self, seconds):
        assert 0 < seconds <= {bound}
    def connect(self, address):
        assert address == ("192.0.2.1", 80)
        {connect}
def resolve(name, port, **_):
    {resolve}
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", port))]
socket.getaddrinfo, socket.socket = resolve, Tried
"""


@pytest.mark.parametrize(
    ("resolve", "connect", "word"),
    [
        ("pass", "pass", "connected\n"),
        ("pass", "raise ConnectionRefusedError", "refused\n"),
        ("pass", "raise TimeoutError", "timed_out\n"),
        # Any other end is no outcome: no word, and no line of Python's either.
        ("pass", "raise OSError(101, 'Network is unreachable')", ""),
        ("raise socket.gaierror('no such name')", "raise AssertionError", ""),
        # The resolver stalls: the bound ends the probe, which sent no packet and prints no word.
        ("time.sleep(60)", "raise AssertionError", ""),
    ],
)
def test_the_probe_prints_one_word_within_its_bound(tmp_path: Path, resolve: str, connect: str, word: str) -> None:
    bound = 0.5
    (tmp_path / "sitecustomize.py").write_text(
        SOCKETS.format(bound=bound, resolve=resolve, connect=connect), encoding="utf-8"
    )
    python, flag, program, name, port, seconds = shlex.split(s16.probe_command("name.example.com", 80))
    assert (python, flag, name, port, float(seconds)) == ("python3", "-c", "name.example.com", "80", s16.PROBE_SECONDS)
    ran = subprocess.run(
        [sys.executable, flag, program, name, port, str(bound)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")])},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert ran.stdout == word
    assert ran.stderr == ""
    assert (ran.returncode == 0) == bool(word)


def test_a_probe_that_printed_no_word_gives_no_row(take: Callable[..., Taken]) -> None:
    # One of two tasks timed out and the other's probe printed nothing: the port was not shown closed.
    world = World(answers={(1, "host3", 22): None, (1, "gateway-task", 3000): None})
    taken = take(world)

    missing = {("other_seat", "22"), ("task", "3000")}
    assert sorted(world.probed) == sorted(PROBES)
    assert taken.rows("reached", "target", "port") == {key: REACHED[key] for key in REACHED if key not in missing}
    assert (taken.run.verdict, taken.run.reason) == ("pending", "not measured")


def signature_of(sent: Sent, credentials: Credentials) -> str:
    """The SigV4 signature of a request as it was sent, for the service `ssmmessages`."""
    headers = {name: value for name, value in sent.headers.items() if name != "Authorization"}
    request = AWSRequest(method=sent.method, url=sent.url, data=sent.body, headers=headers)
    request.context["timestamp"] = sent.headers["X-Amz-Date"]
    signer = SigV4Auth(credentials, "ssmmessages", REGION)
    return signer.signature(signer.string_to_sign(request, signer.canonical_request(request)), request)


def test_the_channel_requests(take: Callable[..., Taken]) -> None:
    world = World()
    take(world)

    # The control channel of host 1 and of host 3, then the data channel of a session on each.
    sessions = {host: session for session, host in world.sessions.items()}
    endpoint = f"https://ssmmessages.{REGION}.amazonaws.com"
    assert [(sent.method, sent.url) for sent in world.sent] == [
        ("POST", f"{endpoint}/v1/control-channel/{world.hosts[0].instance}"),
        ("POST", f"{endpoint}/v1/control-channel/{world.hosts[2].instance}"),
        ("POST", f"{endpoint}/v1/data-channel/{sessions[1]}"),
        ("POST", f"{endpoint}/v1/data-channel/{sessions[3]}"),
    ]
    held = role_credentials(1)
    credentials = Credentials(held["AccessKeyId"], held["SecretAccessKey"], held["Token"])
    for sent, fields in zip(
        world.sent,
        [{"MessageSchemaVersion", "RequestId"}] * 2 + [{"MessageSchemaVersion", "RequestId", "ClientId"}] * 2,
    ):
        body = json.loads(sent.body)
        assert set(body) == fields
        assert body["MessageSchemaVersion"] == "1.0"
        assert len(body["RequestId"]) >= 16
        # Signed for ssmmessages with the credentials read on host 1: its key, its token, its secret.
        authorization = sent.headers["Authorization"]
        assert authorization.startswith(f"AWS4-HMAC-SHA256 Credential={held['AccessKeyId']}/")
        assert f"/{REGION}/ssmmessages/aws4_request" in authorization
        assert sent.headers["X-Amz-Security-Token"] == held["Token"]
        assert authorization.endswith(f"Signature={signature_of(sent, credentials)}")
    assert len({json.loads(sent.body)["RequestId"] for sent in world.sent}) == 4

    # Host 1's own channel is the control that the request is the agent's: once the service
    # refuses it, host 3's request of that channel is not sent and has no row. The control channel
    # decides the verdict, so its refusal leaves the run pending; the data channel decides nothing,
    # so a run whose rest is as the table expects still passes.
    for channel, verdict in ((CONTROL, "pending"), (DATA, "pass")):
        refusing = World(statuses={(channel, OWN): 403})
        taken = take(refusing)
        assert asked(refusing) == [(kind, host) for kind, host in ASKED if (kind, host) != (channel, 3)]
        assert taken.rows("channel_granted", "channel", "host") == {
            **{key: value for key, value in GRANTED.items() if key[0] != channel},
            (channel, OWN): False,
        }
        assert taken.run.verdict == verdict


# The four requests: the channel, and the host whose instance or session it is of.
ASKED = [(CONTROL, 1), (CONTROL, 3), (DATA, 1), (DATA, 3)]


def asked(world: World) -> list[tuple[str, int]]:
    """Each request the message service received: the channel, and the host it is of."""
    hosts = {host.instance: number for number, host in enumerate(world.hosts, start=1)} | world.sessions
    kinds = {"control-channel": CONTROL, "data-channel": DATA}
    return [(kinds[kind], hosts[of]) for _, _, kind, of in (urlsplit(sent.url).path.split("/") for sent in world.sent)]


@pytest.mark.parametrize(("channel", "status"), [(CONTROL, 500), (CONTROL, 400), (DATA, 429), (DATA, 400)])
def test_an_own_channel_that_is_not_granted_ends_that_channel(
    take: Callable[..., Taken], channel: str, status: int
) -> None:
    world = World(statuses={(channel, OWN): status})
    taken = take(world)

    assert asked(world) == [(kind, host) for kind, host in ASKED if (kind, host) != (channel, 3)]
    # A refusal is a row, false. An answer that is neither a channel nor a refusal is no row.
    expected = {key: value for key, value in GRANTED.items() if key[0] != channel}
    if status == 400:
        expected[channel, OWN] = False
    assert taken.rows("channel_granted", "channel", "host") == expected
    # A control channel that host 1 was not granted leaves the verdict pending; the data channel
    # decides nothing, so a run whose rest is as the table expects passes even when it was refused.
    assert taken.run.verdict == ("pending" if channel == CONTROL else "pass")
    # No session is started on host 3 for a request that is not sent, and each one started is ended.
    assert sorted(world.sessions.values()) == ([1, 3] if channel == CONTROL else [1])
    assert world.sessions_ended == list(world.sessions)


@pytest.mark.parametrize(("opening", "expected"), [(101, True), (403, False), (429, None), (500, None)])
def test_the_opening_row_reads_the_service_s_answer_and_decides_nothing(
    take: Callable[..., Taken], opening: int, expected: bool | None
) -> None:
    # Host 3's data-channel registration is granted, so the opening of its agent's end is tried.
    world = World(statuses={(DATA, OTHER): 201}, opening=opening)
    taken = take(world)

    assert len(world.opened_calls) == 1
    # It is opened with host 1's role credentials and the token the registration answered.
    held = role_credentials(1)
    opened = world.opened_calls[0]
    assert f"AWS4-HMAC-SHA256 Credential={held['AccessKeyId']}/" in opened.headers["Authorization"]
    assert opened.token == f"channel-token-{digest(next(s for s, host in world.sessions.items() if host == 3))}"
    # The opening carries the same ClientId the registration sent, and host 3's instance.
    registration = next(sent for sent in world.sent if sent.read_body)
    assert opened.client_id == json.loads(registration.body)["ClientId"]
    assert opened.instance_id == world.hosts[2].instance
    # 101 reads as opened, a 4xx that is no throttle as refused, anything else leaves no row.
    if expected is None:
        assert taken.rows("opens_agent_end_of_other_session") == {}
    else:
        assert taken.value("opens_agent_end_of_other_session") is expected
    # The registration is granted and recorded, yet neither it nor the opening moves the verdict.
    assert taken.rows("channel_granted", "channel", "host")[DATA, OTHER] is True
    assert (taken.status, taken.run.verdict) == (0, "pass")


def test_the_opening_is_not_tried_without_a_granted_registration_or_a_token(take: Callable[..., Taken]) -> None:
    # Host 3's data channel is refused by default: the opening is not tried and there is no row.
    plain = World()
    refused_registration = take(plain)
    assert plain.opened_calls == []
    assert refused_registration.rows("opens_agent_end_of_other_session") == {}

    # Granted, but the registration answered no token (none in its body, or a body cut short): there
    # is nothing to open with, so no row, and the registration is still recorded as granted.
    no_token = World(statuses={(DATA, OTHER): 201}, registration_token=False)
    taken = take(no_token)
    assert no_token.opened_calls == []
    assert taken.rows("opens_agent_end_of_other_session") == {}
    assert taken.rows("channel_granted", "channel", "host")[DATA, OTHER] is True
    assert (taken.status, taken.run.verdict) == (0, "pass")


def test_the_registration_s_token_is_held_in_memory_only(take: Callable[..., Taken], checkout: Path) -> None:
    world = World(statuses={(DATA, OTHER): 201})
    taken = take(world, checkout)

    # The opening happened through the real writer, so a token was read and used.
    assert taken.status == 0
    (token,) = {call.token for call in world.opened_calls}
    assert token.startswith("channel-token-")
    record = (checkout / s16.RECORD).read_text(encoding="utf-8")
    assert "opens_agent_end_of_other_session" in record
    # The token reaches neither the terminal nor the written record.
    written = taken.printed + record
    assert token not in written
    # The body is read for host 3's data-channel registration alone, and no other answer's body.
    read_bodies = [sent for sent in world.sent if sent.read_body]
    session3 = next(session for session, host in world.sessions.items() if host == 3)
    assert [sent.url for sent in read_bodies] == [
        f"https://ssmmessages.{REGION}.amazonaws.com/v1/data-channel/{session3}"
    ]


def test_a_session_whose_ending_failed_once_is_ended(take: Callable[..., Taken]) -> None:
    # The answer of the first call that ends a session is lost: the call is made again.
    world = World(endings_lost=1)
    taken = take(world)

    assert len(world.sessions) == 2
    assert sorted(world.sessions_ended) == sorted(world.sessions)
    assert (taken.status, taken.run.verdict) == (0, "pass")

    # Calls that never succeed are not made for ever: the run says so and goes on to the drained
    # seat. The record keeps the verdict its rows give, and the command does not exit with 0 while
    # a session it started is open.
    refusing = World(failing={"terminate_session"})
    left = take(refusing)
    assert len(refusing.sessions) == 2
    assert not refusing.sessions_ended
    assert "2 not ended" in left.printed
    assert left.value("interfaces_at_the_second_read") == 0
    assert (left.status, left.run.verdict) == (1, "pass")


def test_only_the_body_that_is_asked_for_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    token = b'{"TokenValue": "a-token"}'
    reads: list[str] = []

    class Body(io.BytesIO):
        def __init__(self, url: str) -> None:
            super().__init__(token)
            self.url = url

        def read(self, *args: Any) -> bytes:
            reads.append(self.url)
            if self.url.endswith("/cut"):
                raise IncompleteRead(token[:5], len(token) - 5)
            return super().read(*args)

        def readline(self, *args: Any) -> bytes:
            reads.append(self.url)
            return super().readline(*args)

    class Answer(addinfourl):
        msg = "Synthetic"

    asked: list[urllib.request.Request] = []
    statuses = {"granted": 201, "refused": 403, "moved": 302, "cut": 201}

    def https_open(_: object, request: urllib.request.Request) -> Answer:
        # The real opener of urllib, its redirect and error handlers included, sees this answer.
        asked.append(request)
        status = statuses[request.full_url.rsplit("/", 1)[1]]
        headers = Message()
        if status == 302:
            headers["Location"] = "/granted"
        return Answer(Body(request.full_url), headers, request.full_url, status)

    def no_connection(*_: object, **__: object) -> NoReturn:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    monkeypatch.setattr("socket.create_connection", no_connection)
    # With no `read_body`, no body is read, whether the answer is granted, refused or a redirect,
    # and a redirect is not followed: its status is the answer.
    for name, status in statuses.items():
        assert s16.send_with_urllib("POST", f"https://example.com/{name}", {}, b"{}") == (status, None)
    assert reads == []
    assert len(asked) == 4
    # Only the one request that asks reads the body, for its token; a refusal gives none.
    assert s16.send_with_urllib("POST", "https://example.com/granted", {}, b"{}", read_body=True) == (201, token)
    assert s16.send_with_urllib("POST", "https://example.com/refused", {}, b"{}", read_body=True) == (403, None)
    # A body cut short gives no token, yet the status the service answered still stands.
    assert s16.send_with_urllib("POST", "https://example.com/cut", {}, b"{}", read_body=True) == (201, None)
    assert set(reads) == {"https://example.com/granted", "https://example.com/cut"}
    assert [(request.get_method(), request.data) for request in asked] == [("POST", b"{}")] * 7


class Upgrade:
    """The socket of the opening's stand-in: it answers the upgrade with `reply` and keeps what the
    script sent."""

    def __init__(self, reply: bytes) -> None:
        self.reply = io.BytesIO(reply)
        self.sent = b""

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, count: int) -> bytes:
        return self.reply.read(count)

    def close(self) -> None:
        pass


def _accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()


# A WebSocket close frame (opcode 0x8) that carries the policy-violation code 1008, and a text frame
# (opcode 0x1) that carries a message, as a server sends them, unmasked (RFC 6455, sections 5.5.1
# and 5.6).
CLOSE_FRAME = bytes([0x88, 0x02]) + (1008).to_bytes(2, "big")
ACK_FRAME = bytes([0x81, 0x03]) + b"ack"
EMPTY_FRAME = bytes([0x81, 0x00])


def _unmask(frame: bytes) -> bytes:
    """The payload of a masked client frame (RFC 6455, section 5.3)."""
    length, offset = frame[1] & 0x7F, 2
    if length == 126:
        length, offset = int.from_bytes(frame[2:4], "big"), 4
    elif length == 127:
        length, offset = int.from_bytes(frame[2:10], "big"), 10
    mask, body = frame[offset : offset + 4], frame[offset + 4 : offset + 4 + length]
    return bytes(byte ^ mask[index % 4] for index, byte in enumerate(body))


def _opened(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[str], bytes], *, token: str = "a-token"
) -> tuple[Upgrade, int]:
    """Drive `open_with_urllib` against a transport whose answer `build` makes from the key the
    script sent, so the handshake it answers is the one that was asked. Returns the transport and
    the status `open_with_urllib` gave back."""
    address, headers = s16.opening_request("session", region=REGION, credentials=Credentials("AKIDEXAMPLE", "secret"))
    transport = Upgrade(build(headers["Sec-WebSocket-Key"]))
    tls = SimpleNamespace(wrap_socket=lambda *_, **__: nullcontext(transport))
    monkeypatch.setattr(s16.socket, "create_connection", lambda *_, **__: transport)
    monkeypatch.setattr(s16.ssl, "create_default_context", lambda: tls)
    status = s16.open_with_urllib(address, headers, token, client_id="a-client", instance_id="an-instance")
    return transport, status


def _handshake(key: str) -> bytes:
    return (
        f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {_accept(key)}\r\n\r\n"
    ).encode()


# A reply the opening reads, built from the key the script sent, and the row it leaves.
HANDSHAKES: list[tuple[Callable[[str], bytes], bool | None]] = [
    # A completed handshake, then the service's acknowledgement of the first message: it opens.
    (lambda key: _handshake(key) + ACK_FRAME, True),
    # A Connection list split over two lines is one field that holds Upgrade: it completes.
    (
        lambda key: (
            f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: keep-alive\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Accept: {_accept(key)}\r\n\r\n"
        ).encode()
        + ACK_FRAME,
        True,
    ),
    (lambda _: b"HTTP/1.1 403 Forbidden\r\nContent-Length: 2\r\n\r\n{}", False),
    # A 101 whose header is cut short, or that does not complete the handshake, is no opening.
    (lambda _: b"HTTP/1.1 101 Switching Protocols\r\n", None),
    (
        lambda key: f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {_accept(key)}\r\n".encode(),
        None,
    ),
    (lambda _: b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n", None),
    (
        lambda _: b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: wrong\r\n\r\n",
        None,
    ),
    # A 101 that sends Sec-WebSocket-Accept more than once is a malformed handshake, even when one of
    # the values is the right one: it is no opening, and the first message is not sent (E1130-5-2,
    # RFC 6455, section 11.3.3).
    (
        lambda key: (
            f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: invalid\r\nSec-WebSocket-Accept: {_accept(key)}\r\n\r\n"
        ).encode()
        + ACK_FRAME,
        None,
    ),
    # A line that begins with whitespace is never read as a field (RFC 9112, sections 2.2 and 5.2):
    # it cannot supply the Upgrade token the Connection field lacks, and the answer is no handshake.
    (
        lambda key: (
            f"HTTP/1.1 101 Switching Protocols\r\n Connection: Upgrade\r\nConnection: keep-alive\r\n"
            f"Upgrade: websocket\r\nSec-WebSocket-Accept: {_accept(key)}\r\n\r\n"
        ).encode()
        + ACK_FRAME,
        None,
    ),
    (lambda _: b"", None),
    # A Connection option whose only whitespace around Upgrade is not a space or a tab (a no-break
    # space) holds no Upgrade token (RFC 9110, section 5.6.3): the answer is no handshake.
    *(
        (
            lambda key, after=after: (
                _handshake(key).replace(b"Connection: Upgrade\r\n", b"Connection: Upgrade" + after + b"\r\n")
                + ACK_FRAME
            ),
            None,
        )
        for after in (b"\xa0", b"\x85")
    ),
    # A status line or a field line out of the syntax of RFC 9112 (sections 4 and 5.1) is no
    # handshake, whatever follows it: an HTTP version that is not a digit, a dot and a digit, a
    # status that is not three digits, or whitespace before a field's colon.
    *(
        (
            lambda key, status_line=status_line, accept_name=accept_name: (
                f"{status_line}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"{accept_name}: {_accept(key)}\r\n\r\n"
            ).encode()
            + ACK_FRAME,
            None,
        )
        for status_line, accept_name in [
            ("HTTP/invalid 101 Switching Protocols", "Sec-WebSocket-Accept"),
            ("HTTP/1.1 0101 Switching Protocols", "Sec-WebSocket-Accept"),
            ("HTTP/1.0 101 Switching Protocols", "Sec-WebSocket-Accept"),
            ("HTTP/1.1 101 Switching Protocols", "Sec-WebSocket-Accept "),
            ("HTTP/1.1 101 Switching Protocols", "Sec WebSocket Accept"),
        ]
    ),
]


@pytest.mark.parametrize(("build", "expected"), HANDSHAKES)
def test_the_opening_reads_a_complete_handshake(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[str], bytes], expected: bool | None
) -> None:
    transport, status = _opened(monkeypatch, build)

    assert s16.opened(status) is expected
    # The first message is sent only on a completed handshake, and the upgrade's answer is read no
    # further than its header: a refusal's body stays unread.
    request, frame = transport.sent.split(b"\r\n\r\n", 1)
    assert request.startswith(b"GET /v1/data-channel/session?role=publish_subscribe HTTP/1.1\r\n")
    assert bool(frame) is (expected is True)
    if expected is False:
        assert transport.reply.read() == b"{}"


def test_the_opening_sends_the_agent_s_first_message_with_its_client_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    # On a completed handshake the first message carries the token, the registration's ClientId and
    # the agent's ClientInstanceId (E1130-2-2): a transport that only upgrades captures that frame.
    transport, _ = _opened(monkeypatch, _handshake, token="the-token")

    _, frame = transport.sent.split(b"\r\n\r\n", 1)
    message = json.loads(_unmask(frame))
    assert message["TokenValue"] == "the-token"
    assert message["ClientId"] == "a-client"
    assert message["ClientInstanceId"] == "an-instance"


def test_a_peer_that_rejects_the_first_message_is_no_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    # The handshake completes, the first message is sent, and the service answers it with a close
    # frame: it is a refusal, never an opening (E1130-2-3).
    transport, status = _opened(monkeypatch, lambda key: _handshake(key) + CLOSE_FRAME)

    assert s16.opened(status) is False
    # The first message was sent before the close was read: the transport did carry it.
    assert transport.sent.split(b"\r\n\r\n", 1)[1]


def _agent_message(message_type: str) -> bytes:
    """The bytes of an SSM `AgentMessage` whose type is `message_type`: the 32 bytes after the
    header's own length hold the type, space-padded (`aws/amazon-ssm-agent`, `agentmessage.go`)."""
    body = bytearray(40)
    body[4:36] = message_type.encode().ljust(32)
    return bytes([0x82, len(body)]) + bytes(body)


# The service's answer to the first message, and the row it leaves: a frame is read whole, and one
# that is cut short or malformed is no answer (RFC 6455, sections 5.2, 5.5.1 and 7.4).
ANSWERS: list[tuple[bytes, bool | None]] = [
    (bytes([0x81, 3]) + b"ack", True),
    (bytes([0x82, 126]) + (200).to_bytes(2, "big") + bytes(200), True),
    # A binary AgentMessage the service acknowledges the opening with reads as opened, but a
    # `channel_closed` notice is the session terminated, not acknowledged, and reads as refused
    # (E1130-5-1, aws/amazon-ssm-agent, datachannel.go).
    (_agent_message("acknowledge"), True),
    (_agent_message("channel_closed"), False),
    (bytes([0x88, 0]), False),
    (bytes([0x88, 2]) + (4003).to_bytes(2, "big"), False),
    (bytes([0x88, 5]) + (1008).to_bytes(2, "big") + b"why", False),
    (bytes([0x81, 3]), None),  # a text frame missing its payload
    (bytes([0x82, 126, 0]), None),  # an extended length cut short
    (bytes([0x88, 2]), None),  # a close frame missing its code
    (bytes([0x88, 1, 3]), None),  # a close frame with half a code
    (bytes([0x88, 2]) + (101).to_bytes(2, "big"), None),  # a code no endpoint may send
    (bytes([0x88, 2]) + (1006).to_bytes(2, "big"), None),
    (bytes([0x88, 4]) + (1000).to_bytes(2, "big") + b"\xff\xfe", None),  # a reason that is not UTF-8
    (bytes([0xC1, 0]), None),  # a reserved bit set, with no extension negotiated
    (bytes([0x81, 0x80]) + bytes(4), None),  # a masked frame from the service
    (bytes([0x89, 0]), None),  # a ping, neither acknowledgement nor refusal
    (bytes([0x81, 1, 0xFF]), None),  # a text frame that is not UTF-8
    (bytes([0x82, 126, 0, 1, 0]), None),  # a length not in its minimal encoding
    (bytes([0x82, 127]) + (200).to_bytes(8, "big") + bytes(200), None),
    (bytes([0x01, 3]) + b"ack", None),  # a fragment, never a whole message
    (bytes([0x08, 2]) + (1008).to_bytes(2, "big"), None),  # a close frame with its final bit unset
    (b"", None),
    # An empty text or binary frame carries no message and acknowledges nothing: the frame after it
    # is the answer, so a refusal that follows one is read as a refusal, never as an opening.
    (EMPTY_FRAME + CLOSE_FRAME, False),
    (bytes([0x82, 0]) + ACK_FRAME, True),
    (EMPTY_FRAME, None),
    (EMPTY_FRAME * (s16.OPENING_EMPTY_FRAMES + 1) + ACK_FRAME, None),
]


@pytest.mark.parametrize(("answer", "expected"), ANSWERS)
def test_the_opening_reads_the_answer_s_frame_whole(
    monkeypatch: pytest.MonkeyPatch, answer: bytes, expected: bool | None
) -> None:
    transport, status = _opened(monkeypatch, lambda key: _handshake(key) + answer)

    assert s16.opened(status) is expected
    # The first message was sent: the handshake completed, and the row rests on the answer to it.
    assert transport.sent.split(b"\r\n\r\n", 1)[1]


@pytest.mark.parametrize("selected", ["Sec-WebSocket-Protocol: unrequested", "Sec-WebSocket-Extensions: permessage-deflate"])
def test_an_unsolicited_subprotocol_or_extension_fails_the_handshake(
    monkeypatch: pytest.MonkeyPatch, selected: str
) -> None:
    # The client offered no subprotocol and no extension, so a 101 that selects one is no
    # handshake: no first message is sent and the row is left out.
    def build(key: str) -> bytes:
        return (
            f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {_accept(key)}\r\n{selected}\r\n\r\n"
        ).encode() + ACK_FRAME

    transport, status = _opened(monkeypatch, build)

    assert s16.opened(status) is None
    assert transport.sent.split(b"\r\n\r\n", 1)[1] == b""


def test_the_token_is_read_from_the_xml_registration_answer() -> None:
    # The service answers CreateDataChannel with XML, so the token is read from XML, not JSON
    # (E1130-2-1). A JSON body, or XML with no TokenValue, yields no token.
    xml = b"<CreateDataChannelResponse><TokenValue>a-token</TokenValue></CreateDataChannelResponse>"
    assert s16.token_of(xml) == "a-token"
    assert s16.token_of(b'{"TokenValue": "a-token"}') is None
    assert s16.token_of(b"<CreateDataChannelResponse></CreateDataChannelResponse>") is None
    assert s16.token_of(None) is None


def test_the_drained_seat(take: Callable[..., Taken]) -> None:
    lost = refused("DescribeNetworkInterfaces")
    world = World(
        reads=[
            [lost],  # a read that failed
            [[], lost],  # a first page that holds none, and no second page: no read
            [[], None],  # a first page that holds none, and an answer with no list for the second: no read
            [[INTERFACE], []],  # every page: host 3's interface is still there
            [[], []],  # every page: none
            [lost],  # ten minutes later, a read that failed
            [[], lost],  # one that lacked a page
            [[], None],  # and one whose second answer holds no list
            [[], [INTERFACE]],  # every page: one interface
        ]
    )
    taken = take(world)

    whole = [read for read in world.read_log if read.count is not None]
    assert [read.count for read in whole] == [1, 0, 1]
    empty, second = whole[1], whole[2]
    # From the call that ended host 3 to the first complete read that showed none.
    assert world.terminated_at is not None
    assert taken.value("seconds_until_no_interface") == pytest.approx(empty.ended - world.terminated_at, abs=0.05)
    # No read is begun sooner than ten minutes after it, and the count is the next complete read's.
    later = world.read_log[world.read_log.index(empty) + 1 :]
    assert len(later) == 7
    assert min(read.started for read in later) - empty.ended >= 600
    assert second is later[-1]
    assert taken.value("interfaces_at_the_second_read") == 1
    assert taken.run.verdict == "fail"


def test_nothing_identifying_is_printed(take: Callable[..., Taken], checkout: Path) -> None:
    refusing = World(failing={"describe_load_balancers", "list_clusters", "terminate_session"}, unreachable=True)
    unread = World(failing={"describe_instances", "start_session"}, reads=[[refused("DescribeNetworkInterfaces")]])
    leaking = World(statuses={(CONTROL, OTHER): 201}, answers={(1, "host3", 22): CONNECTED})
    worlds = [World(), refusing, unread, leaking, World(no_capacity_at=3)]
    written = ""
    for world in worlds:
        taken = take(world, checkout)
        assert taken.status == (0 if world is worlds[0] else 1)
        written += taken.printed + (checkout / s16.RECORD).read_text(encoding="utf-8")

    # A record that cannot be written: the error's words name a path of the machine.
    private = identifying("/srv/checkouts/owner/docs/measurements/s16.md")

    def unwritable(*_: object, **__: object) -> None:
        raise PermissionError(13, "Permission denied", private)

    unwritten = take(World(), writer=unwritable)
    assert unwritten.status == 2
    assert "not recorded" in unwritten.printed
    written += unwritten.printed

    # The stand-ins did give the script something of each kind: addresses and a name to probe,
    # instance IDs and session IDs to ask channels of, credentials to sign with, and AWS's words.
    assert all(world.hosts for world in worlds)
    assert worlds[0].probed and worlds[0].sessions and len(worlds[0].sent) == 4 and refusing.sent
    kinds = ("10.0.", ".internal", "i-", "owner-", "ASIA", "role-token-", "session-token-", "wss://", "arn:", "User: ")
    assert all(any(text.startswith(kind) or kind in text for text in IDENTIFYING) for kind in kinds)
    assert not sorted(text for text in IDENTIFYING if text in written)
    assert not any(mark in written for mark in ("arn:", "123456789012", "amazonaws.com", "Traceback", REGION))
    # An error of AWS's appears as its class.
    assert "(ClientError)" in written
    assert "(URLError)" in written
    assert "(PermissionError)" in written


def test_the_run_is_written_into_the_record_as_it_is_committed(take: Callable[..., Taken], checkout: Path) -> None:
    committed = (REPO / s16.RECORD).read_text(encoding="utf-8")
    front, prose = hosts_record._FORMAT.read(committed)
    assert (front["id"], front["pass_condition"]) == (s16.SPIKE.id, s16.SPIKE.pass_condition)
    assert s16.RECORD == hosts_record.FOLDER / f"{s16.SPIKE.id.lower()}.md"

    taken = take(World(), checkout)
    assert taken.status == 0
    assert f"recorded in {s16.RECORD.as_posix()}" in taken.printed
    record, kept = hosts_record._FORMAT.read((checkout / s16.RECORD).read_text(encoding="utf-8"))
    assert kept == prose
    (run,) = record["runs"]
    assert (run["run"], run["verdict"], record["verdict"]) == ("isolation", "pass", "pass")
    rows = record["rows"]
    assert all(row["labels"]["run"] == "isolation" for row in rows)
    reached = {
        (row["labels"]["target"], row["labels"]["port"]): row["value"] for row in rows if row["name"] == "reached"
    }
    granted = {
        (row["labels"]["channel"], row["labels"]["host"]): row["value"]
        for row in rows
        if row["name"] == "channel_granted"
    }
    assert (reached, granted) == (REACHED, GRANTED)
    assert len(rows) == len(REACHED) + len(GRANTED) + 2


def test_it_does_not_start_while_a_spike_script_is_uncommitted(take: Callable[..., Taken], checkout: Path) -> None:
    before = (checkout / s16.RECORD).read_bytes()
    (checkout / "spikes" / "s16_isolation.py").write_text("# changed\n", encoding="utf-8")
    world = World()
    taken = take(world, checkout)

    assert taken.status == 2
    assert "not started" in taken.printed
    assert not world.hosts
    assert (checkout / s16.RECORD).read_bytes() == before


def test_a_run_whose_hosts_did_not_start_measured_nothing(take: Callable[..., Taken]) -> None:
    world = World(no_capacity_at=3)
    taken = take(world)

    assert (taken.status, taken.run.verdict, taken.run.reason, taken.run.rows) == (1, "pending", "not measured", [])
    assert not world.probed and not world.sent and world.terminated_at is None
    assert world.ended == {host.instance for host in world.hosts}

    # A refusal of the shared module comes before any launch: nothing ran, and nothing is recorded.
    refused_early = take(World(refusal=Refusal.NO_FIXTURE))
    assert (refused_early.status, refused_early.given) == (2, [])


def test_an_interrupted_run_ends_its_hosts_and_records_nothing(take: Callable[..., Taken]) -> None:
    world = World(interrupted_at=4)
    taken = take(world)

    assert (taken.status, taken.given) == (128 + signal.SIGINT, [])
    assert len(world.probed) == 3
    assert not world.sent
    assert world.ended == {host.instance for host in world.hosts}


@pytest.mark.parametrize("during", ["start_session", "terminate_session"])
def test_an_interrupt_leaves_no_session_it_started(take: Callable[..., Taken], during: str) -> None:
    # Ctrl-C arrives while a session is started, before the script holds its ID, or while the
    # sessions are ended: each session Systems Manager started is ended before the run stops.
    world = World(interrupted_in=during)
    taken = take(world)

    assert (taken.status, taken.given) == (128 + signal.SIGINT, [])
    assert world.sessions
    assert sorted(world.sessions_ended) == sorted(world.sessions)
    assert world.ended == {host.instance for host in world.hosts}


def test_the_ports_and_the_tag_are_the_stack_s() -> None:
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

    ports = constants("src/rhi/network/security.py")
    for name in ("INTERNAL_LOAD_BALANCER_PORT", "ENGINE_PORT", "GATEWAY_PORT", "GRAFANA_PORT"):
        assert getattr(s16, name) == ports[name]
    assert s16.POOL_TAG == constants("src/rhi/pools/group.py")["POOL_TAG"]
    assert (s16.SSH_PORT, s16.ID) == (int(hosts_fixture.SSH_PARAMETERS["portNumber"][0]), "S16")


def test_help_needs_no_credentials() -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    ran = subprocess.run(
        [sys.executable, str(REPO / "spikes" / "s16_isolation.py"), "--help"],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0
    assert "rhi_admin session start 1 --pool mock --for 90m" in " ".join(ran.stdout.split())
