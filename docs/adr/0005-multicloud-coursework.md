# ADR 0005 — Fill one coursework fleet across providers

- **Status** Accepted for design. Implementation and site approval remain separate.
- **Date** 2026-12-17
- **Decider** Repository owner
- **Scope** [System design](../design/system-design.md) and its
  [coursework fleet extension](../design/external-coursework-gpus.md)

## Context

The [class capacity incident](https://github.com/GuilhemBusset/research-harness-inference/issues/969#issuecomment-7486718146)
left one of twelve requested GPUs in service even with sufficient quota. Higher quotas
are difficult to obtain and would still leave supply uncertain. An all-or-nothing switch
would discard useful partial allocations.

## Decision

1. Keep one AWS endpoint and control plane. Trial UpCloud and Nebius as additional
   suppliers of equivalent single-GPU coursework replicas. No provider receives
   student data by virtue of this decision.
2. Bound the combined fleet at twelve, or the configured maximum if smaller. A normal
   booking fills progressively from eligible providers, retaining successes. An
   instructor can instead specify exact counts, including a single provider. A short
   share in that mode stays short until its provider supplies it or the booking changes.
3. Keep the scaler as the sole planner. A bounded executor replaces autonomous group
   retries for enrolled coursework. One durable slot covers one machine from before
   the create call through confirmed release. A timeout cannot transfer ownership.
4. Keep one load-balanced target per engine, one pool for affinity and usage and the
   existing Grafana views. Authenticate the private path to every worker. Require
   independent expiry and cleanup in each provider.

## Consequences

This narrows the one-region assumption of [ADR 0002](0002-accept-the-system-design.md)
to the AWS platform. Only coursework machines and their supporting private links,
artifacts and cleanup may operate at approved external sites. The extension governs
the exceptions to system design §§1–5, 6.5–6.6, 7–8, 11 and 17. Other pools retain
their EC2 groups. [ADR 0003](0003-sessions-only-and-usage-logged.md) still governs
sessions and student fallback. [ADR 0004](0004-agent-hosts.md) still governs agent hosts.

Keeping each provider's full request outstanding could overrun the cap. A single
AWS group plus remote overflow also leaves the group free to replace a machine during
handoff. Explicit ownership costs us launch, recovery and inventory work. An uncertain
launch can temporarily reduce usable capacity. The added links and relays must earn
their cost in a measured rehearsal. No advance purchase or provider contract is approved.
