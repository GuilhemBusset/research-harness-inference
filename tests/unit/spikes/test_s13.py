"""Spike S13's mechanism (`spikes/s13_hand_off.py`): the proxy and its four steps in their order,
the three ways to start a session with what the plugin is started with, the connection and its four
outcomes, and what is printed or left.

A connection is driven whole. The shared module's machine check and fixture are answered by the
stand-ins of its own tests (`test_hosts_fixture.py`). `ssh`, `ssh-keygen` and
`session-manager-plugin` are small programs on a `PATH` that holds nothing else (`STAND_IN`): this
`ssh` starts from the known-hosts file it is given, runs its proxy command as OpenSSH does, with a
first line on its input, and reads the file again only once the proxy command has answered. The
proxy is the script's own, started by that `ssh` as a process of its own: only its command line is
the test's (`World`), a program that gives the script's `main` the stand-in for the SDK's session,
`Account`, in place of the default chain. So the same stand-ins answer in the test's process, for
IAM and STS, and in the proxy's, for EC2 Instance Connect and Systems Manager. No request leaves
either.

What a stand-in saw in another process, it appends to one log in the test's folder, in the order
things happened. It writes there the digest of each value it was given or answered with, never the
value: a session, a credential, an instance or a key. The tests compare digests, and after a run
no file holds any of those values (`test_nothing_identifying_is_printed`). The values themselves
are made when the tests run, and reach the three programs through their environment. The plugin is
started unable to write a file, so it tells `ssh` what it saw through a pipe, and `ssh` writes it.

Two more things have a test each. The plugin's logging configuration is a file of the test's
folder (`World.logging`): with one, this plugin writes the address it opens to a log, as AWS's
does, and the tests make one before a run, during it, while the session starts, and as the plugin
starts. And the SDK's own session, with credentials it renews between two readings, shows that
form 1's address is signed with the set that signed `StartSession`: each request is answered
before it leaves.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import boto3
import botocore.auth
import botocore.session
import pytest
from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest, AWSResponse
from botocore.credentials import Credentials as SdkCredentials
from botocore.credentials import RefreshableCredentials

import hosts_fixture
import s13_hand_off
from hosts_fixture import Outcome
from s13_hand_off import Credentials, Form
from test_hosts_fixture import (
    HOST_KEY,
    MESSAGE,
    NAMED,
    OTHER_KEY,
    PUBLIC_ADDRESS,
    REGION,
    SENTENCES,
    STEP,
    Ec2,
    Ssm,
    a_key,
    constants,
    options_of,
    refusal,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO = Path(__file__).resolve().parents[3]
# The variable that tells every stand-in, in whatever process, how the account and the host behave.
WORLD = "RHI_TEST_WORLD"
# The variable in which the stand-in `ssh` names its known-hosts file to what its proxy command starts.
KNOWN_HOSTS = "RHI_TEST_KNOWN_HOSTS"
SWITCH = "SSM_PLUGIN_SKIP_CLIENT_CONFIGURE"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# The owner's credentials, those STS answers an assumption with, and a session as `StartSession`
# answers it: stand-ins made when the tests run, which name nothing.
OWNER = ("AKIA" + digest("the owner")[:16].upper(), digest("the owner's secret")[:40], "owner-" + digest("a token"))
ASSUMED = {
    "AccessKeyId": "ASIA" + digest("the connect role")[:16].upper(),
    "SecretAccessKey": digest("the role's secret")[:40],
    "SessionToken": "assumed-" + digest("the role's token"),
}
SESSION = {
    "SessionId": "s13-" + digest("a session")[:17],
    "StreamUrl": (
        f"wss://ssmmessages.example.com/v1/data-channel/s13-{digest('a session')[:17]}"
        f"?role=publish_subscribe&cell-number={digest('a cell')[:24]}"
    ),
    "TokenValue": "token-" + digest("the token of a session"),
}
ROLE = "arn:aws:iam::123456789012:role/rhi/hosts-connect/a-stand-in-for-the-connect-role"
PAIR = a_key("the run's pair").split()[1]
PLUGIN_ERRORS = "a line the plugin wrote to its error stream, with the address of a session\n"
SSH_ERRORS = "debug1: a line ssh wrote to its error stream\r\n"
OUTPUT = "what the command wrote on the host\n"
# What the machine's environment holds of AWS, as the owner's does, and a switch left set.
MACHINE = {
    "AWS_ACCESS_KEY_ID": OWNER[0],
    "AWS_SECRET_ACCESS_KEY": OWNER[1],
    "AWS_SESSION_TOKEN": OWNER[2],
    "AWS_DEFAULT_REGION": REGION,
    SWITCH: "false",
}

# The three programs: `python stand-in <program> <arguments>`.
STAND_IN = r"""
import hashlib
import json
import os
import shlex
import subprocess
import sys
from urllib.parse import parse_qs

program, *arguments = sys.argv[1:]
world = json.loads(os.environ["RHI_TEST_WORLD"])


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read(name):
    with open(name) as file:
        return file.read()


def seen(**what):
    line = json.dumps({"by": program, **what}) + "\n"
    if program == "session-manager-plugin":
        # The plugin can write no file: it tells `ssh`, which writes for it.
        os.write(int(os.environ["RHI_TEST_TELLS"]), line.encode())
        return
    with open(os.path.join(world["state"], "log"), "a") as log:
        log.write(line)


def fail(said):
    sys.stderr.write(world["ssh_errors"] + said + "\r\n")
    sys.exit(255)


if program == "ssh-keygen":
    private = arguments[arguments.index("-f") + 1]
    os.umask(0o077)
    with open(private, "w") as half:
        half.write("the private half of a stand-in pair\n")
    with open(private + ".pub", "w") as half:
        half.write("ssh-" + arguments[arguments.index("-t") + 1] + " " + world["pair"] + "\n")
elif program == "session-manager-plugin":
    # The known-hosts file as the plugin finds it when it starts, before it reads a byte of its input.
    known = read(os.environ["RHI_TEST_KNOWN_HOSTS"])
    session = json.loads(arguments[0])
    # As the plugin does with a logging configuration, one made as it starts included: it writes
    # the address it opens to its log, and a write that fails does not end it.
    if world["logs"] == "plugin":
        open(world["plugin_logging"], "w").close()
    logged = False
    if os.path.lexists(world["plugin_logging"]):
        try:
            with open(os.path.join(world["state"], "plugin-log"), "a") as log:
                log.write(session["StreamUrl"] + "\n")
            logged = True
        except OSError:
            pass
    query = parse_qs(session["StreamUrl"].partition("?")[2])
    seen(
        session={name: digest(value) for name, value in session.items()},
        # Of a signature, what is no secret: its moment, its life, and its scope after the access key.
        signature={name: query[name][0] for name in ("X-Amz-Date", "X-Amz-Expires") if name in query},
        scope=[credential.partition("/")[2] for credential in query.get("X-Amz-Credential", [])],
        rest=arguments[1:],
        environment={
            name: digest(value) for name, value in os.environ.items() if name.startswith(("AWS_", "SSM_"))
        },
        known_hosts=digest(known),
        logged=logged,
        input=sys.stdin.buffer.read().decode(),
    )
    sys.stderr.write(world["plugin_errors"])
    if world["relays"]:
        sys.stdout.write("SSH-2.0-a-stand-in\r\n")
else:
    options = dict(word.split("=", 1) for flag, word in zip(arguments, arguments[1:]) if flag == "-o")
    known_hosts = options["UserKnownHostsFile"]
    line = options["ProxyCommand"].replace("%%", "%")
    # The file as `ssh` is given it, which it keeps open, and the folder it is started in.
    held, before = open(known_hosts), os.stat(known_hosts).st_ino
    seen(
        arguments=arguments,
        known_hosts=digest(held.read()),
        modes=[oct(os.stat(name).st_mode & 0o777) for name in (".", known_hosts, shlex.split(line)[-1])],
    )
    offered = read(options["IdentityFile"] + ".pub").strip()
    # The proxy command is a line a shell reads, in `ssh`'s environment and folder, with `ssh`'s
    # first line already on its input. `ssh` reads the known-hosts file once it has answered. What
    # the plugin saw comes through a pipe of the test's, and goes to the log in its place.
    tells, told = os.pipe()
    proxy = subprocess.run(
        ["/bin/sh", "-c", "exec " + line],
        input=b"SSH-2.0-a-client\r\n",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "RHI_TEST_KNOWN_HOSTS": os.path.abspath(known_hosts), "RHI_TEST_TELLS": str(told)},
        pass_fds=[told],
    )
    os.close(told)
    with os.fdopen(tells) as pipe, open(os.path.join(world["state"], "log"), "a") as log:
        log.write(pipe.read())
    known = read(known_hosts)
    held.seek(0)
    seen(
        known_hosts=digest(known),
        held=digest(held.read()),
        replaced=os.stat(known_hosts).st_ino != before,
        beside=sorted(os.listdir(".")),
        offered=digest(offered),
        proxy_errors=len(proxy.stderr),
    )
    # What the proxy command writes to its error stream, `ssh` shows on its own.
    sys.stderr.write(proxy.stderr.decode(errors="replace"))
    if not proxy.stdout.startswith(b"SSH-2.0-"):
        fail("Connection closed by UNKNOWN port 65535")
    if known != options["HostKeyAlias"] + " " + world["key"] + "\n":
        fail("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\r\nHost key verification failed.")
    admitted = os.path.join(world["state"], "admitted")
    if not os.path.exists(admitted) or digest(offered) not in read(admitted).split():
        fail(options["User"] + "@rhi-host: Permission denied (publickey).")
    if options.get("LogLevel") == "DEBUG2":
        sys.stderr.write('Authenticated to rhi-host (via proxy) using "publickey".\r\n')
        sys.stderr.write("debug2: exec request accepted on channel 0\r\n")
    sys.stdout.write(world["output"])
    sys.stderr.write(world["ssh_errors"])
    sys.exit(world["status"])
"""

# The proxy's command line in these tests: the script's `main`, given the stand-in for the session,
# on a machine whose plugin reads its logging configuration where the test's process says.
PROXY = """
import json
import os
import sys
from pathlib import Path

sys.path[:0] = {paths!r}

import s13_hand_off
import test_s13

s13_hand_off.PLUGIN_LOGGING = Path(json.loads(os.environ["RHI_TEST_WORLD"])["plugin_logging"])
sys.exit(s13_hand_off.main(sys.argv[1:], session=test_s13.Account()))
"""


def seen(by: str, **what: Any) -> None:
    """Append to the log what a stand-in of the SDK saw in the proxy's process, with the digest of
    the known-hosts file as it is then."""
    world = json.loads(os.environ[WORLD])
    known = Path(os.environ[KNOWN_HOSTS]).read_text() if KNOWN_HOSTS in os.environ else ""
    with (Path(world["state"]) / "log").open("a") as log:
        log.write(json.dumps({"by": by, "known_hosts": digest(known), **what}) + "\n")


class Pushes:
    """EC2 Instance Connect: the host admits a key pushed for `ubuntu`, unless the world says no."""

    def send_ssh_public_key(self, *, InstanceId: str, InstanceOSUser: str, SSHPublicKey: str) -> dict[str, Any]:
        world = json.loads(os.environ[WORLD])
        # What the SDK logs of a call, what Python warns of, and a line on the error stream.
        logging.getLogger("botocore").critical(MESSAGE)
        warnings.warn(MESSAGE, stacklevel=1)
        print(MESSAGE, file=sys.stderr, flush=True)
        seen("push", instance=digest(InstanceId), user=InstanceOSUser, key=digest(SSHPublicKey))
        if world["push"]:
            raise refusal(world["push"], 403)
        if world["admits"] and InstanceOSUser == "ubuntu":
            with (Path(world["state"]) / "admitted").open("a") as admitted:
                admitted.write(digest(SSHPublicKey) + "\n")
        return {"Success": True, "RequestId": MESSAGE}


class Sessions(Ssm):
    """Systems Manager: the fixture's documents, and a session started by a client of the owner's
    credentials or of the `keys` it was made with."""

    def __init__(self, keys: dict[str, str]) -> None:
        super().__init__()
        self.keys = keys

    def start_session(self, **asked: Any) -> dict[str, Any]:
        world = json.loads(os.environ[WORLD])
        seen(
            "start",
            keys={name: digest(value) for name, value in self.keys.items()},
            target=digest(asked.pop("Target")),
            asked=asked,
        )
        if world["opening"]:
            raise refusal(world["opening"])
        if world["logs"] == "start":
            # A logging configuration made while the request is on its way.
            Path(world["plugin_logging"]).write_text(CONFIGURED)
        return SESSION | {"ResponseMetadata": {"RequestId": MESSAGE}}


class Iam:
    """IAM: the roles of the account, listed by the start of their path."""

    def __init__(self) -> None:
        self.roles = [ROLE, "arn:aws:iam::123456789012:role/rhi/another-role"]
        self.asked: list[str] = []

    def list_roles(self, *, PathPrefix: str) -> dict[str, Any]:
        self.asked.append(PathPrefix)
        return {"Roles": [{"Arn": role} for role in self.roles if f":role{PathPrefix}" in role]}


class Sts:
    """STS: `calls` holds each assumption asked for, and `refuses` makes the next ones fail."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.refuses = False

    def assume_role(self, **asked: Any) -> dict[str, Any]:
        self.calls.append(asked)
        if self.refuses:
            raise refusal("AccessDenied", 403)
        return {"Credentials": ASSUMED | {"Expiration": MESSAGE}, "AssumedRoleUser": {"Arn": MESSAGE}}


class Account:
    """The SDK's session of the owner's credentials, in the test's process and in the proxy's."""

    region_name = REGION

    def __init__(self) -> None:
        self.ec2, self.iam, self.sts = Ec2(), Iam(), Sts()

    def get_credentials(self) -> SdkCredentials:
        return SdkCredentials(*OWNER)

    def client(self, service: str, **keys: str) -> Any:
        if service == "ssm":
            return Sessions(keys)
        assert not keys
        return {"ec2": self.ec2, "ec2-instance-connect": Pushes(), "iam": self.iam, "sts": self.sts}[service]


class World:
    """One machine and one account: the programs on the `PATH`, the proxy's command line, the
    machine's own environment, and how the host and the account behave, which `changes` alter."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
        self.state, self.temporary = folder / "state", folder / "temporary"
        # Where this machine's plugin reads its logging configuration: no file until a test makes it.
        self.logging = folder / "plugin" / "seelog.xml"
        for emptied in (self.state, self.logging.parent):
            shutil.rmtree(emptied, ignore_errors=True)
        for made in (self.state, self.logging.parent, self.temporary, folder / "programs", folder / "home"):
            made.mkdir(exist_ok=True)
        monkeypatch.setattr(s13_hand_off, "PLUGIN_LOGGING", self.logging)
        (self.state / "stand-in").write_text(STAND_IN)
        for name in ("ssh", "ssh-keygen", hosts_fixture.PLUGIN):
            version = '[ "$1" = --version ] && echo 1.2.764.0 && exit 0\n' if name == hosts_fixture.PLUGIN else ""
            run = f"exec '{sys.executable}' -I -S '{self.state}/stand-in' {name} \"$@\""
            (folder / "programs" / name).write_text(f"#!/bin/sh\n{version}{run}\n")
            (folder / "programs" / name).chmod(0o755)
        (self.state / "proxy").write_text(PROXY.format(paths=[str(REPO / "spikes"), str(REPO / "tests/unit/spikes")]))
        monkeypatch.setattr(s13_hand_off, "PROXY", (sys.executable, str(self.state / "proxy"), "proxy"))
        monkeypatch.setattr(tempfile, "tempdir", str(self.temporary))
        monkeypatch.setenv("PATH", str(folder / "programs"))
        monkeypatch.setenv("HOME", str(folder / "home"))
        for name, value in MACHINE.items():
            monkeypatch.setenv(name, value)
        behaviour = {
            "state": str(self.state),
            "pair": PAIR,
            "key": HOST_KEY,
            "admits": True,
            "relays": True,
            "push": None,
            "opening": None,
            "status": 0,
            "output": OUTPUT,
            "ssh_errors": SSH_ERRORS,
            "plugin_errors": PLUGIN_ERRORS,
            "plugin_logging": str(self.logging),
            "logs": None,
        }
        monkeypatch.setenv(WORLD, json.dumps(behaviour | changes))
        self.account = Account()
        self.host: hosts_fixture.Host | None = None
        self.unrelated: dict[str, str] = {}

    def connect(
        self, form: Form = Form.UNSIGNED, credentials: Credentials = Credentials.NONE, **given: Any
    ) -> hosts_fixture.Connection:
        """One run of the script, with one connection to a host of its own."""
        with s13_hand_off.Run(session=self.account, clock=lambda: 0.0, sleep=lambda _: None) as run:
            self.host, self.unrelated = run.launch(), run.unrelated
            return run.connect(self.host, HOST_KEY, "true", form=form, credentials=credentials, **given)

    def log(self, by: str) -> list[dict[str, Any]]:
        """What the stand-ins of one name saw, in order."""
        log = self.state / "log"
        lines = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [line for line in lines if line["by"] == by]

    @property
    def instance(self) -> str:
        assert self.host is not None
        return self.host.instance


# A logging configuration of the plugin that turns its log on.
CONFIGURED = '<seelog minlevel="info"/>'
EMPTY = digest("")
WRITTEN = digest(f"rhi-host {HOST_KEY}\n")
# The owner's credentials as the SDK names them for a client, each by its digest.
OWNED = dict(zip(("aws_access_key_id", "aws_secret_access_key", "aws_session_token"), map(digest, OWNER), strict=True))


def handed(folder: Path, **changes: Any) -> dict[str, Any]:
    """What a connection's hand-off file holds, for a known-hosts file of `folder` with no entry."""
    (folder / "known-hosts-1").touch()
    given = {
        "instance": NAMED,
        "form": "unsigned",
        "credentials": "none",
        "document": "rhi-host-ssh",
        "parameters": {},
        "public_key": f"ssh-ed25519 {PAIR}",
        "host_key": HOST_KEY,
        "known_hosts": str(folder / "known-hosts-1"),
        "keys": {},
    }
    return given | changes


def test_the_proxy_writes_the_host_key_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(tmp_path, monkeypatch)
    connection = world.connect()
    assert (connection.outcome, connection.status, connection.output) == (Outcome.RAN, 0, OUTPUT.encode())

    # `ssh` started from a known-hosts file with no entry, and the four steps came after, in their
    # order: the key pushed for `ubuntu`, the session started, the file written, the plugin started.
    log = [json.loads(line) for line in (world.state / "log").read_text().splitlines()]
    assert [line["by"] for line in log] == ["ssh", "push", "start", hosts_fixture.PLUGIN, "ssh"]
    started, push, start, plugin, read = log
    assert [line["known_hosts"] for line in (started, push, start)] == [EMPTY] * 3
    assert (push["instance"], push["user"], push["key"]) == (digest(world.instance), "ubuntu", read["offered"])
    assert read["offered"] == digest(f"ssh-ed25519 {PAIR}")
    assert start["target"] == digest(world.instance)

    # The file held the host's key under the alias when the plugin started, and `ssh`'s first line
    # was still whole on its input: the proxy relayed no byte before it wrote, and read none.
    assert plugin["known_hosts"] == WRITTEN
    assert plugin["input"] == "SSH-2.0-a-client\r\n"

    # It was written as a new file renamed over the old: the file `ssh` held open from its start is
    # another one, still empty, the name now leads to the key, and no other file is left beside it.
    assert read["replaced"]
    assert (read["held"], read["known_hosts"]) == (EMPTY, WRITTEN)
    assert read["beside"] == ["hand-off-1", "key-1", "key-1.pub", "known-hosts-1"]


def signed_at(moment: str, monkeypatch: pytest.MonkeyPatch, credentials: SdkCredentials | None = None) -> str:
    """What the SDK's query signer gives the session's address at `moment`, with `credentials`, the
    owner's unless given, for a GET, the service of the data channel and the region, for 60 seconds."""
    at = datetime.strptime(moment, "%Y%m%dT%H%M%SZ")
    request = AWSRequest(method="GET", url=SESSION["StreamUrl"])
    with monkeypatch.context() as patch:
        patch.setattr(botocore.auth, "get_current_datetime", lambda *_, **__: at)
        SigV4QueryAuth(credentials or SdkCredentials(*OWNER), "ssmmessages", REGION, expires=60).add_auth(request)
    return str(request.url)


def test_the_three_ways_to_start_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The names the script looks for are the stack's.
    stack = constants("src/rhi/hosts/connect.py")
    assert (s13_hand_off.ROLE_PATH, s13_hand_off.HOST_DOCUMENT) == (stack["ROLE_PATH"], stack["DOCUMENT_NAME"])
    assert (s13_hand_off.START_SESSION, s13_hand_off.OPEN_DATA_CHANNEL) == (
        stack["START_SESSION"],
        stack["OPEN_DATA_CHANNEL"],
    )
    plain = {name: digest(value) for name, value in SESSION.items()}
    switch = {SWITCH: digest("true")}

    def started(form: Form, credentials: Credentials, **given: Any) -> tuple[World, dict[str, Any], dict[str, Any]]:
        """A connection that ran: its world, how its session was started and what the plugin saw."""
        world = World(tmp_path, monkeypatch)
        assert world.connect(form, credentials, **given).outcome is Outcome.RAN
        (start,), (plugin,) = world.log("start"), world.log(hosts_fixture.PLUGIN)
        assert plugin["rest"] == [REGION, "StartSession"]
        return world, start, plugin

    # The baseline: the owner's credentials start the session, with AWS's document and port 22, and
    # the plugin has the session as `StartSession` answered it, the switch, and no variable of AWS's,
    # the machine's own included.
    world, start, plugin = started(Form.UNSIGNED, Credentials.NONE)
    assert start["keys"] == OWNED
    assert start["asked"] == {"DocumentName": "AWS-StartSSHSession", "Parameters": {"portNumber": ["22"]}}
    assert (plugin["session"], plugin["signature"]) == (plain, {})
    assert plugin["environment"] == switch
    assert not world.account.sts.calls

    # Form 1: the same start, and the plugin has the address with the query signature the SDK's
    # signer gives for the owner's credentials at the same moment, valid 60 seconds, the token and
    # the session's ID as they were. With the credentials `unrelated`, it has the run's made-up
    # access key and secret, and no switch.
    for credentials in (Credentials.NONE, Credentials.UNRELATED):
        world, start, plugin = started(Form.SIGNED_ADDRESS, credentials, document="rhi-host-ssh")
        assert start["keys"] == OWNED
        assert start["asked"] == {"DocumentName": "rhi-host-ssh"}
        moment = plugin["signature"]["X-Amz-Date"]
        assert plugin["session"] == plain | {"StreamUrl": digest(signed_at(moment, monkeypatch))}
        assert plugin["signature"]["X-Amz-Expires"] == "60"
        assert plugin["scope"] == [f"{moment[:8]}/{REGION}/ssmmessages/aws4_request"]
        if credentials is Credentials.NONE:
            assert plugin["environment"] == switch
        else:
            assert sorted(world.unrelated) == ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"]
            assert plugin["environment"] == {name: digest(value) for name, value in world.unrelated.items()}
            assert not set(world.unrelated.values()) & set(OWNER)
        assert not world.account.sts.calls
    assert world.unrelated != s13_hand_off.made_up(), "made at random"

    # Form 2: the role found under its path is assumed for 900 seconds, under a session policy that
    # allows a session on the one instance and the one document, the data channel, and nothing
    # else. Those credentials start the session, and the plugin has them as its three variables,
    # with no other variable of AWS's and no switch.
    assumed = {
        "AWS_ACCESS_KEY_ID": ASSUMED["AccessKeyId"],
        "AWS_SECRET_ACCESS_KEY": ASSUMED["SecretAccessKey"],
        "AWS_SESSION_TOKEN": ASSUMED["SessionToken"],
    }
    for document, owner in (("rhi-host-ssh", "123456789012"), ("AWS-StartSSHSession", "")):
        world, start, plugin = started(Form.SESSION_CREDENTIALS, Credentials.SESSION, document=document)
        assert world.account.iam.asked == ["/rhi/hosts-connect/"]
        (call,) = world.account.sts.calls
        assert (call["RoleArn"], call["DurationSeconds"]) == (ROLE, 900)
        statements = json.loads(call["Policy"])["Statement"]
        assert [set(statement) for statement in statements] == [{"Effect", "Action", "Resource"}] * 2
        assert {statement["Effect"] for statement in statements} == {"Allow"}
        allowed = {statement["Action"]: statement["Resource"] for statement in statements}
        assert allowed == {
            "ssm:StartSession": [
                f"arn:aws:ec2:{REGION}:123456789012:instance/{world.instance}",
                f"arn:aws:ssm:{REGION}:{owner}:document/{document}",
            ],
            "ssmmessages:OpenDataChannel": f"arn:aws:ssm:{REGION}:123456789012:session/*",
        }
        assert start["keys"] == {
            "aws_access_key_id": digest(ASSUMED["AccessKeyId"]),
            "aws_secret_access_key": digest(ASSUMED["SecretAccessKey"]),
            "aws_session_token": digest(ASSUMED["SessionToken"]),
        }
        assert start["asked"]["DocumentName"] == document
        assert (plugin["session"], plugin["signature"]) == (plain, {})
        assert plugin["environment"] == {name: digest(value) for name, value in assumed.items()}
    # Two assumptions are two callers: each has a role session name of its own.
    world.connect(Form.SESSION_CREDENTIALS, Credentials.SESSION)
    first, second = (call["RoleSessionName"] for call in world.account.sts.calls)
    assert first != second

    # A form is tried with the credentials the design gives it, and no other.
    world = World(tmp_path, monkeypatch)
    for form, credentials in (
        (Form.UNSIGNED, Credentials.UNRELATED),
        (Form.SIGNED_ADDRESS, Credentials.SESSION),
        (Form.SESSION_CREDENTIALS, Credentials.NONE),
    ):
        with pytest.raises(ValueError, match="section 6.2"):
            world.connect(form, credentials)
    assert not world.log("ssh")


def test_the_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(tmp_path, monkeypatch, status=3)
    connection = world.connect(Form.SIGNED_ADDRESS)
    assert (connection.outcome, connection.status, connection.output) == (Outcome.RAN, 3, OUTPUT.encode())

    # `ssh` as the module runs it, with a keepalive of 60 seconds and the script's proxy, which is
    # given the connection's hand-off file and nothing of what it holds. It starts in the run's
    # folder, from a known-hosts file with no entry, checked strictly; the folder, that file and
    # the hand-off file are the owner's alone.
    started, _ = world.log("ssh")
    arguments, options = started["arguments"], options_of(started["arguments"])
    assert arguments[:2] == ["-F", "none"]
    assert arguments[-3:] == ["rhi-host", "--", "true"]
    assert (options["BatchMode"], options["IdentitiesOnly"], options["IdentityAgent"]) == ("yes", "yes", "none")
    assert (options["ControlMaster"], options["ControlPath"]) == ("no", "none")
    assert (options["StrictHostKeyChecking"], options["HostKeyAlias"], options["User"]) == ("yes", "rhi-host", "ubuntu")
    assert (options["IdentityFile"], options["UserKnownHostsFile"]) == ("key-1", "known-hosts-1")
    assert options["GlobalKnownHostsFile"] == os.devnull
    assert options["ServerAliveInterval"] == "60"
    assert started["known_hosts"] == EMPTY
    assert started["modes"] == ["0o700", "0o600", "0o600"]
    (folder,) = {Path(word).parent for word in options["ProxyCommand"].split() if "hand-off-1" in word}
    assert folder.parent == world.temporary
    assert options["ProxyCommand"] == f"{sys.executable} {world.state}/proxy proxy {folder}/hand-off-1"
    assert not folder.exists(), "removed when the script ended"

    # The other three outcomes. A host that does not admit the key pushed refused it. A host that
    # presents another key than the one the proxy wrote has changed. And nothing connected when the
    # plugin relays nothing, when a step of the proxy fails, which then starts no plugin, or when
    # the role or its assumption fails, which then starts no `ssh`.
    for changes, outcome in (
        ({"admits": False}, Outcome.KEY_REFUSED),
        ({"key": OTHER_KEY}, Outcome.HOST_KEY_CHANGED),
        ({"relays": False}, Outcome.NOT_CONNECTED),
        ({"push": "AuthException"}, Outcome.NOT_CONNECTED),
        ({"opening": "TargetNotConnected"}, Outcome.NOT_CONNECTED),
    ):
        world = World(tmp_path, monkeypatch, **changes)
        connection = world.connect(Form.SIGNED_ADDRESS, Credentials.UNRELATED)
        assert (connection.outcome, connection.status, connection.output) == (outcome, None, b"")
        failed = "push" in changes or "opening" in changes
        assert len(world.log(hosts_fixture.PLUGIN)) == (0 if failed else 1)
        # A step that failed left the known-hosts file as it was.
        assert world.log("ssh")[1]["known_hosts"] == (EMPTY if failed else WRITTEN)

    for change in (
        lambda account: account.iam.roles.remove(ROLE),
        lambda account: account.iam.roles.append(f"{ROLE}-2"),
        lambda account: setattr(account.sts, "refuses", True),
    ):
        world = World(tmp_path, monkeypatch)
        change(world.account)
        assert world.connect(Form.SESSION_CREDENTIALS, Credentials.SESSION).outcome is Outcome.NOT_CONNECTED
        assert not world.log("ssh")
        assert not list(world.temporary.iterdir())


class Body(io.BytesIO):
    """What the SDK reads an answer of the service from."""

    def stream(self, *_: object, **__: object) -> Iterator[bytes]:
        yield self.read()


def test_form_1_signs_with_the_credentials_that_started_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The SDK's own session and clients, each request answered before it leaves. The owner's
    # credentials are of a kind the SDK renews: a first set near enough its end that a reading two
    # seconds later gives the second, and `StartSession` takes those two seconds.
    World(tmp_path, monkeypatch)
    now = datetime.now(UTC)
    clock = [now]
    first, second = (
        {"access_key": "ASIA" + digest(name)[:16].upper(), "secret_key": digest(name)[16:56], "token": digest(name)}
        for name in ("a first set", "a second set")
    )
    owner = RefreshableCredentials(
        **first,
        expiry_time=now + timedelta(seconds=901),
        refresh_using=lambda: second | {"expiry_time": (now + timedelta(hours=1)).isoformat()},
        method="a-stand-in",
        time_fetcher=lambda: clock[0],
    )
    core = botocore.session.Session()
    # The SDK has no other way to give a session credentials it renews.
    core._credentials = owner
    starts: list[tuple[str, str]] = []

    def answer(request: Any, **_: object) -> AWSResponse:
        # A header is text or bytes, as the SDK made it.
        target, authorization, token = (
            value.decode() if isinstance(value, bytes) else value
            for value in map(request.headers.get, ("X-Amz-Target", "Authorization", "X-Amz-Security-Token"))
        )
        body: dict[str, Any] = {"Success": True}
        if target.endswith("StartSession"):
            starts.append((authorization, token))
            clock[0] += timedelta(seconds=2)
            body = SESSION
        return AWSResponse(request.url, 200, {}, Body(json.dumps(body).encode()))

    core.register("before-send", answer)
    command, _ = s13_hand_off.hand(
        handed(tmp_path, form="signed_address"), boto3.Session(botocore_session=core, region_name=REGION)
    )

    # The set that signed `StartSession`, by the access key of the request, signed the address, though
    # a reading of the owner's credentials after the start gives the other.
    ((authorization, token),) = starts
    key = re.match(r"AWS4-HMAC-SHA256 Credential=(\w+)/", authorization)
    assert key is not None
    (used,) = (each for each in (first, second) if each["access_key"] == key.group(1))
    assert token == used["token"]
    assert owner.get_frozen_credentials().access_key == second["access_key"] != used["access_key"]
    address = json.loads(command[1])["StreamUrl"]
    moment = parse_qs(urlsplit(address).query)["X-Amz-Date"][0]
    assert address == signed_at(moment, monkeypatch, SdkCredentials(**used))


def test_the_plugin_logs_no_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def run(world: World, *, logs_from_the_launch: bool = False) -> tuple[hosts_fixture.Connection, list[str]]:
        """One connection by a signed address, and the stand-ins that saw something, in order."""
        with s13_hand_off.Run(session=world.account, clock=lambda: 0.0, sleep=lambda _: None) as run:
            host = run.launch()
            if logs_from_the_launch:
                world.logging.write_text(CONFIGURED)
            connection = run.connect(host, HOST_KEY, "true", form=Form.SIGNED_ADDRESS)
        log = world.state / "log"
        return connection, [json.loads(line)["by"] for line in log.read_text().splitlines()]

    # A machine whose plugin has a logging configuration, whatever it holds: this script's run is
    # refused before its first launch, in a sentence of its own. The shared module's machine check
    # is other spikes' too, and passes on that machine.
    world = World(tmp_path, monkeypatch)
    world.logging.write_text('<seelog minlevel="off"/>')
    capfd.readouterr()
    with pytest.raises(s13_hand_off.PluginLogs):
        world.connect(Form.SIGNED_ADDRESS)
    assert capfd.readouterr().out.splitlines() == ["machine: refused in 0.0 s", s13_hand_off.PLUGIN_LOGS]
    assert not world.account.ec2.instances
    assert not world.log("ssh")
    hosts_fixture.require_programs()

    # A configuration made once the run has begun: the proxy does none of its four steps. No key is
    # pushed and no session started, and the known-hosts file is as it was.
    world = World(tmp_path, monkeypatch)
    connection, by = run(world, logs_from_the_launch=True)
    assert (connection.outcome, by) == (Outcome.NOT_CONNECTED, ["ssh", "ssh"])
    assert world.log("ssh")[1]["known_hosts"] == EMPTY

    # One made while the session starts, after the proxy's first look: the plugin, which would read
    # it as it starts and write the signed address to its log, is not started.
    world = World(tmp_path, monkeypatch, logs="start")
    connection, by = run(world)
    assert (connection.outcome, by) == (Outcome.NOT_CONNECTED, ["ssh", "push", "start", "ssh"])
    assert world.logging.exists()
    assert not (world.state / "plugin-log").exists()

    # One made as the plugin starts, after the proxy's last look. The plugin takes it up and writes
    # its log, and can write no byte of it: the log is empty, and the connection runs all the same.
    world = World(tmp_path, monkeypatch, logs="plugin")
    connection, by = run(world)
    assert (connection.outcome, by) == (Outcome.RAN, ["ssh", "push", "start", hosts_fixture.PLUGIN, "ssh"])
    (plugin,) = world.log(hosts_fixture.PLUGIN)
    assert world.logging.exists()
    assert not plugin["logged"]
    assert (world.state / "plugin-log").read_bytes() == b""


def test_nothing_identifying_is_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    # What the stand-ins hold, answer with or write, whatever the run: the service's message, which
    # names an instance and an address, a session, the owner's and the role's credentials, and what
    # the plugin, `ssh` and the command wrote. A run adds its host and its made-up credentials.
    identifying = {
        NAMED,
        PUBLIC_ADDRESS,
        MESSAGE,
        *SESSION.values(),
        SESSION["StreamUrl"].partition("?")[0],
        *OWNER,
        *ASSUMED.values(),
        ROLE,
        *(written.strip() for written in (PLUGIN_ERRORS, SSH_ERRORS, OUTPUT)),
        *HOST_KEY.split()[1:],
        PAIR,
        "X-Amz-Signature",
    }

    # Connections in every form, that ran and that failed at each step.
    steps: list[str] = []
    for form, credentials, changes, step in (
        (Form.UNSIGNED, Credentials.NONE, {}, "connect: ran in 0.0 s"),
        (Form.SIGNED_ADDRESS, Credentials.NONE, {}, "connect: ran in 0.0 s"),
        (Form.SIGNED_ADDRESS, Credentials.UNRELATED, {"status": 1}, "connect: ran in 0.0 s"),
        (Form.SESSION_CREDENTIALS, Credentials.SESSION, {}, "connect: ran in 0.0 s"),
        (Form.SIGNED_ADDRESS, Credentials.UNRELATED, {"relays": False}, "connect: not_connected in 0.0 s"),
        (Form.UNSIGNED, Credentials.NONE, {"push": "AuthException"}, "connect: not_connected in 0.0 s"),
        (Form.SESSION_CREDENTIALS, Credentials.SESSION, {"opening": "Denied"}, "connect: not_connected in 0.0 s"),
        (Form.SIGNED_ADDRESS, Credentials.NONE, {"admits": False}, "connect: key_refused in 0.0 s"),
        (Form.SIGNED_ADDRESS, Credentials.NONE, {"key": OTHER_KEY}, "connect: host_key_changed in 0.0 s"),
        (
            Form.SESSION_CREDENTIALS,
            Credentials.SESSION,
            {"assumes": False},
            "connect: not_connected in 0.0 s (ClientError)",
        ),
    ):
        assumes = changes.pop("assumes", True)
        world = World(tmp_path, monkeypatch, **changes)
        world.account.sts.refuses = not assumes
        world.connect(form, credentials)
        steps.append(step)
        addresses = {each["PrivateIpAddress"] for each in world.account.ec2.instances.values()}
        identifying |= {world.instance, *addresses, *world.unrelated.values()}
        assert len(identifying) >= 24

        # Whatever the proxy's process and the plugin wrote to their error stream, `ssh` got none of it.
        assert [read["proxy_errors"] for read in world.log("ssh")[1:]] == ([0] if assumes else [])
        # The files left after the run ended, in the test's folder, which holds the machine's
        # temporary folder, its home and the stand-ins' own log: the run's folder is gone, with the
        # hand-off file, the pair and the known-hosts file, and no file holds any of the values.
        assert not list(world.temporary.iterdir())
        left = [path for path in tmp_path.rglob("*") if path.is_file()]
        assert (world.state / "log" in left) is assumes
        assert not [(path.name, value) for path in left for value in identifying if value.encode() in path.read_bytes()]

    # What the script printed, read from the process's two file descriptors: the shared module's
    # steps and sentences, and none of the values.
    captured = capfd.readouterr()
    printed = captured.out + captured.err
    assert not [value for value in identifying if value in printed]
    lines = printed.splitlines()
    assert not [line for line in lines if line not in SENTENCES and not STEP.fullmatch(line)]
    assert [line for line in lines if line.startswith("connect")] == steps


def test_help_needs_no_credentials(tmp_path: Path) -> None:
    # A machine with no credentials of AWS, no configuration of the SDK's and nothing to ask one from.
    environment = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    nowhere = {"AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}

    def run(*arguments: str, **more: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "spikes/s13_hand_off.py", *arguments],
            cwd=REPO,
            env=environment | more,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

    asked = run("--help")
    assert asked.returncode == 0, asked.stderr
    assert "S13" in asked.stdout

    # It has no run of its own: an argument it does not take is refused in a sentence that does not
    # repeat it.
    refused = run("--host", PUBLIC_ADDRESS)
    assert (refused.returncode, refused.stdout, refused.stderr) == (2, "", f"{s13_hand_off.USAGE}\n")

    # The proxy's own command line is this script. With no credentials it ends with 1 before any
    # call, writes nothing, and leaves the known-hosts file as it was.
    assert s13_hand_off.PROXY == (sys.executable, str(REPO / "spikes/s13_hand_off.py"), "proxy")
    hand_off = tmp_path / "hand-off-1"
    hand_off.write_text(json.dumps(handed(tmp_path)))
    ended = run("proxy", str(hand_off), HOME=str(tmp_path), AWS_EC2_METADATA_DISABLED="true", **nowhere)
    assert (ended.returncode, ended.stdout, ended.stderr) == (1, "", "")
    assert (tmp_path / "known-hosts-1").read_text() == ""
