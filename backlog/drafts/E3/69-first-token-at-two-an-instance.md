+++
id = "E3-69"
title = "The first-token objective is missed at two students an instance on an even pool: 7.4 s at the 95th percentile with several agents"
labels = ["size:S", "kind:docs"]
epic = 5
+++

## Context

Round 2 of the load test of #960 (2026-12-02, coursework pool, 4-bit build, `g7e.2xlarge`, with
#964's release, stand-in classes only). AWS gave 3 of the 16 instances booked, so the dry-run
class ran 6 stand-in students with several agents each on 3 instances: two students an instance.
Round 1 had measured three an instance on 11 instances (#963).

What the stand-in students got over the hour:

| Run | Instances | Students per instance | Spread of work across instances | Later turns: time to first token, median and 95th percentile | First turns: median and 95th percentile | Stream median and slowest tenth, tokens/s | Cached share of input |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Round 1, minutes 0 to 25 | 11 | 3 | 2.3 times | 1.39 s, 9.6 s | not separated | 31.4, 16.5 | 89.8% |
| Round 2, the hour | 3 | 2 | 1.02 times (output tokens per instance) | 1.23 s, 7.4 s | 9.2 s, 18.5 s | 39.5, 25.6 | 90.0% |

In round 2, 2235 requests were sent and none failed. Each of the six students' own 95th
percentile of time to first token was between 5.5 s and 9.1 s, so all six were above 5 s. The
engines' gauges, sampled each minute, read 3 to 4 running requests and none waiting on each
instance. The engines' histograms over the same hour, with first turns included, read 4.1 s at
the 95th percentile for the queue and 8.3 s for the prefill (0.17 s and 1.05 s at the median).
The gateway's CPU stayed under 23%.

So an even pool does not by itself meet section 7.3's objective, a time to first token under 5 s
at the 95th percentile. Fixing #963's spread would not be enough: at two students an instance,
with the work spread evenly, the objective is still missed. Halving the load per instance from
three students to two took the 95th percentile from 9.6 s to 7.4 s.

A likely cause, not yet shown: the slow tail is computed beside other students' first turns. The
hour held 211 first turns, and each computed a median of 55,557 tokens the cache did not hold. A
later turn whose few thousand new tokens share an engine step with such a prefill waits for it.
Section 4.7's levers act on that: the step budget, a shared cache salt for class sessions, the
faster sibling. Another option is an objective of its own for the several-agents shape.

Choosing among them is the owner's decision. This issue records the measurement in the design
and asks for it. Measuring the chosen lever is a later run of the S5 or dry-run spike.

## Deliverables

- [ ] `docs/design/evidence.md` gains an entry for round 2 of the 2026-12-02 load test that holds this issue's measurements, stand-in sizes only.
- [ ] `docs/design/system-design.md` section 4.7 states the measured result: with several agents, at two students an instance on an even pool, the time to first token of later turns was 7.4 s at the 95th percentile, above the 5 s of section 7.3.
- [ ] The known gaps of `docs/design/evidence.md` add that no measured density of the several-agents shape has met the first-token objective, and that the owner chooses the next lever.

## Acceptance criteria

- [ ] `scripts/check.sh fast` exits 0 with the revised design and evidence.
- [ ] `grep -q "7.4 s" docs/design/system-design.md` exits 0.
- [ ] The owner chooses the next step for the first-token objective with several agents: which lever of section 4.7 to measure next, or a separate objective for that shape (needs human:owner-decision).

## References

- #960, round 2 results
- #963, the spread of work across a pool of 8 to 11 instances
- `docs/design/system-design.md`, sections 4.7 and 7.3
