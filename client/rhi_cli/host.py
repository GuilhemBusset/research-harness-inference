"""`rhi host up`: launch a host, or several, and wait until each is ready (agent hosts, sections 5.1 to 5.6).

`rhi host up [--size small] [--name <name>] [--for 1h] [--count <n>]` asks the hosts API, at the
stored endpoint and with the stored key as `Authorization: Bearer`, for each host in turn:

1. It makes the host's launch ID, 32 lower-case hexadecimal characters from the operating
   system's random source, and sends `POST /hosts` with it, the size, the name when there is one,
   and the length of `--for` in whole minutes when it is given. Hours and minutes are read here
   (`90m`, `2h`, `1h30m`); the bounds, the size's name and the host's name are the API's to refuse.
2. After `busy`, an answer it cannot read (neither a whole host nor a whole error, its cause and
   sentence), or a call that does not answer, it sends the same request again, with the same
   launch ID, 10 seconds after that answer (`busy`'s `Retry-After`), so a launch the API has
   recorded is repeated, not doubled (section 5.4). Any other refusal is final for that host.
3. Once the launch is accepted it prints a line with the host's name and the time the launch took,
   then reads `GET /hosts/<name>` every 3 seconds, counted from one read to the next, until the
   host is `ready`, and prints a line with the time that took and the host's end in the machine's
   time zone. A host that is ending, gone (`not_found`), past its end or replaced by another launch
   has ended.
4. Resending and waiting stop 10 minutes after the launch was first sent, `ready_timeout`: no call
   is sent from then on, none waits past it, and an answer that comes after it is not taken. The
   sweeper then ends a host that is not ready, and nothing is left to clean up (section 5.3).

`--count n` sends n requests, for `<name>-1` to `<name>-n` with `--name` and unnamed otherwise (the
API gives each the first free name), each with its own launch ID, and reports each on its own
line: ready, or its cause. It is not all or nothing, and the command exits 0 only when every host
is ready. A refusal is printed as `rhi_cli.login.refusal` gives it, the cause and sentence of the
API's body: the client keeps no sentence of the API's. A line names a host only by a name of a DNS
label's shape, so a name the API refuses (or one that holds the key) is printed as its number.

`rhi host ls` lists the student's hosts (`GET /hosts`), one line each: its name, size, state,
private address and time left, the host's end as the API gives it less `wall`, in whole minutes,
and `none left` once that end has passed; a line says so when there is no host.

`rhi host set <name> --for <length>` or `--max`, and `rhi host rm <name>…`, list the student's
hosts once and send, for each host named, `POST /hosts/<name>/set` or `POST /hosts/<name>/rm` with
the launch ID that list gave, never a name alone: a command meant for a host that has gone cannot
change a new host of the same name, which the API answers `not_found` (section 5.1). `--all` sends
one request per host of that list. Each host is reported on its own line, its end or its cause; a
name the list does not hold is reported as naming no host, and nothing is sent for it. The rules
are the API's (`not_ready` once the end has passed, `lifetime_limit` past the latest end), and so
is the end of an `rm`: the host is answered as it stands when it is already ending. Each of these
commands sends every call once and exits 0 only when every call succeeded.

The client imports nothing of `services/`: the routes, fields and cause names below are its own
copy, which a test holds to the hosts API. Every call goes through a `Transport`, and the waiting
through `sleep` and `clock`, as in `rhi_cli.wait`, with `wall` for the epoch a host's end is
counted in: the tests give all four.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import re
import secrets
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TextIO

from rhi_cli import host_ssh, login, store

# The routes the client calls, as the hosts API's table writes them; `<name>` is a host's name.
LAUNCH_ROUTE = ("POST", "/hosts")
READ_ROUTE = ("GET", "/hosts/<name>")
LIST_ROUTE = ("GET", "/hosts")
SET_ROUTE = ("POST", "/hosts/<name>/set")
RM_ROUTE = ("POST", "/hosts/<name>/rm")

# The members of a launch's body, and those of a host in an answer (`private_address` once known).
LAUNCH_FIELDS = ("launch_id", "name", "size", "lifetime_minutes")
HOST_FIELDS = ("name", "size", "state", "launch_id", "created_at", "ends_at", "latest_end", "private_address")

# The causes the client acts on: `busy` is sent again, `not_found` while waiting is a host that ended.
BUSY = "busy"
NOT_FOUND = "not_found"
CAUSES = (BUSY, NOT_FOUND)

READY = "ready"
ENDING = "ending"

DEFAULT_SIZE = "small"
RETRY_SECONDS = 10
POLL_SECONDS = 3
READY_TIMEOUT_SECONDS = 10 * 60

_LENGTH = re.compile(r"(?:([0-9]+)h)?(?:([0-9]+)m)?")


def length_minutes(text: str) -> int:
    """A length written as hours and minutes, `90m`, `2h` or `1h30m`, in whole minutes.

    `ValueError` for anything else; the bounds are the API's.
    """
    found = _LENGTH.fullmatch(text.strip())
    if not text.strip() or found is None:
        raise ValueError(text)
    hours, minutes = found.groups()
    return int(hours or 0) * 60 + int(minutes or 0)


def new_launch_id() -> str:
    """A launch ID: 32 lower-case hexadecimal characters from the operating system's random source."""
    return secrets.token_hex(16)


@dataclass(frozen=True)
class Host:
    """A host as an answer gives it: its times in whole seconds since the epoch."""

    name: str
    size: str
    state: str
    launch_id: str
    created_at: int
    ends_at: int
    latest_end: int
    private_address: str | None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _host(body: Any) -> Host | None:
    """The host an answer's body gives, None unless the body has every field of a host."""
    if not isinstance(body, dict):
        return None
    name, size, state, launch_id, created_at, ends_at, latest_end, address = (body.get(field) for field in HOST_FIELDS)
    words = (name, size, state, launch_id)
    times = (_whole(created_at), _whole(ends_at), _whole(latest_end))
    if not all(isinstance(word, str) for word in words) or None in times:
        return None
    if address is not None and not isinstance(address, str):
        return None
    return Host(
        name=str(name),
        size=str(size),
        state=str(state),
        launch_id=str(launch_id),
        created_at=int(created_at),
        ends_at=int(ends_at),
        latest_end=int(latest_end),
        private_address=address,
    )


def _cause(body: Any) -> str | None:
    """The cause an error's body names, None unless the body is a whole error, a cause and its sentence."""
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None
    code, message = error.get("code"), error.get("message")
    return code if isinstance(code, str) and code and isinstance(message, str) and message else None


def _when(epoch: int) -> str:
    """That time in the machine's own time zone, with its offset."""
    try:
        return datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC).astimezone().strftime("%Y-%m-%d %H:%M %z")
    except (OverflowError, OSError, ValueError):
        return "at no time the client can read"


def _took(seconds: float) -> str:
    whole = max(0, round(seconds))
    return f"{whole // 60}m{whole % 60:02d}s" if whole >= 60 else f"{whole}s"


# The shape of a name the client prints: a DNS label, so one word on one line. A name of any other
# shape (the API refuses it) is printed as the host's number instead, and so is one that holds the key.
_PRINTABLE_NAME = re.compile(r"[a-z0-9-]{1,80}", re.ASCII)


def _label(name: str | None, key: str, otherwise: str) -> str:
    """How a line names a host: its name when that is printable, `otherwise` when it is not."""
    if name is None or _PRINTABLE_NAME.fullmatch(name) is None or key in name:
        return otherwise
    return name


class _Failed(Exception):
    """A host that is not ready, and why; printed only through `_redacted`."""


def _redacted(line: str, key: str) -> str:
    """The line with every occurrence of the key taken out: an answer may echo what it was sent."""
    return line.replace(key, "[the key]") if key else line


class _TooLate(Exception):
    """A call not sent: the ten minutes had passed when it was about to go."""


@dataclass(frozen=True)
class _Api:
    """The stored endpoint, with the stored key on every call."""

    address: str
    key: str
    transport: login.Transport
    clock: Callable[[], float]

    def call(
        self, route: tuple[str, str], deadline: float, name: str | None = None, fields: dict[str, Any] | None = None
    ) -> Any:
        """The answer to one call, which is sent only before the deadline and waited for until it.

        A transport's timeout bounds each wait on the connection, not the answer: one that keeps
        arriving, slowly, would outlast it. So the call runs on its own thread, and an answer not
        whole at the deadline is a call that did not answer (`login.LoginError`); its thread is
        left to end with the transport's own timeout, or with the command. The thread looks at the
        clock again just before it sends: one that starts late, at the deadline or after it, sends
        nothing (`_TooLate`).
        """
        left = deadline - self.clock()
        method, path = route
        if name is not None:
            path = path.replace("<name>", urllib.parse.quote(name, safe=""))
        headers = {"Authorization": f"Bearer {self.key}"}
        call = login.Call(method, self.address + path, fields, headers=headers, timeout=left)
        answer: list[Any] = []
        failure: list[BaseException] = []

        def calling() -> None:
            if self.clock() >= deadline:
                failure.append(_TooLate())
                return
            try:
                answer.append(self.transport(call))
            except BaseException as error:  # noqa: BLE001 - raised again on the command's thread
                failure.append(error)

        thread = threading.Thread(target=calling, name="rhi-host-call", daemon=True)
        thread.start()
        thread.join(max(0.0, deadline - self.clock()))  # from now: the thread's start takes no time off the wait
        if failure:
            raise failure[0]
        if not answer:
            raise login.LoginError("the call was not answered in time")
        return answer[0]


MINUTES = READY_TIMEOUT_SECONDS // 60


@dataclass(frozen=True)
class _Waiting:
    """One host's launch, on the command's sleep and clocks: `clock` measures, `wall` is the epoch's."""

    api: _Api
    sleep: Callable[[float], object]
    clock: Callable[[], float]
    wall: Callable[[], float]
    out: TextIO

    def _say(self, line: str) -> None:
        print(_redacted(line, self.api.key), file=self.out, flush=True)

    def _named(self, host: Host) -> str:
        return _label(host.name, self.api.key, "the host")

    def _until(self, at: float, deadline: float, failure: str) -> None:
        """Sleep until `at`, or the deadline if it comes first; `_Failed` once the deadline is reached."""
        self.sleep(max(0.0, min(at, deadline) - self.clock()))
        if self.clock() >= deadline:
            raise _Failed(failure)

    def launch(self, request: dict[str, Any], first: float, deadline: float) -> Host:
        """The host the launch gives; the request is sent again, unchanged, until the deadline."""
        last: str | None = None
        while True:
            try:
                status, body = self.api.call(LAUNCH_ROUTE, deadline, fields=request)
            except _TooLate:
                raise _Failed(
                    f"the launch was not accepted within {MINUTES} minutes" + (f": {last}" if last else "")
                ) from None
            except login.LoginError as error:  # the call did not answer: the same request again
                last = str(error)
            else:
                host = _host(body) if status == 200 else None
                cause = _cause(body)
                if host is None and cause is None:
                    last = f"an answer the client cannot read (HTTP {status})"
                else:
                    last = login.refusal(status, body) if host is None else None
                    if self.clock() >= deadline:  # an answer after the ten minutes, whatever it says
                        named = "the launch" if host is None else self._named(host)
                        raise _Failed(
                            f"{named} was answered only after {MINUTES} minutes: stopped waiting"
                            + (f" ({last})" if last else "")
                        )
                    if host is not None:
                        return host
                    if cause != BUSY:
                        raise _Failed(login.refusal(status, body))
            # Ten seconds from the answer, `busy`'s Retry-After; none once the ten minutes are past.
            self._until(
                self.clock() + RETRY_SECONDS, deadline, f"the launch was not accepted within {MINUTES} minutes: {last}"
            )

    def ready(self, host: Host, accepted: float, deadline: float) -> Host:
        """The host once it is ready; `_Failed` when it ends first or the deadline passes."""
        late = (
            f"{self._named(host)} is not ready {MINUTES} minutes after its launch: stopped waiting. "
            "The platform ends it; nothing is left to clean up."
        )
        asked = accepted
        while True:
            if host.state == ENDING or host.ends_at <= self.wall():
                raise _Failed(f"{self._named(host)} ended before it was ready")
            if host.state == READY:
                return host
            # Three seconds from one read to the next, whatever the answer took.
            self._until(asked + POLL_SECONDS, deadline, late)
            asked = self.clock()
            try:
                status, body = self.api.call(READ_ROUTE, deadline, name=host.name)
            except _TooLate:
                raise _Failed(late) from None
            except login.LoginError:
                continue
            if self.clock() >= deadline:  # the answer came after the ten minutes, whatever it says
                raise _Failed(late)
            read = _host(body) if status == 200 else None
            if read is not None:
                if read.launch_id != host.launch_id:
                    raise _Failed(f"{self._named(host)} ended before it was ready: another launch holds its name")
                host = read
                continue
            cause = _cause(body)
            if cause == NOT_FOUND:
                raise _Failed(f"{self._named(host)} ended before it was ready: {login.refusal(status, body)}")
            if cause is not None and cause != BUSY:
                raise _Failed(login.refusal(status, body))

    def up(self, request: dict[str, Any]) -> None:
        first = self.clock()
        deadline = first + READY_TIMEOUT_SECONDS
        host = self.launch(request, first, deadline)
        accepted = self.clock()
        self._say(f"{self._named(host)}: launch accepted in {_took(accepted - first)}")
        host = self.ready(host, accepted, deadline)
        took = _took(self.clock() - accepted)
        self._say(f"{self._named(host)}: ready in {took}, ends {_when(host.ends_at)}")


def up(
    size: str = DEFAULT_SIZE,
    name: str | None = None,
    minutes: int | None = None,
    count: int | None = None,
    *,
    transport: login.Transport = login.http_transport,
    sleep: Callable[[float], object] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Launch hosts, one after another, and wait until each is ready; the command's exit status.

    With no `count`, one host, named `name`; with a `count`, that many, named `<name>-1` onwards.
    0 when every host is ready; 1, with each host's cause on its own line of `err`, otherwise.
    """
    out, err = out or sys.stdout, err or sys.stderr
    try:
        address, key = login.signed_in()
    except (login.LoginError, store.StoreError) as error:
        print(f"rhi host up: {error}", file=err)
        return 1
    waiting = _Waiting(_Api(address, key, transport, clock), sleep, clock, wall, out)
    failed = 0
    for number in range(1, (count or 1) + 1):
        named = name if count is None or name is None else f"{name}-{number}"
        request: dict[str, Any] = {"launch_id": new_launch_id(), "size": size}
        if named is not None:
            request["name"] = named
        if minutes is not None:
            request["lifetime_minutes"] = minutes
        try:
            waiting.up(request)
        except _Failed as failure:
            failed += 1
            label = _label(named, key, "host" if count is None else f"host {number}")
            print(_redacted(f"rhi host up: {label}: {failure}", key), file=err, flush=True)
    return 1 if failed else 0


@dataclass(frozen=True)
class _Command:
    """One run of `ls`, `set` or `rm`: its calls, each sent once, and its lines, none with the key."""

    command: str
    api: _Api
    out: TextIO
    err: TextIO

    def say(self, line: str) -> None:
        print(_redacted(line, self.api.key), file=self.out, flush=True)

    def fail(self, line: str) -> None:
        print(_redacted(f"rhi host {self.command}: {line}", self.api.key), file=self.err, flush=True)

    def named(self, name: str) -> str:
        return _label(name, self.api.key, "that name")

    def call(self, route: tuple[str, str], name: str | None = None, fields: dict[str, Any] | None = None) -> Any:
        """The answer's status and body; `_Failed` for a call that did not answer."""
        try:
            return self.api.call(route, self.api.clock() + login.TIMEOUT_SECONDS, name, fields)
        except _TooLate:
            raise _Failed("the call was not answered in time") from None
        except login.LoginError as error:
            raise _Failed(str(error)) from None

    def listed(self) -> list[Host]:
        """The student's hosts, as one list gives them; `_Failed` with the cause otherwise."""
        status, body = self.call(LIST_ROUTE)
        if status != 200:
            raise _Failed(login.refusal(status, body))
        hosts = body.get("hosts") if isinstance(body, dict) else None
        read = [_host(each) for each in hosts] if isinstance(hosts, list) else [None]
        if None in read:
            raise _Failed("an answer the client cannot read (HTTP 200)")
        return [each for each in read if each is not None]

    def changed(self, route: tuple[str, str], host: Host, fields: dict[str, Any]) -> Host:
        """The host as the API answers a change sent with its listed launch ID; `_Failed` with the cause."""
        status, body = self.call(route, host.name, {"launch_id": host.launch_id, **fields})
        changed = _host(body) if status == 200 else None
        if changed is not None:
            return changed
        raise _Failed(login.refusal(status, body) if status != 200 else "an answer the client cannot read (HTTP 200)")


def _command(
    command: str, transport: login.Transport, clock: Callable[[], float], out: TextIO | None, err: TextIO | None
) -> _Command | None:
    """The run of a command, with the stored endpoint and key; None, said on `err`, before the first login."""
    err = err or sys.stderr
    try:
        address, key = login.signed_in()
    except (login.LoginError, store.StoreError) as error:
        print(f"rhi host {command}: {error}", file=err)
        return None
    return _Command(command, _Api(address, key, transport, clock), out or sys.stdout, err)


def _address(address: str | None) -> str:
    try:
        return str(ipaddress.ip_address(address)) if address is not None else "-"
    except ValueError:
        return "-"


def ls(
    *,
    transport: login.Transport = login.http_transport,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Print the student's hosts, one line each; the command's exit status."""
    run = _command("ls", transport, clock, out, err)
    if run is None:
        return 1
    try:
        hosts = run.listed()
    except _Failed as failure:
        run.fail(str(failure))
        return 1
    if not hosts:
        run.say("You have no host.")
        return 0
    now, key = wall(), run.api.key
    rows = [
        (
            _label(each.name, key, "?"),
            _label(each.size, key, "?"),
            _label(each.state, key, "?"),
            _address(each.private_address),
            f"{int(each.ends_at - now) // 60} min left" if each.ends_at > now else "none left",
        )
        for each in hosts
    ]
    widths = [max(len(row[column]) for row in rows) for column in range(4)]
    for row in rows:
        run.say("  ".join([*(word.ljust(width) for word, width in zip(row, widths, strict=False)), row[4]]))
    return 0


def _change(
    run: _Command, names: Sequence[str] | None, route: tuple[str, str], fields: dict[str, Any], done: str
) -> int:
    """List once, then send the change for each host named (every host listed when `names` is None)."""
    try:
        hosts = run.listed()
    except _Failed as failure:
        run.fail(str(failure))
        return 1
    if names is None and not hosts:
        run.say("You have no host.")
    listed = {each.name: each for each in hosts}
    failed = 0
    for name in [each.name for each in hosts] if names is None else dict.fromkeys(names):
        host = listed.get(name)
        if host is None:
            failed += 1
            run.fail(f"{run.named(name)}: names no host; nothing was sent for it")
            continue
        try:
            changed = run.changed(route, host, fields)
        except _Failed as failure:
            failed += 1
            run.fail(f"{run.named(name)}: {failure}")
            continue
        run.say(f"{run.named(name)}: {done} {_when(changed.ends_at)}")
    return 1 if failed else 0


def set_end(
    name: str | None,
    minutes: int | None = None,
    *,
    transport: login.Transport = login.http_transport,
    clock: Callable[[], float] = time.monotonic,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Move the end of the host named (of every host when `name` is None) to `minutes` from now, or
    to its latest end when `minutes` is None; the command's exit status."""
    run = _command("set", transport, clock, out, err)
    if run is None:
        return 1
    fields: dict[str, Any] = {"max": True} if minutes is None else {"lifetime_minutes": minutes}
    return _change(run, None if name is None else [name], SET_ROUTE, fields, "ends")


def rm(
    names: Sequence[str] | None,
    *,
    transport: login.Transport = login.http_transport,
    clock: Callable[[], float] = time.monotonic,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """End the hosts named (every host when `names` is None) now; the command's exit status."""
    run = _command("rm", transport, clock, out, err)
    if run is None:
        return 1
    return _change(run, names, RM_ROUTE, {}, "ending, its end")


# A value the parser refuses is not repeated in its message: it may be the key, pasted in the wrong place.
def _length(text: str) -> int:
    try:
        return length_minutes(text)
    except ValueError:
        raise argparse.ArgumentTypeError("not a length: write hours and minutes, as 90m, 2h or 1h30m") from None


def _count(text: str) -> int:
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("not a number of hosts: write 1 or more")
    return int(text)


def _run_up(arguments: argparse.Namespace) -> int:
    return up(
        arguments.size,
        arguments.name,
        arguments.minutes,
        arguments.count,
        transport=login.http_transport,
        sleep=time.sleep,
        clock=time.monotonic,
        wall=time.time,
    )


def _run_ls(arguments: argparse.Namespace) -> int:
    return ls(transport=login.http_transport, clock=time.monotonic, wall=time.time)


def _run_set(arguments: argparse.Namespace) -> int:
    name = None if arguments.all else arguments.name
    return set_end(name, None if arguments.max else arguments.minutes, transport=login.http_transport)


def _run_rm(arguments: argparse.Namespace) -> int:
    return rm(None if arguments.all else arguments.names, transport=login.http_transport)


def register(commands: argparse._SubParsersAction) -> None:
    """Add `rhi host up`, `ls`, `set`, `rm`, `ssh`, `ssh-config` and `proxy` to the CLI's commands."""
    parser = commands.add_parser("host", help="launch hosts to run coding agents on")
    acts = parser.add_subparsers(dest="act", metavar="act", required=True)
    one = acts.add_parser("up", help="launch a host, or several, and wait until each is ready")
    one.add_argument("--size", default=DEFAULT_SIZE, help=f"the host's size ({DEFAULT_SIZE} by default)")
    one.add_argument("--name", help="the host's name; with --count, the hosts are <name>-1 to <name>-n")
    one.add_argument(
        "--for",
        dest="minutes",
        type=_length,
        metavar="LENGTH",
        help="how long the host lasts, as 90m, 2h or 1h30m (one hour by default)",
    )
    one.add_argument("--count", type=_count, help="how many hosts to launch, named <name>-1 to <name>-n (1 by default)")
    one.set_defaults(run=_run_up)

    listing = acts.add_parser("ls", help="list your hosts and the time each has left")
    listing.set_defaults(run=_run_ls)

    moving = acts.add_parser("set", help="move a host's end, or every host's")
    which = moving.add_mutually_exclusive_group(required=True)
    which.add_argument("name", nargs="?", metavar="NAME", help="the host's name")
    which.add_argument("--all", action="store_true", help="every host you have")
    until = moving.add_mutually_exclusive_group(required=True)
    until.add_argument(
        "--for", dest="minutes", type=_length, metavar="LENGTH", help="the new end, that long from now: 90m, 2h, 1h30m"
    )
    until.add_argument("--max", action="store_true", help="the new end at the latest, eight hours after the launch")
    moving.set_defaults(run=_run_set)

    ending = acts.add_parser("rm", help="end hosts now")
    names = ending.add_mutually_exclusive_group(required=True)
    # The default keeps the positional optional on Python 3.12, whose argparse otherwise counts a
    # `*` positional as required and refuses it in a mutually exclusive group.
    names.add_argument("names", nargs="*", default=[], metavar="NAME", help="the hosts' names")
    names.add_argument("--all", action="store_true", help="every host you have")
    ending.set_defaults(run=_run_rm)

    connecting = acts.add_parser(
        "ssh",
        help="connect to a host with the system's ssh, or run one command on it",
        usage="%(prog)s [-h] NAME [-- COMMAND ...]",
    )
    connecting.add_argument(
        "words",
        nargs=argparse.REMAINDER,
        action=host_ssh.NameAndCommand,
        metavar="NAME [-- COMMAND ...]",
        help="the host's name, then the command to run on it after --, if any",
    )
    connecting.set_defaults(run=host_ssh.run_ssh)

    configuring = acts.add_parser(
        "ssh-config", help="write the CLI's ssh stanza for rhi-* and print the line that includes it"
    )
    configuring.set_defaults(run=host_ssh.run_ssh_config)

    proxying = acts.add_parser("proxy", help="what ssh runs to open the connection to a host; not typed by hand")
    proxying.add_argument("alias", metavar="ALIAS", help="the host's alias, rhi-<name>, as ssh gives it")
    proxying.set_defaults(run=host_ssh.run_proxy)
