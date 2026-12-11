"""The host issuer's command to a host: the send, the note on the row, the wait, and the two lines
read as the spikes read them.

The hosts table is one that moto creates with the schema of `rhi_common.tables`. Run Command is a
stand-in that plays scripted invocations, and the clock is one that moves only when slept.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import boto3
import pytest
from botocore import UNSIGNED
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.exceptions import ClientError
from moto import mock_aws

import hosts_fixture
from rhi_common.host_records import HostRow, HostState
from rhi_common.host_settings import SIZE_NAMES
from rhi_common.tables import HOSTS_PARTITION_KEY, HOSTS_SORT_KEY
from rhi_issuer import host_command
from rhi_issuer.host_command import (
    POLL_SECONDS,
    WAIT_SECONDS,
    EnrolCause,
    Enrolled,
    SystemClock,
    run_host_command,
)

NOW = 1_800_000_000
INSTANCE = "i-1234567890abcdef0"
DOCUMENT = "rhi-host-enrol"
# Planted in every output, error stream and AWS error message: it must never come back out.
PLANTED = "planted-sentinel-7f3a"
HASH = "ab" * 32
KEY = "ssh-ed25519 " + base64.b64encode((11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4) + bytes(range(32))).decode(
    "ascii"
)
VALID = f"{HASH}\n{KEY}\n"


def ended(status: str, details: str = "", code: int = -1, output: str = "", error: str = PLANTED) -> dict[str, Any]:
    return {
        "Status": status,
        "StatusDetails": details,
        "ResponseCode": code,
        "StandardOutputContent": output,
        "StandardErrorContent": error,
    }


def aws_error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": PLANTED}}, operation)


NOT_SHOWN = aws_error("InvocationDoesNotExist", "GetCommandInvocation")
IN_PROGRESS = {"Status": "InProgress", "StatusDetails": "InProgress", "ResponseCode": -1}


class Clock:
    def __init__(self, oversleep: float = 0.0) -> None:
        self.time = 0.0
        self.oversleep = oversleep

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds + self.oversleep


class RunCommand:
    """A stand-in for Run Command: each command's reads in order, the last one repeated."""

    def __init__(self, reads: dict[str, list[Any]], sends: list[Any] | None = None) -> None:
        self.reads = reads
        self.sends = list(sends or [])
        self.sent: list[dict[str, Any]] = []
        self.read: list[str] = []
        self.on_send: Callable[[], None] = lambda: None

    def send_command(self, **request: Any) -> dict[str, Any]:
        self.sent.append(request)
        answer = self.sends.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        self.on_send()
        return {"Command": {"CommandId": answer}}

    def get_command_invocation(self, *, CommandId: str, InstanceId: str) -> dict[str, Any]:
        assert InstanceId == INSTANCE
        self.read.append(CommandId)
        reads = self.reads[CommandId]
        answer = reads.pop(0) if len(reads) > 1 else reads[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        keys = (HOSTS_PARTITION_KEY, HOSTS_SORT_KEY)
        yield boto3.resource("dynamodb").create_table(
            TableName=f"hosts-{secrets.token_hex(4)}",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": k.name, "AttributeType": k.type.value} for k in keys],
            KeySchema=[
                {"AttributeName": HOSTS_PARTITION_KEY.name, "KeyType": "HASH"},
                {"AttributeName": HOSTS_SORT_KEY.name, "KeyType": "RANGE"},
            ],
        )


def put_row(table: Any, command: str | None = None) -> HostRow:
    row = HostRow(
        github_id=4242,
        name="h1",
        alias="otter",
        launch_id="launch-1",
        size=SIZE_NAMES[0],
        state=HostState.LAUNCHING,
        version=3,
        created_at=NOW,
        ends_at=NOW + 3600,
        latest_end=NOW + 8 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        instance_id=INSTANCE,
        private_address="10.0.0.10",
        zone="us-east-1a",
        generation=0,
        enrolment_command=command,
        enrolment_asked_at=NOW,
        key_hash=None,
        ssh_host_key=None,
        ending_since=None,
        unseen_since=None,
        expires_at=NOW + 86400,
    )
    table.put_item(Item=row.to_item())
    return row


def stored(table: Any, row: HostRow) -> HostRow:
    return HostRow.from_item(table.get_item(Key=row.key(), ConsistentRead=True)["Item"])


def test_a_first_send_notes_its_command_without_raising_the_version(table: Any) -> None:
    row = put_row(table)
    clock = Clock()
    ssm = RunCommand({"cmd-1": [NOT_SHOWN, IN_PROGRESS, ended("Success", "Success", 0, VALID)]}, ["cmd-1"])

    assert run_host_command(row, table, ssm, clock, DOCUMENT) == Enrolled(HASH, KEY)
    assert ssm.sent == [{"DocumentName": DOCUMENT, "InstanceIds": [INSTANCE]}]
    after = stored(table, row)
    assert after.enrolment_command == "cmd-1"
    assert after == replace(row, enrolment_command="cmd-1")
    assert clock.time == 2.0


def test_an_attempt_waits_at_most_five_seconds_reading_every_second(table: Any) -> None:
    row = put_row(table)
    clock = Clock()
    ssm = RunCommand({"cmd-1": [IN_PROGRESS]}, ["cmd-1"])

    assert run_host_command(row, table, ssm, clock, DOCUMENT) is EnrolCause.NO_RESULT
    assert clock.time <= WAIT_SECONDS
    assert len(ssm.read) == int(WAIT_SECONDS / POLL_SECONDS)

    # A pause that overruns the wait starts no read after it.
    ssm = RunCommand({"cmd-1": [IN_PROGRESS]}, ["cmd-1"])
    assert run_host_command(row, table, ssm, Clock(oversleep=WAIT_SECONDS), DOCUMENT) is EnrolCause.NO_RESULT
    assert len(ssm.read) == 1


def test_a_read_that_does_not_answer_is_not_waited_for_past_the_wait(table: Any) -> None:
    release = threading.Event()

    class Stuck(RunCommand):
        def get_command_invocation(self, *, CommandId: str, InstanceId: str) -> dict[str, Any]:
            if len(self.read) == int(WAIT_SECONDS / POLL_SECONDS) - 1:
                release.wait(30)
            return super().get_command_invocation(CommandId=CommandId, InstanceId=InstanceId)

    # The last read starts one second before the end of the wait, and never answers in time.
    ssm = Stuck(
        {"cmd-1": [NOT_SHOWN, NOT_SHOWN, NOT_SHOWN, NOT_SHOWN, ended("Success", "Success", 0, VALID)]}, ["cmd-1"]
    )
    began = time.monotonic()
    try:
        assert run_host_command(put_row(table), table, ssm, Clock(), DOCUMENT) is EnrolCause.NO_RESULT
    finally:
        release.set()
    assert time.monotonic() - began < POLL_SECONDS + 1


def test_a_read_whose_worker_starts_after_the_wait_never_reaches_run_command(
    table: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = put_row(table, command="cmd-0")
    ssm = RunCommand({"cmd-0": [IN_PROGRESS]})
    release = threading.Event()
    workers: list[threading.Thread] = []
    start = threading.Thread.start

    def late_start(worker: threading.Thread) -> None:
        run = worker.run

        def late_run() -> None:
            if release.wait(30):
                run()

        worker.run = late_run
        workers.append(worker)
        start(worker)

    # A real clock over a short wait: the worker is held until the attempt has given up on it.
    monkeypatch.setattr(host_command, "WAIT_SECONDS", 0.3)
    monkeypatch.setattr(host_command, "POLL_SECONDS", 0.1)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", late_start)
        result = run_host_command(row, table, ssm, SystemClock(), DOCUMENT)
    release.set()
    for worker in workers:
        worker.join(5)

    assert result is EnrolCause.NO_RESULT
    assert workers
    assert not any(worker.is_alive() for worker in workers)
    assert ssm.read == []


@pytest.mark.parametrize("end", [ended("Success", "Success", 0, VALID), ended("Failed", "Failed", 1)])
def test_an_end_that_answers_after_the_wait_is_no_result(table: Any, end: dict[str, Any]) -> None:
    clock = Clock()

    class Late(RunCommand):
        def get_command_invocation(self, *, CommandId: str, InstanceId: str) -> dict[str, Any]:
            clock.sleep(WAIT_SECONDS + POLL_SECONDS)
            return super().get_command_invocation(CommandId=CommandId, InstanceId=InstanceId)

    row = put_row(table, command="cmd-0")
    ssm = Late({"cmd-0": [end]}, ["cmd-1"])

    assert run_host_command(row, table, ssm, clock, DOCUMENT) is EnrolCause.NO_RESULT
    assert ssm.sent == []
    assert stored(table, row) == row


def sdk_ssm(replies: list[tuple[int, dict[str, Any]]], sent: list[str]) -> Any:
    """A client of the SDK, with its retries on, whose requests never leave the process: each is
    answered by the next reply."""
    ssm = boto3.session.Session().client(
        "ssm",
        region_name="us-east-1",
        endpoint_url="https://ssm.example.com",
        config=Config(signature_version=UNSIGNED, retries={"mode": "standard", "total_max_attempts": 3}),
    )

    def answer(request: Any, **_: Any) -> AWSResponse:
        sent.append(request.headers["X-Amz-Target"].decode().split(".")[-1])
        status, body = replies.pop(0) if len(replies) > 1 else replies[0]
        raw = type("Raw", (), {"stream": lambda self, **_: iter([json.dumps(body).encode()])})()
        return AWSResponse("https://ssm.example.com", status, {}, raw)

    ssm.meta.events.register("before-send.ssm", answer)
    return ssm


def test_the_sdk_sends_each_call_once_and_logs_no_body(table: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    lost = (500, {"__type": "InternalServerError", "message": PLANTED})
    sent: list[str] = []
    # A send whose answer is lost is not sent again by the SDK: it may be a command already.
    assert run_host_command(put_row(table), table, sdk_ssm([lost], sent), Clock(), DOCUMENT) is EnrolCause.SEND_FAILED
    assert sent == ["SendCommand"]

    # A read that fails is read again only after the second between reads.
    sent.clear()
    success = {**ended("Success", "Success", 0, VALID), "StandardErrorContent": PLANTED}
    # The SDK checks a command ID's length: 36 characters, as Run Command gives them.
    replies = [(200, {"Command": {"CommandId": "00000000-0000-4000-8000-000000000001"}}), lost, (200, success)]
    clock = Clock()
    assert run_host_command(put_row(table), table, sdk_ssm(replies, sent), clock, DOCUMENT) == Enrolled(HASH, KEY)
    assert sent == ["SendCommand", "GetCommandInvocation", "GetCommandInvocation"]
    assert clock.time == POLL_SECONDS
    assert PLANTED not in caplog.text
    assert HASH not in caplog.text


@pytest.mark.parametrize(
    "rival",
    [
        {"enrolment_command": "cmd-rival"},
        {"launch_id": "launch-2"},
        {"instance_id": "i-0abcdef1234567890"},
        {"state": HostState.ENDING.value, "ending_since": NOW},
    ],
)
def test_a_note_whose_condition_fails_still_waits_for_its_command(table: Any, rival: dict[str, Any]) -> None:
    row = put_row(table)
    ssm = RunCommand({"cmd-1": [NOT_SHOWN, ended("Success", "Success", 0, VALID)]}, ["cmd-1"])
    changed = {**row.to_item(), **rival}
    ssm.on_send = lambda: table.put_item(Item=changed)

    assert run_host_command(row, table, ssm, Clock(), DOCUMENT) == Enrolled(HASH, KEY)
    assert ssm.read == ["cmd-1", "cmd-1"]
    assert table.get_item(Key=row.key(), ConsistentRead=True)["Item"] == changed


@pytest.mark.parametrize(
    ("first", "sent_again", "result"),
    [
        ([IN_PROGRESS], False, EnrolCause.NO_RESULT),
        ([NOT_SHOWN], False, EnrolCause.NO_RESULT),
        ([ended("Failed", "Undeliverable")], True, Enrolled(HASH, KEY)),
        ([ended("Failed", "Delivery Timed Out")], True, Enrolled(HASH, KEY)),
        ([ended("TimedOut", "Execution Timed Out", 1)], True, Enrolled(HASH, KEY)),
        ([ended("Failed", "Failed", 2)], True, Enrolled(HASH, KEY)),
        ([ended("Success", "Success", 0, VALID)], False, Enrolled(HASH, KEY)),
        ([ended("Cancelled", "Cancelled")], False, EnrolCause.CANCELLED),
        # A failure whose details say something else is no script's failure, and is not sent again.
        ([ended("Failed", "Something Else", 2)], False, EnrolCause.OTHER),
    ],
)
def test_a_later_attempt_reads_its_command_first(
    table: Any, first: list[Any], sent_again: bool, result: Enrolled | EnrolCause
) -> None:
    row = put_row(table, "cmd-old")
    ssm = RunCommand({"cmd-old": first, "cmd-new": [ended("Success", "Success", 0, VALID)]}, ["cmd-new"])

    assert run_host_command(row, table, ssm, Clock(), DOCUMENT) == result
    assert ssm.read[0] == "cmd-old"
    assert len(ssm.sent) == int(sent_again)
    after = stored(table, row)
    assert after.enrolment_command == ("cmd-new" if sent_again else "cmd-old")
    assert after.version == row.version


def test_the_send_is_refused_or_fails_by_its_cause(table: Any) -> None:
    row = put_row(table)
    for error, cause in (
        (aws_error("InvalidInstanceId", "SendCommand"), EnrolCause.SEND_REFUSED),
        (aws_error("ThrottlingException", "SendCommand"), EnrolCause.SEND_FAILED),
        (ValueError(PLANTED), EnrolCause.SEND_FAILED),
    ):
        assert run_host_command(row, table, RunCommand({}, [error]), Clock(), DOCUMENT) is cause
    assert stored(table, row).enrolment_command is None


def test_nothing_returned_raised_or_logged_holds_the_output_or_an_aws_message(
    table: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    row = put_row(table)
    read_error = aws_error("InternalServerError", "GetCommandInvocation")
    cases = [
        RunCommand({"cmd-1": [read_error, ended("Success", "Success", 0, f"{PLANTED}\n")]}, ["cmd-1"]),
        RunCommand({"cmd-1": [ended("Failed", "Failed", 1, PLANTED)]}, ["cmd-1"]),
        RunCommand({"cmd-1": [ended("Failed", PLANTED, 1)]}, ["cmd-1"]),
        RunCommand({"cmd-1": [read_error]}, ["cmd-1"]),
        RunCommand({}, [aws_error("InvalidInstanceId", "SendCommand")]),
        RunCommand({}, [RuntimeError(PLANTED)]),
    ]
    results = [run_host_command(row, table, ssm, Clock(), DOCUMENT) for ssm in cases]
    # A note that fails its condition logs that it did, and nothing of DynamoDB's message.
    put_row(table, "cmd-rival")
    ssm = RunCommand({"cmd-2": [ended("Success", "Success", 0, VALID)]}, ["cmd-2"])
    results.append(run_host_command(row, table, ssm, Clock(), DOCUMENT))
    assert stored(table, row).enrolment_command == "cmd-rival"
    with pytest.raises(ValueError, match="launching") as refused:
        unplaced = replace(row, instance_id=None, private_address=None, zone=None)
        run_host_command(unplaced, table, RunCommand({}, []), Clock(), DOCUMENT)

    # A note that fails otherwise is named by its class, not by the code the service gave it.
    class Unavailable:
        def update_item(self, **_: Any) -> None:
            raise aws_error("ServiceUnavailable", "UpdateItem")

    ssm = RunCommand({"cmd-3": [ended("Cancelled", "Cancelled")]}, ["cmd-3"])
    results.append(run_host_command(row, Unavailable(), ssm, Clock(), DOCUMENT))
    assert "ServiceUnavailable" not in caplog.text

    assert all(isinstance(result, EnrolCause) for result in results[:-2])
    assert caplog.records
    shown = [repr(result) for result in results] + [str(refused.value)]
    shown += [record.getMessage() for record in caplog.records]
    assert not [text for text in shown if PLANTED in text]


# One table of standard outputs, given to this reading and to the spikes'.
OUTPUTS = {
    "the two lines": VALID,
    "one line": f"{HASH}\n",
    "three lines": f"{VALID}{HASH}\n",
    "a hash of 63 characters": f"{HASH[:63]}\n{KEY}\n",
    "a hash in upper case": f"{HASH.upper()}\n{KEY}\n",
    "a key of another type": f"{HASH}\nssh-rsa {KEY.split()[1]}\n",
    "a key with a comment": f"{HASH}\n{KEY} comment\n",
    "no last newline": f"{HASH}\n{KEY}",
    "carriage returns": f"{HASH}\r\n{KEY}\r\n",
    "a body of the wrong length": f"{HASH}\nssh-ed25519 {base64.b64encode(b'short').decode()}\n",
    "empty": "",
    "absent": None,
}


@pytest.mark.parametrize("output", OUTPUTS.values(), ids=OUTPUTS.keys())
def test_the_two_lines_agree_with_the_spikes(table: Any, output: str | None) -> None:
    invocation = ended("Success", "Success", 0)
    invocation["StandardOutputContent"] = output
    ssm = RunCommand({"cmd-1": [invocation]}, ["cmd-1"])
    ours = run_host_command(put_row(table), table, ssm, Clock(), DOCUMENT)

    theirs = hosts_fixture.two_lines(output)
    assert (ours == Enrolled(*theirs)) if theirs else (ours == hosts_fixture.EnrolCause.MALFORMED.value)
    assert (theirs is not None) == (output == VALID)


@pytest.mark.parametrize(
    "invocation",
    [
        ended("Failed", "Undeliverable"),
        ended("TimedOut", "DeliveryTimedOut"),
        ended("TimedOut", "Execution Timed Out", 1),
        ended("Cancelled", "Canceled"),
        ended("Cancelled", ""),
        ended("Failed", "Failed", 3),
        ended("Failed", "", 3),
        ended("Failed", "Failed", -1),
        ended("Failed", "Something Else", 3),
        ended("TimedOut", ""),
    ],
)
def test_the_ends_agree_with_the_spikes(table: Any, invocation: dict[str, Any]) -> None:
    ssm = RunCommand({"cmd-1": [invocation]}, ["cmd-1"])
    ours = run_host_command(put_row(table), table, ssm, Clock(), DOCUMENT)

    assert ours == hosts_fixture.cause_of(invocation).value
