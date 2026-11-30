"""The token panels of Class live (system design, sections 4.7, 6.2 and 7.2).

The tests read the panels and the selection of students they share.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from grafana_foundation_sdk.builders import dashboard as dashboard_builders

from rhi import config as rhi_config
from rhi_dashboards import build, check, class_students, rules
from rhi_gateway import metrics

OUTPUT, INPUT, CACHED = metrics.OUTPUT_TOKENS, metrics.INPUT_TOKENS, metrics.CACHED_INPUT_TOKENS
VARIABLE = 'alias=~"$student"'
EXCLUSIONS = ('alias!=""', 'alias!~"canary|spike-[1-9][0-9]*"')
STUDENT_SELECTOR = re.compile(r"rhi_gateway_student_\w+\{([^}]*)\}")


def built() -> build.Built:
    """A dashboard of the module's panels alone."""
    board = dashboard_builders.Dashboard("Class tokens").uid("class-tokens")
    for panel in class_students.token_panels():
        board.with_panel(panel)
    return build.Built(class_students.__name__, board.build(), class_students.METRICS)


def panels() -> list[dict[str, Any]]:
    return built().document()["panels"]


def target(panel: dict[str, Any]) -> dict[str, Any]:
    (one,) = panel["targets"]
    return one


# What the Context writes, from the repository's helpers, for each family.
def contribution(family: str, previous: rules.Previous) -> str:
    series = class_students.selection(family + "_total")
    return f"sum by (alias) ({rules.session_increment(series, previous, rules.ANY_POOL)})"


def total(family: str) -> str:
    return f"({rules.over_sessions(lambda previous: contribution(family, previous))})"


def minute(family: str) -> str:
    return f"sum_over_time(({contribution(family, rules.a_step_before)})[59s:5s]) > 0"


def test_every_token_query_selects_the_chosen_students_and_never_automation() -> None:
    for panel in panels():
        found = STUDENT_SELECTOR.findall(target(panel)["expr"])
        assert found
        for matchers in found:
            assert VARIABLE in matchers
            assert all(exclusion in matchers for exclusion in EXCLUSIONS)
    unchosen = class_students.selection(OUTPUT + "_total", variable=False)
    assert all(exclusion in unchosen for exclusion in EXCLUSIONS)
    assert "$student" not in unchosen
    # PromQL anchors a regex matcher: automation's aliases match it, a student's never does.
    for alias, automation in (("canary", True), ("spike-12", True), ("spike-0", False), ("ada", False)):
        assert bool(re.fullmatch(class_students.AUTOMATION, alias)) is automation


def test_tokens_are_counted_per_sample_in_any_session_by_alias() -> None:
    stat, output_minutes, input_minutes, output_bars, input_bars, cache = panels()
    expected = {
        id(stat): f"sum({total(OUTPUT)}) or vector(0)",
        id(output_minutes): minute(OUTPUT),
        id(input_minutes): minute(INPUT),
        # The comparison filters the whole total, every branch of its `or`.
        id(output_bars): f"{total(OUTPUT)} > 0",
        id(input_bars): f"{total(INPUT)} > 0",
        id(cache): f"(sum({total(CACHED)}) or vector(0)) / (sum({total(INPUT)}) > 0)",
    }
    for panel in (stat, output_minutes, input_minutes, output_bars, input_bars, cache):
        expression = target(panel)["expr"]
        assert expression == expected[id(panel)]
        assert " bool " not in expression
        # Nothing of a student's is read except as its per-sample increment, summed by alias.
        rest = expression
        for family in (OUTPUT, INPUT, CACHED):
            for previous in rules.PREVIOUS:
                rest = rest.replace(contribution(family, previous), "")
        assert "rhi_gateway_student" not in rest
    for panel in (output_minutes, input_minutes):
        assert not target(panel).get("instant")
        assert target(panel)["range"] is True
        assert target(panel)["interval"] == "1m"
        assert panel["maxDataPoints"] == 2048
        assert panel["fieldConfig"]["defaults"]["custom"]["drawStyle"] == "bars"
        assert panel["fieldConfig"]["defaults"]["custom"]["stacking"]["mode"] == "normal"


def test_one_value_panels_are_instant_and_bars_are_by_alias() -> None:
    found = panels()
    assert [panel["type"] for panel in found] == ["stat", "timeseries", "timeseries", "bargauge", "bargauge", "gauge"]
    for panel in (found[0], found[3], found[4], found[5]):
        assert target(panel)["instant"] is True
    for panel in found[3:5]:
        assert target(panel)["format"] == "table"
        steps = [step["id"] for step in panel["transformations"]]
        assert steps.index("sortBy") < steps.index("rowsToFields")
        (by,) = [step for step in panel["transformations"] if step["id"] == "sortBy"]
        assert [one["field"] for one in by["options"]["sort"]] == ["alias"]
        assert panel["options"]["orientation"] == "horizontal"
        # A lone bar still names its student: Grafana hides it unless the display name is set.
        assert panel["fieldConfig"]["defaults"]["displayName"] == "${__field.name}"
        assert panel["options"].get("namePlacement") != "hidden"
    # Every bar says when a request's tokens are counted.
    assert all(class_students.WHEN_COUNTED in panel["title"] for panel in found[1:5])
    assert found[5]["fieldConfig"]["defaults"]["unit"] == "percentunit"
    text = str(found)
    assert metrics.COUNTED_TOKENS not in text
    assert "cloudwatch" not in text.lower()


@pytest.fixture
def example() -> rhi_config.Config:
    return rhi_config.load({"RHI_CONFIG": "example"})


def test_the_panels_follow_the_rules_and_make_no_dashboard(example: rhi_config.Config) -> None:
    assert check.violations(built().document(), class_students.METRICS, example.pools) == []
    assert not hasattr(class_students, "dashboard")
    assert class_students not in build.modules()
