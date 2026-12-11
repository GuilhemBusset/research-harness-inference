"""The host issuer's function entry (agent hosts, sections 5.1 and 6.3).

The hosts API and the sweeper invoke it with a request (`rhi_common.host_requests`): an event of
the action `enrol` makes one enrolment attempt (`rhi_issuer.host_enrol`), whose answer is
`{"outcome", "size", "created_at", "launch_time", "enrolled_at"}`, a value unknown being `null`;
an event of the action `revoke` makes one revocation of the host's key (`rhi_issuer.host_revoke`),
whose answer is `{"outcome"}`. Each writes its own log line. An event that is not a request is
answered `request_refused`, before any read.

What the function reads from its environment, once per event and before anything else, as
`rhi_issuer.handler` does:

- `RHI_HOSTS_TABLE`, `RHI_KEYS_TABLE` and `RHI_ROSTER_TABLE`, the names of the three tables;
- `RHI_ENROLMENT_DOCUMENT`, the name of the stack's enrolment document;
- `RHI_COURSE_END`, the course end date, as YYYY-MM-DD.

A variable that is absent, or a course end that is not a date, raises: the function then answers
nothing.
"""

from __future__ import annotations

import datetime
import functools
import json
import os
from dataclasses import asdict, dataclass, field
from typing import Any

import boto3

from rhi_common.host_requests import HostAction, RequestError, from_event
from rhi_issuer.host_enrol import LOGGER, Attempt, AttemptClock, Outcome, SystemAttemptClock, attempt_enrolment
from rhi_issuer.host_revoke import revoke_host_key

HOSTS_TABLE_VARIABLE = "RHI_HOSTS_TABLE"
KEYS_TABLE_VARIABLE = "RHI_KEYS_TABLE"
ROSTER_TABLE_VARIABLE = "RHI_ROSTER_TABLE"
ENROLMENT_DOCUMENT_VARIABLE = "RHI_ENROLMENT_DOCUMENT"
COURSE_END_VARIABLE = "RHI_COURSE_END"
VARIABLES = (
    HOSTS_TABLE_VARIABLE,
    KEYS_TABLE_VARIABLE,
    ROSTER_TABLE_VARIABLE,
    ENROLMENT_DOCUMENT_VARIABLE,
    COURSE_END_VARIABLE,
)


def _answer(attempt: Attempt) -> dict[str, object]:
    return {**asdict(attempt), "outcome": attempt.outcome.value}


@dataclass(frozen=True)
class HostIssuer:
    """The host issuer, with what its environment gives it: three table resources, two clients."""

    hosts: Any
    keys: Any
    roster: Any
    ec2: Any
    ssm: Any
    document: str
    course_end: datetime.date
    clock: AttemptClock = field(default_factory=SystemAttemptClock)

    def answer(self, event: object) -> dict[str, object]:
        """The answer to one event: one attempt for a request to enrol, one revocation for a request
        to revoke, `request_refused` otherwise."""
        try:
            request = from_event(event)
        except RequestError:
            LOGGER.info(json.dumps({"event": "request", "outcome": Outcome.REQUEST_REFUSED.value}, sort_keys=True))
            return _answer(Attempt(outcome=Outcome.REQUEST_REFUSED))
        if request.action is HostAction.REVOKE:
            outcome = revoke_host_key(
                request, hosts=self.hosts, keys=self.keys, clock=self.clock, course_end=self.course_end
            )
            return {"outcome": outcome.value}
        attempt = attempt_enrolment(
            request,
            hosts=self.hosts,
            keys=self.keys,
            roster=self.roster,
            ec2=self.ec2,
            ssm=self.ssm,
            clock=self.clock,
            document=self.document,
            course_end=self.course_end,
        )
        return _answer(attempt)


@functools.cache
def _dynamodb() -> Any:
    """The AWS SDK's DynamoDB resource, made once per execution environment."""
    return boto3.resource("dynamodb")


@functools.cache
def _ec2() -> Any:
    """The AWS SDK's EC2 client, made once per execution environment."""
    return boto3.client("ec2")


@functools.cache
def _ssm() -> Any:
    """The AWS SDK's Systems Manager client, made once per execution environment."""
    return boto3.client("ssm")


def from_environment() -> HostIssuer:
    """The host issuer its environment describes; a variable that is absent raises before any client is made."""
    hosts, keys, roster, document, course_end = (os.environ[name] for name in VARIABLES)
    end = datetime.date.fromisoformat(course_end)
    dynamodb = _dynamodb()
    return HostIssuer(
        hosts=dynamodb.Table(hosts),
        keys=dynamodb.Table(keys),
        roster=dynamodb.Table(roster),
        ec2=_ec2(),
        ssm=_ssm(),
        document=document,
        course_end=end,
    )


def handler(event: object, context: object) -> dict[str, object]:
    """The function's entry point: one event, at most one attempt or one revocation, one answer."""
    return from_environment().answer(event)
