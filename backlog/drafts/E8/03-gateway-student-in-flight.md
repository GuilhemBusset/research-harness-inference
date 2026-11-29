+++
id = "E8-03"
title = "The gateway counts each student's generations in flight"
labels = ["size:M", "kind:app"]
epic = "E8"
+++

## Context

The Class live dashboard (epic E8) shows which students are generating now. The per-student
counters of `services/gateway/rhi_gateway/metrics.py` move only when a request ends, and an agent's
streamed request can last minutes, up to the 30-minute bound (system design, section 6.2): the
existing counters cannot show that a student's generation, their first one included, is still
streaming. The gateway already counts the
requests in flight per pool (`rhi_gateway_requests_in_flight`, `services/gateway/rhi_gateway/experience.py`),
never by student. This issue adds the same count by student, on the per-student registry.

The series: `rhi_gateway_student_requests_in_flight`, a gauge, labels `alias` and `pool`, value the
generations this gateway task has forwarded for that alias on that pool and not yet ended. Like
the other per-student series it is served on the same endpoint, the sidecar adds the task's
`instance`, and it reaches Prometheus only, never CloudWatch (section 6.6).

When it counts: exactly where the per-pool count does, in `services/gateway/rhi_gateway/app.py`
(`_forward`): it starts where `experience.forwarded(...)` is called, after the body is read, the
pool admitted and the reservation written, and never for a token count (`routes.COUNT_TOKENS`); it
ends where `in_flight.end()` is called, in the settlement, once however often it is called. A
request refused before it is forwarded, a local route and a token count never create a child.
Several generations of one alias in flight at once count each.

Erasure (`_Students` in `metrics.py`): the gauge's child is registered with `seen`, with the
accepted key's hash, when the request starts, so that a student whose first request is still open
is pruned like any other. The end decrements the child object the start took, never
`labels(...)` again, so the end of a request whose child was pruned meanwhile does not create it
again. The children `_Students` holds are no longer only counters: widen its types. A key that is
only revoked, or a lookup that fails, prunes nothing, as today. `Metrics.count`, which runs when a
request's log record ends, registers the counters' children as today and never touches the gauge.

The pruner removes children by label after it releases its lock (`_Students._drop`). That needs no
more locking for the gauge than it does for the counters. The pruner checks the key hash last
recorded for the alias, and an erase revokes every key and outwaits the gateway's 60-second cache
before its sweep deletes the keys one by one (`admin/rhi_admin/privacy.py`, `erase` and the
sweep): pruning can happen during that sweep, when no new request of the alias can be accepted any
more, so no replacement child is registered while children are removed. A request already
streaming holds its child, and its end decrements that child alone.

## Deliverables

- [ ] `services/gateway/rhi_gateway/metrics.py` registers the gauge rhi_gateway_student_requests_in_flight, labelled alias and pool, and gives a request's start a handle whose end decrements, once, the child its start incremented.
- [ ] `services/gateway/rhi_gateway/metrics.py` registers the gauge's child with the erasure pruning when its request starts, so a pruned child is served no more and is not created again by that request's end.
- [ ] `services/gateway/rhi_gateway/app.py` starts a student's count where the per-pool count starts and ends it where that count ends, for every forwarded request but a token count.
- [ ] `tests/unit/gateway/test_student_metrics.py` covers the gauge through the gateway's application and its metrics endpoint, with fake keys and a fake engine.

## Acceptance criteria

- [ ] `tests/unit/gateway/test_student_metrics.py` shows the gauge at 1 for a first generation before it ends, at 2 for two concurrent generations of one alias, and at 0 once both have ended.
- [ ] `tests/unit/gateway/test_student_metrics.py` shows that a token count, a local route and a request refused before it is forwarded create no in-flight child.
- [ ] `tests/unit/gateway/test_student_metrics.py` shows that a client disconnect, the time limit and an engine error each bring the gauge back to 0, and that ending one request twice decrements it once.
- [ ] `tests/unit/gateway/test_student_metrics.py` shows that an erase seen at a scrape removes the alias's in-flight series, that the end of its request still open then does not serve it again, and that a revoked key or a failed lookup keeps it.
- [ ] `uv run --locked pytest tests/unit/gateway` passes.
- [ ] During a session, the workspace holds the series for a student whose generation is streaming, before it ends (needs aws:deployed-environment)

## References

- `docs/design/system-design.md`, sections 6.2, 6.6 and 7.2
- `services/gateway/rhi_gateway/experience.py`
- `services/gateway/rhi_gateway/metrics.py`
