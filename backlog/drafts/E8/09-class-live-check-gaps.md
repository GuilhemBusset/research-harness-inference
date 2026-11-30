+++
id = "E8-09"
title = "The dashboards' reader reads a metric named like an aggregation operator, and the classroom check of Class live rejects picker options PromQL synthesizes"
labels = ["size:S", "kind:test"]
epic = 901
+++

## Context

Issue #909 shipped the Class live dashboard with a test of what the class must never see
(`tests/unit/dashboards/test_class_live.py`, its function `unseen`): the built JSON, collapsed
rows, hidden queries and the Student variable included, against a classroom allow-list the test
writes itself. Its examiner raised two findings, filed as #922, and both reproduce on the merged
code. The shipped dashboards are clean: no dashboard module changes in this issue.

**A metric named like an aggregation operator is not read.** The reader every dashboard's check
uses, `_read` of `dashboards/rhi_dashboards/check.py`, skips an aggregation's name (`sum`,
`count`, `max` and the others of its `_AGGREGATIONS`) that no parenthesis follows. PromQL reads a
bare `sum` as a selector of the metric named `sum`. So setting the expression of the first query
of the panel "Output tokens a second", in the collapsed row "Machines · mock", to `sum` leaves
`unseen` empty, and the repository's own check, `check.violations`, reports nothing either for a
dashboard whose only query is `sum` and that declares no metric. The fix is in the reader: a name
that is followed by neither an opening parenthesis nor `by` or `without` is a metric, whatever
its name. The tests that read expressions with it (`test_class_live.py`, `test_fleet.py`,
`test_objectives.py`) then read the same.

**The Student picker accepts options PromQL synthesizes.** The built Student variable's query is
`query_result(...)` of a `group by (alias)` over the student series with the fixed exclusions
(`dashboards/rhi_dashboards/class_students.py`, `student_variable`), which can only offer the
alias of a student's series. Each of these branches, added inside the query's last parenthesis
(and the definition's), leaves `unseen` empty:

    or on (alias) count_values by (alias) ("alias", vector(5))
    or on (alias) absent(rhi_gateway_student_requests_total{alias!="",alias!~"canary|spike-[1-9][0-9]*",alias="canary"})

The first offers `5`, a sample value: the test already rejects `count_values("alias", vector(5))`,
but the reader records no call when `by` or `without` stands between an aggregation's name and
its parentheses. The second offers the excluded alias `canary`: `absent` makes a series from the
selector's equality matchers, and the selector keeps both fixed exclusions. This rule stays in the
test. Suggested directions, the builder decides: the reader records `count_values by (...) (...)`
as a call of count_values, as it does `count_values(...)`, or the test finds the grouped form
itself; the picker rule rejects any branch of `or`, and any function or aggregation, that can make
a series or an `alias` other than a student series' own under the fixed exclusions. The test still
reads its allow-list from nothing the dashboard declares.

## Deliverables

- [ ] `dashboards/rhi_dashboards/check.py` reads a name that is followed by neither an opening parenthesis nor by or without as a metric, the name of an aggregation operator included, and `tests/unit/dashboards/test_build.py` shows it.
- [ ] `tests/unit/dashboards/test_class_live.py` rejects a Student variable whose query can offer an option other than the alias of a student series read with the fixed exclusions, the grouped form of count_values and a branch of absent included.

## Acceptance criteria

- [ ] `tests/unit/dashboards/test_build.py` shows that `check.violations` reports the rule undeclared for a dashboard whose one query is `sum` and that declares no metric, and `test_every_dashboard_follows_the_rules` still passes.
- [ ] `tests/unit/dashboards/test_class_live.py` fails the built dashboard once the first query of the panel "Output tokens a second" in the collapsed row "Machines · mock" has the expression `sum`.
- [ ] `tests/unit/dashboards/test_class_live.py` fails the built dashboard once the Student variable's query and definition get the branch `or on (alias) count_values by (alias) ("alias", vector(5))` inside their last parenthesis.
- [ ] `tests/unit/dashboards/test_class_live.py` fails the built dashboard once the Student variable's query and definition get the branch `or on (alias) absent(rhi_gateway_student_requests_total{alias!="",alias!~"canary|spike-[1-9][0-9]*",alias="canary"})` inside their last parenthesis.
- [ ] `uv run --locked pytest tests/unit/dashboards` passes, and in it every built dashboard of the example configuration still follows the rules and Class live still has nothing the class must never see.
- [ ] `scripts/check.sh fast` exits 0.

## References

- `dashboards/rhi_dashboards/check.py`
- `tests/unit/dashboards/test_build.py`
- `tests/unit/dashboards/test_class_live.py`
- `dashboards/rhi_dashboards/class_students.py`
- `docs/design/system-design.md`, sections 6.6, 7.2 and 7.3
