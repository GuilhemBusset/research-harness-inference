"""The hosts API's causes and the answer of each (`rhi_common.host_causes`).

The names, the statuses and the Retry-After seconds are written here from the table of the agent
hosts design, section 5.3, and its section 17, and not read from the enumeration. The sentences are
the enumeration's: a test here checks where a sentence goes, not how it is worded.
"""

from __future__ import annotations

import json

import pytest

from rhi_cli.login import refusal
from rhi_common.causes import Cause
from rhi_common.host_causes import HostCause, render

# Cause: (status, seconds of Retry-After or None), as in the design's table.
DESIGN = {
    "invalid_key": (401, None),
    "not_found": (404, None),
    "request_refused": (400, None),
    "lifetime_limit": (400, None),
    "name_taken": (409, None),
    "not_ready": (409, 5),
    "host_limit": (429, None),
    "class_limit": (503, None),
    "hosts_closed": (503, None),
    "capacity_unavailable": (503, 60),
    "busy": (503, 10),
}
SHARED_WITH_THE_GATEWAY = ("invalid_key", "not_found", "request_refused", "capacity_unavailable")


def test_the_causes_are_the_designs() -> None:
    assert {cause.value: (cause.status, cause.retry_after) for cause in HostCause} == DESIGN
    for name in SHARED_WITH_THE_GATEWAY:
        assert (HostCause(name).value, HostCause(name).status) == (Cause(name).value, Cause(name).status)

    sentences = [cause.sentence for cause in HostCause]
    assert all(sentence.strip() for sentence in sentences)
    assert not any(character.isdigit() for sentence in sentences for character in sentence)
    assert len(set(sentences)) == len(DESIGN)


@pytest.mark.parametrize("name", DESIGN)
def test_a_cause_renders_as_its_status_headers_and_body(name: str) -> None:
    status, seconds = DESIGN[name]
    answer = render(HostCause(name))

    assert answer.status == status
    assert answer.headers["Content-Type"] == "application/json"
    assert answer.headers.get("Retry-After") == (None if seconds is None else str(seconds))
    assert json.loads(answer.body) == {"error": {"code": name, "message": HostCause(name).sentence}}


def test_a_caller_may_give_seconds_only_to_the_causes_that_carry_them() -> None:
    given = {HostCause.BUSY: 30}
    assert render(HostCause.BUSY, given).headers["Retry-After"] == "30"
    assert render(HostCause.CAPACITY_UNAVAILABLE, given).headers["Retry-After"] == "60"

    with pytest.raises(ValueError, match="carries none"):
        render(HostCause.BUSY, {HostCause.HOST_LIMIT: 10})
    with pytest.raises(ValueError, match="negative"):
        render(HostCause.BUSY, {HostCause.BUSY: -1})


@pytest.mark.parametrize("name", DESIGN)
def test_the_client_prints_each_cause_as_its_name_and_sentence(name: str) -> None:
    answer = render(HostCause(name))
    assert refusal(answer.status, json.loads(answer.body)) == f"{name}: {HostCause(name).sentence}"
