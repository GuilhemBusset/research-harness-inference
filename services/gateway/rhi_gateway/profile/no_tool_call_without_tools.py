"""The request profile's entry for a Chat Completions request with no tools (system design, sections 6.1 and 6.2, step 4).

**The branch that loses the text.** A pool whose engine runs vLLM 0.33 with automatic tool choice
and the `qwen3_coder` tool-call parser hands every request's output to that parser, whatever the
request declares. In its grammar, `<tool_call>` opens a tool call from the reasoning or the
content, and `<function=` opens one from the content. A Chat Completions request that declares no
tools gets the tool choice `"none"`, vLLM's default for it. For that choice the parser still reads
the whole grammar, then empties the tool calls of each delta: the text it read as a tool call was
never content, so nothing is left of it. The stream carries the reasoning, then deltas that are
`{}`, then the finish reason `stop`, and the student gets an empty answer. That happens when the
model, offered no tool, writes a tool call anyway (to read a file it was asked about, say), and
when it only quotes the tag in prose: everything after the tag is lost. The answer that is not
streamed loses the text the same way.

**Why the two strings are banned, and not let through.** The gateway never sees the text the
engine discarded, so it cannot give it back. The fix upstream would let it through, but it is in
no release, and the engine's maintainers hold that a tool call the request did not allow is to be
swallowed. `logit_bias` would need the token IDs of the model's tokenizer, which the gateway does
not have. vLLM's own `bad_words` takes strings: the engine tokenizes each with the served model's
tokenizer and never samples that sequence, with speculative decoding too. So this entry writes
`bad_words` as exactly the two strings that open a tool call in this grammar, in a request that
declares no tools, and the model answers in text. Nothing is lost that was not already lost: in
such a request the parser discards whatever follows either string.

A request whose `tools` holds a tool is sent as the filter left it: it needs both strings to call
its tools. `bad_words` is a field of vLLM, not of the format, so the allow-list drops whatever a
client sent under it, and this entry writes it itself, as the body filter writes `cache_salt`.

**Which pools.** The two strings are those of the grammar `qwen3_coder` runs, so the entry is for
pools whose engine parses tool calls with `qwen3_coder`: the coursework pool, and the upgrade pool,
which shares its template and parsers. It applies to the Chat Completions route only. vLLM's
Messages request has no `bad_words`, and on Responses vLLM defaults the tool choice to `"auto"`,
another branch.
"""

from __future__ import annotations

from typing import Any, Final

from rhi_common.pool_config import Pool
from rhi_gateway import routes
from rhi_gateway.errors import WireFormat
from rhi_gateway.profile import Entry
from rhi_gateway.routes import Route

BAD_WORDS_FIELD: Final = "bad_words"
TOOLS_FIELD: Final = "tools"
# The two strings that open a tool call in the grammar of `qwen3_coder`, in the order they are written.
TOOL_CALL_OPENINGS: Final = ("<tool_call>", "<function=")


def rewrite(body: dict[str, Any], pool: Pool, route: Route) -> dict[str, Any]:
    """The body with the two openings of a tool call banned, when it declares no tools; else the body as it is."""
    if body.get(TOOLS_FIELD):
        return body
    return {**body, BAD_WORDS_FIELD: list(TOOL_CALL_OPENINGS)}


ENTRY = Entry(
    name="no_tool_call_without_tools",
    wire_formats=frozenset({WireFormat.CHAT_COMPLETIONS}),
    routes=frozenset({routes.CHAT_COMPLETIONS}),
    defect="https://github.com/vllm-project/vllm/issues/67425",
    rewrite=rewrite,
)
