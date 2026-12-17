+++
id = "E16-09"
title = "Compare the two provider trials and record the owner’s decision before fleet work"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-07", "E16-08"]
+++

## Context

The tools may have merged while account obligations remain open. Collect the
two real observations independently. A blocked provider is a useful outcome.
An offline fixture can illustrate the report format but cannot qualify a site.
No code in this issue enables providers or creates follow-up work.

## Deliverables

- [ ] `tools/provider_trials/compare.py` runs as `uv run --locked python -m tools.provider_trials.compare` and produces an offline, allow-listed comparison by provider and stage, separating observed, denied, unsupported, no supply, failed and unmeasured outcomes.
- [ ] `tools/provider_trials/compare.py` identifies incompatible releases, settings and hardware, incomplete evidence, unknown charges and unresolved cleanup instead of ranking providers on partial results.
- [ ] `docs/runbooks/provider-trials.md` connects the two site guides to a single owner walkthrough, including a comparison command, private cost reconciliation and a scrubbed decision template for the tracking issue.
- [ ] `docs/runbooks/provider-trials.md` separates measured readiness, device, private transport, expiry, contract and teardown evidence from the still unproven AWS relay, full-class capacity, data approvals and cost parity.
- [ ] `tests/unit/test_runbooks.py` includes the UpCloud, Nebius, expiry and worker guides alongside the common guide.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_compare.py` covers two compatible reports, one missing or blocked site, synthetic evidence, mismatched pins, a stopped but billable resource and an unresolved create without leaking private fields.
- [ ] `tools/provider_trials/tests/test_examples.py` exercises the documented commands through the real parsers using fake providers and isolated temporary profiles without live credentials.
- [ ] After reviewing both private reports the owner records a scrubbed decision per provider on the epic, including blockers, follow-up measurements and whether to scope the next phase, without treating any pending cleanup as resolved (needs human:owner-decision).

## References

- `tests/unit/test_runbooks.py`
- `docs/adr/0005-multicloud-coursework.md`
- `docs/design/external-coursework-gpus.md`, sections 6 and 7
- `docs/runbooks/provider-trials-upcloud.md` and `docs/runbooks/provider-trials-nebius.md`
- `tools/provider_trials/results.py`
