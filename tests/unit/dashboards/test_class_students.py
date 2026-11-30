"""Who is here on Class live (system design, sections 5.6, 6.4 and 7.2).

The tests read the populations, the Student variable and the presence panels.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from grafana_foundation_sdk.builders import dashboard as dashboard_builders

from rhi import config as rhi_config
from rhi_dashboards import build, check, class_students, rules

VARIABLE = 'alias=~"$student"'
EXCLUSIONS = ('alias!=""', 'alias!~"canary|spike-[1-9][0-9]*"')
STUDENT_SELECTOR = re.compile(r"rhi_gateway_student_\w+\{([^}]*)\}")
NOBODY = 'label_replace(vector(0), "alias", "Nobody yet", "__name__", ".*")'


def built() -> build.Built:
    """A dashboard of the module's presence panels and its Student variable alone."""
    board = dashboard_builders.Dashboard("Class presence").uid("class-presence")
    board.with_variable(class_students.student_variable())
    for panel in class_students.presence_panels():
        board.with_panel(panel)
    return build.Built(class_students.__name__, board.build(), class_students.METRICS)


def target(panel: dict[str, Any]) -> dict[str, Any]:
    (one,) = panel["targets"]
    return one


# The Context's populations, written from its formulas: `m` the matchers, every name in parentheses.
def matchers(variable: bool) -> str:
    return f'{EXCLUSIONS[0]}, {EXCLUSIONS[1]}, {VARIABLE}' if variable else ", ".join(EXCLUSIONS)


def generating(variable: bool = True) -> str:
    return f"group by (alias) (rhi_gateway_student_requests_in_flight{{{matchers(variable)}}} > 0)"


def completed(w: str, variable: bool) -> str:
    r = f"rhi_gateway_student_requests_total{{{matchers(variable)}}}"
    return (
        f"(last_over_time({r}[{w}]) != last_over_time({r}[{w}] offset {w}))"
        f" or (last_over_time({r}[{w}]) unless last_over_time({r}[{w}] offset {w}))"
    )


def observed(w: str, variable: bool) -> str:
    g = f"rhi_gateway_student_requests_in_flight{{{matchers(variable)}}}"
    return f"group by (alias) ((max_over_time({g}[{w}]) > 0) or ({completed(w, variable)}))"


def seen(variable: bool = True) -> str:
    return f"({observed('$__range', variable)}) or on (alias) ({generating(variable)})"


def recent() -> str:
    return f"({observed('5m', True)}) or on (alias) ({generating()})"


def active() -> str:
    return f"({recent()}) and on (alias) ({seen()})"


def test_the_panels_read_the_populations_as_the_context_writes_them() -> None:
    assert class_students.generating() == generating()
    assert class_students.seen() == seen()
    assert class_students.recent() == recent()
    assert class_students.active() == active()
    counts, now, wall, history = built().document()["panels"]
    assert target(counts)["expr"] == f"count(({active()})) or vector(0)"
    assert target(now)["expr"] == f"count(({generating()})) or vector(0)"
    # 2 from generating, 1 from active, 0 from seen; "Nobody yet" last, dropped by `or on ()`.
    students = f"(2 * ({generating()})) or on (alias) ({active()}) or on (alias) (0 * ({seen()}))"
    assert target(wall)["expr"] == f"({students}) or on () {NOBODY}"
    assert target(wall)["expr"].endswith(f" or on () {NOBODY}")
    assert target(history)["expr"] == f"(2 * ({generating()})) or on (alias) ({recent()})"


def test_every_presence_query_selects_the_chosen_students_and_the_variable_every_student() -> None:
    document = built().document()
    for panel in document["panels"]:
        found = STUDENT_SELECTOR.findall(target(panel)["expr"])
        assert found
        for one in found:
            assert VARIABLE in one
            assert all(exclusion in one for exclusion in EXCLUSIONS)
    (variable,) = document["templating"]["list"]
    assert (variable["name"], variable["label"], variable["type"]) == ("student", "Student", "query")
    assert variable["query"] == f"query_result({seen(variable=False)})"
    assert "\n" not in variable["query"]
    assert "$student" not in variable["query"]
    assert all(exclusion in variable["query"] for exclusion in EXCLUSIONS)
    assert variable["datasource"] == {"type": "prometheus", "uid": rules.PROMETHEUS_UID}
    assert variable["refresh"] == 2  # on a change of the time range
    assert variable["regex"] == '/alias="([^"]+)"/'
    assert variable["multi"] is True
    assert variable["includeAll"] is True
    assert variable["allValue"] == ".+"
    assert variable["current"]["value"] == "$__all"
    assert variable["sort"] == 1  # alphabetical
    assert variable["allowCustomValue"] is False


def test_the_counts_and_the_wall_are_instant_and_the_history_a_range() -> None:
    document = built().document()
    counts, now, wall, history = document["panels"]
    assert [panel["type"] for panel in document["panels"]] == ["stat", "stat", "stat", "status-history"]
    for panel in (counts, now, wall):
        assert target(panel)["instant"] is True
    assert not target(history).get("instant")
    assert target(history)["range"] is True
    assert target(wall)["format"] == "table"
    steps = [step["id"] for step in wall["transformations"]]
    assert steps.index("sortBy") < steps.index("rowsToFields")
    (by,) = [step for step in wall["transformations"] if step["id"] == "sortBy"]
    assert [one["field"] for one in by["options"]["sort"]] == ["alias"]
    assert "limit" not in wall["options"]["reduceOptions"]
    assert wall["options"]["textMode"] == "name"
    assert wall["options"]["colorMode"] == "background"
    (states,) = history["fieldConfig"]["defaults"]["mappings"]
    assert {value: (one["text"], one["color"]) for value, one in states["options"].items()} == {
        "1": ("active", "blue"),
        "2": ("generating", "green"),
    }
    assert "cloudwatch" not in str(document).lower()
    assert rules.CLOUDWATCH_UID not in str(document)


@pytest.fixture
def example() -> rhi_config.Config:
    return rhi_config.load({"RHI_CONFIG": "example"})


def test_the_presence_panels_follow_the_rules_and_make_no_dashboard(example: rhi_config.Config) -> None:
    assert check.violations(built().document(), class_students.METRICS, example.pools) == []
    assert not hasattr(class_students, "dashboard")
    assert class_students not in build.modules()
