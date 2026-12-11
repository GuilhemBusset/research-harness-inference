"""The request the hosts API and the sweeper send the host issuer, and its event's form."""

from __future__ import annotations

import json

import pytest

from rhi_common.host_requests import HostAction, HostRequest, RequestError, from_event, to_event

LAUNCH = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("action", list(HostAction))
def test_a_request_of_each_action_reads_back_from_its_event(action: HostAction) -> None:
    request = HostRequest(github_id=4242, name="h1", launch_id=LAUNCH, action=action)
    event = to_event(request)
    assert set(event) == {"github_id", "name", "launch_id", "action"}
    # The event travels as JSON, and reads back the same.
    assert from_event(json.loads(json.dumps(event))) == request


GOOD = {"github_id": 4242, "name": "h1", "launch_id": LAUNCH, "action": "enrol"}


@pytest.mark.parametrize(
    "event",
    [
        *({k: v for k, v in GOOD.items() if k != missing} for missing in GOOD),
        {**GOOD, "github_id": "4242"},
        {**GOOD, "github_id": True},
        {**GOOD, "github_id": -1},
        {**GOOD, "name": 1},
        {**GOOD, "name": "Not A Name"},
        {**GOOD, "launch_id": 7},
        {**GOOD, "launch_id": "launch-1"},
        {**GOOD, "action": ["enrol"]},
        {**GOOD, "action": "terminate"},
        {**GOOD, "instance_id": "i-1234567890abcdef0"},
        [GOOD],
        json.dumps(GOOD),
        None,
    ],
)
def test_any_other_form_is_refused(event: object) -> None:
    with pytest.raises(RequestError):
        from_event(event)
