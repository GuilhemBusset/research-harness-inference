"""The host issuer's revocation of a host's key: only the key of an `ending` row of that launch, only
a host's key of that launch, by one conditional write, as often as it is asked, and one log line that
never holds the key's hash."""

from __future__ import annotations

import json
import logging
import traceback
from dataclasses import replace
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError

from rhi_common import retention
from rhi_common.host_records import HostState
from rhi_common.host_requests import HostAction, HostRequest, to_event
from rhi_common.students import KeyKind, StudentKey
from rhi_issuer import host_handler
from rhi_issuer.host_revoke import RevocationFailed, RevokeOutcome, revoke_host_key


def ending_row(world: Any, **changes: Any) -> Any:
    enrolled = {"key_hash": world.HASH, "ssh_host_key": world.HOST_KEY}
    if changes.get("key_hash", world.HASH) is None:
        enrolled = {"key_hash": None, "ssh_host_key": None}
    row = {"state": HostState.ENDING, "ending_since": world.NOW - 60, **enrolled, **changes}
    return world.put_row(world.launching_row(**row))


def host_key(world: Any, **changes: Any) -> StudentKey:
    key = StudentKey(
        key_hash=world.HASH,
        github_id=world.OTTER.github_id,
        alias=world.OTTER.alias,
        installation=None,
        issued_at=world.NOW - 500,
        expires_at=world.NOW + 3600,
        revoked_at=None,
        concurrency_limit=3,
        kind=KeyKind.HOST,
        launch_id=world.LAUNCH,
    )
    key = replace(key, **changes)
    world.keys.put_item(Item=key.to_item())
    return key


def revoke(world: Any, keys: Any = None) -> RevokeOutcome:
    request = HostRequest(github_id=world.OTTER.github_id, name="h1", launch_id=world.LAUNCH, action=HostAction.REVOKE)
    return revoke_host_key(
        request, hosts=world.hosts, keys=keys or world.keys, clock=world.clock, course_end=world.COURSE_END
    )


def test_the_key_of_an_ending_row_is_revoked(world: Any) -> None:
    ending_row(world)
    key = host_key(world)
    assert revoke(world) is RevokeOutcome.REVOKED
    # Revoked now; a host's key expires before the retention, so its expiry is left.
    assert world.stored_keys() == [replace(key, revoked_at=world.NOW)]
    before = world.items()
    world.clock.at += 30
    assert revoke(world) is RevokeOutcome.ALREADY_REVOKED
    assert world.items() == before

    # An expiry later than the retention of personal rows is held there by the same write.
    held = retention.expires_at(world.COURSE_END)
    key = host_key(world, expires_at=held + 1000)
    assert revoke(world) is RevokeOutcome.REVOKED
    assert world.stored_keys() == [replace(key, revoked_at=world.NOW + 30, expires_at=held)]


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        ("never_issued", RevokeOutcome.NEVER_ISSUED),
        ("absent_item", RevokeOutcome.ABSENT),
        ("launching", RevokeOutcome.NOT_ENDING),
        ("ready", RevokeOutcome.NOT_ENDING),
        ("absent_row", RevokeOutcome.NOT_ENDING),
        ("other_launch", RevokeOutcome.NOT_ENDING),
    ],
)
def test_nothing_to_revoke(world: Any, case: str, outcome: RevokeOutcome) -> None:
    if case != "absent_item":
        host_key(world)
    if case == "never_issued":
        ending_row(world, key_hash=None)
    elif case == "launching":
        ending_row(world, state=HostState.LAUNCHING, ending_since=None, key_hash=None)
    elif case == "ready":
        ending_row(world, state=HostState.READY, ending_since=None)
    elif case == "other_launch":
        ending_row(world, launch_id=world.OTHER_LAUNCH)
    elif case == "absent_item":
        ending_row(world)
    before = world.items()
    assert revoke(world) is outcome
    assert world.items() == before


def test_only_a_host_key_of_that_launch(world: Any) -> None:
    ending_row(world)
    for changes in ({"kind": KeyKind.STUDENT, "launch_id": None}, {"launch_id": world.OTHER_LAUNCH}):
        key = host_key(world, **changes)
        assert revoke(world) is RevokeOutcome.NOT_A_HOST_KEY
        assert world.stored_keys() == [key]


class RevokedMeanwhile:
    """The keys table, on which another writer revokes the key just before the write: it counts the writes."""

    def __init__(self, world: Any) -> None:
        self.world = world
        self.writes = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.world.keys, name)

    def update_item(self, **kwargs: Any) -> Any:
        self.writes += 1
        host_key(self.world, revoked_at=self.world.NOW - 1)
        return self.world.keys.update_item(**kwargs)


def test_one_write_whose_failed_condition_the_item_explains(world: Any) -> None:
    ending_row(world)
    host_key(world)
    keys = RevokedMeanwhile(world)
    assert revoke(world, keys) is RevokeOutcome.ALREADY_REVOKED
    assert keys.writes == 1
    assert [key.revoked_at for key in world.stored_keys()] == [world.NOW - 1]


def test_nothing_identifying_is_logged(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # The function's environment names the world's tables; it reaches no client but DynamoDB.
    monkeypatch.setattr(host_handler, "_dynamodb", lambda: boto3.resource("dynamodb"))
    monkeypatch.setattr(host_handler, "_ec2", object)
    monkeypatch.setattr(host_handler, "_ssm", object)
    variables = (world.hosts.name, world.keys.name, world.roster.name, world.DOCUMENT, world.COURSE_END.isoformat())
    for variable, value in zip(host_handler.VARIABLES, variables, strict=True):
        monkeypatch.setenv(variable, value)
    monkeypatch.setattr(host_handler.SystemAttemptClock, "wall", lambda _: float(world.NOW))
    event = to_event(HostRequest(world.OTTER.github_id, "h1", world.LAUNCH, HostAction.REVOKE))

    ending_row(world, launch_id=world.OTHER_LAUNCH)
    host_key(world, kind=KeyKind.STUDENT, launch_id=None)
    for prepare, outcome in (
        (lambda: None, RevokeOutcome.NOT_ENDING),
        (lambda: ending_row(world), RevokeOutcome.NOT_A_HOST_KEY),
        (lambda: host_key(world), RevokeOutcome.REVOKED),
        (lambda: None, RevokeOutcome.ALREADY_REVOKED),
        (lambda: world.keys.delete_item(Key={"key_hash": world.HASH}), RevokeOutcome.ABSENT),
        (lambda: ending_row(world, key_hash=None), RevokeOutcome.NEVER_ISSUED),
    ):
        prepare()
        caplog.clear()
        assert host_handler.handler(event, None) == {"outcome": outcome.value}
        ours = [r for r in caplog.records if r.name.startswith("rhi_issuer")]
        assert len(ours) == 1
        line = json.loads(ours[0].getMessage())
        # A row of another launch is not this host's: its alias and instance are not named.
        named = outcome is not RevokeOutcome.NOT_ENDING
        assert line["outcome"] == outcome.value
        assert (line["name"], line["time"]) == ("h1", world.NOW)
        assert (line["alias"], line["instance_id"]) == ((world.OTTER.alias, world.INSTANCE) if named else (None, None))
        assert world.HASH not in caplog.text


class RejectedWrite(RevokedMeanwhile):
    """The keys table, whose write is refused with an error whose message holds the key's hash."""

    def update_item(self, **kwargs: Any) -> Any:
        self.writes += 1
        message = f"denied on {self.world.HASH}"
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": message}}, "UpdateItem")


def test_a_failed_revocation_names_no_hash(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    ending_row(world)
    host_key(world)
    with pytest.raises(RevocationFailed) as raised:
        revoke(world, RejectedWrite(world))
    # What the function's runtime reports of the error: its type, its message and its traceback.
    report = "".join(traceback.format_exception(raised.value))
    assert raised.value.__context__ is None and raised.value.__cause__ is None
    assert "ClientError" in str(raised.value)
    assert world.HASH not in report
    assert world.HASH not in caplog.text
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name.startswith("rhi_issuer")]
    assert [(line["outcome"], line["error"]) for line in lines] == [(None, "ClientError")]
