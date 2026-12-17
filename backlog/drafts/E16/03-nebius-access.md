+++
id = "E16-03"
title = "Validate Nebius access, regular GPU quota and launchable capacity without launching"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-01"]
+++

## Context

Guide the owner through the existing Nebius account on this host. Use an isolated
project with a dedicated noninteractive identity. Select a region and validate
the actual platform and one-GPU preset there. Do not infer access from presence
in the public catalogue. The owner handles billing and any quota application.

The probe may obtain a short-lived access token and make read-only requests.
It may never alter permissions, create resources, request quota or make a commitment.
Check the current role catalogue. The instance power operator cannot delete,
and an editor can do more than delete. Verify effective rules rather than
assuming the default security group provides isolation.

## Deliverables

- [ ] `docs/runbooks/provider-trials-nebius.md` documents exact console and host steps for project isolation, service account creation, minimum permissions, credential exchange, expiry, rotation, revocation and troubleshooting without exposing credentials.
- [ ] `tools/provider_trials/nebius.py` implements a bounded read-only preflight for the selected project, region and regular single RTX PRO 6000 96 GB VM including platform, preset, compatible CUDA image, private network and disk requirements.
- [ ] `tools/provider_trials/nebius.py` distinguishes regular GPU, VM count and disk headroom from a timestamped Capacity Advisor result and reports unavailable fields and estimated compute and disk charges separately.
- [ ] `docs/runbooks/provider-trials-nebius.md` explains how to verify the effective network rules, service identity on the VM, scoped launch and independent deletion rights, stopped VM quota use and residual storage before any write.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_nebius.py` runs the documented command through the real CLI with fake token, platform, quota and advisor services, refusing unexpected operations and withholding private inputs and provider responses.
- [ ] `tools/provider_trials/tests/test_nebius.py` covers wrong project, expired identity, insufficient rights, zero quota, stopped inventory, high quota with no stock, stale and missing data, throttling and preemptible-only offers.
- [ ] The owner runs `uv run --locked python -m tools.provider_trials probe nebius` with the scoped profile and records a scrubbed proceed, blocked or inconclusive decision and any manual prerequisite (needs human:owner-decision).

## References

- `docs/design/external-coursework-gpus.md`, sections 2, 3.3 and 5
- `tools/provider_trials/config.py` and `tools/provider_trials/results.py`
- [Authentication](https://docs.nebius.com/iam/service-accounts/authentication) and [role catalogue](https://docs.nebius.com/iam/authorization/roles)
- [VM types](https://docs.nebius.com/compute/virtual-machines/types), [quotas](https://docs.nebius.com/compute/resources/quotas-limits) and [Capacity Advisor](https://docs.nebius.com/compute/virtual-machines/capacity-advisor)
