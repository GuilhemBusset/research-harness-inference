+++
id = "E16-04"
title = "Let one authorized trial run to completion on the operator host and recover after interruption"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-01"]
+++

## Context

The trial is a disposable provider experiment with a synthetic workload. It has
no AWS or GitHub credentials, live course booking or production launch authority.
Implement the controller against fakes first. It must not be possible to run a
billable test until both the provider integration and the independent expiry
check exist. Closing a prerequisite on GitHub grants no permissions.

A private owner-approved plan identifies exactly one attempt, scope, site,
single-GPU shape, approved inputs, price, billing increment, maximum duration,
absolute expiry and spend ceiling including cleanup allowance.
The command `run PROVIDER` selects exactly one pending approval for
that provider in a common operator-owned
state directory or refuses. Mark the approval consumed permanently. No
client-selected directory, endpoint, image or execution command. Include storage,
network, helper and other charges or require explicit private bounds for them.
The ceiling limits admission and initiates early shutdown. A provider outage can
still incur charges. Never promise a hard billing cap.

Define typed hooks for the site probe, expiry proof, worker channel and
independent list and delete operations. Persist the submission marker before
the one external call. Disable implicit create retries. On any lost reply,
reconcile the original attempt until conclusively rejected or deleted. A
timeout or an empty list alone never releases the lock. A changed project or
expired access may block recovery and must never redirect cleanup elsewhere.

## Deliverables

- [ ] `tools/provider_trials/controller.py` drives preflight, cleanup arming, one create, readiness, synthetic check, result collection, shutdown and inventory reconciliation noninteractively, defining the shared provider interface, fake implementations and bounded deadlines.
- [ ] `tools/provider_trials/journal.py` durably consumes a single-use approval before submission and enforces one outstanding attempt across both providers, including ambiguous launches, cancellation and pending cleanup, refusing new creates on a missing or corrupt initialized journal until independently reconciled.
- [ ] `tools/provider_trials/controller.py` refuses expired or changed plans, unapproved writes, unsafe scopes, stale guard evidence, uncertain costs and estimates exceeding the approved bounds before creating anything.
- [ ] `tools/provider_trials/__main__.py` supports plan, operator-only approval and run by provider via fixed lazy dispatch to the two trial modules and status, cancel and reconcile by private reference even after authority to launch expires.
- [ ] `docs/runbooks/provider-trials.md` shows the operator commands for reviewing and authorizing the exact plan, an owner-started supervisor that keeps WSL active after terminal closure, an offline disconnect and restart rehearsal, cancellation, private result retrieval and resolving uncertainty through provider records.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_controller.py` exercises the successful sequence with fake time and services and proves absent modules, ambiguous approval or any refused admission prevent resource creation, allowing only protective journal and guard operations.
- [ ] `tools/provider_trials/tests/test_journal.py` demonstrates concurrent callers for different providers, replay after cleanup, missing state, crashes around dispatch, a lost reply and a late success never produce a second create or a false clean result.
- [ ] `tools/provider_trials/tests/test_controller.py` proves timeout, cancellation, test failure and restart all reach cleanup or a durable unresolved state, including cleanup after the launch credential expires.

## References

- `docs/design/external-coursework-gpus.md`, sections 3.1–3.3, 5 and 7
- `tools/provider_trials/config.py` and `tools/provider_trials/results.py`
- `tools/evaluate/journal.py` and `tools/evaluate/driver.py`
