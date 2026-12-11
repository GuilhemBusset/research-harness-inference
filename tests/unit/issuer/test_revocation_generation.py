"""The revocation generation that revoking everything raises (agent-hosts design, section 6.3), against a keys
table that moto creates with the schema of `rhi_common.tables`.

Every key is made by the code under test when the tests run: none is written in this file.
"""

from __future__ import annotations

import datetime
import json
import secrets
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from rhi_admin import keys as admin_keys
from rhi_common import retention
from rhi_common.students import RosterEntry, StudentKey, generation_key, generation_of, generation_unchanged
from rhi_common.tables import BY_STUDENT, KEYS
from rhi_issuer import handler, rules
from rhi_issuer.redeem import Refusal, Refused
from rhi_issuer.revoke import raise_generation, revoke_all

if TYPE_CHECKING:
    from collections.abc import Iterator

COURSE_END = datetime.date(2027, 6, 30)
NOW = 1_800_000_000
OTTER = RosterEntry(github_id=4242, alias="otter", concurrency_limit=3, added_at=NOW - 86400, expires_at=NOW + 86400)
HERON = RosterEntry(github_id=5151, alias="heron", concurrency_limit=3, added_at=NOW - 86400, expires_at=NOW + 86400)


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    index = KEYS.index(BY_STUDENT)
    attributes = [a for a in (KEYS.partition_key, index.partition_key, index.sort_key) if a is not None]
    with mock_aws():
        yield boto3.resource("dynamodb").create_table(
            TableName=f"keys-{secrets.token_hex(4)}",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": a.name, "AttributeType": a.type.value} for a in attributes],
            KeySchema=[{"AttributeName": KEYS.partition_key.name, "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index.name,
                    "KeySchema": [
                        {"AttributeName": a.name, "KeyType": kind}
                        for a, kind in ((index.partition_key, "HASH"), (index.sort_key, "RANGE"))
                        if a is not None
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )


def login(keys: Any, entry: RosterEntry = OTTER, installation: str | None = None) -> str:
    return rules.issue(entry, installation or secrets.token_hex(16), course_end=COURSE_END, now=NOW, keys=keys).key


def generation(keys: Any, github_id: int = OTTER.github_id) -> int:
    return generation_of(keys.get_item(Key=generation_key(github_id), ConsistentRead=True).get("Item"))


def revoked(keys: Any) -> dict[str, bool]:
    return {
        record.key_hash: record.revoked_at is not None
        for record in (StudentKey.from_item(item) for item in keys.scan()["Items"] if "github_id" in item)
    }


def sent(params: dict[str, Any]) -> dict[str, Any]:
    """The request a call sends, as `before-call` gives it."""
    return json.loads(params["body"])


def check(keys: Any, number: int) -> None:
    """One transaction whose only item is the ConditionCheck `generation_unchanged`."""
    item = {"ConditionCheck": {"TableName": keys.name, **generation_unchanged(OTTER.github_id, number)}}
    keys.meta.client.transact_write_items(TransactItems=[item])


def test_each_raise_adds_one_and_sets_the_expiry(keys: Any) -> None:
    assert generation(keys) == 0
    assert [raise_generation(OTTER.github_id, keys=keys, course_end=COURSE_END) for _ in range(3)] == [1, 2, 3]
    item = keys.get_item(Key=generation_key(OTTER.github_id), ConsistentRead=True)["Item"]
    assert (generation_of(item), item["expires_at"]) == (3, retention.expires_at(COURSE_END))
    assert "github_id" not in item
    # Another student's generation is their own.
    assert generation(keys, HERON.github_id) == 0


def test_revoking_all_through_the_issuer_and_the_admin_raises_the_generation(
    keys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(keys)
    # GitHub names the student who confirmed the device code (tests/unit/issuer/test_revoke.py drives it).
    monkeypatch.setattr(handler, "redeem", lambda *_, **__: OTTER)
    issuer = handler.Issuer(client_id="Iv1.example", course_end=COURSE_END, roster=None, keys=keys, clock=lambda: NOW)
    body = json.dumps({"device_code": secrets.token_hex(20)})
    event = {"httpMethod": "POST", "path": handler.REVOKE_ALL_PATH, "headers": {}, "body": body, "isBase64Encoded": False}

    answer = issuer.answer(event)

    assert (answer["statusCode"], json.loads(answer["body"])) == (200, {"revoked": 1})
    assert generation(keys) == 1
    assert admin_keys.revoke(OTTER.github_id, keys=keys, course_end=COURSE_END, now=NOW + 60) == 0
    assert generation(keys) == 2


def test_the_raise_is_the_first_call_of_revoking_all(keys: Any) -> None:
    login(keys)
    calls: list[tuple[str, dict[str, Any]]] = []
    keys.meta.client.meta.events.register(
        "before-call.dynamodb", lambda model, params, **_: calls.append((model.name, sent(params)))
    )

    assert revoke_all(OTTER.github_id, keys=keys, now=NOW, course_end=COURSE_END) == 1

    (first, params), *rest = calls
    assert (first, params["Key"]) == ("UpdateItem", {KEYS.partition_key.name: {"S": f"generation#{OTTER.github_id}"}})
    # Then the scan, and the key's writes: one or two, as its expiry asks (`rhi_issuer.revoke`).
    assert [name for name, _ in rest[:2]] == ["Scan", "UpdateItem"]
    assert {(name, request["Key"] == params["Key"]) for name, request in rest[1:]} == {("UpdateItem", False)}


def test_a_raise_that_fails_revokes_no_key(keys: Any) -> None:
    login(keys)
    login(keys)
    before = revoked(keys)

    def refuse_the_raise(params: dict[str, Any], **_: Any) -> None:
        if sent(params)["Key"][KEYS.partition_key.name]["S"].startswith("generation#"):
            raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem")

    keys.meta.client.meta.events.register("before-call.dynamodb.UpdateItem", refuse_the_raise)

    with pytest.raises(ClientError):
        revoke_all(OTTER.github_id, keys=keys, now=NOW, course_end=COURSE_END)
    assert revoked(keys) == before == dict.fromkeys(before, False)


def test_the_condition_check_holds_while_the_generation_has_not_moved(keys: Any) -> None:
    # No item: the generation is 0, and no other number.
    check(keys, 0)
    with pytest.raises(ClientError, match="TransactionCanceled"):
        check(keys, 1)
    raise_generation(OTTER.github_id, keys=keys, course_end=COURSE_END)
    check(keys, 1)
    raise_generation(OTTER.github_id, keys=keys, course_end=COURSE_END)
    for moved in (0, 1):
        with pytest.raises(ClientError, match="TransactionCanceled"):
            check(keys, moved)
    check(keys, 2)


def test_no_reader_of_keys_sees_the_generation(keys: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    laptop, desktop = secrets.token_hex(16), secrets.token_hex(16)
    login(keys, installation=laptop)
    login(keys, installation=desktop)
    login(keys, HERON)
    applied: list[set[str]] = []
    apply = rules._apply_rules

    def spy(records: list[StudentKey], *args: Any) -> None:
        applied.append({record.key_hash for record in records})
        apply(records, *args)

    monkeypatch.setattr(rules, "_apply_rules", spy)

    def readers() -> tuple[set[str], set[str], Refusal | None]:
        by_index = keys.query(
            IndexName=BY_STUDENT,
            KeyConditionExpression="#student = :student",
            ExpressionAttributeNames={"#student": KEYS.index(BY_STUDENT).partition_key.name},
            ExpressionAttributeValues={":student": OTTER.github_id},
        )["Items"]
        refusal = None
        try:
            # A third installation: the rules refuse it.
            login(keys)
        except Refused as refused:
            refusal = refused.refusal
        return {r.key_hash for r in rules.every_key(OTTER.github_id, keys)}, {i["key_hash"] for i in by_index}, refusal

    without = readers()
    raise_generation(OTTER.github_id, keys=keys, course_end=COURSE_END)
    student = {r.key_hash for r in rules.every_key(OTTER.github_id, keys)}

    assert readers() == without == (student, student, Refusal.TOO_MANY_INSTALLATIONS)
    assert applied == [student, student]
    assert revoke_all(OTTER.github_id, keys=keys, now=NOW, course_end=COURSE_END) == len(student) == 2
    assert {h for h, gone in revoked(keys).items() if gone} == student
