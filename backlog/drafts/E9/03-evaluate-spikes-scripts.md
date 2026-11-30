+++
id = "E9-03"
title = "Tidy the comments of the evaluation tool, the spikes, the pipeline's scripts and the setup notes"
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

The suite's content hash is taken over the parsed document (`tools/evaluate/contracts.py`,
`Suite`), so a comment of `tools/evaluate/suites/course-v1.toml` changes no workload. Leave the
student-task fixtures alone: `tools/evaluate/course/**/task/`, `tools/evaluate/fixtures/` and
`spikes/s3_task/`.

### Entries: stale text

- `tools/evaluate/suites/course-v1.toml`, lines 138-140: "The fixtures and the graders arrive with
  the tasks. Until an instance has its own, both of its digests are the one of no file, sixty-four
  zeros." is over: every instance has its own digests. Fix: "The fixtures and the graders are those
  of each task's package under `tools/evaluate/course/`." Rewrap the paragraph of line 136.
- `tools/evaluate/__init__.py`, lines 12-20: the overview of `evaluate.course` names three families
  and says "The three graders need the standard library only", but there is a fourth,
  `evaluate.course.research` (`tools/evaluate/course/research/`, task `research.t01` in the suite).
  Fix: add one sentence on it, "`evaluate.course.research` is the grounded-research task: its
  packet, its search tool and, kept outside every workspace, its grader.", and write "The four
  graders".
- `spikes/s7_drain.py`, lines 167-170: "from issue E6-15 on: before it is deployed, a lowered session
  releases nothing, the waits of steps 2 to 4 run out, and only the stop of the session makes
  instances leave" is a build-order note that is over (`services/scaler/rhi_scaler/decide.py`
  releases the instances of a lowered session). Fix: "The scaler releases the instances of a lowered
  session."
- `spikes/s8_stickiness.py`, lines 166-168: the same note, "from issue E6-15 on: before it is
  deployed, the departure does not come, and the run ends not measured, with its session stopped".
  Fix: "The scaler releases an instance of a lowered session."
- `spikes/s8_stickiness.py`, lines 96-97: "(section 5.5, issue E2-75)" becomes "(section 5.5)".
- `spikes/s5_capacity.py`, lines 177-178 and 1346: delete "issue E4-31" from both parentheses
  ("(`rhi.config`)", and none left in `floors_of`'s docstring).
- `spikes/s5_capacity.py`, lines 91-92 and 581: the pools keep no stopped instance (system design,
  section 4.5). "so that a warm instance stopped between two periods of service is not charged for
  the gap" becomes "so that an instance is not charged for a gap between two periods of service";
  "a warm instance stopped and started again" becomes "an instance that left and came back".
- `spikes/loadgen.py`, line 5: the gateway holds no request (system design, section 5.3). Delete
  "the hold, " from "the request profile, the hold and affinity".
- `spikes/loadgen.py`, lines 103-104: "a held stream is kept alive well inside it, and a quiet one is
  the engine computing" becomes "a quiet stream is the engine computing".
- `spikes/loadgen.py`, line 109: the gateway sends no keep-alive of its own
  (`services/gateway/rhi_gateway/app.py`). "A keep-alive on a Messages stream, the gateway's or the
  engine's" becomes "The engine's keep-alive on a Messages stream".
- `spikes/s7_drain.py`, lines 135-136: "The gateway may write a keep-alive, `ping` on Messages, while
  it holds a stream" becomes "The engine may write a keep-alive, `ping` on Messages"; line 267: "The
  gateway's keep-alive on a Messages stream it holds." becomes "The engine's keep-alive on a
  Messages stream."
- `spikes/dry_run_class.py`, lines 37-40: "**Whether a request was held** is the gateway's own
  decision ... which a warm request then gets too." describes a hold the gateway no longer makes.
  Fix: "**Whether a request was held** is read from the header `loadgen.HELD_HEADER`
  (`loadgen.Record.held`). The gateway holds no request (section 5.3), so it reads false on every
  request."
- `spikes/forwarder.py`, lines 8-9: "A login writes no stream timeout any more, so the two are the
  same client today." becomes "A login writes no stream timeout, so the two are the same client."
- `spikes/forwarder.py`, lines 363-365, the docstring of `refused`: it describes held streams and
  "the end of the hold". Fix: "Whether the gateway answered the request with an error: an error
  status, or an error event that ended a stream."
- `scripts/pipeline/deploy_hold.py`, lines 4-6: "a deployment that touches a pool refreshes its
  instances ... would cost it its warm instances" contradicts system design section 4.3 and
  `scripts/pipeline/README.md` (a deployment replaces no instance). Fix: "There is one environment,
  and a deployment during a class or a measurement would change what serves it: a gateway deployment
  drains for up to 30 minutes, and a pool's next instances start on the new release (sections 4.3
  and 8.5)."
- `scripts/pipeline/promote_image.py`, line 25: "so that the next deployment takes the image and
  refreshes the pool" becomes "so that the next deployment writes the image into the pool's launch
  template" (no instance refresh follows, `scripts/pipeline/README.md`).
- `setup/README.md`, lines 145-147: the root `package.json` has no `allowScripts`; the file meant is
  `tools/evaluate/image/package.json`. Fix: name that file, delete "today", and rewrap.
- `ty.toml`, line 47: "(app.py, which arrives with the CDK app)" becomes "(app.py)".

### Entries: rewrap only

Rewrap each docstring, comment or Markdown paragraph that holds one of these lines, each longer
than its neighbours (a sentence added without reflowing); a one-line docstring that is too long
becomes a short first line and a paragraph:

- `tools/evaluate/booking.py` 29; `tools/evaluate/live.py` 34; `tools/evaluate/cli.py` 19, 66, 69;
  `tools/evaluate/report.py` 22, 28, 49, 67, 82; `tools/evaluate/controller.py` 17, 24, 1157, 1170,
  1594; `tools/evaluate/driver.py` 39, 761; `tools/evaluate/phases.py` 108;
  `tools/evaluate/publisher.py` 7, 38; `tools/evaluate/capacity.py` 50; `tools/evaluate/quality.py`
  66; `tools/evaluate/replay.py` 14; `tools/evaluate/contracts.py` 33;
  `tools/evaluate/course/analysis/__init__.py` 17; `tools/evaluate/tests/test_contracts.py` 847.
- `spikes/loadgen.py` 67; `spikes/s3_harness_task.py` 118, 130; `spikes/s3_second_session.py` 13, 33;
  `spikes/s8_stickiness.py` 63, 116.
- `scripts/pipeline/deploy_hold.py` 20, 25; `scripts/pipeline/promote_image.py` 243;
  `scripts/pipeline/README.md` 66; `setup/README.md` 35-36.

## Deliverables

- [ ] The comments and docstrings of `tools/evaluate/` (its suite file and its tests included) read as the entries of the Context say.
- [ ] The comments and docstrings of `spikes/` read as the entries of the Context say.
- [ ] The comments and text of `scripts/pipeline/deploy_hold.py`, `scripts/pipeline/promote_image.py`, `scripts/pipeline/README.md`, `setup/README.md` and `ty.toml` read as the entries of the Context say.
- [ ] No code changes: once docstrings are removed, every changed Python file has the syntax tree it had on main, and no other file changes but in its comments or prose.

## Acceptance criteria

- [ ] `scripts/check.sh fast` exits 0 on the branch.
- [ ] `uv run --locked pytest tools/evaluate/tests tests/unit/spikes tests/unit/test_deploy_hold.py tests/unit/test_promote_image.py -q` passes with the same tests as on main.
- [ ] `git grep -qE "issue E[0-9]+-[0-9]+" -- spikes` exits 1: no issue id is left in the spikes.

## References

- `docs/design/system-design.md`, sections 4.3, 4.5, 5.3 and 5.6
- `docs/design/agent-session-evaluation.md`
