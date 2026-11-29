"""The students of the Class live dashboard: which students it shows, and the tokens each one used.

The Class live dashboard (system design, section 7.3) is projected in the room. This module
writes its token panels and the selection of students every student panel shares. It defines no
dashboard of its own: the build discovers a module by its `dashboard` (`rhi_dashboards.build`),
and the one that assembles Class live builds these panels into it.

**Which students.** A student query reads the gateway's per-student series (section 6.6) of an
alias that is not empty (a request the gateway answered before it accepted a key is no
student's), that is not one of automation's (`canary`, `admin/rhi_admin/canary.py`, and
`spike-<n>`, `admin/rhi_admin/spikes.py`), and that the dashboard's Student variable chose
(`$student`). The variable is multi-value with a custom All value of `.+`, which Grafana writes
into a regex matcher as it is, or as its escaped values joined by `|`. The variable's own query
reads the students with the exclusions and without the variable. `rules.selector` writes no
negative matcher, so the selection is written here.

**Which tokens.** The gateway's counters by alias and pool, which move when a request ends
(`services/gateway/rhi_gateway/metrics.py`): the tokens it generated (output), those it read,
cached or not (input), and the part of the input served from the cache (cached). The tokens of a
token count are no student's use, and are never read here.

**Counted exactly, not extrapolated.** A counter's first sample can already hold its first
request's tokens, and `increase()` over a minute both extrapolates and misses what rose between
two windows. So every query here reads each sample by what it added (`rules.session_increment`),
while any pool's session was active: the gateway forwards a generation only then (section 6.2,
step 5). Summed by alias, that is one step's `contribution`. Over the time range it is
`rules.over_sessions` of it (`total`). By the minute (`minute`), it is the sum of twelve disjoint
5-second steps (`[59s:5s]`), read by a range query whose step is never shorter than a minute: at a
minute-aligned evaluation, two bars never share one increment. Each bar holds the tokens whose
increment was first scraped in that minute while a session read active, so a request that ends
just before a minute's boundary can land in the next one, the first bar is clipped to the range,
and a range wide enough for Grafana to widen the step samples fewer minutes.

**By alias, never by use.** A race to consume tokens on a shared fleet slows every stream (section
4.7): the bar gauges list students in the order of their aliases. A student whose counters did not
move in the range has no bar; a comparison filters, with no `bool`.

| Panel | Visualization | Query |
| --- | --- | --- |
| Output tokens, time range | Stat, instant | the sum of `total(output)`, or 0 |
| Output tokens per minute, by student | Bars, stacked | `minute(output)` |
| Input tokens per minute, by student | Bars, stacked | `minute(input)` |
| Output per student, time range | Bar gauge, horizontal, instant | `total(output)` above 0 |
| Input per student, time range | Bar gauge, horizontal, instant | `total(input)` above 0 |
| Read from cache, time range | Gauge, instant | the cached part of the input, none with no input |
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from grafana_foundation_sdk.builders import bargauge as bargauge_builders
from grafana_foundation_sdk.builders import common as common_builders
from grafana_foundation_sdk.builders import dashboard as dashboard_builders
from grafana_foundation_sdk.builders import gauge as gauge_builders
from grafana_foundation_sdk.builders import stat as stat_builders
from grafana_foundation_sdk.builders import timeseries as timeseries_builders
from grafana_foundation_sdk.models import common, prometheus
from grafana_foundation_sdk.models import dashboard as models

from rhi_dashboards import rules

if TYPE_CHECKING:
    from grafana_foundation_sdk.builders import prometheus as prometheus_builders
    from grafana_foundation_sdk.cog import builder as cogbuilder

# The file that emits the gateway's per-student series, and the three families of tokens it counts.
GATEWAY_METRICS = "services/gateway/rhi_gateway/metrics.py"
OUTPUT_TOKENS = "rhi_gateway_student_output_tokens"
INPUT_TOKENS = "rhi_gateway_student_input_tokens"
CACHED_INPUT_TOKENS = "rhi_gateway_student_cached_input_tokens"

METRICS: tuple[rules.Declared, ...] = tuple(
    rules.EmittedBy(family, GATEWAY_METRICS) for family in (OUTPUT_TOKENS, INPUT_TOKENS, CACHED_INPUT_TOKENS)
)

# The label of the roster alias, the one name of a student a series carries.
ALIAS = "alias"
# The aliases of automation: the canary's, and each spike's.
AUTOMATION = "canary|spike-[1-9][0-9]*"
# The dashboard's Student variable, as a query names it.
STUDENT = "$student"
# The students, the exclusions alone: an alias that is not empty and is not automation's.
EXCLUSIONS = f'{ALIAS}!="", {ALIAS}!~"{AUTOMATION}"'

# The minute bars: one step a minute at least, twelve disjoint 5-second steps in each.
MINUTE_STEP = "1m"
MINUTE = f"[59s:{rules.SESSION_STEP}]"
MAX_DATA_POINTS = 2048

# What every bar's title says: a request's tokens are counted once it has ended.
WHEN_COUNTED = "counted when a request ends"
GOLD = "gold"
BLUE = "blue"
LARGE = 64


def selection(metric: str, *, variable: bool = True) -> str:
    """The series of `metric` of the students: those the Student variable chose, or, without
    `variable`, every student's, for the variable's own query."""
    matchers = f'{EXCLUSIONS}, {ALIAS}=~"{STUDENT}"' if variable else EXCLUSIONS
    return f"{metric}{{{matchers}}}"


def contribution(family: str) -> rules.Contribution:
    """One step's tokens of the family, each student's: what each of its series added since
    `previous`, while any pool's session was active, summed by alias."""
    series = selection(family + rules.COUNTER_SAMPLE)
    return lambda previous: f"sum by ({ALIAS}) ({rules.session_increment(series, previous, rules.ANY_POOL)})"


def total(family: str) -> str:
    """The family's tokens over the time range, each student's, in parentheses: what follows
    applies to all of it."""
    return f"({rules.over_sessions(contribution(family))})"


def minute(family: str) -> str:
    """The family's tokens of the minute that ends at each step, each student's who used some."""
    return f"sum_over_time(({contribution(family)(rules.a_step_before)}){MINUTE}) > 0"


def _fixed(color: str) -> dashboard_builders.FieldColor:
    return dashboard_builders.FieldColor().mode(models.FieldColorModeId.FIXED).fixed_color(color)


def _last() -> common_builders.ReduceDataOptions:
    return common_builders.ReduceDataOptions().values(False).calcs(["lastNotNull"])


def _instant(expression: str, legend: str = "") -> prometheus_builders.Dataquery:
    return rules.query(expression, legend, "A", instant=True)


def output_total() -> stat_builders.Panel:
    """Every student's output tokens over the range, together: 0 when nobody generated any."""
    return (
        stat_builders.Panel()
        .title("Output tokens, time range")
        .datasource(rules.PROMETHEUS)
        .with_target(_instant(f"sum({total(OUTPUT_TOKENS)}) or vector(0)", "output tokens"))
        .unit("short")
        .color_scheme(_fixed(GOLD))
        .color_mode(common.BigValueColorMode.VALUE)
        .graph_mode(common.BigValueGraphMode.NONE)
        .text_mode(common.BigValueTextMode.VALUE)
        .text(common_builders.VizTextDisplayOptions().value_size(LARGE))
        .reduce_options(_last())
    )


def _per_minute(title: str, family: str) -> timeseries_builders.Panel:
    target = rules.query(minute(family), f"{{{{{ALIAS}}}}}", "A").interval(MINUTE_STEP)
    return (
        timeseries_builders.Panel()
        .title(f"{title} ({WHEN_COUNTED})")
        .datasource(rules.PROMETHEUS)
        .with_target(target)
        .interval(MINUTE_STEP)
        .max_data_points(MAX_DATA_POINTS)
        .unit("short")
        .min(0)
        .draw_style(common.GraphDrawStyle.BARS)
        .fill_opacity(80)
        .stacking(common_builders.StackingConfig().mode(common.StackingMode.NORMAL))
        .color_scheme(dashboard_builders.FieldColor().mode(models.FieldColorModeId.PALETTE_CLASSIC_BY_NAME))
        .legend(common_builders.VizLegendOptions().show_legend(True))
    )


def output_per_minute() -> timeseries_builders.Panel:
    return _per_minute("Output tokens per minute, by student", OUTPUT_TOKENS)


def input_per_minute() -> timeseries_builders.Panel:
    return _per_minute("Input tokens per minute, by student", INPUT_TOKENS)


def _per_student(title: str, family: str, color: str) -> bargauge_builders.Panel:
    """One bar for each student who used some of the family over the range, in the order of their
    aliases: the instant query read as a table, sorted by alias, its rows turned into fields."""
    target = _instant(f"{total(family)} > 0", f"{{{{{ALIAS}}}}}").format(prometheus.PromQueryFormat.TABLE)
    by_alias = models.DataTransformerConfig(id_val="sortBy", options={"fields": {}, "sort": [{"field": ALIAS}]})
    mappings = [
        {"fieldName": ALIAS, "handlerKey": "field.name"},
        {"fieldName": "Value", "handlerKey": "field.value"},
        {"fieldName": "Time", "handlerKey": "__ignore"},
    ]
    to_fields = models.DataTransformerConfig(id_val="rowsToFields", options={"mappings": mappings})
    return (
        bargauge_builders.Panel()
        .title(f"{title} ({WHEN_COUNTED})")
        .datasource(rules.PROMETHEUS)
        .with_target(target)
        .with_transformation(by_alias)
        .with_transformation(to_fields)
        .unit("short")
        .min(0)
        # Grafana drops a bar's name when only one is left (one student chosen, or one in the
        # range) unless the display name is set: every bar keeps its student's alias.
        .display_name("${__field.name}")
        .name_placement(common.BarGaugeNamePlacement.AUTO)
        .color_scheme(_fixed(color))
        .orientation(common.VizOrientation.HORIZONTAL)
        .display_mode(common.BarGaugeDisplayMode.BASIC)
        .reduce_options(_last())
    )


def output_per_student() -> bargauge_builders.Panel:
    return _per_student("Output per student, time range", OUTPUT_TOKENS, GOLD)


def input_per_student() -> bargauge_builders.Panel:
    return _per_student("Input per student, time range", INPUT_TOKENS, BLUE)


def cache_share() -> gauge_builders.Panel:
    """The part of the input read over the range that the cache served: 0 when none was, and no
    value when nobody read any input."""
    cached = f"sum({total(CACHED_INPUT_TOKENS)}) or vector(0)"
    expression = f"({cached}) / (sum({total(INPUT_TOKENS)}) > 0)"
    return (
        gauge_builders.Panel()
        .title("Read from cache, time range")
        .datasource(rules.PROMETHEUS)
        .with_target(_instant(expression, "read from cache"))
        .unit("percentunit")
        .min(0)
        .max(1)
        .reduce_options(_last())
    )


def token_panels() -> list[cogbuilder.Builder[models.Panel]]:
    """The six token panels, in their order."""
    return [
        output_total(),
        output_per_minute(),
        input_per_minute(),
        output_per_student(),
        input_per_student(),
        cache_share(),
    ]
