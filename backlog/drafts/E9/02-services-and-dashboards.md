+++
id = "E9-02"
title = "Tidy the comments of the services, the admin CLI, the student CLI and the dashboards"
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

The gateway's package is part of each pool's release archive (`src/rhi/pools/release.py`, "The
files"), so merging this issue changes the release once, with no other effect: keep every change of
`services/gateway/` in this one issue. `services/engine/` and `services/common/` are out of scope.

### Entries: stale or garbled text

- `services/scaler/rhi_scaler/handler.py`, line 3: "The gateway calls it when a request needs a
  cold pool, a one-minute schedule calls it, and so does the admin CLI." is stale: with booked
  sessions no request wakes a pool (`services/scaler/rhi_scaler/decide.py`, "a held request starts
  no instance"; `services/gateway/rhi_gateway/main.py`, nothing is built that calls the scaler).
  Fix: "A one-minute schedule calls it, and so does the admin CLI."
- `services/scaler/rhi_scaler/settings.py`, line 25: "later issues add fields, each with a default"
  names issues. Fix: "a field added later has a default"; rewrap.
- `services/reporter/rhi_reporter/measure.py`, lines 121-123, the docstring of `statuses`: the last
  sentence, "ValueError, before any status is built, for anything the module's rules do not allow.",
  has no verb and is glued onto a 134-character line. Fix: "It raises `ValueError`, before any
  status is built, for anything the module's rules do not allow."; rewrap.
- `services/gateway/rhi_gateway/app.py`, line 60: the sentence that starts "`build_app` given the
  readiness reader" is glued onto the metrics paragraph. Fix: rewrap, and start a new paragraph at
  "`build_app`".
- `services/gateway/rhi_gateway/body.py`, line 50: "`KEEP` is for a value that is data to the
  engine" starts a new topic glued onto the `Kinds` sentence. Fix: rewrap, with a new paragraph at
  "`KEEP`".
- `dashboards/rhi_dashboards/build.py`, line 9: "`config` is the configuration (`rhi.config.Config`)"
  starts a new topic glued onto the sentence before. Fix: rewrap, with a new paragraph at
  "`config`".

### Entries: rewrap only

Rewrap each docstring or comment paragraph that holds one of these lines, each longer than its
neighbours (a sentence added without reflowing):

- `services/gateway/rhi_gateway/budget.py` lines 99, 103, 213, 232, 246-250, 603, 813;
  `services/gateway/rhi_gateway/app.py` 325; `services/gateway/rhi_gateway/proxy.py` 36, 415;
  `services/gateway/rhi_gateway/metrics.py` 26; `services/gateway/rhi_gateway/readiness.py` 29;
  `services/gateway/rhi_gateway/telemetry.py` 223; `services/gateway/rhi_gateway/formats/messages.py`
  166; `services/gateway/rhi_gateway/formats/responses.py` 42;
  `services/gateway/rhi_gateway/profile/system_in_place.py` 1;
  `services/gateway/rhi_gateway/profile/no_tool_call_without_tools.py` 1.
- `services/scaler/rhi_scaler/decide.py` 74; `services/issuer/rhi_issuer/rules.py` 256;
  `services/reporter/rhi_reporter/handler.py` 37; `services/reporter/rhi_reporter/measure.py` 45;
  `services/reporter/rhi_reporter/status.py` 38.
- `admin/rhi_admin/privacy.py` 39; `admin/rhi_admin/spikes.py` 6; `client/rhi_cli/wait.py` 112.
- `dashboards/rhi_dashboards/cost.py` 61; `dashboards/rhi_dashboards/deployments.py` 6, 21;
  `dashboards/rhi_dashboards/inference.py` 54; `dashboards/rhi_dashboards/rules.py` 59, 576;
  `dashboards/rhi_dashboards/fleet.py` 1, 218; `dashboards/rhi_dashboards/class_machines.py` 145;
  `dashboards/rhi_dashboards/check.py` 216.

A one-line docstring that is too long becomes a short first line and a paragraph.

## Deliverables

- [ ] The comments and docstrings of `services/gateway/`, `services/scaler/`, `services/issuer/` and `services/reporter/` read as the entries of the Context say.
- [ ] The comments and docstrings of `admin/rhi_admin/`, `client/rhi_cli/` and `dashboards/rhi_dashboards/` read as the entries of the Context say.
- [ ] No code changes: once docstrings are removed, every changed Python file has the syntax tree it had on main, and no other file changes.

## Acceptance criteria

- [ ] `scripts/check.sh fast` exits 0 on the branch.
- [ ] `uv run --locked pytest tests/unit/gateway tests/unit/scaler tests/unit/issuer tests/unit/reporter tests/unit/admin tests/unit/client tests/unit/dashboards -q` passes with the same tests as on main.
- [ ] `git grep -qE "The gateway calls it when a request needs a cold pool" -- services/scaler` exits 1: the stale sentence is gone.

## References

- `docs/design/system-design.md`, sections 5.1 and 5.6
