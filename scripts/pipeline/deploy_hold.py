"""Holds the stage's deployment while a session is active on any pool and, on a deployment that
parks, while a host runs (system design, sections 5.6 and 8.2; agent hosts design, sections 8.2
and 8.5).

There is one environment, and a deployment during a class or a measurement would change what serves
it: a gateway deployment drains for up to 30 minutes, and a pool's next instances start on the new
release (sections 4.3 and 8.5). The job reads, from the deployed stage's pool-state table, the
session of every pool `RHI_HOLD_POOLS` names, the item of the pool's name and the record
`rhi_common.records.SESSION_RECORD`. A session holds the deployment while it is active, as
`rhi_common.sessions.is_active` reads it at the time of the read, with
`RHI_HOLD_SESSION_MAX_HOURS` as the longest a session lasts. The job does not ask whose session it
is. A pool with no session item has no session, and a session that is booked and has not started
holds nothing. The job reads no other item of that table.

**Parking.** A parked stage keeps the hosts table and nothing that acts: nothing could end a host
it holds, so a stage is parked only when it holds none. On a deployment that parks,
`RHI_HOLD_PARKING` `true`, the job also reads the hosts table whole, as the sweeper reads it, with
consistent reads and every page, and holds the deployment while one item is a host row, known from
its key alone (`rhi_common.host_records.item_kind`): a seat, a student record or the class record
holds nothing, and an item whose key is of no kind fails the job. It closes nothing itself. On any
other deployment, `false`, it reads nothing of the hosts table: a deployment that does not park
replaces no host.

**What the step tells it** (`src/rhi/pipeline/hold.py`), as text. `RHI_HOLD_POOLS_STACK` and
`RHI_HOLD_TABLE_LOGICAL_ID` name the pools stack and the pool-state table's logical ID in it, and
`RHI_HOLD_HOSTS_STACK` and `RHI_HOLD_HOSTS_TABLE_LOGICAL_ID` the hosts stack and the hosts table's:
the job finds each table as the admin CLI finds its tables (`admin/rhi_admin/main.py`),
`cloudformation:DescribeStackResource` gives the table's name. `RHI_HOLD_POOLS` holds the names of
the stage's pools, separated by commas: empty for a stage with no pool, whose sessions are then
skipped, the pool-state table not looked up; when the deployment does not park either, the job
passes before any call to AWS. `RHI_HOLD_SESSION_MAX_HOURS` is the configuration's
`session_max_hours`, a whole number above zero, and `RHI_HOLD_PARKING` is `true` or `false`. A
variable that is missing, a stack's name or a logical ID that CloudFormation would not take, a
pool's name that the configuration would not take (empty beside others, a space in it), hours
that are not such a number, or parking that is neither, fail the job before it reads anything,
whether or not it parks.

**What holds nothing.** No session active, which is also how a pool with no session item reads,
and no host row. A stack, or its table, that does not exist yet, as before the stage's first
deployment, holds nothing: CloudFormation then answers `ValidationError` saying that the stack or
the resource does not exist, or names the resource with no physical ID (its creation failed before
the table existed), and DynamoDB answers `ResourceNotFoundException` to a read of an item or to the
first page of a scan. Any other error, a `ValidationError` for another cause among them, an item
that is not a session, and any error on a page of the hosts table after the first, fail the job:
the hold is never released without every pool's session read and, parking, every page of the hosts
table.

**While it holds**, the job reads the sessions and the hosts table again, together, every
`INTERVAL` seconds, and passes once neither holds. A session that ends, or is stopped, and the last
host row's removal, release the hold at the next read. The step's timeout, CodeBuild's limit for
one build, ends a hold that lasts a day and a half (section 17): a parking deployment that finds
students still launching fails there, and the stage stays unparked. A host launched after the last
read is not the job's: the runbook closes launches before it parks, and a host powers itself off
eight hours and five minutes after its launch.

It prints its own lines, never a message of AWS, and of the hosts table, on every read of it, only
how many host rows it found, none included: nothing of a row, no name, no student. Run by the pipeline's step `Hold`, with PYTHONPATH
holding the import path of `pyproject.toml`:

    uv run --locked python scripts/pipeline/deploy_hold.py
"""

from __future__ import annotations

import os
import re
import sys
import time
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError

from rhi_common.host_records import ItemKind, item_kind
from rhi_common.records import SESSION_RECORD, RecordError, Session
from rhi_common.sessions import is_active

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NAME = "deploy_hold"
STACK_VARIABLE = "RHI_HOLD_POOLS_STACK"
LOGICAL_ID_VARIABLE = "RHI_HOLD_TABLE_LOGICAL_ID"
# The names of the stage's pools, separated by commas, and the longest a session lasts, in hours.
POOLS_VARIABLE = "RHI_HOLD_POOLS"
SESSION_MAX_HOURS_VARIABLE = "RHI_HOLD_SESSION_MAX_HOURS"
# Whether the deployment parks, `true` or `false`, and the hosts stack's name and the hosts table's
# logical ID in it.
PARKING_VARIABLE = "RHI_HOLD_PARKING"
HOSTS_STACK_VARIABLE = "RHI_HOLD_HOSTS_STACK"
HOSTS_LOGICAL_ID_VARIABLE = "RHI_HOLD_HOSTS_TABLE_LOGICAL_ID"
# Seconds between two reads while a session or a host row holds the deployment.
INTERVAL = 60

# A stack's name and a logical ID as CloudFormation takes them.
_STACK_NAME = re.compile(r"[A-Za-z][-A-Za-z0-9]{0,127}")
_LOGICAL_ID = re.compile(r"[A-Za-z0-9]{1,255}")
# A pool's name as the configuration takes it (`rhi_common.pool_config`): the session's key.
_POOL_NAME = re.compile(r"[a-z0-9-]+", re.ASCII)


class NotDeployed(Exception):
    """The stack, or its table, does not exist yet."""


def _code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _missing_stack_or_resource(error: ClientError) -> bool:
    """Whether CloudFormation's error says that the stack or the resource asked for does not exist:
    a `ValidationError` whose message says so. Any other `ValidationError` is a lookup that failed."""
    message = error.response.get("Error", {}).get("Message", "")
    return _code(error) == "ValidationError" and isinstance(message, str) and "does not exist" in message


def table_name(cloudformation: Any, stack: str, logical_id: str) -> str:
    """The name of the deployed table of that logical ID in the stack; `NotDeployed` when the stack
    or the table does not exist."""
    try:
        answer = cloudformation.describe_stack_resource(StackName=stack, LogicalResourceId=logical_id)
    except ClientError as error:
        if _missing_stack_or_resource(error):
            raise NotDeployed from None
        raise
    # A resource whose creation failed before the table existed has no physical ID: no table yet.
    name = answer["StackResourceDetail"].get("PhysicalResourceId")
    if not name:
        raise NotDeployed
    return name


def _item(table: Any, key: Mapping[str, str]) -> Any:
    """The item of that key, `None` when there is none; `NotDeployed` when the table does not exist."""
    try:
        return table.get_item(Key=dict(key), ConsistentRead=True).get("Item")
    except ClientError as error:
        if _code(error) == "ResourceNotFoundException":
            raise NotDeployed from None
        raise


def read_session(table: Any, pool: str) -> Session | None:
    """The pool's session as it is stored, `None` when the pool has no session item; `NotDeployed`
    when the table does not exist."""
    item = _item(table, {"pool": pool, "record": SESSION_RECORD})
    return None if item is None else Session.from_item(item)


def count_host_rows(table: Any) -> int:
    """The number of host rows of the hosts table, read whole as the sweeper reads it: consistent
    reads, every page. `NotDeployed` when the first page finds no table; a page after it that fails
    fails the read, whatever its error: a scan begun is never taken for an empty table. An item is
    sorted by its key alone, and a key of no kind is a `RecordError`."""
    scan: dict[str, Any] = {"ConsistentRead": True}
    rows = 0
    while True:
        try:
            answer = table.scan(**scan)
        except ClientError as error:
            if "ExclusiveStartKey" not in scan and _code(error) == "ResourceNotFoundException":
                raise NotDeployed from None
            raise
        rows += sum(item_kind(item) is ItemKind.HOST_ROW for item in answer.get("Items") or [])
        last = answer.get("LastEvaluatedKey")
        if not last:
            return rows
        scan["ExclusiveStartKey"] = last


def _table(cloudformation: Any, dynamodb: Any, stack: str, logical_id: str, what: str) -> Any:
    """The table of that logical ID in the stack, `None`, said, when the stack or the table does not exist."""
    try:
        return dynamodb.Table(table_name(cloudformation, stack, logical_id))
    except NotDeployed:
        print(f"{NAME}: the stack {stack} or its {what} does not exist yet: it holds nothing")
        return None


def hold(
    stack: str,
    logical_id: str,
    *,
    pools: Sequence[str],
    session_max_hours: int,
    hosts: tuple[str, str] | None,
    cloudformation: Any,
    dynamodb: Any,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """Returns once no session of `pools` is active and, when `hosts` names the hosts stack and its
    table's logical ID, the hosts table holds no host row; until then, reads them all again every
    `INTERVAL` seconds. A stack or a table that does not exist holds nothing."""
    sessions = _table(cloudformation, dynamodb, stack, logical_id, "pool-state table") if pools else None
    rows = _table(cloudformation, dynamodb, *hosts, "hosts table") if hosts is not None else None
    while True:
        active: list[str] = []
        if sessions is not None:
            try:
                # Every pool is read, whatever another's session reads: an item that is not a session fails the job.
                read = [read_session(sessions, pool) for pool in pools]
            except NotDeployed:
                print(f"{NAME}: the pool-state table does not exist: no session can be active")
                sessions = None
            else:
                now = int(clock())
                active = [
                    pool
                    for pool, session in zip(pools, read, strict=True)
                    if is_active(session, now, session_max_hours=session_max_hours)
                ]
        held = 0
        if rows is not None:
            try:
                held = count_host_rows(rows)
            except NotDeployed:
                print(f"{NAME}: the hosts table does not exist: no host can be running")
                rows = None
            else:
                # Every read of the hosts table says how many host rows it found, none included, and nothing of a row.
                print(f"{NAME}: the hosts table holds {held} host row{'' if held == 1 else 's'}")
        if not active and not held:
            break
        if active:
            print(f"{NAME}: a session is active on {', '.join(active)}: the deployment waits")
        if held:
            print(f"{NAME}: a host row is left: the parking deployment waits")
        print(f"{NAME}: reads again in {INTERVAL} s")
        sleep(INTERVAL)
    print(f"{NAME}: no session is active and no host holds the deployment: it goes ahead")


def _pools(text: str | None) -> list[str] | None:
    """The pools the variable names: none when it is empty. `None` when it is missing, or names a
    pool by anything but a name the configuration takes: nothing, a space or a capital among them."""
    if text is None:
        return None
    pools = text.split(",") if text else []
    return pools if all(_POOL_NAME.fullmatch(pool) for pool in pools) else None


def _hours(text: str | None) -> int | None:
    """The whole number above zero the variable holds, `None` when it is missing or holds anything else."""
    return int(text) if text is not None and text.isascii() and text.isdigit() and int(text) > 0 else None


def _names(stack: str | None, logical_id: str | None) -> tuple[str, str] | None:
    """A stack's name and a logical ID, `None` when either is missing or not one CloudFormation takes."""
    if stack is None or logical_id is None:
        return None
    if not _STACK_NAME.fullmatch(stack) or not _LOGICAL_ID.fullmatch(logical_id):
        return None
    return stack, logical_id


def _parking(text: str | None) -> bool | None:
    """Whether the deployment parks, `None` when the variable is missing or holds anything but `true` or `false`."""
    return {"true": True, "false": False}.get(text) if text is not None else None


def main(
    environ: Mapping[str, str] | None = None,
    *,
    cloudformation: Any = None,
    dynamodb: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> int:
    """0 once no session is active and, on a deployment that parks, no host row is left. `cloudformation` is a client and
    `dynamodb` a resource of the AWS SDK; without them, the build's own credentials and region make
    them. `sleep` waits that many seconds, and `clock` gives the time, in seconds since the epoch."""
    # The build's output is a pipe, which Python buffers in blocks: line by line, each read's lines
    # reach the log while the deployment waits, not all at once when it goes ahead.
    if callable(reconfigure := getattr(sys.stdout, "reconfigure", None)):
        reconfigure(line_buffering=True)
    env = os.environ if environ is None else environ
    pools_table = _names(env.get(STACK_VARIABLE), env.get(LOGICAL_ID_VARIABLE))
    hosts_table = _names(env.get(HOSTS_STACK_VARIABLE), env.get(HOSTS_LOGICAL_ID_VARIABLE))
    if pools_table is None or hosts_table is None:
        print(
            f"{NAME}: {STACK_VARIABLE} and {LOGICAL_ID_VARIABLE} name the pool-state table, and "
            f"{HOSTS_STACK_VARIABLE} and {HOSTS_LOGICAL_ID_VARIABLE} the hosts table: a stack's name and a logical ID",
            file=sys.stderr,
        )
        return 1
    pools, session_max_hours = _pools(env.get(POOLS_VARIABLE)), _hours(env.get(SESSION_MAX_HOURS_VARIABLE))
    parking = _parking(env.get(PARKING_VARIABLE))
    if pools is None or session_max_hours is None or parking is None:
        print(
            f"{NAME}: {POOLS_VARIABLE} names the stage's pools, separated by commas, "
            f"{SESSION_MAX_HOURS_VARIABLE} is a whole number of hours above zero, and "
            f"{PARKING_VARIABLE} is true or false",
            file=sys.stderr,
        )
        return 1
    if not pools and not parking:
        # No pool, so no session, and no host read: nothing is looked up, and no answer of AWS can hold the deployment.
        print(f"{NAME}: the stage has no pool and the deployment does not park: the deployment goes ahead")
        return 0
    if cloudformation is None or dynamodb is None:
        import boto3

        cloudformation = cloudformation or boto3.client("cloudformation")
        dynamodb = dynamodb or boto3.resource("dynamodb")
    try:
        hold(
            *pools_table,
            pools=pools,
            session_max_hours=session_max_hours,
            # Only a deployment that parks reads the hosts table: any other replaces no host.
            hosts=hosts_table if parking else None,
            cloudformation=cloudformation,
            dynamodb=dynamodb,
            sleep=sleep,
            clock=clock,
        )
    except RecordError as error:
        print(f"{NAME}: an item read does not read as its record: {error}", file=sys.stderr)
        return 1
    except ClientError as error:
        print(f"{NAME}: a read failed ({_code(error)}): the deployment is not released", file=sys.stderr)
        return 1
    except BotoCoreError:
        print(f"{NAME}: AWS could not be reached: the deployment is not released", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
