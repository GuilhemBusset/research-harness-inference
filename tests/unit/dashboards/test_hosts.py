"""The Hosts dashboard, built from the example configuration (agent hosts, section 7)."""

from __future__ import annotations

import dataclasses
import json
import re
import runpy
from pathlib import Path
from typing import Any

from rhi import config as rhi_config
from rhi_common import host_metrics as hm
from rhi_common.host_settings import OLDEST_INSTANCE_ALARM
from rhi_common.remote_write import Series
from rhi_dashboards import build, check, hosts, rules
from rhi_hosts.metrics import sweeper_series
from rhi_issuer.host_enrol import Attempt, Outcome
from rhi_issuer.host_metrics import attempt_series

EXAMPLE = rhi_config.load({"RHI_CONFIG": "example"})
# Each panel, by the start of its title, and the series it queries.
PANELS = {
    "Hosts": {hm.HOSTS},
    "vCPUs": {hm.VCPUS_IN_USE, hm.VCPUS_CAP},
    "Seats": {hm.SEATS},
    "Launches and refusals": {hm.LAUNCHES, hm.REFUSALS},
    "Connections": {hm.CONNECTIONS},
    "Launch to ready": {hm.LAUNCH_TO_READY, hm.ENROLMENT},
    "Failures": {hm.FAILED_STARTS, hm.ENROLMENT_ATTEMPTS},
    "Sweeper": {hm.LAST_COMPLETED_RUN, hm.INCOMPLETE_RUNS},
    "Oldest instance": {hm.OLDEST_INSTANCE_AGE},
    "Counts and rows": {hm.COUNT_DIFFERENCE},
    "Students": {hm.STUDENT_HOSTS},
}
COUNTERS = {hm.LAUNCHES, hm.REFUSALS, hm.CONNECTIONS, hm.FAILED_STARTS, hm.ENROLMENT_ATTEMPTS, hm.INCOMPLETE_RUNS}
# The labels a query may group, match or name a series by: the series' own, and the pool `rules.increase` adds.
LABELS = {label for spec in hm.SPECS.values() for label in spec.labels} - {hm.PROCESS_LABEL} | {rules.POOL}
LEGEND_LABEL = re.compile(r"\{\{\s*(\w+)\s*\}\}")
# How far back Prometheus reads a series' last sample at an instant, in milliseconds.
LOOKBACK = 300_000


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
    # Students also reads the time of the latest read of the hosts table, from rhi_hosts_hosts.
    assert found == PANELS | {"Students": {hm.STUDENT_HOSTS, hm.HOSTS}}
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
                # histogram_quantile, quantile, quantile_over_time: every percentile PromQL has.
                assert not any("quantile" in call.function for call in read.calls), target["expr"]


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


def test_each_host_made_ready_is_one_point_even_two_in_one_step() -> None:
    # Two medium hosts made ready ten seconds apart, inside one step of any graph.
    counters, samples = hm.Counters(), []
    for made_ready, created, launched in ((1210, 1060, 1120), (1220, 1120, 1150)):
        attempt = Attempt(Outcome.ENROLLED, size="medium", created_at=created, launch_time=launched, enrolled_at=made_ready)
        samples += attempt_series(attempt, counters, made_ready * 1000)
    (panel,) = [one for one in panels() if one["title"] == "Launch to ready"]
    shown: dict[str, list[float]] = {}
    for target in prometheus(panel):
        read = check._read(target["expr"])
        # An instant query of the series over the range is answered with every sample, at its own time.
        (selector,) = read.selectors
        assert target["instant"] and not read.calls and selector.window == "$__range", target["expr"]
        assert (selector.start, selector.end) == (0, len(read.tokens)) and not selector.matchers, target["expr"]
        shown[selector.name] = [value for one in samples if one.name == selector.name for value, _ in one.samples]
    assert shown == {hm.LAUNCH_TO_READY: [150, 100], hm.ENROLMENT: [90, 70]}


def students_at(series: list[Series], at: int) -> dict[tuple[str, str], float]:
    """The Students query, evaluated at `at` (milliseconds) on the series the sweeper sent."""
    (panel,) = [one for one in panels() if one["title"] == "Students"]
    (target,) = panel["targets"]
    student, hosts_ = re.escape(hm.STUDENT_HOSTS), re.escape(hm.HOSTS)
    assert target["instant"]
    assert re.fullmatch(
        rf"sum by \(alias, size\) \({student} and on\(alias, size\) "
        rf"\(timestamp\({student}\) >= on\(\) group_left\(\) max\(timestamp\({hosts_}\)\)\)\)",
        target["expr"],
    ), target["expr"]
    # Each series' last sample within the lookback, and the time of the newest of rhi_hosts_hosts.
    latest: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[float, int]] = {}
    for one in series:
        for value, time in one.samples:
            if at - LOOKBACK < time <= at:
                latest[one.name, one.labels] = (value, time)
    newest = max(time for (name, _), (_, time) in latest.items() if name == hm.HOSTS)
    shown: dict[tuple[str, str], float] = {}
    for (name, labels), (value, time) in latest.items():
        if name == hm.STUDENT_HOSTS and time >= newest:
            key = (dict(labels)["alias"], dict(labels)["size"])
            shown[key] = shown.get(key, 0) + value
    return shown


def test_students_shows_the_hosts_of_the_latest_read_of_the_hosts_table() -> None:
    sweeper = runpy.run_path(str(Path(__file__).parents[1] / "hosts" / "test_metrics.py"))
    run, start = sweeper["a_run"](), sweeper["MS"]
    counters, sent = hm.Counters(), []

    def sweep(offset: int, run: Any) -> int:
        at = start + offset * 1000
        moved = dataclasses.replace(run, inputs=dataclasses.replace(run.inputs, now=run.inputs.now + offset))
        sent.extend(sweeper_series(moved, counters, at, seat_numbers=(1, 2)))
        return at

    at = sweep(0, run)
    assert students_at(sent, at) == {("otter", "small"): 2, ("otter", "medium"): 1, ("heron", "small"): 1}
    # A read of the hosts table that finds no host leaves the table empty...
    at = sweep(60, dataclasses.replace(run, inputs=dataclasses.replace(run.inputs, rows=())))
    assert students_at(sent, at) == {}
    # ...and a run whose read of the hosts table was incomplete leaves the latest complete read's.
    sweep(120, run)
    incomplete = sweeper["a_run"](dataclasses.replace(sweeper["COMPLETE"], hosts_table=False))
    assert students_at(sent, sweep(180, incomplete)) == students_at(sent, start + 120_000) != {}
