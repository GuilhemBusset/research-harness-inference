+++
id = "E16-07"
title = "Run and clean up one private UpCloud GPU trial from the WSL host"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-02", "E16-06"]
+++

## Context

Use the real UpCloud account in an isolated test scope. Do not book a
coursework pool. This issue is limited to one on-demand, single-card VM per
owner-approved attempt. No production service, student traffic, AWS changes,
reservation or automatic fallback. A separate probe can succeed or fail on
the other provider without blocking this one.

The owner privately prepares the workspace member, site-local cleanup and
private test inputs using the guides. Obtain separate owner authorization for
the cost and lifetime of the helper, storage, network and non-GPU fixture.
Before GPU spend, inspect real effective authorization and demonstrate that
independent expiry removes the fixture while WSL is offline. Verify protected
resources are outside its scope without destructive tests on unrelated assets.
Fake responses alone cannot establish real permissions. If a necessary control
cannot be demonstrated, record the gap and stop. Reconcile and retire setup
resources after every outcome, even a blocked trial.

## Deliverables

- [ ] `tools/provider_trials/upcloud_trial.py` connects the existing controller and independent expiry check to UpCloud, verifying the configured scope, fresh preflight, single-use plan, current scope approval and authenticated independent rehearsal and cleanup proof before the sole GPU create.
- [ ] `tools/provider_trials/upcloud_trial.py` creates a private server on the selected non-Spot plan with an immutable attempt reference in the journal and matching creation label, with no public interfaces or reliance on an interactive login.
- [ ] `tools/provider_trials/upcloud_trial.py` provides the provider-side list and delete operations for the independent guard, connects the authenticated channel, boots the worker without management credentials and retrieves a VM-bound durable result even after WSL disconnects.
- [ ] `tools/provider_trials/upcloud_trial.py` proves ownership independently of a mutable label, stops before deletion and verifies exclusive ownership of all attached storage before any cascading delete, accounting for backups and addresses.
- [ ] `docs/runbooks/provider-trials-upcloud.md` gives the exact private network, access, bundle and mailbox setup and invocation from this host through the independent cleanup rehearsal, one authorized run, cancellation, reconciliation, private charge check and removal of helper resources, with emergency commands if WSL cannot reconnect.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_upcloud_trial.py` runs the documented command through the CLI against scripted responses including a clean pass, refusal for quota or stock, denied access, timeouts, delayed allocation, loss of WSL and residual resources.
- [ ] `tools/provider_trials/tests/test_upcloud_trial.py` rejects missing live gate evidence, unverified ownership and public worker configuration and shows no secret or raw response in reports or repeat create after a lost reply.
- [ ] The owner records the independent expiry rehearsal, least privilege and private channel observations and either authorizes a bounded UpCloud attempt or records the exact missing prerequisite (needs human:owner-decision).
- [ ] The owner checks the result of `uv run --locked python -m tools.provider_trials run upcloud` for an authorized attempt or documents the blocked preflight, recording supply, actual device, launch and contract outcomes or explicit unmeasured stages (needs gpu:capacity).
- [ ] The owner verifies final operations, empty trial inventory, outstanding helper resources and billing after completion or abort and records the disposition or keeps unresolved cleanup open (needs human:owner-decision).

## References

- `docs/design/external-coursework-gpus.md`, sections 3.3, 5 and 7
- `tools/provider_trials/upcloud.py` and `tools/provider_trials/controller.py`
- `tools/provider_trials/expiry.py` and `tools/provider_trials/worker.py`
- `docs/runbooks/provider-trials-upcloud.md`
- [Server lifecycle and storage deletion](https://developers.upcloud.com/1.3/8-servers/) and [startup scripts](https://upcloud.com/docs/guides/initialization-scripts/)
