"""The hosts API (`rhi_hosts.api`): a student's key, a launch and a host read while it starts,
against a hosts table and a keys table that moto creates and doubles of the EC2 and Lambda clients
(tests/unit/hosts/conftest.py), with no AWS credentials and no network."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from botocore.exceptions import ClientError, ParamValidationError, ReadTimeoutError

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostState, Launches
from rhi_common.host_requests import HostAction, HostRequest, to_event
from rhi_common.host_settings import HostSettings
from rhi_common.students import KeyKind
from rhi_hosts import handler
from rhi_hosts.api import LaunchOutcome
from rhi_hosts.launch import ATTEMPTS

HOST_FIELDS = {"name", "size", "state", "launch_id", "created_at", "ends_at", "latest_end", "private_address"}
LOG_FIELDS = {"act", "alias", "name", "size", "instance_id", "private_address", "time"}
# Retry-After seconds that are not the defaults, so that an answer shows they come from the settings.
SETTINGS = HostSettings(retry_after_busy_seconds=7, retry_after_capacity_unavailable_seconds=61)


def assert_cause(world: Any, answer: dict[str, Any], cause: HostCause, settings: HostSettings = SETTINGS) -> None:
    """The answer is the cause, its status, its sentence and its Retry-After, and no other text."""
    status, body = world.answered(answer)
    assert (status, body) == (cause.status, {"error": {"code": cause.value, "message": cause.sentence}})
    retry = {
        HostCause.BUSY: settings.retry_after_busy_seconds,
        HostCause.CAPACITY_UNAVAILABLE: settings.retry_after_capacity_unavailable_seconds,
    }.get(cause)
    assert answer["headers"].get("Retry-After") == (None if retry is None else str(retry))
    assert world.aws_text not in json.dumps(answer)


def launch(world: Any, api: Any, key: str, **body: Any) -> tuple[dict[str, Any], LaunchOutcome | None]:
    body.setdefault("launch_id", world.launch_id())
    return api.serve(world.event("POST", "/hosts", key, body))


def test_a_malformed_key_reads_nothing(world: Any) -> None:
    api = world.api(SETTINGS, hosts=world.refusing(), keys=world.refusing())
    key = world.key()
    wrong_checksum = key[:-1] + ("A" if key[-1] != "A" else "B")
    header_sets = [
        {},
        {"Authorization": f"Bearer {key}", "authorization": f"Bearer {key}"},
        {"authorization": f"Bearer {wrong_checksum}"},
        {"authorization": f"Bearer {key[:-1]}"},
        {"authorization": f"Bearer {key}x"},
    ]
    for headers in header_sets:
        for method, path in (("POST", "/hosts"), ("GET", "/hosts/web"), ("GET", "/nowhere")):
            answer = api.answer(world.event(method, path, body={"launch_id": world.launch_id()}, headers=headers))
            assert_cause(world, answer, HostCause.INVALID_KEY)


def test_a_host_key_opens_nothing_here(world: Any) -> None:
    api = world.api(SETTINGS, hosts=world.refusing())
    host_key = world.key(kind=KeyKind.HOST)
    for method, path in (("POST", "/hosts"), ("GET", "/hosts/web"), ("GET", "/hosts"), ("POST", "/hosts/web/rm")):
        answer = api.answer(world.event(method, path, host_key, {"launch_id": world.launch_id()}))
        assert_cause(world, answer, HostCause.INVALID_KEY)
    assert_cause(world, api.answer(world.event("GET", "/nowhere", world.key())), HostCause.NOT_FOUND)
    # Outside the table too: the key is refused before the route is looked up.
    assert_cause(world, api.answer(world.event("GET", "/hosts/web/connect", host_key)), HostCause.INVALID_KEY)

    for refused in (world.key(revoked=True), world.key(expires_at=world.now)):
        for method, path in (("POST", "/hosts"), ("GET", "/hosts/web")):
            answer = api.answer(world.event(method, path, refused, {"launch_id": world.launch_id()}))
            assert_cause(world, answer, HostCause.INVALID_KEY)


def test_multi_value_headers_carry_exactly_one_key(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """With multi-value headers on, the load balancer passes every value the client sent: one key is
    read, two are refused before any read, and the answer's headers come back as lists."""

    def multi_value(key: str, headers: dict[str, list[str]] | None = None) -> dict[str, Any]:
        found = world.event("GET", "/hosts/web", key)
        del found["headers"]
        found["multiValueHeaders"] = headers or {"authorization": [f"Bearer {key}"]}
        return found

    key = world.key()
    monkeypatch.setattr(handler, "from_environment", lambda: world.api(SETTINGS))
    answer = handler.handler(multi_value(key), None)
    assert "headers" not in answer
    assert answer["multiValueHeaders"] == {"Content-Type": ["application/json"], "Cache-Control": ["no-store"]}
    assert json.loads(answer["body"])["error"]["code"] == HostCause.NOT_FOUND.value

    unread = world.api(SETTINGS, hosts=world.refusing(), keys=world.refusing())
    monkeypatch.setattr(handler, "from_environment", lambda: unread)
    bearer = f"Bearer {key}"
    for headers in ({"authorization": [bearer, bearer]}, {"Authorization": [bearer], "authorization": [bearer]}):
        answer = handler.handler(multi_value(key, headers), None)
        assert answer["statusCode"] == HostCause.INVALID_KEY.status
        assert json.loads(answer["body"]) == {
            "error": {"code": HostCause.INVALID_KEY.value, "message": HostCause.INVALID_KEY.sentence}
        }
        assert answer["multiValueHeaders"]["Cache-Control"] == ["no-store"]


def test_a_throttled_key_lookup_is_busy(world: Any) -> None:
    api = world.api(SETTINGS, keys=world.throttling(world.keys, "get_item"))
    assert_cause(world, api.answer(world.event("GET", "/hosts/web", world.key())), HostCause.BUSY)


VALID_ID = "0123456789abcdef0123456789abcdef"
REFUSED_BODIES = [
    "[]",
    "{",
    "",
    {"launch_id": "XYZ"},
    {"name": "web"},
    {"launch_id": VALID_ID.upper()},
    {"launch_id": VALID_ID, "name": "Web"},
    {"launch_id": VALID_ID, "name": "self"},
    {"launch_id": VALID_ID, "name": None},
    {"launch_id": VALID_ID, "size": "huge"},
    {"launch_id": VALID_ID, "size": None},
    {"launch_id": VALID_ID, "lifetime_minutes": "30"},
    {"launch_id": VALID_ID, "lifetime_minutes": 1.5},
    {"launch_id": VALID_ID, "lifetime_minutes": True},
    {"launch_id": VALID_ID, "lifetime_minutes": 0},
    {"launch_id": VALID_ID, "lifetime_minutes": -30},
    {"launch_id": VALID_ID, "zone": "us-east-1a"},
]


def _refused(body: object) -> Any:
    """A launch with that body, against a hosts table that fails on any call."""

    def act(world: Any, api: Any, key: str) -> dict[str, Any]:
        unread = dataclasses.replace(api, hosts=world.refusing())
        answer, outcome = unread.serve(world.event("POST", "/hosts", key, body))
        assert outcome == LaunchOutcome(None, HostCause.REQUEST_REFUSED)
        return answer

    return act


def _name_taken(world: Any, api: Any, key: str) -> dict[str, Any]:
    launch(world, api, key, name="web")
    return launch(world, api, key, name="web")[0]


def _host_limit(world: Any, api: Any, key: str) -> dict[str, Any]:
    for _ in range(3):
        launch(world, api, key)
    return launch(world, api, key)[0]


def _class_limit(world: Any, api: Any, key: str) -> dict[str, Any]:
    world.open(vcpus=95)
    return launch(world, api, key)[0]


def _hosts_closed(world: Any, api: Any, key: str) -> dict[str, Any]:
    world.open(Launches.CLOSED)
    return launch(world, api, key)[0]


def _capacity(world: Any, api: Any, key: str) -> dict[str, Any]:
    world.ec2.refuse = "InsufficientInstanceCapacity"
    return launch(world, api, key)[0]


def _ec2_unknown(world: Any, api: Any, key: str) -> dict[str, Any]:
    world.ec2.refuse = "InternalError"
    return launch(world, api, key)[0]


def _throttled_table(world: Any, api: Any, key: str) -> dict[str, Any]:
    throttled = dataclasses.replace(api, hosts=world.throttling(world.hosts, "query"))
    return launch(world, throttled, key)[0]


@pytest.mark.parametrize(
    ("cause", "act"),
    [
        *((HostCause.REQUEST_REFUSED, _refused(body)) for body in REFUSED_BODIES),
        (HostCause.LIFETIME_LIMIT, lambda world, api, key: launch(world, api, key, lifetime_minutes=5)[0]),
        (HostCause.LIFETIME_LIMIT, lambda world, api, key: launch(world, api, key, lifetime_minutes=481)[0]),
        (HostCause.NAME_TAKEN, _name_taken),
        (HostCause.HOST_LIMIT, _host_limit),
        (HostCause.CLASS_LIMIT, _class_limit),
        (HostCause.HOSTS_CLOSED, _hosts_closed),
        (HostCause.CAPACITY_UNAVAILABLE, _capacity),
        (HostCause.BUSY, _ec2_unknown),
        (HostCause.BUSY, _throttled_table),
    ],
)
def test_each_cause_of_a_launch(world: Any, cause: HostCause, act: Any) -> None:
    api = world.api(SETTINGS)
    assert_cause(world, act(world, api, world.key()), cause)


def test_a_launch(world: Any) -> None:
    api = world.api(SETTINGS)
    key = world.key()
    first_id = world.launch_id()

    answer, outcome = launch(world, api, key, launch_id=first_id, name="web", lifetime_minutes=30)
    status, host = world.answered(answer)
    assert status == 200 and set(host) == HOST_FIELDS
    assert (host["name"], host["size"], host["state"], host["launch_id"]) == ("web", "small", "launching", first_id)
    assert (host["created_at"], host["ends_at"], host["latest_end"]) == (world.now, world.now + 1800, world.now + 28800)
    assert outcome == LaunchOutcome("small", None)

    transactions: list[object] = []
    client = world.hosts.meta.client
    real = client.transact_write_items
    client.transact_write_items = lambda **call: transactions.append(call) or real(**call)
    calls = len(world.ec2.calls)
    repeat, outcome = launch(world, api, key, launch_id=first_id, name="web", lifetime_minutes=30)
    assert world.answered(repeat) == (200, host)
    assert (transactions, len(world.ec2.calls), outcome) == ([], calls, LaunchOutcome(None, None))

    # A launch whose transaction landed and that EC2 refused: both facts reach the metrics.
    world.ec2.refuse = "InsufficientInstanceCapacity"
    answer, outcome = launch(world, api, key, size="medium")
    assert outcome == LaunchOutcome("medium", HostCause.CAPACITY_UNAVAILABLE)
    world.ec2.refuse = None

    # A seventh launch of one student within a minute is busy, whatever the sizes allow.
    settings = HostSettings(
        max_per_student={"small": 3, "medium": 2, "large": 1, "xlarge": 1}, retry_after_busy_seconds=7
    )
    api = world.api(settings)
    key = world.key(github_id=4343)
    for size in ("small", "small", "small", "medium", "medium", "large"):
        answer, _ = launch(world, api, key, size=size)
        world.clock.at += 5
        assert answer["statusCode"] == 200
    answer, outcome = launch(world, api, key, size="xlarge")
    assert_cause(world, answer, HostCause.BUSY, settings)
    assert outcome == LaunchOutcome(None, HostCause.BUSY)
    # A minute after the first, the student may launch again.
    world.clock.at = world.now + 60
    assert launch(world, api, key, size="xlarge")[0]["statusCode"] == 200


def test_a_repeat_of_a_launch_being_ended_is_busy(world: Any) -> None:
    api = world.api(SETTINGS)
    key = world.key()
    world.ec2.refuse = "InternalError"
    first = world.launch_id()
    launch(world, api, key, launch_id=first)
    row = world.row("h1")
    world.hosts.put_item(Item={**row.to_item(), "state": HostState.ENDING.value, "ending_since": world.now})
    world.ec2.refuse = None
    calls = len(world.ec2.calls)
    assert_cause(world, launch(world, api, key, launch_id=first)[0], HostCause.BUSY)
    assert len(world.ec2.calls) == calls


def test_a_throttled_write_of_the_instance_is_busy(world: Any) -> None:
    api = world.api(SETTINGS, hosts=world.throttling(world.hosts, "update_item"))
    key, first = world.key(), world.launch_id()
    answer, outcome = launch(world, api, key, launch_id=first, name="web")
    assert_cause(world, answer, HostCause.BUSY)
    assert outcome == LaunchOutcome("small", HostCause.BUSY)
    # The launch stays charged with no instance named, and the same launch repeated names it.
    row = world.row("web")
    assert row is not None and row.instance_id is None
    status, host = world.answered(launch(world, world.api(SETTINGS), key, launch_id=first, name="web")[0])
    assert (status, host["launch_id"], "private_address" in host) == (200, first, True)


@pytest.mark.parametrize("stage", ["write_instance", "write_next_attempt", "take_back"])
def test_any_other_error_of_the_table_reaches_the_function(
    world: Any, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """An error of the hosts table that is neither throttled nor a failed condition is not caught,
    so that the function's errors count it."""
    api = world.api(SETTINGS)
    if stage == "take_back":
        world.ec2.refuse = "InstanceLimitExceeded"
        client = world.hosts.meta.client
        transact = client.transact_write_items

        def refuse_deletes(**call: Any) -> Any:
            if any("Delete" in item for item in call["TransactItems"]):
                raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "TransactWriteItems")
            return transact(**call)

        monkeypatch.setattr(client, "transact_write_items", refuse_deletes)
    else:
        world.ec2.refuse = "InsufficientInstanceCapacity" if stage == "write_next_attempt" else None
        api = dataclasses.replace(api, hosts=world.raising(world.hosts, "AccessDeniedException", "update_item"))
    with pytest.raises(ClientError) as raised:
        launch(world, api, world.key())
    assert raised.value.response["Error"]["Code"] == "AccessDeniedException"


def test_a_request_the_sdk_refuses_reaches_the_function(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """An error the SDK raises before it sends the write of the instance is no unknown outcome: it
    is not caught, and the row is left with no instance."""
    failure = ParamValidationError(report="invalid")

    def refuse(**_: Any) -> Any:
        raise failure

    monkeypatch.setattr(world.hosts, "update_item", refuse)
    with pytest.raises(ParamValidationError) as raised:
        launch(world, world.api(SETTINGS), world.key(), name="web")
    assert raised.value is failure


def _cancelled(*reasons: str) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
            "CancellationReasons": [{"Code": reason} for reason in reasons],
        },
        "TransactWriteItems",
    )


def _cancel(
    world: Any, monkeypatch: pytest.MonkeyPatch, error: ClientError, *, deleting: bool, times: int
) -> list[int]:
    """Cancels the first `times` transactions that delete (a take-back) or do not (a launch) with
    `error`; every other reaches the table. The count of transactions sent."""
    client = world.hosts.meta.client
    transact = client.transact_write_items
    sent, cancelled = [0], [0]

    def cancel(**call: Any) -> Any:
        sent[0] += 1
        if any("Delete" in item for item in call["TransactItems"]) == deleting and cancelled[0] < times:
            cancelled[0] += 1
            raise error
        return transact(**call)

    monkeypatch.setattr(client, "transact_write_items", cancel)
    return sent


@pytest.mark.parametrize("stage", ["launch", "take_back"])
def test_a_transaction_dynamodb_refuses_reaches_the_function(
    world: Any, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """A transaction cancelled because DynamoDB refused an item, not for a condition, a conflict or a
    throttle: once the launch's steps give up on it (`begin` after its attempts, a take-back at
    once), it is not caught."""
    if stage == "take_back":
        world.ec2.refuse = "InstanceLimitExceeded"
    failure = _cancelled("None", "ValidationError", "None")
    sent = _cancel(world, monkeypatch, failure, deleting=stage == "take_back", times=ATTEMPTS)
    with pytest.raises(ClientError) as raised:
        launch(world, world.api(SETTINGS), world.key(), name="web")
    assert raised.value is failure
    assert sent[0] == (2 if stage == "take_back" else ATTEMPTS)


@pytest.mark.parametrize("reason", ["ThrottlingError", "ProvisionedThroughputExceeded"])
def test_a_throttled_transaction_is_busy(world: Any, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """A launch's transaction throttled once is tried again by `begin` and lands; throttled at every
    attempt, and a take-back throttled, the launch is `busy`."""
    api = world.api(SETTINGS)
    sent = _cancel(world, monkeypatch, _cancelled("None", reason), deleting=False, times=1)
    answer, outcome = launch(world, api, world.key(), name="once")
    assert (answer["statusCode"], outcome, sent[0]) == (200, LaunchOutcome("small", None), 2)

    sent = _cancel(world, monkeypatch, _cancelled("None", reason), deleting=False, times=ATTEMPTS)
    answer, outcome = launch(world, api, world.key(), name="always")
    assert_cause(world, answer, HostCause.BUSY)
    assert (outcome, sent[0]) == (LaunchOutcome(None, HostCause.BUSY), ATTEMPTS)

    world.ec2.refuse = "InstanceLimitExceeded"
    sent = _cancel(world, monkeypatch, _cancelled("None", reason), deleting=True, times=1)
    answer, outcome = launch(world, api, world.key(), name="back")
    assert_cause(world, answer, HostCause.BUSY)
    assert (outcome, sent[0]) == (LaunchOutcome("small", HostCause.BUSY), 2)
    assert world.row("back") is not None


def _invoked_at(world: Any) -> list[float]:
    return [at for at, _ in world.functions.calls]


def test_a_read_asks_for_one_attempt_in_five_seconds(world: Any) -> None:
    api = world.api(SETTINGS)
    key = world.key()
    first = world.launch_id()
    launched = world.answered(launch(world, api, key, launch_id=first, name="web")[0])[1]
    version = world.row("web").version
    for offset in (0, 3, 5):
        world.clock.at = world.now + offset
        assert world.answered(api.answer(world.event("GET", "/hosts/web", key))) == (200, launched)
    assert _invoked_at(world) == [world.now, world.now + 5]
    request = HostRequest(github_id=world.student, name="web", launch_id=first, action=HostAction.ENROL)
    for _, call in world.functions.calls:
        assert call["FunctionName"] == world.host_issuer and call["InvocationType"] == "Event"
        assert json.loads(call["Payload"]) == to_event(request)
    stored = world.row("web")
    assert (stored.version, stored.enrolment_asked_at) == (version, world.now + 5)

    # An invocation that fails, or a mark that cannot be written, leaves the answer as it is.
    world.clock.at = world.now + 10
    world.functions.fail = True
    assert world.answered(api.answer(world.event("GET", "/hosts/web", key))) == (200, launched)
    world.functions.fail = False
    world.clock.at = world.now + 20
    marking = dataclasses.replace(api, hosts=world.throttling(world.hosts, "update_item"))
    assert world.answered(marking.answer(world.event("GET", "/hosts/web", key))) == (200, launched)
    assert _invoked_at(world) == [world.now, world.now + 5]

    # No attempt for a host with no instance, nor for one that is ready.
    world.ec2.refuse = "InternalError"
    launch(world, api, key, name="bare")
    assert world.row("bare").instance_id is None
    world.clock.at = world.now + 30
    assert api.answer(world.event("GET", "/hosts/bare", key))["statusCode"] == 200
    ready = dataclasses.replace(
        world.row("web"), state=HostState.READY, key_hash="ab" * 32, ssh_host_key="ssh-ed25519 AAAA"
    )
    world.hosts.put_item(Item=ready.to_item())
    status, host = world.answered(api.answer(world.event("GET", "/hosts/web", key)))
    assert (status, host["state"]) == (200, "ready")
    assert _invoked_at(world) == [world.now, world.now + 5]

    # Another student's host, and a name that holds none, are not found.
    assert_cause(world, api.answer(world.event("GET", "/hosts/web", world.key(github_id=4343))), HostCause.NOT_FOUND)
    assert_cause(world, api.answer(world.event("GET", "/hosts/nothing", key)), HostCause.NOT_FOUND)


def test_one_line_per_launch(world: Any, capsys: pytest.CaptureFixture[str]) -> None:
    api = world.api(SETTINGS)
    key = world.key()
    first = world.launch_id()
    launch(world, api, key, launch_id=first, name="web")
    launch(world, api, key, size="medium")
    launch(world, api, key, launch_id=first, name="web")  # a repeat writes no instance
    world.open(Launches.CLOSED)
    launch(world, api, key)  # a refusal
    world.open()

    # Another worker writes the instance first: this request's write does not land.
    def meddle(call: dict[str, Any]) -> None:
        row = world.row("late")
        placed = dataclasses.replace(row, instance_id="i-0000ffff", private_address="10.0.9.9", zone="us-east-1a")
        world.hosts.put_item(Item=placed.to_item())

    world.ec2.meddle = meddle
    assert launch(world, api, key, name="late")[0]["statusCode"] == 200

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [set(line) for line in lines] == [LOG_FIELDS, LOG_FIELDS]
    rows = [world.row("web"), world.row("h1")]
    assert lines == [
        {
            "act": "launch",
            "alias": world.alias,
            "name": row.name,
            "size": row.size,
            "instance_id": row.instance_id,
            "private_address": row.private_address,
            "time": world.now,
        }
        for row in rows
    ]


@pytest.mark.parametrize("lands", [True, False])
def test_a_placement_whose_reply_is_lost(
    world: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], lands: bool
) -> None:
    """A write of the instance that times out: when the row read again names this request's
    instance, the launch is answered and logged once; when it names none, the timeout reaches the
    function, with no answer and no line."""
    timeout = ReadTimeoutError(endpoint_url="https://example.com")
    update = world.hosts.update_item

    def lose_reply(**call: Any) -> Any:
        if lands:
            update(**call)
        raise timeout

    monkeypatch.setattr(world.hosts, "update_item", lose_reply)
    api = world.api(SETTINGS)
    if not lands:
        with pytest.raises(ReadTimeoutError) as raised:
            launch(world, api, world.key(), name="web")
        assert raised.value is timeout
        row = world.row("web")
        assert row is not None and row.instance_id is None
        assert capsys.readouterr().out == ""
        return
    answer, outcome = launch(world, api, world.key(), name="web")
    row = world.row("web")
    assert row is not None and row.instance_id is not None
    status, host = world.answered(answer)
    assert (status, host["private_address"], outcome) == (200, row.private_address, LaunchOutcome("small", None))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(line["act"], line["instance_id"]) for line in lines] == [("launch", row.instance_id)]


def test_the_keys_table_is_only_read_item_by_item(world: Any) -> None:
    """The API reads a key and its student's generation from the keys table with GetItem, and
    every transaction it writes, a launch's and its way back, names the hosts table alone: the
    role's inventory (tests/policy/acknowledged/hosts_api.toml) gives it no more on the keys."""
    calls: list[tuple[str, dict[str, Any]]] = []
    client = world.hosts.meta.client
    assert client is world.keys.meta.client

    def record(params: dict[str, Any], model: Any, **_: Any) -> None:
        calls.append((model.name, params))

    api, key = world.api(SETTINGS), world.key()
    client.meta.events.register("before-parameter-build.dynamodb", record)
    for name in ("web", "worker"):
        assert launch(world, api, key, name=name)[0]["statusCode"] == 200
    world.ec2.refuse = "InsufficientInstanceCapacity"
    assert launch(world, api, key, name="lost")[0]["statusCode"] != 200
    world.ec2.refuse = None
    assert api.serve(world.event("GET", "/hosts", key))[0]["statusCode"] == 200

    on_keys = {operation for operation, params in calls if params.get("TableName") == world.keys.name}
    assert on_keys == {"GetItem"}
    items = [item for operation, params in calls if operation == "TransactWriteItems" for item in params["TransactItems"]]
    kinds = {kind for item in items for kind in item}
    assert {"Put", "Update", "Delete", "ConditionCheck"} <= kinds
    assert {body["TableName"] for item in items for body in item.values()} == {world.hosts.name}
