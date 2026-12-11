"""The host issuer's enrolment attempt: steps 1 and 2, the command's causes, and the transaction of
step 5, against the tables of `conftest.World` with stand-ins for EC2 and for the command."""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import replace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from rhi_common.host_records import HostRow, HostState
from rhi_common.host_requests import HostAction, HostRequest
from rhi_common.host_settings import LATEST_END
from rhi_common.students import KeyKind, RevocationGeneration, StudentKey
from rhi_issuer import host_command
from rhi_issuer.host_command import EnrolCause
from rhi_issuer.host_enrol import Outcome, attempt_enrolment
from rhi_issuer.mint import host_expiry

EIGHT_HOURS = LATEST_END.total_seconds()


def _row(world: Any) -> HostRow:
    item = world.row()
    assert item is not None
    return HostRow.from_item(item)


STEPS = {
    "row absent": ("none", {}, {}, Outcome.NOT_LAUNCHING),
    "row of another launch": ("other launch", {}, {}, Outcome.NOT_LAUNCHING),
    "row ready": ("row", {"state": HostState.READY, "key_hash": "cd" * 32, "ssh_host_key": "k"}, {}, "not_launching"),
    "row with no instance": ("row", {"instance_id": None, "private_address": None, "zone": None}, {}, "not_launching"),
    "row past its latest end": ("row", {"latest_end": 1_800_000_000}, {}, Outcome.NOT_LAUNCHING),
    "tag of another launch": ("row", {}, {"launch": "fedcba9876543210fedcba9876543210"}, "instance_refused"),
    "instance not running": ("row", {}, {"state": "pending"}, Outcome.INSTANCE_REFUSED),
    "launched eight hours ago": ("row", {}, {"age": EIGHT_HOURS}, Outcome.INSTANCE_REFUSED),
    "instance not listed": ("unlisted", {}, {}, Outcome.INSTANCE_REFUSED),
}


@pytest.mark.parametrize("case", list(STEPS))
def test_the_steps(world: Any, case: str) -> None:
    put, row_changes, instance_changes, outcome = STEPS[case]
    if put in ("row", "unlisted"):
        world.put_row(world.launching_row(**row_changes))
    if put == "other launch":
        world.put_row(world.launching_row(launch_id=world.OTHER_LAUNCH))
    world.ec2.instances = [] if put == "unlisted" else [world.instance(**instance_changes)]
    before = world.items()

    attempt = world.attempt()

    assert attempt.outcome == outcome
    assert world.command.calls == []
    assert world.items() == before
    # A row of another launch is not the row asked for: nothing of it is returned.
    assert (attempt.size is None) == (put in ("none", "other launch"))
    assert attempt.enrolled_at is None


def test_an_instance_launched_just_under_eight_hours_ago_passes_step_2(world: Any) -> None:
    world.put_row()
    world.ec2.instances = [world.instance(age=EIGHT_HOURS - 1)]
    assert world.attempt().outcome is Outcome.ENROLLED


@pytest.mark.parametrize("cause", list(EnrolCause))
def test_a_cause_of_the_command_is_the_outcome_and_writes_nothing(world: Any, cause: EnrolCause) -> None:
    row = world.put_row()
    world.command.result = cause
    before = world.items()
    attempt = world.attempt()
    assert attempt.outcome == cause.value
    assert world.command.calls == [(row, world.DOCUMENT)]
    assert world.items() == before


def _enrolled(world: Any) -> None:
    # A latest end after the instance's eighth hour, so that the launch time step 2 read decides the expiry.
    row = world.put_row(world.launching_row(latest_end=world.NOW + 29_000))
    attempt = world.attempt()

    assert attempt.outcome is Outcome.ENROLLED
    launched = int(world.instance()["LaunchTime"].timestamp())
    assert (attempt.size, attempt.created_at) == (row.size, row.created_at)
    assert (attempt.launch_time, attempt.enrolled_at) == (launched, world.NOW)
    [key] = world.stored_keys()
    assert key == StudentKey(
        key_hash=world.HASH,
        github_id=world.OTTER.github_id,
        alias=world.OTTER.alias,
        installation=None,
        issued_at=world.NOW,
        expires_at=host_expiry(row.latest_end, launched, world.COURSE_END),
        revoked_at=None,
        concurrency_limit=world.OTTER.concurrency_limit,
        kind=KeyKind.HOST,
        launch_id=row.launch_id,
    )
    assert key.expires_at == launched + 8 * 3600 < row.latest_end
    assert _row(world) == replace(
        row, state=HostState.READY, key_hash=world.HASH, ssh_host_key=world.HOST_KEY, version=row.version + 1
    )

    # A host that is ready is never enrolled again.
    before = world.items()
    world.command.calls.clear()
    assert world.attempt().outcome is Outcome.NOT_LAUNCHING
    assert world.command.calls == []
    assert world.items() == before


def _off_roster(world: Any) -> None:
    world.roster.delete_item(Key={"github_id": world.OTTER.github_id})


def _back_on_roster(world: Any) -> None:
    # Removed and put back while the command ran: not the entry read, so the condition fails.
    world.roster.put_item(Item=replace(world.OTTER, added_at=world.NOW).to_item())


def _generation_moved(world: Any) -> None:
    world.keys.put_item(Item=RevocationGeneration(world.OTTER.github_id, 1, world.NOW).to_item())


def _row_changed(world: Any) -> None:
    world.put_row(world.launching_row(version=4, ends_at=world.NOW + 60))


def _key_stored(world: Any) -> None:
    stored = StudentKey(world.HASH, 1, "heron", None, world.NOW, world.NOW + 60, None, 3)
    world.keys.put_item(Item=stored.to_item())


CONDITIONS = {
    "a student off the roster": ("before", _off_roster, Outcome.NOT_ON_ROSTER),
    "an entry that changed after it was read": ("after the read", _back_on_roster, Outcome.NOT_ON_ROSTER),
    "a generation that moved": ("during the command", _generation_moved, Outcome.GENERATION_MOVED),
    "a hash already stored": ("before", _key_stored, Outcome.KEY_EXISTS),
    "a row that changed": ("during the command", _row_changed, Outcome.ROW_CHANGED),
}


def _cancelled(world: Any, case: str) -> None:
    when, change, outcome = CONDITIONS[case]
    world.put_row()
    changed: list[list[list[str]]] = []

    def another_writer() -> None:
        change(world)
        changed.append(world.items())

    if when == "before":
        another_writer()
    elif when == "during the command":
        world.command.meanwhile = another_writer
    else:
        # Step 5 reads the entry first: the change lands between that read and the transaction.
        read = world.roster.get_item

        def read_then_change(**kwargs: Any) -> Any:
            answer = read(**kwargs)
            another_writer()
            return answer

        world.roster.get_item = read_then_change

    attempt = world.attempt()

    assert attempt.outcome is outcome
    assert attempt.enrolled_at is None
    # The tables are as the other writer left them: the attempt wrote nothing.
    assert world.items() == changed[-1]
    assert _row(world).state is HostState.LAUNCHING


@pytest.mark.parametrize("case", ["enrolled", *CONDITIONS])
def test_the_transaction(world: Any, case: str) -> None:
    """The key's record and the ready row written together; a failed condition its cause, and nothing written."""
    if case == "enrolled":
        _enrolled(world)
    else:
        _cancelled(world, case)


def test_an_aws_error_is_other_and_named_by_its_class(world: Any) -> None:
    world.put_row()
    world.ec2.error = ClientError({"Error": {"Code": "RequestLimitExceeded", "Message": "m"}}, "DescribeInstances")
    assert world.attempt().outcome is Outcome.OTHER
    assert world.command.calls == []


@pytest.mark.parametrize("stage", ["the row's read", "the instance's read", "the command"])
def test_no_step_passes_on_a_time_taken_before_it_waited(world: Any, stage: str) -> None:
    """The deadlines are checked on the clock as it reads once each step's wait is over."""

    def later(seconds: float, call: Any) -> Any:
        def waited(**kwargs: Any) -> Any:
            answer = call(**kwargs)
            world.clock.at += seconds
            return answer

        return waited

    if stage == "the instance's read":
        world.put_row()
        world.ec2.instances = [world.instance(age=EIGHT_HOURS - 1)]
        world.ec2.describe_instances = later(1, world.ec2.describe_instances)
    else:
        world.put_row(world.launching_row(latest_end=world.NOW + 1))
        if stage == "the row's read":
            world.hosts.get_item = later(2, world.hosts.get_item)
        else:
            world.command.meanwhile = lambda: setattr(world.clock, "at", world.NOW + 2)
    before = world.items()

    attempt = world.attempt()

    expected = {
        "the row's read": Outcome.NOT_LAUNCHING,
        "the instance's read": Outcome.INSTANCE_REFUSED,
        "the command": Outcome.NO_RESULT,
    }
    assert attempt.outcome is expected[stage]
    assert len(world.command.calls) == (stage == "the command")
    assert world.items() == before


def _attempt(world: Any, row: HostRow, ssm: Any) -> Any:
    # The command function of steps 3 and 4 itself, with a stand-in for Systems Manager.
    request = HostRequest(row.github_id, row.name, row.launch_id, HostAction.ENROL)
    common = {"hosts": world.hosts, "keys": world.keys, "roster": world.roster, "ec2": world.ec2}
    return attempt_enrolment(
        request, **common, ssm=ssm, clock=world.clock, document=world.DOCUMENT, course_end=world.COURSE_END
    )


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name.startswith("rhi_issuer")]


def test_a_read_left_behind_adds_no_line_when_it_fails(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    row = world.put_row(world.launching_row(enrolment_command="00000000-0000-4000-8000-000000000001"))
    release, readers = threading.Event(), []

    class Late:
        def get_command_invocation(self, **_: Any) -> Any:
            readers.append(threading.current_thread())
            release.wait(5)
            raise ClientError({"Error": {"Code": "InternalServerError", "Message": "m"}}, "GetCommandInvocation")

    monkeypatch.setattr(host_command, "WAIT_SECONDS", 0.2)
    caplog.set_level(logging.INFO)
    try:
        attempt = _attempt(world, row, Late())
    finally:
        release.set()
        for reader in readers:
            reader.join(5)

    assert attempt.outcome is Outcome.NO_RESULT
    assert readers and not any(reader.is_alive() for reader in readers)
    [line] = _lines(caplog)
    assert json.loads(line)["outcome"] == "no_result"


def test_an_error_raised_to_a_send_is_named_by_its_class_in_the_line(
    world: Any, caplog: pytest.LogCaptureFixture
) -> None:
    row = world.put_row()

    class Denied:
        def send_command(self, **_: Any) -> Any:
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "m"}}, "SendCommand")

    caplog.set_level(logging.INFO)
    assert _attempt(world, row, Denied()).outcome is Outcome.SEND_FAILED
    [line] = _lines(caplog)
    fields = json.loads(line)
    assert (fields["outcome"], fields["error"]) == ("send_failed", "ClientError")
    assert "AccessDeniedException" not in line


def test_a_command_id_not_noted_is_named_by_its_class_in_the_line(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    row = world.put_row()
    detail = "a detail of the service"

    def refused(**_: Any) -> Any:
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": detail}}, "Update")

    class Answers:
        def send_command(self, **_: Any) -> Any:
            return {"Command": {"CommandId": "00000000-0000-4000-8000-000000000001"}}

        def get_command_invocation(self, **_: Any) -> Any:
            return {"Status": "Success", "StandardOutputContent": f"{world.HASH}\n{world.HOST_KEY}\n"}

    monkeypatch.setattr(world.hosts, "update_item", refused)
    caplog.set_level(logging.INFO)
    assert _attempt(world, row, Answers()).outcome is Outcome.ENROLLED
    [line] = _lines(caplog)
    assert json.loads(line)["error"] == "ClientError"
    assert detail not in line and "ProvisionedThroughput" not in line


def test_a_late_result_is_rejected_before_the_roster_is_read(world: Any) -> None:
    world.put_row(world.launching_row(latest_end=world.NOW + 1))
    world.roster.delete_item(Key={"github_id": world.OTTER.github_id})
    world.command.meanwhile = lambda: setattr(world.clock, "at", world.NOW + 2)
    before = world.items()

    assert world.attempt().outcome is Outcome.NO_RESULT
    assert world.items() == before


class _FailingReads:
    """Systems Manager answering every read of an invocation with an error of the service."""

    def get_command_invocation(self, **_: Any) -> Any:
        raise ClientError({"Error": {"Code": "InternalServerError", "Message": "m"}}, "GetCommandInvocation")


@pytest.mark.parametrize(
    ("stage", "outcome"),
    [
        ("an instance EC2 does not know", Outcome.INSTANCE_REFUSED),
        ("reads of the invocation that fail", Outcome.NO_RESULT),
        ("a cancelled transaction", Outcome.GENERATION_MOVED),
    ],
)
def test_an_aws_error_the_attempt_handled_is_named_by_its_class_in_the_line(
    world: Any, caplog: pytest.LogCaptureFixture, stage: str, outcome: Outcome
) -> None:
    row = world.put_row(world.launching_row(enrolment_command="00000000-0000-4000-8000-000000000001"))
    caplog.set_level(logging.INFO)
    if stage == "an instance EC2 does not know":
        world.ec2.error = ClientError({"Error": {"Code": "InvalidInstanceID.NotFound", "Message": "m"}}, "Describe")
        attempt = world.attempt()
    elif stage == "a cancelled transaction":
        _generation_moved(world)
        attempt = world.attempt()
    else:
        attempt = _attempt(world, row, _FailingReads())

    assert attempt.outcome is outcome
    [line] = _lines(caplog)
    fields = json.loads(line)
    assert (fields["outcome"], fields["error"]) == (outcome.value, "ClientError")
    assert "InvalidInstanceID" not in line and "InternalServerError" not in line


def test_the_command_function_called_alone_still_names_a_failed_read(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The attempt leaves out the command function's lines for its own threads only."""
    row = world.put_row(world.launching_row(enrolment_command="00000000-0000-4000-8000-000000000001"))
    world.attempt()
    release, readers = threading.Event(), []

    class Late(_FailingReads):
        def get_command_invocation(self, **kwargs: Any) -> Any:
            readers.append(threading.current_thread())
            release.wait(5)
            return super().get_command_invocation(**kwargs)

    monkeypatch.setattr(host_command, "WAIT_SECONDS", 0.2)
    caplog.set_level(logging.INFO)
    try:
        result = host_command.run_host_command(row, world.hosts, Late(), world.clock, world.DOCUMENT)
    finally:
        release.set()
        for reader in readers:
            reader.join(5)

    assert result is EnrolCause.NO_RESULT
    assert any(line == "enrolment read failed: ClientError" for line in _lines(caplog))
