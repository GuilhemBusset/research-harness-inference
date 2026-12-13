"""The hosts API's route `connect` (`rhi_hosts.api`, `rhi_hosts.connect`): the student's key pushed
for `ubuntu`, one session started with the stack's document and its address signed with the
credentials that started it, against moto's tables and the stand-ins of EC2 Instance Connect and
Systems Manager of tests/unit/hosts/conftest.py, with no AWS credentials and no network."""

from __future__ import annotations

import base64
import datetime
import json
import secrets
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from botocore.exceptions import ClientError

from rhi_common.host_causes import HostCause
from rhi_common.host_records import HostRow, HostState
from rhi_common.keys import key_hash
from rhi_common.students import KeyKind
from rhi_hosts import connect
from rhi_hosts.api import host_body

ED25519 = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)


def ssh_key(blob: bytes | None = None) -> str:
    return "ssh-ed25519 " + base64.b64encode(ED25519 + secrets.token_bytes(32) if blob is None else blob).decode()


def put(world: Any, name: str = "web", *, github_id: int | None = None, state: HostState = HostState.READY) -> HostRow:
    """A row stored in the hosts table, placed, launched a minute ago for an hour."""
    row = HostRow(
        github_id=world.student if github_id is None else github_id,
        name=name,
        alias=world.alias,
        launch_id=world.launch_id(),
        size="small",
        state=state,
        version=3,
        created_at=world.now - 60,
        ends_at=world.now + 3600,
        latest_end=world.now + 8 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet=world.zones[0][1],
        instance_id="i-0000abcd",
        private_address="10.0.0.7",
        zone=world.zones[0][0],
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=None if state is HostState.LAUNCHING else "ab" * 32,
        ssh_host_key=None if state is HostState.LAUNCHING else ssh_key(),
        ending_since=world.now - 30 if state is HostState.ENDING else None,
        unseen_since=None,
        expires_at=world.now + 10**7,
    )
    world.hosts.put_item(Item=row.to_item())
    return row


def connecting(world: Any, api: Any, key: str, name: str = "web", body: object = None) -> dict[str, Any]:
    body = {"public_key": ssh_key()} if body is None else body
    return api.answer(world.event("POST", f"/hosts/{name}/connect", key, body))


def refused(answer: dict[str, Any], cause: HostCause) -> bool:
    return answer["statusCode"] == cause.status and json.loads(answer["body"])["error"]["code"] == cause.value


class Writes:
    """The hosts table, every write refused."""

    def __init__(self, table: Any) -> None:
        self._table = table

    def __getattr__(self, name: str) -> Any:
        if name in {"put_item", "update_item", "delete_item", "batch_writer"}:
            raise AssertionError(f"the hosts table was written: {name}")
        return getattr(self._table, name)


# A fixed key for the bodies below, so that every worker collects the same tests.
FIXED = ssh_key(ED25519 + bytes(range(32)))


@pytest.mark.parametrize(
    "body",
    [
        {"public_key": "ssh-rsa " + base64.b64encode((7).to_bytes(4) + b"ssh-rsa" + bytes(40)).decode()},
        {"public_key": FIXED + " student@example.com"},
        {"public_key": FIXED, "user": "root"},
        {"public_key": ssh_key((11).to_bytes(4) + b"ssh-ed448x" + (32).to_bytes(4) + bytes(32))},
        {"public_key": ssh_key(ED25519[:-4] + (31).to_bytes(4) + bytes(31))},
        {"public_key": ssh_key(ED25519 + bytes(33))},
        {"public_key": 7},
        {},
        [FIXED],
        "not json",
        json.dumps(FIXED),
    ],
)
def test_any_other_body_is_refused_before_any_read(world: Any, body: object) -> None:
    put(world)
    key = world.key()
    answer = connecting(world, world.api(hosts=world.refusing()), key, body=body)
    assert refused(answer, HostCause.REQUEST_REFUSED)
    assert world.connect.calls == world.connect.reads == []


def test_a_member_named_twice_is_refused_before_any_read(world: Any) -> None:
    put(world)
    body = '{"public_key": "invalid", "public_key": ' + json.dumps(FIXED) + "}"
    answer = connecting(world, world.api(hosts=world.refusing()), world.key(), body=body)
    assert refused(answer, HostCause.REQUEST_REFUSED)
    assert world.connect.calls == world.connect.reads == []


def test_a_key_not_pushed_starts_no_session(world: Any, capsys: pytest.CaptureFixture[str]) -> None:
    put(world)
    api, key = world.api(hosts=Writes(world.hosts)), world.key()
    world.connect.pushed = False
    with pytest.raises(connect.NotPushed):
        connecting(world, api, key)
    assert [operation for operation, _ in world.connect.calls] == ["SendSSHPublicKey"]
    assert world.connect.started == [] and capsys.readouterr().out == ""


def test_a_host_key_does_not_open_it(world: Any) -> None:
    row = put(world)
    answer = connecting(world, world.api(hosts=world.refusing()), world.key(kind=KeyKind.HOST, launch=row.launch_id))
    assert refused(answer, HostCause.INVALID_KEY)
    assert world.connect.calls == []


def test_a_host_it_cannot_connect_to(world: Any) -> None:
    api, key = world.api(), world.key()
    put(world, "theirs", github_id=world.student + 1)
    put(world, "starting", state=HostState.LAUNCHING)
    put(world, "ending", state=HostState.ENDING)
    put(world, "late")
    for name in ("theirs", "unknown"):
        assert refused(connecting(world, api, key, name), HostCause.NOT_FOUND)
    world.clock.at = world.now + 3600
    for name in ("starting", "ending", "late"):
        answer = connecting(world, api, key, name)
        assert refused(answer, HostCause.NOT_READY)
        assert answer["headers"]["Retry-After"] == "5"
    assert world.connect.calls == world.connect.reads == []


def test_a_ready_host_is_handed_over(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    at = datetime.datetime(2027, 3, 1, 12, 0, tzinfo=datetime.UTC)
    monkeypatch.setattr("botocore.auth.get_current_datetime", lambda: at)
    row, key, public = put(world), world.key(), ssh_key()
    before = world.hosts.get_item(Key=row.key(), ConsistentRead=True)["Item"]
    answer = connecting(world, world.api(hosts=Writes(world.hosts)), key, body={"public_key": public})

    assert world.connect.calls == [
        ("SendSSHPublicKey", {"InstanceId": row.instance_id, "InstanceOSUser": "ubuntu", "SSHPublicKey": public}),
        ("StartSession", {"Target": row.instance_id, "DocumentName": "rhi-host-ssh"}),
    ]
    status, body = world.answered(answer)
    started = world.connect.started[0]
    assert status == 200
    assert body == {
        **host_body(row),
        "ssh_host_key": row.ssh_host_key,
        "session": {
            "SessionId": started["SessionId"],
            "StreamUrl": body["session"]["StreamUrl"],
            "TokenValue": started["TokenValue"],
        },
        "region": world.region,
    }
    assert world.hosts.get_item(Key=row.key(), ConsistentRead=True)["Item"] == before

    # One reading of the credentials made the session's client and signed its address.
    assert world.connect.made == world.connect.reads and len(world.connect.reads) == 1
    owner = world.connect.reads[0]
    address = urlsplit(body["session"]["StreamUrl"])
    query = {name: values[0] for name, values in parse_qs(address.query).items()}
    assert address._replace(query="").geturl() == urlsplit(started["StreamUrl"])._replace(query="").geturl()
    assert query["role"] == "publish_subscribe"
    assert query["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"
    assert query["X-Amz-Credential"] == f"{owner.access_key}/20270301/{world.region}/ssmmessages/aws4_request"
    assert (query["X-Amz-Date"], query["X-Amz-Expires"]) == ("20270301T120000Z", "60")
    assert query["X-Amz-Security-Token"] == owner.token
    # The signature is the one those credentials' secret gives the started address, and no other.
    request = AWSRequest(method="GET", url=started["StreamUrl"])
    SigV4QueryAuth(Credentials(*owner), "ssmmessages", world.region, expires=60).add_auth(request)
    assert body["session"]["StreamUrl"] == request.url


@pytest.mark.parametrize("operation", ["SendSSHPublicKey", "StartSession"])
def test_a_throttled_call_is_busy_and_another_error_is_raised(world: Any, operation: str) -> None:
    put(world)
    api, key = world.api(hosts=Writes(world.hosts)), world.key()
    world.connect.refuse = {operation: "ThrottlingException"}
    answer = connecting(world, api, key)
    assert refused(answer, HostCause.BUSY)
    assert answer["headers"]["Retry-After"] == str(api.settings.retry_after_busy_seconds)
    world.connect.refuse = {operation: "AccessDeniedException"}
    with pytest.raises(ClientError):
        connecting(world, api, key)


def test_one_line_per_session_started_and_no_secret_anywhere(
    world: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, key = world.api(), world.key()
    row, public = put(world), ssh_key()
    first = connecting(world, api, key, body={"public_key": public})
    answers = [api.answer(world.event("GET", path, key)) for path in ("/hosts", "/hosts/web")]
    connecting(world, api, key, "unknown")
    world.connect.refuse = {"StartSession": "ThrottlingException"}
    answers.append(connecting(world, api, key))
    world.connect.refuse = {"SendSSHPublicKey": "AccessDeniedException"}
    with pytest.raises(ClientError) as denied:
        connecting(world, api, key)
    world.connect.refuse = {}
    # A session whose address then fails to sign was started all the same: it is logged.
    monkeypatch.setattr(connect, "signed", lambda *_: (_ for _ in ()).throw(ValueError("unsigned")))
    with pytest.raises(ValueError) as unsigned:
        connecting(world, api, key)

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    line = {
        "act": "connect",
        "alias": world.alias,
        "name": "web",
        "size": "small",
        "instance_id": row.instance_id,
        "private_address": row.private_address,
        "time": world.now,
    }
    assert lines == [line, line] and len(world.connect.started) == 2

    sessions = [value for each in world.connect.started for value in each.values()]
    signed = json.loads(first["body"])["session"]["StreamUrl"]
    secret = [*sessions, signed, public, public.split()[1], key, key_hash(key)]
    texts = [json.dumps(lines), *(str(error.value) + repr(error.value) for error in (denied, unsigned))]
    for text in texts:
        assert not any(value in text for value in [*secret, row.launch_id, str(world.student)])
    # The other routes' answers still give the host's launch ID, and nothing of a session.
    for answer in answers:
        assert not any(value in answer["body"] for value in secret)
    assert all(row.launch_id in answer["body"] for answer in answers[:2])
