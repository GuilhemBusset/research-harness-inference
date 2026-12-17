+++
id = "E16-01"
title = "Set up this Linux host for unattended provider trials and check it offline"
labels = ["size:M", "kind:test"]
epic = "E16"
+++

## Context

The owner runs the tests from the existing Ubuntu host under WSL2 with systemd
and uv. It has no local Docker or GPU requirement. Keep operator state on
the Linux filesystem. Windows sleep or WSL shutdown can stop every local process.
Keep the controller separate from the disposable GPU and its independent cleanup.

Use `uv run --locked python -m tools.provider_trials` from the repository root.
This first change provides only the offline doctor and the shared configuration
and result interface. Later commands must fail closed until implemented. Do not
install either provider CLI globally or require a general administrator login.
Use one dedicated operator identity and a clean, pinned checkout inaccessible
for modification by agents. Keep private profiles, live state and credentials
under that identity outside the checkout and all Windows mounts. A file mode
alone cannot isolate two processes running as the same user. Document the
trusted Windows account boundary and never grant an agent access to the
operator process. No secret in shell arguments, history, reports or CI.

## Deliverables

- [ ] `docs/runbooks/provider-trials.md` walks the owner from a clean WSL2 shell through locked setup, a placeholder profile, the exact offline doctor command and safe recovery without deleting live state, covering clock, permissions, storage, network prerequisites, terminal loss, Windows sleep and reboot.
- [ ] `setup/README.md` lists the locked host prerequisites, installation and removal paths, including how to isolate the operator process and its trusted checkout from agents.
- [ ] `tools/provider_trials/__main__.py` implements doctor and fixed lazy dispatch of probe upcloud and probe nebius to their respective modules with one operator-owned profile per provider, rejecting absent modules, arbitrary commands, URLs or credential arguments.
- [ ] `tools/provider_trials/config.py` and `tools/provider_trials/example.toml` define a placeholder-only profile for each provider with private scope, site, shape, release inputs, credential references, deadline and cost limits, rejecting incomplete or unsafe inputs for the selected operation.
- [ ] `tools/provider_trials/results.py` keeps private run evidence including scope, hardware, release, settings, costs, cleanup and evidence origin separate from versioned allow-listed summaries with provider, stage, relative times, counts and fixed outcomes including unsupported, denied, no capacity, unknown and cleanup pending.
- [ ] `tests/unit/test_runbooks.py` registers the common guide and `tools/provider_trials/tests/test_host.py` exercises both missing probe modules using fakes without network access.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_host.py` runs the doctor with temporary profiles and no network, proving it diagnoses unsafe permissions, shared or tracked paths, missing prerequisites and malformed bounds without reading provider secrets.
- [ ] `tools/provider_trials/tests/test_results.py` demonstrates that unknown fields, identifiers, times of day, provider messages, secrets and child output cannot escape through diagnostics or summaries.
- [ ] `tests/unit/test_runbooks.py` includes the new guide and `uv run --locked pytest tests/unit/test_runbooks.py tools/provider_trials/tests` passes offline.

## References

- [Microsoft on systemd and the WSL lifetime](https://devblogs.microsoft.com/commandline/systemd-support-is-now-available-in-wsl/)
- `docs/design/external-coursework-gpus.md`, sections 5–7
- `docs/runbooks/agent-session-evaluation.md` and `tools/evaluate/driver.py` for the existing operator boundary
- `AGENTS.md` and `setup/README.md`
