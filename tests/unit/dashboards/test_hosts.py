"""The Hosts dashboard, built from the example configuration (agent hosts, section 7)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from rhi import config as rhi_config
from rhi_common import host_metrics as hm
from rhi_common.host_settings import OLDEST_INSTANCE_ALARM
from rhi_dashboards import build, check, hosts, rules

if TYPE_CHECKING:
    from pathlib import Path

EXAMPLE = rhi_config.load({"RHI_CONFIG": "example"})
# Each panel, by the start of its title, and the series it queries.
PANELS = {
    "Hosts": {hm.HOSTS},
    "vCPUs": {hm.VCPUS_IN_USE, hm.VCPUS_CAP},
    "Seats": {hm.SEATS},
    "Launches and refusals": {hm.LAUNCHES, hm.REFUSALS},
    "Launch to ready": {hm.LAUNCH_TO_READY, hm.ENROLMENT},
    "Failures": {hm.FAILED_STARTS, hm.ENROLMENT_ATTEMPTS},
    "Sweeper": {hm.LAST_COMPLETED_RUN, hm.INCOMPLETE_RUNS},
    "Oldest instance": {hm.OLDEST_INSTANCE_AGE},
    "Counts and rows": {hm.COUNT_DIFFERENCE},
    "Students": {hm.STUDENT_HOSTS},
}
COUNTERS = {hm.LAUNCHES, hm.REFUSALS, hm.FAILED_STARTS, hm.ENROLMENT_ATTEMPTS, hm.INCOMPLETE_RUNS}
# The labels a query may group, match or name a series by: the series' own, and the pool `rules.increase` adds.
LABELS = {label for spec in hm.SPECS.values() for label in spec.labels} - {hm.PROCESS_LABEL} | {rules.POOL}
LEGEND_LABEL = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def built() -> build.Built:
    (one,) = [one for one in build.dashboards(EXAMPLE) if one.uid == hosts.UID]
    return one


def panels() -> list[dict[str, Any]]:
    return built().document()["panels"]


def prometheus(panel: dict[str, Any]) -> list[dict[str, Any]]:
    return [one for one in panel["targets"] if one["datasource"]["uid"] == rules.PROMETHEUS_UID]


def selected(panel: dict[str, Any]) -> set[str]:
    return {one.name for target in prometheus(panel) for one in check._read(target["expr"]).selectors}


def nat() -> dict[str, Any]:
    (panel,) = [one for one in panels() if any(t["datasource"]["type"] == "cloudwatch" for t in one["targets"])]
    return panel


def test_the_build_writes_hosts_json_which_follows_the_rules(tmp_path: Path) -> None:
    build.write(EXAMPLE, tmp_path)
    document = json.loads((tmp_path / "hosts.json").read_text(encoding="utf-8"))
    assert (document["uid"], document["title"]) == ("hosts", "Hosts")
    assert check.violations(document, built().metrics, EXAMPLE.pools) == []
    assert all(isinstance(one, rules.EmittedBy) and one.path == hosts.HOST_METRICS for one in hosts.METRICS)


def test_each_series_is_queried_by_its_panel() -> None:
    found = {start: set() for start in PANELS}
    for panel in panels():
        start = next((one for one in sorted(PANELS, key=len, reverse=True) if panel["title"].startswith(one)), None)
        if start is not None:
            found[start] |= selected(panel)
    assert found == PANELS
    assert set().union(*PANELS.values()) == set(hm.SPECS)


def test_counters_are_increased_over_the_range_per_series_then_summed() -> None:
    expressions = [target["expr"] for panel in panels() for target in prometheus(panel)]
    for counter in COUNTERS:
        read = [e for e in expressions if counter in {one.name for one in check._read(e).selectors}]
        assert read, counter
        assert all(re.fullmatch(rf"sum by \([^)]*\) \(increase\({counter}\[\$__range\]\)\)", e) for e in read), read


def test_the_nat_panel_searches_every_gateway_through_cloudwatch_and_says_upper_bound() -> None:
    panel = nat()
    assert "upper bound" in panel["title"]
    assert "upper bound" in panel["description"]
    assert panel["datasource"] == {"type": "cloudwatch", "uid": rules.CLOUDWATCH_UID}
    metrics = set()
    for target in panel["targets"]:
        assert target["datasource"] == {"type": "cloudwatch", "uid": rules.CLOUDWATCH_UID}
        expression = target["expression"]
        match = re.fullmatch(r"SUM\(SEARCH\('\{AWS/NATGateway,NatGatewayId\} MetricName=\"(\w+)\"', 'Sum', \d+\)\)", expression)
        assert match, expression
        assert "NatGatewayId=" not in expression and "nat-" not in json.dumps(target)
        metrics.add(match[1])
    assert metrics == {"BytesOutToDestination", "BytesInFromDestination"}


def test_no_percentile_of_the_two_durations() -> None:
    for panel in panels():
        for target in prometheus(panel):
            read = check._read(target["expr"])
            names = {one.name for one in read.selectors}
            if names & {hm.LAUNCH_TO_READY, hm.ENROLMENT}:
                assert not {call.function for call in read.calls} & {"histogram_quantile", "quantile"}, target["expr"]


def test_the_oldest_instance_is_shown_against_the_alarm() -> None:
    (panel,) = [one for one in panels() if one["title"] == "Oldest instance"]
    steps = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert OLDEST_INSTANCE_ALARM.total_seconds() in [step["value"] for step in steps]


def test_no_query_names_an_instance_an_address_or_a_key() -> None:
    for panel in panels():
        for target in prometheus(panel):
            read = check._read(target["expr"])
            labels = {label for one in read.selectors for label, _, _ in one.matchers}
            tokens = read.tokens
            for at, token in enumerate(tokens[:-1]):
                if token in {"by", "without", "on", "ignoring"} and tokens[at + 1] == "(":
                    labels |= set(tokens[at + 2 : tokens.index(")", at) : 2])
            labels |= set(LEGEND_LABEL.findall(target["legendFormat"]))
            assert labels <= LABELS, (panel["title"], labels - LABELS)
    for target in nat()["targets"]:
        assert not target.get("dimensions")
