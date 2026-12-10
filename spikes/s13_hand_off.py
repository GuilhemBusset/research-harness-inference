"""Spike S13, the mechanism: the hand-off's proxy, the three ways to start a session, and one
connection through them (agent hosts design, sections 6.1, 6.2, 10 and 12; evidence E36, E37, E43).

S13 settles which form of section 6.2 carries the hand-off of a session to a machine with no AWS
identity. This script is what its runs connect with. It launches no host and writes no record: the
runs, their cases and their record are `docs/measurements/s13.md`'s. It builds on the spikes'
shared module (`spikes/hosts_fixture.py`): `Run` is its `Script`, with one more connection.

    with s13_hand_off.Run() as run:
        ...
        connection = run.connect(host, enrolment.host_key, "true", form=Form.SIGNED_ADDRESS)

**The proxy.** Every connection is the system's `ssh` with this script as its proxy command, as
`rhi host proxy` will be (section 6.1): `PROXY`, then the connection's hand-off file. For the one
host, the one form and the one document that file names, the proxy does four things, in order:

1. it pushes the connection's public key for the user `ubuntu` through EC2 Instance Connect, as the
   module does, with the owner's credentials;
2. it starts the session as the form says, below;
3. it writes the host's SSH public host key, as the enrolment read it, into the connection's
   known-hosts file under the alias, as a new file of the same folder renamed over the old
   (`write_known_hosts`), before it relays a byte: until then it reads nothing of its input;
4. it replaces itself with `session-manager-plugin`, which so holds its input and its output.

The module's own connection writes the host's key before `ssh` starts, so it cannot show the order
that matters here: each connection of this script starts from a known-hosts file with no entry,
checked strictly. A connection that runs its command therefore shows that `ssh` read the file after
the proxy wrote it. A step that fails ends the proxy with the status 1 and nothing written, and
`ssh` then reports a connection that closed. The proxy takes the owner's credentials as the script
does, from its environment by the SDK's default chain, since `ssh` starts it with the script's
environment: a profile that asks for an MFA code asks for it at each connection.

**The plugin's own log.** The plugin's source at release 1.2.764.0 (E37) reads a logging
configuration from the file `PLUGIN_LOGGING` (`src/log/log_unix.go`), and at the level `info` it
writes the address of each opening, signed or not, to the log that file names
(`src/websocketutil/websocketutil.go`). It also watches the folder, and takes up a configuration
made or changed while a session lasts (`src/log/config_watcher.go`). An install of AWS's puts only
a template there, and with no such file the plugin's own configuration is off. Two things keep an
address out of a log, and each covers what the other cannot:

- The script starts no session while the file is there, whatever it holds (`plugin_logs`): a
  level, a list of levels and an exception for one source file each turn a log on, and an output
  may be something other than a file. A run refuses to start, with the sentence `PLUGIN_LOGS`,
  before its first launch (`Run`). The proxy looks before its first step, and with the file there
  does none of the four; it looks again as the last thing before it starts the plugin, since a
  session takes time to start, and with the file there it starts no plugin.
- A file made after that last look is one no look can see. So the plugin is started unable to
  write a byte to any file (`write_no_file`): the proxy sets the greatest size of a file its
  process may write to 0, and the plugin, which replaces that process, inherits it. The plugin's
  input, its output and the connection it opens are not files, and it writes no file of its own
  in a session; a log it is told to write stays empty.

**`ssh`** runs as the module runs it (`hosts_fixture.ssh_command`): no configuration file, batch
mode, one identity, no shared connection, strict checking under the alias, and with them a
keepalive of `KEEPALIVE` seconds (section 17). The script runs it itself, reads what it wrote to
tell the outcome as the module does (`hosts_fixture.outcome_of`), and shows none of it. A
connection ends in one of the module's four outcomes: `ran`, `key_refused`, `host_key_changed`,
`not_connected`. Whatever fails before `ssh` starts, the role and its assumption included, is
`not_connected`.

**The three ways to start a session** (`Form`), and what the plugin is started with
(`Credentials`). From the plugin's source at release 1.2.764.0 (E37): the variable `SWITCH` set to
`true` switches its credential lookup off; an address that carries a query parameter of a SigV4
query signature is taken as signed, and the lookup is skipped; otherwise the plugin signs the
opening's headers for the service `SERVICE` with the credentials it finds, and with none it
attempts the opening unsigned.

- `unsigned`, the baseline, built on by nothing. The session is started with the owner's
  credentials. The plugin is started with the switch and with no variable whose name begins with
  `AWS_`: credentials `none`.
- `signed_address`, form 1. The session is started with the owner's credentials, which stand for
  the hosts API's. Its stream address is given a SigV4 query signature of a GET, for the service
  `SERVICE` and the session's region, with those same credentials, valid `ADDRESS_SECONDS` seconds,
  the life of a pushed key (`signed`). Those same are one set, read once (`frozen`): the SDK may
  renew the owner's credentials between two readings, so the proxy starts the session with a
  client of the set it then signs the address with. The plugin is started as in the baseline,
  credentials `none`, or with an access key and a secret made at random when the run starts, of no
  principal, and without the switch: credentials `unrelated`, a machine that holds someone else's
  credentials.
- `session_credentials`, form 2. The script finds the one role under the IAM path `ROLE_PATH`
  (`src/rhi/hosts/connect.py`) and assumes it, with the owner's credentials, for `ROLE_SECONDS`
  seconds, under a session policy that allows `ssm:StartSession` on the one host and the one
  document of the connection, and `ssmmessages:OpenDataChannel`, and nothing else
  (`session_policy`). The proxy starts the session with those credentials, and the plugin with
  them as its three variables, with no other variable whose name begins with `AWS_` and without
  the switch: credentials `session`. Each assumption has a role session name of its own, made at
  random: the role allows a data channel to the caller that started the session, and that name is
  part of who a caller is.

The session is the plugin's first argument, since no variable whose name begins with `AWS_` may
hold it; its region and `StartSession` follow, as the module gives them.

**What is printed** (sections 6.2 and 10). Session material in any form is never printed, logged
or recorded: a session's ID, address and token, the signed address, the credentials of form 2 and
the made-up ones. It lives in the memory of the script's processes, in the plugin's arguments and
environment, and, between the script and its proxy, in the connection's hand-off file, which only
the owner can read (mode 0600, in the module's temporary folder of mode 0700). The script removes
that file when the connection has ended, and the folder when it ends. The plugin is started only
while it has no logging configuration, and can write no file (above). What the plugin writes
reaches only `ssh`; the proxy points its own error stream, and so the plugin's, at the null device,
since `ssh` would otherwise show it, and turns Python's logging and warnings off. What `ssh` writes
is read by the script and never shown. Nothing is printed but what the shared module prints, the
line of a step, with its outcome and its seconds, and fixed sentences: the module's, and
`PLUGIN_LOGS`.

Run by hand, the script has nothing to do before the runs are written:

    uv run --locked python spikes/s13_hand_off.py --help
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import resource
import secrets
import shlex
import signal
import string
import subprocess
import sys
import tempfile
import time
import warnings
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials as SdkCredentials

import hosts_fixture
from hosts_fixture import ALIAS, CALL_ERRORS, REFUSED, Connection, Host, Outcome, Step

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NAME = "s13_hand_off"
SPIKE = "S13"

# The fixture's connect role and its SSH document (`rhi.hosts.connect`). That module imports the
# CDK, which a spike does not need: tests/unit/spikes/test_s13.py holds the copies equal to it.
ROLE_PATH = "/rhi/hosts-connect/"
HOST_DOCUMENT = "rhi-host-ssh"

# The service a data channel is opened with, and whose name a signature of the opening carries.
SERVICE = "ssmmessages"
# Seconds a signed address is valid: the life of a pushed key (evidence, E36).
ADDRESS_SECONDS = 60
# Seconds the credentials of form 2 are valid: the least STS gives.
ROLE_SECONDS = 900
# Seconds between two of `ssh`'s keepalives (section 17).
KEEPALIVE = 60

# The variable that switches the plugin's credential lookup off, and the variables it and the SDK
# read credentials from.
SWITCH = "SSM_PLUGIN_SKIP_CLIENT_CONFIGURE"
AWS_VARIABLES = "AWS_"
ACCESS_KEY, SECRET_KEY, SESSION_TOKEN = "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"
# The same three as the SDK names them for a client.
SDK_NAMES = {
    ACCESS_KEY: "aws_access_key_id",
    SECRET_KEY: "aws_secret_access_key",
    SESSION_TOKEN: "aws_session_token",
}

# The actions of form 2's session policy.
START_SESSION = "ssm:StartSession"
OPEN_DATA_CHANNEL = "ssmmessages:OpenDataChannel"
# What the name of a document of AWS's own begins with: its ARN holds no account.
AWS_DOCUMENTS = "AWS-"

# What an access key of a user begins with, and the characters of one and of a secret.
KEY_START = "AKIA"
KEY_CHARACTERS = string.ascii_uppercase + "234567"
SECRET_CHARACTERS = string.ascii_letters + string.digits + "+/"

# The proxy's command line, before the hand-off file: this script, by the interpreter that runs it.
PROXY: tuple[str, ...] = (sys.executable, str(Path(__file__).resolve()), "proxy")

# Where the plugin reads its logging configuration, on Linux and on macOS (its source, E37).
PLUGIN_LOGGING = Path("/usr/local/sessionmanagerplugin/seelog.xml")
# What a run that is refused for it prints.
PLUGIN_LOGS = (
    "session-manager-plugin has a logging configuration, a seelog.xml in its folder, and its log"
    " would hold the address of a session: remove that file and run again."
)

USAGE = "s13_hand_off has no run of its own yet, and takes no argument but --help: ssh runs it as its proxy command."


class Form(StrEnum):
    """The three ways to start a session (section 6.2)."""

    UNSIGNED = "unsigned"
    SIGNED_ADDRESS = "signed_address"
    SESSION_CREDENTIALS = "session_credentials"


class Credentials(StrEnum):
    """What the machine that runs the plugin holds, and so what the plugin is started with."""

    NONE = "none"
    UNRELATED = "unrelated"
    SESSION = "session"


# The forms, each with the credentials it is tried with.
PAIRS = frozenset(
    {
        (Form.UNSIGNED, Credentials.NONE),
        (Form.SIGNED_ADDRESS, Credentials.NONE),
        (Form.SIGNED_ADDRESS, Credentials.UNRELATED),
        (Form.SESSION_CREDENTIALS, Credentials.SESSION),
    }
)
# The variables that hold each kind of credentials, and all of them.
VARIABLES: dict[Credentials, frozenset[str]] = {
    Credentials.NONE: frozenset(),
    Credentials.UNRELATED: frozenset({ACCESS_KEY, SECRET_KEY}),
    Credentials.SESSION: frozenset({ACCESS_KEY, SECRET_KEY, SESSION_TOKEN}),
}


class NoRole(Exception):
    """The fixture does not hold exactly one role under `ROLE_PATH`."""


class NotPushed(Exception):
    """EC2 Instance Connect answered that it did not push the key."""


class PluginLogs(Exception):
    """The plugin has a logging configuration: no run starts, and no plugin is handed a session."""


# The three ways.


def made_up() -> dict[str, str]:
    """An access key and a secret of no principal, made at random, as the variables that hold them."""
    key = KEY_START + "".join(secrets.choice(KEY_CHARACTERS) for _ in range(16))
    secret = "".join(secrets.choice(SECRET_CHARACTERS) for _ in range(40))
    return {ACCESS_KEY: key, SECRET_KEY: secret}


def frozen(session: Any) -> dict[str, str]:
    """The owner's credentials as they are at one moment, as the variables that hold them, the
    token only if they have one. The SDK renews credentials that near their end, so two readings
    may be two sets: what must be of one set takes it from one reading."""
    owner = session.get_credentials().get_frozen_credentials()
    keys = {ACCESS_KEY: owner.access_key, SECRET_KEY: owner.secret_key}
    return keys | ({SESSION_TOKEN: owner.token} if owner.token else {})


def signed(address: str, credentials: Any, region: str) -> str:
    """A session's stream address with a SigV4 query signature of a GET, for the service `SERVICE`
    and `region`, with `credentials`, valid `ADDRESS_SECONDS` seconds: the SDK's own query signer."""
    request = AWSRequest(method="GET", url=address)
    SigV4QueryAuth(credentials, SERVICE, region, expires=ADDRESS_SECONDS).add_auth(request)
    return str(request.url)


def connect_role(iam: Any) -> str:
    """The ARN of the one role under the IAM path `ROLE_PATH`."""
    roles = [role["Arn"] for role in iam.list_roles(PathPrefix=ROLE_PATH).get("Roles", [])]
    if len(roles) != 1:
        raise NoRole
    return roles[0]


def session_policy(*, role: str, region: str, instance: str, document: str) -> dict[str, Any]:
    """The session policy of form 2: `ssm:StartSession` on one instance and one document, and
    `ssmmessages:OpenDataChannel` on the sessions of the account and the region, as the role itself
    names them, and nothing else. The partition and the account are the role's, read from its ARN.
    The role's own conditions hold under it: a session policy only narrows."""
    _, partition, _, _, account, _ = role.split(":", 5)
    owner = "" if document.startswith(AWS_DOCUMENTS) else account
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": START_SESSION,
                "Resource": [
                    f"arn:{partition}:ec2:{region}:{account}:instance/{instance}",
                    f"arn:{partition}:ssm:{region}:{owner}:document/{document}",
                ],
            },
            {
                "Effect": "Allow",
                "Action": OPEN_DATA_CHANNEL,
                "Resource": f"arn:{partition}:ssm:{region}:{account}:session/*",
            },
        ],
    }


def plugin_environment(own: Mapping[str, str], credentials: Credentials, keys: Mapping[str, str]) -> dict[str, str]:
    """The environment the plugin is started with: `own` without the switch and without any variable
    whose name begins with `AWS_`, then the switch for the credentials `none`, and for the two
    others their variables, `keys`, and no switch."""
    if set(keys) != VARIABLES[credentials]:
        raise ValueError("the credentials are the variables of their kind")
    environment = {name: value for name, value in own.items() if not name.startswith(AWS_VARIABLES) and name != SWITCH}
    return environment | ({SWITCH: "true"} if credentials is Credentials.NONE else dict(keys))


# The plugin's own log.


def plugin_logs() -> bool:
    """Whether the plugin has a logging configuration at this moment, and so may write a session's
    address to a log. Whatever the file holds, and whatever it is: with no file there is no log."""
    return os.path.lexists(PLUGIN_LOGGING)


def write_no_file() -> None:
    """From here on this process, and the program that replaces it, can write no byte to a file:
    the greatest size of a file it may write is 0, for good, and the signal the system sends with
    each refusal is ignored, so that a write fails and nothing ends. A pipe, a socket and a device
    are not files in this sense."""
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))


# The proxy.


def write_known_hosts(known_hosts: Path, host_key: str) -> None:
    """Write a host's SSH public host key under the alias as the whole of a known-hosts file: a new
    file of the same folder, for its owner alone, renamed over the old."""
    if not hosts_fixture.is_host_key(host_key):
        raise ValueError("a host's key is the one its enrolment read")
    handle, new = tempfile.mkstemp(dir=known_hosts.parent, prefix=f"{known_hosts.name}.")
    try:
        with os.fdopen(handle, "w", encoding="ascii") as file:
            file.write(f"{ALIAS} {host_key}\n")
        os.replace(new, known_hosts)
    except BaseException:
        Path(new).unlink(missing_ok=True)
        raise


def proxy_command(hand_off: Path) -> str:
    """This script as `ssh` takes a proxy command: one line that a shell reads, each word quoted for
    it, and each `%` doubled, which `ssh` would otherwise read as its own. It names the hand-off
    file and holds nothing of what is in it."""
    return shlex.join([*PROXY, str(hand_off)]).replace("%", "%%")


def hand(given: Mapping[str, Any], session: Any = None) -> tuple[list[str], dict[str, str]]:
    """The proxy's first three steps for the connection a hand-off file gives: the key pushed, the
    session started as the form says, the host's key written. What the fourth starts: the plugin's
    command line and its environment. `session` is the SDK's session of the owner's credentials,
    the default chain's unless given. With a logging configuration of the plugin there before the
    first step, none is done, and with one there after the third, nothing is given to start."""
    # Before anything of a session exists: the plugin would write its address to its log.
    if plugin_logs():
        raise PluginLogs
    session = hosts_fixture.default_session() if session is None else session
    clients = hosts_fixture.connect(session)
    form, credentials, keys = Form(given["form"]), Credentials(given["credentials"]), given["keys"]
    environment = plugin_environment(os.environ, credentials, keys)

    pushed = clients.instance_connect.send_ssh_public_key(
        InstanceId=given["instance"], InstanceOSUser=hosts_fixture.USER, SSHPublicKey=given["public_key"]
    )
    if not pushed.get("Success"):
        raise NotPushed

    # Form 2 starts the session with the credentials it gives the plugin, the two others with the
    # owner's, as one set: the client signs `StartSession` with it, and form 1 the address.
    starter = keys if form is Form.SESSION_CREDENTIALS else frozen(session)
    opener = session.client("ssm", **{SDK_NAMES[name]: value for name, value in starter.items()})
    # An empty set of parameters is none: a document that fixes its port takes none.
    parameters = {"Parameters": given["parameters"]} if given["parameters"] else {}
    answer = dict(opener.start_session(Target=given["instance"], DocumentName=given["document"], **parameters))
    region = opener.meta.region_name
    if form is Form.SIGNED_ADDRESS:
        owner = SdkCredentials(starter[ACCESS_KEY], starter[SECRET_KEY], starter.get(SESSION_TOKEN))
        answer["StreamUrl"] = signed(answer["StreamUrl"], owner, region)
    command = [hosts_fixture.program(hosts_fixture.PLUGIN), hosts_fixture.session_of(answer), region]

    write_known_hosts(Path(given["known_hosts"]), given["host_key"])
    # The last look, as late as one can be: the steps above took time, a call to the service among
    # them, and a configuration made meanwhile is one the plugin would read as it starts.
    if plugin_logs():
        raise PluginLogs
    return [*command, hosts_fixture.START_SESSION], environment


def proxy(hand_off: Path, *, session: Any = None) -> int:
    """What `ssh` runs as its proxy command: the four steps, the last of which replaces this
    process with the plugin and so never returns. 1 when a step failed, with nothing written: the
    error stream, the plugin's after it, goes to the null device from the start, and the SDK's
    logging and Python's warnings are off. The plugin is started unable to write a file, once this
    process has written its last, the known-hosts file."""
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")
    # Whatever a step raises: the SDK's errors are of no one class, and each carries text of AWS's.
    try:
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 2)
        os.close(null)
        command, environment = hand(json.loads(hand_off.read_text(encoding="utf-8")), session)
        write_no_file()
        os.execve(command[0], command, environment)
    except Exception:  # noqa: BLE001 - see above; nothing of it is written
        return 1


# The connection.


class Run(hosts_fixture.Script):
    """One run of S13: the shared module's script, whose `connect` is a connection through the
    proxy. `unrelated` holds the made-up credentials of the run, which are never printed. Entering
    the block refuses as the module's does, and before it, with `PluginLogs` and the sentence
    `PLUGIN_LOGS`, while the plugin has a logging configuration."""

    def __init__(
        self,
        *,
        session: Any = None,
        out: Callable[[str], object] = hosts_fixture.say,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = time.sleep,
    ) -> None:
        super().__init__(SPIKE, session=session, out=out, clock=clock, sleep=sleep)
        self.unrelated = made_up()
        # The SDK's session the role is found and assumed with, and the role once it is found.
        self._owner = session
        self._role: str | None = None

    def _prepare(self) -> None:
        """This script's own condition on the machine, then the module's: nothing is launched for a
        run whose every connection the proxy would refuse."""
        started = self._clock()
        if plugin_logs():
            self._step(Step.MACHINE, REFUSED, started)
            self._out(PLUGIN_LOGS)
            raise PluginLogs
        super()._prepare()

    def connect(
        self,
        host: Host,
        host_key: str,
        command: str,
        *,
        form: Form,
        credentials: Credentials = Credentials.NONE,
        document: str = hosts_fixture.SSH_DOCUMENT,
        parameters: Mapping[str, Sequence[str]] | None = None,
    ) -> Connection:
        """Connect to `host` once through the proxy and run `command` on it, the session started as
        `form` says and the plugin with `credentials`, with `document` and `parameters`: AWS's SSH
        document unless given, and port 22 for it unless given, no parameter for any other. The
        proxy writes `host_key`, the SSH public host key the enrolment read, and `ssh` trusts it
        alone. The outcome, and the command's status and output."""
        if not hosts_fixture.is_host_key(host_key):
            raise ValueError("a host's key is the one its enrolment read")
        if (form, credentials) not in PAIRS:
            raise ValueError("a form is tried with the credentials section 6.2 gives it")
        if parameters is None:
            parameters = hosts_fixture.SSH_PARAMETERS if document == hosts_fixture.SSH_DOCUMENT else {}
        started = self._clock()
        connection, error = self._hand_off(
            host,
            host_key,
            command,
            form=form,
            credentials=credentials,
            document=document,
            parameters={name: list(values) for name, values in parameters.items()},
        )
        self._step(Step.CONNECT, connection.outcome.value, started, error)
        return connection

    def assume(self, host: Host, document: str) -> dict[str, str]:
        """The credentials of form 2 for one host and one document, as the three variables that hold
        them: the connect role, assumed with the owner's credentials for `ROLE_SECONDS` seconds
        under `session_policy`. They are a credential: never printed."""
        if self._owner is None:
            self._owner = hosts_fixture.default_session()
        if self._role is None:
            self._role = connect_role(self._owner.client("iam"))
        policy = session_policy(
            role=self._role, region=self.clients.ssm.meta.region_name, instance=host.instance, document=document
        )
        answer = self._owner.client("sts").assume_role(
            RoleArn=self._role,
            RoleSessionName=f"s13-{secrets.token_hex(8)}",
            DurationSeconds=ROLE_SECONDS,
            Policy=json.dumps(policy),
        )
        given = answer["Credentials"]
        return {
            ACCESS_KEY: given["AccessKeyId"],
            SECRET_KEY: given["SecretAccessKey"],
            SESSION_TOKEN: given["SessionToken"],
        }

    def _hand_off(
        self,
        host: Host,
        host_key: str,
        command: str,
        *,
        form: Form,
        credentials: Credentials,
        document: str,
        parameters: dict[str, list[str]],
    ) -> tuple[Connection, str | None]:
        """The connection, and the class name of the error that ended it before `ssh` started, if
        one did."""
        nothing = Connection(Outcome.NOT_CONNECTED)
        self._connections += 1
        try:
            # A folder that cannot be made is a connection that cannot be: an outcome, not an error.
            folder = self._private()
            identity = folder / f"key-{self._connections}"
            known_hosts = folder / f"known-hosts-{self._connections}"
            hand_off = folder / f"hand-off-{self._connections}"
            public = hosts_fixture.make_key_pair(identity)
            # No entry: the proxy writes the host's key, and `ssh` reads it after.
            known_hosts.touch(mode=0o600, exist_ok=False)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return nothing, None
        try:
            keys: dict[str, str] = {}
            if credentials is Credentials.UNRELATED:
                keys = dict(self.unrelated)
            elif credentials is Credentials.SESSION:
                keys = self.assume(host, document)
        except CALL_ERRORS as error:
            return nothing, type(error).__name__
        given = {
            "instance": host.instance,
            "form": form.value,
            "credentials": credentials.value,
            "document": document,
            "parameters": parameters,
            "public_key": public,
            "host_key": host_key,
            "known_hosts": str(known_hosts),
            "keys": keys,
        }
        words = hosts_fixture.ssh_command(
            identity=identity.name, known_hosts=known_hosts.name, proxy=proxy_command(hand_off), command=command
        )
        # The module's command line, with the keepalive among its options, before the host's name.
        words[3:3] = ["-o", f"ServerAliveInterval={KEEPALIVE}"]
        try:
            # For the owner alone from its making, like the folder it is in.
            with os.fdopen(os.open(hand_off, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                json.dump(given, file)
            # `ssh` is started in the folder, as the module starts it, with the script's environment,
            # which the proxy takes the owner's credentials from.
            ended = subprocess.run(words, stdin=subprocess.DEVNULL, capture_output=True, cwd=folder, check=False)
        except (OSError, ValueError):
            # The file could not be written, or `ssh` could not be started with this command.
            return nothing, None
        finally:
            # The connection has ended: its proxy has read the file, and nothing else will.
            with contextlib.suppress(OSError):
                hand_off.unlink(missing_ok=True)
        # The error stream of `ssh` tells the outcome and goes no further.
        outcome = hosts_fixture.outcome_of(ended.returncode, ended.stderr.decode(errors="replace"))
        if outcome is not Outcome.RAN:
            return Connection(outcome), None
        return Connection(outcome, ended.returncode, ended.stdout), None


# Run by hand.


class Parser(argparse.ArgumentParser):
    """The command's arguments. What it is given and does not take may be anything, a name or an
    address: the refusal is a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{USAGE}\n")


def arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = Parser(
        prog=NAME,
        description=(
            "Spike S13, the mechanism: the proxy that ssh runs to reach a host through Session"
            " Manager, with the session started in one of the three ways of the agent hosts"
            " design, section 6.2. The runs of docs/measurements/s13.md connect with it. It has no"
            " run of its own: by hand, it only prints this."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="proxy")
    relay = commands.add_parser("proxy", help="what ssh runs as its proxy command, with a connection's hand-off file")
    relay.add_argument("hand_off", type=Path, help="the file a connection of this script wrote for its proxy")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None, *, session: Any = None) -> int:
    """Run the proxy for one connection: it becomes the plugin, or returns 1."""
    given = arguments(sys.argv[1:] if argv is None else argv)
    return proxy(given.hand_off, session=session)


if __name__ == "__main__":
    sys.exit(main())
