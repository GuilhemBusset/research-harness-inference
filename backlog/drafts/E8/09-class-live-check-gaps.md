+++
id = "E8-09"
title = "The classroom check of Class live rejects picker options PromQL synthesizes and a metric named like an aggregation operator"
labels = ["size:S", "kind:test"]
epic = 901
+++

## Context

Issue #909 shipped the Class live dashboard with a test of what the class must never see
(`tests/unit/dashboards/test_class_live.py`, its function `unseen`): the built JSON, collapsed
rows, hidden queries and the Student variable included, against a classroom allow-list the test
writes itself. Its examiner raised two findings, filed as #922, and both reproduce on the merged
code. Both are gaps in the test only: the shipped dashboard is clean, and no module under
`dashboards/` changes in this issue.

**The Student picker accepts options PromQL synthesizes.** The built Student variable's query is
`query_result(...)` of a `group by (alias)` over the student series with the fixed exclusions
(`dashboards/rhi_dashboards/class_students.py`, `student_variable`), which can only offer the
alias of a student's series. Each of these branches, added inside the query's last parenthesis
(and the definition's), leaves `unseen` empty:

    or on (alias) count_values by (alias) ("alias", vector(5))
    or on (alias) absent(rhi_gateway_student_requests_total{alias!="",alias!~"canary|spike-[1-9][0-9]*",alias="canary"})

The first offers `5`, a sample value: the test already rejects `count_values("alias", vector(5))`,
but the reader it uses (`check._read` of `dashboards/rhi_dashboards/check.py`) records no call when
`by` or `without` stands between an aggregation's name and its parentheses. The second offers the
excluded alias `canary`: `absent` makes a series from the selector's equality matchers, and the
selector keeps both fixed exclusions.

**The allow-list misses a metric named like an aggregation operator.** Setting the expression of
the first query of the panel "Output tokens a second", in the collapsed row "Machines · mock", to
`sum` leaves `unseen` empty. PromQL reads a bare `sum` as a selector of the metric named `sum`;
the reader skips an aggregation's name that no parenthesis follows.

Suggested directions, the builder decides: the test treats an aggregation operator's name as a
metric when it is followed by neither an opening parenthesis nor `by` or `without`, and as a call
when `by (...)` or `without (...)` comes before its parentheses; the picker rule rejects any branch
of `or`, and any function or aggregation, that can make a series or an `alias` other than a
student series' own under the fixed exclusions. The fix stays in the test: the reader in
`check.py` and the dashboard modules are not changed, and the test still reads its allow-list
from nothing the dashboard declares.

## Deliverables

- [ ] `tests/unit/dashboards/test_class_live.py` rejects a Student variable whose query can offer an option other than the alias of a student series read with the fixed exclusions, the grouped form of count_values and a branch of absent included.
- [ ] `tests/unit/dashboards/test_class_live.py` reads a name PromQL reads as a metric as a metric, the name of an aggregation operator standing alone included, so that such a metric outside the classroom allow-list fails the dashboard.

## Acceptance criteria

- [ ] `tests/unit/dashboards/test_class_live.py` fails the built dashboard once the Student variable's query and definition get the branch `or on (alias) count_values by (alias) ("alias", vector(5))` inside their last parenthesis.
- [ ] `tests/unit/dashboards/test_class_live.py` fails the built dashboard once the Student variable's query and definition get the branch `or on (alias) absent(rhi_gateway_student_requests_total{alias!="",alias!~"canary|spike-[1-9][0-9]*",alias="canary"})` inside their last parenthesis.
- [ ] `tests/unit/dashboards/test_class_live.py` fails the built dashboard once the first query of the panel "Output tokens a second" in the collapsed row "Machines · mock" has the expression `sum`.
- [ ] `uv run --locked pytest tests/unit/dashboards/test_class_live.py` passes, and in it the built dashboard of the example configuration still has nothing the class must never see.
- [ ] `scripts/check.sh fast` exits 0.

## References

- `tests/unit/dashboards/test_class_live.py`
- `dashboards/rhi_dashboards/class_students.py`
- `dashboards/rhi_dashboards/check.py`
- `docs/design/system-design.md`, sections 6.6 and 7.3
