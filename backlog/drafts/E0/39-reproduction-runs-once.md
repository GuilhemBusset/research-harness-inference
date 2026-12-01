+++
id = "E0-39"
title = "Engine: a finding's reproduction runs once, with no second run that puts the plugin on PYTHONPATH"
labels = ["size:S", "kind:factory"]
epic = 2
+++

## Context

The owner approved this change on 2026-11-29.

`Engine._reproduction` (`tools/implementation-loop/implement_loop/engine.py`) runs a finding's
reproduction in a throwaway copy of the head. Since #815 it runs the command a second time when
pytest could not load the verifier's result plugin in the first run: `extended_pythonpath` appends,
to a literal `PYTHONPATH=<value>` that opens the command, a fresh directory that `_plugin_only`
fills with a copy of the plugin and a package `__init__.py` (`PLUGIN_PACKAGE`), and
`_run_reproduction` mounts that directory read-only through its `plugin` parameter. The case it
covers, an examiner's reproduction that replaces `PYTHONPATH`, was seen once (#766), and the
examiner's prompt already asks a pytest reproduction to extend `PYTHONPATH`, never to replace it.
For that case the engine carries about 80 lines, a 234-line test module
(`tools/implementation-loop/tests/test_reproduction_pythonpath.py`) and a section of
`tools/implementation-loop/UPSTREAM.md`. It goes: a reproduction runs once, as written, and a run
in which pytest could not load the plugin is judged like any other run that failed.

What stays as it is: a finding closes only when its reproduction passes (`_close_findings`); the
verifier's `run_check`, and the note it records when pytest could not load the plugin; the
`plus` method of the sandbox's mounts, which the verifier and the live adapter use; the
examiner's rule that a pytest reproduction extends `PYTHONPATH` (`PYTHONPATH=src:$PYTHONPATH`) and
never replaces or unsets it. No module of the safety surface changes.

## Deliverables

- [ ] `tools/implementation-loop/implement_loop/engine.py`: `Engine._reproduction` runs the command once through `_run_reproduction` and returns that run's evidence, or None, as today, when there is nothing to run or the probe's path is refused.
- [ ] `tools/implementation-loop/implement_loop/engine.py` no longer holds `_plugin_only`, `extended_pythonpath`, `PLUGIN_PACKAGE`, `_LITERAL` or `_SETS_PYTHONPATH`, and `_run_reproduction` no longer takes a `plugin` parameter.
- [ ] `tools/implementation-loop/tests/test_reproduction_pythonpath.py` is deleted.
- [ ] `tools/implementation-loop/prompts/examine.md` keeps the rule that a pytest reproduction or probe extends `PYTHONPATH` and never replaces or unsets it, and no longer says that the engine runs the command once more.
- [ ] `tools/implementation-loop/UPSTREAM.md` gains a dated section, in the form of the others, that records the removal and the files it changed.

## Acceptance criteria

- [ ] `test ! -e tools/implementation-loop/tests/test_reproduction_pythonpath.py` exits 0.
- [ ] `bash -c "! git grep -n -e _plugin_only -e extended_pythonpath -e PLUGIN_PACKAGE -e _SETS_PYTHONPATH -e 'once more with a plain' -- tools/implementation-loop/implement_loop tools/implementation-loop/prompts tools/implementation-loop/tests"` exits 0.
- [ ] `tools/implementation-loop/tests/test_review_fixes.py` and `tools/implementation-loop/tests/test_recorded_parks.py`, which run findings' reproductions, pass.
- [ ] `scripts/check.sh fast` exits 0.

## References

- `tools/implementation-loop/implement_loop/engine.py`, `Engine._close_findings` and `Engine._reproduction`
- `tools/implementation-loop/UPSTREAM.md`, section "A reproduction that cannot load the verifier's plugin runs again with it (2026-11-26)"
- `docs/adr/0001-software-factory.md`, decision 10
