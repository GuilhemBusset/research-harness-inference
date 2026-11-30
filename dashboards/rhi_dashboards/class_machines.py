"""The machine panels of the Class live dashboard: how each pool's machines are booked and used.

The class sees how the machines are allocated and what they do (system design, section 7.3): one
stat for the whole fleet, and the panels of one row for each pool of the configuration. This module
defines no dashboard; the Class live module assembles its panels with the others.

**A machine is named by its `machine` label**, the SHA-256 digest of the instance's ID that the
node's collector writes, never by the `instance` label, which is text AWS produced and is shown to
no student. Every machine query of a pool selects the pool and `machine=~"[0-9a-f]{64}"`, groups by
pool and machine, and only then adds the label shown, `machine4`, the digest's first four
characters. Two machines whose digests share them stay two series: the grouping keeps `machine`.
No panel names a student: the gateway cannot know which instance serves one (section 5.5).

**Every machine panel follows the rule of a pool with no instance** (section 7.2,
`rules.engine_timeseries`), the GPU's panels too: each query is kept by `rules.serving`, and the
panel adds the query of each state of the pool, whose zero reads "no session" or "waiting for
capacity". A gauge and a bar gauge show one value: all their queries, the states' included, are
instant ones. A status history and a graph read the range.

**A GPU's numbers** are first taken once for each GPU (`max by (pool, machine, gpu)`), then averaged
over the machine's GPUs for a ratio and summed for watts. A pool whose engine is the mock has no
GPU, so its row has no DCGM panel. GPU memory used is not shown: the engine allocates most of it at
start, so its line is flat; the KV cache in use is the memory number that moves.

| Panel | Visualization | Query of each machine |
| --- | --- | --- |
| Allocation | Graph, stepped lines | The scaler's four gauges of the pool, not by machine |
| GPU compute busy | Gauge, one dial per machine | The mean of `DCGM_FI_DEV_GPU_UTIL_RATIO` over its GPUs |
| Memory bandwidth busy | Gauge, one dial per machine | The mean of `DCGM_FI_DEV_MEMORY_UTIL_RATIO` over its GPUs |
| KV cache in use | Bar gauge, horizontal | The engine's cache usage |
| GPU compute busy through time | Status history, one lane per machine | As GPU compute busy |
| Output tokens a second, by machine | Graph, stacked areas | The engine's output tokens, a rate per series summed per machine |
| Streams running and waiting | Graph, stepped lines | The engine's running and waiting requests |
| Board power | Graph | The sum of `DCGM_FI_DEV_BOARD_POWER_WATTS` over its GPUs |
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from grafana_foundation_sdk.builders import bargauge as bargauge_builders
from grafana_foundation_sdk.builders import common as common_builders
from grafana_foundation_sdk.builders import dashboard as dashboard_builders
from grafana_foundation_sdk.builders import gauge as gauge_builders
from grafana_foundation_sdk.builders import stat as stat_builders
from grafana_foundation_sdk.builders import statushistory as statushistory_builders
from grafana_foundation_sdk.builders import timeseries as timeseries_builders
from grafana_foundation_sdk.models import common
from grafana_foundation_sdk.models import dashboard as models

from rhi_common.engine_metrics import MOCK, Quantity
from rhi_dashboards import rules

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from grafana_foundation_sdk.cog import builder as cogbuilder

    from rhi.config import Config
    from rhi_common.pool_config import Pool

SCALER = "services/scaler/rhi_scaler/metrics.py"
COUNTERS = "services/engine/dcgm/counters.csv"

# The scaler's gauges of a pool's instances, beside the two `rules` holds.
REQUESTED = "rhi_scaler_instances_requested"
WAITING = "rhi_scaler_instances_waiting"
STARTING = "rhi_scaler_instances_starting"

# The DCGM exporter's fields, by the names of its counters file.
COMPUTE = "DCGM_FI_DEV_GPU_UTIL_RATIO"
MEMORY_BANDWIDTH = "DCGM_FI_DEV_MEMORY_UTIL_RATIO"
POWER = "DCGM_FI_DEV_BOARD_POWER_WATTS"

METRICS: tuple[rules.Declared, ...] = (
    *(
        rules.FromEngineTable(quantity)
        for quantity in (
            Quantity.CACHE_USAGE,
            Quantity.OUTPUT_TOKENS,
            Quantity.RUNNING_REQUESTS,
            Quantity.WAITING_REQUESTS,
        )
    ),
    *(rules.EmittedBy(name, COUNTERS) for name in (COMPUTE, MEMORY_BANDWIDTH, POWER)),
    *(rules.EmittedBy(name, SCALER) for name in (REQUESTED, WAITING, STARTING)),
)

# The machine's label, the digest of the instance's ID, and the label shown, its first four characters.
MACHINE = "machine"
MACHINE_DIGEST = "[0-9a-f]{64}"
MACHINE4 = "machine4"
GPU = "gpu"
MACHINE_LEGEND = f"Machine {{{{{MACHINE4}}}}}"
# The same name as a field's display name. A gauge or a bar gauge drops the name of a lone value
# unless the panel names its fields, so with one machine serving its dial would show no machine.
MACHINE_NAME = f"Machine ${{__field.labels.{MACHINE4}}}"

FLEET_TITLE = "Machines in service / booked"
ALLOCATION_TITLE = "Allocation"
COMPUTE_TITLE = "GPU compute busy"
MEMORY_BANDWIDTH_TITLE = "Memory bandwidth busy"
CACHE_TITLE = "KV cache in use"
COMPUTE_HISTORY_TITLE = "GPU compute busy through time"
OUTPUT_TITLE = "Output tokens a second, by machine"
STREAMS_TITLE = "Streams running and waiting"
POWER_TITLE = "Board power"
# The panels a pool with no GPU leaves out.
DCGM_TITLES = (COMPUTE_TITLE, MEMORY_BANDWIDTH_TITLE, COMPUTE_HISTORY_TITLE, POWER_TITLE)

# The fleet stat's two values: each legend, and its colour.
IN_SERVICE_LEGEND = "in service"
BOOKED_LEGEND = "booked"
GREEN = "green"
WHITE = "white"
# The allocation's four gauges, in order: legend, colour and whether the line is dashed.
ALLOCATION = {
    REQUESTED: ("requested", WHITE, True),
    WAITING: ("waiting for capacity", "orange", False),
    STARTING: ("starting", "blue", False),
    rules.IN_SERVICE: ("in service", GREEN, False),
}
# How busy a GPU is: grey under a tenth, blue from it, green from 0.6.
BUSY_STEPS = ((None, "gray"), (0.1, "blue"), (0.6, GREEN))
DASHED = {"fill": "dash", "dash": [10, 10]}


def _ref(index: int) -> str:
    return chr(ord("A") + index)


def _color(color: str) -> models.DynamicConfigValue:
    return models.DynamicConfigValue(id_val="color", value={"mode": "fixed", "fixedColor": color})


def _dashed() -> models.DynamicConfigValue:
    return models.DynamicConfigValue(id_val="custom.lineStyle", value=DASHED)


def _pools(config: Config) -> str:
    return "|".join(pool.name for pool in config.pools)


def fleet_stat(config: Config) -> stat_builders.Panel:
    """The machines in service while their pool's session is active, and those booked.

    Both are counted over the configuration's pools, now.
    """
    pools = {rules.POOL: _pools(config)}
    in_service = rules.selector(rules.IN_SERVICE, matching=pools)
    active = rules.selector(rules.SESSION_ACTIVE, matching=pools)
    requested = rules.selector(REQUESTED, matching=pools)
    values = (
        (IN_SERVICE_LEGEND, f"sum({in_service} and on ({rules.POOL}) ({active} == 1)) or vector(0)", GREEN),
        (BOOKED_LEGEND, f"sum({requested}) or vector(0)", WHITE),
    )
    panel = (
        stat_builders.Panel()
        .title(FLEET_TITLE)
        .datasource(rules.PROMETHEUS)
        .reduce_options(common_builders.ReduceDataOptions().calcs(["lastNotNull"]))
        .text_mode(common.BigValueTextMode.VALUE_AND_NAME)
        .color_mode(common.BigValueColorMode.VALUE)
        .graph_mode(common.BigValueGraphMode.NONE)
        .unit("short")
        .decimals(0)
    )
    for index, (legend, expression, color) in enumerate(values):
        panel.with_target(rules.query(expression, legend, _ref(index), instant=True))
        panel.override_by_query(_ref(index), [_color(color)])
    return panel


def allocation(pool: Pool) -> timeseries_builders.Panel:
    """The scaler's four gauges of the pool over the range: requested, waiting for capacity, starting, in service."""
    panel = (
        timeseries_builders.Panel()
        .title(ALLOCATION_TITLE)
        .datasource(rules.PROMETHEUS)
        .legend(common_builders.VizLegendOptions().show_legend(True))
        .line_interpolation(common.LineInterpolation.STEP_AFTER)
        .stacking(common_builders.StackingConfig().mode(common.StackingMode.NONE))
        .unit("short")
        .decimals(0)
        .min(0)
    )
    for index, (metric, (legend, color, dashed)) in enumerate(ALLOCATION.items()):
        panel.with_target(rules.query(rules.selector(metric, {rules.POOL: pool.name}), legend, _ref(index)))
        panel.override_by_query(_ref(index), [_color(color), *([_dashed()] if dashed else [])])
    return panel


def machine_selector(pool: Pool, metric: str, matchers: Mapping[str, str] | None = None) -> str:
    """The metric's series of the pool's machines, those named by their digest."""
    return rules.selector(metric, matchers or {rules.POOL: pool.name}, matching={MACHINE: MACHINE_DIGEST})


def labelled(grouped: str) -> str:
    """An expression grouped by pool and machine, with the label shown: the digest's first four characters."""
    return f'label_replace({grouped}, "{MACHINE4}", "$1", "{MACHINE}", "^([0-9a-f]{{4}}).*$")'


def _by_machine(aggregation: str, expression: str) -> str:
    return f"{aggregation} by ({rules.POOL}, {MACHINE}) ({expression})"


def _per_gpu(pool: Pool, field: str, aggregation: str) -> str:
    """The DCGM field taken once for each GPU, then averaged or summed over the machine's GPUs."""
    per_gpu = f"max by ({rules.POOL}, {MACHINE}, {GPU}) ({machine_selector(pool, field)})"
    return _by_machine(aggregation, per_gpu)


def _engine(pool: Pool, quantity: Quantity) -> str:
    return machine_selector(pool, rules.engine_series(pool, quantity), rules.engine_matchers(pool, quantity))


def compute_busy(pool: Pool) -> str:
    return _per_gpu(pool, COMPUTE, "avg")


def memory_bandwidth_busy(pool: Pool) -> str:
    return _per_gpu(pool, MEMORY_BANDWIDTH, "avg")


def board_power(pool: Pool) -> str:
    return _per_gpu(pool, POWER, "sum")


def cache_in_use(pool: Pool) -> str:
    return _by_machine("max", _engine(pool, Quantity.CACHE_USAGE))


def output_tokens(pool: Pool) -> str:
    return _by_machine("sum", f"rate({_engine(pool, Quantity.OUTPUT_TOKENS)}[{rules.WINDOW}])")


def streams(pool: Pool, quantity: Quantity) -> str:
    return _by_machine("sum", _engine(pool, quantity))


def _reads(state: rules.State) -> list[models.DynamicConfigValue]:
    """The value zero displayed as the state's text, under the state's name."""
    mapping = models.ValueMap(options={"0": models.ValueMappingResult(text=state.text, index=0)})
    return [
        models.DynamicConfigValue(id_val="mappings", value=[mapping]),
        models.DynamicConfigValue(id_val="displayName", value=state.text),
    ]


def _machines[P: (
    gauge_builders.Panel,
    bargauge_builders.Panel,
    statushistory_builders.Panel,
    timeseries_builders.Panel,
)](panel: P, pool: Pool, title: str, queries: Mapping[str, str], *, instant: bool) -> P:
    """Adds each grouped expression of `queries`, by its legend, labelled and kept while the pool
    serves; then the query of each state of the pool, whose zero reads the state's text."""
    panel.title(title).datasource(rules.PROMETHEUS)
    for index, (legend, grouped) in enumerate(queries.items()):
        expression = rules.serving(pool.name, labelled(grouped))
        panel.with_target(rules.query(expression, legend, _ref(index), instant=instant))
    for state, expression in rules.state_queries(pool.name).items():
        panel.with_target(rules.query(expression, state.text, state.ref, instant=instant))
        panel.override_by_query(state.ref, _reads(state))
    return panel


def _busy() -> dashboard_builders.ThresholdsConfig:
    steps = [models.Threshold(value=value, color=color) for value, color in BUSY_STEPS]
    return dashboard_builders.ThresholdsConfig().mode(models.ThresholdsMode.ABSOLUTE).steps(steps)


def _busy_gauge(pool: Pool, title: str, expression: str) -> gauge_builders.Panel:
    panel = gauge_builders.Panel().unit("percentunit").min(0).max(1).thresholds(_busy()).display_name(MACHINE_NAME)
    panel.reduce_options(common_builders.ReduceDataOptions().calcs(["lastNotNull"]))
    return _machines(panel, pool, title, {MACHINE_LEGEND: expression}, instant=True)


def _graph() -> timeseries_builders.Panel:
    return timeseries_builders.Panel().legend(common_builders.VizLegendOptions().show_legend(True))


def compute_gauge(pool: Pool) -> gauge_builders.Panel:
    return _busy_gauge(pool, COMPUTE_TITLE, compute_busy(pool))


def memory_bandwidth_gauge(pool: Pool) -> gauge_builders.Panel:
    return _busy_gauge(pool, MEMORY_BANDWIDTH_TITLE, memory_bandwidth_busy(pool))


def cache_bars(pool: Pool) -> bargauge_builders.Panel:
    panel = (
        bargauge_builders.Panel()
        .orientation(common.VizOrientation.HORIZONTAL)
        .reduce_options(common_builders.ReduceDataOptions().calcs(["lastNotNull"]))
        .unit("percentunit")
        .min(0)
        .max(1)
        .display_name(MACHINE_NAME)
    )
    return _machines(panel, pool, CACHE_TITLE, {MACHINE_LEGEND: cache_in_use(pool)}, instant=True)


def compute_history(pool: Pool) -> statushistory_builders.Panel:
    panel = (
        statushistory_builders.Panel()
        .unit("percentunit")
        .min(0)
        .max(1)
        .thresholds(_busy())
        .color_scheme(dashboard_builders.FieldColor().mode(models.FieldColorModeId.THRESHOLDS))
    )
    return _machines(panel, pool, COMPUTE_HISTORY_TITLE, {MACHINE_LEGEND: compute_busy(pool)}, instant=False)


def output_by_machine(pool: Pool) -> timeseries_builders.Panel:
    """Each machine's output tokens a second, stacked: the top edge is the pool's throughput."""
    panel = (
        _graph()
        .stacking(common_builders.StackingConfig().mode(common.StackingMode.NORMAL))
        .fill_opacity(60)
        .unit("short")
        .min(0)
    )
    return _machines(panel, pool, OUTPUT_TITLE, {MACHINE_LEGEND: output_tokens(pool)}, instant=False)


def streams_panel(pool: Pool) -> timeseries_builders.Panel:
    """The streams each machine runs, solid, and holds waiting, dashed: two legends, so two queries."""
    queries = {
        f"{MACHINE_LEGEND} · running": streams(pool, Quantity.RUNNING_REQUESTS),
        f"{MACHINE_LEGEND} · waiting": streams(pool, Quantity.WAITING_REQUESTS),
    }
    panel = (
        _graph()
        .line_interpolation(common.LineInterpolation.STEP_AFTER)
        .stacking(common_builders.StackingConfig().mode(common.StackingMode.NONE))
        .unit("short")
        .decimals(0)
        .min(0)
    )
    panel = _machines(panel, pool, STREAMS_TITLE, queries, instant=False)
    return panel.override_by_query(_ref(1), [_dashed()])


def power_panel(pool: Pool) -> timeseries_builders.Panel:
    panel = _graph().unit("watt").min(0)
    return _machines(panel, pool, POWER_TITLE, {MACHINE_LEGEND: board_power(pool)}, instant=False)


def pool_row(pool: Pool) -> Sequence[cogbuilder.Builder[models.Panel]]:
    """The panels of the pool's row, in their order; a pool whose engine is the mock has no GPU, and no DCGM panel."""
    gpu = pool.engine != MOCK
    panels: list[cogbuilder.Builder[models.Panel]] = [allocation(pool)]
    if gpu:
        panels += [compute_gauge(pool), memory_bandwidth_gauge(pool)]
    panels.append(cache_bars(pool))
    if gpu:
        panels.append(compute_history(pool))
    panels += [output_by_machine(pool), streams_panel(pool)]
    if gpu:
        panels.append(power_panel(pool))
    return panels
