"""The gateway's metrics per student, and the endpoint the collector scrapes (`rhi_gateway.metrics`).

The gateway runs whole over the in-memory key store and ledger; the engine is an
`httpx.MockTransport` that reports the usage the test sets, and can keep a request or fail it. The
counters are read from the gateway's registry, as a scrape reads them, and the generations in
flight from the metrics endpoint's answer. Every key is generated when the tests run.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families
from prometheus_client.samples import Sample
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Message

from rhi_common.causes import Cause
from rhi_common.keys import generate_key, key_hash
from rhi_common.pool_config import parse_pools
from rhi_common.records import Session
from rhi_common.students import StudentKey
from rhi_gateway import metrics, proxy, routes
from rhi_gateway.app import Forwarding, Pools, build_app, forwarding_handlers
from rhi_gateway.auth import Authenticator
from rhi_gateway.body import BodyFilter
from rhi_gateway.budget import InMemoryLedger
from rhi_gateway.formats import messages, responses
from rhi_gateway.formats.chat import ChatBodyFilter
from rhi_gateway.keystore import InMemoryKeyStore
from rhi_gateway.local import LocalRoutes
from rhi_gateway.readiness import PoolView
from rhi_gateway.telemetry import RequestRecord, Telemetry, note_cause

ROOT = Path(__file__).resolve().parents[3]
NOW = 1_800_000_000
# The course end the ledger's rows expire by.
COURSE_END_DATE = datetime.date(2027, 6, 30)
POOL = {
    "engine": "mock",
    "instance_types": ["t3.small"],
    "prices": {"t3.small": 0.0208},
    "max_instances": 1,
    "warm_instances": 0,
    "wake": "on-demand",
    "target_concurrency": 8,
    "context_length": 131072,
    "largest_output": 8000,
}
POOLS = parse_pools({"coursework": POOL, "research": POOL})
# The students of these tests: the alias, the GitHub ID, and the tokens of a day.
# Each student: the alias, the GitHub ID and the concurrency limit of the key.
OTTER = ("otter", 600_600_601, 4)
HERON = ("heron", 600_600_707, 4)
REQUESTS, INPUT, OUTPUT, ERRORS = (
    f"{name}_total" for name in (metrics.REQUESTS, metrics.INPUT_TOKENS, metrics.OUTPUT_TOKENS, metrics.ERRORS)
)
CACHED, COUNTED = (f"{name}_total" for name in (metrics.CACHED_INPUT_TOKENS, metrics.COUNTED_TOKENS))


def booked(pool: str) -> Session:
    """A session on the pool, active for 6 hours from the moment the gateway's clocks stand at."""
    return Session(pool, instances=1, starts_at=NOW, ends_at=NOW + 6 * 3600, set_by="owner", set_at=NOW)


def body(entry: routes.Route, pool: str = "coursework") -> dict[str, Any] | None:
    """A body the route accepts, for that pool; none for a route that reads none."""
    said = [{"role": "user", "content": "hello"}]
    return {
        routes.MESSAGES: {"model": pool, "max_tokens": 100, "messages": said},
        routes.COUNT_TOKENS: {"model": pool, "messages": said},
        routes.CHAT_COMPLETIONS: {"model": pool, "messages": said},
        routes.RESPONSES: {"model": pool, "input": "hello"},
    }.get(entry)


@dataclass
class Gateway:
    """The whole gateway, every route served, with its metrics; the key of each student, by alias."""

    app: Starlette
    metrics: metrics.Metrics
    keys: dict[str, str]
    # The usage the engine reports for the next request: input and output tokens.
    usage: list[int] = field(default_factory=lambda: [5000, 7])
    # The part of that input the engine reports read from the cache, in the formats of OpenAI.
    cached: int = 0
    store: InMemoryKeyStore = field(default_factory=InMemoryKeyStore)
    # When a test gives one, the engine keeps each request until it is set; `held` counts those it was given.
    hold: asyncio.Event | None = None
    held: int = 0
    broken: bool = False  # Whether the engine fails.
    # When a test gives one, the time limit of every request is reached once it is set.
    limit: asyncio.Event | None = None


def gateway(*students: tuple[str, int, int]) -> Gateway:
    keys = {alias: generate_key() for alias, _, _ in students}
    items = [
        StudentKey(
            key_hash=key_hash(keys[alias]),
            github_id=github_id,
            alias=alias,
            installation=None,
            issued_at=NOW - 3600,
            expires_at=NOW + 86400,
            revoked_at=None,
            concurrency_limit=limit,
        )
        for alias, github_id, limit in students
    ]
    ledger = InMemoryLedger(course_end=COURSE_END_DATE, clock=lambda: float(NOW))
    store = InMemoryKeyStore(*items)
    made = Gateway(Starlette(), metrics.Metrics(store), keys, store=store)

    async def engine(request: httpx.Request) -> httpx.Response:
        if made.hold is not None:
            made.held += 1
            await made.hold.wait()
        if made.broken:
            return httpx.Response(500)
        # One answer every forwarded route reads as whole, with the usage under each format's names.
        used_in, used_out = made.usage
        usage = {
            "input_tokens": used_in,
            "output_tokens": used_out,
            "prompt_tokens": used_in,
            "completion_tokens": used_out,
            "prompt_tokens_details": {"cached_tokens": made.cached},
            "input_tokens_details": {"cached_tokens": made.cached},
        }
        return httpx.Response(200, json={"type": "message", "input_tokens": used_in, "usage": usage})

    async def sleep(seconds: float) -> None:
        # The proxy's clock of the time limit: the real one, unless a test gives the moment it is reached.
        if made.limit is None:
            await asyncio.sleep(seconds)
        else:
            await made.limit.wait()

    authenticator = Authenticator(store, wall_clock=lambda: float(NOW))
    ready = lambda: {pool.name: PoolView(ready=True, session=booked(pool.name)) for pool in POOLS}
    forwarding = Forwarding(
        authenticator=authenticator,
        ledger=ledger,
        filters={
            routes.MESSAGES: BodyFilter(messages.MESSAGES, POOLS),
            routes.COUNT_TOKENS: BodyFilter(messages.COUNT_TOKENS, POOLS),
            routes.CHAT_COMPLETIONS: ChatBodyFilter(POOLS),
            routes.RESPONSES: BodyFilter(responses.RESPONSES, POOLS),
        },
        proxy=proxy.Proxy(
            proxy.upstream_client(httpx.MockTransport(engine)),
            "http://pools.example.com:8080",
            {pool.name: "secret" for pool in POOLS},
            sleep=sleep,
        ),
        pools=Pools(views=ready, clock=lambda: float(NOW)),
    )
    local = LocalRoutes(
        authenticator,
        POOLS,
        ready,
        default_pool=POOLS[0],
        clock=lambda: float(NOW),
    )
    made.app = build_app(forwarding_handlers(forwarding), local=local, metrics=made.metrics)
    return made


def call(app: Starlette, method: str, path: str, *, key: str | None = None, body: Any = None) -> int:
    """One request over ASGI, of a client that never leaves: the status answered."""
    return asyncio.run(sent(app, method, path, key=key, body=body))


async def sent(
    app: Starlette, method: str, path: str, *, key: str | None, body: Any, left: asyncio.Event | None = None
) -> int:
    """One request over ASGI: the status answered. The client leaves once `left` is set, and never without one."""
    headers = [(b"content-type", b"application/json")]
    if key is not None:
        headers.append((b"x-api-key", key.encode()))
    request: list[Message] = [
        {"type": "http.request", "body": b"" if body is None else json.dumps(body).encode(), "more_body": False}
    ]
    answered: list[Message] = []

    async def receive() -> Message:
        if request:
            return request.pop()
        await (asyncio.get_running_loop().create_future() if left is None else left.wait())
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        answered.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("192.0.2.1", 50000),
        "server": ("gateway.example.com", 443),
    }
    await app(scope, receive, send)
    return next(message for message in answered if message["type"] == "http.response.start")["status"]


def samples(counted: metrics.Metrics, name: str | None = None) -> list[Sample]:
    """What a scrape reads: the samples of one name, or every sample.

    Every sample includes those prometheus-client adds to say when each counter's series began.
    """
    families = text_string_to_metric_families(generate_latest(counted.registry).decode())
    return [sample for family in families for sample in family.samples if name in (None, sample.name)]


def value(counted: metrics.Metrics, name: str, **labels: str) -> float | None:
    """The value of the one series of that name and exactly those labels; `None` when there is none."""
    return counted.registry.get_sample_value(name, labels)


def test_two_students_are_counted_apart(capsys: pytest.CaptureFixture[str]) -> None:
    made = gateway(OTTER, HERON)
    # The usage the engine reports for each request sent, by student, pool and route.
    sent = {
        ("otter", "coursework"): [(routes.MESSAGES, 5000, 7), (routes.CHAT_COMPLETIONS, 1200, 30)],
        ("otter", "research"): [(routes.RESPONSES, 800, 5)],
        ("heron", "coursework"): [(routes.MESSAGES, 40, 2)],
    }
    for (alias, pool), requests in sent.items():
        for entry, used_in, used_out in requests:
            made.usage = [used_in, used_out]
            assert call(made.app, entry.method, entry.path, key=made.keys[alias], body=body(entry, pool)) == 200

    for (alias, pool), requests in sent.items():
        assert value(made.metrics, REQUESTS, alias=alias, pool=pool) == len(requests)
        assert value(made.metrics, INPUT, alias=alias, pool=pool) == sum(used for _, used, _ in requests)
        assert value(made.metrics, OUTPUT, alias=alias, pool=pool) == sum(used for _, _, used in requests)
    # No series but these: nothing of one student is in a series of the other, or of a pool neither used.
    for name in (REQUESTS, INPUT, OUTPUT):
        assert {(sample.labels["alias"], sample.labels["pool"]) for sample in samples(made.metrics, name)} == set(sent)
    assert samples(made.metrics, ERRORS) == []

    # No series of a budget: nothing is charged against one.
    assert [sample.name for sample in samples(made.metrics) if "budget" in sample.name] == []
    # The log says the same of each request as the counters do.
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert sum(record["input_tokens"] for record in logged) == 5000 + 1200 + 800 + 40


def test_a_token_count_is_counted_apart_from_a_generation_and_its_cached_part() -> None:
    made = gateway(OTTER)
    key = made.keys["otter"]
    made.usage, made.cached = [5000, 7], 4000
    assert call(made.app, "POST", routes.RESPONSES.path, key=key, body=body(routes.RESPONSES)) == 200
    made.usage, made.cached = [900, 0], 0
    assert call(made.app, "POST", routes.COUNT_TOKENS.path, key=key, body=body(routes.COUNT_TOKENS)) == 200

    labels = {"alias": "otter", "pool": "coursework"}
    assert value(made.metrics, REQUESTS, **labels) == 2
    # The input and output hold the generation's tokens only, and the token count's are counted apart.
    assert (value(made.metrics, INPUT, **labels), value(made.metrics, OUTPUT, **labels)) == (5000, 7)
    assert value(made.metrics, CACHED, **labels) == 4000
    assert value(made.metrics, COUNTED, **labels) == 900


def test_a_student_whose_key_is_gone_is_served_no_more(monkeypatch: pytest.MonkeyPatch) -> None:
    made = gateway(OTTER, HERON)
    for alias in ("otter", "heron"):
        assert call(made.app, "POST", "/v1/messages", key=made.keys[alias], body=body(routes.MESSAGES)) == 200
    assert value(made.metrics, REQUESTS, alias="otter", pool="coursework") == 1

    # The admin erases otter: the key is revoked, then deleted. No request of otter comes after.
    erased, lookup = key_hash(made.keys["otter"]), made.store.lookup
    monkeypatch.setattr(made.store, "lookup", lambda digest: None if digest == erased else lookup(digest))

    # From the next scrape on, nothing is served under the alias, so its samples age out.
    for _ in range(2):
        assert {sample.labels.get("alias") for sample in samples(made.metrics)} - {None, ""} == {"heron"}
    assert value(made.metrics, REQUESTS, alias="heron", pool="coursework") == 1


def test_a_student_given_a_new_key_is_counted_on() -> None:
    made = gateway(OTTER)
    alias, github_id, limit = OTTER
    old, new = made.keys[alias], generate_key()
    assert call(made.app, "POST", "/v1/messages", key=old, body=body(routes.MESSAGES)) == 200
    replacement = StudentKey(
        key_hash=key_hash(new),
        github_id=github_id,
        alias=alias,
        installation=None,
        issued_at=NOW,
        expires_at=NOW + 86_400,
        concurrency_limit=limit,
        revoked_at=None,
    )
    made.store.put(replacement)
    made.store.revoke(key_hash(old), at=NOW)

    # A scrape between the revocation and the next request keeps the count; the new key adds to it.
    assert value(made.metrics, REQUESTS, alias=alias, pool="coursework") == 1
    samples(made.metrics)
    assert call(made.app, "POST", "/v1/messages", key=new, body=body(routes.MESSAGES)) == 200
    assert value(made.metrics, REQUESTS, alias=alias, pool="coursework") == 2


def in_flight(counted: metrics.Metrics) -> dict[tuple[str, str], float]:
    """The generations in flight the metrics endpoint serves (`rhi_gateway.metrics.application`), by alias and pool."""
    environ = {"REQUEST_METHOD": "GET", "PATH_INFO": metrics.ROUTE}
    answer = b"".join(metrics.application(counted.registry)(environ, lambda status, headers: None)).decode()
    return {
        (sample.labels["alias"], sample.labels["pool"]): sample.value
        for family in text_string_to_metric_families(answer)
        for sample in family.samples
        if sample.name == metrics.IN_FLIGHT
    }


async def generating(made: Gateway, alias: str, *, left: asyncio.Event | None = None) -> asyncio.Future[int]:
    """A generation of the student for the coursework pool, once the engine keeps it: its status to come."""
    assert made.hold is not None
    reached = made.held + 1
    answer = asyncio.ensure_future(
        sent(made.app, "POST", routes.MESSAGES.path, key=made.keys[alias], body=body(routes.MESSAGES), left=left)
    )
    async with asyncio.timeout(10):  # A guard, not the clock under test.
        while made.held < reached:
            await asyncio.sleep(0.001)
    return answer


def test_a_generation_is_in_flight_from_the_first_until_it_ends() -> None:
    made = gateway(OTTER)
    otter = ("otter", "coursework")

    async def scenario() -> None:
        made.hold = asyncio.Event()
        first = await generating(made, "otter")
        # The student's first generation: no counter has a series of theirs yet, and the gauge shows it.
        assert value(made.metrics, REQUESTS, alias="otter", pool="coursework") is None
        assert in_flight(made.metrics) == {otter: 1}
        second = await generating(made, "otter")
        assert in_flight(made.metrics) == {otter: 2}
        made.hold.set()
        assert await asyncio.gather(first, second) == [200, 200]

    asyncio.run(scenario())
    assert in_flight(made.metrics) == {otter: 0}


def test_a_token_count_a_local_route_and_a_refusal_are_never_in_flight() -> None:
    made = gateway(OTTER, ("heron", HERON[1], 0))
    key = made.keys["otter"]
    assert call(made.app, "POST", routes.COUNT_TOKENS.path, key=key, body=body(routes.COUNT_TOKENS)) == 200
    for entry in (routes.MODELS, routes.STATUS, routes.HELLO):
        assert call(made.app, entry.method, entry.path, key=key) == 200
    # Refused before forwarding: once the body named the pool (no concurrency slot), and before any key is accepted.
    assert call(made.app, "POST", routes.MESSAGES.path, key=made.keys["heron"], body=body(routes.MESSAGES)) == 429
    assert call(made.app, "POST", routes.MESSAGES.path, key=generate_key(), body=body(routes.MESSAGES)) == 401
    assert value(made.metrics, REQUESTS, alias="otter", pool="coursework") == 1
    assert in_flight(made.metrics) == {}


@pytest.mark.parametrize(
    ("end", "status"), [("the client leaves", 499), ("the time limit", 504), ("the engine fails", 502)]
)
def test_every_end_of_a_generation_takes_it_out_of_flight(end: str, status: int) -> None:
    made = gateway(OTTER)

    async def scenario() -> int:
        made.hold, made.limit, left = asyncio.Event(), asyncio.Event(), asyncio.Event()
        made.broken = end == "the engine fails"
        answer = await generating(made, "otter", left=left)
        assert in_flight(made.metrics) == {("otter", "coursework"): 1}
        {"the client leaves": left, "the time limit": made.limit, "the engine fails": made.hold}[end].set()
        return await answer

    assert asyncio.run(scenario()) == status
    assert in_flight(made.metrics) == {("otter", "coursework"): 0}


def test_a_generation_ended_twice_is_taken_out_once() -> None:
    counted = metrics.Metrics()
    first, second = (counted.forwarded("otter", "coursework", key_hash(generate_key())) for _ in range(2))
    first.end()
    first.end()
    assert in_flight(counted) == {("otter", "coursework"): 1}
    second.end()
    assert in_flight(counted) == {("otter", "coursework"): 0}


def test_an_erase_drops_a_generation_still_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    made = gateway(OTTER, HERON)
    otter, heron = ("otter", "coursework"), ("heron", "coursework")

    async def scenario() -> None:
        made.hold = asyncio.Event()
        open_ = [await generating(made, alias) for alias in ("otter", "heron")]
        assert in_flight(made.metrics) == {otter: 1, heron: 1}
        # The admin erases otter while the generation streams: the next scrape serves it no more.
        erased, lookup = key_hash(made.keys["otter"]), made.store.lookup
        monkeypatch.setattr(made.store, "lookup", lambda digest: None if digest == erased else lookup(digest))
        assert in_flight(made.metrics) == {heron: 1}
        # Its end decrements the child it took, which no scrape serves again.
        made.hold.set()
        await asyncio.gather(*open_)

    asyncio.run(scenario())
    assert in_flight(made.metrics) == {heron: 0}


@pytest.mark.parametrize("change", ["revoked", "the lookup fails"])
def test_a_revoked_key_or_a_failed_lookup_keeps_a_generation_in_flight(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = gateway(OTTER)

    def failing(digest: str) -> None:
        raise RuntimeError("the keys table did not answer")

    async def scenario() -> None:
        made.hold = asyncio.Event()
        answer = await generating(made, "otter")
        if change == "revoked":
            made.store.revoke(key_hash(made.keys["otter"]), at=NOW)
        else:
            monkeypatch.setattr(made.store, "lookup", failing)
        assert in_flight(made.metrics) == {("otter", "coursework"): 1}
        made.hold.set()
        await answer

    asyncio.run(scenario())
    assert in_flight(made.metrics) == {("otter", "coursework"): 0}


def test_students_are_aliases() -> None:
    made = gateway(OTTER)
    alias, github_id, _ = OTTER
    key = made.keys[alias]
    for entry in routes.TABLE:
        assert call(made.app, entry.method, entry.path, key=key, body=body(entry)) == 200
    # Refusals of an accepted key, one before the pool is known and one after: a body that is not
    # JSON, an unknown model.
    assert call(made.app, "POST", "/v1/messages", key=key, body="not an object") == 400
    assert call(made.app, "POST", "/v1/chat/completions", key=key, body=body(routes.CHAT_COMPLETIONS, "nowhere")) == 400

    exposed = samples(made.metrics)
    of_a_student = [sample for sample in exposed if sample.labels.get("alias")]
    assert {sample.labels["alias"] for sample in of_a_student} == {alias}
    assert {sample.name for sample in of_a_student} >= {REQUESTS, INPUT, OUTPUT, ERRORS}
    # A student has no other name in any series: no label but these three, and nowhere the ID or the key.
    # The two others are those of what students experience (`rhi_gateway.experience`), which names no student.
    labels = {name for sample in exposed for name in sample.labels}
    assert labels == {"alias", "pool", "cause", "wire_format", "le"}
    for sample in exposed:
        written = " ".join([sample.name, *sample.labels, *sample.labels.values()])
        assert str(github_id) not in written
        assert sample.value != github_id
    text = generate_latest(made.metrics.registry).decode()
    assert key not in text
    assert key_hash(key) not in text


def test_errors_by_cause() -> None:
    made = gateway(OTTER, ("heron", HERON[1], 0))
    # A student with no concurrency slot is refused once the body has named the pool.
    assert call(made.app, "POST", "/v1/messages", key=made.keys["heron"], body=body(routes.MESSAGES)) == 429
    assert value(made.metrics, ERRORS, alias="heron", pool="coursework", cause="concurrency_limit") == 1
    # A key nobody issued is refused before any student or pool is known.
    assert call(made.app, "POST", "/v1/messages", key=generate_key(), body=body(routes.MESSAGES)) == 401
    assert value(made.metrics, ERRORS, alias="", pool="", cause="invalid_key") == 1
    # A request the gateway answers with no cause is no error.
    assert call(made.app, "POST", "/v1/messages", key=made.keys["otter"], body=body(routes.MESSAGES)) == 200
    assert len(samples(made.metrics, ERRORS)) == 2
    assert sum(sample.value for sample in samples(made.metrics, REQUESTS)) == 3

    async def failing(request: Request, entry: routes.Route) -> Response:
        raise RuntimeError("the handler failed")

    faulty = metrics.Metrics()
    assert call(build_app({routes.MODELS: failing}, metrics=faulty), "GET", "/v1/models") == 500
    assert value(faulty, ERRORS, alias="", pool="", cause="none") == 1
    assert len(samples(faulty, ERRORS)) == 1
    assert value(faulty, REQUESTS, alias="", pool="") == 1


def test_only_a_5xx_answer_that_names_no_cause_is_an_own_fault() -> None:
    counted = metrics.Metrics()
    own_faults = metrics.OWN_FAULTS + "_total"
    # Served at zero before any fault, so that the first one is counted by an increase.
    assert value(counted, own_faults) == 0
    for status, cause in ((500, "none"), (200, "none"), (503, "warming"), (502, "engine_error"), (200, None)):
        counted.count(RequestRecord(time="2026-01-01T00:00:00Z", wire_format="messages", pool="coursework", status=status, cause=cause))
    # A stream answered 200 that failed later is an error of cause none, not a 5xx answer.
    assert value(counted, own_faults) == 1
    assert value(counted, ERRORS, alias="", pool="coursework", cause="none") == 2


def test_a_named_5xx_sent_whole_stays_named_when_the_handler_then_fails() -> None:
    sent: list[Message] = []
    body = b'{"cause":"warming"}'

    async def app(scope: Any, receive: Any, send: Any) -> None:
        note_cause(Cause.WARMING)
        await send({"type": "http.response.start", "status": 503, "headers": []})
        await send({"type": "http.response.body", "body": body, "more_body": False})
        raise RuntimeError

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    counted = metrics.Metrics()
    gateway = Telemetry(app, write=lambda line: None, ended=counted.count)
    asyncio.run(gateway({"type": "http", "method": "GET", "raw_path": b"/status"}, receive, send))
    assert [sent[0]["status"], sent[1]["body"]] == [503, body]
    assert value(counted, metrics.OWN_FAULTS + "_total") == 0
    assert value(counted, ERRORS, alias="", pool="", cause="warming") == 1


def test_every_request_answered_is_counted_once() -> None:
    made = gateway(OTTER)
    key = made.keys["otter"]
    answered: list[tuple[str, str, str | None, Any, int]] = [
        (entry.method, entry.path, key, body(entry), 200) for entry in routes.TABLE
    ]
    answered += [
        ("POST", "/v1/responses", generate_key(), body(routes.RESPONSES), 401),
        ("GET", "/v1/models", None, None, 401),
        ("POST", "/v1/messages", key, "not an object", 400),
        ("GET", "/v1/nowhere", key, None, 404),
        ("GET", "/v1/messages", key, None, 404),
    ]
    for count, (method, path, presented, sent, status) in enumerate(answered, start=1):
        assert call(made.app, method, path, key=presented, body=sent) == status
        assert sum(sample.value for sample in samples(made.metrics, REQUESTS)) == count
    # The local routes are the student's requests too: the models, the status, and here the body refused.
    assert value(made.metrics, REQUESTS, alias="otter", pool="") == 3
    # Of no student: the hello, the two refused keys, and the two paths outside the table, answered
    # before any key is read.
    assert value(made.metrics, REQUESTS, alias="", pool="") == 5


def test_the_endpoint_serves_on_the_loopback_address_only() -> None:
    assert (metrics.HOST, metrics.PORT) == ("127.0.0.1", 9091)
    made = gateway(OTTER)
    assert call(made.app, "POST", "/v1/messages", key=made.keys["otter"], body=body(routes.MESSAGES)) == 200
    server = made.metrics.serve(port=0)  # A free port: another gateway may be running on this host.
    try:
        host, port = server.server_address[:2]
        # The one address the socket listens on.
        assert host == metrics.HOST
        with urllib.request.urlopen(f"http://{metrics.HOST}:{port}{metrics.ROUTE}", timeout=10) as answer:
            assert answer.headers["Content-Type"].startswith("text/plain")
            scraped = {
                (sample.name, sample.labels.get("alias")): sample.value
                for family in text_string_to_metric_families(answer.read().decode())
                for sample in family.samples
            }
        assert scraped[REQUESTS, "otter"] == 1
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"http://{metrics.HOST}:{port}/", timeout=10)
        assert refused.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_the_endpoint_takes_no_other_address() -> None:
    # Nothing a caller gives opens the endpoint outside the task: the address is not an argument.
    serve: Any = metrics.Metrics().serve
    with pytest.raises(TypeError):
        serve(host="0.0.0.0", port=0).server_close()


def test_the_gateway_publishes_no_cloudwatch_metric() -> None:
    made = gateway(OTTER)
    for entry in routes.TABLE:
        assert call(made.app, entry.method, entry.path, key=made.keys["otter"], body=body(entry)) == 200
    # No module of the gateway names the call that writes a CloudWatch metric, or the log format that makes one.
    writes_a_metric = re.compile(r"put_metric_data|PutMetricData|CloudWatchMetrics|[\"']_aws[\"']")
    sources = sorted((ROOT / "services" / "gateway" / "rhi_gateway").rglob("*.py"))
    assert (ROOT / "services" / "gateway" / "rhi_gateway" / "metrics.py") in sources
    assert [path.name for path in sources if writes_a_metric.search(path.read_text(encoding="utf-8"))] == []


def test_the_collector_scrapes_this_port() -> None:
    config = yaml.safe_load((ROOT / "services" / "gateway" / "collector" / "config.yaml").read_text(encoding="utf-8"))
    targets = [
        target
        for receiver in config["receivers"].values()
        for job in (receiver or {}).get("config", {}).get("scrape_configs", [])
        for static in job["static_configs"]
        for target in static["targets"]
    ]
    assert targets == [f"{metrics.HOST}:{metrics.PORT}"] == ["127.0.0.1:9091"]
