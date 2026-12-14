"""The rehearsal of the regional fallback proposal (docs/design/regional-coursework-fallback.md):
capacity serving at the class's deadline, the shortfall and the cost, recomputed from the raw
inputs of docs/design/regional-coursework-scenarios.toml and compared with each scenario's expected
outcomes. Synthetic input only: anonymous regions, no AWS."""

from __future__ import annotations

import copy
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "docs" / "design" / "regional-coursework-scenarios.toml"
DATA: dict[str, Any] = tomllib.loads(SCENARIOS.read_text(encoding="utf-8"))
BY_ID = {s["id"]: s for s in DATA["scenarios"]}
REASONS = ("residency", "release", "unreachable", "late", "stopped")


def stop_min(host: dict[str, Any], data: dict[str, Any]) -> int:
    return host.get("stop_min", data["course"]["session_end_min"] + data["course"]["drain_min"])


def exclusion(host: dict[str, Any], scenario: dict[str, Any], data: dict[str, Any]) -> str | None:
    """Why a launched host does not serve the class at the deadline, or None when it serves."""
    course = data["course"]
    deadline = course["deadline_min"]
    if host["region"] not in data["residency"]["allowed_regions"]:
        return "residency"
    if host["release"] != course["intended_release"]:
        return "release"
    down = {f["component"] for f in scenario["failed"] if f["at_min"] <= deadline}
    path = host["path"]
    via_front = path[0] == f"gateway-{scenario['front']}"
    one_region = scenario["mode"] != "concurrent"
    if not via_front or down & set(path) or (one_region and host["region"] != scenario["front"]):
        return "unreachable"
    if host.get("ready_min") is None or host["ready_min"] > deadline:
        return "late"
    if stop_min(host, data) <= deadline:
        return "stopped"
    return None


def outcome(scenario: dict[str, Any], data: dict[str, Any] = DATA) -> dict[str, Any]:
    course, hosts = data["course"], scenario["hosts"]
    launched = [h for h in hosts if h["state"] == "launched"]
    excluded = dict.fromkeys(REASONS, 0)
    serving = 0
    for host in launched:
        reason = exclusion(host, scenario, data)
        if reason is None:
            serving += host["count"]
        else:
            excluded[reason] += host["count"]

    per_minute = {
        name: data["rates"]["host_usd_per_hour"] * region["on_demand_ratio"] / 60
        for name, region in data["regions"].items()
    }
    reservations = {r["id"]: r for r in scenario["reservations"]}
    cost = sum(r["count"] * (r["end_min"] - r["start_min"]) * per_minute[r["region"]] for r in reservations.values())
    for host in launched:
        start, end = host["launched_min"], stop_min(host, data)
        minutes = end - start
        if "reservation" in host:  # a matched host: the reservation already pays for its overlap
            r = reservations[host["reservation"]]
            minutes -= max(0, min(end, r["end_min"]) - max(start, r["start_min"]))
        cost += host["count"] * minutes * per_minute[host["region"]]
    cost += sum(t["gb"] for t in scenario["transfers"]) * data["rates"]["transfer_usd_per_gb"]

    events = sorted(
        [(h["launched_min"], h["count"]) for h in launched] + [(stop_min(h, data), -h["count"]) for h in launched],
        key=lambda e: (e[0], e[1]),
    )
    running = peak = 0
    for _, delta in events:
        running += delta
        peak = max(peak, running)

    return {
        "offered": sum(h["count"] for h in hosts if h["state"] in ("offered", "launched")),
        "reserved": sum(r["count"] for r in reservations.values()),
        "launched": sum(h["count"] for h in launched),
        "serving_at_deadline": serving,
        "shortfall": max(0, course["demand_hosts"] - serving),
        "meets_demand": serving >= course["demand_hosts"],
        "peak_launched": peak,
        "within_cap": peak <= course["combined_cap_hosts"],
        "total_cost_usd": cost,
        "excluded": excluded,
    }


@pytest.mark.parametrize("scenario", DATA["scenarios"], ids=lambda s: s["id"])
def test_each_scenario_matches_its_expected_outcomes(scenario: dict[str, Any]) -> None:
    expected = scenario["expected"]
    got = outcome(scenario)
    assert got["total_cost_usd"] == pytest.approx(expected["total_cost_usd"], abs=0.005)
    assert {k: v for k, v in got.items() if k != "total_cost_usd"} == {
        k: expected[k] for k in got if k != "total_cost_usd"
    }
    reserved_hosts: dict[str, int] = {}
    for host in scenario["hosts"]:
        assert host["region"] in DATA["regions"]
        if "reservation" in host:
            reserved_hosts[host["reservation"]] = reserved_hosts.get(host["reservation"], 0) + host["count"]
    assert all(
        n <= next(r["count"] for r in scenario["reservations"] if r["id"] == rid) for rid, n in reserved_hosts.items()
    )


def running(scenario: dict[str, Any], region: str, minute: int, data: dict[str, Any] = DATA) -> int:
    return sum(
        h["count"]
        for h in scenario["hosts"]
        if h["state"] == "launched" and h["region"] == region and h["launched_min"] <= minute < stop_min(h, data)
    )


def allotment(scenario: dict[str, Any], region: str, minute: int) -> int | None:
    """The hosts granted to a region at a minute: its latest grant by then, or None without one."""
    granted = [g for g in scenario["grants"] if g["region"] == region and g["at_min"] <= minute]
    return max(granted, key=lambda g: g["at_min"])["hosts"] if granted else None


def allotment_errors(scenario: dict[str, Any], data: dict[str, Any] = DATA) -> list[str]:
    """Where a grant over-commits the session, or a granted region runs beyond its grant."""
    errors = []
    for minute in sorted({g["at_min"] for g in scenario["grants"]}):
        committed = 0
        for region in data["regions"]:
            granted = allotment(scenario, region, minute)
            committed += running(scenario, region, minute) if granted is None else granted
        if committed > data["course"]["demand_hosts"]:
            errors.append(f"minute {minute}: {committed} hosts committed")
    for host in scenario["hosts"]:
        if host["state"] != "launched" or not any(g["region"] == host["region"] for g in scenario["grants"]):
            continue
        granted = allotment(scenario, host["region"], host["launched_min"])
        if granted is None or running(scenario, host["region"], host["launched_min"]) > granted:
            errors.append(f"{host['id']}: launched beyond its region's grant")
    return errors


@pytest.mark.parametrize("scenario", DATA["scenarios"], ids=lambda s: s["id"])
def test_no_grant_commits_more_hosts_than_the_session(scenario: dict[str, Any]) -> None:
    assert allotment_errors(scenario) == []


def test_a_grant_that_ignores_another_regions_hosts_is_caught() -> None:
    scenario = copy.deepcopy(BY_ID["late-or-incompatible-secondary"])
    scenario["grants"][0]["hosts"] = 11  # B leased the session's twelve less A's one, ignoring C's two
    assert allotment_errors(scenario) == ["minute 20: 14 hosts committed"]


def test_rehearsal_covers_the_five_situations_with_anonymous_regions() -> None:
    assert {s["situation"] for s in DATA["scenarios"]} == {
        "observed-shortage",
        "no-secondary-capacity",
        "late-or-incompatible-secondary",
        "primary-recovers-during-stream",
        "primary-control-plane-lost",
    }
    assert set(DATA["regions"]) == {"A", "B", "C"}
    for scenario in DATA["scenarios"]:
        assert all(scenario["expected"][k] for k in ("operator_decision", "student_experience", "return_path"))


def test_one_primary_and_eleven_secondary_meet_twelve_only_when_serving_concurrently() -> None:
    concurrent = BY_ID["shortage-overflow-to-b"]
    assert [(h["region"], h["count"]) for h in concurrent["hosts"] if h["state"] == "launched"] == [("A", 1), ("B", 11)]
    assert outcome(concurrent)["serving_at_deadline"] == DATA["course"]["demand_hosts"] == 12
    for mode, front in (("single-region", "A"), ("whole-session-switch", "A"), ("whole-session-switch", "B")):
        variant = copy.deepcopy(concurrent)
        variant["mode"], variant["front"] = mode, front
        for host in variant["hosts"]:
            if host.get("path"):
                host["path"] = [f"gateway-{host['region']}"]
        got = outcome(variant)
        assert got["serving_at_deadline"] <= 11
        assert not got["meets_demand"]
    assert not outcome(BY_ID["shortage-switch-to-b"])["meets_demand"]


def single_host_scenario(**changes: Any) -> dict[str, Any]:
    host = {
        "id": "h",
        "region": "B",
        "count": 1,
        "state": "launched",
        "launched_min": 0,
        "ready_min": 30,
        "release": DATA["course"]["intended_release"],
        "path": ["gateway-A", "peering-A-B"],
    }
    scenario = {"mode": "concurrent", "front": "A", "failed": [], "grants": [], "reservations": [], "transfers": [], "hosts": [host]}
    for key, value in changes.items():
        (host if key in host or key in ("stop_min", "reservation") else scenario)[key] = value
    return scenario


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"ready_min": 61}, "late"),
        ({"region": "C", "path": ["gateway-A", "peering-A-C"]}, "residency"),
        ({"release": "r0"}, "release"),
        ({"failed": [{"component": "gateway-A", "at_min": 40}]}, "unreachable"),
        ({"failed": [{"component": "peering-A-B", "at_min": 59}]}, "unreachable"),
        ({"front": "B", "mode": "whole-session-switch"}, "unreachable"),
        ({"stop_min": 45}, "stopped"),
    ],
)
def test_an_ineligible_host_serves_nothing_and_is_still_billed(changes: dict[str, Any], reason: str) -> None:
    eligible = outcome(single_host_scenario())
    assert eligible["serving_at_deadline"] == 1
    got = outcome(single_host_scenario(**changes))
    assert got["serving_at_deadline"] == 0
    assert got["excluded"][reason] == 1
    assert got["launched"] == 1
    assert got["total_cost_usd"] > 0


def test_a_failure_after_the_deadline_leaves_the_remote_fleet_serving() -> None:
    assert outcome(single_host_scenario(failed=[{"component": "gateway-A", "at_min": 61}]))["serving_at_deadline"] == 1


def test_cost_charges_idle_reservations_and_unserving_hosts_and_never_bills_a_matched_host_twice() -> None:
    per_minute = DATA["rates"]["host_usd_per_hour"] / 60
    reservation = {"id": "r", "region": "B", "count": 2, "start_min": 0, "end_min": 100}
    matched = single_host_scenario(stop_min=100, reservation="r", reservations=[reservation])
    # Two slots for 100 minutes, one of them idle; the host inside one slot adds nothing.
    assert outcome(matched)["total_cost_usd"] == pytest.approx(2 * 100 * per_minute)
    # A matched host that outlives its reservation pays only for the minutes outside it.
    outliving = single_host_scenario(stop_min=130, reservation="r", reservations=[reservation])
    assert outcome(outliving)["total_cost_usd"] == pytest.approx((2 * 100 + 30) * per_minute)
    # A late host and an unreachable one are billed for every minute they run.
    for changes in ({"ready_min": 90}, {"failed": [{"component": "gateway-A", "at_min": 0}]}):
        assert outcome(single_host_scenario(stop_min=100, **changes))["total_cost_usd"] == pytest.approx(
            100 * per_minute
        )
    # Two fleets that overlap are two sets of hosts: each is billed.
    overlap = single_host_scenario(stop_min=100)
    overlap["hosts"].append(
        {**overlap["hosts"][0], "id": "a", "region": "A", "path": ["gateway-A"], "launched_min": 50}
    )
    assert outcome(overlap)["total_cost_usd"] == pytest.approx(150 * per_minute)
    assert outcome(overlap)["peak_launched"] == 2
    transfer = single_host_scenario(stop_min=0, transfers=[{"label": "t", "gb": 10.0}])
    assert outcome(transfer)["total_cost_usd"] == pytest.approx(10.0 * DATA["rates"]["transfer_usd_per_gb"])


PAPER = ROOT / "docs" / "design" / "regional-coursework-fallback.md"
LABELS = {
    "S1a": "shortage-primary-only",
    "S1b": "shortage-switch-to-b",
    "S1c": "shortage-overflow-to-b",
    "S2": "no-secondary-capacity",
    "S3": "late-or-incompatible-secondary",
    "S4a": "primary-recovers-demand-cancelled",
    "S4b": "primary-recovers-demand-left-outstanding",
    "S5a": "primary-lost-overflow",
    "S5b": "primary-lost-switch-to-b",
    "S5c": "primary-lost-session-booked",
}
SUBSCRIPTIONS = re.compile(r"own subscription|personal[ -]subscription", re.IGNORECASE)


def subscription_errors(paper: str, data: dict[str, Any] = DATA) -> list[str]:
    """Where a scenario's student text, or its paragraph in the paper's section 8, names personal
    subscriptions while an instance serves at the deadline, or fails to when none serves."""
    section = paper.split("\n## 8.", 1)[1].split("\n## 9.", 1)[0]
    serving_cells = dict(re.findall(r"^\| (S\d[a-c]?) \|(?:[^|]*\|){5} \**(\d+)\** \|", section, re.MULTILINE))
    paragraph = re.compile(r"^\*\*(S\d[a-c]?), .*?(?=^\*\*)", re.MULTILINE | re.DOTALL)
    paragraphs = {m.group(1): m.group(0) for m in paragraph.finditer(section)}
    by_id = {s["id"]: s for s in data["scenarios"]}
    errors = []
    for label, scenario_id in LABELS.items():
        serving = outcome(by_id[scenario_id], data)["serving_at_deadline"]
        if serving_cells.get(label) != str(serving) or label not in paragraphs:
            errors.append(f"{label}: no table row serving {serving}, or no paragraph")
            continue
        student = by_id[scenario_id]["expected"]["student_experience"]
        for where, text in (("student_experience", student), ("paragraph", paragraphs[label])):
            if bool(SUBSCRIPTIONS.search(text)) != (serving == 0):
                errors.append(f"{label} {where}: {serving} serving, {'must' if serving == 0 else 'must not'} name them")
    return errors


def test_students_use_their_own_subscriptions_only_when_no_instance_serves() -> None:
    assert subscription_errors(PAPER.read_text(encoding="utf-8")) == []


def test_a_short_class_sent_to_subscriptions_or_an_outage_left_without_them_is_caught() -> None:
    data = copy.deepcopy(DATA)
    shortage = next(s for s in data["scenarios"] if s["id"] == "shortage-primary-only")
    shortage["expected"]["student_experience"] = "A few students on the endpoint; the rest on their own subscriptions."
    paper = PAPER.read_text(encoding="utf-8")
    assert subscription_errors(paper, data) == ["S1a student_experience: 1 serving, must not name them"]
    s5c = paper.index("**S5c, ")
    without = paper[:s5c] + paper[s5c:].replace(" Tell the class to use their own subscriptions.", "", 1)
    assert subscription_errors(without) == ["S5c paragraph: 0 serving, must name them"]


def test_shortfall_is_demand_less_serving_hosts() -> None:
    for scenario in DATA["scenarios"]:
        got = outcome(scenario)
        assert got["shortfall"] == max(0, DATA["course"]["demand_hosts"] - got["serving_at_deadline"])
        assert got["serving_at_deadline"] + sum(got["excluded"].values()) == got["launched"]
