+++
id = "E16-02"
title = "Validate UpCloud access, one-GPU plans and supply without launching"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-01"]
+++

## Context

Give the owner a usable first real-account check on this host. The owner selects
an isolated workspace and candidate site, configures a dedicated Limited access
member with only the required reads, and stores its scoped credential privately.
No new account is required if the existing account provides isolation.

The UpCloud guide must identify the exact console settings, provider API calls
and successful observations, including where to request more access manually.
Record unknown information as unknown. Do not copy the quickstart's public
network settings, change quotas, add credit, create a VM or reserve capacity.

## Deliverables

- [ ] `docs/runbooks/provider-trials-upcloud.md` guides the owner through workspace isolation, noninteractive authorization, rotation, revocation, billing eligibility, quota and inventory checks, and recovery from denied access.
- [ ] `tools/provider_trials/upcloud.py` implements the read-only preflight for the selected site with bounded timeouts, including the full non-Spot RTX PRO 6000 96 GB single-card plan and compatible image, network and disk options.
- [ ] `tools/provider_trials/upcloud.py` distinguishes account allowance, usage, reported GPU availability and fresh observation time from actual allocation, reporting the hourly rate, currency, started-hour rounding and unknown extras privately.
- [ ] `docs/runbooks/provider-trials-upcloud.md` records how to establish private-only bootstrap, narrowly scoped launch and independent deletion authority, orphan inventory and short-window terms before authorizing any write.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_upcloud.py` runs the documented command through the real CLI against fake account, plan and GPU availability responses and forbids mutations and public disclosure of private fields.
- [ ] `tools/provider_trials/tests/test_upcloud.py` distinguishes a wrong workspace, missing entitlement, missing quota data, no stock, wrong card, stale observation, rate limiting and unavailable API without treating unknown as zero.
- [ ] The owner runs `uv run --locked python -m tools.provider_trials probe upcloud` with the scoped profile and records a scrubbed proceed, blocked or inconclusive decision and any manual prerequisite (needs human:owner-decision).

## References

- `docs/design/external-coursework-gpus.md`, sections 2, 3.3 and 5
- `tools/provider_trials/config.py` and `tools/provider_trials/results.py`
- [Workspace permissions](https://upcloud.com/docs/getting-started/workspaces/api-tokens/)
- [Account limits](https://upcloud.com/docs/products/gpu-servers/availability/) and [GPU quickstart](https://upcloud.com/docs/guides/get-started-gpu-servers/)
- [Server API](https://developers.upcloud.com/1.3/8-servers/)
