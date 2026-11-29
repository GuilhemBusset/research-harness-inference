+++
id = "E8-06"
title = "Class live's presence panels: the Student variable, who is here and when each student worked"
labels = ["size:M", "kind:app"]
epic = "E8"
blocked_by = ["E8-03", "E8-05"]
+++

## Context

The Class live dashboard (epic E8) shows which students are working, by alias, and lets the
instructor narrow every student panel to one or more students. This issue adds the presence panels
and the Student variable to `dashboards/rhi_dashboards/class_students.py`, the module E8-05 wrote,
with the selection of students it defines (the fixed exclusions, and `alias=~"$student"`). The
module still defines no `dashboard()`, and `rules.py` and `check.py` do not change.

**What is measured.** A key is issued long before class, so "logged in" is not shown. Two series of
the gateway (`services/gateway/rhi_gateway/metrics.py`): the gauge
`rhi_gateway_student_requests_in_flight` (E8-03), the generations forwarded and not yet ended, and
the counter `rhi_gateway_student_requests_total`, which moves when any request of the student ends.
The counter test is the one `dashboards/rhi_dashboards/inference.py` (`active`) already uses: the
last sample in a window differs from the last in the window before, or there was none before. It
catches a request that began and ended between two scrapes, which the gauge misses; the gauge
catches a generation still streaming, which the counter misses.

With `m` the matchers of the selection, `G` the gauge and `R` the counter:

```
generating = group by (alias) (G{m} > 0)
completed(w) = (last_over_time(R{m}[w]) != last_over_time(R{m}[w] offset w))
               or (last_over_time(R{m}[w]) unless last_over_time(R{m}[w] offset w))
observed(w) = group by (alias) ((max_over_time(G{m}[w]) > 0) or completed(w))
seen     = observed($__range) or on (alias) generating
recent   = observed(5m) or on (alias) generating
active   = recent and on (alias) seen
```

**The panels**, in this order:

| Panel | Visualization | Query | Look |
| --- | --- | --- | --- |
| Students active, last 5 minutes | Stat, instant | `count(active) or vector(0)` | blue, large value |
| Students generating now | Stat, instant | `count(generating) or vector(0)` | green, large value |
| Who's here | Stat, instant, one tile per alias | `((2 * generating) or on (alias) active or on (alias) (0 * seen)) or on () label_replace(vector(0), "alias", "Nobody yet", "__name__", ".*")` | the alias as the tile's text; background grey at 0 (idle), blue at 1 (active), green at 2 (generating); sorted by alias; no limit on tiles |
| Activity through time | Status history, range, one lane per alias | `(2 * generating) or on (alias) recent` | 1 reads "active" in blue, 2 "generating" in green |

The wall is read as a table sorted by alias whose rows become fields, so its tiles are in
alphabetical order. A description on the wall gives the colour key. Its last term gives one grey
tile, "Nobody yet", only while the wall would be empty: `or on ()` drops it as soon as one alias
is there. Grafana 13.0.2's stat panel in name mode shows the field's name and no no-value text, so
an empty wall would otherwise be blank. That tile never reaches the counts or the variable.

Each name above stands for its expression in parentheses: the unions `or on (alias)` and the
intersection `and on (alias)` hold their meaning only when every substituted set is parenthesised.

**The Student variable**: a query variable named `student`, labelled "Student", on the Prometheus
data source (`rules.PROMETHEUS`), whose query is `query_result(seen)` written with the selection
without the variable, and whose regex extracts the alias (`/alias="([^"]+)"/`). Multi-value, with
All, a custom All value of `.+` and All as its initial value, sorted alphabetically, no custom
value, refreshed when the time range changes. So the list holds every student seen in the range,
the one whose first generation is still streaming included. The expanded `query_result(...)` is
written on one line: Grafana 13.0.2 recognises the function by a regular expression that does not
cross a line break. Grafana gives `$__range` to a Prometheus variable's query and evaluates
`query_result` at the range's end.

`METRICS` declares `rhi_gateway_student_requests_in_flight` and `rhi_gateway_student_requests` as
emitted by `services/gateway/rhi_gateway/metrics.py`, beside the token families of E8-05.

## Deliverables

- [ ] `dashboards/rhi_dashboards/class_students.py` defines the populations generating, seen, recent and active of the Context, the Student variable, and the four presence panels of its table, and defines no dashboard.
- [ ] `tests/unit/dashboards/test_class_students.py` covers the populations, the variable and the four panels.

## Acceptance criteria

- [ ] `tests/unit/dashboards/test_class_students.py` checks the populations as the Context writes them, each substituted set in parentheses, the wall's values of 2 from generating, 1 from active and 0 from seen with the "Nobody yet" term last under or on (), and the status history's 2 from generating and 1 from recent.
- [ ] `tests/unit/dashboards/test_class_students.py` checks that every presence query selects alias=~"$student" with both fixed exclusions, and that the variable's query is one line with the exclusions, no $student, the Prometheus data source and a refresh on time-range change.
- [ ] `tests/unit/dashboards/test_class_students.py` checks that the two stats and the wall are instant queries, the status history a range query, the wall sorted by alias with no limit, and that no query reads the CloudWatch data source.
- [ ] `tests/unit/dashboards/test_class_students.py` builds a dashboard of the module's panels and variable for the example configuration, and the repository's dashboard check finds no violation in it.
- [ ] `uv run --locked pytest tests/unit/dashboards` passes, with the module absent from the dashboards the build discovers.

## References

- `docs/design/system-design.md`, sections 5.6, 6.4 and 7.2
- `dashboards/rhi_dashboards/inference.py`
- `dashboards/rhi_dashboards/class_students.py`, written by E8-05
- `services/gateway/rhi_gateway/metrics.py`
