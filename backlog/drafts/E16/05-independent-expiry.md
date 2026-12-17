+++
id = "E16-05"
title = "Prove a disposable trial expires when the operator host goes offline"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-04"]
+++

## Context

Powering off WSL ends local timers. A trial requires an independent, demonstrably
armed cleanup mechanism in the provider project before it may create a GPU.
A local finally clause or shutting down the guest does not meet that condition.

Keep this small. Support a fixed one-attempt expiry, with no renewal or production
fleet logic. Use a provider-native facility if it gives the required proof or an
isolated, owner-prepared CPU management host at that provider. A cleanup identity
may inspect and retire only owned trial resources. Where the minimum provider
role is too broad, require a constrained interface and record unsupported until
its scope is demonstrated. Never silently run with unrestricted access.

Provide one transport for both sites. WSL and a site-local helper can each
make outbound authenticated requests to a private, access-controlled mailbox.
The helper reaches the worker on the test network. Keep the helper's cleanup
authority separate from workload access. Bind the pre-create guard to the
approved plan, scope, nonce and deadline. Bind the provider operation and VM
as they become known. Authenticate cancellation and result messages against
the same attempt.
Only authenticated observations survive worker deletion. No inbound WSL
listener, public control service or existing AWS link may be required.
Fail closed when the provider cannot support this boundary.

## Deliverables

- [ ] `tools/provider_trials/expiry.py` defines a provider-independent arm and verify check bound to the exact attempt, isolated scope and fixed absolute deadline with authenticated proof of a functioning remote cleanup path.
- [ ] `tools/provider_trials/cleanup.py` reconciles the authorized inventory independently of the controller, deletes only proven owned resources at expiry or cancellation, and checks for late creation until the operation is final and inventory is clean.
- [ ] `docs/runbooks/provider-trials-expiry.md` gives reproducible setup, supervision, health verification, shutdown, cost and removal steps for the independent mechanism, including a separately authorized non-GPU rehearsal, private message exchange, helper removal after reconciliation and manual recovery if the provider API fails.
- [ ] `tools/provider_trials/cleanup.py` preserves a private durable result across restart and marks failed enumeration, uncertain ownership, unapplied deletion and residual charges for owner attention without granting launch permission.
- [ ] `tools/provider_trials/channel.py` supplies the common authenticated transport with scoped access and persists the private result outside the worker until retrieval after a WSL restart.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_expiry.py` rejects forged, stale, wrong-scope, wrong-generation, extended or replayed authorizations and refuses a local-only watchdog.
- [ ] `tools/provider_trials/tests/test_cleanup.py` simulates loss of the controller, a late create after empty inventory, restart, API failure and delayed disk deletion, proving an unrelated resource survives and the result stays pending until verified.
- [ ] `tools/provider_trials/tests/test_cleanup.py` proves a trial can be reconciled after expiry without restoring permission to create or changing the deadline.
- [ ] `tools/provider_trials/tests/test_channel.py` proves that replay, wrong VM identity, lost messages and a missing result cannot certify a run, while a genuine result survives worker removal.

## References

- `docs/design/external-coursework-gpus.md`, sections 3.3 and 5
- `tools/provider_trials/controller.py` and `tools/provider_trials/journal.py`
