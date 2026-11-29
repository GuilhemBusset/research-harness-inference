"""The machine panels of Class live, built from the example configuration (system design, sections 5.5, 7.2 and 7.3)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from grafana_foundation_sdk.builders import dashboard as sdk

from rhi import config as rhi_config
from rhi_common.engine_metrics import MOCK
from rhi_dashboards import build, check, class_machines, rules

MACHINE = 'machine=~"[0-9a-f]{64}"'
LABEL = ', "machine4", "$1", "machine", "^([0-9a-f]{4}).*$")'
LEGEND = "Machine {{machine4}}"
ALLOCATION = (
    "rhi_scaler_instances_requested",
    "rhi_scaler_instances_waiting",
    "rhi_scaler_instances_starting",
    "rhi_scaler_instances_in_service",
)
ROW = (
    "Allocation",
    "GPU compute busy",
    "Memory bandwidth busy",
    "KV cache in use",
    "GPU compute busy through time",
    "Output tokens a second, by machine",
    "Streams running and waiting",
    "Board power",
)
DCGM_PANELS = ("GPU compute busy", "Memory bandwidth busy", "GPU compute busy through time", "Board power")
# Each machine panel: its visualization, and how each machine's value is taken.
MACHINE_PANELS = {
    "GPU compute busy": ("gauge", "avg", "DCGM_FI_DEV_GPU_UTIL_RATIO"),
    "Memory bandwidth busy": ("gauge", "avg", "DCGM_FI_DEV_MEMORY_UTIL_RATIO"),
    "KV cache in use": ("bargauge", "max", ":kv_cache_usage_perc"),
    "GPU compute busy through time": ("status-history", "avg", "DCGM_FI_DEV_GPU_UTIL_RATIO"),
    "Output tokens a second, by machine": ("timeseries", "sum", ":generation_tokens_total"),
    "Streams running and waiting": ("timeseries", "sum", ":num_requests_"),
    "Board power": ("timeseries", "sum", "DCGM_FI_DEV_BOARD_POWER_WATTS"),
}


@pytest.fixture
def example() -> rhi_config.Config:
    return rhi_config.load({"RHI_CONFIG": "example"})


def document(config: rhi_config.Config) -> dict[str, Any]:
    """A dashboard of the module's panels: the fleet stat, then each pool's row."""
    built = sdk.Dashboard("Sample: class machines").uid("sample-class-machines")
    built.with_panel(class_machines.fleet_stat(config))
    for pool in config.pools:
        built.with_row(sdk.Row(pool.name))
        for panel in class_machines.pool_row(pool):
            built.with_panel(panel)
    return build.Built(class_machines.__name__, built.build(), class_machines.METRICS).document()


def rows(config: rhi_config.Config) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """The fleet stat, and each pool's panels under its name."""
    fleet, *rest = document(config)["panels"]
    found: dict[str, list[dict[str, Any]]] = {}
    for panel in rest:
        if panel["type"] == "row":
            found[panel["title"]] = []
        else:
            found[list(found)[-1]].append(panel)
    return fleet, found


def machine_panels(row: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [panel for panel in row if panel["title"] != "Allocation"]


def is_state(target: dict[str, Any], pool: str) -> bool:
    return target["expr"] in rules.state_queries(pool).values()


def color(panel: dict[str, Any], ref: str) -> str:
    (override,) = [one for one in panel["fieldConfig"]["overrides"] if one["matcher"]["options"] == ref]
    (value,) = [one["value"] for one in override["properties"] if one["id"] == "color"]
    return value["fixedColor"]


def test_the_fleet_stat_reads_the_machines_in_service_and_booked_now(example: rhi_config.Config) -> None:
    fleet, _ = rows(example)
    pools = "|".join(pool.name for pool in example.pools)
    assert len(example.pools) == 2
    assert fleet["type"] == "stat"
    in_service = (
        f'sum(rhi_scaler_instances_in_service{{pool=~"{pools}"}} and on (pool) '
        f'(rhi_scaler_session_active{{pool=~"{pools}"}} == 1)) or vector(0)'
    )
    booked = f'sum(rhi_scaler_instances_requested{{pool=~"{pools}"}}) or vector(0)'
    assert [target["expr"] for target in fleet["targets"]] == [in_service, booked]
    assert all(target["instant"] and not target.get("range") for target in fleet["targets"])
    assert [color(fleet, target["refId"]) for target in fleet["targets"]] == ["green", "white"]


def test_each_pools_allocation_draws_the_scalers_four_gauges_of_that_pool(example: rhi_config.Config) -> None:
    _, found = rows(example)
    for pool in example.pools:
        (other,) = [one.name for one in example.pools if one.name != pool.name]
        panel = found[pool.name][0]
        assert (panel["title"], panel["type"]) == ("Allocation", "timeseries")
        assert [target["expr"] for target in panel["targets"]] == [f'{name}{{pool="{pool.name}"}}' for name in ALLOCATION]
        assert [target["legendFormat"] for target in panel["targets"]] == [
            "requested",
            "waiting for capacity",
            "starting",
            "in service",
        ]
        assert all(target["range"] and not target.get("instant") for target in panel["targets"])
        assert f'"{other}"' not in str(panel["targets"])
        custom = panel["fieldConfig"]["defaults"]["custom"]
        assert (custom["lineInterpolation"], custom["stacking"]["mode"]) == ("stepAfter", "none")
        assert (panel["fieldConfig"]["defaults"]["unit"], panel["fieldConfig"]["defaults"]["decimals"]) == ("short", 0)


def test_every_machine_query_is_by_the_machines_digest_and_kept_while_the_pool_serves(
    example: rhi_config.Config,
) -> None:
    _, found = rows(example)
    for pool in example.pools:
        panels = machine_panels(found[pool.name])
        assert panels
        for panel in panels:
            visualization, aggregation, name = MACHINE_PANELS[panel["title"]]
            assert panel["type"] == visualization
            shown = [target for target in panel["targets"] if not is_state(target, pool.name)]
            assert shown
            for target in shown:
                expression, legend = target["expr"], target["legendFormat"]
                assert f'pool="{pool.name}"' in expression
                assert MACHINE in expression
                assert name in expression
                # label_replace inside rules.serving, around what is grouped by pool and machine: it
                # only adds machine4, so two digests that share four characters stay two series.
                head, tail = "(label_replace(", rules.serving(pool.name, "").removeprefix("(")
                assert expression.startswith(head) and expression.endswith(LABEL + tail)
                grouped = expression[len(head) : -len(LABEL + tail)]
                assert expression == rules.serving(pool.name, f"label_replace({grouped}{LABEL}")
                assert grouped.startswith(f"{aggregation} by (pool, machine) (")
                if name.startswith("DCGM_"):
                    assert f"max by (pool, machine, gpu) ({name}{{" in grouped
                assert legend.startswith(LEGEND)
                assert re.search(r"\binstance\b", expression + legend) is None


def test_every_machine_panel_reads_the_pools_state_and_one_value_panels_read_now(example: rhi_config.Config) -> None:
    _, found = rows(example)
    for pool in example.pools:
        for panel in machine_panels(found[pool.name]):
            for state, expression in rules.state_queries(pool.name).items():
                (target,) = [one for one in panel["targets"] if one["expr"] == expression]
                assert not target.get("hide")
                (override,) = [
                    one for one in panel["fieldConfig"]["overrides"] if one["matcher"]["options"] == target["refId"]
                ]
                (mappings,) = [one["value"] for one in override["properties"] if one["id"] == "mappings"]
                assert [mapping["options"]["0"]["text"] for mapping in mappings] == [state.text]
            instant = panel["type"] in {"gauge", "bargauge"}
            assert all(bool(one.get("instant")) is instant for one in panel["targets"]), panel["title"]
            assert all(bool(one.get("range")) is not instant for one in panel["targets"]), panel["title"]


def test_a_dial_or_bar_names_its_machine_even_when_one_machine_serves(example: rhi_config.Config) -> None:
    # Grafana drops a lone value's name unless the panel's defaults name the field (Grafana 13.0.2,
    # RadialGauge's auto text mode and BarGaugePanel's clearNameForSingleSeries).
    _, found = rows(example)
    for pool in example.pools:
        for panel in found[pool.name]:
            if panel["type"] not in {"gauge", "bargauge"}:
                continue
            assert panel["fieldConfig"]["defaults"]["displayName"] == "Machine ${__field.labels.machine4}"
            for state in rules.state_queries(pool.name):
                (override,) = [one for one in panel["fieldConfig"]["overrides"] if one["matcher"]["options"] == state.ref]
                assert {"id": "displayName", "value": state.text} in override["properties"]


def test_streams_show_running_and_waiting_under_two_legends(example: rhi_config.Config) -> None:
    _, found = rows(example)
    for pool in example.pools:
        (panel,) = [one for one in found[pool.name] if one["title"] == "Streams running and waiting"]
        shown = [target for target in panel["targets"] if not is_state(target, pool.name)]
        assert [target["legendFormat"] for target in shown] == [f"{LEGEND} · running", f"{LEGEND} · waiting"]
        assert [":num_requests_running" in shown[0]["expr"], ":num_requests_waiting" in shown[1]["expr"]] == [True, True]


def test_the_mock_pools_row_has_no_dcgm_panel(example: rhi_config.Config) -> None:
    _, found = rows(example)
    engines = {pool.name: pool.engine for pool in example.pools}
    assert sorted(engines.values()) == sorted([MOCK, "vllm"])
    for name, row in found.items():
        titles = [panel["title"] for panel in row]
        if engines[name] == MOCK:
            assert titles == [title for title in ROW if title not in DCGM_PANELS]
            assert "DCGM_" not in str([panel["targets"] for panel in row])
        else:
            assert titles == list(ROW)


def test_the_dashboard_check_finds_no_violation_in_the_module_panels(example: rhi_config.Config) -> None:
    assert check.violations(document(example), class_machines.METRICS, example.pools) == []


def test_the_module_defines_no_dashboard_the_build_discovers() -> None:
    assert class_machines not in build.modules()
    assert not hasattr(class_machines, "dashboard")
