+++
id = "E16-08"
title = "Run and clean up one private Nebius GPU trial from the WSL host"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-03", "E16-06"]
+++

## Context

Use the real Nebius account in an isolated test scope. Do not book a
coursework pool. This issue is limited to one on-demand, single-card VM per
owner-approved attempt. No production service, student traffic, AWS changes,
reservation or automatic fallback. A separate probe can succeed or fail on
the other provider without blocking this one.

The owner privately prepares the project identity, site-local cleanup and
private test inputs using the guides. Obtain separate owner authorization for
the cost and lifetime of the helper, storage, network and non-GPU fixture.
Before GPU spend, inspect real effective authorization and demonstrate that
independent expiry removes the fixture while WSL is offline. Verify protected
resources are outside its scope without destructive tests on unrelated assets.
An unrestricted editor credential fails the cleanup check. Require proven
project-scoped, deletion-only authority or a constrained service.
Fake responses alone cannot establish real permissions. If a necessary control
cannot be demonstrated, record the gap and stop. Reconcile and retire setup
resources after every outcome, even a blocked trial.

## Deliverables

- [ ] `tools/provider_trials/nebius_trial.py` connects the existing controller and independent expiry check to Nebius, verifying the configured scope, fresh preflight, single-use plan, current scope approval and authenticated independent rehearsal and cleanup proof before the sole GPU create.
- [ ] `tools/provider_trials/nebius_trial.py` creates a regular VM on the configured RTX platform and one-GPU preset with no public address, restrictive effective firewall rules, no management identity on the GPU and durable correlation of the request, operation and VM.
- [ ] `tools/provider_trials/nebius_trial.py` provides the provider-side list and delete operations for the independent guard, connects the authenticated channel, boots the worker without management credentials and retrieves a VM-bound durable result even after WSL disconnects.
- [ ] `tools/provider_trials/nebius_trial.py` tracks asynchronous deletion to completion and verifies removal of owned boot disks, standalone volumes, snapshots and addresses independently of VM state.
- [ ] `docs/runbooks/provider-trials-nebius.md` gives the exact private network, access, bundle and mailbox setup and invocation from this host through the independent cleanup rehearsal, one authorized run, cancellation, reconciliation, private charge check and removal of helper resources, with emergency commands if WSL cannot reconnect.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_nebius_trial.py` runs the documented command through the CLI against scripted responses including a clean pass, refusal for quota or stock, denied access, timeouts, delayed allocation, loss of WSL and residual resources.
- [ ] `tools/provider_trials/tests/test_nebius_trial.py` rejects missing live gate evidence, unverified ownership and public worker configuration and shows no secret or raw response in reports or repeat create after a lost reply.
- [ ] The owner records the independent expiry rehearsal, least privilege and private channel observations and either authorizes a bounded Nebius attempt or records the exact missing prerequisite (needs human:owner-decision).
- [ ] The owner checks the result of `uv run --locked python -m tools.provider_trials run nebius` for an authorized attempt or documents the blocked preflight, recording supply, actual device, launch and contract outcomes or explicit unmeasured stages (needs gpu:capacity).
- [ ] The owner verifies final operations, empty trial inventory, outstanding helper resources and billing after completion or abort and records the disposition or keeps unresolved cleanup open (needs human:owner-decision).

## References

- `docs/design/external-coursework-gpus.md`, sections 3.3, 5 and 7
- `tools/provider_trials/nebius.py` and `tools/provider_trials/controller.py`
- `tools/provider_trials/expiry.py` and `tools/provider_trials/worker.py`
- `docs/runbooks/provider-trials-nebius.md`
- [VM lifecycle](https://docs.nebius.com/compute/virtual-machines/lifecycle), [network controls](https://docs.nebius.com/vpc/security-groups/overview) and [disk deletion](https://docs.nebius.com/compute/virtual-machines/delete)
