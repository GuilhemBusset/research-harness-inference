"""The Hosts dashboard: the agent hosts' series, and the NAT gateway's bytes as an upper bound on
their traffic (agent hosts, section 7).

The three functions of the agent hosts, the sweeper, the hosts API and the host issuer, push their
series to Managed Prometheus (`rhi_common.host_metrics`). The dashboard, "Hosts", shows them:

| Panel | Series | Shows |
| --- | --- | --- |
| Hosts | `rhi_hosts_hosts` | The hosts by size and by state over the range, the legend reading each one's latest and largest |
| vCPUs | `rhi_hosts_vcpus_in_use`, `rhi_hosts_vcpus_cap` | The vCPUs in use against the cap |
| Seats | `rhi_hosts_seats` | The seats free, held and draining |
| Launches and refusals | `rhi_hosts_launches_total`, `rhi_hosts_refusals_total` | The launches by size, and the refusals by cause, over the range |
| Connections | `rhi_hosts_connections_total` | The connections opened, by the host's size, over the range |
| Launch to ready | `rhi_hosts_launch_to_ready_seconds`, `rhi_hosts_enrolment_seconds` | Each host's two durations as points by size; beside it, the longest of each over the range |
| Failures | `rhi_hosts_failed_starts_total`, `rhi_hosts_enrolment_attempts_total` | The failed starts by size, and the enrolment attempts by outcome, over the range |
| Sweeper | `rhi_hosts_sweeper_last_completed_run_seconds`, `rhi_hosts_sweeper_incomplete_runs_total` | The seconds since its last completed run, and its incomplete runs over the range |
| Oldest instance | `rhi_hosts_oldest_instance_age_seconds` | Its age, against the alarm's eight hours and a quarter |
| Counts and rows | `rhi_hosts_count_difference` | The three differences of the sweeper's last run, each 0 when the counts agree with the rows |
| Students | `rhi_hosts_student_hosts` | A table of the hosts each student runs, by alias and size, at the latest read |
| NAT gateway | CloudWatch's `AWS/NATGateway` | The bytes out to and in from the internet: an upper bound on the hosts' traffic |

**A counter is counted over the range** with `rules.increase`, taken for each series and then
summed, so a process that starts again from zero, or a new process of the hosts API or the host
issuer (each with its own `process` label), is counted from its own start. Hosts run outside the
pools' sessions, so none of the helpers that count only during a session applies.

**The two durations are gauges with one sample for each host made ready**, not a histogram: they
are shown as points and as a maximum, never as a percentile. The points are the samples themselves:
one instant query of each series over the dashboard's range (`name[$__range]`), which Prometheus
answers with every sample at its own time, so each host made ready is one point, drawn once, even
when two hosts of one size are made ready in the same step of the graph, and not again for as long
as Prometheus would look back for it. Beside them, the longest of each over the range.

**The Students table shows the latest read of the hosts table.** The sweeper sends a student's
series only for the sizes the student runs, so a series whose hosts have all gone is not sent
again, and Prometheus would go on reading its last sample for as long as it looks back. The table
keeps a sample only when it is as recent as the newest of `rhi_hosts_hosts`, which every read of
the hosts table sends, at the same time and for every size and state: a read that finds no host
leaves the table empty, and a run whose read was incomplete leaves the previous read's.

**The sweeper's last completed run** is the time of that run, in seconds since the epoch; the panel
shows how long ago that is, from the latest sample of the past day, so a sweeper that stopped
shows a growing number rather than none.

**The NAT gateway's bytes** are read from CloudWatch, the namespace `AWS/NATGateway` and its metrics
`BytesOutToDestination` and `BytesInFromDestination`, summed over every NAT gateway a search finds,
as `rhi_dashboards.cost` reads a group's count. No gateway is named: its ID is a resource's
identifier, which nothing here writes, and a gateway that carried traffic in the range has reported
in the past two weeks, which is what a search finds. The gateway carries the pools' image pulls,
the tasks' traffic and every other workload of the VPC, so the figure is an upper bound on what
hosts sent and received, not a measure of it. A parked stage has no NAT gateway: the panel then
shows nothing.

No query names an instance, an address or a key: the series carry none (`rhi_common.host_metrics`).
The Class live dashboard, which is projected, shows nothing of this (agent hosts, section 6.6).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from grafana_foundation_sdk.builders import cloudwatch as cloudwatch_builders
from grafana_foundation_sdk.builders import common as common_builders
from grafana_foundation_sdk.builders import dashboard as dashboard_builders
from grafana_foundation_sdk.builders import stat as stat_builders
from grafana_foundation_sdk.builders import table as table_builders
from grafana_foundation_sdk.builders import timeseries as timeseries_builders
from grafana_foundation_sdk.models import cloudwatch, common, prometheus
from grafana_foundation_sdk.models import dashboard as models

from rhi_common import host_metrics
from rhi_common.host_settings import OLDEST_INSTANCE_ALARM
from rhi_dashboards import rules

if TYPE_CHECKING:
    from collections.abc import Mapping

    from rhi.config import Config

UID = "hosts"
TITLE = "Hosts"

HOST_METRICS = "services/common/rhi_common/host_metrics.py"
# Every series of hosts the dashboard queries: all of `rhi_common.host_metrics`.
SERIES = (
    host_metrics.HOSTS,
    host_metrics.STUDENT_HOSTS,
    host_metrics.VCPUS_IN_USE,
    host_metrics.VCPUS_CAP,
    host_metrics.SEATS,
    host_metrics.OLDEST_INSTANCE_AGE,
    host_metrics.COUNT_DIFFERENCE,
    host_metrics.LAST_COMPLETED_RUN,
    host_metrics.INCOMPLETE_RUNS,
    host_metrics.FAILED_STARTS,
    host_metrics.LAUNCHES,
    host_metrics.REFUSALS,
    host_metrics.CONNECTIONS,
    host_metrics.LAUNCH_TO_READY,
    host_metrics.ENROLMENT,
    host_metrics.ENROLMENT_ATTEMPTS,
)
METRICS: tuple[rules.Declared, ...] = tuple(rules.EmittedBy(name, HOST_METRICS) for name in SERIES)

# The labels of the series (`rhi_common.host_metrics.SPECS`).
SIZE = "size"
STATE = "state"
CAUSE = "cause"
OUTCOME = "outcome"
COUNT = "count"
ALIAS = host_metrics.ALIAS

# A counter and the durations' points, over the dashboard's range.
RANGE = "$__range"
# How far back the sweeper's last completed run is looked for.
SWEEPER_LOOKBACK = "1d"
# The age of the oldest instance that raises the alarm, in seconds: eight hours and a quarter.
OLDEST_ALARM_SECONDS = OLDEST_INSTANCE_ALARM.total_seconds()

# The NAT gateway's bytes: the namespace, the dimension its metrics are reported under, the two
# metrics, the period they are summed over and the data source's own region, the endpoint's.
NAT_GATEWAY = "AWS/NATGateway"
NAT_DIMENSION = "NatGatewayId"
BYTES_OUT = "BytesOutToDestination"
BYTES_IN = "BytesInFromDestination"
NAT_PERIOD = 300
OWN_REGION = "default"
# Every NAT gateway's metric of that name, summed: a search names the dimension, never its value.
NAT_BYTES = "SUM(SEARCH('{{{namespace},{dimension}}} MetricName=\"{metric}\"', 'Sum', {period}))"
NAT_TITLE = "NAT gateway bytes: an upper bound on the hosts' traffic, not a measure of it"
NAT_DESCRIPTION = (
    "The bytes every NAT gateway of the stage sent to and received from the internet, from "
    f"CloudWatch's {NAT_GATEWAY}. The gateway carries the hosts' traffic with the pools' image pulls, "
    "the tasks' traffic and every other workload of the VPC, so this is an upper bound on what the "
    "hosts sent and received, not a measure of it. A parked stage has no NAT gateway, and this panel "
    "then shows nothing."
)

# The dashboard opens on half a day, the longest a host lives and some.
DEFAULT_RANGE = "now-12h"
REFRESH = "1m"
HALF, THIRD, QUARTER = 12, 8, 6


def _graph(title: str, description: str, unit: str = "short") -> timeseries_builders.Panel:
    """A graph of Prometheus queries whose legend reads each series' latest and largest value."""
    legend = (
        common_builders.VizLegendOptions()
        .show_legend(True)
        .display_mode(common.LegendDisplayMode.TABLE)
        .calcs(["lastNotNull", "max"])
    )
    return (
        timeseries_builders.Panel()
        .title(title)
        .description(description)
        .datasource(rules.PROMETHEUS)
        .unit(unit)
        .legend(legend)
    )


def _now(title: str, description: str) -> stat_builders.Panel:
    """Numbers read at the range's end, each by its name."""
    return (
        stat_builders.Panel()
        .title(title)
        .description(description)
        .datasource(rules.PROMETHEUS)
        .text_mode(common.BigValueTextMode.VALUE_AND_NAME)
        .graph_mode(common.BigValueGraphMode.NONE)
        .reduce_options(common_builders.ReduceDataOptions().calcs(["lastNotNull"]))
    )


def _with[P: (timeseries_builders.Panel, stat_builders.Panel)](
    panel: P, queries: Mapping[str, str], *, instant: bool = False
) -> P:
    """Adds the queries, `queries` mapping each legend to its expression."""
    for index, (legend, expression) in enumerate(queries.items()):
        panel.with_target(rules.query(expression, legend, chr(ord("A") + index), instant=instant))
    return panel


def _unit(unit: str) -> list[models.DynamicConfigValue]:
    return [models.DynamicConfigValue(id_val="unit", value=unit)]


def hosts_panel() -> timeseries_builders.Panel:
    description = "The hosts by size and by state, from the sweeper's runs; the legend reads each one now and at most."
    expression = f"sum by ({SIZE}, {STATE}) ({host_metrics.HOSTS})"
    return _with(_graph("Hosts", description), {f"{{{{{SIZE}}}}} {{{{{STATE}}}}}": expression})


def vcpus_panel() -> timeseries_builders.Panel:
    description = "The vCPUs the class's hosts hold, against the class's cap, from the sweeper's runs."
    queries = {"in use": f"max({host_metrics.VCPUS_IN_USE})", "cap": f"max({host_metrics.VCPUS_CAP})"}
    return _with(_graph("vCPUs", description), queries)


def seats_panel() -> timeseries_builders.Panel:
    description = "The seats free, held and draining, from the sweeper's runs."
    return _with(_graph("Seats", description), {f"{{{{{STATE}}}}}": f"sum by ({STATE}) ({host_metrics.SEATS})"})


def launches_panel() -> stat_builders.Panel:
    description = (
        "The hosts launched, by size, and the launches refused, by cause, over the dashboard's range: "
        "each series counted on its own, then summed over every process of the hosts API."
    )
    queries = {
        f"launched {{{{{SIZE}}}}}": rules.increase(host_metrics.LAUNCHES, window=RANGE, by=(SIZE,)),
        f"refused {{{{{CAUSE}}}}}": rules.increase(host_metrics.REFUSALS, window=RANGE, by=(CAUSE,)),
    }
    return _with(_now("Launches and refusals, dashboard's range", description), queries, instant=True).decimals(0)


def connections_panel() -> stat_builders.Panel:
    description = (
        "The connections opened, sessions the hosts API handed over to a student, by the host's size, "
        "over the dashboard's range: each series counted on its own, then summed over every process of the hosts API."
    )
    queries = {f"{{{{{SIZE}}}}}": rules.increase(host_metrics.CONNECTIONS, window=RANGE, by=(SIZE,))}
    return _with(_now("Connections, dashboard's range", description), queries, instant=True).decimals(0)


def launch_to_ready_panel() -> timeseries_builders.Panel:
    description = (
        "Each host made ready over the dashboard's range, as two points by size, at the time it was made "
        "ready: the seconds from its launch to ready, and those of its enrolment."
    )
    # Every sample of the range, each at its own time: one point for each host made ready.
    queries = {
        f"launch to ready {{{{{SIZE}}}}}": f"{host_metrics.LAUNCH_TO_READY}[{RANGE}]",
        f"enrolment {{{{{SIZE}}}}}": f"{host_metrics.ENROLMENT}[{RANGE}]",
    }
    panel = _graph("Launch to ready", description, "s").draw_style(common.GraphDrawStyle.POINTS).point_size(6)
    return _with(panel, queries, instant=True)


def longest_panel() -> stat_builders.Panel:
    description = "The longest launch to ready, and the longest enrolment, of any host made ready over the dashboard's range."
    queries = {
        "launch to ready": f"max(max_over_time({host_metrics.LAUNCH_TO_READY}[{RANGE}]))",
        "enrolment": f"max(max_over_time({host_metrics.ENROLMENT}[{RANGE}]))",
    }
    return _with(_now("Launch to ready, longest over the range", description), queries, instant=True).unit("s")


def failures_panel() -> stat_builders.Panel:
    description = (
        "The hosts that failed to start, by size, and the host issuer's enrolment attempts, by outcome, "
        "over the dashboard's range: each series counted on its own, then summed over every process."
    )
    queries = {
        f"failed start {{{{{SIZE}}}}}": rules.increase(host_metrics.FAILED_STARTS, window=RANGE, by=(SIZE,)),
        f"enrolment {{{{{OUTCOME}}}}}": rules.increase(host_metrics.ENROLMENT_ATTEMPTS, window=RANGE, by=(OUTCOME,)),
    }
    return _with(_now("Failures, dashboard's range", description), queries, instant=True).decimals(0)


def sweeper_panel() -> stat_builders.Panel:
    description = (
        "The seconds since the sweeper's last completed run, from its latest report of the past day, "
        "and its incomplete runs over the dashboard's range."
    )
    queries = {
        "since its last completed run": (
            f"time() - max(last_over_time({host_metrics.LAST_COMPLETED_RUN}[{SWEEPER_LOOKBACK}]))"
        ),
        "incomplete runs": rules.increase(host_metrics.INCOMPLETE_RUNS, window=RANGE),
    }
    panel = _with(_now("Sweeper", description), queries, instant=True).decimals(0)
    return panel.override_by_query("A", _unit("s")).override_by_query("B", _unit("short"))


def oldest_instance_panel() -> timeseries_builders.Panel:
    hours, minutes = divmod(int(OLDEST_ALARM_SECONDS) // 60, 60)
    description = (
        f"The age of the oldest host instance, against the alarm's {hours} hours and {minutes} minutes: "
        "no host lives past eight hours, so a line above it is an instance the sweeper has not ended."
    )
    steps = [models.Threshold(value=None, color="green"), models.Threshold(value=OLDEST_ALARM_SECONDS, color="red")]
    thresholds = dashboard_builders.ThresholdsConfig().mode(models.ThresholdsMode.ABSOLUTE).steps(steps)
    panel = (
        _graph("Oldest instance", description, "s")
        .thresholds(thresholds)
        .thresholds_style(common_builders.GraphThresholdsStyleConfig().mode(common.GraphThresholdsStyleMode.LINE))
    )
    return _with(panel, {"oldest instance": f"max({host_metrics.OLDEST_INSTANCE_AGE})"})


def counts_panel() -> stat_builders.Panel:
    description = (
        "The three differences between the class's and the students' counts and the rows they count, "
        "of the sweeper's last run that read them: each is 0 when the counts agree with the rows."
    )
    queries = {f"{{{{{COUNT}}}}}": f"max by ({COUNT}) ({host_metrics.COUNT_DIFFERENCE})"}
    return _with(_now("Counts and rows", description), queries, instant=True).decimals(0)


def students_panel() -> table_builders.Panel:
    description = "The hosts each student runs, by alias and size, from the sweeper's latest read of the hosts table."
    # A student's sample only when it is of the newest read of the hosts table, which sends every
    # size and state of `rhi_hosts_hosts`: a series whose hosts have gone is not sent again.
    latest_read = f"max(timestamp({host_metrics.HOSTS}))"
    of_latest = f"timestamp({host_metrics.STUDENT_HOSTS}) >= on() group_left() {latest_read}"
    expression = f"sum by ({ALIAS}, {SIZE}) ({host_metrics.STUDENT_HOSTS} and on({ALIAS}, {SIZE}) ({of_latest}))"
    target = rules.query(expression, "hosts", "A", instant=True).format(prometheus.PromQueryFormat.TABLE)
    hidden = {"excludeByName": {"Time": True}, "renameByName": {"Value": "Hosts"}}
    return (
        table_builders.Panel()
        .title("Students")
        .description(description)
        .datasource(rules.PROMETHEUS)
        .with_target(target)
        .with_transformation(models.DataTransformerConfig(id_val="organize", options=hidden))
    )


def nat_query(metric: str, ref_id: str) -> cloudwatch_builders.MetricsQuery:
    """The bytes of every NAT gateway a search finds, of the metric, summed, in the endpoint's region."""
    expression = NAT_BYTES.format(namespace=NAT_GATEWAY, dimension=NAT_DIMENSION, metric=metric, period=NAT_PERIOD)
    return (
        cloudwatch_builders.MetricsQuery()
        .query_mode(cloudwatch.QueryMode.METRICS)
        .metric_query_type(cloudwatch.MetricQueryType.SEARCH)
        .metric_editor_mode(cloudwatch.MetricEditorMode.CODE)
        .expression(expression)
        .id(ref_id.lower())
        .ref_id(ref_id)
        .label(metric)
        # Grafana's CloudWatch backend refuses a query with no statistic, even one of metric math.
        .statistic("Sum")
        .region(OWN_REGION)
        .period(str(NAT_PERIOD))
        .datasource(rules.CLOUDWATCH)
    )


def nat_panel() -> timeseries_builders.Panel:
    return (
        timeseries_builders.Panel()
        .title(NAT_TITLE)
        .description(NAT_DESCRIPTION)
        .datasource(rules.CLOUDWATCH)
        .unit("decbytes")
        .legend(common_builders.VizLegendOptions().show_legend(True))
        .with_target(nat_query(BYTES_OUT, "A"))
        .with_target(nat_query(BYTES_IN, "B"))
    )


def dashboard(config: Config) -> dashboard_builders.Dashboard:
    """The dashboard: the same for every configuration, since hosts belong to no pool."""
    del config
    built = dashboard_builders.Dashboard(TITLE).uid(UID).time(DEFAULT_RANGE, "now").refresh(REFRESH)
    for panel, width in (
        (hosts_panel(), HALF),
        (vcpus_panel(), QUARTER),
        (seats_panel(), QUARTER),
        (launches_panel(), THIRD),
        (connections_panel(), THIRD),
        (failures_panel(), THIRD),
        (launch_to_ready_panel(), 2 * THIRD),
        (longest_panel(), THIRD),
        (sweeper_panel(), QUARTER),
        (oldest_instance_panel(), HALF),
        (counts_panel(), QUARTER),
        (students_panel(), HALF),
        (nat_panel(), HALF),
    ):
        built.with_panel(panel.span(width))
    return built
