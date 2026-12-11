"""The host issuer's entry: its environment, the requests it refuses, the attempt and the revocation
it makes, and an attempt's one log line, which holds nothing of the command's output, the key's hash, the host key or an AWS
error's message."""

from __future__ import annotations

import json
import logging
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError

from rhi_common.host_requests import HostAction, HostRequest, to_event
from rhi_issuer import host_handler
from rhi_issuer.host_enrol import Attempt, Outcome
from rhi_issuer.host_revoke import RevokeOutcome

LAUNCH = "0123456789abcdef0123456789abcdef"
ENROL = to_event(HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=HostAction.ENROL))
REVOKE = to_event(HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=HostAction.REVOKE))
# Planted in the command's error stream and in every AWS error's message: it must never come back out.
PLANTED = "planted-sentinel-5c1e"


class Recorder:
    """A stand-in for a table, a client or the SDK's resource: it records every call made on it."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(name)
            return Recorder(self.calls)

        return call


@pytest.fixture
def entry(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[HostRequest], list[HostRequest]]:
    calls: list[str] = []
    attempts: list[HostRequest] = []
    revocations: list[HostRequest] = []
    for name in ("_dynamodb", "_ec2", "_ssm"):
        monkeypatch.setattr(host_handler, name, lambda name=name: calls.append(name) or Recorder(calls))

    def attempt(request: HostRequest, **_: Any) -> Attempt:
        attempts.append(request)
        return Attempt(outcome=Outcome.ENROLLED, size="small", created_at=1, launch_time=2, enrolled_at=3)

    def revoke(request: HostRequest, **_: Any) -> RevokeOutcome:
        revocations.append(request)
        return RevokeOutcome.REVOKED

    monkeypatch.setattr(host_handler, "attempt_enrolment", attempt)
    monkeypatch.setattr(host_handler, "revoke_host_key", revoke)
    for variable in host_handler.VARIABLES:
        monkeypatch.setenv(variable, "2027-06-30" if variable == host_handler.COURSE_END_VARIABLE else "name")
    return calls, attempts, revocations


def test_the_entry(
    entry: tuple[list[str], list[HostRequest], list[HostRequest]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, attempts, revocations = entry
    for variable in host_handler.VARIABLES:
        with monkeypatch.context() as absent:
            absent.delenv(variable)
            with pytest.raises(KeyError):
                host_handler.handler(ENROL, None)
    assert calls == []
    assert attempts == []

    for event in ({**ENROL, "action": "ready"}, {**ENROL, "extra": 1}, "enrol", {}, {**REVOKE, "extra": 1}):
        assert host_handler.handler(event, None)["outcome"] == "request_refused"
    # Making the clients is no read: nothing was called on a table or a client.
    assert set(calls) <= {"_dynamodb", "_ec2", "_ssm", "Table"}
    assert (attempts, revocations) == ([], [])

    answer = host_handler.handler(REVOKE, None)
    assert revocations == [HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=HostAction.REVOKE)]
    assert attempts == []
    assert answer == {"outcome": "revoked"}
    assert json.loads(json.dumps(answer)) == answer

    answer = host_handler.handler(ENROL, None)
    assert attempts == [HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=HostAction.ENROL)]
    assert len(revocations) == 1
    assert answer == {"outcome": "enrolled", "size": "small", "created_at": 1, "launch_time": 2, "enrolled_at": 3}
    assert json.loads(json.dumps(answer)) == answer


class StandInSsm:
    """Run Command: a send that is taken or fails, and an invocation that ended as scripted."""

    def __init__(self, invocation: dict[str, Any], send_error: BaseException | None = None) -> None:
        self.invocation = invocation
        self.send_error = send_error

    def send_command(self, **_: Any) -> dict[str, Any]:
        if self.send_error is not None:
            raise self.send_error
        return {"Command": {"CommandId": "00000000-0000-4000-8000-000000000001"}}

    def get_command_invocation(self, **_: Any) -> dict[str, Any]:
        return self.invocation


def test_nothing_identifying_is_logged(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # The function's environment names the world's tables; its clients are the stand-ins.
    monkeypatch.setattr(host_handler, "_dynamodb", lambda: boto3.resource("dynamodb"))
    monkeypatch.setattr(host_handler, "_ec2", lambda: world.ec2)
    variables = (world.hosts.name, world.keys.name, world.roster.name, world.DOCUMENT, world.COURSE_END.isoformat())
    for variable, value in zip(host_handler.VARIABLES, variables, strict=True):
        monkeypatch.setenv(variable, value)
    monkeypatch.setattr(host_handler.SystemAttemptClock, "wall", lambda _: float(world.NOW))
    output = f"{world.HASH}\n{world.HOST_KEY}\n"
    succeeded = {"Status": "Success", "StandardOutputContent": output, "StandardErrorContent": PLANTED}
    failed = {"Status": "Failed", "StatusDetails": "Failed", "ResponseCode": 1, "StandardOutputContent": output}
    refused = ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": PLANTED}}, "DescribeInstances")
    denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": PLANTED}}, "SendCommand")

    lines = []
    for ssm, ec2_error, outcome in (
        (StandInSsm(failed), refused, "other"),
        (StandInSsm(failed, denied), None, "send_failed"),
        (StandInSsm(failed), None, "script_failed"),
        (StandInSsm(succeeded), None, "enrolled"),
    ):
        world.put_row()
        world.ec2.error = ec2_error
        monkeypatch.setattr(host_handler, "_ssm", lambda ssm=ssm: ssm)
        caplog.clear()
        assert host_handler.handler(ENROL, None)["outcome"] == outcome
        ours = [r for r in caplog.records if r.name.startswith("rhi_issuer")]
        # One line for the attempt, none of the command function's, and none of the SDK's reads and writes.
        assert [r.name for r in ours] == ["rhi_issuer.host_enrol"]
        operations = ("GetItem", "TransactWriteItems", "UpdateItem")
        assert not [r for r in caplog.records if any(operation in r.getMessage() for operation in operations)]
        line = json.loads(ours[0].getMessage())
        lines.append(line)
        assert line["outcome"] == outcome
        assert (line["alias"], line["name"], line["size"]) == (world.OTTER.alias, "h1", "small")
        assert (line["instance_id"], line["private_address"], line["time"]) == (
            world.INSTANCE,
            world.ADDRESS,
            world.NOW,
        )
        codes = ("UnauthorizedOperation", "AccessDeniedException")
        for secret in (PLANTED, world.HASH, world.HOST_KEY, world.HOST_KEY.split()[1], *codes):
            assert secret not in caplog.text
    # An AWS error is named by its class alone, the one raised to a send included.
    assert [line.get("error") for line in lines] == ["ClientError", "ClientError", None, None]
    assert world.row()["state"] == "ready"
