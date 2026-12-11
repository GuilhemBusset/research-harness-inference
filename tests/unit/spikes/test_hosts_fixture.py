"""What the spikes run by hand share (`spikes/hosts_fixture.py`): the fixture found or refused, the
launch call and its attempts, the wait that checks where the instance is, every launched instance
ended on every path, the enrolment's two lines, the connection, the temporary folder, and what is
printed.

Stand-ins answer for EC2, Systems Manager, EC2 Instance Connect and the SDK's session, and three
small programs on a temporary `PATH` for `ssh`, `ssh-keygen` and `session-manager-plugin`
(`STAND_IN`). They record their arguments and, of their environment, the variables these tests set
and nothing the machine holds, and behave as a host would whose state the `World` holds: the
stand-in `ssh` reads the options that name files and runs its proxy command and the command that
gives the keys it knows as OpenSSH does, checks the host's key against its known-hosts files and
what that command printed, and the key it offers against those pushed, and the stand-in plugin
reads the session where AWS's does. What the programs write to their error stream
goes to the process's own unless the module takes it, so what is printed is read from the file
descriptors (`capfd`). The stand-ins have no
method the module should not call, so such a call fails the test, and no request leaves the
process. The clock and the sleep are the test's: nothing waits. Where the SDK's own behaviour
matters, its retries, its reading of an answer and what it logs, the call goes through a client of
the pinned SDK whose network is a stand-in too.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import itertools
import json
import logging
import math
import os
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import termios
import threading
import time
import warnings
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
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
from hosts_fixture import Cause, EnrolCause, Interrupted, LaunchEnded, Outcome, Refusal, Refused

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


def a_key(name: str) -> str:
    """A stand-in SSH public key, made when the tests run: it has the shape of an ed25519 key."""
    body = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + hashlib.sha256(name.encode()).digest()
    return "ssh-ed25519 " + base64.b64encode(body).decode()


# What a host's enrolment answers: the hash of its inference key and its SSH public host key. And
# what its program wrote to its error stream, which is nobody's to read.
HASH = hashlib.sha256(b"a host's inference key").hexdigest()
HOST_KEY, OTHER_KEY = a_key("the host"), a_key("another host")
TWO_LINES = f"{HASH}\n{HOST_KEY}\n"
ERRORS = "a line the enrolment's program wrote to its error stream\n"
# The public half of the pair the stand-in `ssh-keygen` makes.
PAIR = a_key("the owner's pair").split()[1]
# What `StartSession` answers. Its values hold what a shell and `ssh` would each read as their own.
SESSION = {
    "SessionId": "owner-" + hashlib.sha256(b"a session").hexdigest()[:17],
    "StreamUrl": "wss://ssmmessages.example.com/v1/data-channel/a-stand-in?role=publish_subscribe&cell=%2Fa%h",
    "TokenValue": "a-stand-in+for/the%2Ftoken=of'a\"session`$HOME",
}
# What the plugin and `ssh` write of their own, and what the command wrote on the host.
PLUGIN_ERRORS = "a line the plugin wrote to its error stream\n"
PLUGIN_SAYS = "Cannot perform start session: a line the plugin wrote in place of a connection\n"
SSH_ERRORS = "debug1: a line ssh wrote to its error stream\r\n"
OUTPUT = "what the command wrote on the host\n"
COMMAND_ERRORS = "what the command wrote to its error stream on the host\n"

# The three programs: `python stand-in <program> <folder> <arguments>`. Each appends what it was
# started with to the file of its name in the folder, and reads the host's state in `host.json`. Of
# its environment it records the variables these tests set (`RHI_TEST_`) and no other: the machine's
# own may hold a credential.
STAND_IN = r"""
import json
import os
import subprocess
import sys

program, state, *arguments = sys.argv[1:]
with open(os.path.join(state, "host.json")) as held:
    host = json.load(held)


def seen(**more):
    own = {name: value for name, value in os.environ.items() if name.startswith("RHI_TEST_")}
    with open(os.path.join(state, program), "a") as record:
        record.write(json.dumps({"arguments": arguments, "environment": own, **more}) + "\n")


def fail(said):
    sys.stderr.write(host["ssh_errors"] + said + "\r\n")
    sys.exit(255)


def expanded(text):
    # As OpenSSH reads `%`: `%%` is one `%`, any other `%` is a token of its own.
    read, rest = "", text
    while "%" in rest:
        before, _, rest = rest.partition("%")
        if not rest.startswith("%"):
            fail("percent_expand: unknown key")
        read, rest = read + before + "%", rest[1:]
    return read + rest


def files(value):
    # As OpenSSH reads the value of an option that names files: words, which a space ends outside
    # quotes, with a backslash before a quote or a backslash taken off, and then `%`.
    words, word, quote, at = [], None, "", 0
    while at < len(value):
        char, following = value[at], value[at + 1 : at + 2]
        if char == "\\" and following and (following in "'\"\\" or (not quote and following == " ")):
            word, at = (word or "") + following, at + 1
        elif not quote and char in " \t":
            if word is not None:
                words.append(word)
            word = None
        elif not quote and char in "'\"":
            word, quote = word or "", char
        elif char == quote:
            quote = ""
        else:
            word = (word or "") + char
        at += 1
    return [variables(expanded(each)) for each in ([*words, word] if word is not None else words)]


def variables(text):
    # As OpenSSH reads `${NAME}` in such a value: the variable of its environment, which must be set.
    read, rest = "", text
    while "${" in rest and "}" in rest.partition("${")[2]:
        before, _, rest = rest.partition("${")
        name, _, rest = rest.partition("}")
        if name not in os.environ:
            fail("env var ${" + name + "} has no value")
        read += before + os.environ[name]
    return read + rest


if program == "ssh-keygen":
    private = arguments[arguments.index("-f") + 1]
    os.umask(0o077)
    with open(private, "w") as half:
        half.write("the private half of a stand-in pair\n")
    with open(private + ".pub", "w") as half:
        half.write("ssh-" + arguments[arguments.index("-t") + 1] + " " + host["pair"] + "\n")
    seen()
elif program == "session-manager-plugin":
    # As AWS's plugin: its first argument names the variable of its environment that holds the session.
    seen(session=os.environ.get(arguments[0], "") if arguments[0].startswith("AWS_SSM_START_SESSION_RESPONSE") else "")
    sys.stderr.write(host["plugin_errors"])
    sys.stdout.write("SSH-2.0-a-stand-in\r\n" if host["relays"] else host["plugin_says"])
else:
    options = dict(word.split("=", 1) for flag, word in zip(arguments, arguments[1:]) if flag == "-o")
    if "-G" in arguments:
        # Asked to read its options and no more: an OpenSSH older than 8.5 does not know one of them.
        sys.exit(255 if "KnownHostsCommand" in options and not host["knows_command"] else 0)
    # A known-hosts file that is not there holds no key, and an identity is one file.
    hosts_files, known = files(options["UserKnownHostsFile"]), ""
    for name in hosts_files:
        if os.path.exists(name):
            with open(name) as file:
                known += file.read()
    # After the files, what the command that gives the keys printed: OpenSSH reads the option as
    # words, starts the program itself, by a path that is absolute, with its own environment, and
    # ends the connection when the command fails.
    asked = files(options.get("KnownHostsCommand", ""))
    if asked:
        if not os.path.isabs(asked[0]):
            fail("KnownHostsCommand path is not absolute")
        gave = subprocess.run(asked, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        if gave.returncode != 0:
            fail("KnownHostsCommand failed")
        known += gave.stdout.decode()
    identities, offered = files(options["IdentityFile"]), ""
    if len(identities) == 1 and os.path.exists(identities[0] + ".pub"):
        with open(identities[0] + ".pub") as file:
            offered = file.read().strip()
    # The files as `ssh` found them, from the folder it was started in.
    seen(
        known_hosts=known,
        offered=offered,
        known_hosts_files=[os.path.abspath(name) for name in hosts_files],
        identities=[os.path.abspath(name) for name in identities],
    )
    # The proxy command is the rest of its option's line, which a shell reads, in `ssh`'s environment.
    answer = subprocess.run(
        ["/bin/sh", "-c", "exec " + expanded(options["ProxyCommand"])], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE
    ).stdout
    if not answer.startswith(b"SSH-2.0-"):
        fail("Connection closed by UNKNOWN port 65535")
    if known != options["HostKeyAlias"] + " " + host["key"] + "\n":
        fail("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\r\nHost key verification failed.")
    if offered not in host["admitted"]:
        fail(options["User"] + "@" + arguments[-3] + ": Permission denied (publickey).")
    # As OpenSSH writes: that it authenticated at its verbose level and above, and that the host
    # accepted the request to run the command at its second debug level and above.
    levels = ["VERBOSE", "DEBUG", "DEBUG1", "DEBUG2", "DEBUG3"]
    level = levels.index(options["LogLevel"]) if options.get("LogLevel") in levels else -1
    if level >= 0:
        sys.stderr.write("Authenticated to " + options["HostKeyAlias"] + " (via proxy) using \"publickey\".\r\n")
    if host["refuses"]:
        # A host that admitted the key and starts no command, or a connection that ends before it
        # does: `ssh` says which, and ends.
        sys.stderr.write(host["refuses"] + "\r\n")
        sys.exit(255)
    if level >= levels.index("DEBUG2"):
        sys.stderr.write("debug2: exec request accepted on channel 0\r\n")
    sys.stdout.write(host["output"])
    sys.stderr.write(host["ssh_errors"] + host["errors"])
    sys.exit(host["status"])
"""


def tags(**values: str) -> list[dict[str, str]]:
    return [{"Key": key.replace("_", "-"), "Value": value} for key, value in values.items()]


def refusal(code: str, status: int = 400, message: str = MESSAGE) -> ClientError:
    """An error EC2 answers with: its code, the HTTP status, and a message of its own."""
    answer: Any = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(answer, "RunInstances")


def invocation(
    status: str, details: str | None = None, *, code: int = -1, output: str = "", started: bool = False
) -> dict[str, Any]:
    """What a read of an enrolment's invocation answers: with no exit code and no moment at which
    its execution started, unless given, as of a command that has not run."""
    return {
        "Status": status,
        "StatusDetails": status if details is None else details,
        "ResponseCode": code,
        "ExecutionStartDateTime": "2026-01-01T00:00:00Z" if started else "",
        "StandardOutputContent": output,
        "StandardErrorContent": ERRORS,
    }


class Read(dict[str, Any]):
    """An invocation as the module reads it: `fields` holds each field it looked at."""

    fields: list[str]

    def __getitem__(self, field: str, /) -> Any:
        self.fields.append(field)
        return super().__getitem__(field)

    def get(self, field: object, default: Any = None, /) -> Any:
        self.fields.append(str(field))
        return super().get(field, default)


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
        # The reads by ID of an instance that is shutting down before EC2 reports it terminated.
        self.reads_before_terminated = 2
        # The seconds for which EC2 does not show yet, to a read or to a termination, an instance
        # it has just started, by the clock of the `World`.
        self.shown_after = 0.0
        self.clock: Any = lambda: 0.0
        self.shown_at: dict[str, float] = {}
        self.failing_terminations = 0
        # The seconds an instance is shutting down for, once its termination is taken, before a
        # read reports it terminated: it is, once both those reads and these seconds have passed.
        self.terminates_after = 0.0
        self.terminated_at: dict[str, float] = {}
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

    def _settle(self) -> None:
        """What a read finds: an instance that has shut down is terminated."""
        for name, at in self.terminated_at.items():
            if self.clock() >= at and self.instances[name].get("reads_ending", 0) > self.reads_before_terminated:
                self.instances[name]["State"] = {"Name": "terminated"}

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
        self._settle()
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
        elif instance["State"]["Name"] == "shutting-down":
            instance["reads_ending"] = instance.get("reads_ending", 0) + 1
            self._settle()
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
                self.terminated_at.setdefault(name, self.clock() + self.terminates_after)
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
    """Systems Manager. `sends` holds what the next sends of a command answer in place of one, and
    `reads` what the reads of an invocation answer, in turn, the last one from then on: by default
    an invocation that is not shown at first, is pending, in progress, then ended with the two
    lines. `opening` is what the next opening of a session raises."""

    def __init__(self) -> None:
        # The enrolment document, and the stage's other one.
        self.documents = [DOCUMENT_NAME, "rhi-host-ssh"]
        self.meta = SimpleNamespace(region_name=REGION)
        self.log: list[tuple[str, dict[str, Any]]] = []
        self.during: dict[str, Any] = {}
        self.sends: list[Exception] = []
        self.reads: list[Any] = [
            refusal("InvocationDoesNotExist"),
            invocation("Pending"),
            invocation("InProgress", "In Progress"),
            invocation("Success", code=0, output=TWO_LINES),
        ]
        self.fields: list[str] = []
        self.session = dict(SESSION)
        self.opening: Exception | None = None

    def _called(self, method: str, arguments: dict[str, Any]) -> None:
        self.log.append((method, arguments))
        if method in self.during:
            self.during.pop(method)()

    def calls(self, method: str) -> list[dict[str, Any]]:
        return [arguments for name, arguments in self.log if name == method]

    def list_documents(self, *, Filters: list[dict[str, Any]]) -> dict[str, Any]:
        wanted = {each["Key"]: each["Values"] for each in Filters}
        assert wanted["Owner"] == ["Self"]
        return {"DocumentIdentifiers": [{"Name": name} for name in self.documents if name in wanted["Name"]]}

    def send_command(self, *, DocumentName: str, InstanceIds: list[str]) -> dict[str, Any]:
        self._called("send_command", {"DocumentName": DocumentName, "InstanceIds": InstanceIds})
        if self.sends:
            raise self.sends.pop(0)
        return {"Command": {"CommandId": an_id("command", str(len(self.log)))}}

    def get_command_invocation(self, *, CommandId: str, InstanceId: str) -> dict[str, Any]:
        self._called("get_command_invocation", {"CommandId": CommandId, "InstanceId": InstanceId})
        answer = self.reads[0] if len(self.reads) == 1 else self.reads.pop(0)
        if isinstance(answer, Exception):
            raise answer
        read = Read(answer)
        read.fields = self.fields
        return read

    def start_session(self, **asked: Any) -> dict[str, Any]:
        self._called("start_session", asked)
        if self.opening is not None:
            raise self.opening
        return self.session | {"ResponseMetadata": {"RequestId": MESSAGE}}


class InstanceConnect:
    """EC2 Instance Connect: `pushed` holds each push, which the host then admits unless `admits`
    is off, as after its 60 seconds. `answers` holds what the next pushes raise."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.pushed: list[dict[str, str]] = []
        self.answers: list[Exception] = []
        self.admits = True

    def send_ssh_public_key(self, *, InstanceId: str, InstanceOSUser: str, SSHPublicKey: str) -> dict[str, Any]:
        self.pushed.append({"InstanceId": InstanceId, "InstanceOSUser": InstanceOSUser, "SSHPublicKey": SSHPublicKey})
        if self.answers:
            raise self.answers.pop(0)
        if self.admits and InstanceOSUser == "ubuntu":
            self.world.set(admitted=[*self.world.host["admitted"], SSHPublicKey])
        return {"Success": True, "RequestId": MESSAGE}


class World:
    """One account as a script sees it: the stand-ins, the SDK's session and the clock."""

    def __init__(
        self, programs: Path, *, plugin: str | None = "1.2.764.0", without: str = "", ec2: Ec2 | None = None
    ) -> None:
        # Where the programs record what they were started with, and where the module's temporary
        # folder is made (the fixture `programs`).
        self.state, self.temporary = programs.parent / "state", programs.parent / "temporary"
        shutil.rmtree(self.state, ignore_errors=True)
        self.state.mkdir()
        (self.state / "stand-in").write_text(STAND_IN)
        for program in programs.iterdir():
            program.unlink()
        for name in ("ssh", "ssh-keygen", hosts_fixture.PLUGIN):
            if name != without and (name != hosts_fixture.PLUGIN or plugin is not None):
                version = f'[ "$1" = --version ] && echo {plugin} && exit 0\n' if name == hosts_fixture.PLUGIN else ""
                run = f"exec '{sys.executable}' -I -S '{self.state}/stand-in' {name} '{self.state}' \"$@\""
                (programs / name).write_text(f"#!/bin/sh\n{version}{run}\n")
                (programs / name).chmod(0o755)
        # The host as the programs meet it: the key it presents, the keys it admits, whether the
        # plugin relays to it, and what the command writes and exits with.
        self.host: dict[str, Any] = {}
        self.set(
            pair=PAIR,
            key=HOST_KEY,
            admitted=[],
            relays=True,
            plugin_errors=PLUGIN_ERRORS,
            plugin_says=PLUGIN_SAYS,
            ssh_errors=SSH_ERRORS,
            output=OUTPUT,
            errors=COMMAND_ERRORS,
            status=0,
            refuses="",
            knows_command=True,
        )
        self.ssm = Ssm()
        self.connect = InstanceConnect(self)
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
        return {"ec2": self.ec2, "ssm": self.ssm, "ec2-instance-connect": self.connect}[service]

    # The host, and what the programs saw.

    def set(self, **changes: Any) -> None:
        self.host |= changes
        (self.state / "host.json").write_text(json.dumps(self.host))

    def seen(self, program: str) -> list[dict[str, Any]]:
        """What each start of a program recorded: its arguments, the variables of its environment
        that these tests set, and more for `ssh` and for the plugin."""
        record = self.state / program
        return [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []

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
    # Where a temporary folder is made: one of the test's own, which holds nothing else.
    (tmp_path / "temporary").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))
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
    # The fixture needs seats 1 and 2, the first of the configuration's `seats`, which the stack
    # builds. Imported here: the stand-ins run this module where `rhi_common` is not importable.
    from rhi_common.host_settings import HostSettings

    assert hosts_fixture.SEATS == len(SEATS) == 2 <= HostSettings().seats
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
        # The host holds the state EC2 answered the launch with, for a spike that acts before it runs.
        assert host.state == "pending"
        # The wait gives the moment of the read that showed the instance running, the third.
        assert script.wait_running(host) == 2.0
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

    # A script names the subnet a launch asks first, by its place in the list, counted around it:
    # the attempts after a refusal follow from that one, each subnet once, and the host is where
    # the last one asked.
    world = World(programs)
    world.ec2.answers = [refusal("InsufficientInstanceCapacity", 500)] * 2
    with world.script() as script:
        host = script.launch(first=4)
        script.wait_running(host)
        asked = [call["NetworkInterfaces"][0]["SubnetId"] for call in world.ec2.calls("run_instances")]
        assert asked == [SUBNETS[1], SUBNETS[2], SUBNETS[0]] and host.subnet == SUBNETS[0]
        assert [call["ClientToken"] for call in world.ec2.calls("run_instances")] == [
            f"{host.launch_id}-{ordinal}" for ordinal in (1, 2, 3)
        ]
        world.ec2.answers = [refusal("InsufficientInstanceCapacity", 500)] * 3
        with pytest.raises(LaunchEnded) as nowhere:
            script.launch(first=2)
        assert nowhere.value.cause is Cause.CAPACITY_UNAVAILABLE
        assert [call["NetworkInterfaces"][0]["SubnetId"] for call in world.ec2.calls("run_instances")[3:]] == [
            SUBNETS[2],
            SUBNETS[0],
            SUBNETS[1],
        ]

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

    # The wait is the caller's when it gives one. A host that runs after six minutes is waited for
    # by a spike that gives it ten, and one that does not run within the wait given is ended then.
    world = World(programs)
    world.ec2.reads_before_running = 350
    with world.script() as script:
        script.wait_running(script.launch(), 600.0)
        assert 350.0 <= world.now < 600.0
        assert len(world.ec2.alive()) == 1
    world = World(programs)
    world.ec2.reads_before_running = 350
    with pytest.raises(LaunchEnded) as late, world.script() as script:
        script.wait_running(script.launch(), 60.0)
    assert late.value.cause is Cause.LAUNCH_FAILED
    assert 60.0 <= world.now < 61.0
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

    # Nor does a signal that comes once the ending has begun, after a block that ended by itself:
    # every host is ended, and then the signal is raised from the block, so that a script does not
    # go on, to record a run for one, as if no signal had come. The handlers are then as before.
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        world = World(programs)
        before = signal.getsignal(number)
        with pytest.raises(Interrupted) as came_late, world.script() as script:
            script.launch()
            script.launch()
            world.ec2.during["terminate_instances"] = lambda number=number: os.kill(os.getpid(), number)
        assert came_late.value.signal == number
        assert len(world.ec2.calls("terminate_instances")) == 2
        assert not world.ec2.alive()
        assert signal.getsignal(number) is before
    # Run alone, the module then exits as one a signal ended, with its host ended.
    world = World(programs)
    world.ec2.during["terminate_instances"] = lambda: os.kill(os.getpid(), signal.SIGINT)
    assert world.main() == 128 + signal.SIGINT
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

    # A script that launches one host after another ends each before the next, within the block,
    # and is told that nothing is left: of a host it holds, and of one whose launch call never
    # answered, found by its launch ID once EC2 shows it.
    world = World(programs)
    world.ec2.shown_after = 20.0
    with world.script() as script:
        script.wait_running(script.launch())
        assert script.end_hosts() and not world.ec2.alive()
        world.ec2.answers = [Lost(ReadTimeoutError(endpoint_url="https://ec2.example.com"))]
        with pytest.raises(LaunchEnded):
            script.launch()
        assert len(world.ec2.alive()) == 1
        assert script.end_hosts() and not world.ec2.alive()
        ended_so_far = len(world.ec2.calls("terminate_instances"))
        script.wait_running(script.launch())
        assert len(world.ec2.alive()) == 1
    assert (len(world.ec2.instances), world.ec2.alive(), script.left) == (3, [], 0)
    # The block's end ends the third, and asks nothing again of the two that were ended.
    assert len(world.ec2.calls("terminate_instances")) > ended_so_far
    assert {call["InstanceIds"][0] for call in world.ec2.calls("terminate_instances")[ended_so_far:]} == {
        list(world.ec2.instances)[2]
    }

    # It is told that something is left: a host that cannot be ended, and a launch that never
    # answered of which no host shows within the launch grace.
    world = World(programs)
    with world.script() as script:
        script.launch()
        world.ec2.failing_terminations = hosts_fixture.TERMINATE_TRIES
        assert not script.end_hosts() and script.left == 1
        # The block's end tries again, and ends it.
    assert (world.ec2.alive(), script.left) == ([], 0)

    world = World(programs)
    world.ec2.answers = [refusal("InternalError", 500)]
    with world.script() as script:
        with pytest.raises(LaunchEnded):
            script.launch()
        before = world.now
        assert not script.end_hosts()
        assert world.now - before >= hosts_fixture.LAUNCH_GRACE
    assert not world.ec2.instances

    # EC2 takes a termination at once, and the instance shuts down for a while: the script is told
    # that nothing is left once EC2 reports terminated each instance it ended, the one an earlier
    # run left too.
    world = World(programs)
    world.ec2.terminates_after = 40.0
    leftover = world.ec2.hold("leftover", "spike-s12-" + "0" * 32)
    with world.script() as script:
        world.now = 30.0
        assert world.ec2.instances[leftover]["State"]["Name"] == "shutting-down"
        assert script.end_hosts() and world.now == 40.0
        script.wait_running(script.launch())
        before = world.now
        assert script.end_hosts() and world.now - before == 40.0
        assert {instance["State"]["Name"] for instance in world.ec2.instances.values()} == {"terminated"}
        # One that is not terminated in time is left: the script launches nothing more.
        script.launch()
        world.ec2.terminates_after = float("inf")
        before = world.now
        assert not script.end_hosts()
        assert world.now - before == hosts_fixture.TERMINATED_TIMEOUT
    assert not world.ec2.alive()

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


SENTENCES = {
    *Refusal,
    *(getattr(hosts_fixture, name) for name in ("READY", "INTERRUPTED", "NOT_ENDED", "UNSETTLED", "NO_ARGUMENT")),
}
STEP = re.compile(
    r"(machine|fixture|earlier hosts|launch|running|hosts|terminated): "
    r"(ok|refused|capacity_unavailable|launch_failed|placement_wrong|\d+ ended|timed_out) in \d+\.\d s( \([A-Za-z]+\))?"
    rf"|enrol: (ok|{'|'.join(EnrolCause)}) in \d+\.\d s( \([A-Za-z]+\))?"
    rf"|connect: ({'|'.join(Outcome)}) in \d+\.\d s( \([A-Za-z]+\))?"
    r"|push: (ok|not_pushed) in \d+\.\d s( \([A-Za-z]+\))?"
    r"|terminated: (ok|not_confirmed) in \d+\.\d s( \([A-Za-z]+\))?"
)


def said(capfd: pytest.CaptureFixture[str], world: World) -> list[str]:
    """The lines a run printed: fixed sentences and steps, which hold nothing of what the stand-ins
    answered with, wrote or were given. They are read from the process's two file descriptors, where
    a program the module started writes what the module did not take from it."""
    captured = capfd.readouterr()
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
        HASH,
        *HOST_KEY.split(),
        *OTHER_KEY.split(),
        PAIR,
        *SESSION.values(),
        *(stream.strip() for stream in (ERRORS, PLUGIN_ERRORS, PLUGIN_SAYS, SSH_ERRORS, OUTPUT, COMMAND_ERRORS)),
        "Permission denied",
        "verification failed",
        str(world.temporary),
    }
    for instance in world.ec2.instances.values():
        secrets |= {instance["InstanceId"], instance.get("PrivateIpAddress", MESSAGE)}
    secrets |= {call["CommandId"] for call in world.ssm.calls("get_command_invocation")}
    assert not [secret for secret in secrets if secret in text]
    lines = text.splitlines()
    assert lines
    assert not [line for line in lines if line not in SENTENCES and not STEP.fullmatch(line)]
    return lines


def test_nothing_identifying_is_printed(
    programs: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def printed(world: World) -> list[str]:
        return said(capfd, world)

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


def enrolled(world: World, wait: float = 10.0) -> hosts_fixture.Enrolment:
    """One attempt of an enrolment, on a host the script has just launched."""
    with world.script() as script:
        return script.enrol(script.launch(), wait)


def test_the_two_lines(programs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # One command of the document, sent to the instance by its ID and with nothing else, then its
    # invocation read every second: not shown yet, pending, in progress, ended with the two lines.
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        enrolment = script.enrol(host, 10.0)
        # It asked nothing of EC2: the instance is still pending, as when S14 sends.
        assert world.ec2.instances[host.instance]["State"]["Name"] == "pending"
        assert all(call["InstanceIds"] is None for call in world.ec2.calls("describe_instances"))
    (sent,) = world.ssm.calls("send_command")
    assert sent == {"DocumentName": "rhi-host-enrol", "InstanceIds": [host.instance]}
    reads = world.ssm.calls("get_command_invocation")
    assert len(reads) == 4
    assert {call["InstanceId"] for call in reads} == {host.instance}
    assert world.sleeps == [1.0, 1.0, 1.0]
    assert (enrolment.ok, enrolment.cause) == (True, None)
    assert (enrolment.key_hash, enrolment.host_key) == (HASH, HOST_KEY)
    # The moment it was sent, the moment of the first read that showed it in progress, and the
    # moment of the read that showed it ended.
    assert (enrolment.sent, enrolment.delivered, enrolment.ended) == (0.0, 2.0, 3.0)
    # Only the standard output was read: the error stream holds anything, and is not looked at.
    assert "StandardOutputContent" in world.ssm.fields
    assert "StandardErrorContent" not in world.ssm.fields

    def ending(answer: Any, wait: float = 10.0) -> tuple[hosts_fixture.Enrolment, World]:
        world = World(programs)
        world.ssm.reads = [answer]
        return enrolled(world, wait), world

    # Anything but exactly the two lines, each ended by one newline, is malformed, and gives neither.
    for output in (
        f"{HASH}\n",
        f"{TWO_LINES}{HOST_KEY}\n",
        f"{HASH[:63]}\n{HOST_KEY}\n",
        f"{HASH.upper()}\n{HOST_KEY}\n",
        f"{HASH}\n{HOST_KEY.replace('ssh-ed25519', 'ssh-rsa')}\n",
        f"{HASH}\n{HOST_KEY} a-comment\n",
        # A body that is no base64, one that is and holds no key, and one written another way.
        f"{HASH}\nssh-ed25519 A\n",
        f"{HASH}\nssh-ed25519 {base64.b64encode(b'no key of a host').decode()}\n",
        f"{HASH}\n{HOST_KEY[:-1]}\n",
        f"{TWO_LINES}\n",
        TWO_LINES[:-1],
        TWO_LINES.replace("\n", "\r\n"),
        f"\n{TWO_LINES}",
        "",
    ):
        enrolment, _ = ending(invocation("Success", code=0, output=output))
        assert enrolment.cause is EnrolCause.MALFORMED, output
        assert (enrolment.ok, enrolment.key_hash, enrolment.host_key) == (False, "", ""), output

    # Each end of an invocation, as its status details give it, and a script that failed, with its
    # exit code, whether the details say so or nothing: the two lines of an invocation that did not
    # end in success are not read. An end is a delivery to the agent only when the read shows one:
    # an execution that timed out, an exit code, or the moment an execution started. The two ends
    # that say the command never reached the agent show none, and neither does a command cancelled
    # or ended otherwise before it ran.
    for answer, cause, exit_code, delivered in (
        (invocation("Failed", "Undeliverable"), EnrolCause.UNDELIVERABLE, None, False),
        (invocation("TimedOut", "Delivery Timed Out"), EnrolCause.DELIVERY_TIMED_OUT, None, False),
        (invocation("TimedOut", "Execution Timed Out", output=TWO_LINES), EnrolCause.EXECUTION_TIMED_OUT, None, True),
        (invocation("Cancelled"), EnrolCause.CANCELLED, None, False),
        (invocation("Cancelled", started=True), EnrolCause.CANCELLED, None, True),
        (invocation("Failed", code=1), EnrolCause.SCRIPT_FAILED, 1, True),
        (invocation("Failed", code=3, output=TWO_LINES), EnrolCause.SCRIPT_FAILED, 3, True),
        (invocation("Failed", "", code=5), EnrolCause.SCRIPT_FAILED, 5, True),
        (invocation("Failed", "Terminated"), EnrolCause.OTHER, None, False),
        (invocation("Failed", "Terminated", code=5), EnrolCause.OTHER, None, True),
        (invocation("TimedOut"), EnrolCause.OTHER, None, False),
        (invocation("TimedOut", started=True), EnrolCause.OTHER, None, True),
    ):
        enrolment, _ = ending(answer)
        assert (enrolment.cause, enrolment.exit_code, enrolment.key_hash) == (cause, exit_code, ""), answer
        assert enrolment.delivered == (enrolment.sent if delivered else None), answer
    # A command cancelled while it was pending was never read delivered.
    world = World(programs)
    world.ssm.reads = [invocation("Pending"), invocation("Cancelled")]
    enrolment = enrolled(world)
    assert (enrolment.cause, enrolment.delivered) == (EnrolCause.CANCELLED, None)
    # A read that showed the invocation in progress showed its delivery, whatever it ended with.
    world = World(programs)
    world.ssm.reads = [
        invocation("Pending"),
        invocation("InProgress", "In Progress"),
        invocation("Failed", "Undeliverable"),
    ]
    enrolment = enrolled(world)
    assert (enrolment.cause, enrolment.sent, enrolment.delivered) == (EnrolCause.UNDELIVERABLE, 0.0, 1.0)

    # No end within the wait: an invocation that is never shown, which is what a read answers at
    # first, one that stays pending or in progress, and reads that fail. Each is read every second
    # until the wait has passed.
    for answer, delivered in (
        (refusal("InvocationDoesNotExist"), False),
        (invocation("Pending"), False),
        (invocation("Delayed"), False),
        (invocation("InProgress", "In Progress"), True),
        (refusal("ThrottlingException"), False),
    ):
        enrolment, world = ending(answer, wait=4.0)
        assert enrolment.cause is EnrolCause.NO_RESULT, answer
        assert world.sleeps == [1.0] * 4, answer
        assert len(world.ssm.calls("get_command_invocation")) == 5, answer
        assert enrolment.delivered == (enrolment.sent if delivered else None), answer

    # The wait is the caller's. No read is started after it: a wait shorter than the second between
    # two reads is one read, whatever the next would have answered. And an answer that comes after
    # it is not taken: here the read itself outlasts the wait.
    world = World(programs)
    world.ssm.reads = [invocation("Pending"), invocation("Success", code=0, output=TWO_LINES)]
    enrolment = enrolled(world, wait=0.25)
    assert (enrolment.cause, enrolment.key_hash, enrolment.host_key) == (EnrolCause.NO_RESULT, "", "")
    assert (len(world.ssm.calls("get_command_invocation")), world.now) == (1, 0.0)

    world = World(programs)
    world.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]
    world.ssm.during["get_command_invocation"] = lambda: world.sleep(5.0)
    enrolment = enrolled(world, wait=4.0)
    assert (enrolment.cause, enrolment.delivered, enrolment.key_hash) == (EnrolCause.NO_RESULT, None, "")

    # Nor is a read started after the wait when the send itself outlasted it, or when a second
    # between two reads lasted longer than a second.
    world = World(programs)
    world.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]
    world.ssm.during["send_command"] = lambda: world.sleep(2.0)
    enrolment = enrolled(world, wait=1.0)
    assert (enrolment.cause, enrolment.sent, enrolment.key_hash) == (EnrolCause.NO_RESULT, 0.0, "")
    assert not world.ssm.calls("get_command_invocation")

    world = World(programs)
    world.ssm.reads = [invocation("Pending"), invocation("Success", code=0, output=TWO_LINES)]
    late = hosts_fixture.Script(
        "S12", session=world, clock=world.clock, sleep=lambda seconds: world.sleep(seconds + 0.1)
    )
    with late as script:
        enrolment = script.enrol(script.launch(), 1.0)
    assert (enrolment.cause, enrolment.key_hash) == (EnrolCause.NO_RESULT, "")
    assert (len(world.ssm.calls("get_command_invocation")), world.now) == (1, 1.1)

    # A send that is refused, because the instance is not one Run Command can reach, and one that
    # fails otherwise: nothing is read.
    for answer, cause in (
        (refusal("InvalidInstanceId"), EnrolCause.SEND_REFUSED),
        (refusal("AccessDeniedException"), EnrolCause.SEND_FAILED),
        (refusal("InternalServerError", 500), EnrolCause.SEND_FAILED),
        (ReadTimeoutError(endpoint_url="https://ssm.example.com"), EnrolCause.SEND_FAILED),
    ):
        world = World(programs)
        world.ssm.sends = [answer]
        enrolment = enrolled(world)
        assert (enrolment.cause, enrolment.delivered) == (cause, None), answer
        assert not world.ssm.calls("get_command_invocation"), answer

    # An attempt is one submission. Through the SDK's own client, a send that Systems Manager took
    # and whose answer was lost is not sent again by the SDK: that would be a second command.
    wire: list[str] = []

    def lost(_transport: object, request: Any) -> NoReturn:
        target = request.headers["X-Amz-Target"]
        wire.append(target.decode() if isinstance(target, bytes) else target)
        raise ReadTimeoutError(endpoint_url="https://ssm.example.com")

    monkeypatch.setattr(URLLib3Session, "send", lost)
    sdk = Session().create_client("ssm", region_name=REGION, config=Config(signature_version=UNSIGNED))
    world = World(programs)
    world.ssm.meta, world.ssm.send_command = sdk.meta, sdk.send_command
    assert enrolled(world).cause is EnrolCause.SEND_FAILED
    assert wire == ["AmazonSSM.SendCommand"]

    # A read is one request too. The SDK knows nothing of the wait and would read again by itself
    # after a read that failed: here each read is lost, and the only reads are the module's, a
    # second apart within the wait, and none once a read has outlasted it.
    monkeypatch.setattr("botocore.endpoint.time.sleep", lambda _seconds: None)
    for taking, wait, reads in ((0.0, 4.0, 5), (2.0, 1.0, 1)):
        wire.clear()
        sdk = Session().create_client("ssm", region_name=REGION, config=Config(signature_version=UNSIGNED))
        world = World(programs)
        world.ssm.meta = sdk.meta
        world.ssm.send_command = lambda **_: {"Command": {"CommandId": hashlib.sha256(b"a command").hexdigest()[:36]}}
        world.ssm.get_command_invocation = sdk.get_command_invocation
        monkeypatch.setattr(URLLib3Session, "send", lambda *request, w=world, t=taking: (w.sleep(t), lost(*request)))
        enrolment = enrolled(world, wait=wait)
        assert enrolment.cause is EnrolCause.NO_RESULT
        assert wire == ["AmazonSSM.GetCommandInvocation"] * reads
        assert world.now == max(taking, wait)


def test_an_attempt_that_gives_a_read_its_seconds_ends_within_its_wait(
    programs: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def attempt(
        wait: float, slow_from: float = math.inf, ends_at: float = math.inf
    ) -> tuple[hosts_fixture.Enrolment, World, dict[float, float]]:
        """An attempt read for `wait` seconds, each read given ten, of an invocation that is pending
        until `ends_at`: a read that starts at `slow_from` or later takes six seconds. The seconds
        each read was given, by the moment it started. A read is waited for on the test's clock,
        and left as the module leaves one that has not answered within its seconds."""
        world, given = World(programs), {}
        read = world.ssm.get_command_invocation

        def answer(**asked: Any) -> dict[str, Any]:
            ended = invocation("Success", code=0, output=TWO_LINES) if world.now >= ends_at else invocation("Pending")
            world.ssm.reads = [ended]
            return read(**asked)

        def waited(call: Any, seconds: float) -> Any:
            given[world.now] = seconds
            takes = 6.0 if world.now >= slow_from else 0.0
            if takes > seconds:
                world.sleep(seconds)
                raise TimeoutError
            world.sleep(takes)
            return call()

        with monkeypatch.context() as patched, world.script() as script:
            patched.setattr(world.ssm, "get_command_invocation", answer)
            patched.setattr(hosts_fixture, "answered_within", waited)
            return script.enrol(script.launch(), wait, read_within=10.0), world, given

    # The attempt reads until its wait's end: a read is given its ten seconds, or what is left of
    # the wait when that is less, so a read that takes six seconds cannot carry the attempt past
    # its two minutes. The caller's next step begins by then.
    enrolment, world, given = attempt(120.0, slow_from=105.0)
    assert (enrolment.cause, world.now) == (EnrolCause.NO_RESULT, 120.0)
    assert (given[0.0], given[105.0], given[112.0], given[119.0]) == (10.0, 10.0, 8.0, 1.0)
    assert all(0.0 < seconds <= min(10.0, 120.0 - started) for started, seconds in given.items())
    assert "enrol: no_result in 120.0 s (TimeoutError)" in said(capfd, world)
    # An invocation that ends five seconds before the wait does is read then, and taken.
    enrolment, world, given = attempt(120.0, ends_at=115.0)
    assert (enrolment.cause, enrolment.host_key, world.now, given[115.0]) == (None, HOST_KEY, 115.0, 5.0)
    # So is one that a slow read shows within the seconds it was given.
    enrolment, world, given = attempt(120.0, slow_from=112.0, ends_at=115.0)
    assert (enrolment.cause, world.now, given[112.0]) == (None, 118.0, 8.0)
    # A wait shorter than a read's seconds is read all the same, for the seconds it has.
    enrolment, world, given = attempt(4.0, ends_at=0.0)
    assert (enrolment.cause, enrolment.host_key, given) == (None, HOST_KEY, {0.0: 4.0})
    # Without those seconds a read starts until the wait's end, as before.
    world = World(programs)
    world.ssm.reads = [invocation("Pending")]
    with world.script() as script:
        assert script.enrol(script.launch(), 120.0).cause is EnrolCause.NO_RESULT
    assert world.now == 120.0

    # A read that does not answer is left after its seconds, the machine's own, and is a read that
    # failed: the attempt goes on to its next read and ends within its wait.
    world, released = World(programs), threading.Event()

    def hung(**_asked: Any) -> NoReturn:
        released.wait(30.0)
        raise AssertionError("the read was waited for")

    monkeypatch.setattr(world.ssm, "get_command_invocation", hung)
    began, others = time.monotonic(), set(threading.enumerate())
    with world.script() as script:
        enrolment = script.enrol(script.launch(), 2.0, read_within=0.05)
    released.set()
    # The reads that were left end now: none is still running when the next test begins.
    for left in set(threading.enumerate()) - others:
        left.join(30.0)
    assert enrolment.cause is EnrolCause.NO_RESULT
    assert time.monotonic() - began < 10.0
    assert "enrol: no_result in 2.0 s (TimeoutError)" in said(capfd, world)


def test_a_call_that_does_not_answer_is_left_when_its_seconds_are_over(
    programs: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    # A script whose launch has a deadline gives each call its seconds, the machine's own: one that
    # does not answer is left when they have passed, and is a call that failed.
    released, others = threading.Event(), set(threading.enumerate())

    def hung(**_asked: Any) -> NoReturn:
        released.wait(30.0)
        raise AssertionError("the call was waited for")

    def world_with(client: str, operation: str) -> World:
        world = World(programs)
        world.ssm.reads = [invocation("Success", code=0, output=TWO_LINES)]
        monkeypatch.setattr(getattr(world, client), operation, hung)
        return world

    began = time.monotonic()
    # The send of an attempt, which then ends with `send_failed`.
    world = world_with("ssm", "send_command")
    with world.script() as script:
        enrolment = script.enrol(script.launch(), 2.0, send_within=0.05)
    assert (enrolment.cause, enrolment.delivered) == (EnrolCause.SEND_FAILED, None)
    assert "enrol: send_failed in 0.0 s (TimeoutError)" in said(capfd, world)
    # The push of a connection's key, and its request for a session: nothing more of it is started.
    # The connection's seconds are also those of what answers before the call that does not: the
    # making of the pair, by a program that takes more than 0.05 seconds to start on a machine
    # whose cores are all busy, and the push before the request. Hence a second, not 0.05.
    for client, operation, asked in (("connect", "send_ssh_public_key", 0), ("ssm", "start_session", 1)):
        world = world_with(client, operation)
        with world.script() as script:
            connection = script.ssh(script.launch(), HOST_KEY, "true", timeout=1.0)
        assert (connection.outcome, connection.opened) == (Outcome.NOT_CONNECTED, None)
        assert len(world.connect.pushed) == asked and not world.seen("ssh")
        assert "connect: not_connected in 0.0 s (TimeoutError)" in said(capfd, world)
    # A read of an instance's state: the wait for a running instance ends by its seconds.
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        monkeypatch.setattr(world.ec2, "describe_instances", hung)
        with pytest.raises(LaunchEnded) as ended:
            script.wait_running(host, 2.0, read_within=0.05)
        assert (ended.value.cause, world.now) == (Cause.LAUNCH_FAILED, 2.0)
        monkeypatch.undo()
    assert not world.ec2.alive()
    assert "running: launch_failed in 2.0 s (TimeoutError)" in said(capfd, world)
    assert time.monotonic() - began < 10.0
    released.set()
    # The calls that were left end now: none is still running when the next test begins.
    for left in set(threading.enumerate()) - others:
        left.join(30.0)


def test_the_instance_of_a_launch_call_that_was_left_is_looked_for_after_the_call_ended(
    programs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A launch with a deadline leaves a call that has not answered, and ends. EC2 takes that call
    # 100 seconds later, and shows the instance it started 110 seconds after that: outside the
    # grace counted from the moment the call was left, and inside the one counted from its end.
    world, released, others = World(programs), threading.Event(), set(threading.enumerate())
    world.ec2.shown_after, world.ec2.reads_before_terminated = 110.0, 0
    launch = world.ec2.run_instances

    def hung(**asked: Any) -> dict[str, Any]:
        released.wait(30.0)
        return launch(**asked)

    def sleep(seconds: float) -> None:
        world.sleep(seconds)
        if world.now >= 100.0 and not released.is_set():
            released.set()
            for left in set(threading.enumerate()) - others:
                left.join(30.0)

    monkeypatch.setattr(world.ec2, "run_instances", hung)
    with hosts_fixture.Script("S12", session=world, clock=world.clock, sleep=sleep) as script:
        with pytest.raises(LaunchEnded) as ended:
            script.launch(within=0.25)
        assert (ended.value.cause, world.now) == (Cause.LAUNCH_FAILED, 0.0)
        # The ending looks until it finds the instance, by its launch ID, and ends it.
        assert script.end_hosts()
        assert 210.0 <= world.now < 220.0
    assert len(world.ec2.instances) == 1 and not world.ec2.alive()

    # A signal during such a call ends the script's wait, and the call goes on in its thread: EC2
    # takes it as late and shows its instance as late, and the block's end still finds and ends it.
    world, released, others = World(programs), threading.Event(), set(threading.enumerate())
    world.ec2.shown_after = 110.0
    launch = world.ec2.run_instances

    def cut(**asked: Any) -> dict[str, Any]:
        os.kill(os.getpid(), signal.SIGINT)
        return hung(**asked)

    monkeypatch.setattr(world.ec2, "run_instances", cut)
    script = hosts_fixture.Script("S12", session=world, clock=world.clock, sleep=sleep)
    with pytest.raises(Interrupted), script:
        script.launch(within=600.0)
    assert 210.0 <= world.now < 220.0 and script.left == 0
    assert len(world.ec2.instances) == 1 and not world.ec2.alive()

    # A launch whose seconds are over makes no call: nothing was started, and nothing is looked for.
    world = World(programs)
    with world.script() as script:
        with pytest.raises(LaunchEnded) as ended:
            script.launch(within=0.0)
        assert ended.value.cause is Cause.LAUNCH_FAILED
        assert script.end_hosts() and world.now == 0.0
    assert not world.ec2.calls("run_instances")


def test_a_read_that_was_left_logs_nothing_when_it_ends(programs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A read that an attempt left is still the SDK's: it signs with the session's token and reads
    # the two lines whenever it ends, after the script's block too, and the SDK logs both. Here
    # each read waits, before it is signed, until the block has ended.
    world, released, carried = World(programs), threading.Event(), []
    session = Session()
    session.set_credentials("a-stand-in-key", "a-stand-in-for-what-signs", TOKEN)
    # The stand-ins' IDs are not AWS's: the SDK is not asked to check their form.
    sdk = session.create_client("ssm", region_name=REGION, config=Config(parameter_validation=False))
    sdk.meta.events.register("before-sign.ssm.GetCommandInvocation", lambda **_: released.wait(30.0))

    def answer(_transport: object, request: Any) -> AWSResponse:
        carried.append(request.headers["X-Amz-Security-Token"])
        ended = json.dumps(invocation("Success", code=0, output=TWO_LINES))
        return AWSResponse(request.url, 200, {}, Body(ended.encode()))

    monkeypatch.setattr(URLLib3Session, "send", answer)
    monkeypatch.setattr(world.ssm, "get_command_invocation", sdk.get_command_invocation)
    logged = StringIO()
    handler, sdk_logger = logging.StreamHandler(logged), logging.getLogger("botocore")
    level = sdk_logger.level
    sdk_logger.setLevel(logging.DEBUG)
    sdk_logger.addHandler(handler)
    others = set(threading.enumerate())
    try:
        with world.script() as script:
            enrolment = script.enrol(script.launch(), 2.0, read_within=0.05)
        assert enrolment.cause is EnrolCause.NO_RESULT
        assert not carried, "no read was signed or answered inside the block"
        left = set(threading.enumerate()) - others
        released.set()
        for read in left:
            read.join(30.0)
        sdk_logger.debug("a line of the script's own, after the reads")
    finally:
        sdk_logger.removeHandler(handler)
        sdk_logger.setLevel(level)
    # Each read left was signed as the session and answered with the two lines, and nothing of it
    # was logged. Once the last has ended, logging is as the script had it.
    assert len(left) == len(carried) == 2
    assert {token.decode() if isinstance(token, bytes) else token for token in carried} == {TOKEN}
    assert logged.getvalue().splitlines() == ["a line of the script's own, after the reads"]


def options_of(arguments: list[str]) -> dict[str, str]:
    """The options of an `ssh` command line, each given once as `-o name=value`."""
    given = [word.split("=", 1) for flag, word in itertools.pairwise(arguments) if flag == "-o"]
    assert len({name for name, _ in given}) == len(given), "an option is given once"
    return {name: value for name, value in given}


def test_the_connection(programs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RHI_TEST_OWN", "the process's own environment")
    # A credential the machine's environment holds, as the owner's does.
    monkeypatch.setenv("AWS_SESSION_TOKEN", TOKEN)
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        # The session is opened at 7 seconds on the script's clock, and `ssh` ends later.
        world.ssm.during["start_session"] = lambda: world.sleep(7.0)
        world.now = 100.0
        connection = script.ssh(host, HOST_KEY, "-v uname")
        folder = script.folder
        assert folder is not None
    assert (connection.outcome, connection.status, connection.output) == (Outcome.RAN, 0, OUTPUT.encode())
    # `ssh` ended then, by the script's clock, which the stand-in for `ssh` does not move.
    assert (connection.opened, connection.ended) == (107.0, 107.0)

    # The command line of `ssh`: no configuration file, batch mode, one identity, no shared
    # connection, and a known-hosts file of the folder that holds the enrolment's key and no other.
    (ssh,) = world.seen("ssh")
    arguments, options = ssh["arguments"], options_of(ssh["arguments"])
    assert arguments[:2] == ["-F", "none"]
    assert arguments[-3:] == ["rhi-host", "--", "-v uname"]
    # One identity, the option's, and one known-hosts file, each as `ssh` read its option.
    assert "-i" not in arguments
    (identity,), (known_hosts,) = map(Path, ssh["identities"]), map(Path, ssh["known_hosts_files"])
    assert (options["BatchMode"], options["IdentitiesOnly"], options["IdentityAgent"]) == ("yes", "yes", "none")
    assert (options["ControlMaster"], options["ControlPath"]) == ("no", "none")
    assert (options["StrictHostKeyChecking"], options["HostKeyAlias"], options["User"]) == ("yes", "rhi-host", "ubuntu")
    assert options["GlobalKnownHostsFile"] == os.devnull
    assert identity.parent == known_hosts.parent == folder
    assert "KnownHostsCommand" not in options
    assert ssh["known_hosts"] == f"rhi-host {HOST_KEY}\n"

    # The pair is one `ssh-keygen` made, of type ed25519 and with no passphrase, and its public half
    # is what was pushed, for the user `ubuntu`.
    (keygen,) = world.seen("ssh-keygen")
    made = dict(zip(keygen["arguments"][1::2], keygen["arguments"][2::2], strict=False))
    assert (made["-t"], made["-N"], made["-f"]) == ("ed25519", "", str(identity))
    assert ssh["offered"] == f"ssh-ed25519 {PAIR}"
    assert world.connect.pushed == [
        {"InstanceId": host.instance, "InstanceOSUser": "ubuntu", "SSHPublicKey": ssh["offered"]}
    ]

    # The session is opened by the owner's client, with AWS's document and port 22 named in the
    # call, and the plugin is started with it as `ssh`'s proxy command, in the process's environment.
    assert world.ssm.calls("start_session") == [
        {"Target": host.instance, "DocumentName": "AWS-StartSSHSession", "Parameters": {"portNumber": ["22"]}}
    ]
    (plugin,) = world.seen(hosts_fixture.PLUGIN)
    assert plugin["arguments"] == ["AWS_SSM_START_SESSION_RESPONSE", REGION, "StartSession"]
    assert plugin["environment"]["RHI_TEST_OWN"] == "the process's own environment"
    # The session is a credential: the plugin reads it from the variable of its environment that its
    # first argument names, and nothing of it is on a command line, which any local user can read,
    # `ssh`'s or the plugin's. The process's own environment does not gain it.
    assert json.loads(plugin["session"]) == SESSION
    started = [
        word for program in ("ssh", "ssh-keygen", hosts_fixture.PLUGIN) for word in world.seen(program)[0]["arguments"]
    ]
    assert not [word for word in started for held in SESSION.values() if held in word]
    assert "AWS_SSM_START_SESSION_RESPONSE" not in os.environ
    # What the stand-ins recorded holds nothing else of the machine's environment.
    assert not [record for record in world.state.iterdir() if TOKEN.encode() in record.read_bytes()]

    # A caller gives another client, another document with its parameters, and another environment:
    # the owner's client then opens nothing.
    for parameters, asked in (({}, {}), ({"portNumber": ["2222"]}, {"Parameters": {"portNumber": ["2222"]}})):
        world = World(programs)
        other = Ssm()
        other.meta.region_name = "xx-elsewhere-1"
        other.session = {name: f"another-{value}" for name, value in SESSION.items()}
        given = {"PATH": os.environ["PATH"], "RHI_TEST_GIVEN": "what the caller gave"}
        with world.script() as script:
            host = script.launch()
            connection = script.ssh(
                host, HOST_KEY, "true", ssm=other, document="rhi-host-ssh", parameters=parameters, environment=given
            )
        assert connection.outcome is Outcome.RAN
        assert other.calls("start_session") == [{"Target": host.instance, "DocumentName": "rhi-host-ssh"} | asked]
        assert not world.ssm.calls("start_session")
        (plugin,) = world.seen(hosts_fixture.PLUGIN)
        assert json.loads(plugin["session"]) == other.session
        assert plugin["arguments"][1:] == ["xx-elsewhere-1", "StartSession"]
        assert plugin["environment"]["RHI_TEST_GIVEN"] == "what the caller gave"
        assert "RHI_TEST_OWN" not in plugin["environment"]
        assert "RHI_TEST_OWN" not in world.seen("ssh")[0]["environment"]

    # The four outcomes, from what `ssh` and the plugin wrote and how `ssh` ended. A command that
    # fails ran, and gives its status. A host that no longer admits the key pushed, as after its 60
    # seconds, refused it. A host that presents another key than the enrolment's has changed. A
    # plugin that relays nothing connected nothing.
    def outcome(change: Any) -> hosts_fixture.Connection:
        world = World(programs)
        change(world)
        with world.script() as script:
            return script.ssh(script.launch(), HOST_KEY, "true")

    failed = outcome(lambda world: world.set(status=3))
    assert (failed.outcome, failed.status, failed.output) == (Outcome.RAN, 3, OUTPUT.encode())
    for change, ended in (
        (lambda world: setattr(world.connect, "admits", False), Outcome.KEY_REFUSED),
        (lambda world: world.set(key=OTHER_KEY), Outcome.HOST_KEY_CHANGED),
        (lambda world: world.set(relays=False), Outcome.NOT_CONNECTED),
        # A command that wrote the same words as `ssh` does ran, whatever it ended with, 255
        # included, and its status and its output are the caller's: `ssh` wrote before it that the
        # host admitted the key and started the command.
        (lambda world: world.set(errors="Permission denied (publickey).", status=1), Outcome.RAN),
        (lambda world: world.set(errors="Permission denied (publickey).", status=255), Outcome.RAN),
        (lambda world: world.set(errors="Host key verification failed.\r\n", status=255), Outcome.RAN),
        (lambda world: world.set(errors="exec request failed on channel 0\n", status=255), Outcome.RAN),
        (lambda world: world.set(errors="channel 0: open failed: connect failed: refused\n", status=255), Outcome.RAN),
        # A host that admitted the key and then refused the channel, or to start the command, ran
        # nothing, and neither did one whose connection ended before the command started: that is
        # no `ran`, whatever `ssh` wrote of it.
        (lambda world: world.set(refuses="exec request failed on channel 0"), Outcome.NOT_CONNECTED),
        (lambda world: world.set(refuses="channel 0: open failed: connect failed: refused"), Outcome.NOT_CONNECTED),
        (lambda world: world.set(refuses="Connection to rhi-host closed by remote host."), Outcome.NOT_CONNECTED),
        (lambda world: world.set(refuses=""), Outcome.RAN),
    ):
        connection = outcome(change)
        assert connection.outcome is ended
        # Each had its key pushed and its session opened, whatever came of `ssh`.
        assert connection.opened == 0.0
        if ended is Outcome.RAN:
            assert (connection.status, connection.output) == (connection.status or 0, OUTPUT.encode())
        else:
            assert (connection.status, connection.output) == (None, b"")
    # A command that exits with 255, the status `ssh` gives its own errors, gave that status.
    assert outcome(lambda world: world.set(errors="exec request failed on channel 0\n", status=255)).status == 255

    # A push or an opening that fails connected nothing, and `ssh` is not started.
    for change in (
        lambda world: world.connect.answers.append(refusal("AuthException", 403)),
        lambda world: setattr(world.ssm, "opening", refusal("TargetNotConnected")),
    ):
        world = World(programs)
        change(world)
        with world.script() as script:
            connection = script.ssh(script.launch(), HOST_KEY, "true")
        assert (connection.outcome, connection.opened) == (Outcome.NOT_CONNECTED, None)
        assert not world.seen("ssh")

    # A script with a deadline gives the connection its seconds: an `ssh` that has not ended when
    # they have passed is killed, which connected nothing, and its session was opened. Here the
    # machine's own clock, and an `ssh` that would take a minute.
    world = World(programs)
    started = world.state / "ssh-started"
    slow = f"#!/bin/sh\n: > '{started}'\nexec '{sys.executable}' -I -S -c 'import time; time.sleep(60)'\n"
    (programs / "ssh").write_text(slow)
    with hosts_fixture.Script("S12", session=world) as script:
        host, before = script.launch(), time.monotonic()
        connection = script.ssh(host, HOST_KEY, "true", timeout=1.0)
        assert 1.0 <= time.monotonic() - before < 10.0
    assert started.exists()
    assert (connection.outcome, connection.status, connection.output) == (Outcome.NOT_CONNECTED, None, b"")
    assert connection.opened is not None and before <= connection.opened < before + 1.0
    assert connection.ended is None
    # Seconds that are over before the session is opened start no `ssh`.
    world = World(programs)
    world.ssm.during["start_session"] = lambda: world.sleep(7.0)
    with world.script() as script:
        connection = script.ssh(script.launch(), HOST_KEY, "true", timeout=5.0)
    assert (connection.outcome, connection.opened) == (Outcome.NOT_CONNECTED, 7.0)
    assert not world.seen("ssh")
    # The session is opened when the call answers, here at 7 seconds: the machine's own work after
    # it, four seconds over the proxy command, is not in that moment, and is taken off the seconds
    # `ssh` is given, so a connection whose seconds that work took starts no `ssh`.
    world = World(programs)
    world.ssm.during["start_session"] = lambda: world.sleep(7.0)
    proxy_command = hosts_fixture.proxy_command

    def slow_proxy(region: str) -> str:
        world.sleep(4.0)
        return proxy_command(region)

    with monkeypatch.context() as patch, world.script() as script:
        patch.setattr(hosts_fixture, "proxy_command", slow_proxy)
        host = script.launch()
        connection = script.ssh(host, HOST_KEY, "true")
        late = script.ssh(host, HOST_KEY, "true", timeout=3.0)
    assert (connection.outcome, connection.opened, connection.ended) == (Outcome.RAN, 7.0, 11.0)
    assert (late.outcome, late.opened, late.ended) == (Outcome.NOT_CONNECTED, 11.0, None)
    assert len(world.seen("ssh")) == 1
    # Nor is a session asked for once they are over: here the push of the key took them.
    world = World(programs)
    push = world.connect.send_ssh_public_key

    def slow_push(**asked: Any) -> dict[str, Any]:
        world.sleep(7.0)
        return push(**asked)

    monkeypatch.setattr(world.connect, "send_ssh_public_key", slow_push)
    with world.script() as script:
        connection = script.ssh(script.launch(), HOST_KEY, "true", timeout=5.0)
    assert (connection.outcome, connection.opened) == (Outcome.NOT_CONNECTED, None)
    assert len(world.connect.pushed) == 1
    assert not world.ssm.calls("start_session") and not world.seen("ssh")

    # Each connection has a pair and a known-hosts file of its own, in the one folder, and a key
    # that is not one an enrolment read is no host's.
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        script.ssh(host, HOST_KEY, "true")
        script.ssh(host, HOST_KEY, "true")
        with pytest.raises(ValueError, match="enrolment"):
            script.ssh(host, f"{HOST_KEY}\nrhi-host {OTHER_KEY}", "true")
    (first,), (second,) = (map(Path, seen["known_hosts_files"]) for seen in world.seen("ssh"))
    assert first != second
    assert first.parent == second.parent
    assert len({push["InstanceId"] for push in world.connect.pushed}) == 1
    assert len(world.connect.pushed) == 2

    # A temporary folder whose path holds what `ssh` reads as its own in an option that names files,
    # a space, a quote, a backslash, `%` and a variable of its environment: the known-hosts file
    # and the identity are still each the one file of the folder.
    monkeypatch.setenv("RHI_TEST_ELSEWHERE", str(tmp_path / "elsewhere"))
    odd = tmp_path / 'a  folder "of" the\\ owner\'s %h 100% ${RHI_TEST_ELSEWHERE} ${RHI_TEST_UNSET}'
    odd.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(odd))
    world = World(programs)
    with world.script() as script:
        connection = script.ssh(script.launch(), HOST_KEY, "true")
        folder = script.folder
        assert folder is not None
        assert folder.parent == odd
    assert connection.outcome is Outcome.RAN
    (ssh,) = world.seen("ssh")
    assert ssh["known_hosts_files"] == [str(folder / "known-hosts-1")]
    assert ssh["identities"] == [str(folder / "key-1")]

    # An `ssh` that does not know the option `KnownHostsCommand`, as OpenSSH before 8.5: a
    # connection needs none of it, and a script is not refused for it.
    world = World(programs)
    world.set(knows_command=False)
    with world.script() as script:
        assert script.ssh(script.launch(), HOST_KEY, "true").outcome is Outcome.RAN


def test_a_connection_taken_apart(programs: Path, capfd: pytest.CaptureFixture[str]) -> None:
    # A spike that asks what each act of a connection does takes them apart: two pairs, one of them
    # pushed, and three logins. The host admits the pair that was pushed, refuses the one that never
    # was, and refuses the first once it no longer holds it, as after its 60 seconds.
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        pushed = script.key_pair()
        world.set(pair=a_key("a pair that is never pushed").split()[1])
        other = script.key_pair()
        folder = script.folder
        assert pushed is not None
        assert other is not None
        assert folder is not None
        assert PAIR not in repr(pushed)
        assert script.push(host, pushed)
        first = script.login(host, HOST_KEY, pushed, "true")
        never = script.login(host, HOST_KEY, other, "true")
        world.set(admitted=[])
        later = script.login(host, HOST_KEY, pushed, "true")
        with pytest.raises(ValueError, match="enrolment"):
            script.login(host, f"{HOST_KEY}\nrhi-host {OTHER_KEY}", pushed, "true")
        # The folder holds the two pairs and nothing else: a login wrote the host's key to no file.
        assert sorted(held.name for held in folder.iterdir()) == ["key-1", "key-1.pub", "key-2", "key-2.pub"]
        assert not [held for held in world.temporary.rglob("*") if held.is_file() and HOST_KEY in held.read_text()]
    assert [each.outcome for each in (first, never, later)] == [Outcome.RAN, Outcome.KEY_REFUSED, Outcome.KEY_REFUSED]
    # One push, of the first pair's public half. A login pushes nothing: it offers the pair it was
    # given, through a session of its own, and trusts the enrolment's key, which is in no file.
    assert world.connect.pushed == [
        {"InstanceId": host.instance, "InstanceOSUser": "ubuntu", "SSHPublicKey": f"ssh-ed25519 {PAIR}"}
    ]
    logins = world.seen("ssh")
    assert [seen["identities"] for seen in logins] == [[str(folder / f"key-{pair}")] for pair in (1, 2, 1)]
    assert [seen["known_hosts_files"] for seen in logins] == [[os.devnull]] * 3
    assert {seen["known_hosts"] for seen in logins} == {f"rhi-host {HOST_KEY}\n"}
    assert len(world.ssm.calls("start_session")) == len(world.seen(hosts_fixture.PLUGIN)) == 3
    assert len(world.seen("ssh-keygen")) == 2
    assert [line.partition(" in ")[0] for line in said(capfd, world)][3:] == [
        "launch: ok",
        "push: ok",
        "connect: ran",
        "connect: key_refused",
        "connect: key_refused",
        "hosts: 1 ended",
    ]

    # A push that Instance Connect does not take is said so, by the name of the SDK's error alone.
    world = World(programs)
    world.connect.answers.append(refusal("AuthException", 403))
    with world.script() as script:
        host = script.launch()
        pair = script.key_pair()
        assert pair is not None
        assert not script.push(host, pair)
    assert "push: not_pushed in 0.0 s (ClientError)" in said(capfd, world)

    # A spike whose logins keep the host's key in memory asks, before it launches, whether its
    # `ssh` knows the option that takes it: one that does not is refused with a sentence of its own.
    world = World(programs)
    with world.script() as script:
        script.require_keys_in_memory()
    world = World(programs)
    world.set(knows_command=False)
    with pytest.raises(Refused) as old, world.script() as script:
        script.require_keys_in_memory()
    assert old.value.refusal is Refusal.OLD_SSH
    assert not world.ec2.calls("run_instances")
    assert said(capfd, world)[-3:-1] == ["machine: refused in 0.0 s", Refusal.OLD_SSH.value]


def test_a_login_starts_ssh_at_its_moment(programs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def login(
        opens_in: float, ahead: float, finds_in: float = 0.0
    ) -> tuple[hosts_fixture.Connection, float, list[float]]:
        """A login asked `ahead` seconds before its moment, whose session takes `opens_in` seconds
        to open and whose `ssh` takes `finds_in` seconds to find on the `PATH`: the connection, the
        moment, and the moments at which `ssh` was started."""
        world, started, run, find = World(programs), [], subprocess.run, shutil.which

        def which(name: str, *more: Any, **named: Any) -> str | None:
            if name == "ssh":
                world.sleep(finds_in)
            return find(name, *more, **named)

        def ssh(arguments: list[str], **given: Any) -> Any:
            if Path(arguments[0]).name == "ssh":
                assert len(world.ssm.calls("start_session")) == 1, "the session is open when ssh starts"
                started.append(world.now)
            return run(arguments, **given)

        monkeypatch.setattr(subprocess, "run", ssh)
        with world.script() as script:
            host = script.launch()
            pair = script.key_pair()
            assert pair is not None
            assert script.push(host, pair)
            world.sleep(60.0)
            world.ssm.during["start_session"] = lambda: world.sleep(opens_in)
            at = world.now + ahead
            with monkeypatch.context() as patched:
                patched.setattr(shutil, "which", which)
                connection = script.login(host, HOST_KEY, pair, "true", at=at)
        return connection, at, started

    # The session is opened at once, however long that takes, and `ssh` started at the moment given,
    # not before and not after: the connection holds the moment it was.
    connection, at, started = login(opens_in=9.0, ahead=10.0)
    assert connection.outcome is Outcome.RAN
    assert started == [at] == [connection.began]
    # A session that took longer to open than the caller allowed: `ssh` starts once it is open, and
    # the connection tells the caller how late.
    connection, at, started = login(opens_in=9.0, ahead=5.0)
    assert started == [at + 4.0] == [connection.began]
    # What `ssh` is started with is made ready before its moment, the program found on the `PATH`
    # included: a search that takes nine seconds does not make `ssh` late, and one that takes
    # longer than the caller allowed is in the moment the connection holds, which is the start's.
    connection, at, started = login(opens_in=0.0, ahead=10.0, finds_in=9.0)
    assert connection.outcome is Outcome.RAN
    assert started == [at] == [connection.began]
    connection, at, started = login(opens_in=0.0, ahead=5.0, finds_in=9.0)
    assert started == [at + 4.0] == [connection.began]
    # A login with no moment starts `ssh` as soon as its session is open.
    world = World(programs)
    with world.script() as script:
        host, pair = script.launch(), script.key_pair()
        assert pair is not None
        world.sleep(7.0)
        assert script.login(host, HOST_KEY, pair, "true").began == 7.0
        # One whose session could not be opened started no `ssh`.
        world.ssm.opening = refusal("TargetNotConnected")
        connection = script.login(host, HOST_KEY, pair, "true", at=world.now + 5.0)
    assert (connection.outcome, connection.began) == (Outcome.NOT_CONNECTED, None)
    assert world.now == 7.0


def test_a_host_is_waited_for_until_it_is_reported_terminated(programs: Path, capfd: pytest.CaptureFixture[str]) -> None:
    def state(world: World, host: hosts_fixture.Host) -> str:
        return world.ec2.instances[host.instance]["State"]["Name"]

    # A termination that EC2 took leaves the instance shutting down: the wait reads its state every
    # second until EC2 reports it terminated.
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        assert script.terminate(host.instance)
        assert state(world, host) == "shutting-down"
        assert script.wait_terminated(host)
        assert state(world, host) == "terminated"
        assert world.sleeps == [1.0, 1.0]
    assert "terminated: ok in 2.0 s" in said(capfd, world)

    # An instance that EC2 does not report terminated within the wait is not one that is.
    world = World(programs)
    world.ec2.reads_before_terminated = 10**6
    with world.script() as script:
        host = script.launch()
        script.terminate(host.instance)
        assert not script.wait_terminated(host, 30.0)
        assert world.now == 30.0
        assert state(world, host) == "shutting-down"
    assert "terminated: not_confirmed in 30.0 s" in said(capfd, world)


def test_nothing_of_an_enrolment_or_a_connection_is_printed(
    programs: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def folders(world: World) -> list[Path]:
        return list(world.temporary.iterdir())

    # An enrolment and a connection by a spike's script. While it runs, the key pairs and the
    # known-hosts file are in one folder that only the owner can read; afterwards it is gone. What
    # an enrolment and a connection return does not show what they hold.
    world = World(programs)
    with world.script() as script:
        host = script.launch()
        assert script.folder is None, "the folder is made when a connection first needs it"
        enrolment = script.enrol(host, 10.0)
        connection = script.ssh(host, enrolment.host_key, "true")
        script.ssh(host, enrolment.host_key, "true")
        (folder,) = folders(world)
        assert folder == script.folder
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert len(list(folder.iterdir())) == 6, "two pairs and two known-hosts files"
    assert connection.output == OUTPUT.encode()
    assert not [held for held in (HASH, HOST_KEY) if held in repr(enrolment)]
    assert OUTPUT.strip() not in repr(connection)
    assert not folders(world)
    assert [line.partition(" in ")[0] for line in said(capfd, world)] == [
        "machine: ok",
        "fixture: ok",
        "earlier hosts: 0 ended",
        "launch: ok",
        "enrol: ok",
        "connect: ran",
        "connect: ran",
        "hosts: 1 ended",
    ]

    # Run alone: each step with its outcome and its seconds, in order, and the host terminated.
    world = World(programs)
    assert world.main() == 0
    assert not world.ec2.alive()
    assert not folders(world)
    assert said(capfd, world) == [
        "machine: ok in 0.0 s",
        "fixture: ok in 0.0 s",
        "earlier hosts: 0 ended in 0.0 s",
        "launch: ok in 0.0 s",
        "running: ok in 2.0 s",
        "enrol: ok in 3.0 s",
        "connect: ran in 0.0 s",
        "hosts: 1 ended in 0.0 s",
        hosts_fixture.READY,
    ]

    # A host that has just started running is not one Run Command can reach yet: the check sends
    # again, a line for each attempt, and gives up after a time.
    world = World(programs)
    world.ssm.sends = [refusal("InvalidInstanceId")] * 2
    assert world.main() == 0
    lines = said(capfd, world)
    assert lines[5:8] == ["enrol: send_refused in 0.0 s (ClientError)"] * 2 + ["enrol: ok in 3.0 s"]
    assert world.sleeps.count(hosts_fixture.ENROL_EVERY) == 2

    world = World(programs)
    world.ssm.sends = [refusal("InvalidInstanceId")] * 10**3
    assert world.main() == 1
    lines = said(capfd, world)
    assert lines[-2:] == ["enrol: send_refused in 0.0 s (ClientError)", "hosts: 1 ended in 0.0 s"]
    assert hosts_fixture.REGISTER_TIMEOUT <= world.now < 2 * hosts_fixture.REGISTER_TIMEOUT
    assert not world.ec2.alive()

    # Failures, whose answers carry a hash, a host key, a session, the service's message and the
    # error streams of the program, of the plugin and of `ssh`: the step, its outcome and the class
    # name of an error of the SDK, the check failed, the host ended and the folder gone.
    for change, step in (
        (
            lambda world: world.ssm.sends.append(refusal("AccessDeniedException", 403)),
            "enrol: send_failed in 0.0 s (ClientError)",
        ),
        (
            lambda world: setattr(world.ssm, "reads", [invocation("Failed", code=1, output=TWO_LINES)]),
            "enrol: script_failed in 0.0 s",
        ),
        (lambda world: setattr(world.ssm, "reads", [invocation("Success", output=HASH)]), "enrol: malformed in 0.0 s"),
        (
            lambda world: setattr(world.ssm, "reads", [refusal("ThrottlingException")]),
            "enrol: no_result in 75.0 s (ClientError)",
        ),
        # An invocation that is never shown is no error of a read: the step names none.
        (
            lambda world: setattr(world.ssm, "reads", [refusal("InvocationDoesNotExist")]),
            "enrol: no_result in 75.0 s",
        ),
        (lambda world: setattr(world.connect, "admits", False), "connect: key_refused in 0.0 s"),
        (lambda world: world.set(key=OTHER_KEY), "connect: host_key_changed in 0.0 s"),
        (lambda world: world.set(relays=False), "connect: not_connected in 0.0 s"),
        (lambda world: world.set(status=1), "connect: ran in 0.0 s"),
        (
            lambda world: world.set(refuses="exec request failed on channel 0"),
            "connect: not_connected in 0.0 s",
        ),
        (
            lambda world: world.connect.answers.append(refusal("AuthException", 403)),
            "connect: not_connected in 0.0 s (ClientError)",
        ),
        (
            lambda world: setattr(world.ssm, "opening", refusal("TargetNotConnected")),
            "connect: not_connected in 0.0 s (ClientError)",
        ),
    ):
        world = World(programs)
        change(world)
        assert world.main() == 1, step
        assert said(capfd, world)[-2:] == [step, "hosts: 1 ended in 0.0 s"]
        assert not world.ec2.alive(), step
        assert not folders(world), step

    # The folder is removed after a script that raises too, and after one a signal interrupts while
    # the session is opened, once the pair and the known-hosts file are made: here a real SIGINT.
    world = World(programs)
    with pytest.raises(ZeroDivisionError), world.script() as script:
        script.ssh(script.launch(), HOST_KEY, "true")
        assert folders(world)
        raise ZeroDivisionError
    assert not folders(world)
    said(capfd, world)

    world = World(programs)
    held: list[int] = []

    def interrupt() -> None:
        held.extend(stat.S_IMODE(folder.stat().st_mode) for folder in folders(world))
        held.extend(len(list(folder.iterdir())) for folder in folders(world))
        send(signal.SIGINT)

    world.ssm.during["start_session"] = interrupt
    assert world.main() == 128 + signal.SIGINT
    assert held == [0o700, 3], "the folder held the pair and the known-hosts file when the signal came"
    assert not folders(world)
    assert not world.ec2.alive()
    assert said(capfd, world)[-2:] == ["hosts: 1 ended in 0.0 s", hosts_fixture.INTERRUPTED]

    # A temporary folder that cannot be made is a connection that cannot be: its step and outcome,
    # the check failed and the host ended, and nothing of what the system said of it.
    def denied(*_given: object, **_named: object) -> NoReturn:
        raise PermissionError(13, MESSAGE, str(world.temporary))

    world = World(programs)
    monkeypatch.setattr(tempfile, "mkdtemp", denied)
    assert world.main() == 1
    assert said(capfd, world)[-2:] == ["connect: not_connected in 0.0 s", "hosts: 1 ended in 0.0 s"]
    assert not world.ec2.alive()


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
