"""The Class live dashboard: what the class watches during a session (system design, section 7.3).

The instructor projects it, signed in, so it holds only what every student may see (section 6.6).
It assembles the panels of two modules, which define no dashboard of their own:
`rhi_dashboards.class_students` (who is here, and the tokens each student used, all narrowed by
the Student variable) and `rhi_dashboards.class_machines` (how each pool's machines are booked and
used, never narrowed by it). It reads the last hour and refreshes every 30 seconds.

On the 24-column grid, from the top (width × height):

| Place | Panels |
| --- | --- |
| First line | Students active, last 5 minutes · Students generating now · Machines in service / booked · Output tokens, time range (6 × 4 each) |
| Then | Who's here (24 × 7) |
| Then | Activity through time (24 × 8) |
| Then | Output, then input, tokens per minute, by student (12 × 8 each) |
| Then | Output per student, input per student (9 × 9 each), read from cache (6 × 9) |
| One row per pool, "Machines · <pool>" | The pool's panels (`class_machines.pool_row`), sized by `GPU_ROW` or, for a mock pool, `MOCK_ROW` |

The row of the configuration's `default_pool` is open, the pool the class uses unless told
otherwise; the others are collapsed, and one click opens them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from grafana_foundation_sdk.builders import dashboard as dashboard_builders
from grafana_foundation_sdk.cog import builder as cogbuilder
from grafana_foundation_sdk.models import dashboard as models

from rhi_common.engine_metrics import MOCK
from rhi_dashboards import class_machines, class_students

if TYPE_CHECKING:
    from rhi.config import Config
    from rhi_common.pool_config import Pool

UID = "class-live"
TITLE = "Class live"
LAST_HOUR = "now-1h"
NOW = "now"
REFRESH = "30s"

METRICS = (*class_students.METRICS, *class_machines.METRICS)

ROW_PREFIX = "Machines · "

# Each machine panel of a pool's row, by its title: its width and its height.
GPU_ROW: dict[str, tuple[int, int]] = {
    class_machines.ALLOCATION_TITLE: (24, 6),
    class_machines.COMPUTE_TITLE: (6, 6),
    class_machines.MEMORY_BANDWIDTH_TITLE: (6, 6),
    class_machines.CACHE_TITLE: (12, 6),
    class_machines.COMPUTE_HISTORY_TITLE: (12, 7),
    class_machines.OUTPUT_TITLE: (12, 7),
    class_machines.STREAMS_TITLE: (12, 6),
    class_machines.POWER_TITLE: (12, 6),
}
MOCK_ROW: dict[str, tuple[int, int]] = {
    class_machines.ALLOCATION_TITLE: (24, 6),
    class_machines.CACHE_TITLE: (8, 6),
    class_machines.OUTPUT_TITLE: (16, 6),
    class_machines.STREAMS_TITLE: (24, 6),
}


class _Placed(cogbuilder.Builder[models.Panel]):
    """A panel builder, given its width and height; the dashboard places it on the grid."""

    def __init__(self, panel: cogbuilder.Builder[models.Panel], width: int, height: int) -> None:
        self._panel = panel
        self._size = (width, height)

    def build(self) -> models.Panel:
        built = self._panel.build()
        width, height = self._size
        built.grid_pos = models.GridPos(h=height, w=width)
        return built


def row_title(pool: Pool) -> str:
    return f"{ROW_PREFIX}{pool.name}"


def student_panels(config: Config) -> list[_Placed]:
    """The lines above the pools' rows, in their order."""
    return [
        _Placed(class_students.students_active(), 6, 4),
        _Placed(class_students.students_generating(), 6, 4),
        _Placed(class_machines.fleet_stat(config), 6, 4),
        _Placed(class_students.output_total(), 6, 4),
        _Placed(class_students.whos_here(), 24, 7),
        _Placed(class_students.activity_through_time(), 24, 8),
        _Placed(class_students.output_per_minute(), 12, 8),
        _Placed(class_students.input_per_minute(), 12, 8),
        _Placed(class_students.output_per_student(), 9, 9),
        _Placed(class_students.input_per_student(), 9, 9),
        _Placed(class_students.cache_share(), 6, 9),
    ]


def machine_panels(pool: Pool) -> list[_Placed]:
    """The pool's panels, each at its size: a title without one is a panel this layout does not know, and fails."""
    sizes = MOCK_ROW if pool.engine == MOCK else GPU_ROW
    return [_Placed(panel, *sizes[str(panel.build().title)]) for panel in class_machines.pool_row(pool)]


def dashboard(config: Config) -> dashboard_builders.Dashboard:
    """The dashboard: the students' lines, then one row for each pool, in the configuration's order."""
    built = (
        dashboard_builders.Dashboard(TITLE)
        .uid(UID)
        .time(LAST_HOUR, NOW)
        .refresh(REFRESH)
        .with_variable(class_students.student_variable())
    )
    for panel in student_panels(config):
        built.with_panel(panel)
    for pool in config.pools:
        row = dashboard_builders.Row(row_title(pool))
        if pool.name == config.default_pool:
            built.with_row(row.collapsed(False))
            for panel in machine_panels(pool):
                built.with_panel(panel)
        else:
            for panel in machine_panels(pool):
                row.with_panel(panel)
            built.with_row(row.collapsed(True))
    return built
