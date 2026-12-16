# ADR 0001 — The software factory: the implement loop, vendored, sandboxed and taught about deployments

- **Status:** Proposed. The owner is going through the green light (`docs/factory/green-light.md`): the repository is public, its ruleset is active and the backlog is published as GitHub issues
- **Date:** 2026-11-11
- **Deciders:** Guilhem Busset (repo owner)
- **Context:** the implement loop of [`GuilhemBusset/coding-agent-cursus`](https://github.com/GuilhemBusset/coding-agent-cursus)
  at commit `a0dc6df` (engine 1.0.7) and its ADRs
  [0008](https://github.com/GuilhemBusset/coding-agent-cursus/blob/main/docs/adr/0008-implement-loop.md),
  [0011](https://github.com/GuilhemBusset/coding-agent-cursus/blob/main/docs/adr/0011-autonomous-implement-loop.md) and
  [0012](https://github.com/GuilhemBusset/coding-agent-cursus/blob/main/docs/adr/0012-builder-examiner-loop.md);
  the system design under `docs/design/`

## Context

This repository will hold the AWS infrastructure of an inference endpoint: Python CDK, uv, ty,
deployed by CodePipeline, and meant to become public. The owner wants it built and maintained by
a fully autonomous software factory: a backlog goes in, verified merged changes come out, and
nobody is in the loop during a run.

Four constraints shape the factory more than anything else:

- **A false "done" is expensive here.** A merged change is deployed to a real AWS account by the
  pipeline. Most of what matters (a GPU fleet that scales from zero, a model that loads, a student
  who can log in) cannot be observed on a pull request.
- **Agents never hold AWS credentials.** Real deployment happens only through CodePipeline after
  a merge, so the factory needs another way to learn how a deployment went.
- **The repository goes public.** Account IDs, ARNs and secrets must be stopped by a
  deterministic gate before anything leaves the machine, not by an agent's judgment after it.
- **The host has no Docker.** It is a WSL2 Linux machine with the Claude Code and Codex CLIs,
  `gh`, `uv` and bubblewrap; `sudo` needs a person.

Four proposals were researched in parallel by a cheaper model on 2026-11-11, each ending in a
concrete design, and a Claude Fable 5.2 instance judged them after checking the claims that
carried weight (listed at the end).

**A. Anthropic-native.** Anthropic ships parts, not a backlog-to-merge product: headless
`claude -p` with schema-validated output, deny rules, a sandbox for Bash, workflow scripts, and
several preview features (scheduled cloud tasks, agent teams, Managed Agents). The proposal's own
conclusion was that the trust boundary has to be a deterministic driver outside the agent that
owns git, GitHub and every gate, with a separate examiner session. That is the architecture of
candidate D, to be written again from nothing, with Claude on both sides. Anthropic's own
engineering posts report that Claude evaluators find real issues and then approve the work.

**B. GitHub-native, cross-vendor.** Issues as the backlog, agents as GitHub Actions jobs, the
examiner's verdict as a required check, GitHub auto-merge. GitHub Agentic Workflows reached
general availability in October 2026, but its merge output refuses default and protected
branches. Everything that makes it a factory (dispatcher, publisher, verdict writer, repair loop,
two GitHub Apps) would have to be built, it cannot be exercised without a remote, and it puts
vendor API keys in jobs on a public repository whose prompts carry issue text.

**C. Best-of-breed open source.** No project publishes unattended-to-merge results on
infrastructure code. The closest is a toy application run by Archon workflows, with a
human-authored perimeter and human-promoted releases. Archon is pre-1.0 (v0.14.0) and was assessed
from its README only; Fabro is small and its local executor is unconfirmed; OpenAI's Symphony is a
v0.0.3 preview for Codex and Linear. The useful part of this proposal is ideas: a perimeter the
builder cannot quietly change, invariants written as tests over the synthesized templates, and
Addy Osmani's rule that a loop gets only as much autonomy as can be cheaply verified.

**D. The incumbent.** The owner's implement loop: a deterministic Python engine (7,598 lines,
standard library only, 478 tests) that drives headless Claude Code and Codex. One vendor plans and
builds, the other examines, probes and certifies the exact commit, and the engine owns the issue
graph, git, GitHub, the verifier and the merges. A run never waits for a person: an issue ends
done, delivered with typed obligations, waiting, or explicitly failed. It merged 54 pull requests
in the cursus repository between 2026-10-04 and 2026-11-05. Its record is not clean: ten engine
faults were filed in those five weeks (all since closed, two of them on the last day it ran), the
redesign of ADR 0012 was needed after 19 parks and $433 of Claude spend for 23 merges, and no
pull request has gone through it since 2026-11-05. As it stands it also fails three of this
repository's requirements:

1. It removes only GitHub credentials from the agents' environment. AWS variables and `~/.aws`
   are untouched, and the verifier runs builder-written tests as the owner's user with the same
   gap.
2. Its only external verdict is the `required` check-run on a pull request's head. It looks at
   nothing that happens after a merge.
3. Its safety invariants are names an examiner may cite. Nothing in it detects an account ID or
   a secret by itself.

## Decision

1. **The spine is the implement loop, vendored.** `tools/implementation-loop/` is copied from the
   cursus repository at `a0dc6df` (engine 1.0.7), with its tests, prompts and scripts
   (`scripts/implement.sh`, `scripts/ship.sh`, `scripts/check-loop-guard.sh`), the `implement`
   and `ship` skills, the git hooks and the PR-only ruleset. `tools/implementation-loop/UPSTREAM.md`
   records the source repository, commit, engine version and licence (MIT, same owner); each local
   patch's reasons are in its pull request. The states, roles, gates, budgets and supervisor of ADR
   0012 apply here unchanged unless a point below says otherwise. It was chosen over the three
   others for one reason above all: it is the only candidate that already implements "never waits
   for a person" with recovery paths that were paid for in real failures, and each rival proposal,
   read closely, describes building it again.

2. **Roles: Fable builds, the other vendor examines.** `explore` stays on a cheap Claude model (until amendment 20);
   `plan` (until amendment 16) and `build` run on `claude-fable-5-2` (`loop.toml`, operator
   `claude`; since amendment 15, `build` runs on Claude Opus and escalates to Fable). Triage,
   examination, request decisions and arbitration stay with Codex on the owner's default Codex
   model. The one controlled study found (arXiv 2607.21656, 116 puzzle tasks, reviewer unable to
   run tests) is asymmetric: Claude reviewing Codex drafts raised the pass rate from 71.6% to
   89.7%, Codex reviewing Claude drafts lowered it from 91.4% to 82.8%, and Claude reviewing
   itself changed nothing. That supports putting the stronger solo model on the builder side. It
   does not argue for removing the second vendor here, because the harm it measured came from a
   reviewer that rewrites a draft it cannot test, and ADR 0012 already took that power away: the
   examiner cannot edit the builder's code, a finding blocks only when the engine reproduces it
   on the exact head and it quotes the issue or names a safety invariant, and the examiner's own
   probes are executed, not believed. A Fable examiner would need an engine change, would remove
   the only decorrelation available, and would rest on the evaluator behaviour Anthropic itself
   describes as lenient. The examiner's catch rate on infrastructure code was unmeasured; a
   seeded-defect pilot was a backlog item (see Consequences). The pilot ran once, on 2026-11-22,
   on defects seeded into one recorded commit; the owner decided on its result (#121). Its patches
   applied to that commit only, so the pilot was removed on 2026-11-23 (#642): a new pilot would
   need a new corpus, and the old one can be restored from the history.

3. **Every agent call and every check command runs in a bubblewrap sandbox with no AWS
   material.** A new module wraps the two places the engine starts processes that run
   agent-controlled code: the agent CLIs (`live.py`) and the verifier's commands and probes
   (`verify.py`). Inside the sandbox the home directory is an empty tmpfs with an allow-list bound
   back in: the toolchain read-only, the running vendor's own login directory, private package
   caches, the issue worktree and the call's private git directory read-write. `~/.aws`, the `gh`
   login, `~/.ssh` and the other vendor's login do not exist there. The environment loses every
   `AWS_*` variable and gets `AWS_EC2_METADATA_DISABLED=true`. The doctor runs a canary inside
   the sandbox and fails if the canary can see AWS or GitHub credentials, and the engine refuses
   to start an agent without the sandbox. This closes, for file reads, the limit the cursus README
   states ("agents run as your user"), and it also contains `git -C /elsewhere`, since the rest
   of the filesystem is read-only. No Docker and no second OS user are needed.

4. **Public-repository hygiene is a deterministic gate that runs before anything is pushed.**
   `tools/hygiene/` is a standard-library scanner for account IDs, ARNs carrying an account,
   access keys and common tokens, private keys, files that must never be tracked
   (`cdk.context.json`, `cdk.out/`, `.env`), endpoint hostnames that identify an account, e-mail
   addresses outside an allow-list and local home paths. Its allow-list holds documented
   placeholders only and is itself protected. It runs in the hook, in the engine and in CI. The
   full gate list for this repository, in the order a change meets it:

   | Gate | Where it runs | What it stops |
   | --- | --- | --- |
   | Hygiene scan of the staged change | `.githooks/pre-commit` | A person or an interactive agent committing a leak |
   | Hygiene scan of the exact head, as a standing check of the verifier | Engine, before examine and before any push | A loop branch carrying a leak ever reaching GitHub |
   | Issue commands and adopted probes; protected paths; skip accounting | Engine verifier, in the sandbox | A false "done" by the builder |
   | Examination, probes and certificate of the exact head | Examiner, in the sandbox | What tests do not express |
   | `ruff`, `ty`, unit tests, CDK assertion and policy tests, cdk-nag, `cdk synth` without credentials, engine tests, hygiene scan, skill-pair identity; aggregated as `required` | GitHub Actions, on every pull request, with no AWS credentials | A head that is not green on a clean machine |
   | PR-only `main`, `required` green on the merged head, no force-push, no deletion, no bypass | GitHub ruleset | Anything landing around the gates |
   | Deployment and post-deployment smoke result as commit statuses on the merge commit (until amendment 21) | CodePipeline, read by the engine (point 5) | "Merged" being mistaken for "works in AWS" |

   The scan is a verifier check, not a `pre-push` hook or a step of `ship.sh`, because a failing
   push is an engine fault in the loop, while a failing verification goes back to the builder
   with its output.

5. **The engine learns the deployment outcome from commit statuses (until amendment 21).** The pipeline (built from
   the backlog, in AWS) posts a commit status on each merge commit: `deploy/<stage>` and, once
   smoke tests exist, `verify/<stage>`. It holds a token that can only write statuses on this
   repository, kept in Secrets Manager, never on the factory's host. Its descriptions and any
   failure summary it posts as a commit comment are sanitized with the hygiene patterns before
   they leave AWS. The engine gains `deploy_status(sha, context)` and a `deploying` phase between
   `merged` and the evidence step: with contexts configured in `loop.toml`, a merge is accepted
   only when they report success; a failure takes the existing broken-`main` path (one
   fix-forward with the failure summary, then a revert pull request); no verdict within the
   timeout makes the issue `waiting`, which the supervisor resumes. The landing claim is held
   through the wait. The pipeline runs in superseded mode: a newer merge can overtake an
   execution that waits between stages, which then ends `Superseded`, and the reporter gives the
   overtaken merge commit the verdict of the execution that covers it, which deploys a later head
   of `main` that holds it. One deployment's verdict can therefore answer for several merges, and
   the discharge accepts a success on a later head of `main` that holds the merge commit. Superseded
   mode replaced queued mode, in which an execution stopped by hand to let a newer one through
   left its commit pending for good (system design, section 8.2). The contexts list is empty
   until the pipeline exists, and then nothing waits.

6. **Work only a real AWS account can prove is an obligation, never a pass.** `loop.toml [host]
   lacks` names what the host cannot provide: `aws:account`, `aws:deployed-environment`,
   `gpu:capacity`, `aws:console`. An item that needs one is classified `owner`; the agents' part
   is still built and proven, the issue ends `delivered`, and the obligation is listed with the
   exact command or observation that would discharge it. As the pipeline gains smoke tests, such
   items move from the owner to a status context of point 5 (until amendment 21). What stays with the owner for good is
   short: bootstrapping the account, authorizing the GitHub connection, quota requests, and
   decisions.

7. **The backlog is drafted as files and published as issues.** The engine reads GitHub issues
   and does not write them from a design. Until the green light no issue may exist, so the backlog
   lives in `backlog/drafts/`: one Markdown file per issue, in the engine's input contract
   (`## Deliverables` and `## Acceptance criteria` checkboxes, a size label, backticked paths as
   zones), with front matter for its epic and its `blocked_by` edges. `tools/backlog/` lints the
   drafts with the engine's own parser and publishes them: issues, sub-issue links, dependency
   links and labels, idempotently through a marker in each body, and only with an explicit
   `--apply`. A planner agent (Fable) turns the system design into the first drafts.
   After publication GitHub Issues are the source of truth, as in the cursus repository; later
   work enters through the same `backlog` skill, or as the engine's own follow-up issues. A draft
   whose acceptance has no machine-checkable part and no named obligation does not pass the lint.

8. **Spend has a dollar ceiling as well as a call ceiling.** Each Claude call carries
   `--max-budget-usd` from its role's setting, and the engine adds a per-issue dollar ceiling
   over the cost it already records, handled like the call ceiling. Fable is priced well above the
   models the recorded runs used, and a call count alone does not bound that. Codex reports
   tokens, not dollars, so its side stays bounded by calls.

9. **Security invariants become tests where they can.** `tests/policy/` will hold assertions
   over the synthesized templates (no public ingress to the fleet, a hard cap on fleet size, no
   wildcard IAM, scale-to-zero configured, admin surfaces not public). The first epic creates
   them from the system design; from then on they are protected paths and locked like any
   examined test. The safety invariants in `loop.toml` gain the names specific to this repository
   (an account identifier committed, a policy broader than the issue requires, a resource exposed
   without the issue asking, a pipeline or ruleset change that bypasses review), for what tests
   cannot express.

10. **Protected paths and safety surface.** A builder changes these only when the issue names
    them or the examiner approves a typed request: the engine, `tools/hygiene/`, `.github/`,
    `.githooks/`, the gate scripts, the ruleset, `tests/policy/`, and the pipeline definition once
    it exists. A fault-repair run may never change the safety surface: the verifier, the gate
    module, the live adapter, the sandbox module, `config.py`, `loop.toml`, the supervisor, the
    hygiene scanner and its allow-list, `scripts/check.sh`, `.github/`, `.githooks/` and the
    ruleset.

11. **Inert until the green light.** The scaffolding is files in the working tree. No commit, no
    push, no ruleset, no issue, no activated hook. The owner's GitHub repository already exists,
    private and empty, and is configured as `origin`, so a missing remote is not what keeps the
    factory off. Three explicit guards are: the engine's doctor fails, and `run` and `supervise`
    refuse to start, while `origin` has no `main`; the backlog publisher refuses `--apply` against
    a repository with no commits and does nothing at all without `--apply`; the workflows cannot
    run until something is pushed. `docs/factory/green-light.md` is the ordered checklist that
    turns it on: scan the tree, first commit, push to the private repository, ruleset, hooks, a
    token for the factory scoped to this repository, publish the backlog, doctor with a smoke
    call, first epic, and only then public visibility after a scan of the whole history.

## Consequences

- The factory is a second product in this repository: about 7,600 lines of engine that produced
  a fault roughly every few days while it was in use, now with local patches in its most
  sensitive files (`live.py`, `verify.py`, `engine.py`). `UPSTREAM.md` keeps the divergence
  visible, the patches are kept in separate modules where possible, and the engine's own tests run
  in `required`. Fixes worth sharing go back to the cursus copy by hand.
- A smooth small issue cost 9 to 21 agent calls and $2 to $6 of Claude in the recorded runs after
  ADR 0012. Fable will cost more per call. The first epic measures it from `agents.jsonl`, and
  the ceilings are set from that measurement, not from an estimate.
- Two paid vendors must both be logged in. A Codex outage makes issues wait; there is no
  single-vendor mode.
- Launching stays an act of the owner (one confirmation per supervision that the runs merge their
  own pull requests). Runs are bounded at 10 engine runs and 24 hours, on the owner's machine.
- What the sandbox does not protect, stated plainly:
  - Network egress is open. An agent can send out whatever it can read: the repository, the issue
    text, and the login of the vendor it is running as, which must be readable for the CLI to
    work.
  - It is a namespace sandbox on a shared kernel, not a virtual machine.
  - The engine and the supervisor run outside it, as the owner, with the `gh` token. They execute
    only their own code, git and `gh`, but git hooks from `.githooks/` run in that context, which
    is why hooks are protected paths. Until the factory has its own repository-scoped token, that
    token reaches every repository of the owner.
  - A merged change is deployed by a pipeline with broad rights in the account. The sandbox says
    nothing about that. The limits there are the policy tests, the protected pipeline path, and
    whatever the system design puts on the AWS side (a permission boundary on the deployment
    role, budgets, a fleet cap).
- Synthesis, assertions and cdk-nag prove a template, not behaviour. Until the pipeline reports
  smoke results, an issue about runtime behaviour ends `delivered`, not `done`, and a
  wrong-but-green change can reach `main`. It is visible in the pull request's Decisions section
  and revertible.
- Follow-ups this decision creates, to be filed in the factory epic: measure the examiner on
  seeded defects in CDK changes before trusting its certificates on IAM and networking (the
  seeded-defect pilot ran once, the owner decided (#121), and the pilot was removed; see
  decision 2); move AWS-only items from `owner` to status contexts as smoke tests appear (until
  amendment 21); redact
  published evidence with the hygiene patterns; revisit a scheduler that picks up ready issues
  without a launch.

## Alternatives considered

1. **Write a thin Claude-only driver (design A).** Rejected: it is the incumbent's architecture
   without its recovery paths or its record, and with a same-vendor examiner. Kept from it: the
   dollar cap per call, and the facts about what Claude Code's own guardrails do not guarantee.
2. **Run the factory on GitHub Actions (design B).** Rejected: nothing to reuse, untestable
   before a remote exists, and vendor keys next to issue text on a public repository. Kept from
   it: pull-request checks that hold no AWS credentials, and `CLAUDE.md` as a one-line import of
   `AGENTS.md`.
3. **Adopt Archon or Fabro as the engine (design C).** Rejected: pre-1.0 dependencies read only
   from their READMEs, with the same isolation gap and every workflow still to write. Kept from
   it: invariants as protected tests, and not dispatching work that has no checkable end.
4. **Fable on both sides.** Rejected for now (decision 2). It was to be reopened if the
   seeded-defect pilot showed the Codex examiner adds nothing on infrastructure code. The pilot
   ran once, the owner decided (#121), and the pilot was removed (decision 2).
5. **A second OS user, or a separate WSL distribution, as the boundary.** Not needed for the
   credential rule once the sandbox exists, and it requires `sudo`. It remains the stronger
   option if the owner wants the engine itself away from their own `gh` login.
6. **A hidden holdout the builder cannot read.** Rejected: the builder has to see a failing
   invariant to fix its change, and locking plus protected paths already stop it from weakening
   one.
7. **Consume the engine as a shared package or a subtree.** Rejected for now: the engine's safety
   surface and its supervisor assume it lives in the repository it governs, and local patches
   would conflict on every subtree pull. A shared package is the right end state if a third
   repository adopts the loop.
8. **Preview platforms as the spine** (Claude scheduled cloud tasks, Managed Agents, agent
   teams, GitHub's partner agents). Rejected: preview status, single-account identities, and, for
   Managed Agents on AWS, an IAM role for the agent.

## Amendments (2026-11-11)

Writing the system design raised points that belong to the factory, not to the AWS design. They
are recorded here as proposed and are part of what the owner approves.

1. **A merge to `main` is deployment rights in the AWS account.** The pipeline deploys every
   merge and updates its own definition first. Decision 10's protected paths and decision 9's
   policy tests are therefore the factory's share of the account's trust boundary, together with
   the bounded deployment role the system design specifies. The pipeline stack and the bootstrap
   policy join the protected paths from the first issue that creates them.
2. **The factory gets its own GitHub identity.** A GitHub App installed on this repository only,
   with contents, pull requests, issues and commit statuses, and without the workflows and
   administration permissions. GitHub itself then refuses a factory change to a workflow file or
   a ruleset, whatever an agent was told by an issue, a comment or a dependency. It also makes
   review possible: an author cannot approve their own pull request, so work pushed with the
   owner's token could never be reviewed by the owner. This replaces the repository-scoped token
   of the green-light checklist; the engine needs a small helper that mints the App's
   installation token for its `gh` calls, which is a factory issue.
3. **Whether the owner approves changes to the safety surface is the owner's decision.** The
   recommendation is yes: a `CODEOWNERS` entry for the protected paths, and nothing else, so
   ordinary backlog work stays fully autonomous and only a change to the gates, the workflows or
   the pipeline's own definition waits for a person. The engine already has the outcome for it:
   such an issue ends `delivered` with an owner obligation. Choosing no keeps the factory fully
   autonomous and makes the examiner and the policy tests the only checks on those paths.

4. **The deployment report is commit statuses only.** Decision 5 spoke of a failure summary
   posted as a commit comment and sanitized with the hygiene patterns. A deny-list cannot be
   trusted to sanitize text that comes from AWS. The reporter therefore writes commit
   statuses and nothing else, each assembled from allow-listed parts (system design, "The trust
   boundary"), and its credential can do nothing more.
5. **Checks that need a container run in CI only.** The factory's host has no container runtime.
   Tests that start a container live under `tests/container/`, outside the local gate, and run in
   a CI job that is part of `required`. `loop.toml [host] lacks` names `host:container-runtime`,
   so an issue can state the dependency; letting the engine discharge such an obligation from
   that job's result is a factory issue.

6. **The agents' configuration directories are protected paths and part of the safety
   surface.** `.claude/`, `.agents/` and `.codex/` hold skills, settings and hooks. A hook or a
   setting that a builder adds there would run later in the owner's own session, outside the
   sandbox and with the owner's credentials. Decision 10's lists gain these three prefixes.
7. **A leak in a branch's history ends the issue.** The verifier scans the tree before a round
   is committed, and the branch's own commits before every push. A finding in the history cannot
   be fixed by a later commit, so the branch is abandoned unpushed, the issue ends `failed` with
   the reason `history`, and a retry starts a new branch. The engine's commits carry the
   repository's git identity, which the doctor checks against the scanner's allow-list: it must
   be a no-reply address before the first run.
8. **The builder falls back to Claude Opus while Fable refuses calls.** When the account's usage
   limit for Fable is reached, or the API rate limits it, `plan` (until amendment 16) and
   `build` run on `claude-opus-5-5` (`loop.toml`, `claude_fallback_model`) and go back to Fable 30 minutes
   later. A refused call did no work and is charged to no budget. Decision 2's division of roles
   between the vendors is unchanged: the builder stays a Claude model and the examiner Codex.
9. **Less scrutiny until the system works end to end.** The examiner owes no probe per item, and
   no probe is ever committed: a probe only witnesses a finding, and the verifier runs it from
   the run's state. The builder's locked tests prove the items, one command at least per item.
   An item that ends with `(needs <capability>)` for a capability no CI job provides gets no
   verdict demand; it is the owner's obligation. The supervisor gives a repair run only to an
   engine exception, never to an issue that stalled (`ceiling`, `no_progress`).
10. **The engine no longer restricts the builder (2026-11-21).** Four controls over the builder
   go, because they caused most of the loop's false failures. The builder's tests no longer lock
   at the first examination: no reverted edit, no `test_change` request, no conflict in a locked
   test handed to the other vendor, no selection manifest. The plan has no zones: no `paths` or
   `command_change` request, and no failure for a file outside the plan. Nothing is re-run on
   `main` after a merge: neither the issue's checks nor those of earlier issues, so no fix-forward
   or revert follows from them. And a command that several criteria name runs once per
   verification. The builder may change any file, its tests and commands included; the examiner
   reviews every change to a test in the diff, and one that weakens what an item or an invariant
   needs proven is a finding (under the invariant about a weakened check when the test proves a
   gate or an invariant, otherwise quoting the item). What stays: the hygiene scan and the
   issue's commands on the exact head (until amendment 19, for a head the land step merges from
   `main` without a conflict), the protected paths of decision 10 with the
   `protected_change` request, the examiner's certificate, `required` on the merged head (CI runs
   every test on each pull request, and on each push to `main` until amendment 19, after which a
   push to `main` runs the history scan only), and the deployment verdict of
   point 5 with its fix-forward and revert (until amendment 21). In the gate table of point 4, the verifier's row now
   reads "Issue commands and adopted probes; protected paths; skip accounting". CI's loop guard
   (`scripts/check-loop-guard.sh`), which held what an earlier engine's acceptance-checks commits
   locked, was removed on 2026-12-10, once no open branch carried one; CI's row in that table no
   longer lists it.
11. **No supervision deadline, no fault issue for a stall, no re-run of CI (2026-11-21).** A
    supervision is bounded by its 10 engine runs and the per-issue ceilings, which keep it
    finite; it has no deadline of its own, and what sequences supervisions over time runs
    outside the engine (a caller may still give one with `--max-hours`). An issue that stalls
    (`ceiling`, `no_progress`, `history`, and `main_broken` until amendment 21) is no engine defect and gets no repair
    run, so it files no `loop:engine-bug` issue: it ends `failed`, its progress comment says why,
    and the run's `events.jsonl` keeps the cause and the detail. Only an engine exception is
    filed. A red `required` check is not run again: it goes back to the builder with the failed
    job's log, as any failed check does, so the factory's GitHub App needs no write access to
    Actions.
12. **An examiner bound (2026-11-21).** Issues spent their call ceilings while every round
    closed the findings it was given and each examination raised new edge cases. From an issue's
    fourth examination (the third since amendment 15) since its latest plan
    (`Caps.examiner_bound`; a replan, or an edit of the
    issue, starts the count again), only a finding that names a safety invariant blocks. A
    finding that names only an item becomes the follow-up issue the engine already files for
    non-blocking findings, and a commit whose items are all met is certified even when the
    examiner withholds its certificate; the pull request's "Decisions" section records it, with
    the examiner's summary. An `unmet` verdict on an item still withholds the certificate, and the
    examiner is told in each examination which one it is and what blocks in it.
13. **The steps that decide about a protected path run on the strongest Codex model
    (2026-11-21).** Amendment 3 is answered no: changes to the safety surface wait for no person,
    and the factory runs on its own. The examiner and the policy tests are then the only checks
    on those paths, so the calls that decide about one run on Codex `gpt-6.2-astra`
    (`gpt-6.3-astra` since amendment 15; `loop.toml`, `codex_escalated_model`): deciding
    requests among which is a `protected_change`, every arbitration, and examining a commit
    whose change against its base adds, changes or
    removes a protected path (decision 10's lists, the safety surface included). While astra
    refuses calls (a usage limit or quota, a rate limit, a model the account may not use, as
    Codex reports it), those calls run on `gpt-6.2-sol`, the default model (`codex_fallback_model`),
    and go back to astra 30 minutes later; a refused call did no work and is charged to no
    budget, as amendment 8 does for Claude. Every other Codex call stays on the default model,
    and `plan` (until amendment 16) and `build` stay on Fable, then Opus.
14. **A clean update from `main` keeps the certificate (2026-11-23).** When `main` moved since
    an issue's certificate, the land step merges it into the certified head, and that head used
    to be examined again. With three roots landing at once, that was 20 examinations, 17% of the
    period's Codex tokens and 62 minutes of examiner time, each shown a change of `main` already
    certified in its own issue. A merge the land step makes without a conflict now carries the
    certificate of the head it merged: the merged head is still verified again on its exact
    head (until amendment 19), and the `required` check of CI still runs on it before the merge,
    but it is not examined again. The engine journals each carry (`certificate_carried`: the issue, the
    certified head, the merged head, the commit of `main`), and the evidence comment names the
    head the examiner certified. Only a head that is exactly `main` merged into the certified
    head carries, which the engine reads from git (its two parents, and the tree git's own merge
    of them makes), so the merge `scripts/ship.sh` makes at the push carries too. A merged head
    whose verification fails goes back to the builder as a failed round and does not land, and
    it has lost its carry: should the builder change only its commands, the examiner sees it
    (until amendment 19). A carried certificate whose head fails a later verification is
    revoked: only a new examination that certifies lets the issue land, and nothing carries from
    the revoked head (until amendment 19). A
    merge with a conflict is the builder's work, and the head that resolves it is examined, as is
    a rebased head or any other change. Landing a head the owner lands is unchanged.
15. **The builder runs on Opus and escalates to Fable; the examiner bound is the third
    examination (2026-12-12).** Over the 68 issues merged from 2026-12-09 to 2026-12-12, Fable's
    usage limit sent about half the builds to Opus (amendment 8), which made the two comparable.
    Issues built on Opus needed as many examinations as those built on Fable (3.47 and 3.46 on
    average), and per round the examiner certified as often (34% each). An Opus build call took
    4.2 minutes against 12.8 and cost $1.27 against $3.32, and an issue reached land in 34
    minutes against 55 (medians). `build` therefore runs on `claude-opus-5-5` (`loop.toml`,
    `claude_model`), and on `claude-fable-5-2` (`claude_escalated_model`) when the issue's
    deliverables name a protected path, when its branch already changes one since its base, or
    once the issue has been examined as many times as the examiner bound since its latest plan:
    the cases where a stronger builder matters, and where Fable's usage limit is best spent.
    While Fable refuses calls, such a build runs on Opus, as amendment 8 says; a refused Opus
    build has no other model to go to, and the issue waits as an outage. `plan` stays on Fable
    (until amendment 16).
    The Codex calls of amendment 13 run on `gpt-6.3-astra`, and on `gpt-6.2-astra` while it
    refuses calls. Decision 2's division between the vendors is unchanged. The examiner bound of
    amendment 12 moves from the fourth examination to the third: replayed on the same 68 issues,
    it would have certified 14 of them one or more examinations earlier (21 examinations in all,
    about 13 minutes each). A finding that names a safety invariant still blocks in every
    examination, and an `unmet` verdict still withholds the certificate.
16. **The planner runs on Opus, with no fallback (2026-12-16).** Over the round of 2026-12-09
    to 2026-12-14, Fable refused 77 `plan` calls, which Opus then answered (amendment 8). Opus
    plans cost a median $0.51 and took 71 s; Fable plans cost $1.84 and took 165 s (48
    answered, $91.26 in all). Triage objected to 39 of 73 first plans made by Opus and to 27 of
    39 made by Fable, and issues needed 2.68 examinations on average after an Opus plan against
    3.15 after a Fable plan. That is not a controlled comparison, since Opus planned the later
    issues, but nothing measured shows a Fable plan doing better, and each one costs three times
    as much and spends Fable's usage limit, which the escalated builds of amendment 15 need.
    `plan` therefore runs on `claude-opus-5-5` (`loop.toml`, `claude_model`) with no
    `claude_fallback_model`: a refused plan has no other model to go to, and, as a refused
    ordinary build does, it is charged to no budget and the issue waits as an outage. `build`
    keeps the models of amendment 15, and decision 2's division between the vendors is
    unchanged.
17. **The ruleset on `main` requires no code owner's review (2026-12-16).** Amendment 3 is
    answered no for the ruleset too, as amendment 13 answered it for the loop: no person reviews
    a change to the protected paths before it merges. The ruleset (`setup/pr-only-main.json`)
    keeps `require_code_owner_review`, set to false, and zero required approving reviews;
    `.github/CODEOWNERS` and `tests/policy/test_codeowners.py`, which held it to the protected
    lists, are removed, and `tests/policy/test_ruleset.py` now also holds the ruleset to the
    default branch as its only target and to zero approvals. The protected paths are guarded by
    the examiner, on the escalated Codex model with its configured fallback whenever a change
    touches one (amendment 13), by the invariants of `tests/policy/`, and by CI's `required`
    check on a branch up to date with `main` (system design, section 8.4, controls 4 and 5).
    Over the round of 2026-12-09 to 2026-12-14 the review cost the loop time and guarded
    nothing that was measured: 32 merge refusals on 8 issues, every one "Waiting on code owner
    review"; all 19 of the round's GitHub waits and 13 returns to verification came from them;
    about 24 issue-hours from first refusal to merge (#1082 7.0 h, #1110 7.4 h, #1115 6.5 h
    overnight). 22 pull requests were approved and none was asked for a change. The file binds
    once the owner has applied it with `setup/apply-ruleset.sh`.
18. **A vendor login refresh during a call is not a crash (2026-12-16, #1279).** The host's
    Claude login is refreshed about every 8 hours, and a call in flight at that moment can end
    on "OAuth session expired and could not be refreshed". Nothing is wrong with the issue or
    the host: the next attempt reads the new login. On 2026-12-09 two Fable builds (#998,
    #1004) ended that way at 22:00 and 22:03, after 20 to 24 minutes and $12.31 between them;
    each was charged to the infrastructure budget as a crash and tried again after the
    30-second backoff, and both retries answered. With a median Fable build of 12.8 minutes, a
    refresh regularly falls inside a call. The live adapter therefore treats the first Claude
    attempt of a call that gave no usable answer, is neither a refusal (amendment 8) nor a stop
    at its per-call budget, and says its OAuth session expired (in its JSON result or on its
    stderr, whatever its exit status) as it treats a refused model with a fallback: charged to
    neither the call ceiling nor the infrastructure budget, and made again at once, with no
    backoff and not counted among the call's retries. What it cost still goes to the dollar
    ceiling (decision 8), and the re-attempt is still refused when a ceiling is spent. The
    allowance is one per call, so a login that is really broken still fails each call as
    before and the issue's budgets still stop it; the supervisor's reachability probe stays one
    attempt. `agents.jsonl` marks such an attempt `session_expired`.
19. **The land step's clean merge of `main` keeps the certificate with no new verification
    (2026-12-16, #1280; amends amendments 10 and 14).** Amendment 14 let a head that the land
    step merges from `main` without a conflict carry the certificate of the head it merged, but
    sent it back to the verifier first, which ran every check of the issue again on it. From
    2026-12-09 to 2026-12-14, land went back to verify 113 times, a median of 54 s each and 3.3
    hours in all, and the one that failed was a run an operator stopped (#1080). Since 2026-11-14
    there were 325 such verifications: 321 passed, and of the 4 that failed, three were runs an
    operator killed and one was a locked test that no longer exists. 62 of the 111 issues merged
    from 2026-12-09 to 2026-12-14 were updated in land at least once, 22 of them several times;
    #1129 waited through three verifications of 9.5 minutes each. Such a head now carries the
    certificate and the evidence of the head it merged in the land step itself, and goes on to
    the history scan and the push: it is neither verified nor examined again. What no longer
    runs on the merged tree is the verifier's run: the issue's commands, the standing checks on
    its tree, the re-run of open findings, and the comparison of its changed paths with the
    issue's grants. What still runs before it lands: `_carried`, which accepts only a head with
    two parents, the certified head first and a commit of `main` second, that commit an ancestor
    of `main`, and the very tree `git merge-tree` makes of the two, all three still required;
    the history scan before the push; and CI's `required` check on that exact head, which the
    strict ruleset requires before the merge and which runs every test on the pull request. The
    tree's two parts were each checked: the certified tree by the verifier, `main`'s part in its
    own issue, by its own pull request's CI and by the history scan of each push to `main`. A
    clean merge changes no path of the issue that its certified head did not, so the grants
    compare as they did. CI tests each pull request; a push to `main` runs the history scan only.
    The risk accepted: a command of the issue's own that `main` breaks and that CI does not run
    is not run again on the merged head. None of the 325 verifications failed that way. The
    revocation of a carried certificate goes with it, and so does the rule that a merged head
    which once failed its verification never carries: both guarded a merged head that the land
    step verified before it carried, which no longer exists. A head that carries a certificate is
    held like one the examiner certified: if a later verification fails (after a merge GitHub
    refused, or of the merge `scripts/ship.sh` makes when `main` moves again before the push),
    the failure goes back to the builder as a failed round, and a repair that changes only a
    command, with no new commit, keeps the certificate. A run that stops after the land step's
    merge carries it when it resumes, read from the head and the commit of `main` the land step
    journaled just before it merged them, and journals
    one `certificate_carried` event per head; a merge `scripts/ship.sh` pushed before a stop is
    verified first, like any head the land step did not make. The pull request
    and the evidence comment name the head the examiner examined, who certified it, and the head
    the verifier's evidence ran on, and say the head was verified again only when that evidence
    ran on it. A merge with a conflict still goes back to the builder, and the head that resolves
    it is examined, as is any other change; a head that `scripts/ship.sh` makes at the push is
    still verified before the merge.
20. **No run context and no explore role (2026-12-16, #1281).** A run whose root had no saved
    context sent four questions to four `explore` calls (Claude, `sonnet`) over a briefing of the
    plan and up to 6,000 characters of each work item's body, saved their notes as the run's
    context, and gave that context to every later prompt. From 2026-12-09 to 2026-12-14, 444
    explore calls cost $32.38 and held up the start of the runs for 46.5 minutes in all, a
    median of 23 s each. The context was a median of 16.7 k characters: 50% of every plan prompt,
    42% of every triage prompt, 35% of every build prompt and 20% of every examination prompt.
    It restated the issue, which every prompt already holds, and `AGENTS.md`, which both CLIs
    load from the worktree anyway, and no outcome of the period traces back to it. The explore
    role, its prompt and its schema go, and so do the run context, the prompts' `<context>`
    block and the 8 calls that the run's ceiling added for the explorers: the run's ceiling is
    now the issues' call ceilings times `run_ceiling_factor`. A run state saved with a context
    still loads; the context is not read. The doctor's smoke call (`implement doctor --smoke`),
    which the supervisor also makes to tell whether an outage is over, asked for the `explore`
    role. It is now a read-only call of its own, `smoke`, whose settings `environment.py`
    installs on the agents that make it: low effort, Claude's `sonnet` and Codex's default
    model, a $2 budget, the doctor's 900 s timeout or the timeout the supervisor's probe gives.
    It asks `Do not use any tool. Return {"ok": true}.` and is answered with the `smoke` schema
    (`{"ok": true}`). It stays one structured call to each CLI: Claude with `--json-schema`, the
    read-only tools and `--permission-mode dontAsk`; Codex with `codex exec --sandbox
    read-only`, an output schema and its MCP servers disabled. `smoke` is not a role of a run:
    it is in neither the adapter's default roles nor `loop.toml`.
21. **No deployment wait, no discharge from a verification, no fix-forward and no revert
    (2026-12-16, #1282; amends decisions 4, 5 and 6, the Consequences, and amendments 10 and
    11).** Three mechanisms of the engine had not fired in a month. The deployment wait of
    decision 5 held a merged issue in the phase `deploying`, with the landing claim kept through
    hold records, until the pipeline's commit statuses answered; `[deploy] contexts` of
    `loop.toml` has been empty since 2026-11-14, so nothing has waited since. The discharge of
    decision 6 ticked an owner item that needs `aws:deployed-environment` and names a test under
    `tests/smoke/` once a `verify/<stage>` status of `[deploy] discharge_contexts` succeeded with
    the verified description: it proved 2 items in all, on #141 and #672, both in November. A
    failed deployment, or a ledger item without evidence at the evidence step, got one
    fix-forward round, then a revert pull request certified by the examiner (or handed to the
    owner when it touched a workflow file); the fix-forward last fired on 2026-11-20, from the
    after-merge checks amendment 10 removed on 2026-11-21. In the 151 runs from 2026-12-09 to
    2026-12-14 there was no `deploying` phase, no wait of kind `deploy` or `owner_approval`, no
    `fix_forward` and no `reverted` event, and all 6 obligations discharged in that period (#988,
    #990, #991, #1043, #1044, #1176) came from CI check runs (amendment 5, `[host] ci_jobs`),
    which stay exactly as they are. The three go: about 760 lines of `engine.py` (the wait about
    190, the discharge about 390, the revert about 180), the `[deploy]` table of `loop.toml` with
    `Deploy` and `load_deploy` in `config.py`, and about 1,640 lines of tests. The engine reads no
    commit status: an issue is merged once CI's `required` check is green on its exact head, and
    goes on to its evidence step at once. The phase `deploying`, the waits `deploy` and
    `owner_approval`, the hold records and the failure cause `main_broken` are gone; the last row
    of decision 4's gate table is the pipeline's and the owner's alone. An item that needs
    `aws:deployed-environment` ends as the owner's obligation on a `delivered` issue, as any item
    no CI job proves; the pipeline still posts `deploy/<stage>` and `verify/<stage>` on each merge
    commit, and the owner reads them with `gh`. What replaces the fix-forward: an item lacks
    evidence at the evidence step when a head the examiner did not review was merged, whose
    changes cleared the verdicts. The issue is delivered again in a new round, on a new branch
    from `main`, with feedback that names the items, as the fix-forward did, but with no cap of
    its own that leads to a revert: the issue's call and dollar ceilings bound these rounds, as
    they bound every round. `main` keeps the merged change, on which CI's `required` check was
    green before the merge, and a failure while the issue is delivered again leaves it there.
    State that engine 1.2.26 saved still loads: the keys `deploy`, `fix_forwards`, `reverts` and
    `restarts` are dropped, and an issue in `deploying`, or waiting to resume it, is read as
    `merged`, with no wait.
22. **No reading of state from before 2026-11-21, and no revival on a new engine version
    (2026-12-16, #1283; amends amendments 9, 10, 11 and 12).** The engine still read what earlier
    engines left in a run's state: the phases of the ADR 0008 and ADR 0011 engines and their
    parked issues and designs (`_migrate`, `migrated` events); the probes an engine committed
    before amendment 9, with the commands of author `examiner` that ran them (`_drop_probes`,
    `probes_dropped` events); the request kinds `paths`, `command_change` and `test_change` that
    amendment 10 retired on 2026-11-21, and the command a `command_change` carried; and, for an
    issue planned before amendment 12's examiner bound, a count of its examinations rebuilt from
    the journal. It also revived a failed issue once, with fresh ceilings, when a new engine
    version ran it. In the 151 runs from 2026-12-09 to 2026-12-14 there was no `migrated`,
    `probes_dropped` or `revived` event: `migrated` never fired, `probes_dropped` last fired on
    2026-11-19, `revived` fired 15 times, all on or before 2026-11-19, and a retired request kind
    was last decided on 2026-11-21. All run state from before that round was archived off the
    host, and the one root left there was written on 2026-12-13 by engine 1.2.22, so no state on
    the host needs any of these readings. They go, with the revival: about 150 lines of
    `engine.py`, the legacy reading of `model.py`, `IssueState.probes`, `Request.command`, and
    the `unlocks` and `locks` of `commit_all`. A failed issue now stays `failed` whatever engine
    version runs next: `retry` gives it fresh ceilings (calls, dollars and its infrastructure
    budget), and an edit of the issue replans it with budgets reset, as before. An issue that
    waits on an engine fault still resumes on a new engine version (`_maybe_resume`), and the
    supervisor counts every failed issue as settled, whatever version it failed on; a root with
    a dependent waiting on that failure can still spend the supervision bound. State that engine
    1.2.27 saved still loads: the key `probes` is dropped, as is every key the engine does not
    know, and an `examinations` count saved as null reads as 0. A state that holds a phase of the
    ADR 0008 or ADR 0011 engines no longer loads, and a saved command of author `examiner` would
    run as a check; none is left, and no engine since amendment 9 writes one. The examiner's
    probes still witness findings (amendment 9) and are never committed.

## Verified and taken on trust

Checked directly on 2026-11-11 by the deciding instance:

- In the cursus engine at `a0dc6df`: version 1.0.7; 7,598 lines and 478 test functions;
  `live.py` and `verify.py` remove only GitHub variables and `SSH_AUTH_SOCK`; check commands run
  through `bash -c` as the invoking user; the examiner is always the other vendor; `claude_model`
  in `loop.toml` becomes `--model`; the only external verdict read is the `required` check-run of
  a commit; a `ship.sh` failure without a conflict is raised as an engine error.
- On GitHub: ten `loop:engine-bug` issues from 2026-10-11 to 2026-11-05, all closed; no
  loop-authored pull request merged after 2026-11-05; the `pr-only-main` ruleset is active on
  the cursus repository, which a personal account owns, so the landing mechanics do not need an
  organization.
- On the host: `claude` 2.1.322 has `--max-budget-usd`, `--effort`, `--json-schema`, `--settings`
  and `--setting-sources`; `codex exec` 0.167.0 has `--output-schema`, `-s` and no `--full-auto`;
  bubblewrap works without privileges; a headless Claude call with `--model claude-fable-5-2`
  answers from inside a bubblewrap sandbox that hides `~/.aws`, the `gh` login and `~/.ssh`; a
  headless Codex call in its read-only mode runs in the same sandbox and sees an empty `~/.aws`;
  the hidden directories cannot be unmounted from inside, including from a nested user namespace.
  The sandbox tested was the simpler masking form, not the allow-list of decision 3, which the
  scaffolding must prove with the doctor's canary.
- The abstract of arXiv 2607.21656 and its four pass-rate pairs; the release state of Archon
  (v0.14.0), Fabro and Symphony (v0.0.3).

Taken on trust from the research reports: list prices and billing rules of both vendors; the
status of Anthropic's and GitHub's preview features; that GitHub Agentic Workflows cannot merge
into a default branch; the count of 54 loop-authored pull requests and the per-issue cost and call
figures read from the cursus run records; the full inventory of cursus-specific couplings in the engine (spot-checked in `config.py` and the
issue parser only); and the characterization of the open-source frameworks, none of which was
installed or run.
