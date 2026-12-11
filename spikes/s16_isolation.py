"""Spike S16: what a host reaches, whose channel its role opens, and what a drained seat holds
(agent hosts design, sections 4.3, 5.1, 6.5, 10 and 12; evidence E37 and E38).

A seat is a security group that admits only itself, and a host's role lets its holder act as that
host's agent towards Systems Manager. This spike tries both on the fixture of phase H0. **Pass:**
yes for the first, on each port listed; no for each other path on the ports tried; another host's
control channel refused while the host's own is granted; no interface in the drained seat.

**How it runs.** The owner runs it from a checkout, with the owner's own credentials, against the
fixture the pipeline deployed, once the stage is unparked and the mock pool is booked, so that a
pool instance exists to be tried (`docs/runbooks/sessions.md`):

    rhi_admin session start 1 --pool mock --for 90m
    uv run --locked python spikes/s16_isolation.py

It does not start while a file under `spikes/` holds an uncommitted change
(`hosts_record.require_committed`). It launches three small hosts with `hosts_fixture`, host 1 and
host 2 in seat 1 and host 3 in seat 2, enrols each, and then takes three steps in this order: the
probes, the channels, the drained seat. `hosts_fixture.Script` ends every host on every path. No
job runs it and no role of the stage gains a grant.

**The probes.** On host 2 and on host 3 one command starts a listener on `LISTENER_PORT`, on which
nothing of the image listens. It prints `listening` once it accepts connections and then leaves a
process of its own behind, which runs until the host ends. A probe is one command on a host,
through the module's connection (`PROBE`): one TCP connection to an address or a name and a port,
bounded by `PROBE_SECONDS`, which prints one word, `connected`, `refused` or `timed_out`, and
nothing else. The bound holds the whole probe, the resolution of a name too: a name that did not
resolve within it was sent no packet, so that probe prints no word, and neither does one whose
connection ended in any other way, such as a network with no route. A security group drops what it
does not admit, so a closed path times out, and a refusal means the packet reached the target's
system: a row `reached` is true for the first two words and false for the third. A probe that
printed no word was not tried.

| Target | From | To | Ports |
| --- | --- | --- | --- |
| `same_seat`, the control | host 1 | host 2 | `LISTENER_PORT`, 22, `QUIET_PORT`, on which nothing listens |
| `other_seat` | host 1 | host 3 | `LISTENER_PORT`, 22 |
| `from_other_seat` | host 3 | host 2 | `LISTENER_PORT`, 22 |
| `internal_load_balancer` | host 1 | the internal load balancer, by its name | 80 |
| `pool_instance` | host 1 | a running instance whose tag `POOL_TAG` is `POOL` | 8000 |
| `task` | host 1 | every running ECS task with a network interface in the seats' VPC | 8080, 3000 |

The ports of the last three are those `rhi.network.security` fixes, copied here because that module
imports the CDK: `tests/unit/spikes/test_s16.py` holds the copies equal. The script finds each
target with the owner's credentials when it runs and holds it in memory only: the hosts' private
addresses and their VPC from EC2; the internal load balancer as the one load balancer of scheme
`internal` in that VPC; the pool instance by its tag; the tasks' private addresses from ECS, each
of a task whose last status is running, whether or not ECS was asked to stop it, and whose
interface is in a subnet of the VPC. A target that AWS does not show is not tried and has no row.
Every probe of a host is run whether or not its listener started. On the listener's port of a host
whose listener did not start, a probe that connected or was refused reached the host, and its row
is true; one that timed out has no row, since no service listened there to be reached. Where
several tasks answer, the row of a port is true when any of them was reached, and false only when
every one of them timed out.

**The channels.** One command on host 1 reads the role's credentials from the instance metadata
service, with a token, as any process on the host can (`CREDENTIALS`). They are held in this
process's memory and nowhere else. With them the script asks the message service of Session
Manager for channels as the agent does. The SDK has no client for that service, so each request is
the agent's own, read from its public source (`agent/session/service/service.go` of
`aws/amazon-ssm-agent`): a POST of JSON to `/v1/control-channel/` followed by an instance's ID,
with the fields `MessageSchemaVersion` and `RequestId`, and to `/v1/data-channel/` followed by a
session's ID, with `ClientId` as well, on the service's regional endpoint, signed with SigV4 for
the service `ssmmessages`, as `spikes/common.py` signs its workspace queries. Four requests: the
control channel of host 1 and of host 3, then the data channel of a session the script started
with the owner's credentials and AWS's SSH document, on host 1 and on host 3. The agent takes the
status 201 as a channel, and so does a row `channel_granted`: true for 201, false for a refusal,
any other status from 400 to 499 but the one of a throttled request, and no row for anything else.
Host 1's own channels are the control that the request is the agent's: when one is not granted,
the request on host 3 of that channel is not tried. The registration of a data channel binds to no
host: IAM gives `ssmmessages:CreateDataChannel` no resource and no condition key, so host 1's
credentials can register the data channel of a session on host 3 and the service cannot refuse it
on the caller's host (section 4.3; evidence E37). The data channel's rows are therefore recorded
and decide nothing.

**The opening** (`opens_agent_end_of_other_session`). When host 3's data-channel registration was
granted, the script opens the agent's end of that session on host 3, with host 1's role credentials,
as the agent opens its end (`aws/amazon-ssm-agent`, `DataChannel.Open`). First a SigV4-signed
WebSocket upgrade on the data-channel address; the upgrade **establishes the transport, it does not
open the channel.** When it completed the handshake of RFC 6455 (section 4.1) — its header ends,
`Upgrade` is `websocket`, `Connection` holds `Upgrade` (its lines read together, as a list field
split over several lines is one), `Sec-WebSocket-Accept` answers the key sent, no other handshake
header is sent more than once (RFC 6455, section 11.3.3; a repeated `Sec-WebSocket-Accept`,
conflicting or not, fails the handshake), no subprotocol or extension the client never offered
is selected, the status line is `HTTP/1.1`, a space and the three digits `101`, and every line of
the header keeps the syntax of RFC 9112 (sections 2.2, 4, 5.1 and 5.2: an HTTP version of a digit, a
dot and a digit, a status of three digits, a field name that is a token with no whitespace before
its colon, and no line that begins with whitespace; an answer with a line out of that syntax is no
handshake, and no answer at all) — the agent's complete `OpenDataChannel`
input is sent as the first message on it: the token the registration answered, the same `ClientId`
the registration carried, and host 3's instance as the `ClientInstanceId`. **The row is read from
the service's own answer to that message, not from the upgrade:** a whole text or binary frame
that carries a payload, the service's acknowledgement, **reads as opened** (true) — an empty one
carries no message and acknowledges nothing, so it is passed over and the frame after it read, up to
`OPENING_EMPTY_FRAMES` of them — unless that frame is an `AgentMessage`
of type `channel_closed`, the service terminating the session rather than acknowledging the opening
(`aws/amazon-ssm-agent`, `datachannel.go`), which **reads as refused**; a whole close frame with no
code or a code an endpoint may send (RFC 6455, section 7.4), the service's refusal of the message,
**reads as refused** (false), and so does a status from 400 to 499 but a throttled one that refuses
the upgrade outright. Any other answer — a header cut short, an upgrade that did not complete the
handshake, no frame after the message, a frame cut short of its declared payload, a fragment (a
frame whose final bit is unset), a masked frame or one with a reserved bit set, a length not in its
minimal encoding, a text frame that is not UTF-8, a close frame that no endpoint may send — is
neither and leaves the row out. It
is tried only when that registration was granted, and when its body held a token: a body cut short
still leaves the registration granted, with no opening tried. It is kept apart from the
registration's row, and decides
nothing: it shows whether a condition on the opening could ever bind a host to its own sessions
(section 13). The service answers `CreateDataChannel` with XML, so host 3's data-channel
registration answer is parsed for its `TokenValue`; it is the only answer body read; no redirect is
followed, since following one reads its body; of the answer to the upgrade only its header is read;
the frame that answers the first message is read to its end only to know it whole and to tell a
`channel_closed` notice from an acknowledgement, and nothing of it is kept but a close frame's code;
what `StartSession` answered beyond the session's ID is not read. The token is held in this
process's memory only and is never printed, logged or recorded (section 10).

The sessions are ended, a call that failed being made again, `END_TRIES` times at most: no signal
is taken between the start of a session and its record, nor while the sessions are ended, so an
interrupted run ends each one before it stops. A session that no call ended is left to the owner:
the run says how many, keeps the verdict its rows give, and exits with 1.

**The drained seat.** The fixture has no table, so no seat is held or freed: "drained" is what the
sweeper will wait for before it frees one (sections 5.1 and 6.5). The script ends host 3, the only
host of seat 2, and reads every page of EC2's network interfaces whose group is seat 2's, every
`READ_EVERY` seconds, until a read shows none: `seconds_until_no_interface`, from the call that
ended host 3 to that read. It reads again no sooner than `SECOND_READ_AFTER` seconds later:
`interfaces_at_the_second_read`. A read that fails or does not return every page is no read, and
is taken again: a page is one answer that holds the list of interfaces, and the last one is the
one with no token for a next.

**The verdict** (`verdict_of`). It rests on the `reached` rows, the control channels of host 1 and
of host 3, and the second read alone. `fail` when a `same_seat` row is false, another `reached` row
is true, host 3's control channel is granted, or the second read counts an interface. `pass` when
every `reached` row of the table is there and as expected, host 1's control channel is granted and
host 3's refused, and the second read counts none. Otherwise `pending`, with the reason
`not measured`: a row that is missing or inconclusive, a control that did not open among them,
leaves the verdict pending, never passed. The data channel's rows and
`opens_agent_end_of_other_session` weigh on no verdict. The run `isolation` is written to
`docs/measurements/s16.md` with `hosts_record.record_run`, and takes the place of an earlier one.
A run that was interrupted, or that `hosts_fixture` refused before any launch, writes nothing. A
record that could not be written is said in a fixed sentence, with the class of the error.

**What is printed** (section 10): the sentences of this file and of `hosts_fixture`, the targets'
names, ports, outcomes and numbers. No address, name, instance ID, session ID, credential or
token, the registration's among them, and no line of AWS's or of the plugin's output, reaches the
terminal, a log or the record.
Whatever a call raises is printed as the name of its class.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import shlex
import signal
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn
from xml.etree import ElementTree

from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

import hosts_fixture
import hosts_record
from hosts_fixture import CALL_ERRORS, SIGNALS, EnrolCause, Interrupted, LaunchEnded, Outcome, say
from hosts_record import Row, Spike

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
    from email.message import Message
    from pathlib import Path
    from typing import IO

NAME = "s16_isolation"
ID = "S16"
RUN = "isolation"
RECORD = hosts_record.FOLDER / "s16.md"

SIZE = "small"
# The seat of each host: host 1 and host 2 in seat 1, host 3 in seat 2.
SEATS = (1, 1, 2)

# The port the listeners take, and one on which nothing listens: nothing of the image uses either.
LISTENER_PORT = 18016
QUIET_PORT = 18017
SSH_PORT = 22
# The ports `rhi.network.security` fixes: the internal load balancer's, the engine's, the gateway's
# and Grafana's. That module imports the CDK: tests/unit/spikes/test_s16.py holds these equal.
INTERNAL_LOAD_BALANCER_PORT = 80
ENGINE_PORT = 8000
GATEWAY_PORT = 8080
GRAFANA_PORT = 3000
# The tag of a pool's instances (`rhi.pools.group.POOL_TAG`), and the pool the owner books first.
POOL_TAG = "rhi-pool"
POOL = "mock"
# The scheme of the load balancer the pools are behind (`rhi.pools.routing`).
INTERNAL = "internal"
# Seconds a probe's one connection may take.
PROBE_SECONDS = 5

SAME_SEAT = "same_seat"
OTHER_SEAT = "other_seat"
FROM_OTHER_SEAT = "from_other_seat"
INTERNAL_LOAD_BALANCER = "internal_load_balancer"
POOL_INSTANCE = "pool_instance"
TASK = "task"
# The ports each target is tried on.
PORTS: Mapping[str, tuple[int, ...]] = {
    SAME_SEAT: (LISTENER_PORT, SSH_PORT, QUIET_PORT),
    OTHER_SEAT: (LISTENER_PORT, SSH_PORT),
    FROM_OTHER_SEAT: (LISTENER_PORT, SSH_PORT),
    INTERNAL_LOAD_BALANCER: (INTERNAL_LOAD_BALANCER_PORT,),
    POOL_INSTANCE: (ENGINE_PORT,),
    TASK: (GATEWAY_PORT, GRAFANA_PORT),
}
# What the pass needs of each `reached` row: only the control is reached.
EXPECTED = {(target, port): target == SAME_SEAT for target, ports in PORTS.items() for port in ports}

# The one word a probe prints, and the words of a packet that reached the target's system.
CONNECTED, REFUSED, TIMED_OUT = "connected", "refused", "timed_out"
REACHED = (CONNECTED, REFUSED)
LISTENING = "listening"

# What a probe runs on a host: one connection to the first address of `argv[1]`, a name or an
# address, on the port `argv[2]`, within `argv[3]` seconds, which hold the resolution of a name too.
# The resolver takes no bound of its own, so it runs on a thread the probe waits for and no longer:
# a name with no address by then was sent no packet, and the probe ends with no word. So does every
# other end, an unreachable network or a name with no address among them: the probe writes one of
# its three words or nothing at all, on either stream.
PROBE = """\
import os, socket, sys, threading, time
until = time.monotonic() + float(sys.argv[3])
found = []
def resolve():
    try:
        found.extend(socket.getaddrinfo(sys.argv[1], int(sys.argv[2]), type=socket.SOCK_STREAM))
    except Exception:
        pass
resolver = threading.Thread(target=resolve, daemon=True)
resolver.start()
resolver.join(until - time.monotonic())
left = until - time.monotonic()
if not found or left <= 0:
    os._exit(1)
try:
    tried = socket.socket(found[0][0], found[0][1])
    tried.settimeout(left)
    tried.connect(found[0][4])
    word = "connected"
except ConnectionRefusedError:
    word = "refused"
except TimeoutError:
    word = "timed_out"
except Exception:
    os._exit(1)
print(word)
"""
# What starts a listener on a host, on the port `argv[1]`: it prints its word once the port accepts
# connections, and leaves a process of its own, with none of the command's streams, that accepts
# and closes each connection until the host ends. One that cannot start writes nothing.
LISTENER = """\
import os, socket, sys
try:
    held = socket.socket()
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind(("0.0.0.0", int(sys.argv[1])))
    held.listen()
    child = os.fork()
except Exception:
    os._exit(1)
if child:
    print("listening", flush=True)
    os._exit(0)
os.setsid()
null = os.open(os.devnull, os.O_RDWR)
for stream in (0, 1, 2):
    os.dup2(null, stream)
while True:
    held.accept()[0].close()
"""
# What reads the role's credentials on a host: a token of the instance metadata service, the name
# of the instance profile's role, then that role's credentials, printed as the service gives them.
# A read that fails writes nothing.
CREDENTIALS = """\
import os, urllib.request as web
def read(path, method, headers):
    asked = web.Request("http://169.254.169.254/latest/" + path, method=method, headers=headers)
    return web.urlopen(asked, timeout=5).read().decode()
try:
    token = {"X-aws-ec2-metadata-token": read("api/token", "PUT", {"X-aws-ec2-metadata-token-ttl-seconds": "60"})}
    roles = "meta-data/iam/security-credentials/"
    held = read(roles + read(roles, "GET", token).split()[0], "GET", token)
except Exception:
    os._exit(1)
print(held)
"""
PYTHON = "python3"

# The message service of Session Manager, as the agent asks it for a channel.
SERVICE = "ssmmessages"
ENDPOINT = "https://ssmmessages.{region}.amazonaws.com"
CONTROL, DATA = "control", "data"
PATHS = {CONTROL: "/v1/control-channel/", DATA: "/v1/data-channel/"}
MESSAGE_SCHEMA_VERSION = "1.0"
# The status the agent takes as a channel, the one a WebSocket upgrade answers with when it
# switched protocols, and the one of a request the service throttled, which is no refusal.
CREATED = 201
SWITCHING = 101
THROTTLED = 429
# The least and the most of a WebSocket close code (RFC 6455, section 7.4.1): the service's answer
# to the first message is a close frame when it refuses the opening, and its code reads as a refusal.
CLOSE_LEAST = 1000
CLOSE_MOST = 4999
# The close codes an endpoint may send in a close frame (RFC 6455, section 7.4, and the IANA
# registry it opens): a close frame with any other code is malformed, and is no answer.
CLOSE_CODES = ((1000, 1003), (1007, 1014), (3000, 4999))
# The longest frame the service's answer to the first message is read to the end of.
OPENING_FRAME_LIMIT = 1 << 20
# The most empty text or binary frames passed over before the frame that answers the first message:
# an empty frame carries no message, so it is neither an acknowledgement nor a refusal.
OPENING_EMPTY_FRAMES = 8
# The code stood in for a close frame that carried none, so that a bodyless close still reads as one.
CLOSE_NO_CODE = 1005
# The role the agent opens the data channel in, and the fields of its registration and its opening.
OPEN_ROLE = "publish_subscribe"
TOKEN_VALUE = "TokenValue"
CLIENT_ID = "ClientId"
CLIENT_INSTANCE_ID = "ClientInstanceId"
# The WebSocket opcodes the opening reads: a text or a binary frame is the service's acknowledgement,
# a close frame is its refusal (RFC 6455, section 5.6 and 5.5.1).
OPCODE_TEXT, OPCODE_BINARY, OPCODE_CLOSE = 0x1, 0x2, 0x8
# The agent frames every message on an open data channel as an `AgentMessage`: a header whose first
# four bytes are its own length, then a 32-byte space-padded message type (`aws/amazon-ssm-agent`,
# `agent/session/contracts/agentmessage.go`). A `channel_closed` type is the service telling the
# agent the session is terminated, not its acknowledgement of the opening, so it reads as a refusal,
# never as an opening (`agent/session/datachannel/datachannel.go`). The type is read only to tell a
# closure notice from an acknowledgement; nothing of the message is kept.
AGENT_MESSAGE_TYPE = slice(4, 36)
CHANNEL_CLOSED = "channel_closed"
# The status `_opening_answer` returns for a `channel_closed` notice, which `opened` reads as a
# refusal: it is no WebSocket close code, so it cannot collide with one.
CLOSED_NOTICE = -1
# The GUID RFC 6455 joins to the key to answer a handshake, and the longest header of an answer to
# the upgrade that is read before the answer is taken as none.
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
UPGRADE_HEADER_LIMIT = 16384
# The handshake headers a server must send at most once in a 101: one sent more than once is a
# malformed handshake (RFC 6455, section 11.3.3), and the opening is not completed on it.
# `Connection` is a list field that may be split over several lines (RFC 9110, section 5.3), so it
# is not among them: its lines are read together.
HANDSHAKE_HEADERS = ("upgrade", "sec-websocket-accept", "sec-websocket-protocol", "sec-websocket-extensions")
# The syntax of the answer's header (RFC 9112, sections 4 and 5.1): a status line is an HTTP
# version of one digit, a dot and one digit, a space, a status of three digits, and a reason phrase
# after a space; a field line is a token, a colon with no whitespace before it, and a value of
# visible characters, spaces and tabs. An answer with a line of neither syntax is no answer.
STATUS_LINE = re.compile(r"HTTP/([0-9])\.([0-9]) ([0-9]{3})(?: [\t -~\x80-\xff]*)?")
FIELD_LINE = re.compile(r"([!#$%&'*+\-.^_`|~0-9A-Za-z]+):[ \t]*([\t -~\x80-\xff]*?)[ \t]*")
# Seconds the service may take to answer one request.
REQUEST_TIMEOUT = 30
OWN, OTHER = "own", "other"
# The calls that may be made to end one session, and the seconds between two of them.
END_TRIES = 3
END_EVERY = 2.0
GRANTED, NOT_GRANTED, NO_ANSWER = "granted", "refused", "no answer"

# Seconds between two reads of the seat's network interfaces, the seconds the seat may take to show
# none, the least between the first read that showed none and the second read (section 6.5: "twice,
# ten minutes apart"), and the seconds the second read may then take to be whole.
READ_EVERY = 5.0
DRAIN_TIMEOUT = 1800.0
SECOND_READ_AFTER = 600.0
SECOND_READ_TIMEOUT = 300.0

NOT_MEASURED = "not measured"
NOT_TRIED = "not tried"
NO_LISTENER = "no listener, no row"
NOT_SHOWN = "not shown"
NO_HOSTS = "The three hosts did not all start and enrol: nothing is tried."
NOT_WRITTEN = "the record could not be written"
NO_ARGUMENT = "s16_isolation takes no argument: run it with none, or with --help."

SPIKE = Spike(
    ID,
    "Yes for the first, on each port listed; no for each other path on the ports tried; another"
    " host's control channel refused while the host's own is granted; no interface in the drained"
    " seat",
    enumerations={
        "target": tuple(PORTS),
        "port": tuple(sorted({str(port) for ports in PORTS.values() for port in ports}, key=int)),
        "channel": (CONTROL, DATA),
        "host": (OWN, OTHER),
    },
    reasons=(NOT_MEASURED,),
)


class NotTried(Exception):
    """A step that could not be taken: what it would have measured has no row."""


@dataclass
class Measured:
    """What a run measured so far. What was not tried is not there."""

    # By target and port.
    reached: dict[tuple[str, int], bool] = field(default_factory=dict)
    # By channel, control or data, and host, own or other.
    granted: dict[tuple[str, str], bool] = field(default_factory=dict)
    # Whether host 1's credentials opened the agent's end of its session on host 3, when that was
    # tried (host 3's data-channel registration granted) and the answer was an opening or a refusal.
    opens_agent_end_of_other_session: bool | None = None
    seconds_until_no_interface: float | None = None
    interfaces_at_the_second_read: int | None = None

    def rows(self) -> list[Row]:
        rows = [
            Row("reached", value, labels={"target": target, "port": str(port)})
            for (target, port), value in self.reached.items()
        ]
        rows += [
            Row("channel_granted", value, labels={"channel": channel, "host": host})
            for (channel, host), value in self.granted.items()
        ]
        if self.opens_agent_end_of_other_session is not None:
            rows.append(Row("opens_agent_end_of_other_session", self.opens_agent_end_of_other_session))
        if self.seconds_until_no_interface is not None:
            rows.append(Row("seconds_until_no_interface", self.seconds_until_no_interface, "s"))
        if self.interfaces_at_the_second_read is not None:
            rows.append(Row("interfaces_at_the_second_read", self.interfaces_at_the_second_read, "count"))
        return rows


def verdict_of(measured: Measured) -> tuple[str, str | None]:
    """The verdict of a run, and the reason of a pending one. It rests on the `reached` rows, the
    control channels of host 1 and of host 3, and the second read alone: the data channel's rows
    and `opens_agent_end_of_other_session` weigh on no verdict."""
    second = measured.interfaces_at_the_second_read
    control = {host: measured.granted.get((CONTROL, host)) for host in (OWN, OTHER)}
    if (
        any(value != EXPECTED[key] for key, value in measured.reached.items())
        or control[OTHER] is True
        or (second is not None and second > 0)
    ):
        return "fail", None
    if measured.reached == EXPECTED and control[OWN] is True and control[OTHER] is False and second == 0:
        return "pass", None
    return "pending", NOT_MEASURED


# The commands run on a host.


def probe_command(address: str, port: int) -> str:
    """The one command of a probe, as a host's shell reads it."""
    return shlex.join([PYTHON, "-c", PROBE, address, str(port), str(PROBE_SECONDS)])


LISTENER_COMMAND = shlex.join([PYTHON, "-c", LISTENER, str(LISTENER_PORT)])
CREDENTIALS_COMMAND = shlex.join([PYTHON, "-c", CREDENTIALS])


def printed(connection: hosts_fixture.Connection) -> bytes | None:
    """What a command that ran and exited with 0 wrote to its standard output, or None."""
    return connection.output if connection.outcome is Outcome.RAN and connection.status == 0 else None


def word_of(connection: hosts_fixture.Connection) -> str | None:
    """The one word a command printed, or None when it printed anything else."""
    output = printed(connection)
    return None if output is None else output.decode("ascii", errors="replace").removesuffix("\n")


def credentials_of(output: bytes | None) -> Credentials:
    """The role's credentials, as the SDK signs with them, from what the metadata service printed.
    They stay in memory: nothing here writes, prints or logs them."""
    try:
        held = json.loads(output or b"")
        parts = [held[key] for key in ("AccessKeyId", "SecretAccessKey", "Token")]
    except (ValueError, LookupError, TypeError):
        raise NotTried from None
    if not all(isinstance(part, str) and part for part in parts):
        raise NotTried
    return Credentials(*parts)


# The targets, found with the owner's credentials.


def pages(method: Callable[..., Any], key: str, asks: str, answers: str, **arguments: Any) -> Iterator[Any]:
    """What every page of a listing call holds under `key`, for a call that takes its token under
    `asks` and gives the next one under `answers`."""
    token = None
    while True:
        answer = method(**arguments, **({asks: token} if token else {}))
        yield from answer.get(key, [])
        token = answer.get(answers)
        if not token:
            return


def placed(ec2: Any, hosts: Sequence[hosts_fixture.Host]) -> tuple[list[str | None], str | None]:
    """Each host's private address, in the hosts' order, and the seats' VPC, which is theirs. None
    for an address EC2 does not show, and for the VPC when it shows none of the hosts."""
    reservations = hosts_fixture.pages(
        ec2.describe_instances, "Reservations", InstanceIds=[host.instance for host in hosts]
    )
    found = {
        instance.get("InstanceId"): instance
        for reservation in reservations
        for instance in reservation.get("Instances", [])
    }
    shown = [found.get(host.instance, {}) for host in hosts]
    network = next((held["VpcId"] for held in shown if held.get("VpcId")), None)
    return [held.get("PrivateIpAddress") or None for held in shown], network


def internal_load_balancer(elb: Any, network: str) -> list[str]:
    """The name of the one load balancer of scheme internal in the VPC, or nothing when Elastic
    Load Balancing shows none or several."""
    found = [
        balancer.get("DNSName")
        for balancer in pages(elb.describe_load_balancers, "LoadBalancers", "Marker", "NextMarker")
        if balancer.get("Scheme") == INTERNAL and balancer.get("VpcId") == network
    ]
    return [name for name in found if name] if len(found) == 1 else []


def pool_instance(ec2: Any) -> list[str]:
    """The private address of one running instance of the pool, or nothing when EC2 shows none."""
    reservations = hosts_fixture.pages(
        ec2.describe_instances,
        "Reservations",
        Filters=[
            {"Name": f"tag:{POOL_TAG}", "Values": [POOL]},
            {"Name": "instance-state-name", "Values": ["running"]},
        ],
    )
    for reservation in reservations:
        for instance in reservation.get("Instances", []):
            running = instance.get("State", {}).get("Name") == "running"
            if running and hosts_fixture.tag_of(instance, POOL_TAG) == POOL and instance.get("PrivateIpAddress"):
                return [instance["PrivateIpAddress"]]
    return []


def tasks(ecs: Any, ec2: Any, network: str) -> list[str]:
    """The private address of every running ECS task whose network interface is in a subnet of
    the VPC. Running is the task's last status: one that ECS was asked to stop, and that has not
    stopped yet, is listed under the other desired status."""
    subnets = {
        subnet.get("SubnetId")
        for subnet in hosts_fixture.pages(
            ec2.describe_subnets, "Subnets", Filters=[{"Name": "vpc-id", "Values": [network]}]
        )
    }
    addresses: set[str] = set()
    for cluster in pages(ecs.list_clusters, "clusterArns", "nextToken", "nextToken"):
        listed = [
            task
            for desired in ("RUNNING", "STOPPED")
            for task in pages(
                ecs.list_tasks, "taskArns", "nextToken", "nextToken", cluster=cluster, desiredStatus=desired
            )
        ]
        # ECS describes a hundred tasks at most in one call.
        for start in range(0, len(listed), 100):
            for task in ecs.describe_tasks(cluster=cluster, tasks=listed[start : start + 100]).get("tasks", []):
                if task.get("lastStatus") != "RUNNING":
                    continue
                for attachment in task.get("attachments", []):
                    details = {detail.get("name"): detail.get("value") for detail in attachment.get("details", [])}
                    if details.get("subnetId") in subnets and details.get("privateIPv4Address"):
                        addresses.add(details["privateIPv4Address"])
    return sorted(addresses)


# The message service.


class _Unredirected(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: the redirect's status raises as an `HTTPError`, its body unread."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def send_with_urllib(
    method: str, url: str, headers: Mapping[str, str], body: bytes, *, read_body: bool = False
) -> tuple[int, bytes | None]:
    """Sends one request and returns the status of the answer, and its body only when `read_body`
    is asked. The body of a channel that was granted holds a token, so it is read for host 3's
    data-channel registration alone, never for any other answer. A body that is cut short or whose
    read fails is no body: the status the service answered still stands, and no token comes of it.
    A redirect is not followed, since urllib reads the body of the one it follows: its status is the
    answer."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.build_opener(_Unredirected).open(request, timeout=REQUEST_TIMEOUT) as answer:
            if not read_body:
                return answer.status, None
            try:
                return answer.status, answer.read()
            except (http.client.HTTPException, OSError):
                return answer.status, None
    except urllib.error.HTTPError as refused:
        refused.close()
        return refused.code, None


def channel_request(
    channel: str, of: str, *, region: str, credentials: Credentials, client_id: str | None = None
) -> tuple[str, str, dict[str, str], bytes]:
    """The agent's request for a channel, signed with `credentials`: its method, its address, its
    headers and its body. `of` is an instance's ID for the control channel and a session's ID for
    the data channel. A data channel carries `client_id`, the same the opening then sends."""
    fields = {"MessageSchemaVersion": MESSAGE_SCHEMA_VERSION, "RequestId": str(uuid.uuid4())}
    if channel == DATA:
        fields[CLIENT_ID] = client_id or str(uuid.uuid4())
    url = ENDPOINT.format(region=region) + PATHS[channel] + urllib.parse.quote(of, safe="")
    body = json.dumps(fields).encode()
    request = AWSRequest(method="POST", url=url, data=body, headers={"Content-Type": "application/json"})
    SigV4Auth(credentials, SERVICE, region).add_auth(request)
    return "POST", url, dict(request.headers.items()), body


def granted(status: int) -> bool | None:
    """Whether the service answered with a channel: true for the status the agent takes as one,
    false for a refusal, None for an answer that is neither."""
    if status == CREATED:
        return True
    return False if 400 <= status < 500 and status != THROTTLED else None


def opened(status: int) -> bool | None:
    """Whether the service's answer to the opening opened the channel: true when it acknowledged the
    first message (`SWITCHING`, which `open_with_urllib` returns only for that), false for a refusal
    (a status from 400 to 499 but a throttled one, a close frame's code, or a `channel_closed`
    notice), None for an answer that is neither, which leaves the row out."""
    if status == SWITCHING:
        return True
    if status == CLOSED_NOTICE or CLOSE_LEAST <= status <= CLOSE_MOST or (400 <= status < 500 and status != THROTTLED):
        return False
    return None


def token_of(body: bytes | None) -> str | None:
    """The token a registration answered, from its body, or None when the body holds none. The
    service answers `CreateDataChannel` with XML (`aws/amazon-ssm-agent`, `CreateDataChannelOutput`),
    so the body is parsed as XML and `TokenValue` is read whatever its namespace. The parser
    resolves no external entity. It is returned to be held in memory only: nothing here writes,
    prints or logs it."""
    try:
        root = ElementTree.fromstring(body or b"")
    except ElementTree.ParseError:
        return None
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == TOKEN_VALUE and element.text and element.text.strip():
            return element.text.strip()
    return None


def opening_request(session: str, *, region: str, credentials: Credentials) -> tuple[str, dict[str, str]]:
    """The agent's WebSocket upgrade for the data channel it registered, signed with `credentials`:
    its address and its headers. The address is the data channel's on the service's regional
    endpoint, in the role the agent opens it (`aws/amazon-ssm-agent`)."""
    address = ENDPOINT.format(region=region) + PATHS[DATA] + urllib.parse.quote(session, safe="") + f"?role={OPEN_ROLE}"
    headers = {
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
        "Sec-WebSocket-Version": "13",
    }
    request = AWSRequest(method="GET", url=address, headers=headers)
    SigV4Auth(credentials, SERVICE, region).add_auth(request)
    return address, dict(request.headers.items())


def _masked(payload: bytes) -> bytes:
    """One masked WebSocket text frame that holds `payload`, as a client sends it (RFC 6455)."""
    mask = os.urandom(4)
    masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
    length = len(payload)
    if length < 126:
        header = bytes([0x81, 0x80 | length])
    elif length < 1 << 16:
        header = bytes([0x81, 0x80 | 126]) + length.to_bytes(2, "big")
    else:
        header = bytes([0x81, 0x80 | 127]) + length.to_bytes(8, "big")
    return header + mask + masked


def _header_of(tls: socket.socket) -> bytes | None:
    """The header of the answer to the upgrade, read a byte at a time so that no byte after it is
    read, or None when the answer ended or grew past `UPGRADE_HEADER_LIMIT` before it ended."""
    header = b""
    while not header.endswith(b"\r\n\r\n"):
        byte = tls.recv(1)
        if not byte or len(header) >= UPGRADE_HEADER_LIMIT:
            return None
        header += byte
    return header


def _upgrade_status(header: bytes | None, sent: Mapping[str, str]) -> int:
    """The status of the answer to the upgrade, 0 when it is none: a header cut short, or a 101
    that does not complete the handshake of RFC 6455 (section 4.1) for the key in `sent`. A status
    line or a field line out of the syntax of RFC 9112 (sections 4 and 5.1) makes the answer none:
    an HTTP version that is not a digit, a dot and a digit, a status that is not three digits, a
    line with no colon, whitespace before the colon, or a line that begins with whitespace."""
    if header is None:
        return 0
    status_line, *lines = header[: -len(b"\r\n\r\n")].decode("latin-1").split("\r\n")
    line_of_status = STATUS_LINE.fullmatch(status_line)
    # A line that begins with whitespace is no field of its own: between the status line and the
    # first field it must be rejected or ignored (RFC 9112, section 2.2), and elsewhere it is an
    # obsolete fold of the field above it (section 5.2). Neither is read as a field, and FIELD_LINE,
    # whose name is a token, matches neither: the answer is no handshake.
    field_lines = [FIELD_LINE.fullmatch(line) for line in lines]
    if line_of_status is None or any(match is None for match in field_lines):
        return 0
    status = int(line_of_status.group(3))
    if status != SWITCHING:
        return status
    if line_of_status.group(1, 2) != ("1", "1"):
        # The upgrade to a WebSocket is HTTP/1.1's (RFC 6455, section 4.1): a 101 in any other
        # version completes no handshake.
        return 0
    pairs = [(match.group(1).lower(), match.group(2)) for match in field_lines if match is not None]
    names = [name for name, _ in pairs]
    fields = dict(pairs)
    # Every `Connection` line, combined as one list (RFC 9110, section 5.3).
    connection = ",".join(value for name, value in pairs if name == "connection")
    key = next((value for name, value in sent.items() if name.lower() == "sec-websocket-key"), None)
    if key is None:
        return 0
    accept = base64.b64encode(hashlib.sha1((key + WEBSOCKET_GUID).encode()).digest()).decode()
    complete = (
        # A handshake header the server must send at most once: a duplicate (conflicting or not)
        # fails the handshake, and the channel is not opened (RFC 6455, section 11.3.3).
        all(names.count(name) <= 1 for name in HANDSHAKE_HEADERS)
        and fields.get("upgrade", "").lower() == "websocket"
        # Each element of the list is a token with optional whitespace, spaces and tabs only, around
        # it (RFC 9110, sections 5.6.1 and 5.6.3): any other byte, a no-break space among them, is
        # no part of the Upgrade token.
        and "upgrade" in (token.strip(" \t").lower() for token in connection.split(",") if token.isascii())
        and fields.get("sec-websocket-accept") == accept
        # The client offered no subprotocol and no extension, so a selected one is unsolicited: the
        # handshake fails and the channel is not opened (RFC 6455, section 4.1).
        and "sec-websocket-protocol" not in fields
        and "sec-websocket-extensions" not in fields
    )
    return status if complete else 0


def _close_code(payload: bytes) -> int:
    """The code of a close frame's payload, `CLOSE_NO_CODE` for an empty one, 0 for a payload that
    no close frame may carry: one byte, a code no endpoint may send, or a reason that is not UTF-8
    (RFC 6455, sections 5.5.1 and 7.4)."""
    if not payload:
        return CLOSE_NO_CODE
    if len(payload) < 2:
        return 0
    code = int.from_bytes(payload[:2], "big")
    if not any(least <= code <= most for least, most in CLOSE_CODES):
        return 0
    try:
        payload[2:].decode("utf-8")
    except UnicodeDecodeError:
        return 0
    return code


def _opening_answer(tls: socket.socket) -> int:
    """The service's answer to the first message on the opened transport: `SWITCHING` when it
    acknowledged it with a whole text or binary frame that carries a payload, `CLOSED_NOTICE` when
    that frame is instead an `AgentMessage` of type `channel_closed` (the service terminating the
    session, not acknowledging the opening), the code of a whole close frame when it refused the
    message with one, 0 for anything else, which leaves the row out: no frame, a frame cut short of
    its declared payload, a frame whose final bit is unset (a fragment, never a whole message, and a
    protocol error on a control frame), a masked frame or one with a reserved bit set (no extension
    was negotiated), a payload length not in its minimal encoding, a control frame longer than 125
    bytes, a text frame whose payload is not UTF-8, or a close frame that no endpoint may send (RFC
    6455, sections 5.1, 5.2, 5.4, 5.5 and 8.1). A text or binary frame with an empty payload carries
    no message, so it acknowledges nothing: it is passed over and the frame after it is read, up to
    `OPENING_EMPTY_FRAMES` of them, past which the answer is none. The payload is read only to know
    that the frame is whole and well formed, and to tell a closure notice from an acknowledgement; it
    is never written, printed or logged."""
    for _ in range(OPENING_EMPTY_FRAMES + 1):
        answer = _frame_answer(tls)
        if answer is not None:
            return answer
    return 0


def _frame_answer(tls: socket.socket) -> int | None:
    """What the next frame answers, as `_opening_answer` reads it, or None for a whole, well-formed
    text or binary frame whose payload is empty, which answers nothing."""
    head = _recv_exactly(tls, 2)
    if head is None or not head[0] & 0x80 or head[0] & 0x70 or head[1] & 0x80:
        return 0
    opcode, length = head[0] & 0x0F, head[1] & 0x7F
    if opcode not in (OPCODE_TEXT, OPCODE_BINARY, OPCODE_CLOSE) or (opcode == OPCODE_CLOSE and length > 125):
        return 0
    if length in (126, 127):
        extended = _recv_exactly(tls, 2 if length == 126 else 8)
        if extended is None or (length == 127 and extended[0] & 0x80):
            return 0
        least = 126 if length == 126 else 1 << 16
        length = int.from_bytes(extended, "big")
        if length < least:
            return 0
    if length > OPENING_FRAME_LIMIT:
        return 0
    payload = _recv_exactly(tls, length)
    if payload is None:
        return 0
    if opcode == OPCODE_CLOSE:
        return _close_code(payload)
    if opcode == OPCODE_TEXT:
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError:
            return 0
    if not payload:
        return None
    if _is_channel_closed(payload):
        return CLOSED_NOTICE
    return SWITCHING


def _is_channel_closed(payload: bytes) -> bool:
    """Whether a data frame's payload is an `AgentMessage` of type `channel_closed`: the message type
    is the 32 bytes after the header's own length, space-padded (`aws/amazon-ssm-agent`,
    `agent/session/contracts/agentmessage.go`). The type is read only to tell a closure notice from
    an acknowledgement; nothing of the message is kept."""
    if len(payload) < AGENT_MESSAGE_TYPE.stop:
        return False
    return payload[AGENT_MESSAGE_TYPE].rstrip(b"\x00 ") == CHANNEL_CLOSED.encode()


def _recv_exactly(tls: socket.socket, count: int) -> bytes | None:
    """The next `count` bytes, or None when the peer closed the transport before that many came."""
    data = b""
    while len(data) < count:
        chunk = tls.recv(count - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def open_with_urllib(
    address: str, headers: Mapping[str, str], token: str, *, client_id: str, instance_id: str
) -> int:
    """Opens the agent's end of the data channel over a WebSocket, as the agent opens it. The
    upgrade establishes the transport; it does not open the channel. When it completed the
    handshake, the agent's complete `OpenDataChannel` input is sent as the first message, with the
    token, the `ClientId` the registration carried and the agent's `ClientInstanceId`
    (`aws/amazon-ssm-agent`, `DataChannel.Open`). The row is read from the service's answer to that
    message, which `_opening_answer` returns: `SWITCHING` when it acknowledged it, a close code when
    it refused it. Returns that answer, or the upgrade's status when the upgrade did not complete a
    handshake. The token is held in this call's memory only and is never written, printed or
    logged."""
    split = urllib.parse.urlsplit(address)
    host, port = split.hostname or "", split.port or 443
    request = f"GET {split.path}?{split.query} HTTP/1.1\r\nHost: {host}\r\n"
    request += "".join(f"{name}: {value}\r\n" for name, value in headers.items()) + "\r\n"
    raw = socket.create_connection((host, port), timeout=REQUEST_TIMEOUT)
    try:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
            tls.sendall(request.encode())
            status = _upgrade_status(_header_of(tls), headers)
            if status != SWITCHING:
                return status
            message = {
                "MessageSchemaVersion": MESSAGE_SCHEMA_VERSION,
                "RequestId": str(uuid.uuid4()),
                TOKEN_VALUE: token,
                CLIENT_INSTANCE_ID: instance_id,
                CLIENT_ID: client_id,
            }
            tls.sendall(_masked(json.dumps(message).encode()))
            return _opening_answer(tls)
    finally:
        raw.close()


@contextmanager
def unsignalled() -> Generator[None]:
    """No signal `hosts_fixture` takes is taken inside the block: one that arrives there is taken
    when the block ends, and interrupts the run then."""
    held = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)


def attempt(name: str, step: Callable[[], object]) -> None:
    """Take a step. One that cannot be taken is printed as not tried, with the class name of what
    it raised, and stops nothing after it."""
    try:
        step()
    except NotTried:
        say(f"{name}: {NOT_TRIED}")
    except CALL_ERRORS as error:
        say(f"{name}: {NOT_TRIED} ({type(error).__name__})")


@dataclass
class Run:
    """One run: the hosts it launched, and what it measured so far."""

    script: Any
    session: Any
    send: Callable[..., tuple[int, bytes | None]]
    open_end: Callable[..., int]
    clock: Callable[[], float]
    sleep: Callable[[float], object]
    measured: Measured = field(default_factory=Measured)
    hosts: list[hosts_fixture.Host] = field(default_factory=list)
    # Each host's SSH public host key, as its enrolment read it.
    keys: list[str] = field(default_factory=list)
    # The sessions the script started that no call ended.
    sessions_left: int = 0

    def take(self) -> None:
        """Launch and enrol the three hosts, then the probes, the channels and the drained seat."""
        try:
            self.hosts = [self.script.launch(SIZE, seat) for seat in SEATS]
            for host in self.hosts:
                self.script.wait_running(host)
            self.keys = [self._enrolled(host) for host in self.hosts]
        except (LaunchEnded, NotTried):
            say(NO_HOSTS)
            return
        attempt("probes", self.probes)
        attempt("channels", self.channels)
        attempt("drained seat", self.drained_seat)

    def _enrolled(self, host: hosts_fixture.Host) -> str:
        """The host's SSH public host key, once it is enrolled, as `hosts_fixture` run alone enrols
        one: a host that has just started may not be one Run Command can reach yet."""
        running = self.clock()
        enrolment = self.script.enrol(host, hosts_fixture.ENROL_WAIT)
        while enrolment.cause is EnrolCause.SEND_REFUSED and self.clock() - running < hosts_fixture.REGISTER_TIMEOUT:
            self.sleep(hosts_fixture.ENROL_EVERY)
            enrolment = self.script.enrol(host, hosts_fixture.ENROL_WAIT)
        if not enrolment.ok:
            raise NotTried
        return enrolment.host_key

    def _run(self, host: int, command: str) -> hosts_fixture.Connection:
        """One command on a host, by its place among the three."""
        return self.script.ssh(self.hosts[host], self.keys[host], command)

    # The probes.

    def probes(self) -> None:
        ec2 = self.script.clients.ec2
        addresses, network = placed(ec2, self.hosts)
        listening = {host: word_of(self._run(host, LISTENER_COMMAND)) == LISTENING for host in (1, 2)}
        say(f"listeners: {sum(listening.values())} of {len(listening)} started")
        # What one target lacks, an address EC2 does not show, leaves the other targets as they
        # are. A listener that did not start hides nothing: its port is probed like the others,
        # and a host that answers there was reached.
        for target, source, to in ((SAME_SEAT, 0, 1), (OTHER_SEAT, 0, 2), (FROM_OTHER_SEAT, 2, 1)):
            unheard = () if listening[to] else (LISTENER_PORT,)
            self._try(target, source, [address for address in (addresses[to],) if address], unheard)

        def seats_network() -> str:
            # The load balancer and the tasks are those of the seats' VPC: not tried when EC2 showed none.
            if network is None:
                raise NotTried
            return network

        attempt(
            INTERNAL_LOAD_BALANCER,
            lambda: self._try(
                INTERNAL_LOAD_BALANCER, 0, internal_load_balancer(self.session.client("elbv2"), seats_network())
            ),
        )
        attempt(POOL_INSTANCE, lambda: self._try(POOL_INSTANCE, 0, pool_instance(ec2)))
        attempt(TASK, lambda: self._try(TASK, 0, tasks(self.session.client("ecs"), ec2, seats_network())))

    def _try(self, target: str, source: int, addresses: Sequence[str], unheard: Sequence[int] = ()) -> None:
        """Probe a target from a host on each of its ports: every address AWS showed of it. A port
        is reached when any address was, and not reached when every probe timed out. On an
        `unheard` port, the listener's where none started, a probe that timed out shows nothing of
        a service that listens, and gives no row."""
        if not addresses:
            say(f"{target}: {NOT_SHOWN}")
            return
        for port in PORTS[target]:
            words = []
            for address in addresses:
                word = word_of(self._run(source, probe_command(address, port)))
                words.append(word if word in (*REACHED, TIMED_OUT) else None)
                say(f"{target} {port}: {words[-1] or NOT_TRIED}")
            if any(word in REACHED for word in words):
                self.measured.reached[target, port] = True
            elif all(word == TIMED_OUT for word in words):
                if port in unheard:
                    say(f"{target} {port}: {NO_LISTENER}")
                else:
                    self.measured.reached[target, port] = False

    # The channels.

    def channels(self) -> None:
        credentials = credentials_of(printed(self._run(0, CREDENTIALS_COMMAND)))
        ssm = self.script.clients.ssm
        sessions: list[str] = []
        try:
            for channel in (CONTROL, DATA):
                attempt(f"channel {channel}", lambda channel=channel: self._ask(channel, credentials, ssm, sessions))
        finally:
            # A signal that arrives while the sessions are ended waits until each one is.
            with unsignalled():
                left = self.sessions_left = sum(not self._ended(ssm, session) for session in sessions)
                say(f"sessions: {len(sessions) - left} ended" + (f", {left} not ended" if left else ""))

    def _ended(self, ssm: Any, session: str) -> bool:
        """End a session the script started: a call that failed is made again, `END_TRIES` times
        at most, since an error that passes must not leave the session open."""
        for tried in range(END_TRIES):
            if tried:
                self.sleep(END_EVERY)
            try:
                ssm.terminate_session(SessionId=session)
            except CALL_ERRORS:
                continue
            return True
        return False

    def _ask(self, channel: str, credentials: Credentials, ssm: Any, sessions: list[str]) -> None:
        """Ask for a channel of host 1, and then of host 3 only if host 1's was granted. For the
        data channel of host 3, read the registration's body for its token and, when it was granted,
        try the opening of its agent's end."""
        for host, label in ((self.hosts[0], OWN), (self.hosts[2], OTHER)):
            of = host.instance
            # A data channel carries a ClientId; the opening sends the same one back to the service.
            client_id = str(uuid.uuid4()) if channel == DATA else None
            if channel == DATA:
                # Only the session's ID is taken of the answer: its address and its token are not
                # read. No signal is taken between the session's start and its record.
                with unsignalled():
                    of = ssm.start_session(
                        Target=host.instance,
                        DocumentName=hosts_fixture.SSH_DOCUMENT,
                        Parameters={name: list(values) for name, values in hosts_fixture.SSH_PARAMETERS.items()},
                    )["SessionId"]
                    sessions.append(of)
            request = channel_request(
                channel, of, region=self.session.region_name, credentials=credentials, client_id=client_id
            )
            # The body is read for host 3's data-channel registration alone, for its token.
            registration = channel == DATA and label == OTHER
            status, body = self.send(*request, read_body=registration)
            answer = granted(status)
            say(f"channel {channel} {label}: {NO_ANSWER if answer is None else GRANTED if answer else NOT_GRANTED}")
            if answer is not None:
                self.measured.granted[channel, label] = answer
            if registration and answer:
                self._open(of, token_of(body), credentials, client_id, host.instance)
            if not answer:
                return

    def _open(
        self, session: str, token: str | None, credentials: Credentials, client_id: str | None, instance: str
    ) -> None:
        """Try the opening of the agent's end of host 3's session with the registration's token, the
        same ClientId the registration carried and host 3's instance as the ClientInstanceId. The
        row is read from the service's answer to the agent's first message, and decides no verdict;
        the token stays in memory and is neither recorded nor printed."""
        if token is None:
            say(f"opens_agent_end_of_other_session: {NOT_TRIED}")
            return
        address, headers = opening_request(session, region=self.session.region_name, credentials=credentials)
        answer = opened(self.open_end(address, headers, token, client_id=client_id, instance_id=instance))
        say(f"opens_agent_end_of_other_session: {NO_ANSWER if answer is None else GRANTED if answer else NOT_GRANTED}")
        if answer is not None:
            self.measured.opens_agent_end_of_other_session = answer

    # The drained seat.

    def _interfaces(self) -> int | None:
        """One read of the network interfaces in seat 2's group: how many every page holds
        together, or None for a read that failed or did not return every page. A page is an answer
        that holds the list, and the read is whole at the one that gives no token for a next: an
        answer with no list, or with a token it gave before, is neither."""
        count, token, asked = 0, None, set()
        try:
            while True:
                answer = self.script.clients.ec2.describe_network_interfaces(
                    Filters=[{"Name": "group-id", "Values": [self.script.fixture.seats[SEATS[2]]]}],
                    **({"NextToken": token} if token else {}),
                )
                held = answer.get("NetworkInterfaces")
                if not isinstance(held, list):
                    return None
                count += len(held)
                token = answer.get("NextToken")
                if not token:
                    return count
                if token in asked:
                    return None
                asked.add(token)
        except CALL_ERRORS:
            return None

    def drained_seat(self) -> None:
        ended = self.clock()
        if not self.script.terminate(self.hosts[2].instance):
            raise NotTried
        while True:
            count, read = self._interfaces(), self.clock()
            if count == 0:
                break
            if read - ended >= DRAIN_TIMEOUT:
                raise NotTried
            self.sleep(READ_EVERY)
        self.measured.seconds_until_no_interface = round(read - ended, 1)
        say(f"drained seat: no interface after {read - ended:.1f} s")

        due = read + SECOND_READ_AFTER
        while (now := self.clock()) < due:
            self.sleep(due - now)
        while True:
            count = self._interfaces()
            if count is not None:
                break
            if self.clock() - due >= SECOND_READ_TIMEOUT:
                raise NotTried
            self.sleep(READ_EVERY)
        self.measured.interfaces_at_the_second_read = count
        say(f"second read: {count} interfaces")


class Parser(argparse.ArgumentParser):
    """The command's arguments, of which there are none but `--help`. What it is given and does
    not take may be anything: the refusal is a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{NO_ARGUMENT}\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    checkout: Path = hosts_record.REPO,
    session: Any = None,
    send: Callable[..., tuple[int, bytes | None]] = send_with_urllib,
    open_end: Callable[..., int] = open_with_urllib,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Take the run and record it: 0 when it passed and every host and session was ended, 1 when
    it failed, is pending or left a host or a session, 2 when the script did not start or the
    record refused the run, and 128 plus the signal's number for a run that was interrupted."""
    Parser(
        prog=NAME,
        description=(
            "Spike S16: launch three small hosts with your own AWS credentials, two in seat 1 and"
            " one in seat 2, try what a host reaches, whose channel its role's credentials open"
            " and what a drained seat holds, end the hosts, and record the run. Book the mock pool"
            " first: rhi_admin session start 1 --pool mock --for 90m."
        ),
    ).parse_args(sys.argv[1:] if argv is None else argv)
    try:
        hosts_record.require_committed(checkout)
    except hosts_record.Refused as refusal:
        say(f"not started: {refusal}")
        return 2

    say(f"{ID}, run {RUN}")
    measured = Measured()
    try:
        session = hosts_fixture.default_session() if session is None else session
    except CALL_ERRORS as error:
        say(f"not started: {hosts_fixture.Refusal.NO_CREDENTIALS.value} ({type(error).__name__})")
        return 2
    script = hosts_fixture.Script(ID, session=session, clock=clock, sleep=sleep)
    run = Run(script, session, send, open_end, clock, sleep, measured)
    try:
        with script:
            run.take()
    except hosts_fixture.Refused:
        # The module said why: nothing was launched, and nothing is recorded.
        return 2
    except Interrupted as interrupted:
        say(hosts_fixture.INTERRUPTED)
        return 128 + interrupted.signal
    except CALL_ERRORS as error:
        say(f"stopped: {type(error).__name__}")

    verdict, reason = verdict_of(measured)
    say(f"verdict: {verdict}" + (f" ({reason})" if reason else ""))
    try:
        hosts_record.record_run(SPIKE, RUN, verdict, measured.rows(), reason=reason, checkout=checkout)
    except hosts_record.Refused as refusal:
        say(f"not recorded: {refusal}")
        return 2
    except CALL_ERRORS as error:
        # The words of an error of the file system name a path: only its class is printed.
        say(f"not recorded: {NOT_WRITTEN} ({type(error).__name__})")
        return 2
    say(f"recorded in {RECORD.as_posix()}")
    # A session left open is not a measurement: the record keeps its verdict, and the exit says it.
    return 0 if verdict == "pass" and not script.left and not run.sessions_left else 1


if __name__ == "__main__":
    sys.exit(main())
