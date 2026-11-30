+++
id = "E9-04"
title = "Bring the README, AGENTS.md and the design documents up to the live system"
labels = ["size:S", "kind:docs"]
epic = "E9"
+++

## Context

This issue changes Markdown prose only, in the files below. The root README still describes the
repository before its first deployment, `AGENTS.md` keeps a pre-launch phrase, and two design
documents keep notes about transitions and builds that are done. Design documents carry no process
history: they state the system and its reasons, not how it was built.

Each entry gives a file, a line as of the commit the issue was written on (it may have moved), what
is wrong and the fix. A fix quoted in double quotes may be adjusted to fit the sentence; its meaning
may not. Nothing outside the entries changes, and no identifier of the deployment (account, region,
domain, host) is written.

### Entries

- `README.md`, "Status", lines 19-29: "Design, factory and backlog in place. Nothing is deployed."
  and "There is no CDK application yet. The first backlog epic adds it." are out of date: the app
  (`app.py`, `src/rhi/`) and the services exist and the pipeline deploys `main`. Fix: a status that
  says the endpoint is live, deployed only by the pipeline from `main`, with the instructor booking
  its sessions; keep the bullets on the accepted design (ADR 0002, and ADR 0003 which amends it),
  on the public repository with its pull-request-only `main` and its backlog of GitHub issues, and
  say the implement loop runs when the owner launches it (`docs/factory/operating.md`); delete the
  "no CDK application yet" bullet.
- `README.md`, "Layout", lines 35-50: the block lists only the factory's folders, and the sentence
  after it says the CDK application, the services and their tests "will follow". Fix: list every
  top-level folder of the repository with one line each, in the words of the "Repository layout"
  (system design, section 8.1): `app.py` and `src/rhi/`, `services/`, `admin/`, `client/`,
  `dashboards/`, `models/`, `spikes/`, `tests/`, `tools/`, `docs/` (design, ADRs, runbooks, factory,
  measurements, student guide), `backlog/`, `scripts/`, `setup/`, `.githooks/` and `.github/`; then
  replace the "will follow" sentence with a pointer to section 8.1.
- `README.md`, line 58: "and `cdk synth` once there is an app" becomes "and `cdk synth`".
- `AGENTS.md`, line 34: "The CDK CLI will be pinned in `package.json`" becomes "The CDK CLI is pinned
  in `package.json`" (it is: `package.json`, `package-lock.json`).
- `AGENTS.md`, lines 14-16: "The implement loop runs when the owner launches it, after the last
  steps of `docs/factory/green-light.md` (the factory's own token, the doctor)." keeps a
  pre-launch step. Fix: "The implement loop runs when the owner launches it." The next sentence
  stays.
- `docs/design/system-design.md`, section 14, the two paragraphs after the table, "The per-student
  token budget that phase 1's code holds ..." and "The scaling by load that the code of phases 1 and
  2 holds ...": both removals are done (`services/gateway/rhi_gateway/budget.py` holds no token
  budget; sessions replaced scaling by load, section 5.6). Delete both paragraphs.
- `docs/design/agent-session-evaluation.md`, lines 3, 20 and 28: "Proposed design.", "The proposed
  repository skill" and "The proposed shared skill" describe what now exists (`scripts/evaluate.sh`,
  `tools/evaluate/`, the `evaluate` skill). Fix: "Design.", "The repository skill", "The shared
  skill". The proposed starting floor of line 111 stays a proposal.
- `docs/design/agent-session-evaluation.md`, "Implementation and proof": the table is the build plan
  of four increments, all built. Delete the table and keep the paragraph after it, "The live proof
  requires an operator ...", under the same heading.
- `docs/design/README.md`, line 9: "Proposed operator-run experiment" becomes "Operator-run
  experiment".

## Deliverables

- [ ] `README.md` gives the live status and the whole layout, as the entries of the Context say.
- [ ] `AGENTS.md` says the CDK CLI is pinned and keeps no pre-launch step in its status, as the entries of the Context say.
- [ ] `docs/design/system-design.md`, `docs/design/agent-session-evaluation.md` and `docs/design/README.md` lose the transition notes, the build plan and the word proposed where the Context says.

## Acceptance criteria

- [ ] `scripts/check.sh fast` exits 0 on the branch.
- [ ] `uv run --locked pytest tests/unit/test_docs.py tests/unit/test_layout.py -q` passes.
- [ ] `grep -qE "Nothing is deployed|There is no CDK application yet|once there is an app" README.md` exits 1: the pre-launch status is gone.
- [ ] `grep -qE "^The (per-student token budget that phase 1|scaling by load that the code of phases)" docs/design/system-design.md` exits 1: the transition notes are gone.

## References

- `docs/design/system-design.md`, sections 5.6, 8.1 and 14
- `docs/adr/0003-sessions-only-and-usage-logged.md`
