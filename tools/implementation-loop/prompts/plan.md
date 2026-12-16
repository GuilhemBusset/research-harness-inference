Plan this issue. {{branch_note}}

For **every** ledger item ({{ledger_ids}}) return one entry:
- `reading`: how you read it.
- `proof`, one of:
  - `test`: a durable test you will commit (pytest through uv; for infrastructure, assertions on
    the synthesized template);
  - `command`: a one-shot command whose recorded output proves it (for example a
    `cdk synth --lookups=false` that exits 0 with no AWS credentials);
  - `review`: the examiner judges it from the result (prose, documentation, fit with the system
    design, facts);
  - `owner`: only when it needs a capability this host lacks ({{lacks}}). Give that `capability`
    exactly, and the `agent_part`: what agents still build and prove (or `none`, with why). An
    item only a deployed environment, a real account or GPU capacity can show is such an item:
    its `agent_part` is the template and the assertions that can be proven here.
    An item about the deployed system should name the smoke test that decides it: a test under
    `tests/smoke/`, which the pipeline's verification runs against the deployed endpoint after
    each merge. An item that needs `aws:deployed-environment` is planned as `owner` with that
    capability like any other, whether or not it names such a test, and its `agent_part` is the
    smoke test it names and what can be proven here. It stays the owner's after the merge;
  - `deferred`: only when it needs another **open** issue's deliverable. Give `depends_on` and
    `depends_quote`, words from that issue's title or body that show it delivers what you need.
- Any file is yours to change, except a protected path (listed in the rules for every role): it
  is yours only when the issue names it, or names a protected directory above it. Otherwise plan
  around it, or ask for it during the build with a `protected_change` request, which the examiner
  decides.
- `decisions`: the choices that matter, each with its rationale. They are published in the PR.

Keep it proportional: the smallest correct plan that delivers every item as written.

{{feedback}}
