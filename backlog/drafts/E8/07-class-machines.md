+++
id = "E8-07"
title = "Class live's machine panels: how each pool's machines are booked and used"
labels = ["size:M", "kind:app"]
epic = "E8"
blocked_by = ["E8-04"]
+++

## Context

The Class live dashboard (epic E8) shows the class how the machines are allocated and used. This
issue writes those panels in a new module, `dashboards/rhi_dashboards/class_machines.py`: one stat
for the whole fleet, and the panels of one row for each pool of the configuration. The module
defines no `dashboard()` (E8-08 assembles the dashboard), writes its own helpers, and changes
neither `rules.py` nor `check.py`. No panel names a student: the gateway cannot know which instance
serves one (system design, section 5.5).

**A machine is named by its `machine` label** (E8-04), the SHA-256 digest of the instance's ID,
never by the `instance` label, which is text AWS produced and is shown to no student. Every machine
query of pool `P` selects `pool="P"` and `machine=~"[0-9a-f]{64}"` (with the labels the engine's
quantity needs, `rules.engine_matchers`), groups by `pool, machine`, and only then adds the label
shown, `label_replace(<grouped>, "machine4", "$1", "machine", "^([0-9a-f]{4}).*$")`, with the
legend `Machine {{machine4}}` for a panel of one measurement. Streams running and waiting has two:
its legends are `Machine {{machine4}} · running` and `Machine {{machine4}} · waiting`, since a
mapping keyed by legend (`rules.engine_timeseries`) would keep one of two equal keys. Two machines
whose digests share four characters stay two series.

**Every machine panel follows the rule of a pool with no instance** (section 7.2;
`rules.engine_timeseries`): each query is `rules.serving(P, <labelled expression>)`, with
`label_replace` inside it, and the panel adds each query of `rules.state_queries(P)`, shown, whose
zero reads the state's text, "no session" or "waiting for capacity". This holds for the DCGM
panels too, which the checker does not recognise as engine series. In a gauge or a bar gauge, a
panel of one value, every query, the states' included, is an instant one; a status history and a
time series read the range.

**For a GPU's numbers**, the DCGM gauge is first taken once for each GPU,
`max by (pool, machine, gpu) (...)`, then averaged over the machine's GPUs for a ratio and summed
for watts.

**The fleet stat**, "Machines in service / booked", two instant values over the configuration's
pools: `sum(rhi_scaler_instances_in_service{pool=~"<pools>"} and on (pool) (rhi_scaler_session_active{pool=~"<pools>"} == 1)) or vector(0)`,
green, and `sum(rhi_scaler_instances_requested{pool=~"<pools>"}) or vector(0)`, white.

**The panels of a pool's row**, in this order; a pool whose engine is the mock has no GPU, so its
row has no DCGM panel:

| Panel | Visualization | Query of each machine | Unit and look |
| --- | --- | --- | --- |
| Allocation | Time series, stepped lines, range | Four scaler gauges of the pool, not by machine: `rhi_scaler_instances_requested` (requested, white dashed), `rhi_scaler_instances_waiting` (waiting for capacity, amber), `rhi_scaler_instances_starting` (starting, blue), `rhi_scaler_instances_in_service` (in service, green) | short, integers, not stacked |
| GPU compute busy | Gauge, one dial per machine, instant | `avg by (pool, machine)` of `DCGM_FI_DEV_GPU_UTIL_RATIO` | percentunit 0 to 1; grey under 0.1, blue from 0.1, green from 0.6 |
| Memory bandwidth busy | Gauge, one dial per machine, instant | `avg by (pool, machine)` of `DCGM_FI_DEV_MEMORY_UTIL_RATIO` | as above |
| KV cache in use | Bar gauge, horizontal, instant | `max by (pool, machine)` of the engine's `Quantity.CACHE_USAGE` | percentunit 0 to 1 |
| GPU compute busy through time | Status history, one lane per machine, range | the GPU compute busy query | the dials' colours |
| Output tokens a second, by machine | Time series, stacked area, range | `sum by (pool, machine) (rate(<Quantity.OUTPUT_TOKENS>[$__rate_interval]))` | short; the top edge is the pool's throughput |
| Streams running and waiting | Time series, stepped lines, range | `sum by (pool, machine)` of `Quantity.RUNNING_REQUESTS` (solid) and of `Quantity.WAITING_REQUESTS` (dashed) | short, integers |
| Board power | Time series, range | `sum by (pool, machine)` of `DCGM_FI_DEV_BOARD_POWER_WATTS` | watt, from 0 |

The engine's names come from the per-engine table at the row of the pool's engine
(`rules.engine_series`). GPU memory used is not shown: the engine allocates most of it at start,
so the line is flat; the KV cache in use is the memory number that moves.

`METRICS` declares the four engine quantities `FromEngineTable`, the three DCGM fields as named by
`services/engine/dcgm/counters.csv`, and the scaler's gauges as emitted by
`services/scaler/rhi_scaler/metrics.py` (`rules.METRICS` already declares two of them).

## Deliverables

- [ ] `dashboards/rhi_dashboards/class_machines.py` defines the fleet stat and, for a pool, the panels of its row as the Context's table gives them, and defines no dashboard.
- [ ] `tests/unit/dashboards/test_class_machines.py` covers the fleet stat and the rows of the example configuration's two pools.

## Acceptance criteria

- [ ] `tests/unit/dashboards/test_class_machines.py` checks the fleet stat's two queries and, in each pool's row, the four allocation gauges of that pool.
- [ ] `tests/unit/dashboards/test_class_machines.py` checks that every engine and DCGM query selects machine=~"[0-9a-f]{64}", groups by pool and machine, is legended by machine4 and never by the instance label, and is kept by rules.serving with label_replace inside it.
- [ ] `tests/unit/dashboards/test_class_machines.py` checks that every engine and DCGM panel shows both state queries with zero read as the state's text, that its gauges and bar gauge use instant queries only, that Streams running and waiting shows both measurements under distinct legends, and that the mock pool's row has no DCGM panel.
- [ ] `tests/unit/dashboards/test_class_machines.py` builds a dashboard of the module's panels for the example configuration, and the repository's dashboard check finds no violation in it.
- [ ] `uv run --locked pytest tests/unit/dashboards` passes, with the module absent from the dashboards the build discovers.

## References

- `docs/design/system-design.md`, sections 5.5, 7.2 and 7.3
- `dashboards/rhi_dashboards/rules.py`
- `dashboards/rhi_dashboards/fleet.py`
- `dashboards/rhi_dashboards/gpu.py`
- `services/engine/dcgm/counters.csv`
- `services/scaler/rhi_scaler/metrics.py`
