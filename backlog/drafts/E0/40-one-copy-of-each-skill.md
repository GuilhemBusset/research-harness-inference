+++
id = "E0-40"
title = "One copy of each shared skill: the Claude Code skill files link to those under .agents/skills/"
labels = ["size:M", "kind:factory"]
epic = 2
+++

## Context

The owner approved this change on 2026-11-29.

Each of the four shared skills (backlog, evaluate, implement, ship) is checked in twice today:
`.claude/skills/<name>/SKILL.md`, which Claude Code reads, and `.agents/skills/<name>/SKILL.md`,
which Codex reads. The step skills of `scripts/check.sh` (`do_skills`) diffs each pair, and CI runs
it in the job checks. Every change to a skill is made twice, and a change made once fails the gate.

One copy stays, under `.agents/skills/`: that folder is the open Agent Skills location, and it
already holds what only Codex reads (`agents/openai.yaml` beside three of the skills). Each Claude
Code file becomes a relative symbolic link to it. The link is to the file, not to the skill's
folder: Claude Code's folders stay as they are, and Codex reads regular files. The repository only
needs to work on Linux, where git checks a link out as a link. The hygiene scanner reads a link as
its target's name, and the engine's copies of a worktree keep links (mode 120000).

The check keeps its place and its name: instead of comparing two copies, it checks that each pair
is a link to the one copy, so the two can no longer differ. The frontmatter that only Claude Code
reads (`disable-model-invocation`) is in the shared file today and stays there.

This issue names protected paths: `.claude/skills/`, `.agents/skills/`, `scripts/check.sh` (also
on the safety surface) and `.github/workflows/ci.yml`. A certified change to a workflow is landed
by the owner, not pushed by the loop.

## Deliverables

- [ ] `.agents/skills/backlog/SKILL.md`, `.agents/skills/evaluate/SKILL.md`, `.agents/skills/implement/SKILL.md` and `.agents/skills/ship/SKILL.md` stay regular files with their text, except the sentence about the two copies, which now says that the Claude Code file is a link to this one and that the gate script checks the link.
- [ ] `.claude/skills/backlog/SKILL.md`, `.claude/skills/evaluate/SKILL.md`, `.claude/skills/implement/SKILL.md` and `.claude/skills/ship/SKILL.md` are each committed as a symbolic link whose target is the relative path ../../../.agents/skills/NAME/SKILL.md of the same skill.
- [ ] `scripts/check.sh`: the step skills passes when, for every skill of its list, the file under `.agents/skills/` is a regular file and the file under `.claude/skills/` is a symbolic link with exactly that target, and otherwise fails and names the skill; its comments say so.
- [ ] `.github/workflows/ci.yml`: the comment and the name of the step that runs the step skills say that it checks the links, not that two copies are byte-identical.
- [ ] `tests/unit/test_skill_links.py` runs the step skills of a copy of `scripts/check.sh` over copies of the two skill folders in a temporary directory.

## Acceptance criteria

- [ ] `scripts/check.sh skills` exits 0.
- [ ] `bash -c 'for n in backlog evaluate implement ship; do test -f .agents/skills/$n/SKILL.md && test ! -L .agents/skills/$n/SKILL.md && test "$(readlink .claude/skills/$n/SKILL.md)" = "../../../.agents/skills/$n/SKILL.md" || exit 1; done'` exits 0.
- [ ] `tests/unit/test_skill_links.py` passes and holds that the step skills fails when one Claude Code skill file is a regular file with the same bytes as its Codex file, and when a link's target is another skill's file.
- [ ] `scripts/check.sh fast` exits 0.
- [ ] The owner confirms that, in a fresh clone of `main`, Claude Code offers the skills backlog, evaluate, implement and ship with the text of the files under `.agents/skills/`, and Codex offers the same four (needs human:owner-decision).

## References

- `scripts/check.sh`, function `do_skills`
- `.github/workflows/ci.yml`, job checks
- `tools/hygiene/scan.py`, functions `_walk` and `_read`
- `tools/implementation-loop/implement_loop/config.py`, `PROTECTED_PREFIXES` and `SAFETY_SURFACE_FILES`
