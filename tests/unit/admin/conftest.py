"""What the admin CLI's tests run against: tables, secrets and a configuration that moto holds.

The tables are found as a real run finds them, through the access stack's resources by logical ID,
which a stub of CloudFormation answers. The configuration in SSM is the example's, written whole by
the configuration's own writer, with the course end `COURSE_END`. The hosts stack is moto's hosts
table and a stub of Lambda for the sweeper's function (the fixture `sweeper`), which answers each
run as a test queues it. pytest finds the fixtures `admin` and `sweeper` by their names, so a test
file imports nothing from here.
"""

from __future__ import annotations

import dataclasses
import datetime
import io
import json
import secrets
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from moto import mock_aws

from rhi import config
from rhi_admin import main
from rhi_admin.hosts import Hosts
from rhi_common.tables import HOSTS, KEYS, ROSTER, KeyAttribute, Table

if TYPE_CHECKING:
    from collections.abc import Iterator

COURSE_END = datetime.date(2027, 6, 30)
SWEEPER = "deployed-sweeper"


def schema(*keys: KeyAttribute | None) -> list[dict[str, str]]:
    present = [key for key in keys if key is not None]
    return [{"AttributeName": k.name, "KeyType": kind} for k, kind in zip(present, ("HASH", "RANGE"), strict=False)]


def _create(dynamodb: Any, table: Table) -> Any:
    keyed = {table.partition_key, table.sort_key} | {
        key for index in table.indexes for key in (index.partition_key, index.sort_key)
    }
    indexes = [
        {"IndexName": i.name, "KeySchema": schema(i.partition_key, i.sort_key), "Projection": {"ProjectionType": "ALL"}}
        for i in table.indexes
    ]
    return dynamodb.create_table(
        TableName=f"{table.name}-{secrets.token_hex(4)}",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": k.name, "AttributeType": k.type.value} for k in keyed if k is not None],
        KeySchema=schema(table.partition_key, table.sort_key),
        **({"GlobalSecondaryIndexes": indexes} if indexes else {}),
    )


class _Session:
    """The caller's session, with CloudFormation stubbed: moto's tables stand for the deployed stack's."""

    def __init__(self, real: Any, cloudformation: Any) -> None:
        self.real, self.cloudformation = real, cloudformation

    def client(self, name: str) -> Any:
        return self.cloudformation if name == "cloudformation" else self.real.client(name)

    def resource(self, name: str) -> Any:
        return self.real.resource(name)


class Sweeper:
    """A stub of Lambda for the sweeper's function: `answer` queues how its next run answers."""

    def __init__(self, stub: Stubber) -> None:
        self.stub, self.name = stub, SWEEPER
        # Every request for a run, in order.
        self.invoked: list[dict[str, Any]] = []
        stub.client.meta.events.register("before-parameter-build.lambda.Invoke", lambda params, **_: self.invoked.append(params))

    def hosts(self, table: Any, *, parked: bool = False) -> Hosts:
        """The hosts stack: that table, and this function unless the stage is parked."""
        return Hosts(table=table, functions=self.stub.client, sweeper=None if parked else SWEEPER)

    def answer(self, how: str = "ran") -> None:
        """A run that ran, one under way (`busy`), or one whose function failed (`failed`)."""
        expected = {"FunctionName": SWEEPER, "InvocationType": "RequestResponse", "Payload": b"{}"}
        if how == "busy":
            reason = {"Reason": "ReservedFunctionConcurrentInvocationLimitExceeded"}
            self.stub.add_client_error(
                "invoke", "TooManyRequestsException", http_status_code=429, modeled_fields=reason, expected_params=expected
            )
            return
        payload = json.dumps({"completed": True, "failed_acts": {}}).encode()
        answer: dict[str, Any] = {"StatusCode": 200, "Payload": StreamingBody(io.BytesIO(payload), len(payload))}
        if how == "failed":
            answer["FunctionError"] = "Unhandled"
        self.stub.add_response("invoke", answer, expected)


@pytest.fixture
def sweeper(monkeypatch: pytest.MonkeyPatch) -> Iterator[Sweeper]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    # Under moto, whose fake credentials the client takes: no credential search, no network. A
    # fixture that uses moto too nests in this one and resets nothing.
    with mock_aws(), Stubber(boto3.client("lambda", region_name="us-east-1")) as stub:
        yield Sweeper(stub)
        stub.assert_no_pending_responses()


@pytest.fixture
def admin(monkeypatch: pytest.MonkeyPatch, sweeper: Sweeper) -> Iterator[main.Admin]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        real = boto3.session.Session()
        dynamodb = real.resource("dynamodb")
        names = {
            main.ROSTER_LOGICAL_ID: _create(dynamodb, ROSTER).name,
            main.KEYS_LOGICAL_ID: _create(dynamodb, KEYS).name,
        }
        example = config.load({"RHI_CONFIG": "example"})
        config.write_ssm(dataclasses.replace(example, course_end=COURSE_END), real.client("ssm"))
        cloudformation = real.client("cloudformation")
        with Stubber(cloudformation) as stub:
            for logical_id, name in names.items():
                detail = {
                    "LogicalResourceId": logical_id,
                    "PhysicalResourceId": name,
                    "ResourceType": "AWS::DynamoDB::Table",
                    "LastUpdatedTimestamp": datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC),
                    "ResourceStatus": "CREATE_COMPLETE",
                }
                expected = {"StackName": main.STACK_NAME, "LogicalResourceId": logical_id}
                stub.add_response("describe_stack_resource", {"StackResourceDetail": detail}, expected)
            connected = main.connect(_Session(real, cloudformation))
            stub.assert_no_pending_responses()
        hosts = sweeper.hosts(_create(dynamodb, HOSTS))
        yield dataclasses.replace(connected, hosts=lambda: hosts)
