"""The request profile's entry for a Chat Completions request with no tools
(`rhi_gateway.profile.no_tool_call_without_tools`).

Each body goes through the body filter of its route with the profile the gateway's entry point
builds, so what a test reads is what the engine would receive.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from rhi_common.pool_config import parse_pools
from rhi_gateway import profile, routes
from rhi_gateway.body import BodyFilter
from rhi_gateway.formats import messages, responses
from rhi_gateway.formats.chat import ChatBodyFilter
from rhi_gateway.profile import no_tool_call_without_tools

MOCK = {
    "engine": "mock",
    "instance_types": ["t4g.small"],
    "prices": {"t4g.small": 0.02},
    "wake": "on-demand",
    "max_instances": 1,
    "warm_instances": 0,
    "target_concurrency": 8,
    "context_length": 262144,
    "largest_output": 32000,
    "request_profile": ["no_tool_call_without_tools"],
}
BANNED = ["<tool_call>", "<function="]
TURNS = [{"role": "developer", "content": "Be concise."}, {"role": "user", "content": "What is in README.md?"}]
TOOL = {"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}


def sent(route: routes.Route, body: dict[str, Any], entries: list[str] | None = None) -> dict[str, Any]:
    """What the engine receives for a body on a route, for a pool whose profile is this entry, or `entries`."""
    (pool,) = parse_pools(
        {"pool": {**MOCK, "request_profile": MOCK["request_profile"] if entries is None else entries}}
    )
    rewrites = profile.rewrites(profile.build([pool]), route)
    body_filter = {
        routes.MESSAGES: BodyFilter(messages.MESSAGES, (pool,), profiles=rewrites),
        routes.CHAT_COMPLETIONS: ChatBodyFilter((pool,), profiles=rewrites),
        routes.RESPONSES: BodyFilter(responses.RESPONSES, (pool,), profiles=rewrites),
    }[route]
    raw = json.dumps(body).encode()
    return json.loads(body_filter.apply(raw, student="student-1", request_id="gateway-id").body)


@pytest.mark.parametrize(
    "declared", [{}, {"tools": None}, {"tools": []}], ids=["no-tools-field", "null-tools", "empty-tools"]
)
@pytest.mark.parametrize("client_sent", [{}, {"bad_words": ["hello"]}], ids=["no-bad-words", "client-bad-words"])
def test_a_request_that_declares_no_tools_reaches_the_engine_with_the_two_openings_banned_in_order(
    declared: dict[str, Any], client_sent: dict[str, Any]
) -> None:
    asked = {"model": "pool", "messages": TURNS, "stream": True, "reasoning_effort": "low", **declared, **client_sent}

    received = sent(routes.CHAT_COMPLETIONS, asked)

    assert received.pop("bad_words") == BANNED
    # Every other field is as the filter left it.
    assert received == sent(routes.CHAT_COMPLETIONS, asked, entries=[])


@pytest.mark.parametrize("client_sent", [{}, {"bad_words": ["hello"]}], ids=["no-bad-words", "client-bad-words"])
def test_a_request_with_a_tool_reaches_the_engine_as_the_filter_left_it_and_with_no_bad_words(
    client_sent: dict[str, Any],
) -> None:
    asked = {"model": "pool", "messages": TURNS, "tools": [TOOL], **client_sent}

    received = sent(routes.CHAT_COMPLETIONS, asked)

    assert "bad_words" not in received
    assert received == sent(routes.CHAT_COMPLETIONS, asked, entries=[])
    assert received["tools"] == [TOOL]


@pytest.mark.parametrize(
    ("route", "asked"),
    [
        (routes.MESSAGES, {"model": "pool", "max_tokens": 64, "messages": [{"role": "user", "content": "Hi."}]}),
        (routes.RESPONSES, {"model": "pool", "input": "Hi."}),
    ],
    ids=["messages", "responses"],
)
def test_the_entry_does_not_run_on_the_other_routes(route: routes.Route, asked: dict[str, Any]) -> None:
    assert "bad_words" not in sent(route, asked)


def test_the_entry_names_its_defect_and_the_chat_completions_route_only() -> None:
    assert no_tool_call_without_tools.ENTRY.defect == "https://github.com/vllm-project/vllm/issues/67425"
    assert no_tool_call_without_tools.ENTRY.routes == {routes.CHAT_COMPLETIONS}
