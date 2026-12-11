"""The agent hosts' settings (services/common/rhi_common/host_settings.py): section 17's defaults,
the four sizes and their instance types, the rules a table must meet, and the table that reads back
to the settings it was written from."""

from __future__ import annotations

import ast
import dataclasses
import datetime
import json
import sys
from pathlib import Path

import pytest

from rhi_common import host_settings
from rhi_common.host_settings import (
    HostSettings,
    HostSettingsError,
    parse_host_settings,
    settings_table,
    size_vcpus,
)

# Section 17 of docs/design/agent-hosts.md, written here and not read from the module.
SECTION_17 = {
    "family": "m7i-flex",
    "max_per_student": {"small": 3, "medium": 2, "large": 1, "xlarge": 0},
    "max_vcpus": 96,
    "seats": 48,
    "lifetime_default_minutes": 60,
    "lifetime_min_minutes": 10,
    "ready_timeout_minutes": 10,
    "launch_grace_minutes": 2,
    "seat_drain_minutes": 10,
    "ending_row_hours": 2,
    "sweeper_alarm_minutes": 5,
    "enrolment_interval_seconds": 5,
    "api_reserved_concurrency": 10,
    "student_launches_per_minute": 6,
    "throttled_retry_seconds": 20,
    "retry_after_capacity_unavailable_seconds": 60,
    "retry_after_busy_seconds": 10,
    "retry_after_not_ready_seconds": 5,
}

# Every entry away from its default, and within the rules: the cap and the maximums under their
# ceilings, below the defaults that are ceilings.
EVERY_ENTRY_CHANGED = {
    "family": "m7i",
    "max_per_student": {"small": 2, "medium": 1, "large": 0, "xlarge": 1},
    "max_vcpus": 64,
    "seats": 40,
    "lifetime_default_minutes": 90,
    "lifetime_min_minutes": 15,
    "ready_timeout_minutes": 12,
    "launch_grace_minutes": 3,
    "seat_drain_minutes": 11,
    "ending_row_hours": 3,
    "sweeper_alarm_minutes": 6,
    "enrolment_interval_seconds": 7,
    "api_reserved_concurrency": 12,
    "student_launches_per_minute": 4,
    "throttled_retry_seconds": 25,
    "retry_after_capacity_unavailable_seconds": 90,
    "retry_after_busy_seconds": 15,
    "retry_after_not_ready_seconds": 8,
}


def test_an_empty_table_gives_the_defaults_of_section_17() -> None:
    assert parse_host_settings({}) == HostSettings()
    assert settings_table(parse_host_settings({})) == SECTION_17
    # In section 17's order, the maximums in the order of the sizes.
    assert list(settings_table(HostSettings())) == list(SECTION_17)
    assert list(HostSettings().max_per_student) == ["small", "medium", "large", "xlarge"]


def test_the_sizes_and_their_instance_types() -> None:
    assert [(size.name, size.vcpus, size.suffix) for size in host_settings.SIZES] == [
        ("small", 2, "large"),
        ("medium", 4, "xlarge"),
        ("large", 8, "2xlarge"),
        ("xlarge", 16, "4xlarge"),
    ]
    assert [size_vcpus(name) for name in ("small", "medium", "large", "xlarge")] == [2, 4, 8, 16]
    assert host_settings.FAMILIES == ("m7i-flex", "m7i")
    assert HostSettings().instance_types() == (
        "m7i-flex.large",
        "m7i-flex.xlarge",
        "m7i-flex.2xlarge",
        "m7i-flex.4xlarge",
    )
    m7i = parse_host_settings({"family": "m7i"})
    assert m7i.instance_types() == ("m7i.large", "m7i.xlarge", "m7i.2xlarge", "m7i.4xlarge")
    assert m7i.instance_type("large") == "m7i.2xlarge"


def test_the_eight_hour_mark_and_the_oldest_instance_alarm_are_constants() -> None:
    assert datetime.timedelta(hours=8) == host_settings.LATEST_END
    assert datetime.timedelta(hours=8, minutes=15) == host_settings.OLDEST_INSTANCE_ALARM
    assert not {"latest_end", "oldest_instance_alarm"} & set(SECTION_17)


def test_a_size_left_out_of_the_maximums_keeps_its_default() -> None:
    assert parse_host_settings({"max_per_student": {"xlarge": 1}}).max_per_student == {
        "small": 3,
        "medium": 2,
        "large": 1,
        "xlarge": 1,
    }


def test_the_table_of_settings_reads_back_to_them() -> None:
    changed = parse_host_settings(EVERY_ENTRY_CHANGED)
    assert all(getattr(changed, name) != value for name, value in SECTION_17.items())
    assert settings_table(changed) == EVERY_ENTRY_CHANGED
    assert parse_host_settings(settings_table(changed)) == changed
    # As a function's environment carries it.
    assert parse_host_settings(json.loads(json.dumps(settings_table(changed)))) == changed


@pytest.mark.parametrize(
    ("table", "entry", "value"),
    [
        pytest.param({"surprise_entry": "sample_value"}, "surprise_entry", "sample_value", id="unknown-entry"),
        pytest.param({"max_per_student": {"huge": 13}}, "max_per_student", "13", id="unknown-size"),
        pytest.param({"family": "t3"}, "family", "t3", id="family-t3"),
        pytest.param({"seats": True}, "seats", "true", id="seats-true"),
        pytest.param({"max_vcpus": 0}, "max_vcpus", "0", id="cap-zero"),
        pytest.param({"max_per_student": {"small": -1}}, "max_per_student", "-1", id="maximum-below-zero"),
        pytest.param({"lifetime_min_minutes": 61}, "lifetime_min_minutes", "61", id="minimum-above-default"),
        pytest.param({"lifetime_default_minutes": 481}, "lifetime_default_minutes", "481", id="past-the-mark"),
        pytest.param({"max_vcpus": 4}, "max_vcpus", "4", id="cap-below-large"),
        pytest.param({"seats": 1.5}, "seats", "1.5", id="seats-not-whole"),
        pytest.param({"ready_timeout_minutes": "10"}, "ready_timeout_minutes", "10", id="number-as-text"),
        pytest.param({"max_vcpus": 97}, "max_vcpus", "97", id="cap-above-its-ceiling"),
        pytest.param({"max_per_student": {"small": 4}}, "max_per_student", "4", id="small-above-its-ceiling"),
        pytest.param({"max_per_student": {"medium": 3}}, "max_per_student", "3", id="medium-above-its-ceiling"),
        pytest.param({"max_per_student": {"large": 2}}, "max_per_student", "2", id="large-above-its-ceiling"),
        pytest.param({"max_per_student": {"xlarge": 2}}, "max_per_student", "2", id="xlarge-above-its-ceiling"),
    ],
)
def test_a_refused_table_names_the_entry_and_not_the_value(table: dict[str, object], entry: str, value: str) -> None:
    with pytest.raises(HostSettingsError) as raised:
        parse_host_settings(table)
    assert raised.value.entry == entry
    message = str(raised.value)
    assert f"entry {entry!r}" in message
    assert value not in message.lower()


def test_the_ceilings_are_accepted() -> None:
    ceilings = {"small": 3, "medium": 2, "large": 1, "xlarge": 1}
    assert host_settings.MAX_VCPUS_CEILING == 96
    assert dict(host_settings.MAX_PER_STUDENT_CEILINGS) == ceilings
    at_the_ceilings = parse_host_settings({"max_vcpus": 96, "max_per_student": ceilings})
    assert (at_the_ceilings.max_vcpus, at_the_ceilings.max_per_student) == (96, ceilings)


def test_an_unknown_size_is_named() -> None:
    with pytest.raises(HostSettingsError, match="size 'huge'"):
        parse_host_settings({"max_per_student": {"huge": 13}})


def test_a_cap_is_held_to_the_largest_size_a_student_may_launch() -> None:
    # With large allowed, 8 vCPUs; with only small, 2.
    assert parse_host_settings({"max_vcpus": 8}).max_vcpus == 8
    only_small = {"small": 1, "medium": 0, "large": 0, "xlarge": 0}
    assert parse_host_settings({"max_vcpus": 2, "max_per_student": only_small}).max_vcpus == 2
    with pytest.raises(HostSettingsError):
        parse_host_settings({"max_vcpus": 1, "max_per_student": only_small})


def test_the_module_needs_the_standard_library_and_host_causes_only() -> None:
    tree = ast.parse(Path(host_settings.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    outside = {name for name in imported if name.split(".")[0] not in sys.stdlib_module_names}
    assert outside == {"rhi_common.host_causes"}


def test_the_settings_are_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        HostSettings().seats = 1  # ty: ignore[invalid-assignment] - the assignment a frozen dataclass refuses
