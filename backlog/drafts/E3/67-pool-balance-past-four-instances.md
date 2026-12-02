+++
id = "E3-67"
title = "Affinity leaves a pool of 8 to 11 instances lopsided: the busiest instance carries two to three times the quietest, and the rebalance number does not even it out"
labels = ["size:S", "kind:docs"]
epic = 5
+++

## Context

The load test of #960 (2026-12-02, coursework pool, 4-bit build, `g7e.2xlarge`, stand-in
classes only) measured how evenly a session's instances share a class. Section 5.5 of the system
design keeps each student on one instance (stickiness on the pool's target group, the cookie kept
by the gateway) and moves about one student in ten whenever the scaler raises the pool's rebalance
number. Section 5.1 raises it when one instance has reported waiting requests for 60 seconds while
another runs fewer than half of `target_concurrency`. The design scoped this to pools of one to
four instances (section 4's comparison with Ray Serve) and names "a pool regularly runs more
instances than the rebalancing of section 5.5 keeps even" as a reason to revisit the choice.
Sessions now run 8 to 16 instances.

What was measured, per instance, from the engine's gauges in the workspace at a 5 s step:

| Run | Instances | Students per instance | Mean running requests per instance, lowest to highest | Rebalance numbers raised |
| --- | --- | --- | --- | --- |
| Dry-run class, several agents, minutes 1 to 25 | 11 | 3 | 2.3 to 5.2 (2.3 times); output 62 to 103 tokens/s | 1 in 25 minutes |
| The same hour, minutes 31 to 55, after `session set --instances 8` | 8 | about 4 | 2.6 to 7.4 (2.8 times); waiting requests present up to 53% of the time on the busiest | 10 in 12 minutes |
| S5 `4bit-baseline-11`, several agents, 600 s | 11 | 4 | 3.0 to 5.2 (1.7 times); output 74 to 96 tokens/s | 1 |

What the stand-in students got in the same dry-run hour (33 students, two agents each, later
turns; first turns apart):

| Phase | Requests | Time to first token, median and 95th percentile | Stream median and slowest tenth, tokens/s | Cached share of input |
| --- | --- | --- | --- | --- |
| Minutes 0 to 25, 11 instances | 4260 | 1.39 s, 9.6 s | 31.4, 16.5 | 89.8% |
| Minutes 25 to 37, lowered to 8 | 1497 | 2.04 s, 22.6 s | 21.9, 9.2 | 85.0% |
| Minutes 37 to 60, 8 instances | 2903 | 2.19 s, 18.6 s | 21.1, 10.1 | 86.8% |

In the first 25 minutes, each student's own 95th percentile ranged from 3.4 s to 13.7 s: the
same class, the same load, a fourfold difference by instance.

Two things follow. At three students an instance the rule seldom fires: the busiest instance
queues in bursts (waiting above zero 6% to 18% of the time), so "waiting for 60 seconds" is
rarely met, while the emptiest runs two requests. At about four students an instance it fires
nearly every minute, because some instance always queues while another momentarily runs fewer
than four; each raise drops the cookie of a tenth of the class, chosen by hash whatever instance
each student is on, and each moved student's next turn pays its whole transcript in prefill.
Twelve minutes of raises left the spread where it was (2.6 to 7.4). The gateway cannot aim a move
at the busiest instance, because the cookie is opaque (section 5.5), and the dashboards cannot
show students per instance for the same reason (section 7).

A student's experience therefore depends on the instance the first request landed on (the
dry-run figures above, per student).

Choosing the mechanism is a design decision, so this issue records the limit in the design and
asks the owner to choose; the change itself is a later issue. Options seen so far: the route in
front of the engine names its machine in each answer, so that the gateway knows each student's
instance and the scaler can ask it to move students off the busiest one; a rebalance rule over a
window of minutes instead of two samples; a gateway that picks the instance itself rather than
the load balancer; or the design's own alternative, a router that follows the prefix cache
(section 4, Ray Serve).

## Deliverables

- [ ] `docs/design/evidence.md` gains an entry for the 2026-12-02 load test that holds the measurements of this issue's table, stand-in sizes only.
- [ ] `docs/design/system-design.md` section 5.5 states the measured limit: with stickiness and the rebalance number, the busiest of 8 to 11 instances ran 2.3 to 2.8 times the requests of the quietest, and raising the number every minute did not narrow it.
- [ ] `docs/design/system-design.md` section 5.1 states, beside the rebalance rule, that at about four students an instance the rule raises the number nearly every minute.
- [ ] `docs/runbooks/sessions.md` tells the instructor not to lower a session while a class works, because the students of a released instance move with their transcripts and the rebalance number then rises every minute.

## Acceptance criteria

- [ ] `scripts/check.sh fast` exits 0 with the revised design, evidence and runbook.
- [ ] `grep -q "2.8 times" docs/design/system-design.md` exits 0.
- [ ] The owner chooses how a pool of more than four instances keeps its students even, among the options of this issue's Context or another (needs human:owner-decision).

## References

- #960: the load test, its plan and its results.
- `docs/design/system-design.md`, sections 4 (Ray Serve comparison), 5.1, 5.5 and 7.
- `services/scaler/rhi_scaler/decide.py` (the rebalance rule), `services/gateway/` (the cookie and the rebalance number).
