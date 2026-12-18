"""UpCloud's read-only preflight, run through the real CLI against a fake API (`machine`, in
conftest.py; sockets stay closed): it only reads, keeps every value private, and tells apart each
reason it cannot proceed without reading an unknown as zero."""

from __future__ import annotations

import copy
import email.utils
import json
import time
import urllib.parse
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from provider_trials import upcloud

SCOPE = "trials-workspace"
ZONE = "zone-1"
SHAPE = "GPU-16xCPU-80GB-1xRTXPRO6000"
CURRENCY = "XTS"  # the ISO code reserved for tests
RATE = 271.8281
MESSAGE = "provider-message-sentinel-9d2e"
LIMITS = {"cores": 200, "memory": 524288, "storage_maxiops": 10240, "storage_total": 40960}


def _plan(name: str, model: str, amount: int) -> dict[str, Any]:
    return {
        "name": name,
        "family": "gpu",
        "gpu_model": model,
        "gpu_amount": amount,
        "core_number": 16,
        "memory_amount": 81920,
        "storage_size": 0,
        "storage_tier": None,
        "current_offering": "yes",
    }


def _responses() -> dict[str, Any]:
    """Each read path's answer: a JSON body, or (status, body, headers), or an exception."""
    return {
        "/account": {"account": {"username": SCOPE, "credits": 125, "resource_limits": {**LIMITS, "gpus": 2}}},
        "/account/resource-usage": {"gpus": 1, "cores": 8, "memory": 65536, "storage_maxiops": 50, "storage_total": 50},
        "/plan": {
            "plans": {
                "plan": [
                    _plan(SHAPE, "NVIDIA RTX PRO 6000", 1),
                    _plan("GPU-32xCPU-160GB-2xRTXPRO6000", "NVIDIA RTX PRO 6000", 2),
                    _plan("GPU-SPOT-16xCPU-80GB-1xRTXPRO6000", "NVIDIA RTX PRO 6000", 1),
                    _plan("GPU-8xCPU-64GB-1xL40S", "NVIDIA L40S", 1),
                    {"name": "1xCPU-2GB", "core_number": 1, "memory_amount": 2048, "storage_size": 50},
                ]
            }
        },
        # The public template catalog: the fake answers `/storage/<uuid>` from it, and lists it a
        # page (the API's default, 25) at a time.
        "/storage/template": {
            "storages": {
                "storage": [
                    {
                        "uuid": upcloud.GPU_TEMPLATE,
                        "type": "template",
                        "state": "online",
                        "size": 20,
                        "license": 0,
                        "title": "Ubuntu Server 24.04 LTS (with NVIDIA drivers & CUDA)",
                    },
                ]
            }
        },
        "/network/": {
            "networks": {
                "network": [
                    {"type": "utility", "zone": ZONE},
                    {"type": "private", "zone": ZONE},
                    {"type": "public", "zone": ZONE},
                ]
            }
        },
        "/price": {
            "prices": {
                "currency": CURRENCY,
                "zone": [
                    {
                        "name": ZONE,
                        f"server_plan_{SHAPE}": {"amount": 1, "price": RATE},
                        "storage_maxiops": {"amount": 1, "price": 0.031},
                        "ipv4_address": {"amount": 1, "price": 0.3},
                    }
                ]
            }
        },
        "/server": {"servers": {"server": [{"plan": "GPU-8xCPU-64GB-1xL40S", "state": "stopped", "zone": ZONE}]}},
        "/device/availability": _supply(3),
    }


def _supply(amount: int, plan: str = SHAPE) -> dict[str, Any]:
    """The Device API's documented shape: the zone, then each plan's deployable units."""
    return {ZONE: {"gpu_plans": {plan: {"amount": amount}}}}


class FakeApi:
    def __init__(self) -> None:
        self.responses = _responses()
        self.sent: list[tuple[str, str, dict[str, str], float]] = []

    def _storage(self, path: str) -> Any:
        catalog = self.responses["/storage/template"]["storages"]["storage"]
        if path == "/storage/template":
            return {"storages": {"storage": catalog[:25]}}
        found = [t for t in catalog if t["uuid"] == path.removeprefix("/storage/")]
        return {"storage": found[0]} if found else (404, {"error": {"error_code": "STORAGE_NOT_FOUND"}}, {})

    def __call__(self, request: Any, timeout: float) -> upcloud.Reply:
        self.sent.append((request.get_method(), request.full_url, dict(request.header_items()), timeout))
        path = urllib.parse.urlsplit(request.full_url).path.removeprefix("/1.3")
        listed = path in self.responses and path != "/storage/template"
        answer = self._storage(path) if path.startswith("/storage/") and not listed else self.responses[path]
        if callable(answer):
            answer = answer()
        if isinstance(answer, BaseException):
            raise answer
        status, body, headers = answer if isinstance(answer, tuple) else (200, answer, {})
        return upcloud.Reply(status, headers, body if isinstance(body, bytes) else json.dumps(body).encode())


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi()
    monkeypatch.setattr(upcloud, "_send", fake)
    return fake


def _probe(machine: Any, **changes: Any) -> tuple[int, list[str], dict[str, Any], dict[str, Any]]:
    """Exit code, output lines, summary and private evidence of one documented command."""
    profile = machine.profile(**{"scope": SCOPE, "site": ZONE, "shape": SHAPE, **changes})
    code, out = machine.cli("probe", "upcloud", "--profile", profile)
    lines = out.splitlines()
    (evidence_file,) = (machine.host.state / "runs").iterdir()
    assert evidence_file.stat().st_mode & 0o777 == 0o600
    return code, lines, json.loads(lines[-1]), json.loads(evidence_file.read_text(encoding="utf-8"))


def test_the_documented_command_only_reads_and_keeps_every_value_private(machine: Any, api: FakeApi) -> None:
    secret = machine.credential.read_text(encoding="utf-8")
    code, lines, summary, evidence = _probe(machine)

    assert (code, lines[:-1], summary["outcome"]) == (0, [], "passed")
    assert [s["stage"] for s in summary["stages"]] == ["preflight", "quota"]
    assert (summary["created"], summary["deleted"]) == (0, 0)
    for method, url, headers, timeout in api.sent:
        parts = urllib.parse.urlsplit(url)
        assert (method, parts.scheme, parts.netloc) == ("GET", "https", "api.upcloud.com")
        assert parts.path.removeprefix("/1.3") in upcloud.READS
        assert headers["Authorization"] == f"Bearer {secret}"
        assert secret not in url and 0 < timeout <= upcloud.REQUEST_TIMEOUT_S
    assert len(api.sent) <= upcloud.MAX_REQUESTS
    for private in (secret, SCOPE, ZONE, SHAPE, "RTX", CURRENCY, str(RATE), MESSAGE, "Ubuntu"):
        assert private not in "\n".join(lines)

    settings = evidence["settings"]
    assert settings["pricing"]["currency"] == CURRENCY
    assert evidence["costs"]["plan_hourly_rate"] == RATE
    assert "every started hour is billed as a full hour" in settings["pricing"]["started_hour_rounding"]
    assert settings["pricing"]["extras"]["boot_disk"]["total"] == "unknown"
    assert (settings["allowance"]["gpu_limit"], settings["allowance"]["gpus_used"]) == (2, 1)
    assert settings["inventory"]["gpus_held"] == 1  # what the token sees, apart from the account's usage
    assert settings["availability"]["deployable_units"] == 3
    assert settings["availability"]["fresh"] is True
    assert settings["availability"]["clock"].startswith("local receipt")  # the API sent no Date
    assert settings["allocation"].startswith("not attempted")
    assert evidence["hardware"]["plan"] == SHAPE


def _set(path: str, value: Any) -> Any:
    return lambda api: api.responses.__setitem__(path, value)


def _account(**limits: Any) -> Any:
    def change(api: FakeApi) -> None:
        account = copy.deepcopy(api.responses["/account"])
        account["account"]["resource_limits"] = {**LIMITS, **limits}
        api.responses["/account"] = account

    return change


def _dated(**headers: str) -> Any:
    return _set("/device/availability", (200, _supply(3), headers))


AN_HOUR_AGO = email.utils.format_datetime(datetime.now(UTC) - timedelta(hours=1), usegmt=True)


def _usage_at_limit(api: FakeApi) -> None:
    api.responses["/account/resource-usage"]["gpus"] = 2
    api.responses["/server"] = {"servers": {"server": []}}


def _template(**changes: Any) -> Any:
    return lambda api: api.responses["/storage/template"]["storages"]["storage"][0].update(changes)


def _catalog(api: FakeApi) -> list[dict[str, Any]]:
    return api.responses["/storage/template"]["storages"]["storage"]


def _offering(value: str) -> Any:
    def change(api: FakeApi) -> None:
        for plan in api.responses["/plan"]["plans"]["plan"]:
            plan["current_offering"] = value

    return change


def _plans_without_shape(api: FakeApi) -> None:
    api.responses["/plan"]["plans"]["plan"] = [p for p in api.responses["/plan"]["plans"]["plan"] if p["name"] != SHAPE]


# Each case: a change to the API, profile changes, the diagnostic printed and the outcome.
CASES: dict[str, tuple[Any, dict[str, str], str, str]] = {
    "wrong workspace": (
        lambda api: api.responses["/account"]["account"].update(username="another-workspace"),
        {},
        "error wrong-scope scope",
        "denied",
    ),
    "token refused": (_set("/account", (401, {"error": MESSAGE}, {})), {}, "error access-denied account", "denied"),
    "plan not entitled": (_plans_without_shape, {}, "error entitlement-missing plan", "denied"),
    "plans forbidden": (_set("/plan", (403, {"error": MESSAGE}, {})), {}, "error access-denied plan", "denied"),
    "missing quota data": (_account(), {}, "error quota-unreported quota", "unknown"),
    "zero quota": (_account(gpus=0), {}, "error quota-exhausted quota", "no_capacity"),
    "usage unreported": (_set("/account/resource-usage", (403, {}, {})), {}, "error quota-unreported usage", "unknown"),
    "usage at the limit, nothing visible": (_usage_at_limit, {}, "error quota-exhausted quota", "no_capacity"),
    "cores below the plan": (_account(gpus=2, cores=1), {}, "error quota-exhausted cores", "no_capacity"),
    "memory below the plan": (_account(gpus=2, memory=1), {}, "error quota-exhausted memory", "no_capacity"),
    "boot tier below the disk": (_account(gpus=2, storage_maxiops=1), {}, "error quota-exhausted storage", "no_capacity"),
    "storage below the disk": (_account(gpus=2, storage_total=1), {}, "error quota-exhausted storage", "no_capacity"),
    "image in error": (_template(state="error"), {}, "error option-unsupported image", "unsupported"),
    "image absent": (lambda api: _catalog(api).clear(), {}, "error option-unsupported image", "unsupported"),
    "image size unreported": (lambda api: _catalog(api)[0].pop("size"), {}, "error response-unusable image", "unknown"),
    "plan no longer offered": (_offering("no"), {}, "error option-unsupported plan", "unsupported"),
    "no stock: plan omitted": (
        _set("/device/availability", {ZONE: {"gpu_plans": {}}}),
        {},
        "error no-stock availability",
        "no_capacity",
    ),
    "no stock: zero units": (_set("/device/availability", _supply(0)), {}, "error no-stock availability", "no_capacity"),
    "availability missing": (_set("/device/availability", {}), {}, "error response-unusable availability", "unknown"),
    "availability keyed by unknown names": (
        _set("/device/availability", _supply(2, plan="nvidia-a10")),
        {},
        "error response-unusable availability",
        "unknown",
    ),
    "wrong card": (
        lambda api: None,
        {"shape": "GPU-8xCPU-64GB-1xL40S"},
        "error shape-unsupported shape",
        "unsupported",
    ),
    "two cards": (
        lambda api: None,
        {"shape": "GPU-32xCPU-160GB-2xRTXPRO6000"},
        "error shape-unsupported shape",
        "unsupported",
    ),
    "spot plan": (
        lambda api: None,
        {"shape": "GPU-SPOT-16xCPU-80GB-1xRTXPRO6000"},
        "error shape-unsupported shape",
        "unsupported",
    ),
    "stale observation": (_dated(date=AN_HOUR_AGO), {}, "error observation-stale availability", "unknown"),
    "cached observation": (_dated(age="3600"), {}, "error observation-stale availability", "unknown"),
    "unreadable observation time": (_dated(date="soon"), {}, "error observation-stale availability", "unknown"),
    "rate limited": (
        _set("/device/availability", (429, {"error": MESSAGE}, {})),
        {},
        "error rate-limited availability",
        "unknown",
    ),
    "API timed out": (_set("/account", TimeoutError(MESSAGE)), {}, "error api-unavailable account", "unknown"),
    "API failing": (_set("/plan", (503, MESSAGE.encode(), {})), {}, "error api-unavailable plan", "unknown"),
    "unusable answer": (_set("/account", (200, b"[]", {})), {}, "error response-unusable account", "unknown"),
    "API unreachable": (_set("/network/", OSError(MESSAGE)), {}, "error api-unavailable network", "unknown"),
}


@pytest.mark.parametrize("case", CASES)
def test_each_reason_not_to_proceed_is_told_apart(machine: Any, api: FakeApi, case: str) -> None:
    change, profile, expected, outcome = CASES[case]
    change(api)
    code, lines, summary, _ = _probe(machine, **profile)
    assert code == 1
    assert expected in lines
    assert summary["outcome"] == outcome
    assert MESSAGE not in "\n".join(lines)
    # Nothing is retried, whatever the answer.
    paths = [urllib.parse.urlsplit(url).path for _, url, _, _ in api.sent]
    assert len(paths) == len(set(paths))


def test_the_image_is_found_however_long_the_catalog(machine: Any, api: FakeApi) -> None:
    image = _catalog(api)[0]
    others = [dict(image, uuid=f"01000000-0000-4000-8000-{i:012x}", title="Other OS") for i in range(25)]
    _catalog(api)[:] = [*others, image]  # past the first page of a list
    _, lines, summary, _ = _probe(machine)
    assert summary["outcome"] == "passed", lines


def test_unknown_is_recorded_as_unknown_never_as_zero(machine: Any, api: FakeApi) -> None:
    _account()(api)
    _dated(date=AN_HOUR_AGO)(api)
    del api.responses["/account/resource-usage"]["gpus"]
    del api.responses["/price"]["prices"]["currency"]
    # Exactly the 20 GiB minimum left: without the template's size, that may not hold the disk.
    del _catalog(api)[0]["size"]
    api.responses["/account/resource-usage"]["storage_maxiops"] = LIMITS["storage_maxiops"] - upcloud.BOOT_MIN_GIB
    code, lines, summary, evidence = _probe(machine)
    assert (code, summary["outcome"]) == (1, "unknown")
    assert {"error quota-unreported quota", "error observation-stale availability"} <= set(lines)
    assert "error response-unusable image" in lines
    settings = evidence["settings"]
    assert settings["storage"]["boot_disk_min_gib"] == "unknown"
    assert settings["allowance"]["resources"]["storage_maxiops"]["needed"] == "unknown"
    assert (settings["allowance"]["gpu_limit"], settings["allowance"]["gpus_used"]) == ("unknown", "unknown")
    assert settings["availability"]["deployable_units"] == "unknown"
    assert settings["pricing"]["currency"] == "unknown"


def test_the_deadline_bounds_a_reply_that_never_ends(machine: Any, api: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upcloud, "DEADLINE_S", 0.3)
    api.responses["/device/availability"] = lambda: time.sleep(1.5) or _supply(3)
    begun = time.monotonic()
    code, lines, summary, _ = _probe(machine)
    assert time.monotonic() - begun < 1.2
    assert (code, summary["outcome"]) == (1, "unknown")
    assert "error api-unavailable availability" in lines
