+++
id = "E0-42"
title = "Engine: a plan entry no longer quotes its item, and the plan lint no longer checks a quote"
labels = ["size:M", "kind:factory"]
epic = 2
+++

## Context

The owner approved this change on 2026-11-29.

Each entry of a builder's plan carries a `quote`: words copied from the ledger item that its
reading relies on (`tools/implementation-loop/prompts/plan.md`; `ITEM_PLAN` in
`tools/implementation-loop/implement_loop/schemas.py`; the dataclass `ItemPlan` in
`tools/implementation-loop/implement_loop/agents.py`). `lint_plan` in
`tools/implementation-loop/implement_loop/gate.py` refuses an entry whose quote is not at least two
words of the item ("its reading must quote words of the item"), and `repair_plan` fills the field
with the whole item when it repairs a plan. The quote proves nothing the plan entry's id does not:
the id already names the item, and the engine holds the item's text. The field and its check go.

Every other quote stays, with `quote_ok` that checks them: a triage objection quotes the item it
is about (`keep_objection`); an examiner's finding blocks only if it quotes its item or names a
safety invariant (`classify`); an `unmet` verdict quotes its item (`review_verdicts`); a
`deferred` plan entry, a triage dependency and a `depends` request quote the other
issue (`depends_quote`). The examiner's and the triage prompts are unchanged.

A plan saved before this change may still hold a `quote` in its entries; nothing reads it, and it
does no harm. `gate.py` and the live adapter `live.py` are on the safety surface; this issue names
`gate.py`, and `live.py` needs no change, since it builds each `ItemPlan` from the schema's fields.

## Deliverables

- [ ] `tools/implementation-loop/implement_loop/schemas.py`: `ITEM_PLAN` has no `quote` field, and keeps `depends_quote`.
- [ ] `tools/implementation-loop/implement_loop/agents.py`: the dataclass `ItemPlan` has no `quote` field, and the fake planner builds its entries without one.
- [ ] `tools/implementation-loop/implement_loop/gate.py`: `lint_plan` no longer asks a plan entry to quote its item and `repair_plan` writes no `quote`; `quote_ok` and its other callers are unchanged.
- [ ] `tools/implementation-loop/prompts/plan.md` no longer asks for `quote`, and still asks for `depends_quote` on a `deferred` entry.
- [ ] `tools/implementation-loop/tests/test_live.py`, `tools/implementation-loop/tests/test_reclassified_commands.py` and `tools/implementation-loop/tests/test_protected_paths.py` build their plan entries without `quote`.
- [ ] `tools/implementation-loop/tests/test_plan_lint.py` tests `lint_plan` and `keep_objection` directly.
- [ ] `tools/implementation-loop/UPSTREAM.md` gains a dated section, in the form of the others, that records the change and the files it changed.

## Acceptance criteria

- [ ] `tools/implementation-loop/tests/test_plan_lint.py` holds that `lint_plan` reports no problem for a complete plan whose entries carry no quote and whose readings share no word with their items.
- [ ] `tools/implementation-loop/tests/test_plan_lint.py` holds that `lint_plan` still reports a `deferred` entry whose `depends_quote` is not in the title or body of the issue it names, and that `keep_objection` still drops a misreading objection whose quote is not words of its item.
- [ ] `tools/implementation-loop/tests/test_live.py`, `tools/implementation-loop/tests/test_reclassified_commands.py` and `tools/implementation-loop/tests/test_protected_paths.py` pass.
- [ ] `bash -c "! git grep -n -e 'reading must quote' -e 'quote.: words copied from the item' -- tools/implementation-loop/implement_loop tools/implementation-loop/prompts"` exits 0.
- [ ] `scripts/check.sh fast` exits 0.

## References

- `tools/implementation-loop/implement_loop/gate.py`, functions `quote_ok`, `lint_plan`, `repair_plan`, `keep_objection` and `classify`
- `tools/implementation-loop/implement_loop/live.py`, the plan role's result
- `tools/implementation-loop/prompts/triage.md`
- `tools/implementation-loop/prompts/examine.md`
