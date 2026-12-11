"""The lookup of a key (`rhi_gateway.keystore`): the DynamoDB store against moto, beside the in-memory one.

moto evaluates DynamoDB's key schemas in process: no account, no credentials, no network. Every
key is generated when the tests run: no key is written in this file.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import boto3
import pytest
from moto import mock_aws
from starlette.datastructures import Headers

from rhi_common.keys import generate_key, key_hash
from rhi_common.students import KeyKind, StudentKey
from rhi_common.tables import KEYS, KeyAttribute
from rhi_gateway.auth import Authenticator
from rhi_gateway.errors import GatewayError
from rhi_gateway.keystore import DynamoKeyStore, InMemoryKeyStore, KeyRecord, KeyStore

NOW = 1_800_000_000
COURSE_END = NOW + 90 * 86400


def issued(key: str, *, expires_at: int = COURSE_END, revoked_at: int | None = None) -> StudentKey:
    return StudentKey(
        key_hash=key_hash(key),
        github_id=4242,
        alias="otter",
        installation="install-1",
        issued_at=NOW - 3600,
        expires_at=expires_at,
        revoked_at=revoked_at,
        concurrency_limit=4,
    )


# What a store answers for a key of `issued`, as it is issued.
RECORD = KeyRecord(
    github_id=4242,
    alias="otter",
    concurrency_limit=4,
    expires_at=COURSE_END,
    revoked=False,
)


def _schema(*attributes: KeyAttribute | None) -> list[dict[str, str]]:
    """A key schema in DynamoDB's form: the partition key, then the sort key when there is one."""
    present = [attribute for attribute in attributes if attribute is not None]
    return [
        {"AttributeName": attribute.name, "KeyType": kind}
        for attribute, kind in zip(present, ("HASH", "RANGE"), strict=False)
    ]


@pytest.fixture
def table() -> Iterator[Any]:
    """The keys table, with the key schema and the index of `rhi_common.tables.KEYS`, in moto."""
    with mock_aws():
        keyed = {KEYS.partition_key, *(key for index in KEYS.indexes for key in (index.partition_key, index.sort_key))}
        yield boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="keys-under-test",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": key.name, "AttributeType": key.type.value} for key in keyed if key is not None
            ],
            KeySchema=_schema(KEYS.partition_key, KEYS.sort_key),
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index.name,
                    "KeySchema": _schema(index.partition_key, index.sort_key),
                    "Projection": {"ProjectionType": "ALL"},
                }
                for index in KEYS.indexes
            ],
        )


def test_the_table_has_the_key_schema_of_the_key_item(table: Any) -> None:
    assert table.key_schema == [{"AttributeName": "key_hash", "KeyType": "HASH"}]
    (index,) = table.global_secondary_indexes
    assert index["IndexName"] == "by_student"
    assert index["KeySchema"] == [
        {"AttributeName": "github_id", "KeyType": "HASH"},
        {"AttributeName": "issued_at", "KeyType": "RANGE"},
    ]


def test_a_key_item_is_read_back(table: Any) -> None:
    key = generate_key()
    table.put_item(Item=issued(key).to_item())

    assert DynamoKeyStore(table).lookup(key_hash(key)) == RECORD


def test_a_key_item_the_release_before_wrote_with_a_budget_is_read_back_without_it(table: Any) -> None:
    key = generate_key()
    table.put_item(Item={**issued(key).to_item(), "daily_token_budget": 2_000_000})
    record = DynamoKeyStore(table).lookup(key_hash(key))
    assert record == RECORD
    assert not hasattr(record, "daily_token_budget")


def test_a_lookup_is_one_read_of_the_keys_table(table: Any) -> None:
    key = generate_key()
    table.put_item(Item=issued(key).to_item())
    calls: list[tuple[str, str]] = []

    def record(params: dict[str, Any], model: Any, **_: object) -> None:
        calls.append((model.name, params["TableName"]))

    table.meta.client.meta.events.register("provide-client-params.dynamodb", record)
    DynamoKeyStore(table).lookup(key_hash(key))

    assert calls == [("GetItem", table.name)]


def test_both_stores_give_the_same_answers(table: Any) -> None:
    active, unknown, revoked, expired = (generate_key() for _ in range(4))
    items = [issued(active), issued(revoked, revoked_at=NOW - 60), issued(expired, expires_at=NOW - 1)]
    for item in items:
        table.put_item(Item=item.to_item())
    stores: tuple[KeyStore, KeyStore] = (DynamoKeyStore(table), InMemoryKeyStore(*items))

    def accepted(store: KeyStore, key: str) -> bool:
        try:
            asyncio.run(Authenticator(store, wall_clock=lambda: NOW).authenticate(Headers({"x-api-key": key})))
        except GatewayError:
            return False
        return True

    for key, record in (
        (active, RECORD),
        (unknown, None),
        (revoked, replace(RECORD, revoked=True)),
        (expired, replace(RECORD, expires_at=NOW - 1)),
    ):
        assert [store.lookup(key_hash(key)) for store in stores] == [record, record]
        assert [accepted(store, key) for store in stores] == [key is active, key is active]


def test_a_host_key_is_served_as_any_key(table: Any) -> None:
    key = generate_key()
    host = replace(issued(key), installation=None, kind=KeyKind.HOST, launch_id="launch-1")

    def served(item: StudentKey) -> KeyRecord | None:
        table.put_item(Item=item.to_item())
        # A new authenticator each time: no answer is cached from the item as it was.
        authenticator = Authenticator(DynamoKeyStore(table), wall_clock=lambda: NOW)
        try:
            return asyncio.run(authenticator.authenticate(Headers({"x-api-key": key})))
        except GatewayError:
            return None

    student = served(host)
    assert student is not None
    assert (student.github_id, student.alias, student.concurrency_limit) == (4242, "otter", 4)
    assert served(replace(host, revoked_at=NOW - 60)) is None
    assert served(replace(host, expires_at=NOW - 1)) is None


def test_an_item_that_is_not_a_key_item_gives_no_record(table: Any) -> None:
    key = generate_key()
    item = issued(key).to_item()
    del item["alias"]
    table.put_item(Item=item)

    assert DynamoKeyStore(table).lookup(key_hash(key)) is None
