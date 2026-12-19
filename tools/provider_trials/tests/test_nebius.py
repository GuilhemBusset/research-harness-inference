"""Nebius's read-only preflight, run with the runbook's command through the real CLI against fake
Nebius services (`FakeNebius`, in place of the SDK; sockets stay closed): it only reads, keeps
every value private, and tells apart each reason it cannot proceed without reading an unknown as
zero."""

from __future__ import annotations

import copy
import importlib
import json
import re
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from provider_trials import nebius
from provider_trials.__main__ import ROOT
from provider_trials.nebius import Failure, Kind

SCOPE = "project-sentinel0trials"
TENANT = "tenant-sentinel0owner"
SITE = "region-sentinel1"
SHAPE = "1gpu-24vcpu-218gb"
PLATFORM = "gpu-rtx6000-a"
TOKEN = "nebius-access-token-sentinel-6b1f"
MESSAGE = "provider-message-sentinel-3c8a"
ACCOUNT = "serviceaccount-sentinel"
SUBNET = "vpcsubnet-sentinel"
IMAGE = "computeimage-sentinel"
COMPUTE_RATE, DISK_RATE = "2.718281", "0.031415"
GIB = 2**30

# The calls a read-only probe may make, written out here rather than taken from the module.
EXCHANGE = "iam.v1.TokenExchangeService.Exchange"
PROFILE = "iam.v1.ProfileService.Get"
PROJECT = "iam.v2.ProjectService.Get"
PLATFORMS = "compute.v1.PlatformService.List"
IMAGES = "compute.v1.ImageService.ListPublic"
NETWORKS = "vpc.v1.NetworkService.List"
SUBNETS = "vpc.v1.SubnetService.List"
QUOTAS = "quotas.v1.QuotaAllowanceService.List"
INSTANCES = "compute.v1.InstanceService.List"
ADVICE = "capacity.v1.ResourceAdviceService.List"
ESTIMATE = "billing.v1alpha1.CalculatorService.Estimate"
READ_ONLY = frozenset({PROFILE, PROJECT, PLATFORMS, IMAGES, NETWORKS, SUBNETS, QUOTAS, INSTANCES, ADVICE, ESTIMATE})
PAGED = frozenset({IMAGES, INSTANCES, ADVICE})  # read SMALL_PAGE at a time, keyed here by page token


def _allowance(name: str, limit: int, usage: int, unit: str = "", region: str = SITE) -> dict[str, Any]:
    return {
        "metadata": {"name": name},
        "spec": {"limit": str(limit), "region": region},
        "status": {"usage": str(usage), "unit": unit, "state": "STATE_ACTIVE"},
    }


def _allowances(gpus: int, scale: int) -> dict[str, Any]:
    return {
        "items": [
            _allowance("compute.instance.gpu.rtx6000", gpus, 0),
            _allowance("compute.instance.gpu.rtx6000", 0, 0, region="region-other"),  # another region's is not this one's
            _allowance("compute.instance.count", 4 * scale, 0),
            _allowance("compute.disk.count", 8 * scale, 1),
            _allowance("compute.disk.size.network-ssd", 1024 * GIB * scale, 100 * GIB, unit="byte"),
        ],
        "next_page_token": "",
    }


def _availability(available: int, level: str, age: timedelta = timedelta(seconds=60), state: str = "DATA_STATE_FRESH") -> dict[str, Any]:
    return {
        "available": available,
        "limit": 4,
        "availability_level": level,
        "data_state": state,
        "effective_at": (datetime.now(UTC) - age).isoformat().replace("+00:00", "Z"),
    }


def _advice(regular: dict[str, Any], spot: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = {"region": SITE, "compute_instance": {"platform": PLATFORM, "preset": {"name": SHAPE}, "gpu_memory_gigabytes": 96}}
    status = {"on_demand": regular, "preemptible": spot or _availability(0, "AVAILABILITY_LEVEL_LIMIT_REACHED")}
    return {"items": [{"spec": spec, "status": status}], "next_page_token": ""}


def _preset(name: str, gpus: int) -> dict[str, Any]:
    return {"name": name, "resources": {"gpu_count": gpus, "vcpu_count": 24 * gpus, "memory_gibibytes": 218 * gpus}}


def _responses() -> dict[tuple[str, str], Any]:
    """Each call's answer, as the SDK's ProtoJSON gives it, by operation and what it was asked of."""
    return {
        (PROFILE, ""): {"service_account_profile": {"info": {"metadata": {"id": ACCOUNT, "parent_id": SCOPE}}}},
        (PROJECT, ""): {
            "metadata": {"id": SCOPE, "parent_id": TENANT},
            "spec": {"region": SITE},
            "status": {"project_state": "ACTIVE"},
        },
        (PLATFORMS, ""): {
            "items": [
                {
                    "metadata": {"name": PLATFORM},
                    "spec": {"presets": [_preset(SHAPE, 1), _preset("8gpu-192vcpu-1744gb", 8)], "gpu_memory_gigabytes": 96},
                    "status": {"allowed_for_preemptibles": True},
                },
                {"metadata": {"name": "gpu-h100-sxm"}, "spec": {"presets": [_preset("1gpu-16vcpu-200gb", 1)], "gpu_memory_gigabytes": 80}},
            ],
            "next_page_token": "",
        },
        (IMAGES, ""): {
            "items": [
                {
                    "metadata": {"id": IMAGE, "created_at": "2026-11-02T10:00:00Z"},
                    "spec": {"image_family": "ubuntu24.04-cuda13.0", "recommended_platforms": [PLATFORM, "gpu-h200-sxm"]},
                    "status": {"state": "READY", "min_disk_size_bytes": str(10 * GIB), "storage_size_bytes": str(8 * GIB)},
                },
                {
                    "metadata": {"id": "computeimage-other"},
                    "spec": {"image_family": "ubuntu24.04-cuda12", "recommended_platforms": ["gpu-h100-sxm"]},
                    "status": {"state": "READY", "min_disk_size_bytes": str(10 * GIB)},
                },
            ],
            "next_page_token": "",
        },
        (NETWORKS, ""): {"items": [{"metadata": {"id": "vpcnetwork-sentinel"}, "status": {"state": "READY"}}]},
        (SUBNETS, ""): {
            "items": [
                {
                    "metadata": {"id": SUBNET},
                    "spec": {"network_id": "vpcnetwork-sentinel"},
                    # The current form, the deprecated flat `ipv4_private_cidrs` left empty.
                    "status": {
                        "state": "READY",
                        "ipv4_private_cidrs": [],
                        "ipv4_private_pools": [{"pool_id": "vpcpool-sentinel", "cidrs": ["10.0.0.0/16"]}],
                    },
                }
            ]
        },
        (QUOTAS, "project"): _allowances(gpus=2, scale=1),
        (QUOTAS, "tenant"): _allowances(gpus=8, scale=4),
        (INSTANCES, ""): {"items": [], "next_page_token": ""},
        (ADVICE, ""): _advice(_availability(3, "AVAILABILITY_LEVEL_HIGH")),
        (ESTIMATE, "compute"): {"hourly_cost": {"general": {"total": {"cost": COMPUTE_RATE}}}},
        (ESTIMATE, "disk"): {"hourly_cost": {"general": {"total": {"cost": DISK_RATE}}}},
    }


class FakeNebius:
    """The token exchange and the read-only services: it refuses any other operation, and checks
    that each read is asked of the profile's project, its tenant or its region."""

    def __init__(self) -> None:
        self.responses = _responses()
        self.exchange_answer: BaseException | None = None
        self.calls: list[tuple[str, str]] = []
        self.token = ""
        self.closed = False

    def exchange(self, credential: Path, timeout: float) -> int:
        self.calls.append((EXCHANGE, ""))
        assert 0 < timeout <= nebius.REQUEST_TIMEOUT_S
        if self.exchange_answer is not None:
            raise self.exchange_answer
        assert credential.read_text(encoding="utf-8")  # the profile's credential file, read by the SDK only
        self.token = TOKEN
        return 3600

    def read(self, operation: str, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        if operation not in READ_ONLY:
            raise AssertionError(f"not a read-only operation: {operation}")
        assert self.token == TOKEN and 0 < timeout <= nebius.REQUEST_TIMEOUT_S
        parent = request.get("parent_id")
        if operation == QUOTAS:
            key = "project" if parent == SCOPE else "tenant"
            assert parent in (SCOPE, TENANT)
        elif operation == ESTIMATE:
            key = "compute" if "compute_instance_spec" in request["resource_spec"] else "disk"
        else:
            key = request.get("page_token", "") if operation in PAGED else ""
            if operation in PAGED:  # Nebius refuses a larger page of these lists with INVALID_ARGUMENT
                assert request["page_size"] <= 100, request
            expected = {PROJECT: ("id", SCOPE), IMAGES: ("region", SITE), ADVICE: ("parent_id", TENANT)}
            field, value = expected.get(operation, ("parent_id", SCOPE) if operation != PROFILE else ("", None))
            assert not field or request[field] == value, operation
        self.calls.append((operation, key))
        answer = self.responses[operation, key]
        if isinstance(answer, BaseException):
            raise answer
        return copy.deepcopy(answer)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeNebius:
    services = FakeNebius()
    monkeypatch.setattr(nebius, "connect", lambda: services)
    return services


def _documented_command() -> list[str]:
    """The probe's words in the runbook's Verify section, which the owner runs."""
    guide = (ROOT / "docs" / "runbooks" / "provider-trials-nebius.md").read_text(encoding="utf-8")
    verify = guide.split("\n## Verify\n", 1)[1]
    (command,) = set(re.findall(r"uv run --locked python -m tools\.provider_trials (probe nebius [^\n`]*)", verify))
    return command.split()


def _probe(machine: Any, **changes: Any) -> tuple[int, list[str], dict[str, Any], str]:
    """Exit code, output lines, summary and private evidence of the documented command."""
    words = _documented_command()
    assert words[:3] == ["probe", "nebius", "--profile"] and words[3].endswith("/nebius.toml") and len(words) == 4
    profile = machine.profile("nebius", **{"scope": SCOPE, "site": SITE, "shape": SHAPE, **changes})
    code, out = machine.cli(*words[:3], profile)
    lines = out.splitlines()
    (evidence_file,) = (machine.host.state / "runs").iterdir()
    assert evidence_file.stat().st_mode & 0o777 == 0o600
    return code, lines, json.loads(lines[-1]), evidence_file.read_text(encoding="utf-8")


def test_the_documented_command_only_reads_and_keeps_every_value_private(machine: Any, fake: FakeNebius) -> None:
    secret = machine.credential.read_text(encoding="utf-8")
    code, lines, summary, text = _probe(machine)

    assert (code, summary["outcome"], lines[-2]) == (0, "passed", "decision proceed"), lines
    assert [s["stage"] for s in summary["stages"]] == ["preflight", "quota"]
    assert (summary["created"], summary["deleted"]) == (0, 0)
    for resource in ("gpu", "vm", "disk"):
        assert {f"headroom {resource} project sufficient", f"headroom {resource} tenant sufficient"} <= set(lines)
    assert {"inventory vms 0", "inventory stopped 0", "charge compute estimated", "charge disk estimated"} <= set(lines)
    assert {"budget hourly within", "budget total within"} <= set(lines)
    assert any(re.fullmatch(r"advice available age \d+s", line) for line in lines)
    # Exactly the token exchange and one call per read, each once, then the connection is closed.
    assert sorted(fake.calls) == sorted(
        [(EXCHANGE, ""), (PROFILE, ""), (PROJECT, ""), (PLATFORMS, ""), (IMAGES, ""), (NETWORKS, ""), (SUBNETS, "")]
        + [(QUOTAS, "project"), (QUOTAS, "tenant"), (INSTANCES, ""), (ADVICE, ""), (ESTIMATE, "compute"), (ESTIMATE, "disk")]
    )
    assert fake.closed
    shown = "\n".join(lines)
    for private in (secret, TOKEN, SCOPE, TENANT, SITE, SHAPE, PLATFORM, ACCOUNT, SUBNET, IMAGE, COMPUTE_RATE, DISK_RATE):
        assert private not in shown

    assert secret not in text and TOKEN not in text
    evidence = json.loads(text)
    settings = evidence["settings"]
    assert evidence["costs"]["compute_hourly"] == float(COMPUTE_RATE)
    assert evidence["costs"]["disk_hourly"] == float(DISK_RATE)
    assert evidence["hardware"]["platform"] == PLATFORM
    assert evidence["hardware"]["image_id"] == IMAGE
    assert settings["project"]["tenant"] == TENANT
    assert settings["identity"]["token_expires_in_s"] == 3600
    assert settings["advice"]["observed_at"].startswith(str(datetime.now(UTC).year))
    assert settings["headroom"]["gpu_tenant"]["quotas"][0]["limit"] == 8
    assert settings["allocation"].startswith("not attempted")


def test_a_subnet_with_only_the_deprecated_private_cidrs_is_private(machine: Any, fake: FakeNebius) -> None:
    fake.responses[SUBNETS, ""]["items"][0]["status"] = {"state": "READY", "ipv4_private_cidrs": ["10.0.0.0/16"]}
    code, lines, *_ = _probe(machine)
    assert (code, lines[-2]) == (0, "decision proceed"), lines


def test_a_removed_credential_file_stops_the_probe_before_any_exchange(machine: Any, fake: FakeNebius) -> None:
    profile = machine.profile("nebius", scope=SCOPE, site=SITE, shape=SHAPE)
    machine.credential.unlink()  # local cleanup after a revocation
    code, out = machine.cli(*_documented_command()[:3], profile)
    assert code != 0 and "error missing-path credential_file" in out.splitlines(), out
    assert fake.calls == []
    # What the runbook says the probe prints once the file is gone is what it prints.
    guide = (ROOT / "docs" / "runbooks" / "provider-trials-nebius.md").read_text(encoding="utf-8")
    removal = "`rm ~/.config/rhi-provider-trials/nebius-credentials.json`"
    after_removal = guide.split(removal, 1)[1].split("**Emergency", 1)[0]
    assert set(re.findall(r"`(error [a-z-]+ [a-z_]+)`", after_removal)) == {"error missing-path credential_file"}


def test_the_sdk_adapter_sends_reads_only(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    class Done:
        def wait(self) -> str:
            return "answer"

    class Client:
        def __init__(self, sdk: object) -> None:
            pass

        def __getattr__(self, method: str) -> Any:
            return lambda request, **kwargs: sent.append((method, kwargs)) or Done()

    protojson = types.SimpleNamespace(parse_dict=lambda data, message: message, message_to_dict=lambda message, **_: {"items": []})
    modules = {"stand.in": types.SimpleNamespace(Client=Client, Request=dict), "nebius.base.protos.json_format": protojson}
    transport = nebius.SdkTransport(modules.__getitem__)
    transport._sdk = object()  # as after the exchange
    for method in ("create", "update", "delete", "start", "stop", "create_default"):
        monkeypatch.setitem(nebius.READS, f"stand.in.Thing.{method}", ("stand.in", "Client", method, "Request"))
        with pytest.raises(nebius.Refused):
            transport.read(f"stand.in.Thing.{method}", {}, 1.0)
    with pytest.raises(nebius.Refused):
        transport.read("compute.v1.InstanceService.Delete", {}, 1.0)  # not a listed read
    assert sent == []

    monkeypatch.setitem(nebius.READS, "stand.in.Thing.List", ("stand.in", "Client", "list", "Request"))
    assert transport.read("stand.in.Thing.List", {}, 2.5) == {"items": []}
    assert sent == [("list", {"timeout": 2.5, "per_retry_timeout": 2.5, "auth_timeout": 2.5, "retries": 0})]

    # Every listed read is a read method of the pinned SDK, with its request.
    for module_name, client, method, request in nebius.READS.values():
        if module_name != "stand.in":
            module = importlib.import_module(module_name)
            assert nebius.READ_METHOD.fullmatch(method) and callable(getattr(getattr(module, client), method))
            assert getattr(module, request)


def _set(key: tuple[str, str], value: Any) -> Any:
    return lambda fake: fake.responses.__setitem__(key, value)


def _change(key: tuple[str, str], *path: str | int, value: Any) -> Any:
    def change(fake: FakeNebius) -> None:
        target = fake.responses[key]
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value

    return change


def _stopped_vms_hold_the_quota(fake: FakeNebius) -> None:
    gpus = fake.responses[QUOTAS, "project"]["items"][0]
    gpus["status"]["usage"] = gpus["spec"]["limit"]
    vm = {"status": {"state": "STOPPED"}, "spec": {"resources": {"platform": PLATFORM, "preset": SHAPE}}}
    fake.responses[INSTANCES, ""] = {"items": [vm, copy.deepcopy(vm)], "next_page_token": ""}


def _without_tenant_gpu_allowance(fake: FakeNebius) -> None:
    items = fake.responses[QUOTAS, "tenant"]["items"]
    items[:] = [a for a in items if a["metadata"]["name"] != "compute.instance.gpu.rtx6000"]


def _refused(kind: Kind) -> Failure:
    return Failure(kind, MESSAGE)


def _as_the_sdk_writes(fake: FakeNebius, key: tuple[str, str], message: Any) -> None:
    """The answer passed through the pinned SDK's ProtoJSON, as the real adapter returns it: a field
    left out comes back as its zero value."""
    from nebius.base.protos.json_format import message_to_dict, parse_dict

    parsed = parse_dict(fake.responses[key], message())
    fake.responses[key] = message_to_dict(parsed, preserving_proto_field_name=True, always_print_fields_with_no_presence=True)


def _gpu_usage_unknown(fake: FakeNebius) -> None:
    from nebius.api.nebius.quotas.v1 import ListQuotaAllowancesResponse

    status = fake.responses[QUOTAS, "project"]["items"][0]["status"]
    del status["usage"]
    status["usage_state"] = "USAGE_STATE_UNKNOWN"
    _as_the_sdk_writes(fake, (QUOTAS, "project"), ListQuotaAllowancesResponse)


def _advice_unknown(fake: FakeNebius) -> None:
    from nebius.api.nebius.capacity.v1 import ListResourceAdviceResponse

    regular = _availability(0, "AVAILABILITY_LEVEL_UNKNOWN")
    del regular["available"]
    fake.responses[ADVICE, ""] = _advice(regular)
    _as_the_sdk_writes(fake, (ADVICE, ""), ListResourceAdviceResponse)


def _image_without_minimum(fake: FakeNebius) -> None:
    from nebius.api.nebius.compute.v1 import ListImagesResponse

    del fake.responses[IMAGES, ""]["items"][0]["status"]["min_disk_size_bytes"]  # its storage size stays
    _as_the_sdk_writes(fake, (IMAGES, ""), ListImagesResponse)


HIGH = _availability(0, "AVAILABILITY_LEVEL_LIMIT_REACHED")
# Each case: a change to the fake, profile changes, the lines printed, the decision and the outcome.
CASES: dict[str, tuple[Any, dict[str, Any], set[str], str, str]] = {
    "wrong project": (_set((PROJECT, ""), _refused(Kind.NOT_FOUND)), {}, {"error wrong-scope scope"}, "blocked", "denied"),
    "project in another region": (
        _change((PROJECT, ""), "spec", "region", value="region-other"),
        {},
        {"error wrong-scope site"},
        "blocked",
        "denied",
    ),
    "expired identity": (
        lambda fake: setattr(fake, "exchange_answer", _refused(Kind.UNAUTHENTICATED)),
        {},
        {"error credential-refused credential_file"},
        "blocked",
        "denied",
    ),
    "a user, not the project's service account": (
        _set((PROFILE, ""), {"user_profile": {"id": "useraccount-sentinel"}}),
        {},
        {"error wrong-scope account"},
        "blocked",
        "denied",
    ),
    "insufficient rights": (_set((PLATFORMS, ""), _refused(Kind.DENIED)), {}, {"error access-denied platform"}, "blocked", "denied"),
    "platform not in the project": (
        lambda fake: fake.responses[PLATFORMS, ""]["items"].pop(0),
        {},
        {"error entitlement-missing platform"},
        "blocked",
        "denied",
    ),
    "another card's preset": ((lambda fake: None), {"shape": "1gpu-16vcpu-200gb"}, {"error shape-unsupported shape"}, "blocked", "unsupported"),
    "eight cards": ((lambda fake: None), {"shape": "8gpu-192vcpu-1744gb"}, {"error shape-unsupported shape"}, "blocked", "unsupported"),
    "no CUDA image for the platform": (
        _change((IMAGES, ""), "items", 0, "spec", "recommended_platforms", value=["gpu-h200-sxm"]),
        {},
        {"error option-unsupported image"},
        "blocked",
        "unsupported",
    ),
    "a CUDA image that marks the platform unsupported": (
        lambda fake: fake.responses[IMAGES, ""]["items"][0]["spec"].update(recommended_platforms=[], unsupported_platforms={PLATFORM: "no"}),
        {},
        {"error option-unsupported image"},
        "blocked",
        "unsupported",
    ),
    "image without a minimum disk size": (_image_without_minimum, {}, {"error response-unusable image"}, "inconclusive", "unknown"),
    "no private subnet": (_set((SUBNETS, ""), {"items": []}), {}, {"error option-unsupported network"}, "blocked", "unsupported"),
    "zero quota": (
        _change((QUOTAS, "project"), "items", 0, "spec", "limit", value="0"),
        {},
        {"error quota-exhausted quota", "headroom gpu project insufficient"},
        "blocked",
        "no_capacity",
    ),
    "tenant quota used up, project allowance unused": (
        _change((QUOTAS, "tenant"), "items", 0, "status", "usage", value="8"),
        {},
        {"error quota-exhausted quota", "headroom gpu project sufficient", "headroom gpu tenant insufficient"},
        "blocked",
        "no_capacity",
    ),
    "stopped inventory uses up the quota": (
        _stopped_vms_hold_the_quota,
        {},
        {"error quota-exhausted quota", "headroom gpu project insufficient", "inventory stopped 2", "notice stopped-inventory inventory"},
        "blocked",
        "no_capacity",
    ),
    "high quota, no stock": (
        _set((ADVICE, ""), _advice(HIGH)),
        {},
        {"error no-stock availability", "headroom gpu project sufficient", "headroom gpu tenant sufficient"},
        "blocked",
        "no_capacity",
    ),
    "preemptible-only offers": (
        _set((ADVICE, ""), _advice(HIGH, _availability(5, "AVAILABILITY_LEVEL_HIGH"))),
        {},
        {"error preemptible-only availability"},
        "blocked",
        "no_capacity",
    ),
    "preemptible offer seen too long ago": (
        _set((ADVICE, ""), _advice(HIGH, _availability(5, "AVAILABILITY_LEVEL_HIGH", age=timedelta(hours=2)))),
        {},
        {"error no-stock availability"},
        "blocked",
        "no_capacity",
    ),
    "advisor cannot tell": (_advice_unknown, {}, {"error observation-missing availability"}, "inconclusive", "unknown"),
    "GPU usage not counted": (
        _gpu_usage_unknown,
        {},
        {"error quota-unreported quota", "headroom gpu project unavailable"},
        "inconclusive",
        "unknown",
    ),
    "stale advice": (
        _set((ADVICE, ""), _advice(_availability(3, "AVAILABILITY_LEVEL_HIGH", age=timedelta(hours=2)))),
        {},
        {"error observation-stale availability"},
        "inconclusive",
        "unknown",
    ),
    "advice the advisor marks stale": (
        _set((ADVICE, ""), _advice(_availability(3, "AVAILABILITY_LEVEL_HIGH", state="DATA_STATE_STALE"))),
        {},
        {"error observation-stale availability"},
        "inconclusive",
        "unknown",
    ),
    "missing advice": (_set((ADVICE, ""), {"items": []}), {}, {"error observation-missing availability", "advice missing"}, "inconclusive", "unknown"),
    "missing tenant allowance": (
        _without_tenant_gpu_allowance,
        {},
        {"error quota-unreported tenant", "headroom gpu tenant unavailable", "headroom gpu project sufficient"},
        "inconclusive",
        "unknown",
    ),
    "tenant data out of the identity's reach": (
        _set((QUOTAS, "tenant"), _refused(Kind.DENIED)),
        {},
        {"error access-denied tenant", "headroom gpu tenant unavailable"},
        "inconclusive",
        "unknown",
    ),
    "missing price": (
        _set((ESTIMATE, "compute"), {"hourly_cost": {}}),
        {},
        {"error response-unusable price", "charge compute unavailable", "charge disk estimated", "budget hourly unavailable"},
        "inconclusive",
        "unknown",
    ),
    "over the hourly bound": ((lambda fake: None), {"max_hourly_usd": 1.5}, {"error budget-exceeded max_hourly_usd", "budget hourly over"}, "blocked", "unsupported"),
    "throttled advice": (
        _set((ADVICE, ""), _refused(Kind.THROTTLED)),
        {},
        {"error rate-limited availability", "advice missing"},
        "inconclusive",
        "unknown",
    ),
    "throttled preflight": (_set((PLATFORMS, ""), _refused(Kind.THROTTLED)), {}, {"error rate-limited platform"}, "inconclusive", "unknown"),
    "API unreachable": (
        lambda fake: setattr(fake, "exchange_answer", _refused(Kind.UNAVAILABLE)),
        {},
        {"error api-unavailable account"},
        "inconclusive",
        "unknown",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_each_reason_not_to_proceed_is_told_apart(machine: Any, fake: FakeNebius, case: str) -> None:
    change, profile, expected, decision, outcome = CASES[case]
    change(fake)
    code, lines, summary, text = _probe(machine, **profile)
    assert (code, lines[-2], summary["outcome"]) == (1, f"decision {decision}", outcome), lines
    assert expected <= set(lines), lines
    assert MESSAGE not in "\n".join(lines)
    assert TOKEN not in text
    assert len(fake.calls) == len(set(fake.calls))  # nothing is retried
    assert fake.closed


def test_the_cuda_image_is_found_on_a_later_page(machine: Any, fake: FakeNebius) -> None:
    """Nebius answers the public images a page at a time: the probe reads on until the family appears."""
    first = fake.responses[IMAGES, ""]
    fake.responses[IMAGES, ""] = {"items": [first["items"][1]], "next_page_token": "page-2"}
    fake.responses[IMAGES, "page-2"] = {"items": [first["items"][0]], "next_page_token": ""}
    code, lines, summary, _ = _probe(machine)
    assert (code, lines[-2], summary["outcome"]) == (0, "decision proceed", "passed"), lines
    assert [key for operation, key in fake.calls if operation == IMAGES] == ["", "page-2"]


def test_an_image_list_longer_than_the_page_bound_stays_incomplete(machine: Any, fake: FakeNebius) -> None:
    """Past `LIST_PAGES` pages without the family, the answer is unusable, never "unsupported"."""
    other = fake.responses[IMAGES, ""]["items"][1]
    for page in range(nebius.LIST_PAGES):
        key = f"page-{page}" if page else ""
        fake.responses[IMAGES, key] = {"items": [other], "next_page_token": f"page-{page + 1}"}
    code, lines, summary, _ = _probe(machine)
    assert (code, lines[-2], summary["outcome"]) == (1, "decision inconclusive", "unknown"), lines
    assert "error response-unusable image" in lines
    assert len([1 for operation, _ in fake.calls if operation == IMAGES]) == nebius.LIST_PAGES


def test_a_cuda_image_that_recommends_no_platform_is_accepted(machine: Any, fake: FakeNebius) -> None:
    """A region can list the family with an empty `recommended_platforms`: the family is Nebius's
    recommendation for every GPU platform, so the probe goes on."""
    fake.responses[IMAGES, ""]["items"][0]["spec"]["recommended_platforms"] = []
    code, lines, summary, _ = _probe(machine)
    assert (code, lines[-2], summary["outcome"]) == (0, "decision proceed", "passed"), lines


def test_the_vms_and_the_advice_are_read_a_page_at_a_time(machine: Any, fake: FakeNebius) -> None:
    """The VM list and the advice also refuse a page of 1000: a VM and the advice on a second page count."""
    advice = fake.responses[ADVICE, ""]
    fake.responses[ADVICE, ""] = {"items": [], "next_page_token": "advice-2"}
    fake.responses[ADVICE, "advice-2"] = advice
    vm = {"metadata": {"id": "computeinstance-a"}, "spec": {"resources": {"platform": PLATFORM, "preset": SHAPE}}, "status": {"state": "RUNNING"}}
    fake.responses[INSTANCES, ""] = {"items": [], "next_page_token": "vms-2"}
    fake.responses[INSTANCES, "vms-2"] = {"items": [vm], "next_page_token": ""}
    code, lines, summary, _ = _probe(machine)
    assert (code, lines[-2], summary["outcome"]) == (0, "decision proceed", "passed"), lines
    assert "inventory vms 1" in lines and "advice available age 60s" in lines, lines
