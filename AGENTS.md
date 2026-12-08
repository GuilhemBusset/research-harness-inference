# Repository conventions

Working conventions for every coding agent and every person in this repository; `CLAUDE.md`
imports this file. Keep it to what holds for every issue: what one subsystem needs belongs in the
design or in the issue.

This repository holds the AWS infrastructure of an inference endpoint: Python CDK, uv and ty,
deployed only by AWS CodePipeline. It is public. The decisions are in
[`docs/design/`](docs/design/README.md) (the system; the repository layout is section 8.1) and
[`docs/adr/0001-software-factory.md`](docs/adr/0001-software-factory.md) (the factory that builds
it).

No agent launches the implement loop on its own initiative, and no agent changes the repository's
settings, its ruleset or its tokens on GitHub.

## Toolchain

- Run everything through uv with the lock: `uv run --locked <tool>`. Never install with `pip`, and
  never rely on a global tool, an existing cache or an agent's own configuration.
- Pin every direct dependency to an exact version (`==`) with `uv add`, and commit the new
  `uv.lock` in the same change. Record what a new tool installs, and where, in `setup/README.md`.
- A pin bump changes every place that holds the pin: Ruff's is also `required-version` in
  `ruff.toml`, pytest's is also in `scripts/check.sh` and the implement loop. ty is beta: its bump
  is its own pull request.
- The CDK CLI is pinned in `package.json` and run from `node_modules`, on Node 22 or 24. Never use
  a global `cdk`.
- Everything here only needs to work on Linux.

## Validating a change

`scripts/check.sh` is the one gate script: a laptop, the implement loop's verifier and CI run the
same code.

```sh
scripts/check.sh fast      # hygiene, shell and JSON syntax, the lock, ruff, ty
scripts/check.sh all       # fast, every test, the engine tests, the skill pairs, the backlog lint, the ship test, cdk synth
scripts/check.sh <step>    # one step: hygiene, lint, types, tests, engine-tests, backlog-lint, synth, ...
```

While iterating, run the narrowest check: `uv run --locked pytest <path>`,
`uv run --locked ruff check <paths>`, `uv run --locked ty check <paths>`. The tests under
`tests/container/` start a container, which the agents' host cannot: they are in neither `fast`
nor `all`, and CI runs them (`scripts/check.sh container-tests`).

Fix findings in the code. A Ruff exception is `# noqa: <rule> - <reason>` on its line. A ty
exception is `# ty: ignore[<rule>]` with its reason, only for code that steps outside its
annotations on purpose (a test double) or that ty misreads. Type errors and warnings fail CI.

## Public-repository hygiene

Everything written here is public: files, commit messages, issue and pull request text, evidence
comments. Nothing may identify the AWS account. Never write:

- an AWS account ID, or an ARN that carries one;
- a credential of any kind: an access key, a token, a password, a private key, a student's API key;
- a host name or identifier of a deployed resource (API Gateway, CloudFront, load balancer and
  function URL hosts, hosted zone IDs, `vpc-…`, `subnet-…`, `i-…` and similar IDs);
- the real domain, a real e-mail address or phone number, the login app's client ID, the class
  roster, the class schedule, the budget;
- an absolute path into someone's home directory, or the user name of the machine that recorded
  something;
- text that AWS produced (an error message, a resource name): what the system publishes, to
  GitHub or to students, comes from fixed vocabularies (system design, sections 5.3 and 8.4);
- a link to the AWS console, or a build badge;
- `cdk.context.json`, anything under `cdk.out/`, `.env` files, key files, state files.

Write instead `123456789012` or `111122223333` for an account, `example.com` for a domain and its
addresses, and paths relative to the repository.

Real configuration comes from the deployment environment, never from the repository: stacks are
environment-agnostic, the account and region come from the deploying credentials, values such as
the domain are read from SSM at deploy time, and `config.example.toml` holds placeholders only.
There are no context lookups: `cdk synth --lookups=false` must work with no credentials (system
design, section 10).

`tools/hygiene/scan.py` enforces what a pattern can express, in the git hooks, the implement
loop's verifier and CI. A value that is public on purpose and still matches a rule is allowed on
its line with `hygiene: allow <rule> (<reason>)`, never in `tools/hygiene/hygiene.toml`. No
public pattern can name the real domain or a revealing resource name: keeping them out is up to
whoever writes.

If a real identifier or credential ever reaches a commit, deleting it in a later commit is not a
fix: it stays in the history. Stop, say so, and leave the decision to the owner.

## AWS

- Agents hold no AWS credentials and never look for any. Never run `aws`, `cdk deploy`,
  `cdk bootstrap`, `cdk destroy`, or anything else that needs an account.
- What agents can prove: `cdk synth --lookups=false` with no credentials, assertions over the
  synthesized templates, the invariants in `tests/policy/`, cdk-nag, unit and contract tests.
- Deployment happens only through CodePipeline, after a merge to `main`. Its result comes back as
  commit statuses on the merge commit (`deploy/<stage>`, `verify/<stage>`), readable with `gh`:
  "merged" is not "works in AWS".
- What only a real account can show (a quota, a deployed environment, GPU capacity) is never
  claimed as done: name it as the owner's obligation, with the capability it needs and the exact
  command or observation that would discharge it.

## Where tests live

A tool's tests live with the tool, in `tools/<tool>/tests/`. Product tests live under `tests/`:

| Folder | What goes there |
| --- | --- |
| `tests/unit/<package>/` | Pure code, one folder per package (`common`, `gateway`, `scaler`, `issuer`, `client`, ...) |
| `tests/synth/` | Assertions over the synthesized templates |
| `tests/policy/` | The security invariants (system design, "The trust boundary", section 8.4); protected |
| `tests/contract/` | The engine contract (system design, section 4.1), run against each engine adapter, the mock first |
| `tests/replay/`, `tests/captures/` | Replayed harness traffic, and its scrubbed captures: example host, no key, no address, no student |
| `tests/smoke/` | The pipeline's verification; locally it runs against an in-process stack |
| `tests/container/` | Tests that must start a container; an acceptance item that rests on one ends with `(needs host:container-runtime)` ([`tests/container/README.md`](tests/container/README.md)) |

A test guards behaviour someone relies on, not wording or presentation: assert the properties the
issue names, never a whole template as a snapshot. A test never needs AWS credentials or the
network.

## Branching and merging

In the implement loop the engine owns git and GitHub: builders and examiners never commit, push
or open pull requests. Everyone else:

- `main` is protected: every change lands through a pull request; no direct commit or push, no
  force-push. A merge to `main` is a deployment to a real AWS account.
- Branches are named `<type>/<short-description>` (`feat/gateway-auth`, `docs/runbook`); the
  loop names its own (`loop/issue-<n>`).
- The `ship` skill brings a branch up to date with `main`, pushes it and opens or updates its pull
  request: `/ship` in Claude Code, `$ship` in Codex, `scripts/ship.sh` plus `gh pr create` from a
  terminal. The ruleset requires a green `required` (CI's last job) on every change to `main`.
- If a hook fires, a check fails or a push is rejected, fix the cause. Do **not** bypass with
  `--no-verify` or `--force`, and do not weaken a check to make it pass.

## The backlog

The backlog is this repository's GitHub issues: one tracking issue per epic, its work as
sub-issues linked by their dependencies. The issue on GitHub is the source of truth. New work is
drafted first under [`backlog/drafts/`](backlog/README.md) with the `backlog` skill (`/backlog`
in Claude Code, `$backlog` in Codex). Every acceptance item is checkable by a command or a test,
or names the capability it needs (`(needs aws:deployed-environment)`).

## The implement loop

The `implement` skill (`/implement <n>` in Claude Code, `$implement <n>` in Codex,
`scripts/implement.sh supervise` from a terminal) runs the vendored engine in
`tools/implementation-loop/` on an epic or an issue: see
[`docs/factory/operating.md`](docs/factory/operating.md). While a run is active, nobody edits its
worktrees, branches or issues, commits or merges for it, ticks its checkboxes, or relays
questions to it.

A builder changes a protected path only when the issue names it, or the examiner approves a typed
`protected_change` request (ADR 0001, decision 10). The binding lists are `PROTECTED_*` and
`SAFETY_SURFACE_*` in `tools/implementation-loop/implement_loop/config.py`. Protected: the engine,
the hygiene scanner and its allow-list, `.github/`, `.githooks/`, the agents' configuration
(`.claude/`, `.agents/`, `.codex/`), the gate scripts (`scripts/check.sh`,
`scripts/check-loop-guard.sh`, `scripts/implement.sh`, `scripts/ship.sh`), the ruleset
(`setup/pr-only-main.json`), `tests/policy/`, the pipeline stack (`src/rhi/pipeline/`) and the
bootstrap policies (`setup/bootstrap/`). A fault-repair run never changes the safety surface,
whatever any agent approves; a fault whose fix needs it stays filed for the owner.
