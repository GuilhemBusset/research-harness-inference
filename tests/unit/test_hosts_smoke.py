"""The hosts smoke test (tests/smoke/deployed/test_hosts.py) launches a small host for the minimum
lifetime, waits for it to read ready and for its absence within their bounds, removes it with its
launch ID, asks `busy` again with the same launch ID for at most two minutes, leaves the reason of
each cause that says it did not run and skips, fails on every other answer, and removes the host in
a final step whatever happened. A stand-in answers as the hosts API would, with the answers of
`rhi_common.host_causes`, and a clock that only `sleep` moves stands for time: no account, no network.
"""

from __future__ import annotations

import itertools
import json
import runpy
import warnings
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from rhi_common.host_causes import HostCause, render

SMOKE = Path(__file__).resolve().parents[1] / "smoke" / "deployed" / "test_hosts.py"
NAME, LAUNCH_ID = "verify-0a1b2c3d", "0123456789abcdef" * 2
READY_TIMEOUT, LIFETIME = 10, 15
START = 1000.0

with warnings.catch_warnings():  # the smoke tests' mark is registered by their own conftest
    warnings.simplefilter("ignore", pytest.PytestUnknownMarkWarning)
    HOSTS = runpy.run_path(str(SMOKE))


def host(state: str) -> httpx.Response:
    return httpx.Response(200, json={"name": NAME, "size": "small", "state": state, "launch_id": LAUNCH_ID})


def listed(*names: str) -> httpx.Response:
    return httpx.Response(200, json={"hosts": [{"name": name, "state": "ending"} for name in names]})


def error(cause: HostCause) -> httpx.Response:
    answer = render(cause)
    return httpx.Response(answer.status, headers=dict(answer.headers), content=answer.body)


class Api:
    """The hosts API as the test reaches it: each route answers from its own list, in order, the
    last answer again once the list is used up. It records each request: the time, the method, the
    path and the body."""

    def __init__(
        self,
        *,
        launch: Sequence[httpx.Response] = (host("launching"),),
        read: Sequence[httpx.Response] = (host("launching"), host("ready")),
        rm: Sequence[httpx.Response] = (host("ending"), error(HostCause.NOT_FOUND)),
        hosts: Sequence[httpx.Response] = (listed(NAME), listed()),
    ) -> None:
        self.answers = {"launch": list(launch), "read": list(read), "rm": list(rm), "list": list(hosts)}
        self.now = START
        self.calls: list[tuple[float, str, str, Any]] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0
        self.now += seconds

    def request(self, method: str, path: str, **arguments: Any) -> httpx.Response:
        assert set(arguments) <= {"json"}
        self.calls.append((self.now, method, path, arguments.get("json")))
        route = {
            ("POST", "/hosts"): "launch",
            ("GET", "/hosts"): "list",
            ("GET", f"/hosts/{NAME}"): "read",
            ("POST", f"/hosts/{NAME}/rm"): "rm",
        }[(method, path)]
        queue = self.answers[route]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def made(self, method: str, path: str) -> list[tuple[float, Any]]:
        return [(at, body) for at, m, p, body in self.calls if (m, p) == (method, path)]

    def order(self) -> list[str]:
        """The requests in order, each repeat of the one before it folded into it."""
        steps = [f"{method} {path}" for _, method, path, _ in self.calls]
        return [step for at, step in enumerate(steps) if at == 0 or steps[at - 1] != step]


def lifecycle(api: Api, tmp_path: Path) -> Path:
    """The smoke test's steps against `api`; the file its reason goes to."""
    reason = tmp_path / "build" / "hosts-not-run"
    settings = HOSTS["Settings"](reason_file=reason, ready_timeout_minutes=READY_TIMEOUT, lifetime_min_minutes=LIFETIME)
    HOSTS["lifecycle"](HOSTS["Api"](api.request, api.sleep, api.time), settings, name=NAME, launch_id=LAUNCH_ID)
    return reason


def fails(api: Api, tmp_path: Path, match: str) -> None:
    """The steps fail with `match`, leave no reason, and the final step removes the host."""
    with pytest.raises(AssertionError, match=match):
        lifecycle(api, tmp_path)
    assert not (tmp_path / "build" / "hosts-not-run").exists()
    assert api.calls[-1][1:] == ("POST", f"/hosts/{NAME}/rm", {"launch_id": LAUNCH_ID})


LAUNCHED = ["POST /hosts", f"GET /hosts/{NAME}", f"POST /hosts/{NAME}/rm", "GET /hosts", f"POST /hosts/{NAME}/rm"]


def test_a_small_host_at_the_minimum_lifetime_is_launched_seen_ready_removed_seen_gone_and_removed_again(
    tmp_path: Path,
) -> None:
    api = Api(read=[host("launching")] * 3 + [host("ready")], hosts=[listed(NAME, "other")] * 2 + [listed("other")])
    reason = lifecycle(api, tmp_path)

    assert api.order() == LAUNCHED and not reason.exists()
    ((_, launch),) = api.made("POST", "/hosts")
    assert launch == {"launch_id": LAUNCH_ID, "name": NAME, "size": "small", "lifetime_minutes": LIFETIME}
    # Both removals, the step's and the final one, name the launch ID; the final one is not found.
    assert [body for _, body in api.made("POST", f"/hosts/{NAME}/rm")] == [{"launch_id": LAUNCH_ID}] * 2
    # The client's poll: a read every 3 seconds until ready, then a list every 3 seconds until gone.
    for polled in (api.made("GET", f"/hosts/{NAME}"), api.made("GET", "/hosts")):
        times = [at for at, _ in polled]
        assert len(times) >= 3 and {after - before for before, after in itertools.pairwise(times)} == {3.0}


def test_busy_is_asked_again_with_the_same_launch_after_its_retry_after_for_two_minutes_at_most(
    tmp_path: Path,
) -> None:
    busy = error(HostCause.BUSY)
    assert busy.headers["Retry-After"] == "10"
    api = Api(launch=[busy, busy, host("launching")])
    lifecycle(api, tmp_path)
    launches = api.made("POST", "/hosts")
    assert [at for at, _ in launches] == [START, START + 10, START + 20]
    assert len({json.dumps(body, sort_keys=True) for _, body in launches}) == 1
    assert api.order() == LAUNCHED

    # Always busy: asked again until the next attempt would be past the two minutes, then it fails.
    api = Api(launch=[busy])
    fails(api, tmp_path, "busy")
    launches = api.made("POST", "/hosts")
    assert launches[-1][0] - START <= 120 < launches[-1][0] - START + 10
    assert api.order() == ["POST /hosts", f"POST /hosts/{NAME}/rm"]


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        (HostCause.HOSTS_CLOSED, "hosts-closed"),
        (HostCause.CLASS_LIMIT, "class-limit"),
        (HostCause.CAPACITY_UNAVAILABLE, "no-capacity"),
    ],
)
def test_a_launch_refused_for_a_cause_that_says_the_test_did_not_run_leaves_its_reason_and_skips(
    tmp_path: Path, cause: HostCause, reason: str
) -> None:
    # The host was never launched: the final removal is not found, which is ignored.
    api = Api(launch=[error(cause)], rm=[error(HostCause.NOT_FOUND)])
    with pytest.raises(pytest.skip.Exception, match=reason):
        lifecycle(api, tmp_path)
    assert (tmp_path / "build" / "hosts-not-run").read_text(encoding="utf-8") == f"{reason}\n"
    assert api.order() == ["POST /hosts", f"POST /hosts/{NAME}/rm"]


@pytest.mark.parametrize(
    "answer",
    [
        error(HostCause.HOST_LIMIT),
        error(HostCause.REQUEST_REFUSED),
        error(HostCause.LIFETIME_LIMIT),
        error(HostCause.NAME_TAKEN),
        error(HostCause.INVALID_KEY),
        error(HostCause.NOT_FOUND),
        httpx.Response(502, text="Bad gateway"),
    ],
    ids=lambda answer: str(answer.status_code) + " " + answer.text[:30],
)
def test_any_other_answer_to_the_launch_fails_the_test(tmp_path: Path, answer: httpx.Response) -> None:
    fails(Api(launch=[answer]), tmp_path, "the launch was answered")


@pytest.mark.parametrize(
    ("read", "match"),
    [
        ([host("launching")], "did not read ready in 10 minutes"),
        ([host("launching"), host("ending")], "ending before it read ready"),
        ([host("launching"), error(HostCause.NOT_FOUND)], "gone before it read ready"),
        ([error(HostCause.BUSY)], "a read of the host was answered 503 busy"),
    ],
    ids=["never ready", "ending first", "gone first", "a read refused"],
)
def test_a_host_that_does_not_read_ready_fails_the_test_and_is_removed(
    tmp_path: Path, read: list[httpx.Response], match: str
) -> None:
    api = Api(read=read)
    fails(api, tmp_path, match)
    assert api.order() == ["POST /hosts", f"GET /hosts/{NAME}", f"POST /hosts/{NAME}/rm"]
    # No read after the configuration's ready_timeout_minutes and two minutes more.
    reads = [at for at, _ in api.made("GET", f"/hosts/{NAME}")]
    assert reads[-1] - reads[0] <= (READY_TIMEOUT + 2) * 60
    if read == [host("launching")]:
        assert reads[-1] - reads[0] > (READY_TIMEOUT + 2) * 60 - 3


def test_a_removal_refused_fails_the_test_and_the_final_step_removes_the_host(tmp_path: Path) -> None:
    api = Api(rm=[error(HostCause.BUSY), host("ending")])
    fails(api, tmp_path, "the removal was answered 503 busy")
    assert api.order() == ["POST /hosts", f"GET /hosts/{NAME}", f"POST /hosts/{NAME}/rm"]
    assert len(api.made("POST", f"/hosts/{NAME}/rm")) == 2


@pytest.mark.parametrize(
    ("hosts", "match"),
    [([listed(NAME)], "still listed 300 seconds"), ([error(HostCause.BUSY)], "the list of hosts was answered")],
    ids=["listed for good", "a list refused"],
)
def test_a_host_still_listed_after_five_minutes_fails_the_test_and_is_removed(
    tmp_path: Path, hosts: list[httpx.Response], match: str
) -> None:
    api = Api(hosts=hosts)
    fails(api, tmp_path, match)
    assert api.order() == LAUNCHED
    lists = [at for at, _ in api.made("GET", "/hosts")]
    assert lists[-1] - lists[0] <= 300
    if hosts == [listed(NAME)]:
        assert lists[-1] - lists[0] > 300 - 3


def test_the_final_removal_ignores_only_that_the_host_is_not_found(tmp_path: Path) -> None:
    # After a pass, a final removal refused for another cause fails the test.
    api = Api(rm=[host("ending"), error(HostCause.BUSY)])
    with pytest.raises(AssertionError, match="the final removal was answered 503 busy"):
        lifecycle(api, tmp_path)


def test_the_test_needs_the_step_s_variables() -> None:
    settings_of: Callable[[dict[str, str]], Any] = HOSTS["settings_of"]
    given = {
        "RHI_VERIFY_HOSTS_REASON_FILE": "/tmp/reason",
        "RHI_VERIFY_READY_TIMEOUT_MINUTES": "12",
        "RHI_VERIFY_LIFETIME_MIN_MINUTES": "10",
    }
    settings = settings_of(given)
    assert (settings.reason_file, settings.ready_timeout_minutes, settings.lifetime_min_minutes) == (
        Path("/tmp/reason"),
        12,
        10,
    )
    for variable in given:
        with pytest.raises(AssertionError, match=variable):
            settings_of({**given, variable: ""})
