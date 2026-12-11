"""An agent host's key in the issuer: its expiry, the rules of a login, and the two revocations.

The keys table is one that moto creates with the schema of `rhi_common.tables`. Every key is
generated when the tests run: none is written in this file.
"""

from __future__ import annotations

import datetime
import json
import secrets
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from moto import mock_aws

from rhi_common.keys import generate_key, key_hash
from rhi_common.students import KeyKind, RosterEntry, StudentKey
from rhi_common.tables import KEYS
from rhi_issuer import handler
from rhi_issuer.mint import expiry, host_expiry
from rhi_issuer.revoke import revoke_all
from rhi_issuer.rules import DEFAULT_ISSUANCES_PER_DAY, issue

if TYPE_CHECKING:
    from collections.abc import Iterator

COURSE_END = datetime.date(2027, 6, 30)
NOW = 1_800_000_000
STUDENT = RosterEntry(
    github_id=4242,
    alias="otter",
    concurrency_limit=3,
    added_at=NOW - 86400,
    expires_at=expiry(COURSE_END) + 86400,
)


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    index = KEYS.index("by_student")
    with mock_aws():
        yield boto3.resource("dynamodb").create_table(
            TableName=f"keys-{secrets.token_hex(4)}",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": attribute.name, "AttributeType": attribute.type.value}
                for attribute in (KEYS.partition_key, index.partition_key, index.sort_key)
                if attribute is not None
            ],
            KeySchema=[{"AttributeName": KEYS.partition_key.name, "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index.name,
                    "KeySchema": [
                        {"AttributeName": index.partition_key.name, "KeyType": "HASH"},
                        {"AttributeName": "issued_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )


def host_key(keys: Any, *, issued_at: int = NOW - 60, revoked_at: int | None = None) -> str:
    """Stores a host's key of the student, as the host issuer will; the key in clear."""
    key = generate_key()
    record = StudentKey(
        key_hash=key_hash(key),
        github_id=STUDENT.github_id,
        alias=STUDENT.alias,
        installation=None,
        issued_at=issued_at,
        expires_at=host_expiry(NOW + 3600, NOW - 60, COURSE_END),
        revoked_at=revoked_at,
        concurrency_limit=STUDENT.concurrency_limit,
        kind=KeyKind.HOST,
        launch_id=secrets.token_hex(8),
    )
    keys.put_item(Item=record.to_item())
    return key


def revoked_at(keys: Any, key: str) -> int | None:
    return StudentKey.from_item(keys.get_item(Key={"key_hash": key_hash(key)})["Item"]).revoked_at


def test_a_host_key_expires_at_the_earliest_of_its_three_times() -> None:
    course = expiry(COURSE_END)
    launch = course - 12 * 3600
    # The host's latest end, eight hours after the launch, the course end: each the earliest in turn.
    assert host_expiry(launch + 3600, launch, COURSE_END) == launch + 3600
    assert host_expiry(launch + 9 * 3600, launch, COURSE_END) == launch + 8 * 3600
    assert host_expiry(course + 3600, course - 3600, COURSE_END) == course


def test_host_keys_use_up_no_issuance_and_a_login_revokes_none(keys: Any) -> None:
    hosts = [host_key(keys, issued_at=NOW - 60 - n) for n in range(DEFAULT_ISSUANCES_PER_DAY + 1)]
    hosts.append(host_key(keys, issued_at=NOW - 86400, revoked_at=NOW - 3600))

    for installation in (secrets.token_hex(16), secrets.token_hex(16)):
        issue(STUDENT, installation, course_end=COURSE_END, now=NOW, keys=keys)

    assert [revoked_at(keys, key) for key in hosts[:-1]] == [None] * (DEFAULT_ISSUANCES_PER_DAY + 1)


def test_a_host_key_cannot_revoke_itself(keys: Any) -> None:
    issuer = handler.Issuer(
        client_id="Iv1." + secrets.token_hex(8), course_end=COURSE_END, roster=None, keys=keys, clock=lambda: NOW
    )

    def revoke(key: str) -> tuple[int, Any]:
        headers = {"content-type": "application/json", "host": "example.com", "authorization": f"Bearer {key}"}
        event = {"httpMethod": "POST", "path": "/auth/revoke", "headers": headers, "body": "", "isBase64Encoded": False}
        answer = issuer.answer(event)
        return answer["statusCode"], json.loads(answer["body"])

    key = host_key(keys)
    unknown = revoke(generate_key())
    assert unknown[0] == 401
    assert revoke(key) == unknown
    assert revoked_at(keys, key) is None


def test_revoking_all_revokes_the_host_keys(keys: Any) -> None:
    key = host_key(keys)
    assert revoke_all(STUDENT.github_id, keys=keys, now=NOW, course_end=COURSE_END) == 1
    assert revoked_at(keys, key) == NOW
