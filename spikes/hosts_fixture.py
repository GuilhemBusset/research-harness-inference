"""What the spikes run by hand share: the fixture found, a host launched by hand, and every host
ended (agent hosts design, sections 5.1, 5.4, 10 and 12).

Spikes S12 to S16 try on the fixture of phase H0 what the three functions of phase H1 will do. They
run on the owner's machine, from a checkout, with the owner's own credentials taken from the
environment by the AWS SDK's default chain, the region included. No job runs them and no role of
the stage or of the pipeline holds what they do. This module is the part they share. The folder is
on the import path, so a script imports it as `hosts_fixture`:

    with hosts_fixture.Script("S12") as script:
        host = script.launch("small")
        script.wait_running(host)

**The machine.** Two programs that nothing here installs (`setup/README.md`): AWS's Session Manager
plugin, `session-manager-plugin`, at `MINIMUM_PLUGIN` or later, and an OpenSSH client, `ssh` and
`ssh-keygen`. A script refuses to start without them, so that a spike fails before its first launch
rather than after it.

**The fixture.** A script cannot refer to a resource of the stage, so it finds each by what the
stage fixed: the launch template by its name, `LAUNCH_TEMPLATE_NAME`; the seats, the security
groups that carry the tag `SEAT_TAG`, whose value is the seat's number, and the fixture has `SEATS`
of them, numbered from 1; the enrolment document by its name, `DOCUMENT_NAME`; the private subnets,
the subnets of the seats' VPC whose tag `SUBNET_GROUP_TAG` is `PRIVATE`, in the order of their
zones, and the VPC has one in each zone that holds a subnet of it, `ZONES` at least. The modules
that hold those names import the CDK, which a spike does not need:
`tests/unit/spikes/test_hosts_fixture.py` holds the copies here equal to them. A parked stage has
no launch template and no document.

**The refusals.** Before any launch a script refuses with one sentence of `Refusal`: no credentials
or no region; a part of the fixture missing; the plugin missing or too old; `ssh` or `ssh-keygen`
missing; a fixture that cannot be read; a host of an earlier run that cannot be ended; an MFA code
that the terminal cannot hide.

**The launch** (section 5.1, step 3) is `Script.launch`: one `RunInstances` call per attempt, with
the launch template at its latest version, the size's instance type (`SIZES`), the tags `HOST_TAG`,
with the launch ID, and `SEAT_TAG`, with the seat's number, a client token made of the launch ID and
the attempt's ordinal, one instance, and nothing else. The template holds one network interface
that names no subnet and no group, so the call gives both in its own network interface of device
index 0, which asks for no public address. A launch ID is `spike-`, the spike's id in lower case, a
hyphen and 32 random hexadecimal digits: the prefix is how a script finds what it launched.

What EC2 answers decides the rest (section 5.4). No capacity of the type in the zone
(`NO_CAPACITY`): the next private subnet, with the next ordinal and so a new token. Every subnet
refused, or the account's quota reached (`QUOTA`): the launch ends with the cause
`capacity_unavailable`. Anything else the call raises ends it with `launch_failed`, an answer the
SDK cannot read included, and no other zone is tried: a call whose result is unknown may have
started an instance. So does a request EC2 calls unsupported: that answer does not say the zone
lacks capacity. An attempt is one request: the SDK would send a call again by itself after an error
of the service, which is how EC2 answers that a zone has no capacity, and would ask the same zone
again. `one_request` turns that off for this call alone.

**The wait** is `Script.wait_running`, apart from the launch so that a spike can act between the
two. It reads the instance's state every second until EC2 reports it running, then checks that EC2
reports it in the subnet asked, in the seat's security group alone and with no public address.
Otherwise it terminates the instance and ends the launch with the cause `placement_wrong`. An
instance that ends, or is not running after `RUNNING_TIMEOUT` seconds, is terminated as
`launch_failed`.

**Ending.** Every instance a script launched is terminated when its `with` block ends: after
success, after an error, and on SIGINT, SIGTERM and SIGHUP, which raise `Interrupted` in the block.
Once the ending has begun, a further signal does not stop it. EC2 may not show at once what it
started, to a read or to a termination, so the ending is patient for `LAUNCH_GRACE` seconds, the
design's launch grace: a termination EC2 answers with `NOT_SHOWN` is tried again every second for
that long. A launch whose call never answered (a timeout, an error of the service, a signal during
the call) may have started an instance the script holds no ID of: the ending looks for an instance
that carries that launch ID, every second until `LAUNCH_GRACE` seconds after the call ended,
however long the call took, and terminates it. A script killed with SIGKILL ends nothing, so before
its first launch a script terminates every instance that is not terminated and whose tag `HOST_TAG`
begins with its own prefix: what an earlier run left. One run of a script at a time. Behind both, a
host powers itself off eight hours and five minutes after its launch, and the launch template makes
that a termination.

**What is printed** (section 10). Each step as a line of its name, its outcome and its seconds, and
the sentences of this module: never an instance ID, an address, a launch ID, the region or a line of
AWS's. An error of the SDK is printed as its class name, on the line of the step it failed: the
SDK's errors have no one base class, so whatever a call of the SDK raises is one (`CALL_ERRORS`).
The SDK also writes what it sends, signed with the session's credentials, what it receives and the
errors it meets, with their text, to Python's logging, on loggers of its own that a handler can be
set on at any depth, and Python prints a warning with the path of the file that gave it. So inside
the `with` block logging and warnings are off, the whole process's and whatever their
configuration, as `spikes/s15_image_build.py` has them while it reads: a script says what it has to
with `print`. The exceptions raised here carry a refusal or a cause, and no text of AWS's either.
The command takes no argument, and one it is given is refused with a sentence that does not repeat
it.

**An MFA code.** The owner's profile may assume a role that asks for one. The SDK's chain would ask
for it itself, at the first call it signs, with a prompt that names the device, an ARN with the
account in it, and would read the code with the terminal's echo on when it cannot turn the echo
off. So the session a script makes asks with `ask_code` instead: the fixed prompt `MFA_PROMPT`, on
the terminal, once its echo is off. Without a terminal whose echo it has turned off, nothing is
asked and the script refuses. What is typed goes to the SDK and nowhere else.

**Run alone**, it is the owner's first check that the fixture and the machine are ready:

    uv run --locked python spikes/hosts_fixture.py

It launches one small host, waits until it runs and terminates it, and exits 0 only if every step
passed. Only that run shows that the fixture answers as the tests' stand-ins do, the form of the
network interface on the deployed template included. Afterwards no host is pending or running:

    aws ec2 describe-instances --filters Name=tag-key,Values=rhi-host \\
        Name=instance-state-name,Values=pending,running --query 'Reservations[].Instances[].InstanceId'

The same holds after Ctrl-C while the host starts. After a run killed with SIGKILL while its host
runs, that command names the host left: a listing of what runs does not show that the next run ends
it before it launches. The next run prints `earlier hosts: 1 ended` before its own `launch` line,
and EC2 then holds the order, for the host left and the next run's own:

    aws ec2 describe-instances --filters 'Name=tag:rhi-host,Values=spike-fixture-*' \\
        --query 'Reservations[].Instances[].[InstanceId,State.Name,LaunchTime,StateTransitionReason]'

The host left is shutting down or terminated, and the time in its transition reason is no later
than the launch time of the other.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import termios
import time
import warnings
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NoReturn, Self

import boto3
import botocore.session
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from types import TracebackType

NAME = "hosts_fixture"

# The fixture's fixed names (`rhi.hosts.launch_template`, `rhi.hosts.enrolment`) and tags
# (`rhi.hosts.seats`, `rhi.network.vpc`). Those modules import the CDK, which a spike does not
# need: tests/unit/spikes/test_hosts_fixture.py holds the two names equal to theirs.
LAUNCH_TEMPLATE_NAME = "rhi-host"
DOCUMENT_NAME = "rhi-host-enrol"
SEAT_TAG = "rhi-seat"
SUBNET_GROUP_TAG = "aws-cdk:subnet-name"
PRIVATE = "Private"
# The seats of the fixture, numbered from 1 (`rhi.hosts.stack`).
SEATS = 2
# The fewest zones the fixture's VPC spans, with one private subnet in each (`rhi.network.vpc`).
ZONES = 3
# The tag a launcher gives a host: its launch ID.
HOST_TAG = "rhi-host"
# The template's version a launch names: what the last deployment wrote.
LATEST = "$Latest"

# The sizes and their instance types (design, sections 4.1 and 17).
SIZES = {
    "small": "m7i-flex.large",
    "medium": "m7i-flex.xlarge",
    "large": "m7i-flex.2xlarge",
    "xlarge": "m7i-flex.4xlarge",
}

# The programs the owner's machine needs, and the oldest plugin AWS supports (evidence, E37).
SSH_PROGRAMS = ("ssh", "ssh-keygen")
PLUGIN = "session-manager-plugin"
MINIMUM_PLUGIN = (1, 2, 764, 0)
# Seconds: how long the plugin may take to print its version.
PLUGIN_TIMEOUT = 10

# What EC2 answers when a zone has no capacity of the type asked for: the next subnet is tried.
NO_CAPACITY = frozenset({"InsufficientInstanceCapacity"})
# What it answers when the account's quota is reached: no other zone would answer otherwise.
QUOTA = frozenset({"InstanceLimitExceeded", "VcpuLimitExceeded"})
# What it answers of an instance it has just started and does not show yet.
NOT_SHOWN = frozenset({"InvalidInstanceID.NotFound"})
# The event on which the SDK decides to send a launch call again.
LAUNCH_RETRY = "needs-retry.ec2.RunInstances"

# Seconds between two reads of an instance's state, and between two tries of anything else.
POLL_SECONDS = 1.0
# Seconds an instance may take to run before the launch is given up.
RUNNING_TIMEOUT = 300.0
# How often a termination is tried when EC2 answers anything but `NOT_SHOWN`.
TERMINATE_TRIES = 5
# Seconds EC2 may take to show an instance it has started: the design's launch grace (section 17).
# For that long a termination answered with `NOT_SHOWN` is tried again, and the ending looks for
# the instance of a launch whose call never answered.
LAUNCH_GRACE = 120.0
# The states of an instance that is not terminated.
NOT_TERMINATED = ("pending", "running", "shutting-down", "stopping", "stopped")

# The signals that end a script, each after its hosts.
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

# The id under which the module, run alone, launches its one host.
CHECK = "fixture"
OK = "ok"
REFUSED = "refused"

READY = "The fixture and the machine are ready."
INTERRUPTED = "Interrupted by a signal."
NOT_ENDED = (
    "A host could not be ended. The next run of this script ends it, and it powers itself off"
    " eight hours and five minutes after its launch."
)
UNSETTLED = (
    "A launch never answered and no host of it shows yet. The next run of this script ends what it may have left."
)
NO_ARGUMENT = "hosts_fixture takes no argument: run it with none, or with --help."

# The terminal an MFA code is asked on, and what it is asked with.
TERMINAL = "/dev/tty"
MFA_PROMPT = "MFA code: "
# The provider of the SDK's chain that assumes a profile's role, and so asks for the code.
ASSUME_ROLE = "assume-role"

_SPIKE = re.compile(r"[A-Za-z0-9]+")
_VERSION = re.compile(r"\d+(\.\d+){3}")
# What a call of the SDK may raise. Its errors have no one base class: an answer of the service is
# a `ClientError`, most others a `BotoCoreError`, an answer it cannot read neither. So any exception
# of a call is the SDK's, and is printed as its class name. A signal is not one: `Interrupted`.
CALL_ERRORS = (Exception,)


class Refusal(StrEnum):
    """Why a script launches nothing. The value is the sentence it prints."""

    NO_CREDENTIALS = "No AWS credentials or no region: sign in, choose a region, and run again."
    NO_FIXTURE = (
        "A part of the fixture is missing: the launch template, the seats, the enrolment document"
        " or the private subnets. A parked stage has no launch template and no document."
    )
    NO_PLUGIN = "session-manager-plugin is missing or older than 1.2.764.0."
    NO_SSH = "ssh or ssh-keygen is missing: install an OpenSSH client."
    UNREAD = "The fixture could not be read with these credentials in this region."
    NOT_SWEPT = "A host that an earlier run left could not be ended: nothing is launched."
    # It names neither the thing asked for nor a prompt: a program that types at a prompt reads it.
    NO_HIDDEN_ENTRY = (
        "The profile asks for a second factor and this terminal cannot hide what is typed: nothing"
        " is asked and nothing is launched."
    )


class Cause(StrEnum):
    """Why a launch ended with no host."""

    CAPACITY_UNAVAILABLE = "capacity_unavailable"
    LAUNCH_FAILED = "launch_failed"
    PLACEMENT_WRONG = "placement_wrong"


class Step(StrEnum):
    """The steps a script prints, each with its outcome and its seconds."""

    MACHINE = "machine"
    FIXTURE = "fixture"
    EARLIER = "earlier hosts"
    LAUNCH = "launch"
    RUNNING = "running"
    HOSTS = "hosts"


class Refused(Exception):
    """A script that launches nothing, by its refusal. `error` is the class name of the SDK's
    error behind it, if one was."""

    def __init__(self, refusal: Refusal, error: BaseException | None = None) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal
        self.error = None if error is None else type(error).__name__


class LaunchEnded(Exception):
    """A launch that ended with no host, by its cause. `error` is the class name of the SDK's
    error behind it, if one was."""

    def __init__(self, cause: Cause, error: BaseException | None = None) -> None:
        super().__init__(cause.value)
        self.cause = cause
        self.error = None if error is None else type(error).__name__


class Interrupted(BaseException):
    """One of `SIGNALS` reached a script: `signal` is its number."""

    def __init__(self, number: int) -> None:
        super().__init__(number)
        self.signal = number


@dataclass
class Clients:
    """The AWS SDK's clients a script calls: EC2 and Systems Manager."""

    ec2: Any
    ssm: Any


@dataclass(frozen=True)
class Fixture:
    """What a script found of the fixture: each seat's security group by the seat's number, and
    the private subnets of the seats' VPC, in the order a launch tries them."""

    seats: dict[int, str]
    subnets: list[str]


@dataclass(frozen=True)
class Host:
    """A host a script launched. Only its size and its seat's number may be printed, and they are
    all that its representation shows."""

    size: str
    seat: int
    launch_id: str = field(repr=False)
    instance: str = field(repr=False)
    subnet: str = field(repr=False)
    group: str = field(repr=False)


def say(line: str) -> None:
    """Print one line, at once: a script that is killed has still said what it did."""
    print(line, flush=True)


# The machine.


def version_of(printed: str) -> tuple[int, ...]:
    """The version the plugin printed, as its four numbers. Empty when it printed anything else."""
    text = printed.strip()
    return tuple(int(part) for part in text.split(".")) if _VERSION.fullmatch(text) else ()


def require_programs() -> None:
    """Refuse unless `ssh`, `ssh-keygen` and a plugin of `MINIMUM_PLUGIN` or later are on the `PATH`."""
    if any(shutil.which(program) is None for program in SSH_PROGRAMS):
        raise Refused(Refusal.NO_SSH)
    plugin = shutil.which(PLUGIN)
    if plugin is None:
        raise Refused(Refusal.NO_PLUGIN)
    try:
        printed = subprocess.run(
            [plugin, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PLUGIN_TIMEOUT,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Refused(Refusal.NO_PLUGIN) from None
    if version_of(printed) < MINIMUM_PLUGIN:
        raise Refused(Refusal.NO_PLUGIN)


# The fixture.


def ask_code(_asked: object = None) -> str:
    """Ask for an MFA code on the terminal, with `MFA_PROMPT` and with what is typed hidden. It
    stands in for the SDK's own prompt, which it is given and does not use: that one names the
    device. Refuses, before it asks, without a terminal whose echo it has turned off."""
    try:
        terminal = os.open(TERMINAL, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise Refused(Refusal.NO_HIDDEN_ENTRY) from None
    try:
        try:
            shown = termios.tcgetattr(terminal)
        except termios.error:
            raise Refused(Refusal.NO_HIDDEN_ENTRY) from None
        hidden = [*shown]
        hidden[3] &= ~termios.ECHO
        try:
            try:
                # What was typed before the question is dropped with it: it was typed in the open.
                termios.tcsetattr(terminal, termios.TCSAFLUSH, hidden)
                off = not termios.tcgetattr(terminal)[3] & termios.ECHO
            except termios.error:
                off = False
            if not off:
                raise Refused(Refusal.NO_HIDDEN_ENTRY)
            os.write(terminal, MFA_PROMPT.encode())
            typed = b""
            while not typed.endswith(b"\n"):
                read = os.read(terminal, 1024)
                if not read:
                    break
                typed += read
            os.write(terminal, b"\n")
        finally:
            try:
                termios.tcsetattr(terminal, termios.TCSAFLUSH, shown)
            except termios.error:
                pass
    finally:
        os.close(terminal)
    return typed.decode(errors="replace").strip()


def default_session() -> Any:
    """The SDK's session of its default chain, which asks for an MFA code with `ask_code`."""
    core = botocore.session.get_session()
    provider = core.get_component("credential_provider").get_provider(ASSUME_ROLE)
    # The SDK offers no other way to set what its chain asks with: the test holds that this one works.
    provider._prompter = ask_code
    return boto3.Session(botocore_session=core)


def connect(session: Any = None) -> Clients:
    """The clients of `session`, by default the SDK's own: its default chain gives the credentials
    and the region. Refuses when it gives no credentials or no region."""
    try:
        session = default_session() if session is None else session
        signed_in = session.get_credentials() is not None and bool(session.region_name)
        clients = Clients(ec2=session.client("ec2"), ssm=session.client("ssm")) if signed_in else None
    except CALL_ERRORS as error:
        raise Refused(Refusal.NO_CREDENTIALS, error) from None
    if clients is None:
        raise Refused(Refusal.NO_CREDENTIALS)
    return clients


def pages(method: Callable[..., Any], key: str, **arguments: Any) -> Iterator[dict[str, Any]]:
    """What every page of a listing call holds under `key`."""
    token = None
    while True:
        answer = method(**arguments, **({"NextToken": token} if token else {}))
        yield from answer.get(key, [])
        token = answer.get("NextToken")
        if not token:
            return


def tag_of(resource: dict[str, Any], key: str) -> str | None:
    """The value of a resource's tag, or None."""
    return next((tag.get("Value") for tag in resource.get("Tags", []) if tag.get("Key") == key), None)


def find_fixture(clients: Clients) -> Fixture:
    """Find the fixture, or refuse when a part of it is missing. An error of the SDK is the
    caller's to turn into a refusal."""
    templates = pages(
        clients.ec2.describe_launch_templates,
        "LaunchTemplates",
        Filters=[{"Name": "launch-template-name", "Values": [LAUNCH_TEMPLATE_NAME]}],
    )
    if not any(template.get("LaunchTemplateName") == LAUNCH_TEMPLATE_NAME for template in templates):
        raise Refused(Refusal.NO_FIXTURE)
    documents = pages(
        clients.ssm.list_documents,
        "DocumentIdentifiers",
        Filters=[{"Key": "Name", "Values": [DOCUMENT_NAME]}, {"Key": "Owner", "Values": ["Self"]}],
    )
    if not any(document.get("Name") == DOCUMENT_NAME for document in documents):
        raise Refused(Refusal.NO_FIXTURE)
    groups = list(
        pages(
            clients.ec2.describe_security_groups,
            "SecurityGroups",
            Filters=[{"Name": "tag-key", "Values": [SEAT_TAG]}],
        )
    )
    numbers = [tag_of(group, SEAT_TAG) or "" for group in groups]
    networks = {group.get("VpcId") for group in groups}
    # Seats are numbered, each number once, share one VPC, and every seat of the fixture is there.
    if not groups or not all(number.isdecimal() for number in numbers) or len(networks) != 1:
        raise Refused(Refusal.NO_FIXTURE)
    seats = {int(number): group["GroupId"] for number, group in zip(numbers, groups, strict=True)}
    if len(seats) != len(groups) or not set(range(1, SEATS + 1)) <= set(seats):
        raise Refused(Refusal.NO_FIXTURE)
    (network,) = networks
    # Every subnet of the seats' VPC, of whatever group: they show the zones the VPC spans.
    every = list(pages(clients.ec2.describe_subnets, "Subnets", Filters=[{"Name": "vpc-id", "Values": [network]}]))
    subnets = sorted(
        (subnet for subnet in every if tag_of(subnet, SUBNET_GROUP_TAG) == PRIVATE),
        key=lambda subnet: (subnet.get("AvailabilityZone", ""), subnet["SubnetId"]),
    )
    # The VPC has a private subnet in each of its zones, `ZONES` at least: a zone of the VPC with
    # none, or fewer zones than that, is a part missing.
    zones = {subnet.get("AvailabilityZone") for subnet in every} - {None}
    private = {subnet.get("AvailabilityZone") for subnet in subnets} - {None}
    if len(private) < ZONES or private != zones:
        raise Refused(Refusal.NO_FIXTURE)
    return Fixture(seats=seats, subnets=[subnet["SubnetId"] for subnet in subnets])


# The launch.


def prefix_of(spike: str) -> str:
    """What every launch ID of a spike begins with: `spike-s12-` for S12."""
    if not _SPIKE.fullmatch(spike):
        raise ValueError("a spike's id is letters and digits")
    return f"spike-{spike.lower()}-"


def launch_parameters(
    *, launch_id: str, ordinal: int, instance_type: str, subnet: str, group: str, seat: int
) -> dict[str, Any]:
    """What one attempt of a launch gives `RunInstances`, and all it gives."""
    return {
        "LaunchTemplate": {"LaunchTemplateName": LAUNCH_TEMPLATE_NAME, "Version": LATEST},
        "InstanceType": instance_type,
        # The template's interface names no subnet and no group: the launch gives both, in the
        # interface of the same device index, and asks as the template does for no public address.
        "NetworkInterfaces": [
            {"DeviceIndex": 0, "SubnetId": subnet, "Groups": [group], "AssociatePublicIpAddress": False}
        ],
        "TagSpecifications": [
            {
                "ResourceType": "instance",
                "Tags": [{"Key": HOST_TAG, "Value": launch_id}, {"Key": SEAT_TAG, "Value": str(seat)}],
            }
        ],
        "ClientToken": f"{launch_id}-{ordinal}",
        "MinCount": 1,
        "MaxCount": 1,
    }


def _no_retry(**_event: object) -> bool:
    """What `one_request` answers the SDK when it asks whether to send a launch call again."""
    return False


def one_request(ec2: Any) -> None:
    """Make each `RunInstances` call of a client of the SDK one request. EC2 answers that a zone has
    no capacity as an error of the service, which the SDK would send again by itself, to the same
    subnet: here an attempt is one request, and what EC2 answered decides the next. The client's
    other calls keep the SDK's retries. A stand-in for a client has no events, and no retries."""
    events = getattr(getattr(ec2, "meta", None), "events", None)
    if events is not None:
        events.register_first(LAUNCH_RETRY, _no_retry, unique_id=f"{NAME}-one-request")


def code_of(error: BaseException) -> str | None:
    """The code of an error EC2 answered with, or None for an error that is no answer."""
    return error.response.get("Error", {}).get("Code") if isinstance(error, ClientError) else None


def is_refusal(error: BaseException) -> bool:
    """Whether an error is EC2's refusal of the request, which then started nothing. An error of
    the service itself, like a timeout, leaves the result unknown."""
    if not isinstance(error, ClientError):
        return False
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return isinstance(status, int) and 400 <= status < 500


def placed(instance: dict[str, Any], host: Host) -> bool:
    """Whether EC2 reports an instance, and each of its network interfaces, in the subnet asked, in
    the seat's security group alone and with no public address."""

    def groups(holder: dict[str, Any], key: str) -> list[Any]:
        return [group.get("GroupId") for group in holder.get(key, [])]

    return (
        instance.get("SubnetId") == host.subnet
        and groups(instance, "SecurityGroups") == [host.group]
        and not instance.get("PublicIpAddress")
        and all(
            interface.get("SubnetId") == host.subnet
            and groups(interface, "Groups") == [host.group]
            and not interface.get("Association", {}).get("PublicIp")
            for interface in instance.get("NetworkInterfaces", [])
        )
    )


def tagged(ec2: Any, prefix: str) -> list[tuple[str, str]]:
    """Every instance that is not terminated and whose tag `HOST_TAG` begins with `prefix`: its ID
    and the tag's value. What EC2 answers is checked again here, so that nothing is ended on the
    word of a filter alone."""
    reservations = pages(
        ec2.describe_instances,
        "Reservations",
        Filters=[
            {"Name": f"tag:{HOST_TAG}", "Values": [f"{prefix}*"]},
            {"Name": "instance-state-name", "Values": list(NOT_TERMINATED)},
        ],
    )
    found = []
    for reservation in reservations:
        for instance in reservation.get("Instances", []):
            value = tag_of(instance, HOST_TAG) or ""
            if value.startswith(prefix) and instance.get("State", {}).get("Name") in NOT_TERMINATED:
                found.append((instance["InstanceId"], value))
    return found


class Script:
    """One run of a spike's script, as the context its launches are made in.

    Entering it checks the machine, finds the fixture and ends what an earlier run left, or raises
    `Refused`. Leaving it, however that happens, ends every host the run launched. `left` then
    counts the hosts that could not be ended. `out`, `clock` and `sleep` are arguments so that a
    test reads what is printed and waits for nothing."""

    def __init__(
        self,
        spike: str,
        *,
        session: Any = None,
        out: Callable[[str], object] = say,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = time.sleep,
    ) -> None:
        self.prefix = prefix_of(spike)
        self.left = 0
        self._session, self._out, self._clock, self._sleep = session, out, clock, sleep
        self._clients: Clients | None = None
        self._fixture: Fixture | None = None
        # The instances the run holds the IDs of, those it ended, and the launch IDs whose call
        # has not answered, each with the time at which its last call ended, None until it has: it
        # may be the tag of an instance the run holds no ID of.
        self._launched: list[str] = []
        self._ended: set[str] = set()
        self._unsettled: dict[str, float | None] = {}
        self._ending = False
        self._handlers: dict[signal.Signals, Any] = {}
        # What logging and warnings were before the block turned them off.
        self._logging: int | None = None
        self._warnings: warnings.catch_warnings[None] | None = None

    @property
    def clients(self) -> Clients:
        if self._clients is None:
            raise RuntimeError("a script calls AWS inside its `with` block")
        return self._clients

    @property
    def fixture(self) -> Fixture:
        if self._fixture is None:
            raise RuntimeError("a script reads the fixture inside its `with` block")
        return self._fixture

    def __enter__(self) -> Self:
        self._handlers = {number: signal.signal(number, self._interrupt) for number in SIGNALS}
        try:
            self._silence()
            self._prepare()
        except BaseException:
            # Nothing was launched: `__exit__` will not run, and has nothing to end.
            self._restore()
            raise
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        # From its first statement on, a signal no longer interrupts the ending. One that arrived
        # just before it raises here, once: the ending starts again.
        try:
            while True:
                try:
                    self._ending = True
                    self._end()
                    break
                except Interrupted:
                    continue
        finally:
            self._restore()

    def _interrupt(self, number: int, _frame: object) -> None:
        if not self._ending:
            raise Interrupted(number)

    def _silence(self) -> None:
        """Turn Python's logging and its warnings off until the block ends, whatever their
        configuration. The SDK logs each request it sends, with the session's credentials, each
        answer, and its errors with their text, on loggers that may each have a handler and a level
        of their own: turning off the process's logging reaches them all, those made later too."""
        self._logging = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        self._warnings = warnings.catch_warnings()
        self._warnings.__enter__()
        warnings.simplefilter("ignore")

    def _restore(self) -> None:
        if self._warnings is not None:
            self._warnings.__exit__(None, None, None)
            self._warnings = None
        if self._logging is not None:
            logging.disable(self._logging)
            self._logging = None
        for number, handler in self._handlers.items():
            signal.signal(number, handler)
        self._handlers = {}

    def _step(self, step: Step, outcome: str, started: float, error: str | None = None) -> None:
        """Print a step: its name, its outcome, its seconds and the class name of an error."""
        line = f"{step.value}: {outcome} in {self._clock() - started:.1f} s"
        self._out(line if error is None else f"{line} ({error})")

    def _refuse(self, step: Step, started: float, refused: Refused) -> Refused:
        self._step(step, REFUSED, started, refused.error)
        self._out(refused.refusal.value)
        return refused

    def _prepare(self) -> None:
        """The machine, the fixture and what an earlier run left, in that order."""
        started = self._clock()
        try:
            require_programs()
        except Refused as refused:
            raise self._refuse(Step.MACHINE, started, refused) from None
        self._step(Step.MACHINE, OK, started)

        started = self._clock()
        try:
            self._clients = connect(self._session)
            self._fixture = find_fixture(self._clients)
        except Refused as refused:
            raise self._refuse(Step.FIXTURE, started, refused) from None
        except CALL_ERRORS as error:
            raise self._refuse(Step.FIXTURE, started, Refused(Refusal.UNREAD, error)) from None
        self._step(Step.FIXTURE, OK, started)

        started = self._clock()
        try:
            earlier = [instance for instance, _ in tagged(self.clients.ec2, self.prefix)]
        except CALL_ERRORS as error:
            raise self._refuse(Step.EARLIER, started, Refused(Refusal.NOT_SWEPT, error)) from None
        # Each is tried, whatever came of the one before it.
        errors = [error for error in map(self._terminate, earlier) if error is not None]
        if errors:
            raise self._refuse(Step.EARLIER, started, Refused(Refusal.NOT_SWEPT, errors[-1])) from None
        self._step(Step.EARLIER, f"{len(earlier)} ended", started)

    def launch(self, size: str = "small", seat: int | None = None) -> Host:
        """Launch one host of `size` in a seat, the first unless one is named: the `RunInstances`
        call, once for each private subnet until one has capacity. The host, which is not running
        yet, or `LaunchEnded` with its cause."""
        instance_type = SIZES[size]
        number = min(self.fixture.seats) if seat is None else seat
        group = self.fixture.seats[number]
        launch_id = f"{self.prefix}{secrets.token_hex(16)}"
        started = self._clock()
        one_request(self.clients.ec2)
        refused: Exception | None = None
        for ordinal, subnet in enumerate(self.fixture.subnets, start=1):
            # Until the call has answered, an instance may carry this launch ID unknown to the run.
            self._unsettled[launch_id] = None
            parameters = launch_parameters(
                launch_id=launch_id,
                ordinal=ordinal,
                instance_type=instance_type,
                subnet=subnet,
                group=group,
                seat=number,
            )
            try:
                answer = self.clients.ec2.run_instances(**parameters)
            except CALL_ERRORS as error:
                code = code_of(error)
                if code in NO_CAPACITY:
                    # A definite refusal: this attempt's token started nothing.
                    refused = error
                    continue
                if code in QUOTA or is_refusal(error):
                    self._unsettled.pop(launch_id, None)
                else:
                    # The result is unknown, from now: the ending looks for what the call started.
                    self._unsettled[launch_id] = self._clock()
                cause = Cause.CAPACITY_UNAVAILABLE if code in QUOTA else Cause.LAUNCH_FAILED
                ended = LaunchEnded(cause, error)
                self._step(Step.LAUNCH, cause.value, started, ended.error)
                raise ended from None
            instances = answer.get("Instances") or [{}]
            instance = instances[0].get("InstanceId")
            if not instance:
                # An answer that names no instance: what it started, if anything, is unknown too.
                self._unsettled[launch_id] = self._clock()
                self._step(Step.LAUNCH, Cause.LAUNCH_FAILED.value, started)
                raise LaunchEnded(Cause.LAUNCH_FAILED)
            self._launched.append(instance)
            self._unsettled.pop(launch_id, None)
            self._step(Step.LAUNCH, OK, started)
            return Host(size=size, seat=number, launch_id=launch_id, instance=instance, subnet=subnet, group=group)
        self._unsettled.pop(launch_id, None)
        ended = LaunchEnded(Cause.CAPACITY_UNAVAILABLE, refused)
        self._step(Step.LAUNCH, Cause.CAPACITY_UNAVAILABLE.value, started, ended.error)
        raise ended

    def wait_running(self, host: Host) -> None:
        """Wait until EC2 reports `host` running, where and as the launch asked. Otherwise the
        instance is terminated and `LaunchEnded` raised: `placement_wrong` for an instance in
        another subnet, in another group or with a public address, `launch_failed` for one that
        ended or did not run in time."""
        started = self._clock()
        failure: str | None = None
        while True:
            instance: dict[str, Any] = {}
            try:
                found = self.clients.ec2.describe_instances(InstanceIds=[host.instance])
                # EC2 may not show yet the instance it has just started: it is read again.
                for reservation in found.get("Reservations", []):
                    for reported in reservation.get("Instances", []):
                        instance = reported
                failure = None
            except CALL_ERRORS as error:
                failure = type(error).__name__
            state = instance.get("State", {}).get("Name")
            if state == "running":
                break
            if state not in (None, "pending") or self._clock() - started >= RUNNING_TIMEOUT:
                self.terminate(host.instance)
                self._step(Step.RUNNING, Cause.LAUNCH_FAILED.value, started, failure)
                raise LaunchEnded(Cause.LAUNCH_FAILED)
            self._sleep(POLL_SECONDS)
        if not placed(instance, host):
            self.terminate(host.instance)
            self._step(Step.RUNNING, Cause.PLACEMENT_WRONG.value, started)
            raise LaunchEnded(Cause.PLACEMENT_WRONG)
        self._step(Step.RUNNING, OK, started)

    def terminate(self, instance: str) -> bool:
        """Terminate one instance, by its ID. Whether EC2 took the call."""
        return self._terminate(instance) is None

    def _terminate(self, instance: str) -> Exception | None:
        """Terminate one instance: None once EC2 took the call, or the SDK's last error. The call
        can be repeated, so it is, every second: for `LAUNCH_GRACE` seconds while EC2 answers that
        it knows no such instance, which it says of one it has just started, and `TERMINATE_TRIES`
        times when it answers anything else."""
        started, others = self._clock(), 0
        while True:
            try:
                self.clients.ec2.terminate_instances(InstanceIds=[instance])
            except CALL_ERRORS as error:
                if code_of(error) not in NOT_SHOWN:
                    others += 1
                if others >= TERMINATE_TRIES or self._clock() - started >= LAUNCH_GRACE:
                    return error
            else:
                self._ended.add(instance)
                return None
            self._sleep(POLL_SECONDS)

    def _end(self) -> None:
        """End every host of the run: those it holds the IDs of, then those a launch whose call
        never answered may have started, found by the launch ID they carry."""
        if self._clients is None:
            return
        started = self._clock()
        # A call the ending interrupted ended now, however long ago it began: EC2 may have taken it
        # at its last moment, and is given the whole grace from here to show what it started.
        for launch_id, called in self._unsettled.items():
            if called is None:
                self._unsettled[launch_id] = started
        # The SDK's error behind what could not be ended or read, the last one.
        failure: Exception | None = None
        for instance in self._launched:
            if instance not in self._ended:
                failure = self._terminate(instance) or failure
        while self._unsettled:
            try:
                found = tagged(self.clients.ec2, self.prefix)
            except CALL_ERRORS as error:
                found, failure = [], error
            for instance, launch_id in found:
                if launch_id in self._unsettled:
                    if instance not in self._launched:
                        self._launched.append(instance)
                    failure = self._terminate(instance) or failure
                    del self._unsettled[launch_id]
            # A launch is looked for until the grace after its call ended, and once at least.
            now = self._clock()
            if all(called is not None and now - called >= LAUNCH_GRACE for called in self._unsettled.values()):
                break
            self._sleep(POLL_SECONDS)
        ended = [instance for instance in self._launched if instance in self._ended]
        self.left = len(self._launched) - len(ended)
        unfinished = self.left or self._unsettled
        error = type(failure).__name__ if unfinished and failure is not None else None
        self._step(Step.HOSTS, f"{len(ended)} ended", started, error)
        if self.left:
            self._out(NOT_ENDED)
        if self._unsettled:
            self._out(UNSETTLED)


# Run alone.


class Parser(argparse.ArgumentParser):
    """The command's arguments, of which there are none but `--help`. What it is given and does
    not take may be anything, a name or an address: the refusal is a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{NO_ARGUMENT}\n")


def arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = Parser(
        prog=NAME,
        description=(
            "Check that the fixture and this machine are ready for spikes S12 to S16: launch one"
            " small host with your own AWS credentials, wait until it runs, and terminate it."
        ),
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    session: Any = None,
    out: Callable[[str], object] = say,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Run the check. 0 once the host ran where it was asked and was ended, 1 otherwise, and 128
    plus the signal's number for a run that was interrupted."""
    arguments(sys.argv[1:] if argv is None else argv)
    script = Script(CHECK, session=session, out=out, clock=clock, sleep=sleep)
    try:
        with script:
            script.wait_running(script.launch("small"))
    except (Refused, LaunchEnded):
        return 1
    except Interrupted as interrupted:
        out(INTERRUPTED)
        return 128 + interrupted.signal
    if script.left:
        return 1
    out(READY)
    return 0


if __name__ == "__main__":
    sys.exit(main())
