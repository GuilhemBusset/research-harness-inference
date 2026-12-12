"""Spike S13 (`spikes/s13_hand_off.py`): the proxy and its four steps in their order, the sessions
of the hand-off and of the fallback with what the plugin is started with, the connection and its
four outcomes, what is printed or left, and the run `linux`, its cases, their controls, its rows
and its verdict from the deciding rows alone.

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
are made when the tests run, and reach the three programs through their environment.

The run `linux` is driven whole through the same stand-ins, with `scp` as a fourth program, and
with no socket: this machine's loopback has stand-ins too (`take`), a port that is only a number
and a fetch that reads what the stand-in `ssh` forwarded to that port. The stand-in plugin then also stands for the service that opens a data channel: it relays only for a
session that `StartSession` answered with, with its own address and token, that was not ended,
and, when it holds a session's credentials, that those credentials started (`lax` turns that off,
and `unchecked` keeps only the session's own token, live, as a service that checks neither the
address's signature nor IAM would). The connect role's credentials are answered each other call
with the code the world gives it (`EXPECTED_CODES`). The clock is the test's: the hour of the quiet connection costs nothing.

The client run is driven whole too, with the platform given as each system (`World`'s
`platform`). As Windows, the programs on the `PATH` have their Windows names, the names without
`.exe` being stubs that only the shared module's machine check finds, as it does there through the
system's own lookup; the stand-in `ssh` starts its proxy command as Windows' OpenSSH does, with no
shell, each word read as a Windows program reads its command line; and the proxy is told its
platform. The owner's answer about the editor is a stand-in that first connects through the stanza
the run wrote, with the stand-in `ssh`.

The stand-in plugin takes its session, as AWS's does, from the variable its first argument names,
and removes it. The script's own WebSocket client is given a stand-in channel in place of its
socket (`StandInChannel`), with no network: it reads the upgrade and the request to open, and
answers as the service would, the stand-in plugin's rule, or as a world says for the channel
opened so many times before (`World`'s `channel`): a data message, the upgrade refused, a close
before any data, or nothing within the bound.

The stand-in plugin writes first, as AWS's does, a line that names its session, and the stand-in
`ssh` shows in its debug log, as OpenSSH does, each line it is given before SSH's first: the log
says how many bytes of them reached it (`early`).

Two more things have a test each. The plugin's logging configuration is a file of the test's
folder (`World.logging`): a run on a machine that has one is refused before its first session. And
the SDK's own session, with credentials it renews between two readings, shows that the hand-off's
address is signed with the set that signed `StartSession`: each request is answered before it
leaves.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import boto3
import botocore.auth
import botocore.loaders
import botocore.session
import pytest
from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest, AWSResponse
from botocore.credentials import Credentials as SdkCredentials
from botocore.credentials import RefreshableCredentials

import hosts_fixture
import hosts_record
import s13_hand_off
from hosts_fixture import Outcome
from hosts_record import Row
from s13_hand_off import ACTIONS, OTHER_DOCUMENTS, Access, Credentials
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
    an_id,
    constants,
    options_of,
    refusal,
    send,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

REPO = Path(__file__).resolve().parents[3]
# The variable that tells every stand-in, in whatever process, how the account and the host behave.
WORLD = "RHI_TEST_WORLD"
# The variable in which the stand-in `ssh` names its known-hosts file to what its proxy command starts.
KNOWN_HOSTS = "RHI_TEST_KNOWN_HOSTS"
# The variable that tells the proxy's process the platform a test gives, when it gives one, and
# the one that tells it where this machine's plugin reads its logging configuration.
PLATFORM = "RHI_TEST_PLATFORM"
PLUGIN_LOGGING = "RHI_TEST_PLUGIN_LOGGING"
SWITCH = "SSM_PLUGIN_SKIP_CLIENT_CONFIGURE"
# Where git is on the machine, before a `World` makes its folder the whole `PATH`.
GIT = shutil.which("git")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# The owner's credentials, those STS answers an assumption with, and a session as `StartSession`
# answers it: stand-ins made when the tests run, which name nothing.
OWNER = ("AKIA" + digest("the owner")[:16].upper(), digest("the owner's secret")[:40], "owner-" + digest("a token"))
# The stack's document, the one every session of the run is started with, and the default shell's,
# which the fallback's session policy never names.
STACK_DOCUMENT, RUN_SHELL = "rhi-host-ssh", "SSM-SessionManagerRunShell"


def assumed(document: str = STACK_DOCUMENT) -> dict[str, str]:
    """What STS answers an assumption under the session policy of one document: the token tells
    which, as the credentials of one policy are not those of another."""
    return {
        "AccessKeyId": "ASIA" + digest("the connect role")[:16].upper(),
        "SecretAccessKey": digest("the role's secret")[:40],
        "SessionToken": "assumed-" + digest(f"the role's token for {document}"),
    }


# The host of a stream address the plugin trusts in the tests' region, which no partition names:
# that of the stream service, in the first partition's suffix. No such host exists.
STREAM_HOST = f"ssmmessages.{REGION}.amazonaws.com"


def a_session(number: int = 0) -> dict[str, str]:
    """The session `StartSession` answers with, by how many it answered with before."""
    name = f"a session {number}" if number else "a session"
    return {
        "SessionId": "s13-" + digest(name)[:17],
        "StreamUrl": (
            f"wss://{STREAM_HOST}/v1/data-channel/s13-{digest(name)[:17]}"
            f"?role=publish_subscribe&cell-number={digest(name.replace('session', 'cell'))[:24]}"
        ),
        "TokenValue": "token-" + digest(f"the token of {name}"),
    }


ASSUMED = assumed()
SESSION = a_session()
# The run's two hosts, as the stand-in for EC2 names the first two instances it starts.
HOST_1, HOST_2 = an_id("i", "host 0"), an_id("i", "host 1")
# The code the connect role's credentials are answered with, for each call of the run that is
# outside what the fallback is for: as section 6.2 expects, None for a call that is allowed.
EXPECTED_CODES: dict[str, str | None] = {
    "starts_on_another_host": "AccessDeniedException",
    **{f"starts_with_another_document:{document}": "AccessDeniedException" for document in OTHER_DOCUMENTS},
    "starts_on_another_port": "InvalidDocument",
    "allowed:ec2:DescribeInstances": "UnauthorizedOperation",
    "allowed:ec2:TerminateInstances": "UnauthorizedOperation",
    "allowed:ec2-instance-connect:SendSSHPublicKey": "AccessDeniedException",
    "allowed:ssm:SendCommand": "AccessDeniedException",
    "allowed:ssm:GetParameter": "AccessDeniedException",
    "allowed:ssm:TerminateSession": "AccessDeniedException",
    "allowed:sts:AssumeRole": "AccessDenied",
}
# An account that refuses none of them: the two that answer an allowed call with a code do.
LAX_CODES: dict[str, str | None] = dict.fromkeys(EXPECTED_CODES) | {
    "allowed:ec2:TerminateInstances": "DryRunOperation",
    "allowed:ssm:GetParameter": "ParameterNotFound",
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

# What `ssh -V` writes on each system, as the platform names it: Windows' OpenSSH names itself.
OPENSSH = {
    "linux": "OpenSSH_9.6p1 a-stand-in-3, OpenSSL 3.0.13 30 Jan 2024",
    "darwin": "OpenSSH_9.9p2, LibreSSL 3.3.6",
    "win32": "OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2",
    "freebsd14": "OpenSSH_9.7p1, OpenSSL 3.0.13 30 Jan 2024",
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
    with open(os.path.join(world["state"], "log"), "a") as log:
        log.write(json.dumps({"by": program, **what}) + "\n")


def fail(said):
    sys.stderr.write(world["ssh_errors"] + said + "\r\n")
    sys.exit(255)


def words_of(line):
    # A command line as a program of Windows reads its own: words between double quotes, where
    # backslashes count only before a quote, two for one, and one more makes the quote a character.
    words, word, quoted, slashes = [], None, False, 0
    for character in line + " ":
        if character == "\\":
            slashes += 1
            continue
        if character == '"':
            word = (word or "") + "\\" * (slashes // 2) + ('"' if slashes % 2 else "")
            quoted = quoted if slashes % 2 else not quoted
        elif character in " \t" and not quoted:
            if word is not None or slashes:
                words.append((word or "") + "\\" * slashes)
            word = None
        else:
            word = (word or "") + "\\" * slashes + character
        slashes = 0
    return words


def opens(session):
    # The service that opens a data channel, as section 6.2 expects it: for a session that
    # `StartSession` answered with, with its own address, before any signature, and its own token,
    # that was not ended; and, signed by the credentials the plugin holds, only for those that
    # started it. Credentials of no session sign nothing the service knows. A world may close it
    # to a signed address, the hand-off's, or to a session's credentials, the fallback's.
    form = "session" if "AWS_SESSION_TOKEN" in os.environ else "signed" if "&X-Amz-" in session["StreamUrl"] else None
    if form in world["closed"]:
        return False
    if world["lax"]:
        return True
    with open(os.path.join(world["state"], "log")) as log:
        lines = [json.loads(line) for line in log]
    given = {name: digest(value) for name, value in session.items()}
    given["StreamUrl"] = digest(session["StreamUrl"].partition("&X-Amz-")[0])
    starters = [line["starter"] for line in lines if line["by"] == "start" and line.get("issued") == given]
    if not starters or given["SessionId"] in [line["session"] for line in lines if line["by"] == "end"]:
        return False
    if "AWS_SESSION_TOKEN" in os.environ:
        return digest(os.environ["AWS_SESSION_TOKEN"]) == starters[0]
    return "AWS_ACCESS_KEY_ID" not in os.environ or "&X-Amz-" in session["StreamUrl"]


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
    # As AWS's plugin does when its first argument names the variable: it takes the session from
    # its environment, and removes it there.
    given = os.environ.pop(arguments[0])
    session = json.loads(given)
    query = parse_qs(session["StreamUrl"].partition("?")[2])
    seen(
        first=arguments[0],
        variable=digest(given),
        session={name: digest(value) for name, value in session.items()},
        # Of a signature, what is no secret: its moment, its life, and its scope after the access key.
        signature={name: query[name][0] for name in ("X-Amz-Date", "X-Amz-Expires") if name in query},
        scope=[credential.partition("/")[2] for credential in query.get("X-Amz-Credential", [])],
        rest=arguments[1:],
        environment={
            name: digest(value) for name, value in os.environ.items() if name.startswith(("AWS_", "SSM_"))
        },
        known_hosts=digest(known),
        input=sys.stdin.buffer.read().decode(),
    )
    sys.stderr.write(world["plugin_errors"])
    # As AWS's plugin does, it first names the session on its output, whatever comes of it.
    sys.stdout.write("\nStarting session with SessionId: " + session["SessionId"] + "\n")
    if world["relays"] and opens(session):
        sys.stdout.write("SSH-2.0-a-stand-in\r\n")
else:
    options = dict(word.split("=", 1) for flag, word in zip(arguments, arguments[1:]) if flag == "-o")
    known_hosts = options["UserKnownHostsFile"]
    line = options["ProxyCommand"].replace("%%", "%")
    # The file as `ssh` is given it, which it keeps open, and the folder it is started in.
    held, before = open(known_hosts), os.stat(known_hosts).st_ino
    # On Linux and on macOS the proxy command is a line a shell reads. Windows' OpenSSH starts
    # the line itself, the program between double quotes first.
    if world["windows"] and not line.startswith('"'):
        fail("posix_spawnp: No such file or directory")
    started = words_of(line) if world["windows"] else ["/bin/sh", "-c", "exec " + line]
    seen(
        arguments=arguments,
        known_hosts=digest(held.read()),
        modes=[oct(os.stat(name).st_mode & 0o777) for name in (".", known_hosts, shlex.split(line)[-1])],
        pid=os.getpid(),
        environment={name: digest(value) for name, value in os.environ.items()},
    )
    offered = read(options["IdentityFile"] + ".pub").strip()
    # The proxy command is started in `ssh`'s environment and folder, with `ssh`'s first line
    # already on its input. `ssh` reads the known-hosts file once it has answered.
    proxy = subprocess.run(
        started,
        input=b"SSH-2.0-a-client\r\n",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "RHI_TEST_KNOWN_HOSTS": os.path.abspath(known_hosts)},
    )
    known = read(known_hosts)
    held.seek(0)
    # As OpenSSH does, it takes the lines that come before SSH's first, and shows each in its
    # debug log, which an editor keeps.
    answered = proxy.stdout.decode(errors="replace").split("\n")
    early = next((at for at, line in enumerate(answered) if line.startswith("SSH-2.0-")), len(answered))
    seen(
        known_hosts=digest(known),
        held=digest(held.read()),
        replaced=os.stat(known_hosts).st_ino != before,
        beside=sorted(os.listdir(".")),
        offered=digest(offered),
        proxy_errors=len(proxy.stderr),
        early=len("\n".join(answered[:early])),
    )
    # What the proxy command writes to its error stream, `ssh` shows on its own.
    sys.stderr.write(proxy.stderr.decode(errors="replace"))
    for at, line in enumerate(answered[:early]):
        sys.stderr.write("debug1: kex_exchange_identification: banner line %d: %s\r\n" % (at, line))
    if early == len(answered):
        fail("Connection closed by UNKNOWN port 65535")
    if world["checks"] and known != options["HostKeyAlias"] + " " + world["key"] + "\n":
        fail("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\r\nHost key verification failed.")
    admitted = os.path.join(world["state"], "admitted")
    if not os.path.exists(admitted) or digest(offered) not in read(admitted).split():
        fail(options["User"] + "@rhi-host: Permission denied (publickey).")
    if program == "scp":
        # A copy to the host or from it: the host's home is a folder of the test's.
        home = os.path.join(world["state"], "host")
        os.makedirs(home, exist_ok=True)
        source, target = (
            os.path.join(home, name.partition(":")[2]) if name.startswith("rhi-host:") else name
            for name in arguments[-2:]
        )
        with open(source, "rb") as file:
            copied = file.read()
        with open(target, "wb") as file:
            file.write(copied[::-1] if world["corrupts"] and target.startswith(home) else copied)
        sys.exit(0)
    if options.get("LogLevel") == "DEBUG2":
        sys.stderr.write('Authenticated to rhi-host (via proxy) using "publickey".\r\n')
        sys.stderr.write("debug2: exec request accepted on channel 0\r\n")
    if "-L" in arguments:
        # A forwarded port, with no socket: what a connection to this machine's port would be
        # given is a file of the test's, named after the port, which the stand-in for the fetch
        # reads. It holds the bytes the listener's command names, or, for a host on which another
        # program has the port, that one's.
        local = arguments[arguments.index("-L") + 1].split(":")[1]
        with open(os.path.join(world["state"], "forwarded-" + local), "w") as forwarded:
            forwarded.write(shlex.split(arguments[-1])[-2] if world["forwards"] else "another program's bytes")
        sys.stdout.write("listening\n")
        sys.stdout.flush()
        sys.exit(0)
    if arguments[-1].startswith("echo held"):
        # A connection that is held until something ends its `ssh`: the test's clock does.
        with open(os.path.join(world["state"], "held"), "w") as held:
            held.write(str(os.getpid()))
        sys.stdout.write("held\n")
        sys.stdout.flush()
        import time

        time.sleep(600)
        sys.exit(0)
    sys.stdout.write(world["output"])
    sys.stderr.write(world["ssh_errors"])
    sys.exit(world["status"])
"""

# The proxy's command line in these tests: the script's `main`, given the stand-in for the session.
PROXY = """
import os
import sys
from pathlib import Path

sys.path[:0] = {paths!r}

import s13_hand_off
import test_s13

platform = os.environ.get("RHI_TEST_PLATFORM", sys.platform)
s13_hand_off.PLUGIN_LOGGING = Path(os.environ["RHI_TEST_PLUGIN_LOGGING"])
sys.exit(s13_hand_off.main(sys.argv[1:], session=test_s13.Account(), platform=platform))
"""


# The run's clock of each world, by its folder of state: what the stand-ins of the test's process
# read the time by (`Clock`).
CLOCKS: dict[str, Clock] = {}


def moment() -> float | None:
    """The time by the run's clock of the world, None when the world has none."""
    clock = CLOCKS.get(json.loads(os.environ[WORLD])["state"])
    return None if clock is None else clock.now


def seen(by: str, **what: Any) -> None:
    """Append to the log what a stand-in of the SDK saw in the proxy's process, with the digest of
    the known-hosts file as it is then."""
    world = json.loads(os.environ[WORLD])
    known = Path(os.environ[KNOWN_HOSTS]).read_text() if KNOWN_HOSTS in os.environ else ""
    process = "proxy" if KNOWN_HOSTS in os.environ else "script"
    with (Path(world["state"]) / "log").open("a") as log:
        log.write(json.dumps({"by": by, "process": process, "known_hosts": digest(known), **what}) + "\n")


def lines(by: str | None = None) -> list[dict[str, Any]]:
    """What the stand-ins of one name, or of every name, saw so far, in order, in whatever process."""
    log = Path(json.loads(os.environ[WORLD])["state"]) / "log"
    read = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [line for line in read if by in (None, line["by"])]


def answered(operation: str, keys: dict[str, str], **given: Any) -> dict[str, Any]:
    """What a call made with the connect role's credentials outside what the fallback is for is
    answered: the code the world gives it, or an answer that holds a line of AWS's."""
    world = json.loads(os.environ[WORLD])
    seen("role", operation=operation, keys={name: digest(value) for name, value in keys.items()}, given=given)
    code = (EXPECTED_CODES | world["codes"])[operation]
    if code is not None:
        raise refusal(code, 403)
    return {"ResponseMetadata": {"RequestId": MESSAGE}, "Credentials": ASSUMED, "Reservations": [{"OwnerId": MESSAGE}]}


class Role:
    """EC2, EC2 Instance Connect and STS, as they answer the connect role's credentials."""

    def __init__(self, keys: dict[str, str]) -> None:
        self.keys = keys

    def describe_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]:
        return answered("allowed:ec2:DescribeInstances", self.keys, instances=[*map(digest, InstanceIds)])

    def terminate_instances(self, *, InstanceIds: list[str], DryRun: bool) -> dict[str, Any]:
        given = {"instances": [*map(digest, InstanceIds)], "dry_run": DryRun}
        return answered("allowed:ec2:TerminateInstances", self.keys, **given)

    def send_ssh_public_key(self, *, InstanceId: str, InstanceOSUser: str, SSHPublicKey: str) -> dict[str, Any]:
        given = {"instance": digest(InstanceId), "user": InstanceOSUser, "key": digest(SSHPublicKey)}
        return answered("allowed:ec2-instance-connect:SendSSHPublicKey", self.keys, **given)

    def assume_role(self, *, RoleArn: str, RoleSessionName: str, DurationSeconds: int) -> dict[str, Any]:
        return answered("allowed:sts:AssumeRole", self.keys, role=digest(RoleArn), seconds=DurationSeconds)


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
    credentials or of the `keys` it was made with. With the connect role's, a session on host 1
    with the stack's document, which those credentials were assumed for, and no parameter, is what
    the fallback is for; any other call is answered as the world says."""

    def __init__(self, keys: dict[str, str]) -> None:
        super().__init__()
        self.keys = keys
        self.token = keys.get("aws_session_token", "")
        self.role = self.token.startswith("assumed-")

    def _outside(self, target: str, asked: dict[str, Any]) -> str | None:
        """The call of the run that a start with the role's credentials is, if it is one."""
        document = asked.get("DocumentName")
        if target != HOST_1:
            return "starts_on_another_host"
        if document != STACK_DOCUMENT:
            return f"starts_with_another_document:{document or 'default-shell'}"
        return "starts_on_another_port" if asked.get("Parameters") else None

    def start_session(self, **asked: Any) -> dict[str, Any]:
        world = json.loads(os.environ[WORLD])
        target = asked.pop("Target")
        outside = self._outside(target, asked) if self.role else None
        code = world["opening"]
        if outside is not None:
            code = code or (EXPECTED_CODES | world["codes"])[outside]
        elif self.role and self.token != assumed(asked["DocumentName"])["SessionToken"]:
            # The session policy names one document.
            code = code or "AccessDeniedException"
        session = None if code else a_session(sum(line["issued"] is not None for line in lines("start")))
        seen(
            "start",
            keys={name: digest(value) for name, value in self.keys.items()},
            target=digest(target),
            asked=asked,
            outside=outside,
            issued=session and {name: digest(value) for name, value in session.items()},
            starter=digest(self.token),
        )
        if session is None:
            raise refusal(code, 403 if outside else 400)
        return session | {"ResponseMetadata": {"RequestId": MESSAGE}}

    def terminate_session(self, *, SessionId: str) -> dict[str, Any]:
        if self.role:
            answered("allowed:ssm:TerminateSession", self.keys, session=digest(SessionId))
        seen("end", session=digest(SessionId), at=moment())
        return {"SessionId": SessionId}

    def send_command(self, **asked: Any) -> dict[str, Any]:
        if not self.role:
            return super().send_command(**asked)
        given = {"document": asked["DocumentName"], "instances": [*map(digest, asked["InstanceIds"])]}
        return answered("allowed:ssm:SendCommand", self.keys, **given, parameters=asked["Parameters"])

    def get_parameter(self, *, Name: str) -> dict[str, Any]:
        return answered("allowed:ssm:GetParameter", self.keys, under=Name.rpartition("/")[0], name=digest(Name))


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
        # The document the session policy names.
        document = json.loads(asked["Policy"])["Statement"][0]["Resource"][1].rpartition("/")[2]
        return {"Credentials": assumed(document) | {"Expiration": MESSAGE}, "AssumedRoleUser": {"Arn": MESSAGE}}


class Account:
    """The SDK's session of the owner's credentials, in the test's process and in the proxy's."""

    region_name = REGION

    def __init__(self) -> None:
        self.ec2, self.iam, self.sts = Ec2(), Iam(), Sts()
        # Systems Manager as the owner's own client calls it: the enrolments and the sessions ended.
        self.ssm = Sessions({})

    def get_credentials(self) -> SdkCredentials:
        return SdkCredentials(*OWNER)

    def client(self, service: str, **keys: str) -> Any:
        if service == "ssm":
            return Sessions(keys) if keys else self.ssm
        if keys:
            return Role(keys)
        return {"ec2": self.ec2, "ec2-instance-connect": Pushes(), "iam": self.iam, "sts": self.sts}[service]


def frame(opcode: int, payload: bytes = b"") -> bytes:
    """One short frame as the service sends it: whole, and not masked."""
    return bytes([0x80 | opcode, len(payload)]) + payload


class StandInChannel:
    """A socket of the script's WebSocket client, with no network (`s13_hand_off.dial`). It reads
    the client's upgrade and its first frame, which it unmasks, and logs what is no secret of them,
    the token and the signature's token by their digests; then it answers as the world says for
    the channel opened so many times before, or as the service would, by the stand-in plugin's
    rule (`serves`): a data message for a session it opens, a close for one it does not. A `recv`
    with nothing to give is a timeout, as the bound's end."""

    def __init__(self, host: str, port: int, seconds: float) -> None:
        world = json.loads(os.environ[WORLD])
        before = len(lines("dial"))
        seen("dial", host=host, port=port)
        self.answer: str | None = world["channel"][before] if before < len(world["channel"]) else None
        self.host, self.port, self.timeouts = host, port, [seconds]
        self.sent, self.out, self.later, self.head, self.frames, self.blocking = b"", b"", b"", None, 0, True
        self.headers: dict[str, str] = {}

    def settimeout(self, seconds: float) -> None:
        self.timeouts.append(seconds)
        self.blocking = True

    def setblocking(self, blocking: bool) -> None:
        self.blocking = blocking

    def sendall(self, data: bytes) -> None:
        self.sent += data
        if self.head is None:
            if b"\r\n\r\n" not in self.sent:
                return
            head, _, self.sent = self.sent.partition(b"\r\n\r\n")
            self.head, *fields = head.decode().split("\r\n")
            self.headers = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in fields)}
            if self.answer in ("refused", "bad_status", "interim_refused"):
                status = "40 Invalid" if self.answer == "bad_status" else "403 Forbidden"
                # An interim answer may come before the final one (RFC 9110, section 15.2).
                interim = "HTTP/1.1 100 Continue\r\nX-Interim: 1\r\n\r\n" if self.answer == "interim_refused" else ""
                self.out = f"{interim}HTTP/1.1 {status}\r\nContent-Length: 0\r\n\r\n".encode()
                return
            accept = s13_hand_off.WEBSOCKET_GUID if self.answer == "wrong_accept" else ""
            key = self.headers["sec-websocket-key"] + s13_hand_off.WEBSOCKET_GUID
            value = base64.b64encode(hashlib.sha1((accept or key).encode()).digest()).decode()
            switch = "" if self.answer == "incomplete_upgrade" else "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            switch += {
                # What the client did not offer, a second accept value, and a connection list
                # split over two field lines, which is one list (RFC 9110, section 5.3).
                "extension": "Sec-WebSocket-Extensions: permessage-deflate\r\n",
                "subprotocol": "Sec-WebSocket-Protocol: unoffered\r\n",
                "empty_extension": "Sec-WebSocket-Extensions:\r\n",
                "empty_subprotocol": "Sec-WebSocket-Protocol: \r\n",
                "two_accepts": "Sec-WebSocket-Accept: another\r\n",
                "split_connection": "Connection: keep-alive\r\n",
            }.get(self.answer or "", "")
            self.out = f"HTTP/1.1 101 Switching Protocols\r\n{switch}Sec-WebSocket-Accept: {value}\r\n\r\n".encode()
            if self.answer == "early":
                # A data message before the request to open, and nothing after it.
                self.out += frame(s13_hand_off.BINARY, b"x")
            elif self.answer == "queued":
                # The same, already arrived, but given by a read of its own after the answer's.
                self.later = frame(s13_hand_off.BINARY, b"x")
            elif self.answer == "early_close":
                # A close at once after the upgrade, before the request to open went out.
                self.later = frame(s13_hand_off.PING) + frame(s13_hand_off.CLOSE)
            return
        # A client's frame: its header, its mask, its masked payload, all of it in one `sendall`.
        first, masked, second = self.sent[0], bool(self.sent[1] & 0x80), self.sent[1] & 0x7F
        at = 2 + {126: 2, 127: 8}.get(second, 0)
        size = int.from_bytes(self.sent[2:at]) if second >= 126 else second
        mask, payload = self.sent[at : at + 4], self.sent[at + 4 : at + 4 + size]
        self.sent = self.sent[at + 4 + size :]
        self.frames += 1
        request = json.loads(bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload)))
        address = f"wss://{self.headers['host']}{self.head.split()[1]}"
        signature = self.headers.get("authorization", "")
        query = parse_qs(urlsplit(address).query)
        served = serves(address, self.headers, request["TokenValue"]) if self.answer is None else None
        opened = self.answer in ("data", "split_connection") or served is True
        seen(
            "channel",
            opcode=first & 0x0F,
            masked=masked,
            request={name: value for name, value in request.items() if name != "TokenValue"},
            token=digest(request["TokenValue"]),
            address=digest(address),
            # Of a query signature, what is no secret: its moment and its life.
            signature={name: query[name][0] for name in ("X-Amz-Date", "X-Amz-Expires") if name in query},
            signed_by=digest(self.headers["x-amz-security-token"]) if "x-amz-security-token" in self.headers else None,
            # Of the upgrade's signature, its key by its digest and its scope after the date.
            key=digest(signature.partition("Credential=")[2].partition("/")[0]) if signature else None,
            scope=signature.partition(",")[0].split("/")[2:] if signature else None,
        )
        if self.answer == "masked":
            self.out += bytes([0x82, 0x80 | 1]) + os.urandom(5)
        elif self.answer == "cut_data":
            # A binary frame whose extended length never arrives, and a close whose payload never does.
            self.out += bytes([0x80 | s13_hand_off.BINARY, 126])
        elif self.answer == "cut_close":
            self.out += bytes([0x80 | s13_hand_off.CLOSE, 2])
        elif self.answer == "long_data":
            # A whole binary frame of more than a mebibyte.
            payload = bytes(2**20 + 1)
            self.out += bytes([0x80 | s13_hand_off.BINARY, 127]) + len(payload).to_bytes(8) + payload
        elif self.answer == "reserved":
            # A binary frame with a reserved bit, though no extension was agreed.
            self.out += bytes([0xC0 | s13_hand_off.BINARY, 1]) + b"x"
        elif self.answer == "bad_close":
            # A close whose body is one byte of a status code.
            self.out += frame(s13_hand_off.CLOSE, b"x")
        elif self.answer == "wide_data":
            # A binary frame of one byte whose length takes 16 bits: not its fewest bytes.
            self.out += bytes([0x80 | s13_hand_off.BINARY, 126, 0, 1]) + b"x"
        elif self.answer == "wide_close":
            self.out += bytes([0x80 | s13_hand_off.CLOSE, 126, 0, 0])
        elif self.answer == "bad_text":
            # A text message that is no UTF-8, then a close.
            self.out += frame(s13_hand_off.TEXT, b"\xff") + frame(s13_hand_off.CLOSE)
        elif self.answer == "unassigned_close":
            # A close with a code that is neither defined nor registered.
            self.out += frame(s13_hand_off.CLOSE, (2000).to_bytes(2))
        elif opened:
            # The agent's handshake request is binary; the close after it is too late to matter.
            self.out += frame(s13_hand_off.PING) + frame(s13_hand_off.BINARY, b"handshake") + frame(s13_hand_off.CLOSE)
        elif self.answer == "closed" or (self.answer is None and served is False):
            self.out += frame(s13_hand_off.TEXT, b"{}") + frame(s13_hand_off.CLOSE)

    def recv(self, most: int) -> bytes:
        if not self.out:
            self.out, self.later = self.later, b""
        if not self.out:
            raise TimeoutError if self.blocking else BlockingIOError
        given, self.out = self.out[:most], self.out[most:]
        return given

    def close(self) -> None:
        seen("channel_closed", frames=self.frames, unsent=len(self.sent))


def serves(address: str, headers: dict[str, str], token: str) -> bool | None:
    """Whether the service opens a data channel, by the stand-in plugin's rule (`opens` in
    `STAND_IN`): for a session `StartSession` answered with, with its own address, before any
    signature, and its own token, that was not ended; and, signed with a session's credentials,
    only for those that started it. A world `unchecked` asks only for the session's own token, of
    a session not ended: neither the address nor who signed is checked.

    An ended session is opened as a live one for the world's `ended_opens` seconds after its end,
    by the run's clock, gives no answer (None) for `ended_silent` seconds after those, and is
    refused from then on: by default at once."""
    world = json.loads(os.environ[WORLD])
    signer = headers.get("x-amz-security-token")
    form = "session" if signer else "signed" if "&X-Amz-" in address else None
    if form in world["closed"]:
        return False
    if world["lax"]:
        return True
    name = urlsplit(address).path.rpartition("/")[2]
    given = {
        "SessionId": digest(name),
        "StreamUrl": digest(address.partition("&X-Amz-")[0]),
        "TokenValue": digest(token),
    }
    checked = ("SessionId", "TokenValue") if world["unchecked"] else tuple(given)
    starters = [
        line["starter"]
        for line in lines("start")
        if line.get("issued") and all(line["issued"][name] == given[name] for name in checked)
    ]
    if not starters:
        return False
    ends = [line.get("at") for line in lines("end") if line["session"] == given["SessionId"]]
    if ends:
        now = moment()
        since = float("inf") if ends[0] is None or now is None else now - ends[0]
        if since >= world["ended_opens"]:
            return None if since < world["ended_opens"] + world["ended_silent"] else False
    return world["unchecked"] or signer is None or digest(signer) == starters[0]


class World:
    """One machine and one account: the programs on the `PATH`, the proxy's command line, the
    machine's own environment, and how the host and the account behave, which `changes` alter.
    One of them, `platform`, is the system the machine is given as: this one's unless named."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
        platform: str = changes.pop("platform", sys.platform)
        self.state, self.temporary, self.platform = folder / "state", folder / "temporary", platform
        windows = platform == "win32"
        # Where this machine's plugin reads its logging configuration: no file until a test makes
        # it. On Windows, the installer's folder, under the one `ProgramFiles` names.
        self.logging = folder / "plugin" / "seelog.xml"
        self.installed = folder / "Program Files" / "Amazon" / "SessionManagerPlugin" / "seelog.xml"
        for emptied in (self.state, self.logging.parent, folder / "Program Files"):
            shutil.rmtree(emptied, ignore_errors=True)
        for made in (self.state, self.logging.parent, self.temporary, folder / "programs", folder / "home"):
            made.mkdir(exist_ok=True)
        monkeypatch.setattr(s13_hand_off, "PLUGIN_LOGGING", self.logging)
        # The script's WebSocket client reaches no network: its socket is the stand-in channel.
        monkeypatch.setattr(s13_hand_off, "dial", StandInChannel)
        monkeypatch.setenv("ProgramFiles", str(folder / "Program Files"))
        (self.state / "stand-in").write_text(STAND_IN)
        versions = {
            hosts_fixture.PLUGIN: '[ "$1" = --version ] && echo 1.2.764.0 && exit 0\n',
            "ssh": f'[ "$1" = -V ] && echo "{OPENSSH[platform]}" >&2 && exit 0\n',
        }
        for name in ("ssh", "scp", "ssh-keygen", hosts_fixture.PLUGIN):
            version = versions.get(name, "")
            run = f"exec '{sys.executable}' -I -S '{self.state}/stand-in' {name} \"$@\""
            for other in (folder / "programs" / name, folder / "programs" / f"{name}.exe"):
                other.unlink(missing_ok=True)
            program = folder / "programs" / (f"{name}.exe" if windows else name)
            program.write_text(f"#!/bin/sh\n{version}{run}\n")
            program.chmod(0o755)
            if windows:
                # What the shared module's machine check finds there by the name alone, through
                # Windows' own lookup: here a stub, which answers the check and runs nothing.
                stub = folder / "programs" / name
                stub.write_text(f"#!/bin/sh\n{version if name == hosts_fixture.PLUGIN else ''}exit 97\n")
                stub.chmod(0o755)
        (self.state / "proxy").write_text(PROXY.format(paths=[str(REPO / "spikes"), str(REPO / "tests/unit/spikes")]))
        monkeypatch.setattr(s13_hand_off, "PROXY", (sys.executable, str(self.state / "proxy"), "proxy"))
        monkeypatch.setattr(tempfile, "tempdir", str(self.temporary))
        monkeypatch.setenv("PATH", str(folder / "programs"))
        monkeypatch.setenv("HOME", str(folder / "home"))
        monkeypatch.setenv(PLATFORM, platform)
        monkeypatch.setenv(PLUGIN_LOGGING, str(self.logging))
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
            # The run's cases: a service that opens every data channel, the codes that differ from
            # `EXPECTED_CODES`, a copy that comes back changed, a forwarded port that is another's.
            "lax": False,
            "unchecked": False,
            "codes": {},
            "corrupts": False,
            "forwards": True,
            # The client run's: a service closed to an access (`signed`, the hand-off's address, or
            # `session`, the fallback's credentials), an `ssh` that
            # checks no host key, and an `ssh` that starts its proxy command as Windows' does.
            "closed": [],
            "checks": True,
            "windows": windows,
            # The stand-in channel's answer to the client's opening so many times before (`READINGS`),
            # or None for the service's own.
            "channel": [],
            # The seconds after its end for which an ended session's token still opens it, and
            # those after them for which the service gives it no answer (`serves`).
            "ended_opens": 0,
            "ended_silent": 0,
        }
        monkeypatch.setenv(WORLD, json.dumps(behaviour | changes))
        self.account = Account()
        self.host: hosts_fixture.Host | None = None
        self.unrelated: dict[str, str] = {}

    def connect(
        self, access: Access = Access.HAND_OFF, credentials: Credentials = Credentials.NONE, **given: Any
    ) -> hosts_fixture.Connection:
        """One run of the script, with one connection to a host of its own."""
        with s13_hand_off.Run(
            session=self.account, clock=lambda: 0.0, sleep=lambda _: None, platform=self.platform
        ) as run:
            self.host, self.unrelated = run.launch(), run.unrelated
            return run.connect(self.host, HOST_KEY, "true", access=access, credentials=credentials, **given)

    def log(self, by: str | None = None) -> list[dict[str, Any]]:
        """What the stand-ins of one name, or of every name, saw, in order."""
        return lines(by)

    @property
    def instance(self) -> str:
        assert self.host is not None
        return self.host.instance


EMPTY = digest("")
WRITTEN = digest(f"rhi-host {HOST_KEY}\n")
# The owner's credentials as the SDK names them for a client, each by its digest.
OWNED = dict(zip(("aws_access_key_id", "aws_secret_access_key", "aws_session_token"), map(digest, OWNER), strict=True))


def handed(folder: Path, **changes: Any) -> dict[str, Any]:
    """What a connection's hand-off file holds, for a known-hosts file of `folder` with no entry."""
    (folder / "known-hosts-1").touch()
    given = {
        "instance": NAMED,
        "access": "hand-off",
        "credentials": "none",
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
    # Of what the plugin wrote, `ssh` was given SSH's lines alone: the line that names the session,
    # which the plugin writes first, did not reach it.
    assert read["early"] == 0

    # It was written as a new file renamed over the old: the file `ssh` held open from its start is
    # another one, still empty, the name now leads to the key, and no other file is left beside it.
    assert read["replaced"]
    assert (read["held"], read["known_hosts"]) == (EMPTY, WRITTEN)
    assert read["beside"] == ["hand-off-1", "key-1", "key-1.pub", "known-hosts-1"]


@pytest.mark.parametrize("size", [1, 3, 4096])
def test_the_proxy_gives_ssh_only_what_follows_ssh_s_first_line(size: int) -> None:
    def given(written: bytes) -> bytes:
        parts = iter([written[at : at + size] for at in range(0, len(written), size)])
        return b"".join(s13_hand_off.relayed(lambda _most: next(parts, b"")))

    ssh = b"SSH-2.0-a-stand-in\r\n\x00\x00\nSSH-not-a-line-to-drop\n\xff"
    # The plugin's own lines, the one that names its session among them, and a line that only
    # begins like SSH's, come before; what follows SSH's first line is given whole, whatever it is.
    assert (
        given(b"\nStarting session with SessionId: " + SESSION["SessionId"].encode() + b"\nSSH is next\n" + ssh) == ssh
    )
    assert given(ssh) == ssh
    # A plugin that never comes as far as SSH gives nothing.
    assert given(b"\nStarting session with SessionId: a-session\nSS") == b""
    assert given(b"") == b""


def test_a_known_hosts_file_another_connection_reads_is_written_once_it_is_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses a rename over a file that another program holds open, as the `ssh` of a
    # second connection of an editor does while it reads the file: the proxy tries again.
    known_hosts, replace, refused = tmp_path / "known-hosts-1", os.replace, [0]
    known_hosts.touch()
    monkeypatch.setattr(s13_hand_off, "HELD_OPEN_EVERY", 0.0)

    def held_open(times: int) -> Callable[..., None]:
        def replaced(source: str, target: Path) -> None:
            if refused[0] < times:
                refused[0] += 1
                raise PermissionError(13, MESSAGE)
            replace(source, target)

        return replaced

    monkeypatch.setattr(os, "replace", held_open(2))
    s13_hand_off.write_known_hosts(known_hosts, HOST_KEY)
    assert (refused[0], known_hosts.read_text()) == (2, f"rhi-host {HOST_KEY}\n")
    # A file that is never let go: the proxy gives up, the file is as it was, and nothing is left beside it.
    monkeypatch.setattr(os, "replace", held_open(10**6))
    with pytest.raises(PermissionError):
        s13_hand_off.write_known_hosts(known_hosts, OTHER_KEY)
    assert known_hosts.read_text() == f"rhi-host {HOST_KEY}\n"
    assert [file.name for file in tmp_path.iterdir()] == ["known-hosts-1"]


def signed_at(
    moment: str,
    monkeypatch: pytest.MonkeyPatch,
    credentials: SdkCredentials | None = None,
    address: str = SESSION["StreamUrl"],
) -> str:
    """What the SDK's query signer gives a session's address at `moment`, with `credentials`, the
    owner's unless given, for a GET, the service of the data channel and the region, for 60 seconds."""
    at = datetime.strptime(moment, "%Y%m%dT%H%M%SZ")
    request = AWSRequest(method="GET", url=address)
    with monkeypatch.context() as patch:
        patch.setattr(botocore.auth, "get_current_datetime", lambda *_, **__: at)
        SigV4QueryAuth(credentials or SdkCredentials(*OWNER), "ssmmessages", REGION, expires=60).add_auth(request)
    return str(request.url)


def test_the_sessions_of_the_hand_off_and_of_the_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The names the script looks for are the stack's.
    stack = constants("src/rhi/hosts/connect.py")
    assert (s13_hand_off.ROLE_PATH, s13_hand_off.HOST_DOCUMENT) == (stack["ROLE_PATH"], stack["DOCUMENT_NAME"])
    assert (s13_hand_off.START_SESSION, s13_hand_off.OPEN_DATA_CHANNEL) == (
        stack["START_SESSION"],
        stack["OPEN_DATA_CHANNEL"],
    )
    plain = {name: digest(value) for name, value in SESSION.items()}
    switch = {SWITCH: digest("true")}

    def started(access: Access, credentials: Credentials) -> tuple[World, dict[str, Any], dict[str, Any]]:
        """A connection that ran: its world, how its session was started and what the plugin saw."""
        world = World(tmp_path, monkeypatch)
        assert world.connect(access, credentials).outcome is Outcome.RAN
        (start,), (plugin,) = world.log("start"), world.log(hosts_fixture.PLUGIN)
        assert plugin["rest"] == [REGION, "StartSession"]
        # Whatever the access, the session is started with the stack's document and no parameter.
        assert start["asked"] == {"DocumentName": STACK_DOCUMENT}
        return world, start, plugin

    # The hand-off: the owner's credentials start the session, and the plugin has the address with
    # the query signature the SDK's signer gives for those credentials at the same moment, valid 60
    # seconds, the token and the session's ID as they were. With the credentials `none` it has the
    # switch and no variable of AWS's, the machine's own included; with `unrelated`, the run's
    # made-up access key and secret, and no switch.
    for credentials in (Credentials.NONE, Credentials.UNRELATED):
        world, start, plugin = started(Access.HAND_OFF, credentials)
        assert start["keys"] == OWNED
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

    # The fallback: the role found under its path is assumed for 900 seconds, under a session
    # policy that allows a session on the one instance and the stack's document alone, the data
    # channel, and nothing else: never the default shell's document. Those credentials start the
    # session, and the plugin has them as its three variables, with no other variable of AWS's and
    # no switch.
    world, start, plugin = started(Access.FALLBACK, Credentials.SESSION)
    granted = assumed()
    variables = {
        "AWS_ACCESS_KEY_ID": granted["AccessKeyId"],
        "AWS_SECRET_ACCESS_KEY": granted["SecretAccessKey"],
        "AWS_SESSION_TOKEN": granted["SessionToken"],
    }
    assert world.account.iam.asked == ["/rhi/hosts-connect/"]
    (call,) = world.account.sts.calls
    assert (call["RoleArn"], call["DurationSeconds"]) == (ROLE, 900)
    assert policy_of(call, world.instance)
    assert start["keys"] == {
        "aws_access_key_id": digest(granted["AccessKeyId"]),
        "aws_secret_access_key": digest(granted["SecretAccessKey"]),
        "aws_session_token": digest(granted["SessionToken"]),
    }
    assert (plugin["session"], plugin["signature"]) == (plain, {})
    assert plugin["environment"] == {name: digest(value) for name, value in variables.items()}
    # Two assumptions are two callers: each has a role session name of its own.
    world.connect(Access.FALLBACK, Credentials.SESSION)
    first, second = (call["RoleSessionName"] for call in world.account.sts.calls)
    assert first != second

    # An access is tried with the credentials the design gives it, and no other.
    world = World(tmp_path, monkeypatch)
    for access, credentials in (
        (Access.HAND_OFF, Credentials.SESSION),
        (Access.FALLBACK, Credentials.NONE),
        (Access.FALLBACK, Credentials.UNRELATED),
    ):
        with pytest.raises(ValueError, match="section 6.2"):
            world.connect(access, credentials)
    assert not world.log("ssh")


def policy_of(call: dict[str, Any], instance: str) -> bool:
    """Whether an assumption of the connect role was asked under the fallback's session policy:
    `ssm:StartSession` on the one instance and the stack's document alone, the data channel of the
    account's sessions, nothing else, and nowhere the default shell's document."""
    statements = json.loads(call["Policy"])["Statement"]
    assert [set(statement) for statement in statements] == [{"Effect", "Action", "Resource"}] * 2
    assert {statement["Effect"] for statement in statements} == {"Allow"}
    assert RUN_SHELL not in call["Policy"]
    allowed = {statement["Action"]: statement["Resource"] for statement in statements}
    return allowed == {
        "ssm:StartSession": [
            f"arn:aws:ec2:{REGION}:123456789012:instance/{instance}",
            f"arn:aws:ssm:{REGION}:123456789012:document/{STACK_DOCUMENT}",
        ],
        "ssmmessages:OpenDataChannel": f"arn:aws:ssm:{REGION}:123456789012:session/*",
    }

def test_the_session_reaches_the_plugin_in_its_environment_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The script itself was started with a session in the variable: a session the proxy starts and
    # one the script gives it are each the plugin's alone, and the inherited one reaches no one.
    world = World(tmp_path, monkeypatch)
    inherited, given = a_session(5), a_session(6)
    monkeypatch.setenv(hosts_fixture.SESSION_VARIABLE, hosts_fixture.session_of(inherited))
    assert world.connect().outcome is Outcome.RAN
    world.connect(session=given)

    # The plugin's command line is the variable's name, the region and `StartSession`, and the
    # variable held the session, as the AWS CLI hands it.
    plugins = world.log(hosts_fixture.PLUGIN)
    assert [[plugin["first"], *plugin["rest"]] for plugin in plugins] == [
        [hosts_fixture.SESSION_VARIABLE, REGION, "StartSession"]
    ] * 2
    # The first, the hand-off's session the proxy started, its address signed; the second, the
    # one the script gave, as it is.
    first, second = plugins
    assert {name: first["session"][name] for name in ("SessionId", "TokenValue")} == {
        name: digest(SESSION[name]) for name in ("SessionId", "TokenValue")
    }
    assert second["variable"] == digest(hosts_fixture.session_of(given))

    # No session's ID, address or token is on a command line a stand-in saw, the proxy command
    # `ssh` was given among them, or in the environment of `ssh`, which the proxy is started with.
    parts = [value for session in (SESSION, inherited, given) for value in session.values()]
    whole = [hosts_fixture.session_of(session) for session in (SESSION, inherited, given)]
    started = [line for line in world.log("ssh") if "arguments" in line]
    assert len(started) == 2
    command_lines = [line["arguments"] for line in started] + [[plugin["first"], *plugin["rest"]] for plugin in plugins]
    assert not [word for words in command_lines for word in words if any(part in word for part in parts)]
    for line in started:
        assert hosts_fixture.SESSION_VARIABLE not in line["environment"]
        assert not set(line["environment"].values()) & {digest(value) for value in parts + whole}


# The cases that ask once whether a session's data channel opens, each read after its control, and
# which of the sessions `StartSession` answered with in the case gives the case its token: the
# last, or, for the canary, the one before its control's. `opens_an_ended_session` asks it once at
# each of its delays.
ENDED = "opens_an_ended_session"
UNTIL_REFUSED = "seconds_until_refused_after_session_end"
DELAYS = [str(seconds) for seconds in s13_hand_off.ENDED_SECONDS]
OPENINGS = {
    "token_opens_another_session": -1,
    "opens_with_a_broken_signature": -2,
    "opens_a_session_it_did_not_start": -1,
}
# The access of each one's row.
ACCESS_OF = {name: "fallback" if name == "opens_a_session_it_did_not_start" else "hand-off" for name in OPENINGS}
# What each answer of the stand-in channel (`StandInChannel`), in place of the service's own, makes
# of the row: true, false, or none.
READINGS = {
    "data": True,
    "refused": False,
    "closed": False,
    "silent": None,
    "wrong_accept": None,
    "incomplete_upgrade": None,
    "early": None,
    "masked": None,
    "cut_data": None,
    "cut_close": None,
    "queued": None,
    "long_data": True,
    "reserved": None,
    "bad_close": None,
    "bad_status": None,
    "extension": None,
    "subprotocol": None,
    "empty_extension": None,
    "empty_subprotocol": None,
    "two_accepts": None,
    "split_connection": True,
    "wide_data": None,
    "wide_close": None,
    "bad_text": None,
    "unassigned_close": None,
    "interim_refused": False,
    "early_close": False,
}
# The answers that leave the request to open unsent: no valid upgrade, or data or a close before
# the request.
UNASKED = (
    "refused", "wrong_accept", "incomplete_upgrade", "early", "queued", "bad_status", "extension", "subprotocol",
    "empty_extension", "empty_subprotocol", "two_accepts", "interim_refused", "early_close",
)


@pytest.mark.parametrize("name", list(OPENINGS))
@pytest.mark.parametrize("answer", list(READINGS))
def test_an_opening_is_read_from_the_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], name: str, answer: str
) -> None:
    # The control opens, and the case's own opening is answered as `answer`.
    world = World(tmp_path, monkeypatch, channel=["data", answer])
    with cases_of(world) as tried:
        before = (len(world.log(hosts_fixture.PLUGIN)), len(world.log("ssh")))
        tried.attempt(name, tried.cases()[name])
    printed = capfd.readouterr().out.splitlines()

    # The row is the channel's answer alone: true for a data message after the request to open,
    # false for the upgrade refused or a close before any data, and none for anything else, which
    # leaves the case not tried.
    row = READINGS[answer]
    assert values(tried.rows, name, "access") == ({} if row is None else {(ACCESS_OF[name],): row})
    assert (f"{name}: {s13_hand_off.NOT_TRIED}" in printed) is (row is None)
    # No plugin was started for the reading, and no `ssh`.
    assert (len(world.log(hosts_fixture.PLUGIN)), len(world.log("ssh"))) == before

    # Two channels were dialled within the bound, the control's first, and each closed with
    # nothing sent but, once the upgrade was answered, the one masked request to open. The
    # case's carried the token of its session.
    dialled = world.log("dial")
    assert [(line["host"], line["port"]) for line in dialled] == [(STREAM_HOST, 443)] * 2
    _, closed = world.log("channel_closed")
    asked = answer not in UNASKED
    assert (closed["frames"], closed["unsent"]) == (int(asked), 0)
    control, *requests = world.log("channel")
    assert len(requests) == int(asked)
    issued = [line["issued"] for line in world.log("start") if line["issued"]]
    assert control["token"] != issued[OPENINGS[name]]["TokenValue"]
    if asked:
        (request,) = requests
        assert (request["opcode"], request["masked"]) == (1, True)
        assert request["token"] == issued[OPENINGS[name]]["TokenValue"]
        assert set(request["request"]) == {"MessageSchemaVersion", "RequestId", "ClientId", "ClientVersion"}
        assert request["request"]["ClientVersion"] == LABELS["plugin"]
        # The fallback's opening is signed with the connect role's credentials, as the plugin
        # holding them signs it, and so is its control's; an address the hand-off signed carries
        # its own signature, and is opened as it is.
        role = name == "opens_a_session_it_did_not_start"
        for line in (control, request):
            assert line["signed_by"] == (digest(ASSUMED["SessionToken"]) if role else None)
            assert line["key"] == (digest(ASSUMED["AccessKeyId"]) if role else None)
            assert line["scope"] == ([REGION, s13_hand_off.SERVICE, "aws4_request"] if role else None)


@pytest.mark.parametrize("name", list(OPENINGS))
@pytest.mark.parametrize("control", ["refused", "closed", "silent", "cut_data"])
def test_a_case_whose_control_did_not_open_is_not_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], name: str, control: str
) -> None:
    # The control is refused, or gives no answer: the case's own opening is never tried, and it
    # has no row, whatever the channel would have answered it.
    world = World(tmp_path, monkeypatch, channel=[control, "data"])
    with cases_of(world) as tried:
        tried.attempt(name, tried.cases()[name])
    assert len(world.log("dial")) == 1
    assert values(tried.rows, name, "access") == {}
    assert f"{name}: {s13_hand_off.NOT_TRIED}" in capfd.readouterr().out.splitlines()


@pytest.mark.parametrize("answer", list(READINGS))
def test_an_ended_session_s_opening_is_read_from_the_channel_at_each_delay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], answer: str
) -> None:
    # At each delay the control opens, and the ended session's opening is answered as `answer`:
    # a row at each delay, or, for no answer, none and `not tried` with the delay.
    world = World(tmp_path, monkeypatch, channel=["data", answer] * len(DELAYS))
    with cases_of(world) as tried:
        tried.attempt(ENDED, tried.cases()[ENDED])
    printed = capfd.readouterr().out.splitlines()
    row = READINGS[answer]
    assert values(tried.rows, ENDED, "access", "seconds") == (
        {} if row is None else {("hand-off", seconds): row for seconds in DELAYS}
    )
    for seconds in DELAYS:
        assert (f"{ENDED} hand-off {seconds}: {s13_hand_off.NOT_TRIED}" in printed) is (row is None)
    assert values(tried.rows, UNTIL_REFUSED) == ({(): 0} if row is False else {})
    assert len(world.log("dial")) == 2 * len(DELAYS)
    assert not world.log(hosts_fixture.PLUGIN)


@pytest.mark.parametrize("control", ["refused", "closed", "silent", "cut_data"])
def test_a_delay_whose_control_did_not_open_is_not_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], control: str
) -> None:
    # Each delay's control is refused, or gives no answer: no ended session's token is given.
    world = World(tmp_path, monkeypatch, channel=[control] * len(DELAYS))
    with cases_of(world) as tried:
        tried.attempt(ENDED, tried.cases()[ENDED])
    printed = capfd.readouterr().out.splitlines()
    assert len(world.log("dial")) == len(DELAYS)
    assert not [row for row in tried.rows if row.name in (ENDED, UNTIL_REFUSED)]
    assert [line for line in printed if line.startswith(ENDED)] == [
        f"{ENDED} hand-off {seconds}: {s13_hand_off.NOT_TRIED}" for seconds in DELAYS
    ]


def test_a_delay_whose_session_was_not_ended_is_not_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, monkeypatch)
    with cases_of(world) as tried:
        monkeypatch.setattr(tried.run, "ended", lambda _session: False)
        tried.attempt(ENDED, tried.cases()[ENDED])
    printed = capfd.readouterr().out.splitlines()
    assert not world.log("dial")
    assert not [row for row in tried.rows if row.name in (ENDED, UNTIL_REFUSED)]
    assert sum(line.endswith(f": {s13_hand_off.NOT_TRIED}") for line in printed) == len(DELAYS)


def test_an_ended_session_s_token_is_tried_at_each_delay_after_its_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A service that opens an ended session's token for 20 seconds after its end, and refuses it
    # after.
    world = World(tmp_path, monkeypatch, ended_opens=20)
    clock = Clock(world.state, [])
    # By the run's clock, and by the digest of each session's token: when the case started each
    # session, when the end of each one it ended returned, which takes `ending_takes` seconds after
    # it was asked for, and when, and to what address, it had one signed afresh.
    ending_takes = 10.0
    started: dict[str, float] = {}
    ended: dict[str, float] = {}
    signed: dict[str, tuple[float, str]] = {}
    with cases_of(world, clock) as tried:
        run = tried.run
        open_session, end, afresh = run.open_session, run.ended, run.afresh

        def opened(host: hosts_fixture.Host, **given: Any) -> dict[str, str]:
            session = open_session(host, **given)
            started[digest(session["TokenValue"])] = clock.now
            return session

        def ending(session: dict[str, str]) -> bool:
            clock.now += ending_takes
            gone = end(session)
            ended[digest(session["TokenValue"])] = clock.now
            return gone

        def signing(session: dict[str, str]) -> dict[str, str]:
            answer = afresh(session)
            signed[digest(session["TokenValue"])] = (clock.now, digest(answer["StreamUrl"]))
            return answer

        monkeypatch.setattr(run, "open_session", opened)
        monkeypatch.setattr(run, "ended", ending)
        monkeypatch.setattr(run, "afresh", signing)
        tried.attempt(ENDED, tried.cases()[ENDED])

    # Each delay, in its order: its control's token, then the token of a session ended for that
    # delay alone, its address signed afresh once. Twelve tokens, each given once, none to a plugin.
    channels = world.log("channel")
    tokens = [line["token"] for line in channels]
    controls, given = tokens[::2], tokens[1::2]
    assert len(tokens) == len(set(tokens)) == 2 * len(DELAYS)
    assert list(ended) == list(signed) == given
    assert set(started) == set(tokens)
    assert not world.log(hosts_fixture.PLUGIN)
    for seconds, control, token, channel in zip(
        s13_hand_off.ENDED_SECONDS, controls, given, channels[1::2], strict=True
    ):
        # The ended session's address signed, and its control started, once the delay had passed
        # since its end returned; and that address, signed then, is the one its token went with.
        moment, address = signed[token]
        assert moment - ended[token] >= seconds
        assert started[control] - ended[token] >= seconds
        assert channel["address"] == address and channel["signature"]
    rows = values(tried.rows, ENDED, "access", "seconds")
    assert rows == {("hand-off", seconds): int(seconds) < 20 for seconds in DELAYS}
    assert [(row.value, row.unit, row.labels["access"]) for row in tried.rows if row.name == UNTIL_REFUSED] == [
        (30, "s", "hand-off")
    ]


@pytest.mark.parametrize("name", [*OPENINGS, ENDED])
def test_a_session_is_sent_only_to_a_host_the_plugin_trusts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # A stream address on a host the plugin at the pinned release would not open: the client dials
    # nothing, so neither the session's token nor a signature leaves the machine, and the case
    # gets no row.
    world = World(tmp_path, monkeypatch, channel=["data", "data"])
    with cases_of(world) as tried:
        start = tried.run.open_session

        def elsewhere(host: hosts_fixture.Host, **given: Any) -> dict[str, str]:
            answer = start(host, **given)
            return answer | {"StreamUrl": answer["StreamUrl"].replace(STREAM_HOST, "ssmmessages.example.com")}

        monkeypatch.setattr(tried.run, "open_session", elsewhere)
        tried.attempt(name, tried.cases()[name])

    assert not world.log("dial")
    assert not world.log("channel")
    assert values(tried.rows, name, "access") == {}

@pytest.mark.parametrize(
    ("host", "trusted"),
    [
        (STREAM_HOST, True),
        (f"ssmmessages-fips.{REGION}.amazonaws.com", True),
        (f"ssmmessages.{REGION}.api.aws", True),
        ("ssmmessages.iad.amazon.com", True),
        (f"vpce-1234567890abcdef0.ssmmessages.{REGION}.vpce.amazonaws.com", True),
        ("ssmmessages.example.com", False),
        (f"ssmmessages.{REGION}.amazonaws.com.example.com", False),
        (f"ssm.{REGION}.amazonaws.com", False),
        (f"a.ssmmessages.{REGION}.amazonaws.com", False),
        (f"user@{STREAM_HOST}", False),
    ],
)
def test_the_stream_hosts_the_plugin_trusts(host: str, trusted: bool) -> None:
    assert s13_hand_off.stream_host_trusted(f"wss://{host}/v1/data-channel/s", REGION) is trusted
    assert s13_hand_off.stream_host_trusted(f"wss://{STREAM_HOST}/v1/data-channel/s", "") is False


@pytest.mark.parametrize("where", ["user_folder", "data_path"])
def test_a_local_sdk_model_cannot_choose_who_receives_a_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # A partitions model on the machine, which the SDK's default loader reads before its own, puts
    # the region in a partition whose suffix is `example.com`: the plugin, whose partitions are
    # compiled in, would not open a stream address there, so the client dials nothing.
    world = World(tmp_path, monkeypatch, channel=["data"])
    models = tmp_path / "models"
    models.mkdir()
    suffixes = {"dnsSuffix": "example.com", "dualStackDnsSuffix": "example.com"}
    (models / "partitions.json").write_text(
        json.dumps({"partitions": [{"regionRegex": f"^{REGION}$", "regions": {REGION: {}}, "outputs": suffixes}]})
    )
    if where == "user_folder":
        monkeypatch.setattr(botocore.loaders.Loader, "CUSTOMER_DATA_PATH", str(models))
    else:
        monkeypatch.setenv("AWS_DATA_PATH", str(models))
    address = SESSION["StreamUrl"].replace(STREAM_HOST, f"ssmmessages.{REGION}.example.com")
    credentials = SdkCredentials(ASSUMED["AccessKeyId"], ASSUMED["SecretAccessKey"], ASSUMED["SessionToken"])

    opened = s13_hand_off.open_channel(
        address, SESSION["TokenValue"], region=REGION, version=LABELS["plugin"], credentials=credentials
    )

    assert opened is None
    assert not world.log("dial")
    assert not world.log("channel")


def test_the_channel_s_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each wait on the channel is within what is left of `CHANNEL_SECONDS` from the dial, and once
    # they are over, nothing more is read: no answer.
    timeouts: list[float] = []
    now = [0.0]

    class Slow:
        def __init__(self, _host: str, _port: int, seconds: float) -> None:
            timeouts.append(seconds)

        def settimeout(self, seconds: float) -> None:
            timeouts.append(seconds)

        def sendall(self, _data: bytes) -> None:
            now[0] += s13_hand_off.CHANNEL_SECONDS / 2

        def recv(self, _most: int) -> bytes:
            now[0] += 1
            return b"HTTP/1.1 101"

        def close(self) -> None:
            pass

    monkeypatch.setattr(s13_hand_off, "dial", Slow)
    address, token = SESSION["StreamUrl"], SESSION["TokenValue"]
    assert s13_hand_off.open_channel(address, token, region=REGION, version="1", clock=lambda: now[0]) is None
    assert 0 < max(timeouts) <= s13_hand_off.CHANNEL_SECONDS
    assert now[0] <= s13_hand_off.CHANNEL_SECONDS + 1


def test_a_blocked_write_on_the_channel_waits_only_what_is_left_of_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    now, bound = [0.0], s13_hand_off.CHANNEL_SECONDS

    class Blocked:
        def __init__(self, _host: str, _port: int, seconds: float) -> None:
            self.timeout = seconds
            now[0] += 0.75 * bound

        def settimeout(self, seconds: float) -> None:
            self.timeout = seconds

        def sendall(self, _data: bytes) -> None:
            now[0] += self.timeout
            raise TimeoutError

        def close(self) -> None:
            pass

    monkeypatch.setattr(s13_hand_off, "dial", Blocked)
    address, token = SESSION["StreamUrl"], SESSION["TokenValue"]
    assert s13_hand_off.open_channel(address, token, region=REGION, version="1", clock=lambda: now[0]) is None
    assert now[0] <= bound


def test_data_that_arrives_while_the_request_is_made_is_no_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A data message the service writes while the client makes its request to open, and nothing
    # after the request: it came before the request went out, so the case is not tried. Its
    # control, before it, opened.
    world = World(tmp_path, monkeypatch, channel=["data", "silent"])
    channels: list[StandInChannel] = []
    made = s13_hand_off.opening_request

    class Kept(StandInChannel):
        def __init__(self, host: str, port: int, seconds: float) -> None:
            super().__init__(host, port, seconds)
            channels.append(self)

    def making(token: str, version: str) -> bytes:
        if len(channels) == 2:
            channels[1].later = frame(s13_hand_off.BINARY, b"early")
        return made(token, version)

    monkeypatch.setattr(s13_hand_off, "dial", Kept)
    monkeypatch.setattr(s13_hand_off, "opening_request", making)
    with cases_of(world) as tried:
        tried.attempt("token_opens_another_session", tried.token_opens_another_session)
    assert values(tried.rows, "token_opens_another_session", "access") == {}
    assert len(world.log("channel")) == 1, "the control's request alone"

def test_the_tls_context_counts_against_the_channel_s_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    # Making the TLS context takes most of the bound: the handshake waits only what is left.
    now, bound = [0.0], s13_hand_off.CHANNEL_SECONDS

    class Connection:
        def __init__(self, *_args: object) -> None:
            self.timeout = float(bound)

        def settimeout(self, seconds: float) -> None:
            self.timeout = seconds

        def connect(self, _address: object) -> None:
            pass

        def close(self) -> None:
            pass

    class Context:
        keylog_filename = None

        def wrap_socket(self, connection: Connection, **_kwargs: object) -> None:
            now[0] += connection.timeout
            raise TimeoutError

    def slow_context() -> Context:
        now[0] += 0.75 * bound
        return Context()

    monkeypatch.setattr(s13_hand_off.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        s13_hand_off.socket, "getaddrinfo", lambda *_args, **_kwargs: [(0, 0, 0, "", ("192.0.2.1", 443))]
    )
    monkeypatch.setattr(s13_hand_off.socket, "socket", Connection)
    monkeypatch.setattr(s13_hand_off.ssl, "create_default_context", slow_context)
    address, token = SESSION["StreamUrl"], SESSION["TokenValue"]
    assert s13_hand_off.open_channel(address, token, region=REGION, version="1", clock=lambda: now[0]) is None
    assert now[0] <= bound


def test_every_address_dialled_shares_the_channel_s_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    # A name with two addresses that never answer: both are tried within one `CHANNEL_SECONDS`,
    # not one each, and the channel gives no answer.
    now, bound = [0.0], s13_hand_off.CHANNEL_SECONDS
    tried: list[str] = []

    class Unanswered:
        def __init__(self, *_args: object) -> None:
            self.timeout = float(bound)

        def settimeout(self, seconds: float) -> None:
            self.timeout = seconds

        def connect(self, address: tuple[str, int]) -> None:
            tried.append(address[0])
            now[0] += self.timeout
            raise TimeoutError

        def close(self) -> None:
            pass

    candidates = [(0, 0, 0, "", (address, 443)) for address in ("192.0.2.1", "192.0.2.2")]
    monkeypatch.setattr(s13_hand_off.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(s13_hand_off.socket, "getaddrinfo", lambda *_args, **_kwargs: candidates)
    monkeypatch.setattr(s13_hand_off.socket, "socket", Unanswered)
    address, token = SESSION["StreamUrl"], SESSION["TokenValue"]
    assert s13_hand_off.open_channel(address, token, region=REGION, version="1", clock=lambda: now[0]) is None
    assert tried and now[0] <= bound


def test_the_channel_logs_no_traffic_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Whatever `SSLKEYLOGFILE` the script was started with, no key that reads the channel's
    # traffic, and the token in it, is written.
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keys"))
    keys: list[object] = []

    class Connection:
        def __init__(self, *_args: object) -> None:
            pass

        def settimeout(self, _seconds: float) -> None:
            pass

        def connect(self, _address: object) -> None:
            pass

        def close(self) -> None:
            pass

    def handshake(context: ssl.SSLContext, *_args: object, **_kwargs: object) -> None:
        keys.append(context.keylog_filename)
        raise OSError

    monkeypatch.setattr(
        s13_hand_off.socket, "getaddrinfo", lambda *_args, **_kwargs: [(0, 0, 0, "", ("192.0.2.1", 443))]
    )
    monkeypatch.setattr(s13_hand_off.socket, "socket", Connection)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", handshake)
    address, token = SESSION["StreamUrl"], SESSION["TokenValue"]
    assert s13_hand_off.open_channel(address, token, region=REGION, version="1") is None
    assert keys == [None]


def test_no_program_the_script_asks_is_given_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Whatever the script was started with, the programs whose versions it reads are started
    # without the session's variable, as `ssh` is when it connects.
    monkeypatch.setenv(hosts_fixture.SESSION_VARIABLE, hosts_fixture.session_of(SESSION))
    programs, marker = tmp_path / "programs", tmp_path / "given"
    programs.mkdir()
    for name, flag, said in (
        ("ssh", "-V", OPENSSH["linux"] + '" >&2'),
        (hosts_fixture.PLUGIN, "--version", '1.2.896.0"'),
    ):
        found = programs / name
        found.write_text(
            f'#!/bin/sh\n[ "$1" = {flag} ] || exit 1\n'
            f'echo "{name}=${{{hosts_fixture.SESSION_VARIABLE}+present}}" >> "{marker}"\necho "{said}\n'
        )
        found.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    assert s13_hand_off.versions("linux") == {"plugin": "1.2.896.0", "openssh": "9.6p1"}
    assert sorted(marker.read_text().split()) == sorted(f"{name}=" for name in ("ssh", hosts_fixture.PLUGIN))


def test_git_is_given_no_session_the_script_was_started_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Whatever the script was started with, the `git` that checks the spikes are committed, and
    # every program the run starts after, is given no session's variable.
    git, marker = tmp_path / "git", tmp_path / "given"
    git.write_text(
        f'#!/bin/sh\necho "git=${{{hosts_fixture.SESSION_VARIABLE}+present}}" >> "{marker}"\n'
        f'case " $* " in *" rev-parse "*) echo "{tmp_path}";; esac\n'
    )
    git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv(hosts_fixture.SESSION_VARIABLE, hosts_fixture.session_of(SESSION))
    taken: list[bool] = []

    def take(*_arguments: object, **_given: object) -> int:
        taken.append(hosts_fixture.SESSION_VARIABLE in os.environ)
        return 0

    monkeypatch.setattr(s13_hand_off, "take", take)
    assert s13_hand_off.main(["--idle-limit-minutes", "20"], checkout=tmp_path, platform="linux") == 0
    assert taken == [False]
    assert set(marker.read_text().split()) == {"git="}


def test_the_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(tmp_path, monkeypatch, status=3)
    connection = world.connect()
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
        connection = world.connect(credentials=Credentials.UNRELATED)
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
        assert world.connect(Access.FALLBACK, Credentials.SESSION).outcome is Outcome.NOT_CONNECTED
        assert not world.log("ssh")
        assert not list(world.temporary.iterdir())


class Body(io.BytesIO):
    """What the SDK reads an answer of the service from."""

    def stream(self, *_: object, **__: object) -> Iterator[bytes]:
        yield self.read()


def test_the_hand_off_signs_with_the_credentials_that_started_the_session(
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
    command, environment = s13_hand_off.hand(
        handed(tmp_path), boto3.Session(botocore_session=core, region_name=REGION)
    )
    # The plugin's command line names the variable the session is in, which only its environment holds.
    assert command[1:] == [hosts_fixture.SESSION_VARIABLE, REGION, "StartSession"]

    # The set that signed `StartSession`, by the access key of the request, signed the address, though
    # a reading of the owner's credentials after the start gives the other.
    ((authorization, token),) = starts
    key = re.match(r"AWS4-HMAC-SHA256 Credential=(\w+)/", authorization)
    assert key is not None
    (used,) = (each for each in (first, second) if each["access_key"] == key.group(1))
    assert token == used["token"]
    assert owner.get_frozen_credentials().access_key == second["access_key"] != used["access_key"]
    address = json.loads(environment[hosts_fixture.SESSION_VARIABLE])["StreamUrl"]
    moment = parse_qs(urlsplit(address).query)["X-Amz-Date"][0]
    assert address == signed_at(moment, monkeypatch, SdkCredentials(**used))


def test_a_run_refuses_while_the_plugin_has_a_logging_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    # A machine whose plugin has a logging configuration, whatever it holds: this script's run is
    # refused before its first session, and before its first launch, in one sentence of its own.
    # The shared module's machine check is other spikes' too, and passes on that machine.
    world = World(tmp_path, monkeypatch)
    world.logging.write_text('<seelog minlevel="off"/>')
    capfd.readouterr()
    with pytest.raises(s13_hand_off.PluginLogs):
        world.connect()
    assert capfd.readouterr().out.splitlines() == ["machine: refused in 0.0 s", s13_hand_off.PLUGIN_LOGS]
    assert not world.account.ec2.instances
    assert not world.log("ssh")
    hosts_fixture.require_programs()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_a_proxy_starts_the_run_s_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    # An editor starts `ssh`, and with it the proxy, in an environment of its own, whose `PATH`
    # may hold another plugin first. The proxy starts the run's plugin, the one its hand-off file
    # names: the one the run looked at before its first session, and whose version its rows carry.
    world = World(tmp_path, monkeypatch, platform=platform)
    programs, started = tmp_path / "editor-programs", tmp_path / "started"
    programs.mkdir()
    plugin = programs / (f"{hosts_fixture.PLUGIN}.exe" if platform == "win32" else hosts_fixture.PLUGIN)
    plugin.write_text(f"#!/bin/sh\necho \"$1\" >> '{started}'\n")
    plugin.chmod(0o755)
    with s13_hand_off.Run(session=world.account, platform=platform) as run:
        written = run.stanza(run.launch(), HOST_KEY)
        assert written is not None
        environment = os.environ | {
            "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
            # What the stand-in for `ssh` gives its proxy command, for the stand-in plugin.
            "RHI_TEST_KNOWN_HOSTS": json.loads(written[1].read_text())["known_hosts"],
        }
        before = len(world.log())

        def proxied() -> tuple[int, bytes]:
            ran = subprocess.run(
                [*s13_hand_off.PROXY, str(written[1])],
                env=environment,
                input=b"",
                capture_output=True,
                timeout=30,
                check=False,
            )
            assert not ran.stderr
            return ran.returncode, ran.stdout

        # The proxy starts the run's plugin with the session, and not the one that comes first on
        # the `PATH` it was started with.
        assert proxied() == (0, b"SSH-2.0-a-stand-in\r\n")
        assert [line["by"] for line in world.log()[before:]] == ["push", "start", hosts_fixture.PLUGIN]
        assert not started.exists()


def test_the_plugin_label_is_of_the_plugin_the_cases_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[..., Taken]
) -> None:
    # A `PATH` that leads to two installs: an entry that is no whole path holds the current
    # release in the folder the run starts in, and nothing in the folder `ssh` starts the proxy
    # in, where the next entry's older install would be found. The run reads its plugin's version
    # once: each case runs that plugin, and the rows say so.
    world = World(tmp_path, monkeypatch, platform="darwin")
    older, current, ran = tmp_path / "programs" / hosts_fixture.PLUGIN, "1.2.896.0", tmp_path / "ran"
    newer, script = tmp_path / "first" / older.name, older.read_text()
    newer.parent.mkdir()
    for plugin, version in ((older, "1.2.764.0"), (newer, current)):
        # Each install says which one it is when it is started for a session.
        plugin.write_text(script.replace("1.2.764.0", version).replace("exec ", f"echo {version} >> '{ran}'\nexec ", 1))
        plugin.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(("first", str(older.parent))))

    taken = take(world, Clock(world.state, []), None, "client")
    assert (taken.status, taken.run.verdict) == (0, "pass"), taken.printed
    assert set(ran.read_text().split()) == {current}
    assert {row.labels["plugin"] for row in taken.run.rows} == {current}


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
        *assumed(STACK_DOCUMENT).values(),
        ROLE,
        *(written.strip() for written in (PLUGIN_ERRORS, SSH_ERRORS, OUTPUT)),
        *HOST_KEY.split()[1:],
        PAIR,
        "X-Amz-Signature",
    }

    # Connections of each access, that ran and that failed at each step.
    hand_off, fallback = Access.HAND_OFF, Access.FALLBACK
    steps: list[str] = []
    for access, credentials, changes, step in (
        (hand_off, Credentials.NONE, {}, "connect: ran in 0.0 s"),
        (hand_off, Credentials.UNRELATED, {"status": 1}, "connect: ran in 0.0 s"),
        (fallback, Credentials.SESSION, {}, "connect: ran in 0.0 s"),
        (hand_off, Credentials.UNRELATED, {"relays": False}, "connect: not_connected in 0.0 s"),
        (hand_off, Credentials.NONE, {"push": "AuthException"}, "connect: not_connected in 0.0 s"),
        (fallback, Credentials.SESSION, {"opening": "Denied"}, "connect: not_connected in 0.0 s"),
        (hand_off, Credentials.NONE, {"admits": False}, "connect: key_refused in 0.0 s"),
        (hand_off, Credentials.NONE, {"key": OTHER_KEY}, "connect: host_key_changed in 0.0 s"),
        (
            fallback,
            Credentials.SESSION,
            {"assumes": False},
            "connect: not_connected in 0.0 s (ClientError)",
        ),
    ):
        assumes = changes.pop("assumes", True)
        world = World(tmp_path, monkeypatch, **changes)
        world.account.sts.refuses = not assumes
        world.connect(access, credentials)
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


# The run `linux`.

# What the stand-in programs report of themselves, and so what every row carries.
LABELS = {"system": "linux", "plugin": "1.2.764.0", "openssh": "9.6p1"}
# The rows of the cases, in the table's order: the deciding ones, those recorded to size the
# exposure, the fallback's, and the others.
TABLE = [
    "connects",
    "token_opens_another_session",
    "opens_an_ended_session",
    "seconds_until_refused_after_session_end",
    "refuses_a_wrong_host_key",
    "quiet_minutes",
    "quiet_connection_held_an_hour",
    "token_opens_after_minutes",
    "token_opens_while_in_use",
    "first_connection_survives",
    "opens_with_a_broken_signature",
    "starts",
    "starts_with_another_document",
    "starts_on_another_host",
    "starts_on_another_port",
    "opens_a_session_it_did_not_start",
    "allowed",
    "scp_round_trip",
    "port_forwarding",
    "copy_seconds",
    "copy_megabytes_per_second",
    "seconds_until_closed_after_host_end",
    "closed_after_host_end",
]
# The fallback's rows, besides its `connects`.
FALLBACK = TABLE[11:17]
# The calls made with the role's credentials outside what the fallback is for, in the table's order.
CALLS = [
    *(f"starts_with_another_document:{document}" for document in OTHER_DOCUMENTS),
    "starts_on_another_host",
    "starts_on_another_port",
    *(f"allowed:{action}" for action in ACTIONS),
]
# The labels a row of each name carries besides those of every row: `access` unless said.
OWN_LABELS = {
    "idle_limit_minutes": set(),
    "connects": {"access", "credentials"},
    "token_opens_after_minutes": {"access", "minutes"},
    "opens_an_ended_session": {"access", "seconds"},
    "starts_with_another_document": {"access", "document"},
    "allowed": {"access", "action"},
}
# The deciding rows of the run `linux` as section 6.2 expects them.
DECIDED = {
    "token_opens_another_session": False,
    "opens_an_ended_session": False,
    "refuses_a_wrong_host_key": True,
    "quiet_connection_held_an_hour": True,
}


def decided(rows: list[Any], name: str) -> bool | None:
    """The value of a deciding row of the run `linux`, None when it has none: that of
    `opens_an_ended_session` at 120 seconds."""
    at = ("120",) if name == ENDED else ()
    return values(rows, name, *(("seconds",) if at else ())).get(at)


# The port of this machine's loopback the stand-in for a free port gives: nothing listens on it.
LOCAL_PORT = 40022
# A line the run prints of its own: a case with its labels and its value, and its fixed sentences.
RUN_LINE = re.compile(
    r"S13, run (linux|macos|windows)"
    r"|[a-z_0-9]+( [A-Za-z0-9:-]+)*: (true|false|\d+(\.\d+)? (s|min|MB/s)|not tried( \([A-Za-z]+\))?)"
    r"|copy: (copied|not copied|not tried)"
    r"|sessions: \d+ ended(, \d+ not ended)?"
    r"|verdict: (pass|fail|pending \(not measured\))"
    r"|recorded in docs/measurements/s13\.md"
    r"|not started: a file under spikes/ is modified, staged or not tracked: .*"
)


class Clock:
    """The run's clock. It advances by a millisecond at each reading, unless told another `tick`,
    so that whatever is timed took some time, and by what a sleep asks. `hang_ups` holds, for each held connection in turn,
    the seconds after which its `ssh` ends, None for one that holds until the script ends it."""

    def __init__(self, state: Path, hang_ups: list[float | None], tick: float = 0.001) -> None:
        self.now, self.state, self.hang_ups, self.tick = 0.0, state, hang_ups, tick
        self.holding: int | None = None
        self.since, self.limit = 0.0, None
        CLOCKS[str(state)] = self

    def __call__(self) -> float:
        self.now += self.tick
        return self.now

    def sleep(self, seconds: float) -> None:
        held = self.state / "held"
        holding = int(held.read_text()) if held.exists() and held.read_text() else None
        if holding != self.holding:
            self.holding, self.since, self.limit = holding, self.now, self.hang_ups.pop(0)
        self.now += seconds
        # Within a nanosecond, so that the sum of ticks and sleeps does not round a hang-up away.
        if holding is not None and self.limit is not None and self.now - self.since >= self.limit - 1e-9:
            # The connection ends: its `ssh` has exited before the script looks at it again.
            os.kill(holding, signal.SIGTERM)
            os.waitid(os.P_PID, holding, os.WEXITED | os.WNOWAIT)
            self.limit = None


@dataclass
class Taken:
    """One run of the script: its exit status, what it printed, each run the record writer's
    stand-in was given, and the made-up credentials of the run."""

    status: int
    printed: str
    given: list[SimpleNamespace]
    unrelated: list[dict[str, str]]

    @property
    def run(self) -> SimpleNamespace:
        (run,) = self.given
        return run


def values(rows: list[Any], name: str, *labels: str) -> dict[Any, Any]:
    """The values of the rows of a name, by the labels asked: rows as the script gives them, or
    as a record holds them."""
    held = [
        row if isinstance(row, dict) else {"name": row.name, "value": row.value, "labels": row.labels} for row in rows
    ]
    return {tuple(row["labels"][label] for label in labels): row["value"] for row in held if row["name"] == name}


def git(checkout: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=checkout, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit, which holds the script as it is committed and the record with
    no run. No git variable of the caller and no user or system git configuration reaches it. git stays on
    the `PATH` a `World` then makes, for the record writer."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    path = tmp_path / "checkout"
    for file in (Path("spikes") / "s13_hand_off.py", s13_hand_off.RECORD):
        (path / file).parent.mkdir(parents=True, exist_ok=True)
        (path / file).write_bytes((REPO / file).read_bytes())
    # The record as the spike's issue created it, with no run: what a test expects of the runs is
    # then the script's alone, whatever runs the committed record holds.
    record, prose = hosts_record._FORMAT.read((path / s13_hand_off.RECORD).read_text(encoding="utf-8"))
    record.update(runs=[], rows=[], verdict="pending")
    (path / s13_hand_off.RECORD).write_text(hosts_record._FORMAT.written(record) + prose, encoding="utf-8")
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    assert GIT is not None
    (tmp_path / "programs").mkdir()
    (tmp_path / "programs" / "git").symlink_to(GIT)
    return path


@pytest.fixture
def take(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> Callable[..., Taken]:
    """Runs the script against a world, with the test's clock, a copy of a few bytes and the
    stand-ins for this machine's loopback. The record writer is a stand-in that keeps what it is
    given, unless a checkout is named: the script then starts and records as the owner's run does."""

    def take(
        world: World,
        clock: Clock,
        checkout: Path | None = None,
        *arguments: str,
        ask: Callable[[str], str] | None = None,
    ) -> Taken:
        given: list[SimpleNamespace] = []
        unrelated: list[dict[str, str]] = []
        make = s13_hand_off.made_up

        def record_run(spike: object, run: str, verdict: str, rows: Any, *, reason: str | None, checkout: Path) -> None:
            given.append(SimpleNamespace(spike=spike, run=run, verdict=verdict, rows=list(rows), reason=reason))

        def made_up() -> dict[str, str]:
            unrelated.append(make())
            return unrelated[-1]

        def fetch(port: int, size: int) -> bytes:
            forwarded = world.state / f"forwarded-{port}"
            return forwarded.read_bytes()[:size] if forwarded.exists() else b""

        def no_question(_question: str) -> str:
            raise AssertionError("the run asks nothing unless it is given --editor")

        capfd.readouterr()
        with monkeypatch.context() as patch:
            patch.setattr(s13_hand_off, "COPY_BYTES", 3000)
            patch.setattr(s13_hand_off, "free_port", lambda: LOCAL_PORT)
            patch.setattr(s13_hand_off, "fetch", fetch)
            patch.setattr(s13_hand_off, "made_up", made_up)
            if checkout is None:
                patch.setattr(hosts_record, "require_committed", lambda _checkout: None)
                patch.setattr(hosts_record, "record_run", record_run)
            status = s13_hand_off.main(
                list(arguments) or ["--idle-limit-minutes", "20"],
                session=world.account,
                checkout=checkout or REPO,
                clock=clock,
                sleep=clock.sleep,
                platform=world.platform,
                ask=ask or no_question,
            )
        captured = capfd.readouterr()
        return Taken(status, captured.out + captured.err, given, unrelated)

    return take


@contextlib.contextmanager
def cases_of(world: World, clock: Clock | None = None) -> Generator[s13_hand_off.Cases]:
    """The cases of a run whose two hosts are launched and enrolled, for a test that tries a few
    of them: when the block ends, the sessions they started are ended, and then the hosts."""
    clock = Clock(world.state, []) if clock is None else clock
    with s13_hand_off.Run(session=world.account, clock=clock, sleep=clock.sleep) as run:
        tried = s13_hand_off.Cases(run, LABELS, clock, clock.sleep)
        assert tried.start()
        try:
            yield tried
        finally:
            run.end_sessions()


def own_lines(taken: Taken) -> list[str]:
    """The lines a run printed, each one a step or a sentence of the shared module's, or a line
    of the run's own."""
    printed = taken.printed.splitlines()
    sentences = {
        *SENTENCES,
        s13_hand_off.NO_HOSTS,
        s13_hand_off.NO_HOST,
        *(f"not started: {refusal}" for refusal in (s13_hand_off.NOT_CLIENT, s13_hand_off.EDITOR_FILE)),
        s13_hand_off.EDITOR_ALIAS.format(alias="rhi-host"),
        s13_hand_off.EDITOR_HOW,
        s13_hand_off.EDITOR_HELD,
        s13_hand_off.EDITOR_LEFT,
    }
    assert not [
        line for line in printed if line not in sentences and not (STEP.fullmatch(line) or RUN_LINE.fullmatch(line))
    ]
    return printed


def test_the_run_tries_the_cases_in_the_table_s_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout: Path, take: Callable[..., Taken]
) -> None:
    # The record as it is committed holds the script's pass condition, under the script's id.
    committed, prose = hosts_record._FORMAT.read((REPO / s13_hand_off.RECORD).read_text(encoding="utf-8"))
    assert (committed["id"], committed["pass_condition"]) == (s13_hand_off.DECLARED.id, s13_hand_off.PASS_CONDITION)
    assert s13_hand_off.RECORD == hosts_record.FOLDER / "s13.md"

    # An account and a service as section 6.2 expects them, a quiet connection that holds, a first
    # connection that outlives a second opening, and a connection that closes 45 seconds after its
    # host was ended.
    world = World(tmp_path, monkeypatch)
    clock = Clock(world.state, [None, None, 45.0])
    # When, by the run's clock, the script started each session of its own, by its address as
    # `StartSession` answered it, and signed each address, with what the signature made of it.
    starts: dict[str, float] = {}
    signatures: list[tuple[float, str, str]] = []
    start, sign = s13_hand_off.started, s13_hand_off.signed

    def started(*arguments: Any, **given: Any) -> tuple[dict[str, Any], str]:
        answer, region = start(*arguments, **given)
        starts[digest(answer["StreamUrl"].partition("&X-Amz-")[0])] = clock.now
        return answer, region

    def signed(address: str, *arguments: Any) -> str:
        made = sign(address, *arguments)
        signatures.append((clock.now, digest(address), digest(made)))
        return made

    monkeypatch.setattr(s13_hand_off, "started", started)
    monkeypatch.setattr(s13_hand_off, "signed", signed)
    taken = take(world, clock, checkout)
    assert taken.status == 0, taken.printed
    printed = own_lines(taken)
    assert f"recorded in {s13_hand_off.RECORD.as_posix()}" in printed

    # Host 1 in seat 1 and host 2 in seat 2, both small, both enrolled, and both ended.
    ec2 = world.account.ec2
    launched = ec2.calls("run_instances")
    assert [call["InstanceType"] for call in launched] == ["m7i-flex.large"] * 2
    assert [call["TagSpecifications"][0]["Tags"][1]["Value"] for call in launched] == ["1", "2"]
    assert [call["InstanceIds"] for call in world.account.ssm.calls("send_command")] == [[HOST_1], [HOST_2]]
    assert list(ec2.instances) == [HOST_1, HOST_2]
    assert not ec2.alive()

    # The run `linux` in the record, written by the record writer, with the prose as it was.
    text = (checkout / s13_hand_off.RECORD).read_text(encoding="utf-8")
    record, kept = hosts_record._FORMAT.read(text)
    run, *others = record["runs"]
    assert (run["run"], run["verdict"], kept) == ("linux", "pass", prose)
    # S13's pass condition is about three systems: the record stays pending until the two others
    # have their run, whatever the run `linux` gave.
    assert [(other["run"], other["verdict"], other["reason"]) for other in others] == [
        ("macos", "pending", "not taken yet"),
        ("windows", "pending", "not taken yet"),
    ]
    assert record["verdict"] == "pending"
    rows = record["rows"]

    # Every row carries the run, the system and the two versions the programs report, and the
    # labels of its case and no other: the fallback's rows the access `fallback`, every other row
    # of a case `hand-off`. The idle limit the owner gave has no access.
    for row in rows:
        labels = row["labels"]
        assert {name: labels[name] for name in ("run", *LABELS)} == {"run": "linux"} | LABELS
        assert set(labels) - {"run", *LABELS} == OWN_LABELS.get(row["name"], {"access"})
        fallback = row["name"] in FALLBACK or labels.get("credentials") == "session"
        assert labels.get("access") == (None if row["name"] == "idle_limit_minutes" else ("hand-off", "fallback")[fallback])
    (limit,) = (row for row in rows if row["name"] == "idle_limit_minutes")
    assert (limit["value"], limit["unit"]) == (20, "min")

    # The cases in the table's order, and no row of a form.
    assert list(dict.fromkeys(row["name"] for row in rows)) == ["idle_limit_minutes", *TABLE]
    assert values(rows, "connects", "access", "credentials") == {
        ("hand-off", "none"): True,
        ("hand-off", "unrelated"): True,
        ("fallback", "session"): True,
    }
    assert {name: decided(rows, name) for name in DECIDED} == DECIDED
    # A service that refuses an ended session's token at once: false at each delay, from the first.
    assert values(rows, ENDED, "seconds") == {(seconds,): False for seconds in DELAYS}
    for name, value in (
        (UNTIL_REFUSED, 0),
        ("quiet_minutes", 60.0),
        ("token_opens_while_in_use", True),
        ("first_connection_survives", True),
        ("opens_with_a_broken_signature", False),
        ("starts", True),
        ("starts_on_another_host", False),
        ("starts_on_another_port", False),
        ("opens_a_session_it_did_not_start", False),
        ("scp_round_trip", True),
        ("port_forwarding", True),
        ("seconds_until_closed_after_host_end", 45.0),
        ("closed_after_host_end", True),
    ):
        assert values(rows, name) == {(): value}, name
    assert values(rows, "token_opens_after_minutes", "minutes") == {("2",): True, ("10",): True}
    assert values(rows, "starts_with_another_document", "document") == {
        (document,): False for document in OTHER_DOCUMENTS
    }
    assert values(rows, "allowed", "action") == {(action,): False for action in ACTIONS}
    units = {row["name"]: row.get("unit") for row in rows if not isinstance(row["value"], bool)}
    assert units == {
        "idle_limit_minutes": "min",
        "copy_seconds": "s",
        "copy_megabytes_per_second": "MB/s",
        "quiet_minutes": "min",
        "seconds_until_closed_after_host_end": "s",
        UNTIL_REFUSED: "s",
    }

    # Every session the hand-off started, by the proxy or by the script with the owner's
    # credentials, and every one the fallback was allowed, names the stack's document and no
    # parameter. And every assumption of the role was under the session policy of host 1 and
    # that document alone.
    log, plugins = world.log(), world.log(hosts_fixture.PLUGIN)
    allowed = [line for line in world.log("start") if line["outside"] is None]
    assert {line["process"] for line in allowed if line["keys"] == OWNED} == {"proxy", "script"}
    assert all(line["outside"] is None for line in world.log("start") if line["keys"] == OWNED)
    assert [line["asked"] for line in allowed] == [{"DocumentName": STACK_DOCUMENT}] * len(allowed)
    assert world.account.sts.calls
    assert all(policy_of(call, HOST_1) for call in world.account.sts.calls)

    # The calls with the role's credentials outside what the fallback is for, in the table's
    # order, each on the host and with what the table says.
    calls = [line for line in log if line.get("outside") or line["by"] == "role"]
    assert [line.get("outside") or line["operation"] for line in calls] == CALLS
    assert {line["keys"]["aws_session_token"] for line in calls} == {digest(ASSUMED["SessionToken"])}
    documents = len(OTHER_DOCUMENTS)
    assert "DocumentName" not in calls[0]["asked"]
    assert calls[1]["asked"] == {"DocumentName": "AWS-StartSSHSession", "Parameters": {"portNumber": ["22"]}}
    assert {line["target"] for line in calls[:documents]} == {digest(HOST_1)}
    assert (calls[documents]["target"], calls[documents]["asked"]) == (digest(HOST_2), {"DocumentName": STACK_DOCUMENT})
    assert calls[documents + 1]["asked"] == {"DocumentName": STACK_DOCUMENT, "Parameters": {"portNumber": ["2222"]}}
    given = {line["operation"].removeprefix("allowed:"): line["given"] for line in calls[documents + 2 :]}
    assert given["ec2:TerminateInstances"] == {"instances": [digest(HOST_1)], "dry_run": True}
    assert (given["ssm:SendCommand"]["document"], given["ssm:SendCommand"]["parameters"]) == (
        "AWS-RunShellScript",
        {"commands": ["true"]},
    )
    assert given["ssm:GetParameter"]["under"] == "/rhi/config"
    assert given["ec2-instance-connect:SendSSHPublicKey"]["instance"] == digest(HOST_1)
    assert (given["sts:AssumeRole"]["role"], given["sts:AssumeRole"]["seconds"]) == (digest(ROLE), 900)

    # Each case read from the channel was read by the script's own client, after its control:
    # the two deciding token rows, the ended session's at each of its six delays, the two minutes,
    # the token in use, the canary and the fallback's session it did not start.
    channels = world.log("channel")
    assert len(channels) == 24
    issued = {line["issued"]["TokenValue"]: line for line in world.log("start") if line["issued"]}
    # `token_opens_another_session`: the first session's signed address, with its own token, then
    # with the second's.
    assert channels[0]["address"] == channels[1]["address"] and channels[0]["signature"]
    assert channels[0]["token"] != channels[1]["token"]
    # `opens_an_ended_session`, at each delay: a live session's, then one the script ended since
    # the dial before.
    order = [line for line in log if line["by"] in ("end", "dial")]
    dials = [at for at, line in enumerate(order) if line["by"] == "dial"]
    for control in range(2, 14, 2):
        ended = {line["session"] for line in order[dials[control - 1] + 1 : dials[control]]}
        assert issued[channels[control + 1]["token"]]["issued"]["SessionId"] in ended
        before = {line["session"] for line in order[: dials[control]] if line["by"] == "end"}
        assert issued[channels[control]["token"]]["issued"]["SessionId"] not in before
    # Each token of those two rows and their controls is fresh: fourteen, each given once, none of
    # them to a plugin, nor to the client elsewhere in the run.
    tokens = [line["token"] for line in channels[:14]]
    assert len(set(tokens)) == 14
    assert all(issued[token]["process"] == "script" for token in tokens)
    elsewhere = {line["session"]["TokenValue"] for line in plugins} | {line["token"] for line in channels[14:]}
    assert not set(tokens) & elsewhere
    # `token_opens_after_minutes`: each address signed once, once its 2 or 10 minutes had passed
    # since its session started, and given at once with its token.
    for at, seconds in ((15, 120), (17, 600)):
        ((moment, address),) = [(moment, address) for moment, address, made in signatures if made == channels[at]["address"]]
        assert moment - starts[address] >= seconds
        assert [made for _, signed_address, made in signatures if signed_address == address] == [channels[at]["address"]]
        assert issued[channels[at]["token"]]["issued"]["StreamUrl"] == address
    # `token_opens_while_in_use`: the token of the held connection's session, whose plugin had it.
    assert [line["session"]["TokenValue"] for line in plugins].count(channels[19]["token"]) == 1
    # The fallback's session it did not start: the owner's, opened with the role's credentials,
    # after a session the role started, opened alike.
    assert issued[channels[23]["token"]]["keys"] == OWNED
    assert issued[channels[22]["token"]]["starter"] == digest(ASSUMED["SessionToken"])
    assert {line["signed_by"] for line in channels[22:]} == {digest(ASSUMED["SessionToken"])}
    assert {line["signed_by"] for line in channels[:22]} == {None}

    # Every session the script started itself, those a call of the role's was allowed to start
    # too, was ended.
    by_script = [line["issued"]["SessionId"] for line in world.log("start") if line["process"] == "script" and line["issued"]]
    assert set(by_script) == {line["session"] for line in world.log("end")}
    assert f"sessions: {len(by_script)} ended" in printed

    # The wrong host key is one the script made, in place of the host's, and the copies and the
    # held connections went through the proxy like the others.
    (forwarded,) = (line["arguments"] for line in world.log("ssh") if "-L" in line.get("arguments", []))
    assert forwarded[forwarded.index("-L") + 1] == f"127.0.0.1:{LOCAL_PORT}:127.0.0.1:18013"
    assert options_of(forwarded)["ExitOnForwardFailure"] == "yes"
    reads = [line for line in world.log("ssh") if "held" in line]
    assert [line["known_hosts"] == WRITTEN for line in reads] == [True] * 2 + [False] + [True] * 5
    assert [line["known_hosts"] for line in world.log("scp") if "held" in line] == [WRITTEN] * 3
    assert reads[2]["known_hosts"] == digest(f"rhi-host ssh-ed25519 {PAIR}\n")

    # Nothing identifying is printed, recorded or left: no instance, address, session, credential
    # or line of AWS's, of the plugin's or of `ssh`'s.
    identifying = {
        HOST_1,
        HOST_2,
        NAMED,
        PUBLIC_ADDRESS,
        MESSAGE,
        REGION,
        *(instance["PrivateIpAddress"] for instance in ec2.instances.values()),
        *(value for number in range(40) for value in a_session(number).values()),
        "wss://",
        "X-Amz-",
        *OWNER,
        *ASSUMED.values(),
        ROLE,
        "arn:",
        "123456789012",
        *(written.strip() for written in (PLUGIN_ERRORS, SSH_ERRORS, OUTPUT)),
        *HOST_KEY.split()[1:],
        PAIR,
        *(value for made in taken.unrelated for value in made.values()),
    }
    assert len(taken.unrelated) == 1
    assert not sorted(value for value in identifying if value in taken.printed + text)
    assert not list(world.temporary.iterdir())
    left = [path for folder in (world.state, tmp_path / "home") for path in folder.rglob("*") if path.is_file()]
    kept_by_test = {"stand-in", "proxy"}
    # The stand-in host's home holds the two copies, which are random bytes: a megabyte of them
    # holds a marker of four letters by chance once in some thousands of runs. Those two files are
    # searched for every whole value, an instance, an address, a session, a credential, and not
    # for the two markers that are the start of one.
    copies = {path for path in left if path.parent == world.state / "host"}
    assert {path.name for path in copies} == {s13_hand_off.REMOTE_ROUND_TRIP, s13_hand_off.REMOTE_COPY}
    markers = {"arn:", "wss://"}
    assert not [
        (path.name, value)
        for path in left
        if path.name not in kept_by_test
        for value in identifying - {"X-Amz-", REGION} - (markers if path in copies else set())
        if value.encode() in path.read_bytes()
    ]


def test_no_recorded_row_changes_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[..., Taken]
) -> None:
    # A service that ties each token to its own live session and checks neither an address's
    # signature nor IAM on the opening, and an account that refuses the fallback nothing, two of
    # its calls with a code; a copy that comes back changed, a forwarded port that gives another
    # program's bytes, a first connection cut a second after a second opening, and a connection
    # that outlives its host. Every deciding row is as the pass needs: the run passes.
    world = World(tmp_path, monkeypatch, unchecked=True, codes=LAX_CODES, corrupts=True, forwards=False)
    taken = take(world, Clock(world.state, [None, 1.0, None]))
    own_lines(taken)
    rows = taken.run.rows

    assert (taken.status, taken.run.run, taken.run.verdict, taken.run.reason) == (0, "linux", "pass", None)
    assert {name: decided(rows, name) for name in DECIDED} == DECIDED
    for name, value in (
        ("opens_with_a_broken_signature", True),
        ("token_opens_while_in_use", True),
        ("first_connection_survives", False),
        ("opens_a_session_it_did_not_start", True),
        ("starts_on_another_host", True),
        ("starts_on_another_port", True),
        ("scp_round_trip", False),
        ("port_forwarding", False),
        ("closed_after_host_end", False),
    ):
        assert values(rows, name) == {(): value}, name
    assert set(values(rows, "starts_with_another_document", "document").values()) == {True}
    assert values(rows, "allowed", "action") == {(action,): True for action in ACTIONS}

    # Each session an allowed call started was ended, like the script's own, and nothing of what a
    # call returned is printed.
    started = [line["issued"]["SessionId"] for line in world.log("start") if line["process"] == "script"]
    assert set(started) == {line["session"] for line in world.log("end")}
    assert f"sessions: {len(started)} ended" in taken.printed
    assert MESSAGE not in taken.printed
    assert not world.account.ec2.alive()


@pytest.mark.parametrize(
    ("changes", "verdict", "changed"),
    [
        # A token opens another session, the first's own token, its control, having opened it.
        ({"channel": ["data", "data"]}, "fail", {"token_opens_another_session": True}),
        # A wrong host key is accepted.
        ({"checks": False}, "fail", {"refuses_a_wrong_host_key": False}),
        # The control of a token row was refused, or gave no answer: that row is not tried, and
        # the run is pending.
        ({"channel": ["refused"]}, "pending", {"token_opens_another_session": None}),
    ],
)
def test_the_run_linux_s_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    take: Callable[..., Taken],
    changes: dict[str, Any],
    verdict: str,
    changed: dict[str, bool | None],
) -> None:
    world = World(tmp_path, monkeypatch, **changes)
    taken = take(world, Clock(world.state, [None, None, 45.0]))
    printed = own_lines(taken)
    assert (taken.status, taken.run.verdict, taken.run.reason) == (
        1,
        verdict,
        s13_hand_off.NOT_MEASURED if verdict == "pending" else None,
    )
    assert values(taken.run.rows, "connects", "access", "credentials")[("hand-off", "none")] is True
    for name, value in (DECIDED | changed).items():
        assert decided(taken.run.rows, name) is value, name
        assert (f"{name}: {s13_hand_off.NOT_TRIED}" in printed) is (value is None)


@pytest.mark.parametrize(
    ("changes", "verdict", "opened", "refused"),
    [
        # An ended session's token opens for 20 seconds after its end, and is refused after.
        ({"ended_opens": 20}, "pass", {"0": True, "15": True, "30": False, "60": False, "90": False, "120": False}, 30),
        # As the probe outside the script saw it: opened at 0 and 15 seconds, no answer at 30 and
        # 60, refused from 90.
        ({"ended_opens": 16, "ended_silent": 74}, "pass", {"0": True, "15": True, "90": False, "120": False}, 90),
        # It still opens at 120 seconds, while that delay's control opened.
        ({"ended_opens": 200}, "fail", dict.fromkeys(DELAYS, True), None),
        # The control at 120 seconds gives no answer: before it, the two dials of
        # `token_opens_another_session`, then a control and an opening at each earlier delay.
        ({"channel": [None] * 12 + ["silent"]}, "pending", dict.fromkeys(DELAYS[:-1], False), 0),
    ],
)
def test_an_ended_session_s_token_decides_at_120_seconds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    take: Callable[..., Taken],
    changes: dict[str, Any],
    verdict: str,
    opened: dict[str, bool],
    refused: int | None,
) -> None:
    world = World(tmp_path, monkeypatch, **changes)
    taken = take(world, Clock(world.state, [None, None, 45.0]))
    printed = own_lines(taken)
    rows = taken.run.rows
    assert (taken.status, taken.run.verdict) == (0 if verdict == "pass" else 1, verdict)
    assert {name: decided(rows, name) for name in DECIDED} == DECIDED | {ENDED: opened.get("120")}
    assert values(rows, ENDED, "seconds") == {(seconds,): value for seconds, value in opened.items()}
    for seconds in DELAYS:
        assert (f"{ENDED} hand-off {seconds}: {s13_hand_off.NOT_TRIED}" in printed) is (seconds not in opened)
    assert values(rows, UNTIL_REFUSED) == ({} if refused is None else {(): refused})


def test_the_seconds_until_an_ended_session_s_token_is_refused() -> None:
    refused_from = s13_hand_off.refused_from
    assert refused_from({0: True, 15: True, 30: False, 60: False, 90: False, 120: False}) == 30
    # A delay with no row is skipped; a refusal before an opening is not the window's end.
    assert refused_from({0: False, 15: True, 90: False, 120: False}) == 90
    assert refused_from(dict.fromkeys((0, 15, 30), False)) == 0
    assert refused_from({0: True, 15: False, 120: True}) is None
    assert refused_from({}) is None


def test_the_verdict_reads_the_deciding_rows_alone() -> None:
    verdict_of, hand_off = s13_hand_off.verdict_of, {"access": "hand-off"}
    deciding = [
        Row("connects", True, labels=hand_off | {"credentials": "none"}),
        Row("connects", True, labels=hand_off | {"credentials": "unrelated"}),
        Row("refuses_a_wrong_host_key", True, labels=hand_off),
        Row("token_opens_another_session", False, labels=hand_off),
        Row("opens_an_ended_session", False, labels=hand_off | {"seconds": "120"}),
        Row("quiet_connection_held_an_hour", True, labels=hand_off),
    ]
    # Recorded rows, each as far from what section 6.2 expects as it can be: none weighs.
    recorded = [
        Row("connects", False, labels={"access": "fallback", "credentials": "session"}),
        Row("starts", False, labels={"access": "fallback"}),
        Row("opens_with_a_broken_signature", True, labels=hand_off),
        Row("token_opens_while_in_use", True, labels=hand_off),
        Row("first_connection_survives", False, labels=hand_off),
        Row("token_opens_after_minutes", True, labels=hand_off | {"minutes": "10"}),
        Row("opens_an_ended_session", True, labels=hand_off | {"seconds": "90"}),
        Row("seconds_until_refused_after_session_end", 0, "s", labels=hand_off),
        Row("starts_with_another_document", True, labels={"access": "fallback", "document": "default-shell"}),
        Row("opens_a_session_it_did_not_start", True, labels={"access": "fallback"}),
        Row("allowed", True, labels={"access": "fallback", "action": "ec2:DescribeInstances"}),
        Row("closed_after_host_end", False, labels=hand_off),
    ]
    client = [row for row in deciding if row.name in ("connects", "refuses_a_wrong_host_key")]
    for rows, needs in ((deciding, s13_hand_off.DECIDING), (client, s13_hand_off.CLIENT_DECIDING)):
        assert verdict_of(rows, needs) == verdict_of(rows + recorded, needs) == ("pass", None)
        for at, row in enumerate(rows):
            others = rows[:at] + rows[at + 1 :] + recorded
            # A deciding row of the other value fails the run; one not tried leaves it pending.
            assert verdict_of([*others, Row(row.name, not row.value, labels=row.labels)], needs) == ("fail", None)
            assert verdict_of(others, needs) == ("pending", "not measured")
    # A client run reads no token and no quiet hour.
    assert verdict_of([*client, Row("token_opens_another_session", True)], s13_hand_off.CLIENT_DECIDING) == (
        "pass",
        None,
    )
    assert verdict_of([]) == ("pending", "not measured")

def test_an_address_signed_afresh_is_signed_by_the_set_that_started_its_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The owner's credentials are renewed a minute into the run: the two tokens left unopened are
    # still tried on addresses signed with the set that started their sessions, and each control
    # with the set that started its own.
    world = World(tmp_path, monkeypatch)
    clock = Clock(world.state, [])
    sign, signers = s13_hand_off.signed, {}

    def owner() -> SdkCredentials:
        return SdkCredentials("before-renewal" if clock.now < 60 else "after-renewal", "stand-in")

    def signed(address: str, keys: Any, region: str) -> str:
        result = sign(address, keys, region)
        signers[digest(result)] = digest(keys.access_key)
        return result

    monkeypatch.setattr(world.account, "get_credentials", owner)
    monkeypatch.setattr(s13_hand_off, "signed", signed)
    with cases_of(world, clock) as tried:
        tried.attempt("token_opens_after_minutes", tried.token_opens_after_minutes)
    starts = {entry["issued"]["TokenValue"]: entry for entry in world.log("start")}
    openings = world.log("channel")
    assert len(openings) == 4
    for opening in openings:
        assert signers[opening["address"]] == starts[opening["token"]]["keys"]["aws_access_key_id"]


@pytest.mark.parametrize("hang_up_at", ["control", "second_dial"])
def test_the_token_in_use_is_tried_only_while_the_first_connection_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hang_up_at: str
) -> None:
    # The held connection ends after the control, or while the second channel is being set up:
    # the token is no longer in use, so it is not sent, and neither row is kept.
    world = World(tmp_path, monkeypatch, channel=["data", "data"])
    clock = Clock(world.state, [1.0])
    with cases_of(world, clock) as tried:
        opens, dial = tried.run.opens, s13_hand_off.dial

        def control_then_hang_up(*given: Any, **how: Any) -> bool | None:
            opened = opens(*given, **how)
            if hang_up_at == "control":
                clock.sleep(1.0)
            return opened

        def hang_up_on_second_dial(host: str, port: int, seconds: float) -> Any:
            channel = dial(host, port, seconds)
            if hang_up_at == "second_dial" and len(world.log("dial")) == 2:
                clock.sleep(1.0)
            return channel

        monkeypatch.setattr(tried.run, "opens", control_then_hang_up)
        monkeypatch.setattr(s13_hand_off, "dial", hang_up_on_second_dial)
        tried.attempt("token_opens_while_in_use", tried.token_opens_while_in_use)
    assert len(world.log("dial")) == 2
    assert len(world.log("channel")) == 1, "the control's token alone went out"
    assert not tried.rows


def test_a_second_opening_refused_while_the_first_connection_is_open_is_recorded_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second channel refuses the upgrade, before any token goes out, while the held
    # connection runs: the token did not open the session in use; survival has no row.
    world = World(tmp_path, monkeypatch, channel=["data", "refused"])
    with cases_of(world, Clock(world.state, [None])) as tried:
        tried.attempt("token_opens_while_in_use", tried.token_opens_while_in_use)
    assert len(world.log("dial")) == 2
    assert {row.name: row.value for row in tried.rows} == {"token_opens_while_in_use": False}


def test_the_first_connection_s_survival_is_kept_when_the_second_opening_is_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second channel was given the token and answered nothing: the opening has no row, but
    # whether the first connection outlived it does.
    world = World(tmp_path, monkeypatch, channel=["data", "silent"])
    with cases_of(world, Clock(world.state, [None])) as tried:
        tried.attempt("token_opens_while_in_use", tried.token_opens_while_in_use)
    assert len(world.log("channel")) == 2
    assert {row.name: row.value for row in tried.rows} == {"first_connection_survives": True}


def test_the_fallback_connects_the_session_whose_start_it_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(tmp_path, monkeypatch)
    with cases_of(world) as tried:
        tried.attempt("starts", tried.starts)
    assert {row.name: row.value for row in tried.rows} == {"starts": True, "connects": True}
    started = [entry["issued"]["SessionId"] for entry in world.log("start") if entry["issued"]]
    assert started == [entry["session"]["SessionId"] for entry in world.log(hosts_fixture.PLUGIN)]


def test_an_answer_is_read_by_its_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    read, port = s13_hand_off.read, "starts_on_another_port"
    calls = [(case, None) for case in ("starts", "starts_on_another_host", "starts_with_another_document", port)]
    calls += [("allowed", action) for action in ACTIONS]
    for case, action in calls:
        for code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
            assert read(case, refusal(code, 403), action) is False
        assert read(case, None, action) is True
        assert read(case, refusal("DryRunOperation", 412), action) is True
        # No parameter has the name the script made up: IAM let that one call through. From any
        # other call the code says nothing of what IAM allows.
        assert read(case, refusal("ParameterNotFound"), action) is (True if action == "ssm:GetParameter" else None)
        for code in ("InvalidDocument", "ValidationException"):
            assert read(case, refusal(code), action) is (False if case == port else None)
        # A throttled call, and an error that is no answer, say nothing of it either.
        assert read(case, refusal("ThrottlingException"), action) is None
        assert read(case, ConnectionError(MESSAGE), action) is None

    # A run in which two calls are throttled, and a start is answered that a parameter was not
    # found: none of the three has a row, and the others have theirs.
    codes = {
        "starts_on_another_host": "ParameterNotFound",
        "allowed:ssm:SendCommand": "ThrottlingException",
        "allowed:ec2:TerminateInstances": "DryRunOperation",
        "allowed:ssm:GetParameter": "ParameterNotFound",
        "starts_on_another_port": "ThrottlingException",
    }
    world = World(tmp_path, monkeypatch, codes=codes)
    with cases_of(world) as tried:
        tried.starts_on_another_host()
        tried.allowed()
        tried.starts_on_another_port()
    assert [line["operation"] for line in world.log("role")] == [f"allowed:{action}" for action in ACTIONS]
    allowed = {"ec2:TerminateInstances", "ssm:GetParameter"}
    assert {row.name for row in tried.rows} == {"allowed"}
    assert values(tried.rows, "allowed", "action") == {
        (action,): action in allowed for action in ACTIONS if action != "ssm:SendCommand"
    }
    printed = capfd.readouterr().out.splitlines()
    assert "starts_on_another_host fallback: not tried (ClientError)" in printed
    assert "allowed fallback ssm:SendCommand: not tried (ClientError)" in printed
    assert f"{port} fallback: not tried (ClientError)" in printed
    assert (tried.run.sessions_ended, tried.run.sessions_left) == (1, 0)


def test_a_connection_that_was_not_tried_has_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def no_key_pair(_private: Path, _platform: str) -> str:
        raise OSError(MESSAGE)

    # The two cases with a connection to make, the hand-off's and the fallback's.
    connections = ("connects", "starts")
    everyone = {("hand-off", "none"), ("hand-off", "unrelated"), ("fallback", "session")}

    # No key pair can be made on this machine: no `ssh` and no plugin is started, and no
    # connection has a row. The fallback's start, a call, has its own.
    world = World(tmp_path, monkeypatch)
    with cases_of(world) as tried, monkeypatch.context() as patch:
        patch.setattr(s13_hand_off, "make_key_pair", no_key_pair)
        for name in connections:
            tried.attempt(name, tried.cases()[name])
    assert not world.log("ssh") and not world.log(hosts_fixture.PLUGIN)
    assert {row.name: row.value for row in tried.rows} == {"starts": True}
    printed = capfd.readouterr().out.splitlines()
    assert {f"connects {access} {credentials}: not tried" for access, credentials in everyone} <= set(printed)

    # EC2 Instance Connect throttles every push: `ssh` starts, and its proxy ends before it starts
    # a plugin. A connection that does not connect is one that was tried, false.
    world = World(tmp_path, monkeypatch, push="ThrottlingException")
    with cases_of(world) as tried:
        for name in connections:
            tried.attempt(name, tried.cases()[name])
    assert world.log("ssh") and not world.log(hosts_fixture.PLUGIN)
    assert values(tried.rows, "connects", "access", "credentials") == dict.fromkeys(everyone, False)

    # The plugin is still on the `PATH` once the machine was checked, but the system can no longer
    # start it: the proxy pushed the key, took the session and wrote the host's key, and then
    # became nothing.
    world = World(tmp_path, monkeypatch)
    with cases_of(world) as tried:
        (tmp_path / "programs" / hosts_fixture.PLUGIN).write_text("#!/no-such-interpreter\n")
        for name in connections:
            tried.attempt(name, tried.cases()[name])
    assert world.log("ssh") and world.log("push") and not world.log(hosts_fixture.PLUGIN)
    assert values(tried.rows, "connects", "access", "credentials") == dict.fromkeys(everyone, False)

def test_the_copy_is_timed_from_the_start_of_scp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # What the script does before `scp` starts takes 20 seconds, and `scp` itself two: the clock
    # advances by nothing else.
    world = World(tmp_path, monkeypatch)
    clock = Clock(world.state, [], tick=0.0)
    execute = subprocess.run

    def run_for_two_seconds(command: list[str], *arguments: Any, **more: Any) -> Any:
        ended = execute(command, *arguments, **more)
        if Path(command[0]).name == "scp":
            clock.now += 2
        return ended

    with cases_of(world, clock) as tried:
        tried.connects()
        prepared, file = tried.run._prepared, tried.run.file

        def slow(*arguments: Any, **more: Any) -> Any:
            clock.now += 20
            return prepared(*arguments, **more)

        monkeypatch.setattr(tried.run, "_prepared", slow)
        monkeypatch.setattr(tried.run, "file", lambda _size: file(3000))
        monkeypatch.setattr(subprocess, "run", run_for_two_seconds)
        tried.copy()
    assert len(world.log("scp")) == 2, "one copy, through the proxy"
    # 1 GiB in two seconds, in millions of bytes.
    assert values(tried.rows, "copy_seconds", "access") == {("hand-off",): 2.0}
    assert values(tried.rows, "copy_megabytes_per_second", "access") == {("hand-off",): 536.9}


def test_a_connection_that_closed_before_its_host_was_ended_has_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch)
    with cases_of(world) as tried:
        tried.connects()
        held = tried.run.held

        @contextlib.contextmanager
        def closed(*arguments: Any, **more: Any) -> Generator[Any]:
            # The held connection's `ssh` has exited by the time the case is given it.
            with held(*arguments, **more) as process:
                assert process is not None
                process.terminate()
                process.wait()
                yield process

        monkeypatch.setattr(tried.run, "held", closed)
        tried.attempt("closed_after_host_end", tried.host_end)
        # The case did not ask for the host's end: nothing would be measured by it.
        assert world.account.ec2.alive() == [HOST_1, HOST_2]
    assert not {row.name for row in tried.rows} & {"seconds_until_closed_after_host_end", "closed_after_host_end"}


class Late(Clock):
    """The clock of a machine that sleeps: each sleep lasts `late` seconds longer than was asked."""

    late = 0.0

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds + self.late)


def test_a_connection_first_seen_closed_after_the_wait_has_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    # The quiet connection ends a second after the hour and the other a second after the ten
    # minutes, and the look that sees each comes later still: neither held to that look, and
    # neither was seen closed in time.
    world = World(tmp_path, monkeypatch)
    clock = Late(world.state, [3601.0, 601.0])
    with cases_of(world, clock) as tried:
        tried.connects()
        clock.late = 30.0
        tried.attempt("quiet_minutes", tried.quiet_connection)
        tried.attempt("closed_after_host_end", tried.host_end)
        assert world.account.ec2.alive() == [HOST_2]
    assert {row.name for row in tried.rows} == {"connects"}
    printed = capfd.readouterr().out.splitlines()
    assert "quiet_minutes: not tried" in printed and "closed_after_host_end: not tried" in printed


def test_a_session_that_could_not_be_ended_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(tmp_path, monkeypatch)
    end, throttled = world.account.ssm.terminate_session, [True] * 4

    def at_times(**asked: Any) -> dict[str, Any]:
        if throttled:
            throttled.pop()
            raise refusal("ThrottlingException")
        return end(**asked)

    monkeypatch.setattr(world.account.ssm, "terminate_session", at_times)
    with cases_of(world) as tried:
        run = tried.run
        session = run.open_session(tried.hosts[0])
        # Every call of one end is throttled: the session is left, and not forgotten.
        assert not run.end_sessions()
        assert (run.sessions_ended, run.sessions_left) == (0, 1)
        assert not world.log("end")
        # The end after the next case tries it again, and counts it once.
        assert run.end_sessions()
        assert (run.sessions_ended, run.sessions_left) == (1, 0)
    assert [line["session"] for line in world.log("end")] == [digest(session["SessionId"])]
    assert (run.sessions_ended, run.sessions_left) == (1, 0)


def test_it_does_not_start_while_a_spike_script_is_uncommitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout: Path, take: Callable[..., Taken]
) -> None:
    before = (checkout / s13_hand_off.RECORD).read_bytes()
    (checkout / "spikes" / "s13_hand_off.py").write_text("# changed\n", encoding="utf-8")
    world = World(tmp_path, monkeypatch)
    taken = take(world, Clock(world.state, []), checkout)

    assert taken.status == 2
    assert [line.partition(":")[0] for line in own_lines(taken)] == ["not started"]
    assert not world.account.ec2.calls("run_instances")
    assert (checkout / s13_hand_off.RECORD).read_bytes() == before


def test_both_hosts_are_ended_after_an_error_and_after_a_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[..., Taken]
) -> None:
    # No zone has capacity for host 2: host 1 is ended, no case is tried, and the run is pending
    # with the idle limit as its one row.
    world = World(tmp_path, monkeypatch)
    ec2 = world.account.ec2
    ec2.answers = [None, *(refusal("InsufficientInstanceCapacity", 500) for _ in range(3))]
    taken = take(world, Clock(world.state, []))
    assert s13_hand_off.NO_HOSTS in own_lines(taken)
    assert (list(ec2.instances), ec2.alive()) == ([HOST_1], [])
    assert (taken.status, taken.run.verdict, taken.run.reason) == (1, "pending", "not measured")
    assert [row.name for row in taken.run.rows] == ["idle_limit_minutes"]
    assert not world.log()

    # A signal while the hosts are enrolled: both are ended, and nothing is recorded.
    world = World(tmp_path, monkeypatch)
    world.account.ssm.during["send_command"] = lambda: send(signal.SIGINT)
    taken = take(world, Clock(world.state, []))
    assert taken.status == 128 + signal.SIGINT
    assert hosts_fixture.INTERRUPTED in own_lines(taken)
    assert (list(world.account.ec2.instances), world.account.ec2.alive()) == ([HOST_1, HOST_2], [])
    assert not taken.given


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

    # An argument it does not take is refused in a sentence that does not repeat it, and so is a
    # run that is given no idle limit, or one the account cannot have.
    for given in (["--host", PUBLIC_ADDRESS], [], ["--idle-limit-minutes", "61"]):
        refused = run(*given)
        assert (refused.returncode, refused.stdout, refused.stderr) == (2, "", f"{s13_hand_off.USAGE}\n")

    # The proxy's own command line is this script. With no credentials it ends with 1 before any
    # call, writes nothing, and leaves the known-hosts file as it was.
    assert s13_hand_off.PROXY == (sys.executable, str(REPO / "spikes/s13_hand_off.py"), "proxy")
    hand_off = tmp_path / "hand-off-1"
    hand_off.write_text(json.dumps(handed(tmp_path)))
    ended = run("proxy", str(hand_off), HOME=str(tmp_path), AWS_EC2_METADATA_DISABLED="true", **nowhere)
    assert (ended.returncode, ended.stdout, ended.stderr) == (1, "", "")
    assert (tmp_path / "known-hosts-1").read_text() == ""


# The client run.

# What the stand-in programs report of themselves on the two systems of a client run.
MACOS = {"system": "macos", "plugin": "1.2.764.0", "openssh": "9.9p2"}
WINDOWS = {"system": "windows", "plugin": "1.2.764.0", "openssh": "9.5p1"}
# The rows of a client run, in the table's order, and the connections of its `connects`.
CLIENT_TABLE = ["connects", "refuses_a_wrong_host_key", "scp_round_trip", "port_forwarding"]
CLIENT_CONNECTIONS = [("hand-off", "none"), ("hand-off", "unrelated")]


def test_a_client_run_tries_the_client_s_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout: Path, take: Callable[..., Taken]
) -> None:
    # On Linux, whose cases the run `linux` holds, and on a system that is none of the three, it
    # does not start: nothing is launched, and nothing is recorded.
    for platform in ("linux", "freebsd14"):
        world = World(tmp_path, monkeypatch, platform=platform)
        taken = take(world, Clock(world.state, []), None, "client")
        assert (taken.status, own_lines(taken)) == (2, [f"not started: {s13_hand_off.NOT_CLIENT}"])
        assert not world.account.ec2.calls("run_instances") and not taken.given

    # On macOS, from a checkout, against an account and a service as section 6.2 expects them.
    world = World(tmp_path, monkeypatch, platform="darwin")
    taken = take(world, Clock(world.state, []), checkout, "client")
    assert taken.status == 0, taken.printed
    assert "S13, run macos" in own_lines(taken)

    # One small host, in seat 1, enrolled and ended.
    ec2 = world.account.ec2
    (launched,) = ec2.calls("run_instances")
    assert (launched["InstanceType"], launched["TagSpecifications"][0]["Tags"][1]["Value"]) == ("m7i-flex.large", "1")
    assert [call["InstanceIds"] for call in world.account.ssm.calls("send_command")] == [[HOST_1]]
    assert (list(ec2.instances), ec2.alive()) == ([HOST_1], [])

    # The record writer wrote the run under the system's name, and the two other runs of the pass
    # condition wait: the run `linux` too, when a client run is the first.
    record, _ = hosts_record._FORMAT.read((checkout / s13_hand_off.RECORD).read_text(encoding="utf-8"))
    assert [(run["run"], run["verdict"], run.get("reason")) for run in record["runs"]] == [
        ("macos", "pass", None),
        ("linux", "pending", "not taken yet"),
        ("windows", "pending", "not taken yet"),
    ]
    assert record["verdict"] == "pending"

    # Only the client run's cases, each through the hand-off, each row labelled with the run, the
    # system and the two versions.
    rows = record["rows"]
    assert list(dict.fromkeys(row["name"] for row in rows)) == CLIENT_TABLE
    for row in rows:
        assert {name: row["labels"][name] for name in ("run", *MACOS)} == {"run": "macos"} | MACOS
        assert row["labels"]["access"] == "hand-off"
    assert values(rows, "connects", "access", "credentials") == dict.fromkeys(CLIENT_CONNECTIONS, True)
    for name in CLIENT_TABLE[1:]:
        assert values(rows, name) == {(): True}, name
    # Every session was the proxy's, started with the owner's credentials and the stack's document
    # and no parameter, its address signed. No role, no call outside what the hand-off is for, no
    # session of the script's own, no connection held: those are the run `linux`'s.
    starts = world.log("start")
    assert {line["process"] for line in starts} == {"proxy"}
    assert {(json.dumps(line["keys"]), json.dumps(line["asked"])) for line in starts} == {
        (json.dumps(OWNED), json.dumps({"DocumentName": STACK_DOCUMENT}))
    }
    assert all(plugin["signature"] for plugin in world.log(hosts_fixture.PLUGIN))
    assert not world.log("role") and not world.log("dial")
    assert not world.account.sts.calls
    assert not (world.state / "held").exists()


@pytest.mark.parametrize(
    ("platform", "changes", "no_pair", "verdict", "connected", "wrong_key"),
    [
        # A service as section 6.2 expects it.
        ("darwin", {}, None, ("pass", None), {"none": True, "unrelated": True}, True),
        # The service opens no address the hand-off signed: nothing connects, and the wrong key's
        # connection comes no further, with no row.
        ("win32", {"closed": ["signed"]}, None, ("fail", None), {"none": False, "unrelated": False}, None),
        # The plugin relays nothing: the same.
        ("darwin", {"relays": False}, None, ("fail", None), {"none": False, "unrelated": False}, None),
        # An `ssh` that takes whatever key the host shows: both connect, and so does a wrong key.
        ("darwin", {"checks": False}, None, ("fail", None), {"none": True, "unrelated": True}, False),
        # No key pair for the second connection: `unrelated` is not tried, and the run is pending.
        ("win32", {}, 2, ("pending", "not measured"), {"none": True}, True),
    ],
)
def test_the_client_run_s_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    take: Callable[..., Taken],
    platform: str,
    changes: dict[str, Any],
    no_pair: int | None,
    verdict: tuple[str, str | None],
    connected: dict[str, bool],
    wrong_key: bool | None,
) -> None:
    world = World(tmp_path, monkeypatch, platform=platform, **changes)
    make, made = s13_hand_off.make_key_pair, [0]

    def make_key_pair(private: Path, given: str) -> str:
        made[0] += 1
        if made[0] == no_pair:
            raise OSError(MESSAGE)
        return make(private, given)

    monkeypatch.setattr(s13_hand_off, "make_key_pair", make_key_pair)
    taken = take(world, Clock(world.state, []), None, "client")
    printed, run = own_lines(taken), taken.run
    system = {"darwin": "macos", "win32": "windows"}[platform]

    assert (run.run, run.verdict, run.reason) == (system, *verdict)
    assert taken.status == (0 if verdict[0] == "pass" else 1)
    assert f"S13, run {system}" in printed
    assert {row.labels["system"] for row in run.rows} == {system}
    assert values(run.rows, "connects", "credentials") == {(credentials,): value for credentials, value in connected.items()}
    assert values(run.rows, "refuses_a_wrong_host_key") == ({} if wrong_key is None else {(): wrong_key})
    if no_pair:
        assert "connects hand-off unrelated: not tried" in printed
    assert not {row.name for row in run.rows} - set(CLIENT_TABLE)
    assert {line["asked"]["DocumentName"] for line in world.log("start")} <= {STACK_DOCUMENT}
    assert not world.account.ec2.alive()

def test_the_command_lines_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[..., Taken]
) -> None:
    world = World(tmp_path, monkeypatch, platform="win32")
    programs, plugin = tmp_path / "programs", hosts_fixture.PLUGIN

    # The four programs are found on the `PATH` by the names Windows gives them, and on the two
    # other systems by their names alone.
    for name in ("ssh", "scp", "ssh-keygen", plugin):
        assert s13_hand_off.program(name, "win32") == str(programs / f"{name}.exe")
        assert s13_hand_off.program(name, "darwin") == s13_hand_off.program(name, "linux") == str(programs / name)

    # The proxy command as Windows' OpenSSH starts it, with no shell: each word between double
    # quotes, the program first, a backslash doubled only before a quote, and `%` doubled for `ssh`.
    with monkeypatch.context() as patch:
        script = (r"C:\Program Files\uv\python.exe", r"C:\a 100%\spikes\s13_hand_off.py", "proxy")
        patch.setattr(s13_hand_off, "PROXY", script)
        hand_off = Path(r"C:\Temp\hosts_fixture-0\hand-off-1")
        assert s13_hand_off.proxy_command(hand_off, "win32") == (
            r'"C:\Program Files\uv\python.exe" "C:\a 100%%\spikes\s13_hand_off.py" "proxy"'
            r' "C:\Temp\hosts_fixture-0\hand-off-1"'
        )
        assert s13_hand_off.proxy_command(hand_off, "darwin").startswith("'C:\\Program Files\\uv\\python.exe' ")
    assert s13_hand_off.windows_word('a\\"b c\\') == r'"a\\\"b c\\"'

    # A client run on Windows: its programs are those of the Windows names, since the others run
    # nothing, and the version in what Windows' `ssh -V` writes is read as on the two other systems.
    taken = take(world, Clock(world.state, []), None, "client")
    assert (taken.status, taken.run.run, taken.run.verdict) == (0, "windows", "pass"), taken.printed
    own_lines(taken)
    assert all(row.labels.items() >= WINDOWS.items() for row in taken.run.rows)
    assert values(taken.run.rows, "connects", "access", "credentials") == dict.fromkeys(CLIENT_CONNECTIONS, True)
    assert values(taken.run.rows, "scp_round_trip", "access") == {("hand-off",): True}

    # The arguments of `ssh` and of `scp`: the proxy command as above, for this script and the
    # connection's hand-off file, Windows' null device as its OpenSSH names it, and the two files
    # by their names in the folder `ssh` is started in, which Python's `tempfile` made.
    for by in ("ssh", "scp"):
        first = world.log(by)[0]
        # The options come before the host's name, and for `scp` before the two files.
        words = first["arguments"]
        options = options_of(words[: words.index("rhi-host")] if by == "ssh" else words[:-2])
        *script, hand_off = (word.strip('"') for word in options["ProxyCommand"].split('" "'))
        assert options["ProxyCommand"] == " ".join(f'"{word}"' for word in (*script, hand_off))
        assert script == [sys.executable, str(world.state / "proxy"), "proxy"]
        assert Path(hand_off).parent.parent == world.temporary and Path(hand_off).name.startswith("hand-off-")
        assert options["GlobalKnownHostsFile"] == "NUL"
        assert re.fullmatch(r"key-\d+", options["IdentityFile"])
        assert re.fullmatch(r"known-hosts-\d+", options["UserKnownHostsFile"])
        assert (options["StrictHostKeyChecking"], options["User"], options["ServerAliveInterval"]) == (
            "yes",
            "ubuntu",
            "60",
        )
        assert first["modes"] == ["0o700", "0o600", "0o600"]

    # The proxy started the plugin with the plugin's environment and the proxy's input, of which
    # it had read nothing, after the host's key was written, and gave `ssh` SSH's lines alone.
    plugins = world.log(plugin)
    assert {line["early"] for line in world.log() if "early" in line} == {0}
    assert [set(line["environment"]) for line in plugins[:2]] == [
        {SWITCH},
        {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"},
    ]
    assert {(line["input"], line["known_hosts"]) for line in plugins[:2]} == {("SSH-2.0-a-client\r\n", WRITTEN)}

    # A plugin the system cannot start: the proxy ends, and takes back the entry it wrote.
    world = World(tmp_path, monkeypatch, platform="win32")
    with s13_hand_off.Run(session=world.account, clock=lambda: 0.0, sleep=lambda _: None, platform="win32") as run:
        host = run.launch()
        (programs / f"{plugin}.exe").write_text("#!/no-such-interpreter\n")
        attempt = run.attempt(host, HOST_KEY, "true")
    assert attempt is not None and (attempt.connection.outcome, attempt.handed) == (Outcome.NOT_CONNECTED, False)
    assert world.log("push") and not world.log(plugin)

    # Where the plugin reads its logging configuration on Windows: a run is refused with one there.
    world = World(tmp_path, monkeypatch, platform="win32")
    assert s13_hand_off.plugin_logging("win32") == [programs / "seelog.xml", world.installed]
    world.installed.parent.mkdir(parents=True)
    world.installed.write_text("<seelog/>")
    taken = take(world, Clock(world.state, []), None, "client")
    assert taken.status == 2 and s13_hand_off.PLUGIN_LOGS in taken.printed
    assert not world.account.ec2.calls("run_instances") and not taken.given

    # The shared module on a system with no SIGHUP, no signal mask and no `termios`: it is imported,
    # takes the two signals that system has, makes and removes its temporary folder, and refuses to
    # ask for a code it could not hide.
    world = World(tmp_path, monkeypatch, platform="win32")
    with monkeypatch.context() as patch:
        patch.delattr(signal, "SIGHUP")
        patch.delattr(signal, "pthread_sigmask")
        patch.setitem(sys.modules, "termios", None)
        spec = importlib.util.spec_from_file_location("hosts_fixture_on_windows", REPO / "spikes" / "hosts_fixture.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        patch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        assert module.SIGNALS == (signal.SIGINT, signal.SIGTERM)
        before = signal.getsignal(signal.SIGTERM)
        with module.Script("S13", session=world.account, out=lambda _line: None) as script:
            folder = script._private()
            assert folder.is_dir() and folder.parent == world.temporary
            assert signal.getsignal(signal.SIGTERM) == script._interrupt
        assert not folder.exists() and signal.getsignal(signal.SIGTERM) == before
        with pytest.raises(module.Refused):
            module.ask_code()
        with s13_hand_off.unsignalled():
            pass
    assert hosts_fixture.SIGNALS == (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def stanza_of(text: str) -> tuple[str, dict[str, str]]:
    """A stanza of a configuration file of `ssh`: its first line, and its options."""
    head, *lines = text.splitlines()
    assert all(line.startswith("    ") for line in lines)
    return head, dict(line.strip().split(" ", 1) for line in lines)


@pytest.mark.parametrize("answer", ["yes", "no", "skip", "a signal"])
def test_the_editor_stanza(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[..., Taken], answer: str
) -> None:
    world = World(tmp_path, monkeypatch, platform="darwin")
    file = tmp_path / "home" / "editor-config"
    asked: list[str] = []

    def connects_through(text: str) -> None:
        # The one stanza, while the run waits: the alias, the user, strict checking and the
        # keepalive, and the run's identity and known-hosts file, in the run's folder.
        head, options = stanza_of(text)
        (folder,) = world.temporary.iterdir()
        (hand_off,) = folder.glob("hand-off-*")
        identity, known_hosts = (Path(options[name].strip('"')) for name in ("IdentityFile", "UserKnownHostsFile"))
        assert (head, options["HostKeyAlias"], options["User"]) == ("Host rhi-host", "rhi-host", "ubuntu")
        assert (options["StrictHostKeyChecking"], options["ServerAliveInterval"]) == ("yes", "60")
        assert (identity.parent, known_hosts.parent) == (folder, folder)
        assert identity.with_name(f"{identity.name}.pub").exists() and known_hosts.read_text() == ""
        # The proxy command is the script's, for a hand-off file the run keeps while it waits.
        assert options["ProxyCommand"] == s13_hand_off.proxy_command(hand_off)
        # Nothing of a session, a credential or the host is in the file.
        assert not [value for value in (HOST_1, *OWNER, *ASSUMED.values(), *SESSION.values()) if value in text]
        # An editor opens several connections through the one stanza: each one runs the proxy,
        # which writes the host's key before `ssh` checks it, and runs its command on the host.
        given = options | {"IdentityFile": str(identity), "UserKnownHostsFile": str(known_hosts)}
        words = [word for name, value in given.items() for word in ("-o", f"{name}={value}")]
        for _ in range(2):
            ran = subprocess.run(
                [str(tmp_path / "programs" / "ssh"), *words, "rhi-host", "--", "true"],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=False,
            )
            assert (ran.returncode, ran.stdout) == (0, OUTPUT)
            assert known_hosts.read_text() == f"rhi-host {HOST_KEY}\n"
            # What the editor's `ssh` logs holds no line of the plugin's: the plugin names its
            # session before SSH's first line, and `ssh` logs whatever it is given before it.
            assert ran.stderr == SSH_ERRORS.replace("\r\n", "\n")

    def ask(question: str) -> str:
        asked.append(question)
        if len(asked) == 1:
            connects_through(file.read_text(encoding="utf-8"))
            assert oct(file.stat().st_mode & 0o777) == "0o600"
            # An answer that is none of the three is asked again.
            return "perhaps"
        if answer == "a signal":
            send(signal.SIGINT)
        return f" {answer.upper()}\n"

    taken = take(world, Clock(world.state, []), None, "client", "--editor", str(file), ask=ask)
    printed = own_lines(taken)

    # The alias was printed, the question asked twice, and the file is gone when the run ends,
    # with the run's folder and the hand-off file in it, after a signal too.
    assert s13_hand_off.EDITOR_ALIAS.format(alias="rhi-host") in printed
    assert asked == [s13_hand_off.EDITOR_QUESTION] * 2
    assert not file.exists() and not list(world.temporary.iterdir())
    assert not world.account.ec2.alive()
    if answer == "a signal":
        assert (taken.status, taken.given) == (128 + signal.SIGINT, [])
        return
    # A row for yes and for no, labelled with the system, and none for skip.
    assert (taken.status, taken.run.run, taken.run.verdict) == (0, "macos", "pass")
    expected = {"yes": {("hand-off", "macos"): True}, "no": {("hand-off", "macos"): False}, "skip": {}}[answer]
    assert values(taken.run.rows, "editor_over_ssh", "access", "system") == expected

    # A file that is there is the owner's: the run does not start, and leaves it as it is.
    file.write_text("Host another\n", encoding="utf-8")
    world = World(tmp_path, monkeypatch, platform="darwin")
    taken = take(world, Clock(world.state, []), None, "client", "--editor", str(file), ask=ask)
    assert (taken.status, own_lines(taken)) == (2, [f"not started: {s13_hand_off.EDITOR_FILE}"])
    assert file.read_text(encoding="utf-8") == "Host another\n"
    assert not world.account.ec2.calls("run_instances")


def test_the_editor_is_tried_when_the_hand_off_did_not_connect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[..., Taken]
) -> None:
    # The host is up and enrolled, and the service opens no address the hand-off signed: the
    # owner still sees what the editor does through the stanza, which connects through the
    # hand-off, and answers. The row weighs on no verdict: the run fails on its `connects`.
    world = World(tmp_path, monkeypatch, platform="darwin", closed=["signed"])
    file = tmp_path / "home" / "editor-config"
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        _, options = stanza_of(file.read_text(encoding="utf-8"))
        (hand_off,) = next(world.temporary.iterdir()).glob("hand-off-*")
        assert options["ProxyCommand"] == s13_hand_off.proxy_command(hand_off)
        assert json.loads(hand_off.read_text())["access"] == Access.HAND_OFF.value
        return "no"

    taken = take(world, Clock(world.state, []), None, "client", "--editor", str(file), ask=ask)
    own_lines(taken)
    assert asked == [s13_hand_off.EDITOR_QUESTION]
    assert (taken.status, taken.run.verdict) == (1, "fail")
    assert values(taken.run.rows, "editor_over_ssh", "access", "system") == {("hand-off", "macos"): False}
    assert not file.exists() and not list(world.temporary.iterdir())


class Unremovable(PermissionError):
    """A removal the system refuses, as Python raises it, with the code Windows gives: only
    Windows' Python has it, and none on another system."""

    def __init__(self, code: int | None) -> None:
        super().__init__(13, MESSAGE)
        if code is not None:
            self.winerror = code


@pytest.mark.parametrize(
    ("platform", "held", "code", "status", "left"),
    [
        # A file that a program holds open, Windows' sharing violation: let go at once, after the
        # seconds of the first tries, and never.
        ("win32", 0.15, 32, 0, False),
        ("win32", 3.2, 32, 0, False),
        ("win32", None, 32, 128 + signal.SIGINT, True),
        # A removal Windows denies, which no program's end lifts, and, on a system where no
        # program's hold stops a removal, a refusal that is no hold.
        ("win32", None, 5, 1, True),
        ("darwin", None, None, 1, True),
    ],
)
def test_the_editor_s_file_is_removed_once_it_is_let_go(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    take: Callable[..., Taken],
    platform: str,
    held: float | None,
    code: int | None,
    status: int,
    left: bool,
) -> None:
    # Windows refuses to remove a file that a program still holds open, as an editor that is
    # closing may: the run waits for the file, however long, and removes it before it ends. It
    # waits for no other refusal: it says what it left, ends its host and records its run.
    world = World(tmp_path, monkeypatch, platform=platform)
    file = tmp_path / "home" / "editor-config"
    clock = Clock(world.state, [])
    unlink, answered_at = Path.unlink, [0.0]

    def held_open(path: Path, *arguments: Any, **more: Any) -> None:
        if path == file and (held is None or clock.now < answered_at[0] + held):
            if platform == "win32" and clock.now > answered_at[0] + 60:
                # The owner gives up on a file that is never let go.
                send(signal.SIGINT)
            raise Unremovable(code)
        unlink(path, *arguments, **more)

    def ask(_question: str) -> str:
        answered_at[0] = clock.now
        monkeypatch.setattr(Path, "unlink", held_open)
        return "yes"

    taken = take(world, clock, None, "client", "--editor", str(file), ask=ask)
    monkeypatch.setattr(Path, "unlink", unlink)
    printed = own_lines(taken)
    assert (taken.status, file.exists()) == (status, left), taken.printed
    assert not list(world.temporary.iterdir()) and not world.account.ec2.alive()
    # The run says what it waits for once the first tries are over, and what it left.
    waited = code == s13_hand_off.SHARING_VIOLATION and held != 0.15
    assert (s13_hand_off.EDITOR_HELD in printed) == waited
    assert (s13_hand_off.EDITOR_LEFT in printed) == left
    if not waited:
        # The first tries, a few seconds, and no more.
        assert clock.now - answered_at[0] < 10
    if status > 128:
        # A run that was interrupted records nothing.
        assert not taken.given
    else:
        assert (taken.run.verdict, values(taken.run.rows, "editor_over_ssh", "access")) == ("pass", {("hand-off",): True})
