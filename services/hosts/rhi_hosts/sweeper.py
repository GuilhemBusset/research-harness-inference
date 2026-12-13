"""The sweeper's function: one run, from its reads to its writes (agent hosts, section 5.1, "The sweeper").

It runs one invocation at a time, every minute and once more when a command asks for it. Whoever
invokes it, a run does the same thing, and the event is never read:

1. read the inputs (`rhi_hosts.sweeper_reads.read`), each of the four reads marked complete or not;
2. decide (`rhi_hosts.decide.decide`), from the inputs alone;
3. apply each act of the decision, below; an act that fails is logged by its error's class and left
   to the next run, which reads the world again, and stops no other act;
4. clean the hosts' image (`rhi_hosts.images.clean`): remove each AMI of the hosts' recipe that the
   launch template's latest version does not name, with its snapshots, once the hosts stack has
   settled. A read or a call of it that fails is logged by its error's class and tried again at the
   next run; it stops no other act and does not change whether the run completed;
5. log one line per act and one for the run;
6. publish to CloudWatch, when the run completed, the three numbers the alarms read
   (`rhi_hosts.cloudwatch`), and return what the run read and decided (`SweeperRun`);
7. push, at the entry and at every run, the run's series to Managed Prometheus (`rhi_hosts.metrics`).

**The acts**, each a write with the conditions the decision gives, in this order: a row's marks
before its end, as a mark carries the state the run read.

| Act | Write | Conditions |
| --- | --- | --- |
| A row's mark set or cleared | `unseen_since`, the version kept | the launch ID and the state read |
| An end | `ending`, `ending_since`, the version raised | the launch ID, the state and the version read |
| An instance written | its ID, private address and zone, the version raised, as the API's own write | the launch ID, `launching`, no instance named |
| An enrolment or a revocation asked | one asynchronous invocation of the host issuer (`rhi_common.host_requests`) | none: never waited for |
| A termination | one `TerminateInstances` call per instance, which can be repeated `[E41]` | none |
| A row deleted with its counts | one transaction, the row deleted, the student's count lowered by one, the class's vCPUs by the size's; the seat stays the student's: the hosts API's `rhi_hosts.launch.take_back` for a `launching` row, `give_back` for an `ending` one | the launch ID, the state and the version read (and no instance, for `launching`); the count at least one, the vCPUs at least the size's |
| A seat freed | one transaction: the seat `free` with no holder, mark or expiry, and the student's record deleted, unless the record read names another seat | the seat `draining`, its holder and its mark those read; the record still naming that seat, or absent |
| A seat's mark set or cleared | `empty_since` | the state and the holder read |

A write whose condition fails means another writer got there first: it is logged as such and is
not an error of the run. Any other error, of the SDK or of a response it cannot parse, fails the
act, by its kind in `failed_acts`, and is logged by its class.

**A run completed** when every read was complete and every act was tried: the alarm on completed
runs (section 7) then also catches a sweeper whose reads keep failing. Only a completed run
publishes its numbers: those of an incomplete run would rest on a partial read. A publication that
fails is logged with one fixed line, `PUBLICATION_FAILED` and the error's class, and changes nothing
else of the run: its writes are made and its answer is the same.

**The comparison** of the counts with the rows (`rhi_common.host_counts`) is made from a complete
read of the hosts table only, and kept as its three numbers, which name no student.

**What is logged** (section 6.6): one structured line per act; that of an end, an instance written,
a termination and a row deleted holds the alias, the host's name, the size, the instance's ID and
private address where the row has them, the time and the reason; a termination names a row only when
the reads show exactly one row is the instance's. One line gives the run's summary,
none of it per student. No line holds a key's hash, the SSH public host key or text of AWS's: an
AWS error appears as its class.

**The entry**, `handler`, reads its environment once per invocation:

| Variable | What it holds |
| --- | --- |
| `RHI_HOSTS_TABLE`, `RHI_KEYS_TABLE` | The names of the hosts table and of the keys table |
| `RHI_HOST_ISSUER_FUNCTION` | The name of the host issuer's function |
| `RHI_HOST_SEATS` | Each seat's number and its security group's ID (`rhi_hosts.handler.read_seats`) |
| `RHI_HOSTS_SETTINGS` | The JSON form of the configuration's `hosts` table (`rhi_common.host_settings`) |
| `RHI_REMOTE_WRITE_URL` | The workspace's remote-write address, read only to push the metrics |
| `RHI_HOSTS_STACK` | The hosts stack's own ID, whose status the image's cleanup reads |

A variable that is absent or malformed, or settings the module refuses, raises before any read: the
run then publishes nothing, and the alarm on completed runs sees it. The remote-write address is
not among them: the entry pushes the run's series to Managed Prometheus at the end of every run,
completed or not (`rhi_hosts.metrics.sweeper_series`), and a push that fails, the address absent
included, is logged with one fixed line (`rhi_common.host_metrics.push`) and changes nothing of
the run or of its answer.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from botocore.exceptions import ClientError

from rhi_common import host_metrics
from rhi_common.host_counts import compare
from rhi_common.host_records import HostRow, HostState, SeatState, seat_key, student_key
from rhi_common.host_requests import HostRequest, to_event
from rhi_common.host_settings import HostSettings
from rhi_hosts import cloudwatch, images, metrics
from rhi_hosts import handler as api_handler
from rhi_hosts.decide import (
    Decision,
    Deletion,
    End,
    Inputs,
    InstanceWrite,
    RowMark,
    SeatFreed,
    SeatMark,
    Termination,
    decide,
)
from rhi_hosts.launch import give_back, take_back
from rhi_hosts.sweeper_reads import read

LOGGER = logging.getLogger("rhi_hosts.sweeper")
LOGGER.setLevel(logging.INFO)

_CONDITION_FAILED = "ConditionalCheckFailedException"
_CANCELLED = "TransactionCanceledException"
# The variable that holds the hosts stack's own ID, and its form: a stack's ARN.
HOSTS_STACK_VARIABLE = "RHI_HOSTS_STACK"
STACK_ID = re.compile(r"arn:[a-z-]+:cloudformation:[a-z0-9-]+:[0-9]{12}:stack/[A-Za-z][A-Za-z0-9-]*/[0-9a-f-]+")
# The line of a completed run whose numbers CloudWatch did not take.
PUBLICATION_FAILED = "The sweeper's run completed and its numbers were not published to CloudWatch."


class ActKind(StrEnum):
    """The kinds of act of a decision, as `failed_acts` and the log lines name them."""

    ROW_MARK = "row_mark"
    END = "end"
    INSTANCE_WRITE = "instance_write"
    ENROLMENT = "enrolment"
    REVOCATION = "revocation"
    TERMINATION = "termination"
    DELETION = "deletion"
    SEAT_FREED = "seat_freed"
    SEAT_MARK = "seat_mark"


class Outcome(StrEnum):
    """What an act came to: applied, refused by its condition (another writer's), or failed."""

    APPLIED = "applied"
    ANOTHER_WRITER = "another_writer"
    FAILED = "failed"


class DeletionReason(StrEnum):
    """Why a row is deleted with its counts."""

    # A `launching` row whose launch EC2 never answered, taken back.
    TAKEN_BACK = "taken_back"
    # An `ending` row at its end.
    ENDED = "ended"


@dataclass(frozen=True)
class Clients:
    """The EC2, Lambda, CloudWatch and CloudFormation clients of the AWS SDK, the host issuer's
    function name and the hosts stack's own ID."""

    ec2: Any
    functions: Any
    host_issuer_function: str
    cloudwatch: Any
    cloudformation: Any
    hosts_stack: str


@dataclass(frozen=True)
class Tables:
    """The hosts and keys tables, as table resources of the AWS SDK."""

    hosts: Any
    keys: Any


@dataclass(frozen=True)
class Comparison:
    """The comparison's three numbers, which name no student (`rhi_common.host_counts.HostCounts`)."""

    class_difference: int
    students_difference: int
    differing_counts: int


@dataclass(frozen=True)
class SweeperRun:
    """What one run read, decided and could not do.

    `inputs` carries the completeness of each read (`inputs.reads`); `failed_acts` counts the acts
    that failed, by kind; `comparison` is `None` unless the hosts table's read was complete;
    `read_errors` is the class of the first error of each read that had one.
    """

    inputs: Inputs
    decision: Decision
    failed_acts: Mapping[str, int]
    completed: bool
    comparison: Comparison | None
    read_errors: Mapping[str, str]

    def summary(self) -> dict[str, Any]:
        """The run's summary, as its log line and the function's answer hold it: none of it per student."""
        reads = self.inputs.reads
        decision = self.decision
        return {
            "event": "sweeper_run",
            "completed": self.completed,
            "incomplete_reads": sorted(name for name, done in vars(reads).items() if not done),
            "read_errors": dict(sorted(self.read_errors.items())),
            "ends": dict(sorted(Counter(end.reason.value for end in decision.ends).items())),
            "failed_starts": dict(decision.failed_starts),
            "terminations": dict(sorted(Counter(each.reason.value for each in decision.terminations).items())),
            "failed_acts": dict(sorted(self.failed_acts.items())),
            "comparison": None if self.comparison is None else vars(self.comparison),
        }


def _log(record: Mapping[str, Any]) -> None:
    LOGGER.info(json.dumps(record, sort_keys=True))


def _host_fields(row: HostRow | None) -> dict[str, Any]:
    """What a line of a host holds of its row: never its key's hash or its SSH host key."""
    if row is None:
        return {}
    fields: dict[str, Any] = {"alias": row.alias, "name": row.name, "size": row.size}
    if row.instance_id is not None:
        fields["instance_id"] = row.instance_id
    if row.private_address is not None:
        fields["private_address"] = row.private_address
    return fields


def _condition_lost(error: ClientError) -> bool:
    """Whether a write's error is its condition failing, alone or within a cancelled transaction."""
    code = error.response.get("Error", {}).get("Code")
    if code == _CONDITION_FAILED:
        return True
    reasons = error.response.get("CancellationReasons") or []
    return code == _CANCELLED and any(reason.get("Code") == "ConditionalCheckFailed" for reason in reasons)


class _Run:
    """The acts of one run, each tried once, with what each came to."""

    def __init__(self, clients: Clients, tables: Tables, inputs: Inputs) -> None:
        self.clients, self.tables, self.inputs = clients, tables, inputs
        self.failed: Counter[str] = Counter()
        self.tried = 0
        self.rows = {(row.github_id, row.name): row for row in inputs.rows}

    def act(self, kind: ActKind, write: Callable[[], Outcome], fields: Mapping[str, Any]) -> None:
        """Tries one act and logs one line of it; an error of the SDK fails it and stops nothing else."""
        self.tried += 1
        line: dict[str, Any] = {"event": "sweeper_act", "act": kind.value, "at": self.inputs.now, **fields}
        try:
            outcome = write()
        except ClientError as error:
            if _condition_lost(error):
                outcome = Outcome.ANOTHER_WRITER
            else:
                outcome = Outcome.FAILED
                line["error"] = type(error).__name__
        except Exception as error:  # noqa: BLE001 - any other error fails the act alone: a response the SDK cannot parse, or a stand-in's
            outcome = Outcome.FAILED
            line["error"] = type(error).__name__
        if outcome is Outcome.FAILED:
            self.failed[kind.value] += 1
        line["outcome"] = outcome.value
        _log(line)

    def row(self, github_id: int, name: str) -> HostRow:
        return self.rows[(github_id, name)]

    def row_mark(self, mark: RowMark) -> Outcome:
        row = self.row(mark.github_id, mark.name)
        names = {"#unseen": "unseen_since", "#launch": "launch_id", "#state": "state"}
        values: dict[str, Any] = {":launch": mark.launch_id, ":state": mark.state.value}
        if mark.unseen_since is None:
            update = "REMOVE #unseen"
        else:
            update = "SET #unseen = :unseen"
            values[":unseen"] = mark.unseen_since
        self.tables.hosts.update_item(
            Key=row.key(),
            UpdateExpression=update,
            ConditionExpression="#launch = :launch AND #state = :state",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        return Outcome.APPLIED

    def end(self, end: End) -> Outcome:
        row = self.row(end.github_id, end.name)
        self.tables.hosts.update_item(
            Key=row.key(),
            UpdateExpression="SET #state = :ending, #since = :since, #version = #version + :one",
            ConditionExpression="#launch = :launch AND #state = :state AND #version = :version",
            ExpressionAttributeNames={
                "#state": "state",
                "#since": "ending_since",
                "#version": "version",
                "#launch": "launch_id",
            },
            ExpressionAttributeValues={
                ":ending": HostState.ENDING.value,
                ":since": end.ending_since,
                ":one": 1,
                ":launch": end.launch_id,
                ":state": end.state.value,
                ":version": end.version,
            },
        )
        return Outcome.APPLIED

    def instance_write(self, write: InstanceWrite) -> Outcome:
        row = self.row(write.github_id, write.name)
        self.tables.hosts.update_item(
            Key=row.key(),
            UpdateExpression="SET #instance = :instance, #address = :address, #zone = :zone, #version = #version + :one",
            ConditionExpression="#launch = :launch AND #state = :launching AND attribute_not_exists(#instance)",
            ExpressionAttributeNames={
                "#instance": "instance_id",
                "#address": "private_address",
                "#zone": "zone",
                "#version": "version",
                "#launch": "launch_id",
                "#state": "state",
            },
            ExpressionAttributeValues={
                ":instance": write.instance_id,
                ":address": write.private_address,
                ":zone": write.zone,
                ":one": 1,
                ":launch": write.launch_id,
                ":launching": HostState.LAUNCHING.value,
            },
        )
        return Outcome.APPLIED

    def ask(self, request: HostRequest) -> Outcome:
        self.clients.functions.invoke(
            FunctionName=self.clients.host_issuer_function,
            InvocationType="Event",
            Payload=json.dumps(to_event(request)).encode("utf-8"),
        )
        return Outcome.APPLIED

    def terminate(self, termination: Termination) -> Outcome:
        self.clients.ec2.terminate_instances(InstanceIds=[termination.instance_id])
        return Outcome.APPLIED

    def delete(self, deletion: Deletion) -> Outcome:
        """A `launching` row taken back as the hosts API takes it back, an `ending` one deleted by the
        same transaction on its state; a cancellation for another reason than a condition raises."""
        row = self.row(deletion.github_id, deletion.name)
        if row.state is HostState.LAUNCHING:
            landed = take_back(self.tables.hosts, row, strict=True)
        else:
            landed = give_back(self.tables.hosts, row)
        return Outcome.APPLIED if landed else Outcome.ANOTHER_WRITER

    def free(self, freed: SeatFreed) -> Outcome:
        """The seat freed and its holder's record deleted, in one transaction. The record goes only
        while it names that seat, or is absent: a record a new launch wrote for another seat, after
        the old one expired, stays. A record read naming another seat is the student's new one, and
        the seat is freed alone."""
        hosts = self.tables.hosts
        items: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": hosts.name,
                    "Key": seat_key(freed.number),
                    "UpdateExpression": "SET #state = :free REMOVE #holder, #empty, #expires",
                    "ConditionExpression": "#state = :draining AND #holder = :holder AND #empty = :empty",
                    "ExpressionAttributeNames": {
                        "#state": "state",
                        "#holder": "holder",
                        "#empty": "empty_since",
                        "#expires": "expires_at",
                    },
                    "ExpressionAttributeValues": {
                        ":free": SeatState.FREE.value,
                        ":draining": freed.state.value,
                        ":holder": freed.holder,
                        ":empty": freed.empty_since,
                    },
                }
            },
        ]
        if freed.student is None or freed.student.seat == freed.number:
            items.append(
                {
                    "Delete": {
                        "TableName": hosts.name,
                        "Key": student_key(freed.holder),
                        "ConditionExpression": "attribute_not_exists(#seat) OR #seat = :seat",
                        "ExpressionAttributeNames": {"#seat": "seat"},
                        "ExpressionAttributeValues": {":seat": freed.number},
                    }
                }
            )
        hosts.meta.client.transact_write_items(TransactItems=items)
        return Outcome.APPLIED

    def seat_mark(self, mark: SeatMark) -> Outcome:
        names = {"#empty": "empty_since", "#state": "state", "#holder": "holder"}
        values: dict[str, Any] = {":state": mark.state.value, ":holder": mark.holder}
        if mark.empty_since is None:
            update = "REMOVE #empty"
        else:
            update = "SET #empty = :empty"
            values[":empty"] = mark.empty_since
        self.tables.hosts.update_item(
            Key=seat_key(mark.number),
            UpdateExpression=update,
            ConditionExpression="#state = :state AND #holder = :holder",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        return Outcome.APPLIED

    def termination_fields(self, termination: Termination) -> dict[str, Any]:
        """The line of a terminated instance: its row's fields when exactly one row is the instance's,
        the one naming it or, with none naming it, the one naming no instance that carries its launch.
        Rows that share a launch ID, or a partial read of the hosts table with no row naming the
        instance, leave the host unnamed rather than name the wrong student's."""
        rows = self.inputs.rows
        candidates = [row for row in rows if row.instance_id == termination.instance_id]
        # A row naming no instance is the instance's only when the read shows every row: the row
        # that names it may be on a page a partial scan did not return.
        if not candidates and self.inputs.reads.hosts_table:
            launches = {each.launch_id for each in self.inputs.instances if each.instance_id == termination.instance_id}
            candidates = [row for row in rows if row.instance_id is None and row.launch_id in launches]
        named = candidates[0] if len(candidates) == 1 else None
        return {**_host_fields(named), "instance_id": termination.instance_id, "reason": termination.reason.value}

    def apply(self, decision: Decision) -> None:
        """Every act of the decision, each tried once: a row's marks before its end."""
        for mark in (*decision.row_marks_set, *decision.row_marks_cleared):
            fields = {**_host_fields(self.row(mark.github_id, mark.name)), "unseen_since": mark.unseen_since}
            self.act(ActKind.ROW_MARK, lambda mark=mark: self.row_mark(mark), fields)
        for end in decision.ends:
            fields = {**_host_fields(self.row(end.github_id, end.name)), "reason": end.reason.value}
            self.act(ActKind.END, lambda end=end: self.end(end), fields)
        for write in decision.instance_writes:
            fields = {
                **_host_fields(self.row(write.github_id, write.name)),
                "instance_id": write.instance_id,
                "private_address": write.private_address,
                "reason": "instance_found",
            }
            self.act(ActKind.INSTANCE_WRITE, lambda write=write: self.instance_write(write), fields)
        for kind, requests in ((ActKind.ENROLMENT, decision.enrolments), (ActKind.REVOCATION, decision.revocations)):
            for request in requests:
                fields = _host_fields(self.row(request.github_id, request.name))
                self.act(kind, lambda request=request: self.ask(request), fields)
        for termination in decision.terminations:
            fields = self.termination_fields(termination)
            self.act(ActKind.TERMINATION, lambda termination=termination: self.terminate(termination), fields)
        for deletion in decision.deletions:
            reason = DeletionReason.TAKEN_BACK if deletion.state is HostState.LAUNCHING else DeletionReason.ENDED
            fields = {**_host_fields(self.row(deletion.github_id, deletion.name)), "reason": reason.value}
            self.act(ActKind.DELETION, lambda deletion=deletion: self.delete(deletion), fields)
        for freed in decision.seats_freed:
            self.act(ActKind.SEAT_FREED, lambda freed=freed: self.free(freed), {"seat": freed.number})
        for mark in (*decision.seat_marks_set, *decision.seat_marks_cleared):
            fields = {"seat": mark.number, "empty_since": mark.empty_since}
            self.act(ActKind.SEAT_MARK, lambda mark=mark: self.seat_mark(mark), fields)


def _acts(decision: Decision) -> int:
    """How many acts the decision holds."""
    lists = (
        decision.row_marks_set,
        decision.row_marks_cleared,
        decision.ends,
        decision.instance_writes,
        decision.enrolments,
        decision.revocations,
        decision.terminations,
        decision.deletions,
        decision.seats_freed,
        decision.seat_marks_set,
        decision.seat_marks_cleared,
    )
    return sum(len(each) for each in lists)


def run_once(
    clients: Clients, tables: Tables, settings: HostSettings, now: int, *, seat_groups: Mapping[int, str]
) -> SweeperRun:
    """One run at `now`, whole seconds since the epoch: read, decide, apply each act, log the summary.

    `seat_groups` is every seat's security group, by the seat's number, from the seats' variable.
    """
    reads = read(clients.ec2, tables.hosts, tables.keys, seat_groups)
    inputs = reads.inputs(settings, now)
    decision = decide(inputs)
    run = _Run(clients, tables, inputs)
    run.apply(decision)
    try:
        images.clean(clients.ec2, clients.cloudformation, clients.hosts_stack)
    except Exception as error:  # noqa: BLE001 - the cleanup stops no act and leaves whether the run completed as it was
        _log({"event": "sweeper_images", "error": type(error).__name__})
    comparison = None
    if inputs.reads.hosts_table and inputs.class_record is not None:
        counts = compare(inputs.rows, inputs.students, inputs.class_record)
        comparison = Comparison(counts.class_difference, counts.students_difference, counts.differing_counts)
    result = SweeperRun(
        inputs=inputs,
        decision=decision,
        failed_acts=MappingProxyType(dict(run.failed)),
        completed=not decision.incomplete and run.tried == _acts(decision),
        comparison=comparison,
        read_errors=reads.errors,
    )
    _log(result.summary())
    if result.completed:
        try:
            cloudwatch.publish(clients.cloudwatch, inputs)
        except Exception as error:  # noqa: BLE001 - a lost publication changes nothing of the run; the alarm on completed runs sees it
            _log({"event": "sweeper_publication", "message": PUBLICATION_FAILED, "error": type(error).__name__})
    return result


@dataclass(frozen=True)
class Environment:
    """What the function's environment names."""

    hosts_table: str
    keys_table: str
    host_issuer_function: str
    seat_groups: Mapping[int, str]
    settings: HostSettings
    hosts_stack: str


def _value(environ: Mapping[str, str], variable: str) -> str:
    if variable not in environ:
        raise api_handler.ConfigurationError(variable, "is not set")
    return environ[variable]


def _named(environ: Mapping[str, str], variable: str, form: re.Pattern[str], what: str) -> str:
    value = _value(environ, variable)
    if not form.fullmatch(value):
        raise api_handler.ConfigurationError(variable, f"is not {what}")
    return value


def read_environment(environ: Mapping[str, str]) -> Environment:
    """The six variables, each checked; one that is absent or malformed, or settings the module
    refuses, raises."""
    return Environment(
        hosts_table=_named(environ, api_handler.HOSTS_TABLE_VARIABLE, api_handler.TABLE_NAME, "a table's name"),
        keys_table=_named(environ, api_handler.KEYS_TABLE_VARIABLE, api_handler.TABLE_NAME, "a table's name"),
        host_issuer_function=_named(
            environ, api_handler.HOST_ISSUER_FUNCTION_VARIABLE, api_handler.FUNCTION_NAME, "a function's name"
        ),
        seat_groups=api_handler.read_seats(_value(environ, api_handler.SEATS_VARIABLE)),
        settings=api_handler.read_settings(_value(environ, api_handler.SETTINGS_VARIABLE)),
        hosts_stack=_named(environ, HOSTS_STACK_VARIABLE, STACK_ID, "a stack's ID"),
    )


def connect(environment: Environment) -> tuple[Clients, Tables]:
    """The clients and the tables, with the function's own credentials, made once per execution environment."""
    dynamodb = api_handler.dynamodb()
    clients = Clients(
        ec2=api_handler.client("ec2"),
        functions=api_handler.client("lambda"),
        host_issuer_function=environment.host_issuer_function,
        cloudwatch=api_handler.client("cloudwatch"),
        cloudformation=api_handler.client("cloudformation"),
        hosts_stack=environment.hosts_stack,
    )
    return clients, Tables(hosts=dynamodb.Table(environment.hosts_table), keys=dynamodb.Table(environment.keys_table))


def handler(
    event: object,
    context: object,
    environ: Mapping[str, str] | None = None,
    *,
    connector: Callable[[Environment], tuple[Clients, Tables]] = connect,
    clock: Callable[[], float] = time.time,
    writer: Callable[[], host_metrics.Writer] = api_handler.remote_writer,
) -> dict[str, Any]:
    """The Lambda entry point: one run per invocation, its series pushed at its end. The caller's
    event and context change nothing."""
    del event, context
    environment = read_environment(os.environ if environ is None else environ)
    clients, tables = connector(environment)
    started = clock()
    run = run_once(clients, tables, environment.settings, int(started), seat_groups=environment.seat_groups)
    series = metrics.sweeper_series(
        run, metrics.SWEEPER_COUNTERS, int(started * 1000), seat_numbers=environment.seat_groups.keys()
    )
    host_metrics.push(series, writer, metrics.SWEEPER_COUNTERS)
    return run.summary()
