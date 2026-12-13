"""The host issuer's samples and counters for one process, from what an enrolment attempt returns,
and the push at the end of an attempt: with no AWS."""

from __future__ import annotations

import dataclasses
import datetime
import json
import logging
from collections.abc import Iterable
from typing import Any

import pytest

from rhi_common import host_metrics
from rhi_common.host_metrics import Counters
from rhi_common.host_requests import HostAction, HostRequest, to_event
from rhi_common.remote_write import Series
from rhi_issuer import host_handler
from rhi_issuer.host_enrol import Attempt, Outcome
from rhi_issuer.host_metrics import attempt_series
from rhi_issuer.host_revoke import RevokeOutcome

MS = 1_800_000_000_250
PROCESS = ("process", host_metrics.PROCESS)
READY = Attempt(Outcome.ENROLLED, size="medium", created_at=1000, launch_time=1030, enrolled_at=1150)
LAUNCH = "0123456789abcdef0123456789abcdef"
ENROL = to_event(HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=HostAction.ENROL))
REVOKE = to_event(HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=HostAction.REVOKE))


def by_name(series: list[Series], name: str) -> list[Series]:
    return [one for one in series if one.name == name]


def test_the_outcomes_are_the_attempts() -> None:
    assert host_metrics.OUTCOMES == tuple(outcome.value for outcome in Outcome)
    assert host_metrics.NOT_FAILED <= set(host_metrics.OUTCOMES)


def test_a_host_made_ready_gives_one_sample_of_each_duration() -> None:
    series = attempt_series(READY, Counters(), MS)
    labels = (("size", "medium"), PROCESS)
    assert by_name(series, host_metrics.LAUNCH_TO_READY) == [Series(host_metrics.LAUNCH_TO_READY, labels, ((150.0, MS),))]
    assert by_name(series, host_metrics.ENROLMENT) == [Series(host_metrics.ENROLMENT, labels, ((120.0, MS),))]


@pytest.mark.parametrize("outcome", [outcome for outcome in Outcome if outcome is not Outcome.ENROLLED])
def test_an_attempt_that_made_no_host_ready_gives_no_duration(outcome: Outcome) -> None:
    series = attempt_series(Attempt(outcome, size="small", created_at=1000, launch_time=1030), Counters(), MS)
    assert {one.name for one in series} == {host_metrics.ENROLMENT_ATTEMPTS}


def test_every_attempt_is_counted_by_its_outcome_from_zero() -> None:
    counters = Counters()
    for outcome in Outcome:
        attempt_series(Attempt(outcome), counters, MS)
    series = attempt_series(READY, counters, MS)
    counted = {one.labels: one.samples[-1][0] for one in by_name(series, host_metrics.ENROLMENT_ATTEMPTS)}
    assert counted == {(("outcome", o.value), PROCESS): 2 if o is Outcome.ENROLLED else 1 for o in Outcome}
    # Each push one millisecond later than the one before; every series carries process.
    assert {one.samples[-1][1] for one in series} == {MS + len(Outcome)}
    assert all(PROCESS in one.labels for one in series)
    first = attempt_series(Attempt(Outcome.OTHER), Counters(), MS)
    assert first[0].samples == ((0.0, MS - 1), (1.0, MS))


class Writer:
    def __init__(self, *, refuse: bool = False) -> None:
        self.pushed: list[list[Series]] = []
        self.refuse = refuse

    def push(self, series: Iterable[Series]) -> None:
        self.pushed.append(list(series))
        if self.refuse:
            raise ConnectionError("text-from-aws")


def issuer(writer: Writer, counters: Counters, monkeypatch: pytest.MonkeyPatch) -> host_handler.HostIssuer:
    monkeypatch.setattr(host_handler, "attempt_enrolment", lambda request, **_: READY)
    monkeypatch.setattr(host_handler, "revoke_host_key", lambda request, **_: RevokeOutcome.REVOKED)
    return host_handler.HostIssuer(
        hosts=None,
        keys=None,
        roster=None,
        ec2=None,
        ssm=None,
        document="doc",
        course_end=datetime.date(2027, 6, 30),
        writer=lambda: writer,
        counters=counters,
    )


def test_a_revocation_and_a_refused_request_push_and_count_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    writer, counters = Writer(), Counters()
    entry = issuer(writer, counters, monkeypatch)
    assert entry.answer(REVOKE) == {"outcome": "revoked"}
    assert entry.answer({"not": "a request"})["outcome"] == "request_refused"
    assert (writer.pushed, counters.counts) == ([], {})

    entry.answer(ENROL)
    (pushed,) = writer.pushed
    assert {one.name for one in pushed} == {
        host_metrics.ENROLMENT_ATTEMPTS,
        host_metrics.LAUNCH_TO_READY,
        host_metrics.ENROLMENT,
    }


def test_a_push_that_fails_leaves_the_attempt_as_it_was(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    landed = issuer(Writer(), Counters(), monkeypatch).answer(ENROL)
    refused = issuer(Writer(refuse=True), Counters(), monkeypatch).answer(ENROL)

    def unmade() -> Any:
        raise KeyError(host_metrics.REMOTE_WRITE_URL_VARIABLE)

    absent = dataclasses.replace(issuer(Writer(), Counters(), monkeypatch), writer=unmade).answer(ENROL)

    assert landed == refused == absent == host_handler._answer(READY)
    failures = [json.loads(r.getMessage()) for r in caplog.records if r.name == host_metrics.LOGGER.name]
    assert [line["error"] for line in failures] == ["ConnectionError", "KeyError"]
    assert all(line["message"] == host_metrics.PUSH_FAILED for line in failures)
    assert all("text-from-aws" not in r.getMessage() for r in caplog.records)
