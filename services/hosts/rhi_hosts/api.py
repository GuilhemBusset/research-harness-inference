"""The hosts API: a student's key, a launch, a host read while it starts, the list, a moved end, an
end now, and a host's own end (agent hosts, sections 4.3, 5.1, 5.3, 5.6, 6.3 and 6.6).

**Who is asking.** Every request is authenticated in this order, each step costing more than the
one before it:

1. exactly one `Authorization: Bearer` header: with the load balancer's multi-value headers on,
   which the hosts' target group needs, two values are refused (without them the load balancer
   passes only the last one);
2. a key of the right shape that carries its own checksum (`rhi_common.keys.is_valid_key`), so that
   junk is refused with no read of any table;
3. a consistent read of the key's SHA-256 in the keys table: a key that is absent, revoked or past
   its expiry is refused;
4. a host's inference key opens `GET /hosts/self` and nothing else: on any other method or path it
   is refused before the route is looked up, and so before any read of the hosts table.

Each refusal is `invalid_key`, which never says which step failed. A request the route table
(`rhi_hosts.routes`) does not hold is then `not_found`, and so is a student's key on
`GET /hosts/self`: a student has no host named `self`.

**What is served.** The launch, the read, the list, `set`, `rm`, `connect` and the host's own end.

A launch takes a JSON object of `launch_id` and, optionally, `name`, `size` (`small` when absent)
and `lifetime_minutes`, a whole number above zero; any other body is `request_refused` before any
read of the hosts table. It reads the student's revocation generation, begins the launch
(`rhi_hosts.launch.begin`), asks EC2 for its instance (`rhi_hosts.ec2.launch`) and answers the host,
`launching`, or the cause either step gives. A repeat answers the same host, and makes the same
call to EC2 only while the row has no instance.

The two steps are used as their own contracts give them: `begin` tries again a transaction that no
rule explains, and the launcher reads past an error of the table to decide the launch, a placement
whose write failed answering the row as it stands. The API watches their calls to the table: when a
launch did not place its instance, an error they read past that is no failed condition and no
conflict is answered here, `busy` when it was throttled and otherwise raised, so that the
function's errors count it. `serve` gives, beside the answer, the launch's
outcome for the metrics: the size of a launch whose transaction landed, the cause of its refusal,
or both when EC2 refused a launch whose transaction landed.

A read answers the student's row of that name, read consistently, or `not_found`. For a
`launching` row with an instance, the API marks the row's `enrolment_asked_at`, on the conditions
that the row is that launch, still `launching` and holds no mark less than
`enrolment_interval_seconds` old, without raising its version, and when that write lands asks the
host issuer for one enrolment attempt, without waiting for it. Neither failing changes the answer:
an error of the service, or a timeout or a lost connection; an error the SDK raises before it sends
anything is not caught.

The list answers `{"hosts": [...]}`: every row of the student, read with one consistent query of
the student's partition, sorted by name, each in the form of a read; an empty list for none. The
host's own end answers a host's key with `name`, `ends_at` and `latest_end` of the row of the key's
student whose launch ID is the key's, read the same way, or `not_found` when no row has it.

`set` takes a JSON object of `launch_id` and either `lifetime_minutes`, a whole number above zero,
or `max` true; `rm` an object of `launch_id` alone. Any other body is `request_refused` before any
read. The row of that name is read consistently; none, or one of another launch ID, is `not_found`,
so that a command meant for a host that has gone cannot end a new host of that name. The rule
(`rhi_common.hosts.moved` or `removed`) is applied: its refusal is the answer, an `rm` of a host
that is ending or whose end has passed writes nothing and answers the host as it stands, and a
change is written, its end and its version, on the conditions the rule names. A write whose
condition failed, because another writer changed the row in between, reads the row again and
applies the rule again, at most `CHANGE_ATTEMPTS` times, then `busy`. Neither terminates anything:
after a write that landed, the API asks the sweeper for a run, asynchronously, with an event it does
not read; an invocation that fails changes nothing in the answer, since the sweeper runs every
minute anyway.

`connect` takes a JSON object of `public_key` alone, the student's key in the form
`rhi_hosts.connect` checks; any other body is `request_refused` before any read. The row of that
name is read consistently; none is `not_found`. A row that is not `ready`, or whose end has passed
by the API's clock, is `not_ready`, and nothing is called. For a `ready` row, one frozen set of the
function's credentials is read; the key is pushed to the row's instance, a session is started with
a client of that set, and its stream address is signed with the same set (`rhi_hosts.connect`).
The answer is the host, as a read gives it, with `ssh_host_key`, the row's key, `session`, of
`SessionId`, `StreamUrl` and `TokenValue`, and `region`, the function's. No row is written: a
connection changes nothing of a host. `serve` gives, beside that 200 answer alone, the connection
opened and the host's size for the metrics; a refusal, a busy answer or an error gives none.

**The answers.** Every answer is JSON, with `Cache-Control: no-store`, its headers in the event's
form: `multiValueHeaders`, each a list of one value, for an event that carries them, else `headers`. A host is the object of
`name`, `size`, `state`, `launch_id`, `created_at`, `ends_at`, `latest_end` and, once known,
`private_address`: never its instance's ID, zone, seat or subnet, which a student could paste where
the repository is public. An error is one cause of `rhi_common.host_causes`, rendered there, with
the `Retry-After` seconds of the `HostSettings`. A throttled call to a table or to a function is
`busy`, a transaction among them that DynamoDB cancelled because one of its items was throttled;
any other error is not caught, so that the function's errors count it.

**The log.** A launch request whose row had no instance and now names the one EC2 answered this
request with (its write landed, or its outcome was unknown and the row read again names it) writes
one JSON line to the function's log; two requests of one launch racing under the same client token
may both write it, so that a placement is logged at least once: `act`, `alias`, `name`, `size`, `instance_id`, `private_address` and `time`, and no
other field: no key, no hash, no launch ID, no GitHub ID, no text from AWS. A `set` or an `rm`
that wrote writes one line of the same form, its `act` `set` or `rm`, `instance_id` and
`private_address` only when the row names them. A session started writes one line of the same
form, its `act` `connect`, as soon as `StartSession` answered: never the session's ID, its address
or its token, nor the public key.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from botocore.credentials import ReadOnlyCredentials
from botocore.exceptions import ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as SdkConnectionError

from rhi_common.host_causes import HostCause, render
from rhi_common.host_records import PARTITION, STUDENT_PREFIX, HostRow, HostState, ItemKind, host_row_key, item_kind
from rhi_common.host_requests import HostAction, HostRequest, to_event
from rhi_common.host_settings import SIZE_NAMES, HostSettings
from rhi_common.hosts import Change, HostRefusal, is_launch_id, is_name, moved, removed
from rhi_common.keys import is_valid_key, key_hash
from rhi_common.records import RecordError
from rhi_common.students import KeyKind, StudentKey, generation_key, generation_of
from rhi_hosts import connect
from rhi_hosts import ec2 as ec2_launch
from rhi_hosts.launch import begin
from rhi_hosts.routes import SELF, Act, match

type Answer = dict[str, Any]

# The members of a launch's body; `launch_id` is the only one it must have.
LAUNCH_MEMBERS = frozenset({"launch_id", "name", "size", "lifetime_minutes"})
DEFAULT_SIZE = "small"
# How many times a `set` or an `rm` reads the row and applies its rule when its write's condition
# fails because the row changed in between, before it answers `busy`.
CHANGE_ATTEMPTS = 5

# The error codes of the AWS SDK that say a call was throttled: DynamoDB's, Lambda's, EC2 Instance
# Connect's and Systems Manager's.
THROTTLED = frozenset(
    {
        "ProvisionedThroughputExceededException",
        "ThrottlingException",
        "RequestLimitExceeded",
        "TooManyRequestsException",
    }
)
# What a cancelled transaction reports for an item that was throttled, and for the items that were
# not at fault beside it.
THROTTLED_ITEM = frozenset({"ThrottlingError", "ProvisionedThroughputExceeded"})
_INNOCENT_ITEM = frozenset({"None", "TransactionConflict", "ConditionalCheckFailed"})
# The errors of the SDK that leave a call's outcome unknown: a timeout, a lost connection.
TRANSPORT = (HTTPClientError, SdkConnectionError)


@dataclass(frozen=True)
class LaunchOutcome:
    """What a launch or a connect request came to, for the metrics: the size of a launch whose
    transaction landed (`None` for a repeat or a refusal before it), and the cause of its refusal
    (`None` when it was answered with the host). Both are set when EC2 refused a launch whose
    transaction landed. `connected_size` is the host's size of a connection opened, a session
    handed over in a 200 answer of `connect`, and `None` for any other request."""

    landed_size: str | None
    refusal: HostCause | None
    connected_size: str | None = None


def is_throttled(error: BaseException) -> bool:
    """Whether an error of the AWS SDK says the call was throttled: a throttled call, or a
    transaction cancelled because an item was throttled and for no reason other than a race."""
    if not isinstance(error, ClientError):
        return False
    code = error.response.get("Error", {}).get("Code")
    if code in THROTTLED:
        return True
    if code != "TransactionCanceledException":
        return False
    reasons = [reason.get("Code", "None") for reason in error.response.get("CancellationReasons") or []]
    return any(reason in THROTTLED_ITEM for reason in reasons) and all(
        reason in THROTTLED_ITEM | _INNOCENT_ITEM for reason in reasons
    )


def _a_rule(error: Exception) -> bool:
    """Whether an error is one a launch's steps read past to apply their rules: a failed condition,
    or a transaction cancelled by failed conditions and conflicts alone."""
    if not isinstance(error, ClientError):
        return False
    code = error.response.get("Error", {}).get("Code")
    if code == "ConditionalCheckFailedException":
        return True
    reasons = [reason.get("Code", "None") for reason in error.response.get("CancellationReasons") or []]
    return code == "TransactionCanceledException" and all(reason in _INNOCENT_ITEM for reason in reasons)


class _Watched:
    """A client or a table of the AWS SDK as a launch's steps see it, keeping each answer and each
    error of a call. The steps (`rhi_hosts.launch`, `rhi_hosts.ec2`) read past an error to decide
    the launch, as their own contracts say; the API, which answers a throttled call `busy` and lets
    any other error reach the function, then decides with what they read past."""

    def __init__(self, target: Any, errors: list[Exception] | None = None) -> None:
        self._target = target
        self.errors: list[Exception] = [] if errors is None else errors
        self.answers: list[object] = []

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if name == "meta" and hasattr(value, "client"):
            return SimpleNamespace(client=_Watched(value.client, self.errors))
        if not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                answer = value(*args, **kwargs)
            except Exception as error:
                self.errors.append(error)
                raise
            self.answers.append(answer)
            return answer

        return call

    def raise_unexplained(self) -> None:
        """For a launch that did not place its instance: raises the first error its steps read past
        that is no rule's and no throttle, or `busy` for a throttled one; else returns."""
        faults = [error for error in self.errors if not _a_rule(error)]
        for error in faults:
            if not is_throttled(error):
                raise error
        if faults:
            raise HostRefusal(HostCause.BUSY)


def _instances(answers: Sequence[object]) -> set[str]:
    """The IDs of the instances EC2 answered this request with."""
    return {
        instance["InstanceId"]
        for answer in answers
        if isinstance(answer, dict)
        for instance in answer.get("Instances") or []
        if isinstance(instance, dict) and isinstance(instance.get("InstanceId"), str)
    }


def _answer(status: int, body: Mapping[str, object]) -> Answer:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def host_body(row: HostRow) -> dict[str, object]:
    """What a student is told of a host: never its instance's ID, its zone, its seat or its subnet."""
    body: dict[str, object] = {
        "name": row.name,
        "size": row.size,
        "state": row.state.value,
        "launch_id": row.launch_id,
        "created_at": row.created_at,
        "ends_at": row.ends_at,
        "latest_end": row.latest_end,
    }
    if row.private_address is not None:
        body["private_address"] = row.private_address
    return body


def _multi_value(event: Mapping[str, Any]) -> bool:
    """Whether the load balancer sent the event with multi-value headers, and expects them back."""
    return isinstance(event.get("multiValueHeaders"), Mapping)


def _authorization(event: Mapping[str, Any]) -> list[object]:
    """Every value of the event's `Authorization` headers, whatever case the client wrote the name in.

    With multi-value headers, the load balancer passes each value the client sent; without them it
    passes only the last of a repeated header, and a request that sent two looks like one."""
    if _multi_value(event):
        values: list[object] = []
        for name, each in event["multiValueHeaders"].items():
            if isinstance(name, str) and name.lower() == "authorization":
                values.extend(each if isinstance(each, list) else [None])
        return values
    headers = event.get("headers")
    if not isinstance(headers, Mapping):
        return []
    return [value for name, value in headers.items() if isinstance(name, str) and name.lower() == "authorization"]


def _framed(event: Mapping[str, Any], answer: Answer) -> Answer:
    """The answer in the form of the event: its headers as lists when the event's are."""
    if not _multi_value(event):
        return answer
    framed = {name: value for name, value in answer.items() if name != "headers"}
    framed["multiValueHeaders"] = {name: [value] for name, value in answer["headers"].items()}
    return framed


def _bearer_key(event: Mapping[str, Any]) -> str | None:
    """The key of the event's one `Authorization: Bearer` header; `None` for none or more than one."""
    values = _authorization(event)
    if len(values) != 1 or not isinstance(values[0], str):
        return None
    scheme, _, key = values[0].partition(" ")
    return key if scheme.lower() == "bearer" else None


def _body(event: Mapping[str, Any], object_pairs_hook: Callable[[list[tuple[str, Any]]], Any] | None = None) -> object:
    """The event's body as JSON, each object made by `object_pairs_hook` if one is given; `None` for
    a body that is not JSON or that the hook refuses with a `ValueError`."""
    body = event.get("body")
    try:
        if event.get("isBase64Encoded") and isinstance(body, str):
            body = base64.b64decode(body, validate=True).decode("utf-8")
        return json.loads(body, object_pairs_hook=object_pairs_hook) if isinstance(body, str) else None
    except (binascii.Error, ValueError, RecursionError):
        return None


@dataclass(frozen=True)
class LaunchRequest:
    """A launch's body, each member of the right shape."""

    launch_id: str
    name: str | None
    size: str
    minutes: int | None


def launch_request(event: Mapping[str, Any]) -> LaunchRequest:
    """The launch the body asks; `request_refused` for any other body."""
    request = _body(event)
    if not isinstance(request, dict) or not set(request) <= LAUNCH_MEMBERS:
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    launch_id, name = request.get("launch_id"), request.get("name")
    size, minutes = request.get("size", DEFAULT_SIZE), request.get("lifetime_minutes")
    if not is_launch_id(launch_id) or ("name" in request and not is_name(name)) or size not in SIZE_NAMES:
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    if "lifetime_minutes" in request and (type(minutes) is not int or minutes <= 0):
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    return LaunchRequest(launch_id=str(launch_id), name=name, size=str(size), minutes=minutes)


@dataclass(frozen=True)
class ChangeRequest:
    """The body of a `set` or an `rm`: the launch ID and, for a `set`, a length or the latest end."""

    launch_id: str
    minutes: int | None = None
    latest: bool = False


def change_request(act: Act, event: Mapping[str, Any]) -> ChangeRequest:
    """The change the body of a `set` or an `rm` asks; `request_refused` for any other body."""
    request = _body(event)
    if not isinstance(request, dict) or not is_launch_id(request.get("launch_id")):
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    launch_id = str(request["launch_id"])
    members = set(request)
    if act is Act.RM and members == {"launch_id"}:
        return ChangeRequest(launch_id)
    if act is Act.SET and members == {"launch_id", "max"} and request["max"] is True:
        return ChangeRequest(launch_id, latest=True)
    minutes = request.get("lifetime_minutes")
    if act is Act.SET and members == {"launch_id", "lifetime_minutes"} and type(minutes) is int and minutes > 0:
        return ChangeRequest(launch_id, minutes=minutes)
    raise HostRefusal(HostCause.REQUEST_REFUSED)


@dataclass(frozen=True)
class HostsApi:
    """The hosts API, with what its environment gives it.

    `hosts` and `keys` are the two tables, as table resources of the AWS SDK; `ec2`, `functions`
    and `instance_connect` clients of the SDK for EC2, Lambda and EC2 Instance Connect. `seats` maps
    each seat's number to its security group's ID, `zones` lists the zones in the VPC's order, each
    with its private subnet, and `host_issuer_function` and `sweeper_function` name the two
    functions the API invokes. `credentials` reads one frozen set of the function's credentials,
    `sessions` makes a Systems Manager client of such a set, and `region` is the function's.
    `clock` gives the seconds since the epoch, and `log` takes each log line.
    """

    hosts: Any
    keys: Any
    ec2: Any
    functions: Any
    settings: HostSettings
    course_end: datetime.date
    launch_template_id: str
    seats: Mapping[int, str]
    zones: Sequence[tuple[str, str]]
    host_issuer_function: str
    sweeper_function: str
    instance_connect: Any
    sessions: Callable[[ReadOnlyCredentials], Any]
    credentials: Callable[[], ReadOnlyCredentials]
    region: str
    clock: Callable[[], float] = time.time
    log: Callable[[str], object] = field(default=lambda line: sys.stdout.write(line + "\n"))

    def answer(self, event: Mapping[str, Any]) -> Answer:
        """The load balancer's answer to one of its events."""
        return self.serve(event)[0]

    def serve(
        self, event: Mapping[str, Any], *, landed: Callable[[str], object] = lambda size: None
    ) -> tuple[Answer, LaunchOutcome | None]:
        """The answer to one event, in the event's form of headers, and the launch's outcome when
        the event is a launch, or the connection opened and its host's size when it is a connect
        answered 200 (none for a connect refused, busy or raised). `landed` is told the size of a launch as soon as its transaction
        lands, so that the launch is known even when a later call raises."""
        try:
            answer, outcome = self._serve(event, landed)
        except ClientError as error:
            if not is_throttled(error):
                raise
            answer, outcome = self.error(HostCause.BUSY), None
        return _framed(event, answer), outcome

    def error(self, cause: HostCause) -> Answer:
        """The answer of one cause, with the `Retry-After` seconds of the settings."""
        rendered = render(
            cause,
            {
                HostCause.CAPACITY_UNAVAILABLE: self.settings.retry_after_capacity_unavailable_seconds,
                HostCause.BUSY: self.settings.retry_after_busy_seconds,
                HostCause.NOT_READY: self.settings.retry_after_not_ready_seconds,
            },
        )
        return {
            "statusCode": rendered.status,
            "headers": {**rendered.headers, "Cache-Control": "no-store"},
            "body": rendered.body.decode("ascii"),
            "isBase64Encoded": False,
        }

    def _serve(
        self, event: Mapping[str, Any], landed: Callable[[str], object]
    ) -> tuple[Answer, LaunchOutcome | None]:
        method, path = event.get("httpMethod"), event.get("path")
        student = self._student(event)
        if student is None:
            return self.error(HostCause.INVALID_KEY), None
        # A host's key opens its own route and nothing else, whatever the method and the path.
        if student.kind is KeyKind.HOST and (method, path) != (SELF.method, SELF.path):
            return self.error(HostCause.INVALID_KEY), None
        found = match(method, path)
        if found is None:
            return self.error(HostCause.NOT_FOUND), None
        route, name = found
        if route.act is Act.SELF:
            # A student has no host named `self`.
            if student.kind is not KeyKind.HOST:
                return self.error(HostCause.NOT_FOUND), None
            return self._self(student), None
        if route.act is Act.LAUNCH:
            return self._launch(student, event, landed)
        if route.act is Act.LIST:
            return self._list(student), None
        if route.act is Act.READ and name is not None:
            return self._read(student, name), None
        if route.act in (Act.SET, Act.RM) and name is not None:
            return self._change(student, route.act, name, event), None
        if route.act is Act.CONNECT and name is not None:
            return self._connect(student, name, event)
        return self.error(HostCause.NOT_FOUND), None

    def _student(self, event: Mapping[str, Any]) -> StudentKey | None:
        """The key the request carries, if it is well formed, stored, not revoked and not expired."""
        key = _bearer_key(event)
        if key is None or not is_valid_key(key):
            return None
        item = self.keys.get_item(Key={"key_hash": key_hash(key)}, ConsistentRead=True).get("Item")
        if item is None:
            return None
        try:
            student = StudentKey.from_item(item)
        except RecordError:
            return None
        if student.revoked_at is not None or student.expires_at <= self.clock():
            return None
        return student

    def _launch(
        self, student: StudentKey, event: Mapping[str, Any], told: Callable[[str], object]
    ) -> tuple[Answer, LaunchOutcome]:
        landed: str | None = None
        hosts, ec2 = _Watched(self.hosts), _Watched(self.ec2)
        try:
            request = launch_request(event)
            item = self.keys.get_item(Key=generation_key(student.github_id), ConsistentRead=True).get("Item")
            try:
                begun = begin(
                    hosts,
                    github_id=student.github_id,
                    alias=student.alias,
                    launch_id=request.launch_id,
                    name=request.name,
                    size=request.size,
                    minutes=request.minutes,
                    generation=generation_of(item),
                    seats=sorted(self.seats),
                    zones=self.zones,
                    settings=self.settings,
                    course_end=self.course_end,
                    now=int(self.clock()),
                )
            except HostRefusal:
                hosts.raise_unexplained()
                raise
            if not begun.repeat:
                landed = begun.row.size
                told(landed)
            security_group = self.seats.get(begun.row.seat)
            if security_group is None and begun.row.instance_id is None:
                # A seat that the deployment no longer has: no call may start an instance in it.
                raise HostRefusal(HostCause.BUSY)
            try:
                row = ec2_launch.launch(
                    ec2,
                    hosts,
                    begun.row,
                    zones=self.zones,
                    launch_template_id=self.launch_template_id,
                    security_group=security_group or "",
                    settings=self.settings,
                )
            except HostRefusal:
                hosts.raise_unexplained()
                raise
            if row.instance_id is None:
                # The launcher gave the row as it stands after a write of its instance that failed:
                # an error it read past, and not a failed condition, is answered here.
                hosts.raise_unexplained()
            elif begun.row.instance_id is None and row.instance_id in _instances(ec2.answers):
                self._log_launch(row)
        except HostRefusal as refusal:
            return self.error(refusal.cause), LaunchOutcome(landed, refusal.cause)
        except ClientError as error:
            if not is_throttled(error):
                raise
            return self.error(HostCause.BUSY), LaunchOutcome(landed, HostCause.BUSY)
        return _answer(200, host_body(row)), LaunchOutcome(landed, None)

    def _log_launch(self, row: HostRow) -> None:
        line = {
            "act": Act.LAUNCH.value,
            "alias": row.alias,
            "name": row.name,
            "size": row.size,
            "instance_id": row.instance_id,
            "private_address": row.private_address,
            "time": int(self.clock()),
        }
        self.log(json.dumps(line))

    def _read(self, student: StudentKey, name: str) -> Answer:
        item = self.hosts.get_item(Key=host_row_key(student.github_id, name), ConsistentRead=True).get("Item")
        if item is None:
            return self.error(HostCause.NOT_FOUND)
        row = HostRow.from_item(item)
        if row.state is HostState.LAUNCHING and row.instance_id is not None:
            self._ask_enrolment(row)
        return _answer(200, host_body(row))

    def _ask_enrolment(self, row: HostRow) -> None:
        """Marks the row and asks the host issuer for one enrolment attempt, at most once in the
        interval for a host; a write or an invocation that fails is left for the next read."""
        now = int(self.clock())
        try:
            self.hosts.update_item(
                Key=row.key(),
                # A note: the version is not raised, so no other writer's conditional write fails.
                UpdateExpression="SET #asked = :now",
                ConditionExpression=(
                    "#launch = :launch AND #state = :launching AND (attribute_not_exists(#asked) OR #asked <= :due)"
                ),
                ExpressionAttributeNames={"#asked": "enrolment_asked_at", "#launch": "launch_id", "#state": "state"},
                ExpressionAttributeValues={
                    ":now": now,
                    ":launch": row.launch_id,
                    ":launching": HostState.LAUNCHING.value,
                    ":due": now - self.settings.enrolment_interval_seconds,
                },
            )
            request = HostRequest(
                github_id=row.github_id, name=row.name, launch_id=row.launch_id, action=HostAction.ENROL
            )
            self.functions.invoke(
                FunctionName=self.host_issuer_function,
                InvocationType="Event",
                Payload=json.dumps(to_event(request)).encode("utf-8"),
            )
        except (ClientError, *TRANSPORT):
            return

    def _rows(self, github_id: int) -> list[HostRow]:
        """Every row of the student, read with one consistent query of the student's partition."""
        rows: list[HostRow] = []
        query: dict[str, Any] = {
            "KeyConditionExpression": "#partition = :partition",
            "ExpressionAttributeNames": {"#partition": PARTITION},
            "ExpressionAttributeValues": {":partition": f"{STUDENT_PREFIX}{github_id}"},
            "ConsistentRead": True,
        }
        while True:
            page = self.hosts.query(**query)
            rows.extend(
                HostRow.from_item(item) for item in page.get("Items", []) if item_kind(item) is ItemKind.HOST_ROW
            )
            if "LastEvaluatedKey" not in page:
                return rows
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _list(self, student: StudentKey) -> Answer:
        rows = sorted(self._rows(student.github_id), key=lambda row: row.name)
        return _answer(200, {"hosts": [host_body(row) for row in rows]})

    def _self(self, student: StudentKey) -> Answer:
        """The host's own end: the row of the key's student whose launch ID is the key's."""
        for row in self._rows(student.github_id):
            if student.launch_id is not None and row.launch_id == student.launch_id:
                return _answer(200, {"name": row.name, "ends_at": row.ends_at, "latest_end": row.latest_end})
        return self.error(HostCause.NOT_FOUND)

    def _change(self, student: StudentKey, act: Act, name: str, event: Mapping[str, Any]) -> Answer:
        """A `set` or an `rm`: the row read, the rule applied, and the change written on the
        conditions it names; a write whose condition failed reads the row again, at most
        `CHANGE_ATTEMPTS` times, then `busy`."""
        try:
            request = change_request(act, event)
            for _ in range(CHANGE_ATTEMPTS):
                item = self.hosts.get_item(Key=host_row_key(student.github_id, name), ConsistentRead=True).get("Item")
                row = None if item is None else HostRow.from_item(item)
                if row is None or row.launch_id != request.launch_id:
                    raise HostRefusal(HostCause.NOT_FOUND)
                now = int(self.clock())
                if act is Act.SET:
                    change = moved(row, now, self.settings, minutes=request.minutes, latest=request.latest)
                else:
                    change = removed(row, now)
                if change is None:
                    # Ending, or its end has passed: nothing to write, the host as it stands.
                    return _answer(200, host_body(row))
                if self._write(change):
                    self._log_change(act, change.row)
                    self._ask_sweeper()
                    return _answer(200, host_body(change.row))
            raise HostRefusal(HostCause.BUSY)
        except HostRefusal as refusal:
            return self.error(refusal.cause)

    def _write(self, change: Change) -> bool:
        """Writes the change's end on the conditions it names; `False` when one failed."""
        condition = "#launch = :launch AND #state = :state AND #version = :version"
        values: dict[str, object] = {
            ":end": change.row.ends_at,
            ":next": change.row.version,
            ":launch": change.launch_id,
            ":state": change.state.value,
            ":version": change.version,
        }
        names = {"#end": "ends_at", "#version": "version", "#launch": "launch_id", "#state": "state"}
        if change.ends_after is not None:
            condition += " AND #end > :after"
            values[":after"] = change.ends_after
        if change.new_end_not_after is not None:
            condition += " AND #latest >= :end"
            names["#latest"] = "latest_end"
        try:
            self.hosts.update_item(
                Key=change.row.key(),
                UpdateExpression="SET #end = :end, #version = :next",
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _ask_sweeper(self) -> None:
        """Asks the sweeper for a run, without waiting for it; an invocation that fails is left for
        its next scheduled run."""
        try:
            self.functions.invoke(FunctionName=self.sweeper_function, InvocationType="Event", Payload=b"{}")
        except (ClientError, *TRANSPORT):
            return

    def _log_change(self, act: Act, row: HostRow) -> None:
        line: dict[str, object] = {"act": act.value, "alias": row.alias, "name": row.name, "size": row.size}
        if row.instance_id is not None:
            line["instance_id"] = row.instance_id
        if row.private_address is not None:
            line["private_address"] = row.private_address
        line["time"] = int(self.clock())
        self.log(json.dumps(line))

    def _connect(
        self, student: StudentKey, name: str, event: Mapping[str, Any]
    ) -> tuple[Answer, LaunchOutcome | None]:
        """The hand-off of one session to a `ready` host of the student: the key pushed, the
        session started and its address signed with one set of credentials; no row written. The
        outcome names the host's size of the session handed over, and is `None` for a refusal."""
        try:
            key = connect.public_key(_body(event, connect.unique_members))
        except HostRefusal as refusal:
            return self.error(refusal.cause), None
        item = self.hosts.get_item(Key=host_row_key(student.github_id, name), ConsistentRead=True).get("Item")
        if item is None:
            return self.error(HostCause.NOT_FOUND), None
        row = HostRow.from_item(item)
        instance, host_key = row.instance_id, row.ssh_host_key
        if row.state is not HostState.READY or row.ends_at <= self.clock() or instance is None or host_key is None:
            return self.error(HostCause.NOT_READY), None
        credentials = self.credentials()
        connect.push(self.instance_connect, instance, key)
        started = connect.start(self.sessions(credentials), instance)
        self._log_connect(row)
        session = connect.handed(started, credentials, self.region)
        body = {**host_body(row), "ssh_host_key": host_key, "session": session, "region": self.region}
        return _answer(200, body), LaunchOutcome(None, None, connected_size=row.size)

    def _log_connect(self, row: HostRow) -> None:
        line = {
            "act": Act.CONNECT.value,
            "alias": row.alias,
            "name": row.name,
            "size": row.size,
            "instance_id": row.instance_id,
            "private_address": row.private_address,
            "time": int(self.clock()),
        }
        self.log(json.dumps(line))
