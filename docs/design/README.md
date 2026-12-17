# Design

The design of the inference endpoint for the coding-agent cursus.

For the system as built and deployed, with a picture and one page per subsystem, start with
[`../architecture/`](../architecture/README.md); it links back here for the reasons.

| Document | What it is |
| --- | --- |
| [`system-design.md`](system-design.md) | The design: AWS services, how the system works, why it should work, what it should serve, cost, risks, rollout, and the decisions that need the owner. Start here. |
| [`evidence.md`](evidence.md) | The source behind every `[E n]` reference in the design, and how far each claim was verified. |
| [`agent-session-evaluation.md`](agent-session-evaluation.md) | Operator-run experiment for sizing a class session and comparing model, host and vLLM configurations on course tasks. |
| [`agent-hosts.md`](agent-hosts.md) | The design of one more subsystem: machines a student launches to run coding agents, reached with SSH, ended one hour after its launch by default and eight at most. Accepted by [ADR 0004](../adr/0004-agent-hosts.md); built and deployed, as [`../architecture/agent-hosts.md`](../architecture/agent-hosts.md) describes. |
| [`regional-coursework-fallback.md`](regional-coursework-fallback.md) | **A proposal, not accepted.** When a second region could cover a coursework GPU shortfall, and what a switch or an overflow would require. Four alternatives compared, a recommendation and the owner's decisions, with an offline rehearsal in [`regional-coursework-scenarios.toml`](regional-coursework-scenarios.toml). A second AWS region remains out of scope. |
| [`external-coursework-gpus.md`](external-coursework-gpus.md) | **System design extension** ([ADR 0005](../adr/0005-multicloud-coursework.md)). One coursework fleet of up to twelve across AWS, Nebius and UpCloud. Progressive fallback, strict provider mixes, safe release and qualification. |

**Status:** the system design was accepted on 2026-11-14 ([ADR 0002](../adr/0002-accept-the-system-design.md)) and amended on 2026-11-21 ([ADR 0003](../adr/0003-sessions-only-and-usage-logged.md)). Where section 15 recommends an answer, the recommendation stands until the owner decides otherwise; the values it asks for are given when the work needs them. The agent hosts design is accepted by [ADR 0004](../adr/0004-agent-hosts.md), which also amends the system design: it records each statement of the system design that section 8.7 of the hosts design lists. The recommendations of the hosts design's section 15 stand in the same way, until the owner decides otherwise; the wording its decision 22 asks for is in the [privacy notice](../privacy-notice.md). Its decision 14, the access path, is settled in its section 15 as the hand-off of one session (section 6.2), which spike S13 passed on macOS and on Linux ([`../measurements/s13.md`](../measurements/s13.md)).

On 2026-12-17 [ADR 0005](../adr/0005-multicloud-coursework.md) added the coursework fleet extension. The [architecture](../architecture/README.md) still describes the deployed EC2 fleet.

Reading order for a decision: section 0 of the design (summary and decisions at a glance), then section 15 (decisions for the owner), then sections 4.2 and 4.7 (which model, and what it should serve), then section 12 (what is evidence and what is still an assumption).

Once a decision in the design is accepted or changed, record it as an ADR under [`../adr/`](../adr/) and update the design. The design describes the system as intended; the ADRs record why.
