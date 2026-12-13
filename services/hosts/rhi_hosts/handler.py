"""The hosts API's function: one load balancer event, one answer (agent hosts, sections 2 and 5.3).

What the function reads from its environment, which the hosts stack sets:

| Variable | What it holds |
| --- | --- |
| `RHI_HOSTS_TABLE`, `RHI_KEYS_TABLE` | The names of the hosts table and of the keys table |
| `RHI_COURSE_END` | The course end date, as YYYY-MM-DD |
| `RHI_HOST_LAUNCH_TEMPLATE` | The hosts' launch template's ID |
| `RHI_HOST_SEATS` | A JSON object from each seat's number, a whole number from 1, to its security group's ID |
| `RHI_HOST_SUBNETS` | A JSON list of `[zone, subnet]` pairs, in the order of the VPC's zones |
| `RHI_HOST_ISSUER_FUNCTION`, `RHI_SWEEPER_FUNCTION` | The names of the two functions the API invokes |
| `RHI_HOSTS_SETTINGS` | The JSON form of the configuration's `hosts` table (`rhi_common.host_settings`) |
| `RHI_REMOTE_WRITE_URL` | The workspace's remote-write address, read only to push the metrics |

The subnets are a list, not an object, because a zone's name is a token at synthesis and cannot be
a JSON object's key there. A variable that is absent or malformed raises, and the function then
answers nothing: a misconfigured deployment fails loudly, and its errors raise the API's alarm.
The sweeper reads the same seats and settings with `read_seats` and `read_settings`.

The route `connect` needs no variable more: its EC2 Instance Connect client, its region and its
credentials are the function's runtime's, as the SDK's own chain finds them, and its Systems
Manager client is made from one frozen set of those credentials for each session it starts.

The function is the target of a load balancer: `handler` takes its event (`httpMethod`, `path`,
`multiValueHeaders` or `headers`, `body`, `isBase64Encoded`) and returns its answer (`statusCode`,
`multiValueHeaders` or `headers` as the event had them, `body`, `isBase64Encoded`). Its target
group turns multi-value headers on (the hosts stack): only then does the event show a request
that sent two `Authorization` headers, which is refused; with them off the load balancer passes
the last one alone.

At the end of an invocation whose launch or connection changed a count, a launch whose transaction
landed before a call that raised included, the function pushes its process's counters to the workspace (`rhi_hosts.metrics.api_series`), with its runtime's region and
credentials. A push that fails, its address absent included, is logged with one fixed line
(`rhi_common.host_metrics.push`) and changes nothing of the answer.
"""

from __future__ import annotations

import datetime
import functools
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

import boto3
from botocore.credentials import ReadOnlyCredentials

from rhi_common import host_metrics
from rhi_common.host_settings import HostSettings, parse_host_settings
from rhi_common.remote_write import RemoteWriter
from rhi_hosts import metrics
from rhi_hosts.api import Answer, HostsApi, LaunchOutcome

HOSTS_TABLE_VARIABLE = "RHI_HOSTS_TABLE"
KEYS_TABLE_VARIABLE = "RHI_KEYS_TABLE"
COURSE_END_VARIABLE = "RHI_COURSE_END"
LAUNCH_TEMPLATE_VARIABLE = "RHI_HOST_LAUNCH_TEMPLATE"
SEATS_VARIABLE = "RHI_HOST_SEATS"
SUBNETS_VARIABLE = "RHI_HOST_SUBNETS"
HOST_ISSUER_FUNCTION_VARIABLE = "RHI_HOST_ISSUER_FUNCTION"
SWEEPER_FUNCTION_VARIABLE = "RHI_SWEEPER_FUNCTION"
SETTINGS_VARIABLE = "RHI_HOSTS_SETTINGS"

# The forms of what the environment names: an EC2 ID has 8 or 17 hexadecimal digits after its prefix.
_EC2_ID = r"[0-9a-f]{8}(?:[0-9a-f]{9})?"
_SEAT_NUMBER = re.compile(r"[1-9][0-9]*", re.ASCII)
_SECURITY_GROUP = re.compile(rf"sg-{_EC2_ID}", re.ASCII)
_SUBNET = re.compile(rf"subnet-{_EC2_ID}", re.ASCII)
_LAUNCH_TEMPLATE = re.compile(rf"lt-{_EC2_ID}", re.ASCII)
_ZONE = re.compile(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9][a-z]", re.ASCII)
_TABLE = re.compile(r"[A-Za-z0-9_.-]{3,255}", re.ASCII)
_FUNCTION = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)


class ConfigurationError(ValueError):
    """A variable of the environment that is malformed; the message names the variable, never its value."""

    def __init__(self, variable: str, problem: str) -> None:
        super().__init__(f"{variable} {problem}")
        self.variable = variable


def _json(variable: str, text: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise ConfigurationError(variable, "is not JSON") from None


def read_seats(text: str) -> dict[int, str]:
    """The seats of `RHI_HOST_SEATS`: each seat's number, a whole number from 1, and its security
    group's ID. Anything else raises."""
    seats = _json(SEATS_VARIABLE, text)
    if not isinstance(seats, dict) or not seats:
        raise ConfigurationError(SEATS_VARIABLE, "is not a JSON object of seats")
    found: dict[int, str] = {}
    for number, group in seats.items():
        if not _SEAT_NUMBER.fullmatch(number):
            raise ConfigurationError(SEATS_VARIABLE, "names a seat that is not a whole number from 1")
        if not isinstance(group, str) or not _SECURITY_GROUP.fullmatch(group):
            raise ConfigurationError(SEATS_VARIABLE, "gives a seat a value that is not a security group's ID")
        found[int(number)] = group
    return found


def read_subnets(text: str) -> tuple[tuple[str, str], ...]:
    """The zones of `RHI_HOST_SUBNETS`, in order, each with its private subnet. Anything else raises."""
    pairs = _json(SUBNETS_VARIABLE, text)
    if not isinstance(pairs, list) or not pairs:
        raise ConfigurationError(SUBNETS_VARIABLE, "is not a JSON list of zones")
    zones: list[tuple[str, str]] = []
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(part, str) for part in pair):
            raise ConfigurationError(SUBNETS_VARIABLE, "holds an entry that is not a pair of a zone and a subnet")
        zone, subnet = pair
        if not _ZONE.fullmatch(zone) or not _SUBNET.fullmatch(subnet):
            raise ConfigurationError(SUBNETS_VARIABLE, "holds a zone or a subnet ID that is malformed")
        zones.append((zone, subnet))
    if len({zone for zone, _ in zones}) != len(zones) or len({subnet for _, subnet in zones}) != len(zones):
        raise ConfigurationError(SUBNETS_VARIABLE, "names a zone or a subnet twice")
    return tuple(zones)


def read_settings(text: str) -> HostSettings:
    """The hosts' settings of `RHI_HOSTS_SETTINGS`; a `HostSettingsError` or an error that names
    the variable for anything else."""
    return parse_host_settings(_json(SETTINGS_VARIABLE, text))


def _named(variable: str, form: re.Pattern[str], what: str) -> str:
    value = os.environ[variable]
    if not form.fullmatch(value):
        raise ConfigurationError(variable, f"is not {what}")
    return value


@functools.cache
def _dynamodb() -> Any:
    """The AWS SDK's DynamoDB resource, made once per execution environment."""
    return boto3.resource("dynamodb")


@functools.cache
def _client(service: str) -> Any:
    """A client of the AWS SDK, made once per execution environment."""
    return boto3.client(service)


@functools.cache
def _runtime() -> boto3.session.Session:
    """The AWS SDK's session of the execution environment: its region and its credentials."""
    return boto3.session.Session()


def _region() -> str:
    """The function's region, as the runtime gives it."""
    region = _runtime().region_name
    if not region:
        raise ConfigurationError("region", "is not given by the runtime")
    return region


def _credentials() -> ReadOnlyCredentials:
    """One frozen set of the function's credentials: the SDK renews them near their end, so what
    must be of one set takes it from one reading."""
    found = _runtime().get_credentials()
    if found is None:
        raise ConfigurationError("credentials", "are not given by the runtime")
    return found.get_frozen_credentials()


@functools.lru_cache(maxsize=2)
def _sessions(credentials: ReadOnlyCredentials) -> Any:
    """A Systems Manager client of one set of credentials, kept while the set is the runtime's."""
    return _runtime().client(
        "ssm",
        aws_access_key_id=credentials.access_key,
        aws_secret_access_key=credentials.secret_key,
        aws_session_token=credentials.token,
    )


def remote_writer() -> RemoteWriter:
    """The writer to the workspace of `RHI_REMOTE_WRITE_URL`, signed with the runtime's region and
    credentials; an absent variable, region or credentials raises."""
    url = os.environ[host_metrics.REMOTE_WRITE_URL_VARIABLE]
    found = _runtime().get_credentials()
    if found is None:
        raise ConfigurationError("credentials", "are not given by the runtime")
    return RemoteWriter(url, _region(), found)


# What the sweeper's entry shares with the API's (`rhi_hosts.sweeper`): the forms of a table's and a
# function's names, and the SDK's resource and clients of the execution environment.
TABLE_NAME = _TABLE
FUNCTION_NAME = _FUNCTION
dynamodb = _dynamodb
client = _client


def from_environment(
    *,
    ec2: Any = None,
    functions: Any = None,
    instance_connect: Any = None,
    sessions: Callable[[ReadOnlyCredentials], Any] | None = None,
    credentials: Callable[[], ReadOnlyCredentials] | None = None,
    region: str | None = None,
    clock: Callable[[], float] = time.time,
) -> HostsApi:
    """The API its environment describes; a variable that is absent or malformed raises. The
    credentials are read for each session a connection starts, never here."""
    hosts_table = _named(HOSTS_TABLE_VARIABLE, _TABLE, "a table's name")
    keys_table = _named(KEYS_TABLE_VARIABLE, _TABLE, "a table's name")
    course_end = datetime.date.fromisoformat(os.environ[COURSE_END_VARIABLE])
    launch_template = _named(LAUNCH_TEMPLATE_VARIABLE, _LAUNCH_TEMPLATE, "a launch template's ID")
    seats = read_seats(os.environ[SEATS_VARIABLE])
    zones = read_subnets(os.environ[SUBNETS_VARIABLE])
    host_issuer = _named(HOST_ISSUER_FUNCTION_VARIABLE, _FUNCTION, "a function's name")
    sweeper = _named(SWEEPER_FUNCTION_VARIABLE, _FUNCTION, "a function's name")
    settings = read_settings(os.environ[SETTINGS_VARIABLE])
    dynamodb = _dynamodb()
    return HostsApi(
        hosts=dynamodb.Table(hosts_table),
        keys=dynamodb.Table(keys_table),
        ec2=ec2 if ec2 is not None else _client("ec2"),
        functions=functions if functions is not None else _client("lambda"),
        settings=settings,
        course_end=course_end,
        launch_template_id=launch_template,
        seats=seats,
        zones=zones,
        host_issuer_function=host_issuer,
        sweeper_function=sweeper,
        instance_connect=instance_connect if instance_connect is not None else _client("ec2-instance-connect"),
        sessions=sessions if sessions is not None else _sessions,
        credentials=credentials if credentials is not None else _credentials,
        region=region if region is not None else _region(),
        clock=clock,
    )


def handler(
    event: Mapping[str, Any],
    context: object,
    *,
    writer: Callable[[], host_metrics.Writer] = remote_writer,
    clock: Callable[[], float] = time.time,
) -> Answer:
    """The function's entry point: one event of the load balancer, one answer. The launch's
    outcome, or the connection opened, is counted and the counters pushed when it changed one, the
    answer being the same whether the push lands or not. A launch whose transaction landed is counted even when a later
    call raises, and the error is raised as it was."""
    api = from_environment()
    landed: list[str] = []
    outcome = None
    try:
        answer, outcome = api.serve(event, landed=landed.append)
    finally:
        refusal, connected = (None, None) if outcome is None else (outcome.refusal, outcome.connected_size)
        counted = LaunchOutcome(landed[0] if landed else None, refusal, connected)
        series = metrics.api_series(counted, metrics.API_COUNTERS, int(clock() * 1000))
        if series:
            host_metrics.push(series, writer, metrics.API_COUNTERS)
    return answer
