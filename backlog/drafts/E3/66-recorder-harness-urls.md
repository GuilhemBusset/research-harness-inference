+++
id = "E3-66"
title = "Capture recorder: replace the public URLs of a harness's vendor by an example host before the scrubber reads a capture"
labels = ["size:M", "kind:test"]
epic = 5
+++

## Context

The owner approved this change on 2026-11-29.

The recorder of #177 (`tests/replay/record.py`, class `Session`) makes each recorded exchange
neutral (class `Neutral`: the endpoint's host, the key, the home directory, the user name), then
hands it to the scrubber (`check` in `tests/replay/scrub.py`). The scrubber's rule `host` refuses a
URL whose host is not `example.com` or a name below it, anywhere in a text, and the recorder writes
no capture the scrubber refuses. Claude Code writes a URL of its own product page,
`https://claude.com/claude-code`, in the first user block of every request, so every turn of a
Claude Code session is refused and the recording of #177's third acceptance item cannot be made.
Its system prompt and tool descriptions can also carry other public URLs of its vendor: its
documentation under claude.com and its issue tracker under github.com/anthropics.

The fix is in the recorder, not in the scrubber: a small fixed list of the public names a harness
writes in its own text, each replaced by an example host, as the endpoint's host already is, before
the scrubber reads the capture. The scrubber and its rule `host` stay as they are for every other
host, and for every capture not made by the recorder. A name is replaced only as a whole name, so a
host that merely ends with one of them is still refused. A public URL that a harness writes and
that is not on the list is still refused: the recorder prints the rule and the place, never the
value, and the name joins the list by a reviewed change.

The list: claude.com and anthropic.com, each with the names below it, and github.com/anthropics/.
The replacement host is harness.example.com, distinct from the endpoint's `EXAMPLE_HOST`.

Once this lands, the owner records the captures of #177's third acceptance item again, against
the deployed mock pool.

## Deliverables

- [ ] `tests/replay/record.py` holds the fixed list HARNESS_URLS, whose values are claude.com, anthropic.com and github.com/anthropics/, and the replacement host HARNESS_HOST, harness.example.com.
- [ ] `tests/replay/record.py`: in every text of a recorded request and answer, each value of HARNESS_URLS that stands as a whole name (no letter, digit or hyphen just before it, and none just after its host part) is replaced by HARNESS_HOST, in any letter case and in the percent-encoded and JSON-escaped spellings that `Neutral` already replaces the endpoint's host in, before the scrubber reads the capture; base64 payloads are kept byte for byte, as today.
- [ ] The docstring of `tests/replay/record.py` names the list, the replacement host, and why they exist.
- [ ] `tests/replay/test_record.py` gains tests of the replacement against the local stack.
- [ ] `tests/replay/test_scrub.py` gains a test that the scrubber still refuses, under its rule `host`, a capture whose text holds https://claude.com/claude-code.

## Acceptance criteria

- [ ] `tests/replay/test_record.py` holds that a request whose first user block holds https://claude.com/claude-code and whose system prompt holds https://github.com/anthropics/claude-code/issues and a URL of a name below claude.com is written as a capture that the scrubber accepts, that holds neither claude.com nor github.com, and that the replay harness replays.
- [ ] `tests/replay/test_record.py` holds that a request holding a URL whose host ends with claude.com without being claude.com or a name below it, or a github.com URL outside /anthropics/, is not written, and that the recorder prints the rule `host`.
- [ ] `tests/replay/test_scrub.py` passes, its new test included.
- [ ] `uv run --locked pytest tests/replay` passes.
- [ ] `scripts/check.sh fast` exits 0.

## References

- `tests/replay/scrub.py`, the rule `host`
- `tests/replay/record.py`, classes `Neutral` and `Session`
- `tests/captures/README.md`
- `docs/design/system-design.md`, sections 6.2 and 10
