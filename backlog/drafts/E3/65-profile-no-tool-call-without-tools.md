+++
id = "E3-65"
title = "Request profile: the coursework model cannot open a tool call in a Chat Completions request that declares no tools, so that vLLM no longer empties the answer"
labels = ["size:M", "kind:app"]
epic = 5
+++

## Context

Pi 1.5.2, through the gateway, sent this streamed request to the model `coursework`. The pool
serves `nvidia/Qwen3.8-27B-NVFP4` on vLLM 0.33.0 with `--enable-auto-tool-choice`,
`--tool-call-parser qwen3_coder` and `--reasoning-parser qwen3`. The request declares no tools:

```json
{"model":"coursework","messages":[{"role":"developer","content":"You are a research assistant. Be concise.\n\n<cwd>\n/some/workspace\n</cwd>"},{"role":"user","content":[{"type":"text","text":"What is in README.md?"}]}],"stream":true,"stream_options":{"include_usage":true},"store":false,"max_completion_tokens":32000,"reasoning_effort":"low"}
```

In about two runs in three, the stream carried a short reasoning delta ("...Let me read it."),
then about 50 chunks whose delta is `{}`, then the finish reason `stop`. The usage counted about
77 completion tokens, about 25 of them reasoning. There was no content and no tool call, so the
student got an empty answer. The other runs answered in text, some with a fenced `cat README.md`.

**Where the text goes.** The gateway forwards the engine's stream unchanged, except for hiding the
usage chunk from a client that did not ask for it (`services/gateway/rhi_gateway/usage/chat.py`).
The text is lost inside vLLM. Line numbers are those of the tag v0.33.0:

1. A request that declares no tools gets `tool_choice` `"none"`, its default
   (`vllm/entrypoints/openai/chat_completion/protocol.py`, lines 260 to 266). The gateway sends
   no `tool_choice` the client did not send (`services/gateway/rhi_gateway/formats/chat.py`).
2. With `--enable-auto-tool-choice`, every request's parser holds the tool parser, whatever the
   request declares (`vllm/parser/parser_manager.py`, line 34, and `_in_tool_call_phase` in
   `vllm/parser/abstract_parser.py`, line 799). `qwen3_coder` is `Qwen3EngineToolParser`, which
   runs the grammar of `vllm/parser/qwen3.py`. In that grammar `<tool_call>` opens a tool call
   from the reasoning and from the content, and `<function=` opens one from the content (lines
   200, 205 and 210).
3. For `tool_choice` `"none"`, an engine-based parser runs the whole grammar and then empties the
   delta's tool calls (`vllm/parser/abstract_parser.py`, lines 712 to 727). The text that the
   grammar read as a tool call was never content, so nothing is left of it. The engine's own
   suppression of tool calls is set only when the request declares tools
   (`vllm/parser/engine/parser_engine.py`, line 485), and it discards the same text.
4. An emptied list is false, so the stream processor keeps the delta
   (`vllm/entrypoints/openai/chat_completion/stream_processor.py`, line 84), and the server sends
   a chunk for every delta that is not None (`vllm/entrypoints/openai/chat_completion/serving.py`,
   line 738). Those are the `{}` chunks. No tool call was streamed, so the finish reason is `stop`.
   The answer that is not streamed loses the text the same way (`abstract_parser.py`, line 401).

The 52 or so tokens that were neither reasoning nor content are the tool call the model wrote to
read the file. That the model wrote one is inferred: its text never leaves the engine.

**Upstream.** This is vLLM issue 67425. A comment there reproduces it with Qwen3.8-27B and these
two parsers, and shows that a request that only quotes `<tool_call>` in prose loses everything
after the tag. Pull request 67427 would let the text through. It is open and in no release, and
the same branch is in v0.34.0 and on main. The maintainers hold that a tool call the request did
not allow is to be swallowed (pull request 49409, closed unmerged). A comment there proposes that
a parser with a tool-call start token block that token during decoding when no tools are given.

**The fix** takes that proposal, as an entry of the request profile. In a Chat Completions request
that declares no tools, the gateway writes `bad_words` with the two strings that open a tool call
in this grammar, `<tool_call>` and `<function=`. vLLM tokenizes each with the served model's own
tokenizer and never samples that sequence (`SamplingParams.update_from_tokenizer` in
`vllm/sampling_params.py`; with speculative decoding too, in `vllm/v1/sample/rejection_sampler.py`).
The model then answers in text, as it did in the runs that worked. Nothing is lost that is not
already lost: in such a request the parser discards whatever follows either string. A request that
declares tools is sent as it was: it needs both strings to call them.

`bad_words` is a field of vLLM, not of the format. The allow-list drops it from what a client
sends; the entry writes it itself, as the body filter writes `cache_salt`. The two strings are
those of the grammar that `qwen3_coder` runs, so the entry is for pools whose engine parses tool
calls with it: the coursework pool, and the upgrade pool, which shares its template and parsers.

**Ruled out:**

- Leaving `--enable-auto-tool-choice` and `--tool-call-parser` out of the pool's flags
  (`src/rhi/pools/vllm_command.py`): then no harness's tool call would be parsed.
- A flag of vLLM: none at v0.33.0 changes this branch. `--exclude-tools-when-tool-choice-none`
  only changes the prompt of a request that declares tools.
- A `tool_choice` the client did not send: vLLM refuses `"auto"` without tools. With `null` the
  calls are parsed, then dropped because the choice is not `"auto"` (`keeps_tool_calls` in
  `vllm/entrypoints/openai/chat_completion/message_assembly.py`): the empty chunks go, and the
  text is still lost.
- Recovering the text in the gateway: the engine never sends it. Only per-token logprobs would
  carry it, and rebuilding text from them is fragile and costs every request.
- `logit_bias`, which is a field of the format: it takes token IDs of the model's tokenizer, which
  the gateway does not have.
- A newer engine or a patched one: no release fixes it, the upstream fix is unmerged and its
  author says its tests have not been run, and the engine's image installs nothing on top of
  upstream (`services/engine/vllm/Dockerfile`).
- The Messages and Responses routes are left out. vLLM's Messages request has no `bad_words`, and
  its conversion to a chat request copies only the fields it names, so the entry could not work
  there. On Responses, vLLM defaults `tool_choice` to `"auto"`, another branch. Whether a request
  with no tools loses its text on either route has not been measured.

The deployed configuration names a pool's profile entries, and the owner writes it to SSM. So the
coursework pool takes the entry in `config.example.toml` here, and in the deployed configuration as
an obligation of the owner.

Suggested branch: `fix/profile-no-tool-call-without-tools`

## Deliverables

- [ ] `services/gateway/rhi_gateway/profile/no_tool_call_without_tools.py` defines the entry no_tool_call_without_tools: a Chat Completions request whose body has no tools field, or whose tools field is null, is sent with its bad_words field set to exactly the two strings `<tool_call>` and `<function=`, in that order.
- [ ] The entry sends a request whose tools field holds at least one tool as the filter left it, applies to the Chat Completions route only, and names its defect, https://github.com/vllm-project/vllm/issues/67425.
- [ ] The docstring of `services/gateway/rhi_gateway/profile/no_tool_call_without_tools.py` says which vLLM branch loses the text, why the two strings are banned and not passed through, and that the entry is for pools whose engine parses tool calls with qwen3_coder.
- [ ] `services/gateway/rhi_gateway/profile/__init__.py` lists the fifth entry in its docstring.
- [ ] `config.example.toml` names no_tool_call_without_tools in the coursework pool's request_profile, after tool_reference_as_text, and the comment above the pool says what the entry does.
- [ ] `tests/captures/profile-no-tool-call-without-tools/` holds a capture, built under the capture rules, of the streamed Pi request of the Context, stating as its profile this entry alone, holding no student key, whose engine-side body carries the two strings in bad_words and whose answer streams content deltas and the usage chunk.
- [ ] `tests/unit/gateway/test_profile_no_tool_call.py` covers the entry.
- [ ] `tests/unit/gateway/test_coursework_profile.py` and `tests/unit/test_config.py` expect the coursework pool's five entries in order, and the first also expects the Pi request of the Context to reach the coursework engine with the two strings in bad_words.
- [ ] `docs/design/system-design.md` says in section 6.2, step 4, that the coursework model's profile has five entries, what the fifth does and why.

## Acceptance criteria

- [ ] `uv run --locked pytest tests/unit/gateway/test_profile_no_tool_call.py` passes: a Chat Completions request with no tools field, and one whose tools is null, reach the engine with bad_words equal to the two strings in order, a request with one function tool reaches it with no bad_words field, and a bad_words field the client sent never reaches the engine.
- [ ] `uv run --locked pytest tests/replay/test_replay.py tests/unit/gateway/test_coursework_profile.py tests/unit/gateway/test_profile.py tests/unit/test_config.py` passes with the capture of `tests/captures/profile-no-tool-call-without-tools/`.
- [ ] `scripts/check.sh fast` exits 0.
- [ ] The deployed configuration of the coursework pool names no_tool_call_without_tools in its request_profile, after tool_reference_as_text, written to SSM with the owner's configuration tool (needs aws:account).
- [ ] The request of the Context, sent ten times through the gateway to the coursework pool, gets ten streams that each carry content text, none of them ending with only empty deltas after the reasoning (needs gpu:capacity).

## References

- `docs/design/system-design.md`, sections 6.1 and 6.2, step 4
- `services/gateway/rhi_gateway/profile/__init__.py`, the rules of an entry
- `services/gateway/rhi_gateway/profile/tool_reference_as_text.py`, the last entry added
- `services/gateway/rhi_gateway/formats/chat.py`, the allow-list of Chat Completions
- `services/gateway/rhi_gateway/body.py`, step 8
- `tests/captures/README.md`, what a capture is and its rules
- vLLM at the tag v0.33.0, the files named in the Context, at https://github.com/vllm-project/vllm/tree/v0.33.0
- vLLM issue 67425 and pull requests 67427 and 49409, at https://github.com/vllm-project/vllm
