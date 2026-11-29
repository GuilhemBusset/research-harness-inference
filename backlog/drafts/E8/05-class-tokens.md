+++
id = "E8-05"
title = "Class live's token panels: each student's tokens per minute and over the time range"
labels = ["size:M", "kind:app"]
epic = "E8"
+++

## Context

The Class live dashboard (epic E8) shows the tokens each student uses, through time. This issue
writes its token panels and the selection of students that every student panel shares, in a new
module, `dashboards/rhi_dashboards/class_students.py`. The module defines no `dashboard()`: the
build would discover it as a dashboard (`rhi_dashboards.build.modules`). E8-08 assembles the
dashboard; until then nothing here is provisioned. The module writes its own selectors and helpers
and changes neither `rules.py` nor `check.py`.

**Which students.** Every student query selects, on the gateway's per-student series, the matchers
`alias!="", alias!~"canary|spike-[1-9][0-9]*", alias=~"$student"`. `canary` (`admin/rhi_admin/canary.py`)
and `spike-<n>` (`admin/rhi_admin/spikes.py`) are the aliases of automation. `$student` is the
dashboard's Student variable (E8-06): multi-value with a custom All value of `.+`, which Grafana
writes into a regex matcher as `.+`, or as its escaped values joined by `|`. The module exposes the
exclusions without the variable too, for the variable's own query. `rules.selector` cannot write a
negative matcher, so the module writes these selectors itself.

**Which tokens.** The gateway's counters by alias and pool, which move when a request ends
(`services/gateway/rhi_gateway/metrics.py`): `rhi_gateway_student_output_tokens_total` (generated),
`rhi_gateway_student_input_tokens_total` (read, cached or not) and
`rhi_gateway_student_cached_input_tokens_total` (the part of the input served from the cache). The
tokens of token counts (`rhi_gateway_student_counted_tokens_total`) are no student's use and are
never queried.

**Counted exactly, not extrapolated.** A counter's first sample can already hold its first
request's tokens, and `increase()` over one minute, with a scrape each 15 seconds, both
extrapolates and misses what rose between two windows. So every token query is built from the
repository's per-sample increment, while any pool's session is active (the gateway forwards a
generation only then, system design, section 6.2, step 5):

```
contribution(series)(previous) = sum by (alias) (rules.session_increment(series, previous, rules.ANY_POOL))
total(series)  = rules.over_sessions(contribution(series))                      # the time range
minute(series) = sum_over_time((contribution(series)(rules.a_step_before))[59s:5s]) > 0
```

`minute` is read by a range query with a minimum step of 1m and max data points 2048. At a
minute-aligned evaluation, `[59s:5s]` sums twelve disjoint 5-second increments, so two bars never
share one. Each bar holds the tokens whose counter increment was first scraped in that minute while
any pool's session read active: a request that ends just before a minute boundary can land in the
next minute, an increment scraped after the last session has closed is not counted, the first bar
is clipped to the range, and a range wide enough for Grafana to widen the step samples fewer
minutes.

**The panels**, in this order:

| Panel | Visualization | Query | Unit and look |
| --- | --- | --- | --- |
| Output tokens, time range | Stat, instant | `sum(total(output)) or vector(0)` | short, gold, large value |
| Output tokens per minute, by student | Time series drawn as bars, stacked | `minute(output)`, legend `{{alias}}` | short; colour by series name |
| Input tokens per minute, by student | Time series drawn as bars, stacked | `minute(input)`, legend `{{alias}}` | short; colour by series name |
| Output per student, time range | Bar gauge, horizontal, instant | `total(output) > 0` | short, gold |
| Input per student, time range | Bar gauge, horizontal, instant | `total(input) > 0` | short, blue |
| Read from cache, time range | Gauge, instant | `(sum(total(cached)) or vector(0)) / (sum(total(input)) > 0)` | percentunit, 0 to 1 |

The comparisons filter, without `bool`. A counter that did not move in the range gives its student
no bar. The gateway creates a cached-token series only for a request that read from the cache, so
input with no cached series reads 0%, and no input in the range reads no value.

The two bar gauges list students by alias, never by use: a race to consume tokens on a shared fleet
slows every stream (section 4.7). Read the instant query as a table, sort it by alias, then turn
its rows into fields. The bars' titles say that a request's tokens are counted when it ends.

`METRICS` declares the three families as emitted by `services/gateway/rhi_gateway/metrics.py`.

## Deliverables

- [ ] `dashboards/rhi_dashboards/class_students.py` defines the selection of students of the Context, with and without the Student variable, and the six token panels of its table, and defines no dashboard.
- [ ] `tests/unit/dashboards/test_class_tokens.py` covers the selection, the queries and the panels.

## Acceptance criteria

- [ ] `tests/unit/dashboards/test_class_tokens.py` checks that every token query selects alias=~"$student" together with both fixed exclusions, and that the selection without the variable has the exclusions and no $student.
- [ ] `tests/unit/dashboards/test_class_tokens.py` checks that every token query is built from rules.session_increment over any pool's session, summed by alias, that the minute bars read a range query of minimum step 1m with the subquery [59s:5s], and that the bar gauges and the cache share hold the filtering comparisons and the zero of the Context.
- [ ] `tests/unit/dashboards/test_class_tokens.py` checks that the stat, the two bar gauges and the gauge are instant queries, that the bar gauges sort by alias, and that no query names the counted tokens or the CloudWatch data source.
- [ ] `tests/unit/dashboards/test_class_tokens.py` builds a dashboard of the module's panels for the example configuration, and the repository's dashboard check finds no violation in it.
- [ ] `uv run --locked pytest tests/unit/dashboards` passes, with the module absent from the dashboards the build discovers.

## References

- `docs/design/system-design.md`, sections 4.7, 6.2, 6.6 and 7.2
- `dashboards/rhi_dashboards/rules.py`
- `dashboards/rhi_dashboards/check.py`
- `dashboards/rhi_dashboards/students.py`
