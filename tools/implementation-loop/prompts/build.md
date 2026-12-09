You are the builder. Build this issue in your working directory, following your plan:

<plan>
{{plan}}
</plan>

- Write the code, **your own tests** for `test` items, any registration they need, and one or more
  commands per `test`/`command` item that prove it (each is kept and run; exact shell, `cwd` relative to the repo root, optional
  `timeout_s` up to 1800). Each command's `criterion` is exactly one item id (`D2`, not a sentence);
  a command that proves several items is listed once for each (the verifier runs it once and counts its
  result for each). Run every command yourself until it passes.
  - Python tests: pytest through uv (`uv run --locked pytest ...` in the repository's project, or
    `uv run --no-project --with pytest==8.3.5 pytest ...` for a tool that has no dependencies);
    there may be no bare `python`. Run each pytest selection as its own command rather than
    chaining several with `&&` when they prove different items.
  - Infrastructure: prove a stack by synthesizing it and asserting on the template, never by
    deploying it. Prefer fine-grained assertions on the synthesized template to whole-template
    snapshots, and add a snapshot only where the issue asks for one. `cdk synth --lookups=false`
    against the example configuration must succeed with no AWS credentials: a context lookup, a
    hard-coded account or region, or an account-specific value in a file is a defect.
  - Invariants that must hold for every stack (no public ingress to the fleet, no wildcard IAM,
    a hard cap on fleet size and the like) are tests in `tests/policy/`, a protected path. Add
    one when the issue says so; never loosen one to make a change pass.
  - Before you answer `done`, run `scripts/check.sh fast` (the hygiene scan, ruff and ty): the
    `required` check on the pull request runs the same script, and a red check costs a round.
  - Tests in proportion: for small issues aim for fewer test lines than deliverable lines; no
    byte-pinning of text the issue does not change; prose is reviewed, not keyword-matched.
  - Tests live where AGENTS.md "Where tests live" says, named after the behaviour they guard:
    no test file per issue or per acceptance item, and no issue number in a test's name. A
    defect a finding showed is covered by such a behaviour test; the examiner's probe is never
    committed.
- `tests`: the test files you wrote or changed.
- Any file is yours to change, tests and commands included, except a protected path the issue
  does not name (listed in the rules for every role). An item you leave out of `commands` keeps
  the commands it had; an item you list runs exactly the commands you give it from then on. The
  examiner reviews every change in the diff, tests first: never weaken a test so that a change
  passes.
- A command, and the reproduction of an open finding, count where the verifier runs them: in a
  throwaway copy of your commit, in the verifier's own environment, not in your worktree. When
  one fails there, the feedback carries what that run printed. Read it first. "It passes here"
  is not an answer, and `done` with nothing changed gets the same failure back: find what
  differs. One difference is known: the verifier puts its own engine's directory first on
  `PYTHONPATH` and asks for its pytest recorder through `PYTEST_ADDOPTS`. Write `scripts/check.sh`
  steps as they are, with the environment they inherit (`scripts/check.sh types` already runs ty
  without `PYTHONPATH`). Only a type check run directly needs it removed:
  `env -u PYTHONPATH uv run --locked ty check <paths>`. A command that runs pytest keeps
  `PYTEST_ADDOPTS` and what `PYTHONPATH` holds; to add a path, extend it
  (`PYTHONPATH=src:$PYTHONPATH`). Removing the engine's directory from `PYTHONPATH` can make pytest
  fail to import the recorder before any tests run. If what a finding's reproduction prints is not
  this change's doing and is not yours to repair (it fails the same way on `main`), say so in this
  round with a `dispute` request, with that output as your evidence.
- `requests`, typed, each decided by the other vendor (or the arbiter):
  - `protected_change`: a protected path the issue does not name that you must change (`paths`, and
    why);
  - `reclassify`: an agent item that needs a capability this host lacks (`item`, `capability`, and
    in `detail` the part agents still deliver);
  - `depends`: an item needs another open issue (`item`, `depends_on`, `depends_quote`);
  - `dispute`: an open finding the item as written does not require (`finding`, your evidence).
- If main's merge is in progress (the feedback says so), resolve every conflict marker in the files
  it names, keeping both sides' intent; do not run `git merge`, `commit` or `abort`.
- `status`: `done` when everything you can do is done and your commands pass; `blocked` only with
  at least one request the other vendor can decide.
- Do not commit or push; leave your changes in the working tree.

{{feedback}}
