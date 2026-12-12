"""The instructor's commands on the agent hosts, and the sweeper's runs (agent hosts, sections 5.1,
8.4, 8.5 and 9).

The commands:

- `listing` (`host ls`): every host row, the vCPUs in use against the class cap, the seats held and
  draining, and the setting of launches with its cutoff;
- `remove` (`host rm`): ends a student's hosts, by alias, one of them by its name, or every host,
  each row's end put at the present moment with `rhi_common.hosts.removed`;
- `set_launches` (`host close` and `host open`): writes the setting of launches in the class record
  and, for `close --now`, a cutoff at the present moment, before which every host created has ended;
- `run_sweeper`: asks the sweeper for a run now, as `rhi_admin.pools.run_scaler` asks the scaler.

`close` and `open` write the class record, `rm` writes rows, and each then asks the sweeper for a
run: the sweeper is the only role that terminates a host (section 5.1), and nothing here calls EC2.

**Every write is conditional.** A row is written on the launch ID, the state and the version that
`removed` names; the class record on the setting of launches and the cutoff that were read, or on
its absence. A write that meets a changed item reads it again and decides again, so it never writes
over a change it did not see; a row is only ever ended for the launch that was read, never for one
that took its key since. `close` and `open` never write the vCPUs in use, which every launch
and every end move: an absent record is written with 0 vCPUs only when it holds none. A cutoff never
moves back, so a clock behind the one that wrote it writes none, and `open` leaves it where it is,
so reopening brings no host back.

**What the output holds.** Aliases, host names, sizes, states and times: what the instructor's own
terminal may show (section 10). No instance ID, address, key hash, launch ID or GitHub ID.

The cap is the one the running system decides from: the settings the sweeper's construct gave its
function (`RHI_HOSTS_SETTINGS`), parsed with `rhi_common.host_settings`. A parked stage keeps the
table and holds no sweeper (section 8.5): `ls` lists what the table holds, with no cap, and `rm`,
`close` and `open` are refused, having written nothing.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from botocore.exceptions import ClientError

from rhi_admin.pools import RUN_UNDER_WAY
from rhi_admin.roster import AdminError
from rhi_common.host_records import (
    CLASS_KEY,
    PARTITION,
    ClassRecord,
    HostRow,
    HostState,
    ItemKind,
    Launches,
    Seat,
    SeatState,
    StudentRecord,
    class_record_from_item,
    item_kind,
)
from rhi_common.host_settings import HostSettingsError, parse_host_settings
from rhi_common.hosts import Change, removed

# The environment variable of the sweeper's function that holds the hosts' settings (`rhi_hosts.handler`).
HOSTS_SETTINGS = "RHI_HOSTS_SETTINGS"
# The sweeper's log group, which says why a run failed.
SWEEPER_LOG_GROUP = "/rhi/hosts/sweeper"
# What refuses a command that writes when the hosts stack holds no sweeper.
PARKED = "the hosts stack holds no sweeper, as while the endpoint is parked"
NO_SWEEPER = f"no host can be changed: {PARKED}"
# How many times a write that meets a changed item is made again from a new read, before the command gives up.
ATTEMPTS = 5


@dataclass(frozen=True)
class Hosts:
    """What the commands act on: the hosts table (a boto3 table resource), a Lambda client and the
    deployed name of the sweeper's function, `None` when the hosts stack holds no sweeper, as while
    the endpoint is parked: the table is still there."""

    table: Any
    functions: Any
    sweeper: str | None


class SweeperBusy(AdminError):
    """The sweeper was asked for a run while one is under way: its next run is within a minute."""


@dataclass(frozen=True)
class Contents:
    """What the hosts table holds: its rows, its students' records, its seats and the class record
    (as an absent one reads)."""

    rows: list[HostRow] = field(default_factory=list)
    seats: list[Seat] = field(default_factory=list)
    class_record: ClassRecord = field(default_factory=lambda: class_record_from_item(None))
    students: list[StudentRecord] = field(default_factory=list)


def read(hosts: Hosts) -> Contents:
    """Every item of the hosts table, every page, with consistent reads. An item that is not its
    record is a `RecordError`, and a failed call the SDK's error."""
    items: list[Mapping[str, Any]] = []
    page: dict[str, Any] = {}
    while True:
        answer = hosts.table.scan(ConsistentRead=True, **page)
        items.extend(answer.get("Items", []))
        if "LastEvaluatedKey" not in answer:
            break
        page = {"ExclusiveStartKey": answer["LastEvaluatedKey"]}
    return contents(items)


def contents(items: Iterable[Mapping[str, Any]]) -> Contents:
    """The hosts table's records, from its items: an item that is not its record is a `RecordError`."""
    rows: list[HostRow] = []
    students: list[StudentRecord] = []
    seats: list[Seat] = []
    class_item = None
    for item in items:
        kind = item_kind(item)
        if kind is ItemKind.HOST_ROW:
            rows.append(HostRow.from_item(item))
        elif kind is ItemKind.STUDENT:
            students.append(StudentRecord.from_item(item))
        elif kind is ItemKind.SEAT:
            seats.append(Seat.from_item(item))
        elif kind is ItemKind.CLASS:
            class_item = item
    rows.sort(key=lambda row: (row.alias, row.name))
    return Contents(rows=rows, seats=seats, class_record=class_record_from_item(class_item), students=students)


def max_vcpus(hosts: Hosts) -> int | None:
    """The class cap, from the settings of the sweeper's function; `None` when there is no sweeper."""
    if hosts.sweeper is None:
        return None
    configuration = hosts.functions.get_function_configuration(FunctionName=hosts.sweeper)
    text = configuration.get("Environment", {}).get("Variables", {}).get(HOSTS_SETTINGS)
    try:
        return parse_host_settings(json.loads(text or "")).max_vcpus
    except (ValueError, HostSettingsError):
        raise AdminError("the sweeper's function does not hold the hosts' settings") from None


def show_time(at: int) -> str:
    """A time as the commands show it: UTC, to the minute."""
    return datetime.datetime.fromtimestamp(at, tz=datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")


def launches_line(record: ClassRecord) -> str:
    """The setting of launches, and the cutoff when there is one."""
    cutoff = "" if record.cutoff is None else f", cutoff {show_time(record.cutoff)}"
    return f"launches: {record.launches.value}{cutoff}"


def listing(hosts: Hosts, *, now: int) -> list[str]:
    """What `ls` prints: a header, one line per row sorted by alias and name, then the vCPUs in use
    against the cap, the seats held and draining, and the setting of launches."""
    contents = read(hosts)
    cutoff = contents.class_record.cutoff
    lines = ["alias\tname\tsize\tstate\tage_minutes\tminutes_left"]
    for row in contents.rows:
        age = max(0, now - row.created_at) // 60
        # A host created before the cutoff has ended (section 5.1), and an `ending` one is being
        # terminated now, whatever its row's end says: the sweeper ends a host early without moving it.
        ended = row.state is HostState.ENDING or (cutoff is not None and row.created_at < cutoff)
        left = 0 if ended else max(0, min(row.ends_at, row.latest_end) - now) // 60
        lines.append(f"{row.alias}\t{row.name}\t{row.size}\t{row.state.value}\t{age}\t{left}")
    cap = max_vcpus(hosts)
    in_use = contents.class_record.vcpus_in_use
    lines.append(f"vCPUs in use: {in_use} of {cap}" if cap is not None else f"vCPUs in use: {in_use} (no cap: {PARKED})")
    held = sum(seat.state is SeatState.HELD for seat in contents.seats)
    draining = sum(seat.state is SeatState.DRAINING for seat in contents.seats)
    lines.append(f"seats: {held} held, {draining} draining")
    lines.append(launches_line(contents.class_record))
    return lines


def _needs_sweeper(hosts: Hosts) -> None:
    if hosts.sweeper is None:
        raise AdminError(NO_SWEEPER)


def _write_end(hosts: Hosts, change: Change) -> bool:
    """Writes the row's new end and version on the launch ID, the state and the version read; `False`
    when another writer got there first."""
    try:
        hosts.table.update_item(
            Key=change.row.key(),
            UpdateExpression="SET #end = :end, #version = :next",
            ConditionExpression="#launch = :launch AND #state = :state AND #version = :version",
            ExpressionAttributeNames={"#end": "ends_at", "#version": "version", "#launch": "launch_id", "#state": "state"},
            ExpressionAttributeValues={
                ":end": change.row.ends_at,
                ":next": change.row.version,
                ":launch": change.launch_id,
                ":state": change.state.value,
                ":version": change.version,
            },
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise
    return True


def _end(hosts: Hosts, row: HostRow, now: int) -> HostRow | None:
    """The row as written with its end at `now`, or `None` when there was nothing to write: it is
    ending, its end has passed, or the launch that was read is gone. The row's key can hold another
    launch after it, of another alias even: that one was not chosen, and is left as it is."""
    launch_id = row.launch_id
    for _ in range(ATTEMPTS):
        change = removed(row, now)
        if change is None:
            return None
        if _write_end(hosts, change):
            return change.row
        item = hosts.table.get_item(Key=row.key(), ConsistentRead=True).get("Item")
        if item is None or item.get("launch_id") != launch_id:
            return None
        row = HostRow.from_item(item)
    raise AdminError(f"the host {row.alias}/{row.name} kept changing while it was being ended; try again")


def remove(hosts: Hosts, *, now: int, alias: str | None, name: str | None = None) -> Iterator[tuple[HostRow, bool]]:
    """Ends the hosts of the student of that alias, the one of that name, or every host when `alias`
    is `None`: each row and whether its end was written. A row that is ending or whose end has
    passed is left as it is. A name the alias holds no row of is refused, before any write."""
    _needs_sweeper(hosts)
    rows = read(hosts).rows
    if alias is not None:
        rows = [row for row in rows if row.alias == alias and (name is None or row.name == name)]
        if name is not None and not rows:
            raise AdminError(f"the student {alias} has no host named {name}")
    for row in rows:
        written = _end(hosts, row, now)
        yield (row if written is None else written), written is not None


def set_launches(hosts: Hosts, launches: Launches, *, cutoff_at: int | None = None) -> ClassRecord:
    """Writes the setting of launches in the class record and, with `cutoff_at`, a cutoff there
    unless the record holds a later one; the record as written. The vCPUs in use are never
    written, except 0 in a record that was absent and holds none."""
    _needs_sweeper(hosts)
    for _ in range(ATTEMPTS):
        item = hosts.table.get_item(Key=CLASS_KEY, ConsistentRead=True).get("Item")
        record = class_record_from_item(item)
        cutoff = record.cutoff
        if cutoff_at is not None and (cutoff is None or cutoff_at > cutoff):
            cutoff = cutoff_at
        names = {"#launches": "launches"}
        values: dict[str, object] = {":launches": launches.value}
        sets = ["#launches = :launches"]
        if item is None:
            names["#partition"], names["#vcpus"] = PARTITION, "vcpus_in_use"
            values[":zero"] = 0
            sets.append("#vcpus = if_not_exists(#vcpus, :zero)")
            condition = "attribute_not_exists(#partition)"
        else:
            values[":read"] = record.launches.value
            names["#cutoff"] = "cutoff"
            if record.cutoff is None:
                condition = "#launches = :read AND attribute_not_exists(#cutoff)"
            else:
                values[":read_cutoff"] = record.cutoff
                condition = "#launches = :read AND #cutoff = :read_cutoff"
        if cutoff != record.cutoff:
            names["#cutoff"] = "cutoff"
            values[":cutoff"] = cutoff
            sets.append("#cutoff = :cutoff")
        try:
            hosts.table.update_item(
                Key=CLASS_KEY,
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise
        return ClassRecord(vcpus_in_use=record.vcpus_in_use, launches=launches, cutoff=cutoff)
    raise AdminError("the class record kept changing while launches were being set; try again")


def run_sweeper(*, hosts: Hosts) -> None:
    """One run of the sweeper now: one synchronous invocation of its function, with an empty payload."""
    _needs_sweeper(hosts)
    try:
        answer = hosts.functions.invoke(FunctionName=hosts.sweeper, InvocationType="RequestResponse", Payload=b"{}")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "TooManyRequestsException":
            raise
        # Its reserved concurrency is 1: a run under way refuses a second one, and Lambda names that
        # limit as the reason. Any other reason (the rate of the requests) says nothing of a run.
        if error.response.get("Reason") == RUN_UNDER_WAY:
            raise SweeperBusy("the sweeper is already running; its next run is within a minute") from None
        raise AdminError("Lambda throttled the request for a run of the sweeper, which did not run for it; its next run is within a minute") from None
    if answer.get("FunctionError"):
        raise AdminError(f"the sweeper's run failed; its log group {SWEEPER_LOG_GROUP} says why")
    # The run's summary (`rhi_hosts.sweeper.SweeperRun.summary`) says whether it completed and which of
    # its acts failed: a read that failed, the hosts table's among them, or an act tried that failed (an
    # end, a termination), is a run that did not apply the change.
    try:
        summary = json.loads(answer["Payload"].read())
    except (KeyError, ValueError):
        summary = None
    if not isinstance(summary, dict) or summary.get("completed") is not True:
        raise AdminError(f"the sweeper's run did not complete; its log group {SWEEPER_LOG_GROUP} says why")
    failed = summary.get("failed_acts")
    if not isinstance(failed, dict) or any(failed.values()):
        raise AdminError(f"an act of the sweeper's run failed; its log group {SWEEPER_LOG_GROUP} says why")


def swept(hosts: Hosts) -> bool:
    """Asks the sweeper for a run after a write; whether it ran. It did not when a run is under way:
    the next run is within a minute. A run that fails, or that Lambda throttles for another reason,
    is the command's failure."""
    try:
        run_sweeper(hosts=hosts)
    except SweeperBusy:
        return False
    return True

