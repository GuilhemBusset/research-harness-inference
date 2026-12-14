"""What `ssh` runs as its proxy command for a host (agent hosts, sections 6.1, steps 2 and 4, and 6.2).

`run(name)` takes these steps, in this order, and ends at the first that fails:

1. The plugin check (`rhi_cli.plugin.check`) and the student's key pair (`rhi_cli.ssh_files.key_pair`):
   a refusal of either ends the proxy before anything is sent.
2. `POST /hosts/<name>/connect` to the stored endpoint, with the stored key as `Authorization:
   Bearer` and the body `{"public_key": ...}` of the pair's public half, as the other host commands
   send theirs (`rhi_cli.host`).
3. The answer is checked: the host's name, as asked, and its launch ID, its end `ends_at`, a time
   the client can print, an ed25519 `ssh_host_key`, a `session` of exactly three non-empty strings,
   `SessionId`, `StreamUrl` with the scheme `wss`, and `TokenValue`, and a `region`. An error answer prints its cause's sentence;
   anything else is `UNREADABLE`, which says nothing of what came.
4. The host's key is written into the known-hosts file under the alias `rhi-<name>` with the launch
   ID (`ssh_files.write_host_entry`), before a byte is relayed, so before `ssh` reads the host's
   key. The line of the time left is printed then: the host's end and the minutes left (section 5.6).
5. The plugin is started as `session-manager-plugin AWS_SSM_START_SESSION_RESPONSE <region>
   StartSession` on the proxy's own input. The session, `{"SessionId", "StreamUrl", "TokenValue"}`
   as JSON, is the value of the variable `AWS_SSM_START_SESSION_RESPONSE` in the plugin's
   environment alone, which is the proxy's without any variable whose name begins with `AWS_`, and
   with `SSM_PLUGIN_SKIP_CLIENT_CONFIGURE` set to `true`: a student's own AWS credentials never
   reach the plugin (section 6.2).
6. What the plugin writes is relayed to the proxy's output from the first line that begins with
   `SSH-` on (`relayed`); the lines before it, one of which names the session, are dropped, and the
   plugin's error stream goes nowhere. A signal the proxy is sent goes on to the plugin, and the
   proxy ends with the plugin's status (`relay`). A plugin that ends before SSH's first line is
   `ENDED_EARLY`; one that ends with an error after it, unasked, is `PLUGIN_FAILED`.

A route answer of 500 or more that names none of the route's causes, as the load balancer answers for
a function that failed, makes a new hand-off: steps 2 to 6 again, a new call of the route, a new key
push and session, a new plugin. No plugin has been started then, so no byte of `ssh`'s input has
been read. There are at most `HAND_OFFS` in all, each new one `host.POLL_SECONDS` after the failed
one on the `sleep` that `run` takes, as `rhi_cli.host` takes its own, with `AGAIN` printed before
it; after the last, its failure's sentence is printed. No other failure makes a new hand-off.

What is never written: the session's ID, address and token, the keys and the student's key, on the
output, the error stream, in a file but the known-hosts entry, or in an exception's text. Every line
on the error stream is one of the fixed sentences below or of the plugin check and the SSH files,
a cause's sentence (`CAUSES`), or the line of the time left (section 10). The client imports nothing
of `services/`: the route and the causes are its copy, which a test holds to the hosts API.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, TextIO

from rhi_cli import host, login, plugin, ssh_files, store

# The route, as the hosts API's table writes it; `<name>` is a host's name.
CONNECT_ROUTE = ("POST", "/hosts/<name>/connect")

# The plugin's command line names the variable whose value is the session (S13, `hand`).
SESSION_VARIABLE = "AWS_SSM_START_SESSION_RESPONSE"
START_SESSION = "StartSession"
SESSION_MEMBERS = ("SessionId", "StreamUrl", "TokenValue")
STREAM_SCHEME = "wss"
# The switch that keeps the plugin from looking for credentials of its own.
SWITCH = "SSM_PLUGIN_SKIP_CLIENT_CONFIGURE"

SSH_START = b"SSH-"
RELAY_BYTES = 1 << 16
# The signals passed on to the plugin: `ssh` sends its proxy command one when it ends.
SIGNALS = tuple(getattr(signal, each) for each in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, each))

PREFIX = "rhi host proxy: "

# The fixed sentences of the proxy.
NOT_A_NAME = "That is not a host's name: no connection was asked for."
NOT_SIGNED_IN = "No key is stored, or the CLI's configuration cannot be read: run rhi login."
NO_ANSWER = "The hosts API did not answer: check your connection, then try again."
UNREADABLE = "The hosts API gave an answer the CLI cannot read: no connection was made."
NOT_STARTED = "The Session Manager plugin could not be started."
ENDED_EARLY = "The Session Manager plugin ended before the host's SSH server answered: try again in a moment."
PLUGIN_FAILED = "The Session Manager plugin ended the connection with an error: try again in a moment."
FAILED = "The connection failed: try again in a moment."
AGAIN = "The host did not answer yet: trying again in a moment."

# The hand-offs a connection makes at most, when the route fails with no cause.
HAND_OFFS = 4

# The causes the route answers, with their sentences, as the hosts API writes them
# (`rhi_common.host_causes`). Only these are printed: `<cause>: <sentence>` from this copy, never
# from the answer, so no text of an answer reaches the error stream.
CAUSES: dict[str, str] = {
    "invalid_key": "The API key is missing or is not valid, or this key does not open this route.",
    "not_found": "There is no such route, or you have no host of that name.",
    "request_refused": "The request was refused: its body, a name, a size, a length or a launch ID is malformed.",
    "lifetime_limit": (
        "The end asked for is past the longest a host may last, or the length is under the shortest allowed."
    ),
    "name_taken": "You already have a host of that name, from another launch: choose another name.",
    "not_ready": "The host is not ready yet, or is ending: retry in a moment.",
    "host_limit": "You are at your maximum of hosts of that size: remove one before launching another.",
    "class_limit": "The class is at its cap of hosts, or no seat is free.",
    "hosts_closed": "Launches of hosts are closed.",
    "capacity_unavailable": (
        "AWS has no machine of that size in any zone, or the account's quota is reached: retry later."
    ),
    "busy": "The platform could not complete the request now: the same command can be repeated in a moment.",
}

# The sentences of the plugin check and of the SSH files that the proxy prints as they are.
_THEIRS = frozenset(
    {
        plugin.MISSING,
        plugin.UNREAD,
        plugin.BELOW,
        plugin.LOGGING_FIXED,
        plugin.LOGGING_BESIDE,
        plugin.LOGGING_TARGET,
        plugin.LOGGING_INSTALLER,
        ssh_files.NO_PUBLIC_HALF,
        ssh_files.NO_PRIVATE_HALF,
        ssh_files.NOT_ED25519,
        ssh_files.NO_KEYGEN,
        ssh_files.KEYGEN_FAILED,
        ssh_files.UNREADABLE,
        ssh_files.NOT_A_HOST_KEY,
        ssh_files.NOT_A_HOST,
        ssh_files.CHANGED_KEY,
        ssh_files.HELD_OPEN,
    }
)

_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_LAUNCH_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)
_REGION = re.compile(r"[a-z]{2,}(?:-[a-z0-9]+)+", re.ASCII)


class Refused(Exception):
    """A step that failed; its one argument is the sentence printed, a fixed one."""

    @property
    def sentence(self) -> str:
        return str(self.args[0])


class _NoCause(Refused):
    """A route answer of 500 or more that names none of the route's causes: a new hand-off may follow."""


@dataclass(frozen=True)
class Connection:
    """What a readable answer of the route gives; the session is kept out of every representation."""

    launch_id: str
    ends_at: int
    host_key: str
    region: str
    session: dict[str, str] = field(repr=False)


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _cause_sentence(body: Any) -> str:
    """`<cause>: <sentence>` for a whole error of a cause the route answers; `UNREADABLE` otherwise."""
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(code, str) or code not in CAUSES or _string(message) is None:
        return UNREADABLE
    return f"{code}: {CAUSES[code]}"


def _printable(epoch: int) -> bool:
    """Whether `epoch` is a time the client can print, as `host._when` prints it."""
    try:
        datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC).astimezone()
    except (OverflowError, OSError, ValueError):
        return False
    return True


def _is_stream(address: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(address)
    except ValueError:
        return False
    return parts.scheme == STREAM_SCHEME and bool(parts.netloc)


def connection(name: str, status: int, body: Any) -> Connection:
    """The connection an answer gives; `Refused` with a cause's sentence or `UNREADABLE` otherwise,
    `_NoCause` for a status of 500 or more whose body names no cause."""
    if status != 200:
        sentence = _cause_sentence(body)
        raise (_NoCause if status >= 500 and sentence == UNREADABLE else Refused)(sentence)
    if not isinstance(body, dict) or body.get("name") != name:
        raise Refused(UNREADABLE)
    launch_id, host_key, region = (_string(body.get(each)) for each in ("launch_id", "ssh_host_key", "region"))
    ends_at, given = body.get("ends_at"), body.get("session")
    if launch_id is None or _LAUNCH_ID.fullmatch(launch_id) is None:
        raise Refused(UNREADABLE)
    if not isinstance(ends_at, int) or isinstance(ends_at, bool) or not _printable(ends_at):
        raise Refused(UNREADABLE)
    if host_key is None or not ssh_files.is_host_key(host_key):
        raise Refused(UNREADABLE)
    if region is None or _REGION.fullmatch(region) is None:
        raise Refused(UNREADABLE)
    if not isinstance(given, dict) or set(given) != set(SESSION_MEMBERS):
        raise Refused(UNREADABLE)
    session: dict[str, str] = {}
    for member in SESSION_MEMBERS:
        value = _string(given[member])
        if value is None:
            raise Refused(UNREADABLE)
        session[member] = value
    if not _is_stream(session["StreamUrl"]):
        raise Refused(UNREADABLE)
    return Connection(launch_id, ends_at, host_key, region, session)


def plugin_environment(own: Mapping[str, str], session: Mapping[str, str]) -> dict[str, str]:
    """The plugin's environment: `own` without any variable whose name begins with `AWS_`, the
    switch set to `true`, and the session as JSON in `SESSION_VARIABLE`."""
    return plugin.without_aws(own) | {
        SWITCH: "true",
        SESSION_VARIABLE: json.dumps(dict(session), separators=(",", ":")),
    }


def plugin_command(found: Path, region: str) -> list[str]:
    """The plugin's command line: the variable's name, the region and `StartSession`, no session."""
    return [str(found), SESSION_VARIABLE, region, START_SESSION]


def relayed(read: Callable[[int], bytes]) -> Iterator[bytes]:
    """What the plugin writes, as `read` gives it, from SSH's first line on: the first line that
    begins with `SSH_START`, and every byte after it. The lines before it are dropped; so is
    everything, when no such line comes (S13, `relayed`)."""
    held, inside = b"", False  # `inside`: in a line that is not SSH's, whose end has not come
    while more := read(RELAY_BYTES):
        held += more
        while held:
            if inside:
                _, ended, held = held.partition(b"\n")
                inside = not ended
            elif held.startswith(SSH_START):
                yield held
                while more := read(RELAY_BYTES):
                    yield more
                return
            elif SSH_START.startswith(held):
                break  # too few bytes to tell
            else:
                inside = True


def relay(started: subprocess.Popen[bytes], output: BinaryIO, err: TextIO) -> int:
    """Give `output` what the plugin writes from SSH's first line on, until its output ends, and
    return its status, 128 and the signal's number for a plugin a signal ended. A signal the proxy
    takes meanwhile goes on to the plugin. A plugin that ends before SSH's first line is
    `ENDED_EARLY`; one that ends with an error after it, when no signal and no closed output asked
    it to end, is `PLUGIN_FAILED`. The plugin's own status is returned in every case."""
    asked = False  # a signal passed on, or `ssh` reading no more, ended the plugin

    def pass_on(number: int, _frame: object) -> None:
        nonlocal asked
        asked = True
        with contextlib.suppress(OSError):
            started.send_signal(number)

    before: dict[int, Any] = {}
    relayed_any = False
    try:
        with contextlib.suppress(ValueError):  # only the main thread takes signals
            for number in SIGNALS:
                before[number] = signal.signal(number, pass_on)
        try:
            for part in relayed(started.stdout.read if started.stdout is not None else lambda _: b""):
                relayed_any = True
                left = memoryview(part)
                while left:
                    left = left[output.write(left) or 0 :]
                output.flush()
        except OSError:  # `ssh` reads no more: the plugin is ended
            asked = True
            with contextlib.suppress(OSError):
                started.terminate()
        if started.stdout is not None:
            started.stdout.close()
        status = started.wait()
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    status = status if status >= 0 else 128 - status
    if not relayed_any:
        _say(err, ENDED_EARLY)
    elif status != 0 and not asked:
        _say(err, PLUGIN_FAILED)
    return status


def _say(err: TextIO, line: str) -> None:
    print(PREFIX + line, file=err, flush=True)


def time_left(name: str, ends_at: int, now: float) -> str:
    """The line of the time left: the host's end in the machine's time zone and the whole minutes left."""
    minutes = max(0, int((ends_at - now) // 60))
    return f"{name} ends at {host._when(ends_at)}: {minutes} minute{'' if minutes == 1 else 's'} left."


@dataclass(frozen=True)
class _Proxy:
    name: str
    transport: login.Transport
    clock: Callable[[], float]
    wall: Callable[[], float]
    environ: Mapping[str, str]
    platform: str
    plugin_logging: Path
    stdin: int
    output: BinaryIO
    err: TextIO
    sleep: Callable[[float], object]

    def run(self) -> int:
        # 1. The plugin check and the key pair.
        try:
            found = plugin.check(self.platform, self.environ, self.plugin_logging)
            pair = ssh_files.key_pair(self.platform)
        except (plugin.PluginRefused, ssh_files.SshFilesError) as error:
            raise Refused(str(error) if str(error) in _THEIRS else FAILED) from None
        # 2. The request.
        if _NAME.fullmatch(self.name) is None:
            raise Refused(NOT_A_NAME)
        try:
            address, key = login.signed_in()
        except (login.LoginError, store.StoreError):
            raise Refused(NOT_SIGNED_IN) from None
        api = host._Api(address, key, self.transport, self.clock)
        made = 1
        while True:
            try:
                return self._hand_off(api, found, pair.public)
            except _NoCause:
                if made == HAND_OFFS:
                    raise
            _say(self.err, AGAIN)
            self.sleep(host.POLL_SECONDS)
            made += 1

    def _hand_off(self, api: host._Api, found: Path, public: str) -> int:
        """Steps 2 to 6: one call of the route, its answer, the host's key, the plugin and the relay."""
        try:
            status, body = api.call(
                CONNECT_ROUTE, self.clock() + login.TIMEOUT_SECONDS, self.name, {"public_key": public}
            )
        except Exception:  # noqa: BLE001 - a transport's error may carry anything: one fixed sentence
            raise Refused(NO_ANSWER) from None
        # 3. The answer.
        connected = connection(self.name, status, body)
        # 4. The host's key, before a byte is relayed; then the time left.
        try:
            ssh_files.write_host_entry(self.name, connected.launch_id, connected.host_key, self.platform)
        except ssh_files.SshFilesError as error:
            raise Refused(str(error) if str(error) in _THEIRS else FAILED) from None
        _say(self.err, time_left(self.name, connected.ends_at, self.wall()))
        # 5. The plugin, with the session in its environment alone.
        try:
            started = subprocess.Popen(
                plugin_command(found, connected.region),
                env=plugin_environment(self.environ, connected.session),
                stdin=self.stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Refused(NOT_STARTED) from None
        # 6. The relay.
        return relay(started, self.output, self.err)


def run(
    name: str,
    *,
    transport: login.Transport = login.http_transport,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    environ: Mapping[str, str] = os.environ,
    platform: str = sys.platform,
    plugin_logging: Path = plugin.PLUGIN_LOGGING,
    stdin: int = 0,
    output: BinaryIO | None = None,
    err: TextIO | None = None,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Connect `ssh` to the host `name` through the plugin; the proxy's exit status, the plugin's
    once it started, 1 when a step failed. Nothing is raised: each failure is one fixed sentence."""
    err = err or sys.stderr
    try:
        with contextlib.ExitStack() as stack:
            if output is None:  # the proxy's output as bytes, for `ssh` alone
                output = stack.enter_context(open(1, "wb", buffering=0, closefd=False))
            proxy = _Proxy(name, transport, clock, wall, environ, platform, plugin_logging, stdin, output, err, sleep)
            return proxy.run()
    except Refused as refused:
        _say(err, refused.sentence)
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001 - its text may carry anything: one fixed sentence instead
        _say(err, FAILED)
    return 1
