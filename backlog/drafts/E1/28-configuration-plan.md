+++
id = "E1-28"
title = "The configuration step shows what it would change in SSM, and refuses a write that breaks the configuration or changes a value unasked"
labels = ["size:M", "kind:factory"]
epic = 3
+++

## Context

`setup/owner-setup.sh --step configuration` runs `python -m rhi.owner_config check`, then `write`,
which calls `rhi.config.write_ssm`. That writes every key of the parsed file under `/rhi/config/`,
with overwrite, and deletes none. A key the file leaves out is not skipped:
`allowed_instance_types` and `default_pool` are derived from the file's pools (`config.OPTIONAL`),
and every other key takes its default. The owner confirms the write without seeing what it changes.

That is how an owner's run went wrong. The owner's file was older than SSM: values had since been
written to SSM directly and never copied back. The owner ran the step to add one new key. The
write reverted three keys to what the old file derived or defaulted: the allowed instance types
lost the GPU types, the default pool became the mock, and cost anomaly detection was switched off.
It left alone a pool that SSM held and the file did not. SSM's configuration then no longer
loaded, because that pool's instance type was no longer allowed: the pipeline failed at its
configuration fetch, and the admin CLI refused every command. It was restored by hand from SSM's
parameter history.

What the module does afterwards, in `src/rhi/owner_config.py`:

- **plan** `<file>`, a new action. It loads the file as check does, then reads every parameter
  under `config.SSM_PREFIX` with the caller's credentials, and computes the parameters and texts
  that `config.write_ssm` would write (a shared helper, so the two never differ). It prints one
  line per parameter: `added <name>`, `changed <name>: <old> -> <new>`, `unchanged <name>`, or
  `kept <name>` for a parameter under the prefix that the write would not touch, such as a pool
  that only SSM holds. A key of `config.PRIVATE_KEYS` is printed by its name and state only, never
  with its value. It then loads the configuration SSM would hold after the write: its parameters,
  overlaid by the written ones, read as `config.read_ssm` reads them. If that configuration does not
  load, it prints `refused:` with the loader's message, which names a key and never a value. It
  writes nothing. It exits 0 when the configuration after the write loads, and 1 otherwise.
- **write** `<file>` makes the same plan first, and writes nothing (exit 1) when the configuration
  after the write would not load, or when a parameter would change and `--accept-changes` was not
  given. With only added and unchanged parameters it writes as today. With `--accept-changes` it
  writes the changes too. It never writes a configuration that would not load.
- **pull** `<file>`, a new action. It writes the configuration SSM holds to a new file with
  `config.write_file`, readable by its owner alone (mode 600), and refuses a path that exists. That
  brings an owner's file up to date with SSM without losing the old one.

`setup/owner-setup.sh --step configuration`, after check: runs plan and shows its lines. If plan
refuses, the step stops with nothing written. Otherwise its existing confirmation runs
`write --accept-changes`: the owner has just read every change. A dry run shows the plan command
without running it, as it shows the write: a dry run reads the file and calls nothing.
`tests/unit/test_owner_setup.py` counts the module's calls of this step (the check and the write
today), so it changes too.

`docs/runbooks/owner-setup.md`, step 4: the file is the whole configuration. A key it leaves out is
derived or defaulted and overwrites SSM. Read the plan's `changed` lines before confirming. When
SSM was changed directly, run pull into a new file and work from that.

## Deliverables

- [ ] `src/rhi/owner_config.py` gives the actions plan and pull, and makes write refuse as the Context says, sharing with `config.write_ssm` the computation of what is written.
- [ ] `setup/owner-setup.sh` runs plan after check in the configuration step, stops when plan refuses, and runs write with --accept-changes on the owner's confirmation.
- [ ] `docs/runbooks/owner-setup.md` says in step 4 that the file is the whole configuration, what the plan's lines mean, and when to pull.
- [ ] `tests/unit/test_owner_config_plan.py` covers plan, write and pull against a fake SSM client.
- [ ] `tests/unit/test_owner_setup.py` follows the configuration step's new calls.

## Acceptance criteria

- [ ] `tests/unit/test_owner_config_plan.py` shows, for SSM holding a GPU pool, its instance types among the allowed ones and that pool as the default, and a file holding the mock pool alone: plan lists allowed_instance_types and default_pool as changed and the GPU pool as kept, prints refused, and exits 1; write then puts no parameter and exits 1.
- [ ] `tests/unit/test_owner_config_plan.py` shows that a file whose only difference from SSM is a new key is written without --accept-changes, and that a changed key is refused without --accept-changes and written with it.
- [ ] `tests/unit/test_owner_config_plan.py` shows that the value of no private key appears in plan's output, whether the key is added, changed or unchanged.
- [ ] `tests/unit/test_owner_config_plan.py` shows that pull writes a file of mode 600 that loads to the configuration SSM holds, and that it refuses a path that exists.
- [ ] `uv run --locked pytest tests/unit/test_owner_config_plan.py tests/unit/test_owner_setup.py tests/unit/test_owner_zones.py tests/unit/test_config_ssm.py` passes.
- [ ] `scripts/check.sh fast` exits 0.
- [ ] With a file up to date with the deployed SSM, the owner runs the configuration step and reads unchanged for every parameter before confirming (needs aws:account)

## References

- `src/rhi/config.py`
- `src/rhi/owner_config.py`
- `setup/owner-setup.sh`
- `docs/runbooks/owner-setup.md`, step 4
- `docs/design/system-design.md`, sections 8.6 and 10
