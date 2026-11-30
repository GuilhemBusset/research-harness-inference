+++
id = "E9-01"
title = "Tidy the comments of the CDK app and of the tests"
labels = ["size:M", "kind:docs"]
epic = "E9"
+++

## Context

This issue changes comments, docstrings and Markdown prose only. The code was written over several
weeks, issue by issue, and some of its text now describes a design that was replaced (scaling by
load gave way to booked sessions, system design section 5.6), names the issue that wrote it, or was
edited without being rewrapped. The entries below were found by reading the code and checked
against it.

Rules for every entry:

- No statement, expression, name, import, decorator or non-docstring string literal changes; no
  file is added, moved or deleted; every test passes as it did. The house style stays: prose
  docstrings that give the reason and cite the system design by section and the evidence by id.
- Each entry gives a file, a line as of the commit the issue was written on (it may have moved), what
  is wrong and the fix. A fix quoted in double quotes may be adjusted to fit the sentence; its meaning
  may not. An entry found already correct is left as it is. Nothing outside the entries changes.
- "Rewrap" means: reflow that paragraph or bullet to the width its neighbours use (100 columns),
  changing no word.

The builder and the examiner can confirm that only docstrings and comments changed with this check,
run from the worktree's root (it prints the changed Python files whose code differs from the merge
base once docstrings are removed; comments never reach the syntax tree):

```
python3 - <<'PY'
import ast, subprocess
def run(*a): return subprocess.run(a, capture_output=True, text=True, check=True).stdout
def code(text):
    tree = ast.parse(text)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            node.body = body[1:] or [ast.Pass()]
    return ast.dump(tree)
base = run("git", "merge-base", "HEAD", "origin/main").strip()
files = run("git", "diff", "--name-only", "--diff-filter=M", base, "--", "*.py").split()
bad = [f for f in files if code(run("git", "show", f"{base}:{f}")) != code(open(f, encoding="utf-8").read())]
print("code changed in:", *bad) if bad else print(f"same code in {len(files)} changed files")
raise SystemExit(1 if bad else 0)
PY
```

Nothing this issue changes is deployed: the CDK app's comments do not reach a template, and the
tests are not shipped. Leave `tests/unit/test_examiner_issue22_*.py` and `tests/policy/` alone.

### Entries: the CDK app

- `src/rhi/config.py`, line 548: "the one the issue that added the key chose and stated" names an
  issue. Fix: "the one chosen for the key and stated in its comment".
- `src/rhi/config.py`, lines 552, 554, 584-585, 587, 590, 601 and 607: delete each parenthesis that
  names an issue id: "(issue E4-44)", "(issue E2-47)", "(issue E4-30)" (split across lines 584-585),
  "(issue E4-36)" twice, "(issue E6-07)", "(issue E4-17)"; rewrap a comment the deletion leaves ragged.
- `src/rhi/stage.py`, line 8: delete "warm pool" from what the stage builds no part of: no warm pool
  exists (`src/rhi/pools/group.py` keeps no stopped instance).
- `src/rhi/stage.py`, line 50: "Each construct arrives with its own issue and reads what it needs"
  becomes "Each construct reads what it needs".
- `src/rhi/pools/group.py`, lines 37-38 of the module docstring: delete the sentence "The first
  deployment that names the group replaces, once, the group CloudFormation had named, and its
  instances.": a one-time transition that is over.
- `src/rhi/pools/group.py`, lines 94 and 106: delete "(issue E2-38)" and "(issue E2-42)".
- `src/rhi/pools/scaler.py`, lines 5-7: "the gateway and the admin may invoke it too, the gateway
  through the grant its own construct makes on `function`, the admin with the admin's credentials"
  is stale: nothing in `src/rhi/gateway/` grants an invocation, and
  `services/gateway/rhi_gateway/main.py` says nothing is built that calls the scaler. Fix: "the admin
  may invoke it too, with the admin's credentials".
- `src/rhi/pools/stack.py`, lines 99-100: "which later issues grant what their resources need" names
  issues. Fix: "to which each construct that creates a resource adds its grant"; rewrap that
  paragraph, whose line 99 ends after two words.
- `src/rhi/pools/release.py`, line 101: "given to the hooks by the issue that creates them" becomes
  "given to the hooks (`rhi.pools.hooks`)".
- `src/rhi/pools/role.py`, line 9: "Each grant is made by the issue that creates its resource"
  becomes "Each grant is made by the construct that creates its resource".
- Rewrap: `src/rhi/pools/group.py` line 47 (the launch template's paragraph),
  `src/rhi/pools/stack.py` line 185, `src/rhi/guardrails/stack.py` line 45,
  `src/rhi/network/access_logs.py` line 13.

### Entries: the tests

- `tests/unit/test_config.py`, line 21: "The keys of the table in the issue that introduced the
  loader" becomes "The keys the owner's configuration first held".
- `tests/unit/test_config.py`, lines 367, 376, 389, 445 and 514: delete the parenthesis naming an
  issue id ("(issue E2-47)", "(issue E4-44)", "(issue E4-36)", "(issue E4-17)", "(issue E2-47)").
- `tests/synth/test_packaging.py`, line 33: delete "(issue E1-16, the table of its Context)".
- `tests/unit/common/test_engine_metrics.py`, line 113: "without its name, which the issue gives"
  becomes "without its name, which this test fixes".
- `tests/unit/test_ci_workflow.py`, line 10: "The rules are true of the workflow before and after the
  job `container-tests` is added to it." describes a change that is done. Fix: "The rules hold
  whether or not the workflow has the job `container-tests`."
- `tests/unit/scaler/test_settings.py`, line 44: "A field of a later issue: ignored here." becomes
  "A field this version does not know: ignored here."
- `tests/unit/test_layout.py`, line 108: "as later issues' test files will run" becomes "as every
  test file runs".
- `tests/container/README.md`, line 4: "The first is the Grafana sign-in test" reads as if it were
  the only one; the folder holds six. Fix: "One of them is the Grafana sign-in test".
- Rewrap each docstring or comment paragraph that holds these lines of more than 120 characters:
  `tests/replay/harness.py` 322; `tests/replay/record.py` 794, 802; `tests/replay/scrub.py` 35, 61;
  `tests/replay/test_replay.py` 118; `tests/replay/test_scrub.py` 127, 132;
  `tests/synth/test_alarms_gateway.py` 1; `tests/synth/test_grafana_dashboards.py` 4;
  `tests/synth/test_pipeline_hold.py` 5; `tests/synth/test_pipeline_verify.py` 3;
  `tests/synth/test_pool_zones.py` 82; `tests/synth/test_tables.py` 12; `tests/unit/admin/conftest.py` 5;
  `tests/unit/dashboards/test_class_students.py` 1; `tests/unit/dashboards/test_class_tokens.py` 1;
  `tests/unit/dashboards/test_inference.py` 1; `tests/unit/dashboards/test_objectives.py` 1;
  `tests/unit/gateway/test_budget_dynamodb.py` 5; `tests/unit/gateway/test_context_length.py` 1;
  `tests/unit/gateway/test_coursework_profile.py` 193; `tests/unit/gateway/test_profile_no_tool_call.py` 1; `tests/unit/gateway/test_local.py` 67;
  `tests/unit/gateway/test_readiness.py` 199; `tests/unit/gateway/test_student_metrics.py` 464, 562;
  `tests/unit/gateway/test_time_to_first_token.py` 1, 225; `tests/unit/spikes/test_common.py` 3;
  `tests/unit/spikes/test_s3.py` 6; `tests/unit/spikes/test_s5_postings.py` 159. A one-line
  docstring that is too long becomes a short first line and a paragraph.

## Deliverables

- [ ] The comments and docstrings of `src/rhi/config.py`, `src/rhi/stage.py`, `src/rhi/pools/`, `src/rhi/guardrails/stack.py` and `src/rhi/network/access_logs.py` read as the entries of the Context say.
- [ ] The comments and docstrings of `tests/unit/`, `tests/synth/` and `tests/replay/`, and the text of `tests/container/README.md`, read as the entries of the Context say.
- [ ] No code changes: once docstrings are removed, every changed Python file has the syntax tree it had on main, and no other file changes.

## Acceptance criteria

- [ ] `scripts/check.sh fast` exits 0 on the branch.
- [ ] `uv run --locked pytest tests/unit tests/replay -q` passes with the same tests as on main.
- [ ] `uv run --locked pytest tests/synth/test_packaging.py tests/synth/test_pool_group.py -q` passes.
- [ ] `git grep -qE "issue E[0-9]+-[0-9]+" -- src/rhi/config.py src/rhi/pools tests/unit/test_config.py tests/synth/test_packaging.py` exits 1: no issue id is left there.

## References

- `docs/design/system-design.md`, sections 4.5 and 5.6
- `AGENTS.md`, "Public-repository hygiene"
