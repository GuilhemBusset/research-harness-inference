"""Nebius's read-only preflight (docs/runbooks/provider-trials-nebius.md), dispatched by

    uv run --locked python -m tools.provider_trials probe nebius --profile <nebius-profile>

It asks Nebius AI Cloud whether the profile's project (`scope`) and region (`site`) could host one
regular, non-preemptible VM of the preset `shape` with a single NVIDIA RTX PRO 6000 (96 GB), and it
changes nothing. Every exchange goes through one seam, `Transport`. Its real adapter,
`SdkTransport`, is Nebius's pinned Python SDK: it exchanges the service account's authorized key in
`credential_file` for a short-lived access token, then sends only the reads listed in `READS`, each
a `get`, `list` or `estimate` method, refusing any other before it is sent. Each call has its own
timeout and is never retried (the SDK's retries are off); the run has a deadline and a cap on calls,
one per question.

Two stages, in order:

- **preflight**: the token exchange (the identity); the caller is a service account of the project
  itself; the project is the profile's, active, and in the profile's region; the project lists an
  RTX PRO 6000 platform (`PLATFORMS`) with 96 GB, and `shape` is one of its presets, with one GPU;
  the region's public images hold a ready image of the CUDA family `IMAGE_FAMILY` recommended for
  that platform and preset, whose reported minimum disk size fits the boot disk (`BOOT_DISK_GIB` of
  `BOOT_DISK_TYPE`); the project has a ready private subnet (private CIDRs in its pools, or in
  the deprecated flat list), so the VM needs no public address.
- **quota**: kept apart. The headroom of the regular GPU, the VM count and the disks (count and
  size), each at both levels that limit it, the project's allowance and the tenant's, in the
  region: sufficient, insufficient or unavailable, never a guess (a usage Nebius says it could not
  count is unavailable, never zero). The project's VMs, stopped ones included, which hold quota
  until they are deleted. The Capacity Advisor's timestamped advice for a regular VM of the
  preset, shown as its age: available, no stock, preemptible only (a preemptible offer judged by
  its own timestamp), stale or missing (an availability the advisor says it cannot tell is
  missing, never no stock). The calculator's estimated compute and disk charges, apart, against the profile's
  `max_hourly_usd` and, over `deadline_minutes`, `max_total_usd`.

The terminal gets fixed vocabulary only: the diagnostics (`results.Code`, `results.Field`), the
report's lines (`Line`), the decision (proceed, blocked or inconclusive) and the summary.
Everything else (the project, tenant and resource IDs, the region, the platform's details, the
absolute times, the charges, the provider's own messages) goes to the private evidence under the
state folder (`results.write_evidence`). The access token never leaves the adapter.
"""

from __future__ import annotations

import dataclasses
import importlib
import logging
import os
import re
import time
import warnings
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from .results import (
    Code,
    Diagnostic,
    Field,
    Outcome,
    PrivateEvidence,
    Provider,
    Stage,
    StageRecord,
    Summary,
    summarize,
    write_evidence,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from .__main__ import Host
    from .config import Profile

# The hardware: NVIDIA RTX PRO 6000 Blackwell Server Edition, 96 GB, on its two platforms (one per
# region; Nebius's VM types). The quota of its GPUs on regular VMs, and the image family Nebius
# recommends for both platforms (boot disk images, "Images for GPU VMs").
PLATFORMS = frozenset({"gpu-rtx6000", "gpu-rtx6000-a"})
# The probe's evidence says where it came from (`compare` tells it from a trial's and a fixture's).
ORIGIN = "Nebius AI Cloud API through the pinned Python SDK: a token exchange, then read-only calls"
GPU_MEMORY_GB = 96
GPU_QUOTA = "compute.instance.gpu.rtx6000"
IMAGE_FAMILY = "ubuntu24.04-cuda13.0"
# The boot disk a trial VM gets: the size of an AWS GPU pool's volume (src/rhi/pools/group.py).
BOOT_DISK_GIB = 150
BOOT_DISK_TYPE = "NETWORK_SSD"
GIB = 2**30


class Resource(StrEnum):
    GPU = "gpu"
    VM = "vm"
    DISK = "disk"


class Level(StrEnum):
    """The two allowances that limit a quota in a region: the project's and the tenant's."""

    PROJECT = "project"
    TENANT = "tenant"


# What one trial VM needs of each quota (Compute's quotas): (name, amount, unit kind).
NEEDS: dict[Resource, tuple[tuple[str, int, str], ...]] = {
    Resource.GPU: ((GPU_QUOTA, 1, "count"),),
    Resource.VM: (("compute.instance.count", 1, "count"),),
    Resource.DISK: (("compute.disk.count", 1, "count"), ("compute.disk.size.network-ssd", BOOT_DISK_GIB, "size")),
}
RESOURCE_FIELDS = {Resource.GPU: Field.QUOTA, Resource.VM: Field.INSTANCES, Resource.DISK: Field.STORAGE}
# A usage Nebius could not count (its quota region unreachable) or that does not apply: unavailable.
UNCOUNTED_USAGE = frozenset({"USAGE_STATE_UNKNOWN", "USAGE_STATE_NOT_APPLICABLE"})
SIZE_UNITS = {"b": 1, "byte": 1, "bytes": 1, "gib": GIB, "gibibyte": GIB, "gibibytes": GIB}

# The only calls the probe makes: the token exchange, then these reads. Each maps to the SDK's
# module, client, method and request; the adapter refuses a method that is not a read.
EXCHANGE = "iam.v1.TokenExchangeService.Exchange"
READS: dict[str, tuple[str, str, str, str]] = {
    "iam.v1.ProfileService.Get": ("nebius.api.nebius.iam.v1", "ProfileServiceClient", "get", "GetProfileRequest"),
    "iam.v2.ProjectService.Get": ("nebius.api.nebius.iam.v2", "ProjectServiceClient", "get", "GetProjectRequest"),
    "compute.v1.PlatformService.List": (
        "nebius.api.nebius.compute.v1",
        "PlatformServiceClient",
        "list",
        "ListPlatformsRequest",
    ),
    "compute.v1.ImageService.ListPublic": ("nebius.api.nebius.compute.v1", "ImageServiceClient", "list_public", "ListPublicRequest"),
    "vpc.v1.NetworkService.List": ("nebius.api.nebius.vpc.v1", "NetworkServiceClient", "list", "ListNetworksRequest"),
    "vpc.v1.SubnetService.List": ("nebius.api.nebius.vpc.v1", "SubnetServiceClient", "list", "ListSubnetsRequest"),
    "quotas.v1.QuotaAllowanceService.List": (
        "nebius.api.nebius.quotas.v1",
        "QuotaAllowanceServiceClient",
        "list",
        "ListQuotaAllowancesRequest",
    ),
    "compute.v1.InstanceService.List": ("nebius.api.nebius.compute.v1", "InstanceServiceClient", "list", "ListInstancesRequest"),
    "capacity.v1.ResourceAdviceService.List": (
        "nebius.api.nebius.capacity.v1",
        "ResourceAdviceServiceClient",
        "list",
        "ListResourceAdviceRequest",
    ),
    "billing.v1alpha1.CalculatorService.Estimate": (
        "nebius.api.nebius.billing.v1alpha1",
        "CalculatorServiceClient",
        "estimate",
        "EstimateRequest",
    ),
}
READ_METHOD = re.compile(r"(?:get|list|estimate)(?:_[a-z]+)*")
USER_AGENT = "rhi-provider-trials"

REQUEST_TIMEOUT_S = 10.0
DEADLINE_S = 60.0
LIST_PAGES = 5  # the lists read page by page (public images, the project's VMs, the advice)
SMALL_PAGE = 100  # those services refuse a larger page_size (INVALID_ARGUMENT) where other lists take PAGE
MAX_CALLS = 10 + 3 * LIST_PAGES  # the exchange, nine reads asked once, and the three paged lists
PAGE = 1000
ADVICE_FRESH_S = 1800  # advice older than this, by its own timestamp, is stale
CLOCK_SKEW_S = 120
UNKNOWN = "unknown"
NOT_ATTEMPTED = "not attempted: a read-only probe allocates nothing and proves no allocation"
CURRENCY = "not reported by the calculator: USD for every customer but companies from Israel (Nebius pricing)"


# The seam: what the probe asks of Nebius, and how a call fails.


class Kind(StrEnum):
    UNAUTHENTICATED = "unauthenticated"
    DENIED = "denied"
    NOT_FOUND = "not-found"
    THROTTLED = "throttled"
    UNUSABLE = "unusable"
    UNAVAILABLE = "unavailable"


class Failure(Exception):
    """A call that Nebius answered with an error, or that did not finish: its kind, and what was said (private)."""

    def __init__(self, kind: Kind, message: str = "") -> None:
        super().__init__(kind)
        self.kind, self.message = kind, message


class Unreadable(Exception):
    """The credential file is not a service account's authorized key credentials."""


class Refused(Exception):
    """A call that is not one of the probe's reads: never sent."""


class Transport(Protocol):
    def exchange(self, credential: Path, timeout: float) -> int | None:
        """Exchange the credential for an access token, kept inside; the seconds it lasts, if told."""
        ...

    def read(self, operation: str, request: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        """One read, its answer as ProtoJSON with proto field names (64-bit integers as strings)."""
        ...

    def close(self) -> None: ...


# gRPC status codes, by name, to what they mean for a read.
STATUS_KINDS = {
    "UNAUTHENTICATED": Kind.UNAUTHENTICATED,
    "PERMISSION_DENIED": Kind.DENIED,
    "NOT_FOUND": Kind.NOT_FOUND,
    "RESOURCE_EXHAUSTED": Kind.THROTTLED,
    "INVALID_ARGUMENT": Kind.UNUSABLE,
    "FAILED_PRECONDITION": Kind.UNUSABLE,
    "OUT_OF_RANGE": Kind.UNUSABLE,
    "UNIMPLEMENTED": Kind.UNUSABLE,
}


def _status(error: BaseException) -> str:
    """The gRPC status code's name of an SDK error (`RequestError.status.code`, or a gRPC error's `code()`)."""
    code, getter = getattr(getattr(error, "status", None), "code", None), getattr(error, "code", None)
    if code is None and callable(getter):
        try:
            code = getter()
        except Exception:  # noqa: BLE001 - an error that cannot name its code is unavailable
            code = None
    return str(getattr(code, "name", ""))


class SdkTransport:
    """The real adapter: Nebius's Python SDK, imported only here. The token stays in this object."""

    def __init__(self, importer: Callable[[str], Any] = importlib.import_module) -> None:
        self._import = importer
        self._sdk: Any = None
        self._open: list[Any] = []

    def _quiet(self) -> None:
        # Nothing the SDK or gRPC logs reaches the terminal: it may quote a provider's answer.
        os.environ.setdefault("GRPC_VERBOSITY", "NONE")
        logger = logging.getLogger("nebius")
        logger.addHandler(logging.NullHandler())
        logger.propagate = False

    @staticmethod
    def _sdk_call(step: Callable[[], Any]) -> Any:
        """One step through the SDK, building a client or waiting for a call: whatever it raises is
        a `Failure`, sorted by its gRPC status, its text kept for the private evidence."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return step()
        except Exception as error:  # noqa: BLE001 - every failure is sorted by its status, its text kept private
            raise Failure(STATUS_KINDS.get(_status(error), Kind.UNAVAILABLE), f"{type(error).__name__}: {error}") from None

    @staticmethod
    def _bounds(timeout: float) -> dict[str, Any]:
        return {"timeout": timeout, "per_retry_timeout": timeout, "auth_timeout": timeout, "retries": 0}

    def exchange(self, credential: Path, timeout: float) -> int | None:
        self._quiet()
        try:
            reader = self._import("nebius.base.service_account.credentials_file").Reader(credential)
            request = reader.get_exchange_token_request()
        except Exception:  # noqa: BLE001 - the reader's message may quote the file
            raise Unreadable from None
        sdk, channel = self._import("nebius.sdk"), self._import("nebius.aio.channel")
        bootstrap = self._sdk_call(lambda: sdk.SDK(credentials=channel.NoCredentials(), user_agent_prefix=USER_AGENT))
        self._open.append(bootstrap)
        client = self._import("nebius.api.nebius.iam.v1").TokenExchangeServiceClient(bootstrap)
        response = self._sdk_call(lambda: client.exchange(request, **self._bounds(timeout)).wait())
        token = getattr(response, "access_token", "")
        if not isinstance(token, str) or not token or str(getattr(response, "token_type", "")).lower() != "bearer":
            raise Failure(Kind.UNUSABLE, "the exchange returned no bearer token")
        # A static token: never renewed, and never seen outside this object.
        self._sdk = self._sdk_call(lambda: sdk.SDK(credentials=token, user_agent_prefix=USER_AGENT))
        self._open.append(self._sdk)
        expires = getattr(response, "expires_in", None)
        return expires if type(expires) is int and expires > 0 else None

    def read(self, operation: str, request: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        entry = READS.get(operation)
        if entry is None or not READ_METHOD.fullmatch(entry[2]) or self._sdk is None:
            raise Refused(operation)
        module_name, client_name, method, request_name = entry
        module = self._import(module_name)
        protojson = self._import("nebius.base.protos.json_format")
        try:
            message = protojson.parse_dict(dict(request), getattr(module, request_name)())
        except Exception as error:  # noqa: BLE001 - a request the SDK cannot build is never sent
            raise Failure(Kind.UNUSABLE, f"{type(error).__name__}") from None
        call = getattr(getattr(module, client_name)(self._sdk), method)
        response = self._sdk_call(lambda: call(message, **self._bounds(timeout)).wait())
        return self._sdk_call(
            lambda: protojson.message_to_dict(response, preserving_proto_field_name=True, always_print_fields_with_no_presence=True)
        )

    def close(self) -> None:
        for sdk in reversed(self._open):
            try:
                sdk.sync_close()
            except Exception:  # noqa: BLE001, S112 - closing is best effort: the run's result stands
                continue
        self._open.clear()
        self._sdk = None


def connect() -> Transport:
    """The probe's one way out. A test replaces this function; nothing else opens a connection."""
    return SdkTransport()


# What the terminal shows besides the diagnostics: fixed words, and at most one count.


class Topic(StrEnum):
    HEADROOM = "headroom"
    INVENTORY = "inventory"
    ADVICE = "advice"
    CHARGE = "charge"
    BUDGET = "budget"
    DECISION = "decision"


class Word(StrEnum):
    VMS = "vms"
    STOPPED = "stopped"
    AGE = "age"
    COMPUTE = "compute"
    DISK = "disk"
    HOURLY = "hourly"
    TOTAL = "total"


class State(StrEnum):
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"
    UNAVAILABLE = "unavailable"
    ESTIMATED = "estimated"
    WITHIN = "within"
    OVER = "over"


class Advice(StrEnum):
    AVAILABLE = "available"
    NO_STOCK = "no-stock"
    PREEMPTIBLE_ONLY = "preemptible-only"
    STALE = "stale"
    MISSING = "missing"


class Decision(StrEnum):
    PROCEED = "proceed"
    BLOCKED = "blocked"
    INCONCLUSIVE = "inconclusive"


WORDS = (Topic, Word, State, Advice, Decision, Resource, Level)


@dataclasses.dataclass(frozen=True)
class Line:
    words: tuple[StrEnum, ...]
    count: int | None = None
    unit: str = ""

    def __post_init__(self) -> None:
        # Like a diagnostic, a line holds only the vocabulary: a plain string, which could carry anything, is refused.
        if not self.words or not all(type(word) in WORDS for word in self.words):
            raise TypeError("a line holds only the report's words")
        if not (self.count is None or (type(self.count) is int and self.count >= 0)) or self.unit not in ("", "s"):
            raise TypeError("a line's count is a non-negative integer, in seconds or none")

    def render(self) -> str:
        return " ".join(self.words) + ("" if self.count is None else f" {self.count}{self.unit}")


DECISIONS = {
    Outcome.PASSED: Decision.PROCEED,
    Outcome.DENIED: Decision.BLOCKED,
    Outcome.UNSUPPORTED: Decision.BLOCKED,
    Outcome.NO_CAPACITY: Decision.BLOCKED,
}
# The outcome a stage ends with when several findings disagree: a conclusive block first.
PRECEDENCE = (Outcome.DENIED, Outcome.UNSUPPORTED, Outcome.NO_CAPACITY, Outcome.FAILED, Outcome.UNKNOWN)


class Stop(Exception):
    """A question ends here, with this outcome and diagnostic."""

    def __init__(self, outcome: Outcome, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.render())
        self.outcome, self.diagnostic = outcome, diagnostic


def _get(data: object, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _items(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    items = data.get("items", [])
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _complete(data: Mapping[str, Any]) -> bool:
    return not data.get("next_page_token")


def _count(value: object) -> int | None:
    """A count: ProtoJSON writes 64-bit integers as strings."""
    if type(value) is int:
        return value if value >= 0 else None
    return int(value) if isinstance(value, str) and value.isdigit() else None


def _cidrs(subnet: object, kind: str) -> list[str]:
    """A subnet's IPv4 CIDRs of a kind (private, public): from its pools (`ipv4_<kind>_pools[].cidrs`),
    and from the deprecated flat list (`ipv4_<kind>_cidrs`) while Nebius still fills it."""
    pools = _get(subnet, "status", f"ipv4_{kind}_pools")
    found = [c for pool in (pools if isinstance(pools, list) else []) for c in (_get(pool, "cidrs") or []) if isinstance(c, str)]
    flat = _get(subnet, "status", f"ipv4_{kind}_cidrs")
    return [c for c in [*found, *(flat if isinstance(flat, list) else [])] if isinstance(c, str) and c]


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _usd(value: object) -> float | None:
    try:
        amount = Decimal(value) if isinstance(value, str) and value.strip() else None
    except InvalidOperation:
        return None
    return float(amount) if amount is not None and amount.is_finite() and amount >= 0 else None


# The advisor's availability levels that state an answer; UNSPECIFIED and UNKNOWN mean it has none.
ADVICE_LEVELS = frozenset(
    {"AVAILABILITY_LEVEL_HIGH", "AVAILABILITY_LEVEL_MEDIUM", "AVAILABILITY_LEVEL_LOW", "AVAILABILITY_LEVEL_LIMIT_REACHED"}
)


@dataclasses.dataclass(frozen=True)
class Observation:
    """One of the advisor's availabilities (on demand, preemptible), judged by its own timestamp."""

    moment: datetime | None
    age: float | None
    available: int | None
    level: object
    counted: bool  # the advisor has data, and an availability level that says something
    fresh: bool  # not marked stale, and its own timestamp within the bound


def _observation(data: object, now: datetime) -> Observation:
    moment = _moment(_get(data, "effective_at"))
    age = None if moment is None else (now - moment).total_seconds()
    state, level = _get(data, "data_state"), _get(data, "availability_level")
    counted = isinstance(data, dict) and state in ("DATA_STATE_FRESH", "DATA_STATE_STALE") and level in ADVICE_LEVELS
    fresh = state == "DATA_STATE_FRESH" and age is not None and -CLOCK_SKEW_S <= age <= ADVICE_FRESH_S
    return Observation(moment, age, _count(_get(data, "available")), level, counted, fresh)


@dataclasses.dataclass
class Session:
    transport: Transport
    deadline: float  # time.monotonic()
    calls: list[dict[str, Any]] = dataclasses.field(default_factory=list)  # private
    messages: list[str] = dataclasses.field(default_factory=list)  # what the provider said: private
    token_expires_in_s: int | None = None

    def _remaining(self, field: Field) -> float:
        remaining = self.deadline - time.monotonic()
        if len(self.calls) >= MAX_CALLS or remaining <= 0:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.API_UNAVAILABLE, field))
        return min(REQUEST_TIMEOUT_S, remaining)

    def _late(self, operation: str, field: Field) -> None:
        if time.monotonic() > self.deadline:
            self.messages.append(f"{operation}: the probe's deadline passed")
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.API_UNAVAILABLE, field))

    def exchange(self, credential: Path | None) -> None:
        field = Field.CREDENTIAL_FILE
        timeout = self._remaining(field)
        record: dict[str, Any] = {"operation": EXCHANGE, "result": None}
        self.calls.append(record)
        try:
            if credential is None:
                raise Unreadable
            self.token_expires_in_s = self.transport.exchange(credential, timeout)
        except Unreadable:
            record["result"] = "unreadable"
            raise Stop(Outcome.FAILED, Diagnostic(Code.CREDENTIAL_UNREADABLE, field)) from None
        except Failure as failure:
            record["result"] = failure.kind.value
            self.messages.append(f"{EXCHANGE}: {failure.message}")
            if failure.kind in (Kind.UNAUTHENTICATED, Kind.DENIED, Kind.NOT_FOUND):
                raise Stop(Outcome.DENIED, Diagnostic(Code.CREDENTIAL_REFUSED, field)) from None
            raise Stop(Outcome.UNKNOWN, self._diagnostic(failure.kind, Field.ACCOUNT)) from None
        record["result"] = "ok"
        self._late(EXCHANGE, field)

    @staticmethod
    def _diagnostic(kind: Kind, field: Field) -> Diagnostic:
        codes = {Kind.THROTTLED: Code.RATE_LIMITED, Kind.UNUSABLE: Code.RESPONSE_UNUSABLE, Kind.NOT_FOUND: Code.RESPONSE_UNUSABLE}
        return Diagnostic(codes.get(kind, Code.API_UNAVAILABLE), field)

    def read(
        self,
        operation: str,
        request: Mapping[str, Any],
        field: Field,
        *,
        in_project: bool = True,
        not_found: Stop | None = None,
    ) -> dict[str, Any]:
        """One read's answer, or a Stop: a refusal of a read in the project blocks the trial; one of the
        tenant's data or of the calculator leaves it unknown."""
        if operation not in READS:
            raise ValueError("not a read")  # a programming error, never a provider's answer
        timeout = self._remaining(field)
        record: dict[str, Any] = {"operation": operation, "field": field.value, "result": None}
        self.calls.append(record)
        try:
            data = self.transport.read(operation, request, timeout)
        except Failure as failure:
            record["result"] = failure.kind.value
            self.messages.append(f"{operation}: {failure.message}")
            if failure.kind == Kind.UNAUTHENTICATED:
                raise Stop(Outcome.DENIED, Diagnostic(Code.CREDENTIAL_REFUSED, Field.CREDENTIAL_FILE)) from None
            if failure.kind == Kind.DENIED:
                raise Stop(Outcome.DENIED if in_project else Outcome.UNKNOWN, Diagnostic(Code.ACCESS_DENIED, field)) from None
            if failure.kind == Kind.NOT_FOUND and not_found is not None:
                raise not_found from None
            raise Stop(Outcome.UNKNOWN, self._diagnostic(failure.kind, field)) from None
        record["result"] = "ok"
        self._late(operation, field)
        if not isinstance(data, dict):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, field))
        return data


@dataclasses.dataclass
class Probe:
    profile: Profile
    session: Session
    diagnostics: list[Diagnostic] = dataclasses.field(default_factory=list)
    lines: list[Line] = dataclasses.field(default_factory=list)
    hardware: dict[str, Any] = dataclasses.field(default_factory=dict)
    settings: dict[str, Any] = dataclasses.field(default_factory=dict)
    costs: dict[str, float] = dataclasses.field(default_factory=dict)
    tenant: str = ""
    platform: str = ""

    # The preflight: each finding ends it.

    def preflight(self) -> Outcome:
        profile, read = self.profile, self.session.read
        self.session.exchange(profile.credential_path)
        self.settings["identity"] = {"token_expires_in_s": self.session.token_expires_in_s or UNKNOWN}

        account = _get(read("iam.v1.ProfileService.Get", {}, Field.ACCOUNT), "service_account_profile", "info")
        account_id, home = _get(account, "metadata", "id"), _get(account, "metadata", "parent_id")
        self.settings["identity"].update(service_account=account_id or UNKNOWN, service_account_project=home or UNKNOWN)
        if not isinstance(account, dict) or home != profile.scope:  # a user, or another project's account
            raise Stop(Outcome.DENIED, Diagnostic(Code.WRONG_SCOPE, Field.ACCOUNT))

        wrong = Stop(Outcome.DENIED, Diagnostic(Code.WRONG_SCOPE, Field.SCOPE))
        project = read("iam.v2.ProjectService.Get", {"id": profile.scope}, Field.SCOPE, not_found=wrong)
        region, state = _get(project, "spec", "region"), _get(project, "status", "project_state")
        self.tenant = str(_get(project, "metadata", "parent_id") or "")
        self.settings["project"] = {"id": profile.scope, "tenant": self.tenant or UNKNOWN, "region": region, "state": state}
        if _get(project, "metadata", "id") != profile.scope:
            raise wrong
        if region != profile.site:
            raise Stop(Outcome.DENIED, Diagnostic(Code.WRONG_SCOPE, Field.SITE))
        if not self.tenant:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.SCOPE))
        if state != "ACTIVE":
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.SCOPE))

        self._platform(read("compute.v1.PlatformService.List", {"parent_id": profile.scope, "page_size": PAGE}, Field.PLATFORM))
        self._image(self._public_images())
        networks = read("vpc.v1.NetworkService.List", {"parent_id": profile.scope, "page_size": PAGE}, Field.NETWORK)
        subnets = read("vpc.v1.SubnetService.List", {"parent_id": profile.scope, "page_size": PAGE}, Field.NETWORK)
        self._network(networks, subnets)
        return Outcome.PASSED

    def _platform(self, data: dict[str, Any]) -> None:
        shape = self.profile.shape
        candidates = sorted(
            (p for p in _items(data) if _get(p, "metadata", "name") in PLATFORMS), key=lambda p: _get(p, "metadata", "name")
        )
        self.settings["platforms_seen"] = [_get(p, "metadata", "name") for p in candidates]
        if not candidates:
            # Only the project's own list counts, never the public catalogue: a platform it does not list is not its.
            code = Code.ENTITLEMENT_MISSING if _complete(data) else Code.RESPONSE_UNUSABLE
            raise Stop(Outcome.DENIED if _complete(data) else Outcome.UNKNOWN, Diagnostic(code, Field.PLATFORM))
        found = [
            (platform, preset)
            for platform in candidates
            for preset in _get(platform, "spec", "presets") or []
            if isinstance(preset, dict) and preset.get("name") == shape
        ]
        if not found:  # another card's preset, or none of these platforms'
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.SHAPE_UNSUPPORTED, Field.SHAPE))
        platform, preset = found[0]
        self.platform = str(_get(platform, "metadata", "name"))
        resources = preset.get("resources") if isinstance(preset.get("resources"), dict) else {}
        self.hardware.update(
            platform=self.platform,
            preset=shape,
            gpu_count=resources.get("gpu_count"),
            vcpu_count=resources.get("vcpu_count"),
            memory_gibibytes=resources.get("memory_gibibytes"),
            gpu_memory_gigabytes=_get(platform, "spec", "gpu_memory_gigabytes"),
            gpu_count_quota_type=_get(platform, "spec", "gpu_count_quota_type"),
            allowed_for_preemptibles=_get(platform, "status", "allowed_for_preemptibles"),
            vm_type="regular (not preemptible, no reservation)",
        )
        if _count(resources.get("gpu_count")) != 1:
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.SHAPE_UNSUPPORTED, Field.SHAPE))
        if _count(_get(platform, "spec", "gpu_memory_gigabytes")) != GPU_MEMORY_GB:
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.SHAPE_UNSUPPORTED, Field.PLATFORM))

    def _compatible(self, image: dict[str, Any]) -> bool:
        found = image.get("spec")
        spec: dict[str, Any] = found if isinstance(found, dict) else {}
        unsupported = spec.get("unsupported_platforms") or {}
        presets = spec.get("unsupported_presets") or []
        # Nebius leaves a region's public image with no recommended platform at all (seen in a real
        # region): the family itself is the recommendation for every GPU platform (Nebius's boot disk
        # images). A list that names platforms but not this one still refuses it.
        recommended = spec.get("recommended_platforms") or []
        return (
            spec.get("image_family") == IMAGE_FAMILY
            and _get(image, "status", "state") == "READY"
            and (not recommended or self.platform in recommended)
            and not (isinstance(unsupported, dict) and self.platform in unsupported)
            and not any(
                isinstance(p, dict) and p.get("platform") == self.platform and p.get("preset") == self.profile.shape for p in presets
            )
        )

    def _pages(self, operation: str, request: Mapping[str, Any], field: Field, *, in_project: bool = True) -> dict[str, Any]:
        """A list read `SMALL_PAGE` at a time, up to `LIST_PAGES` pages: what is sought can be on any
        page. A token left after the last page keeps the list incomplete."""
        items: list[dict[str, Any]] = []
        token = ""
        for _ in range(LIST_PAGES):
            page_request = {**request, "page_size": SMALL_PAGE, **({"page_token": token} if token else {})}
            page = self.session.read(operation, page_request, field, in_project=in_project)
            items.extend(_items(page))
            token = str(page.get("next_page_token") or "")
            if not token:
                break
        return {"items": items, "next_page_token": token}

    def _public_images(self) -> dict[str, Any]:
        """The region's public images: the CUDA family can be on any page."""
        return self._pages("compute.v1.ImageService.ListPublic", {"region": self.profile.site}, Field.IMAGE, in_project=False)

    def _image(self, data: dict[str, Any]) -> None:
        images = sorted((i for i in _items(data) if self._compatible(i)), key=lambda i: str(_get(i, "metadata", "created_at")))
        if not images:
            complete = _complete(data)
            code = Code.OPTION_UNSUPPORTED if complete else Code.RESPONSE_UNUSABLE
            raise Stop(Outcome.UNSUPPORTED if complete else Outcome.UNKNOWN, Diagnostic(code, Field.IMAGE))
        image = images[-1]  # the newest of the family
        # Only the image's own minimum disk size tells whether the boot disk fits; its storage size is
        # another field. The SDK writes a missing minimum as 0, which is no answer either.
        minimum = _count(_get(image, "status", "min_disk_size_bytes")) or None
        self.hardware.update(
            image_id=_get(image, "metadata", "id"),
            image_family=IMAGE_FAMILY,
            image_version=_get(image, "spec", "version"),
            image_min_disk_bytes=minimum or UNKNOWN,
            image_storage_bytes=_count(_get(image, "status", "storage_size_bytes")) or UNKNOWN,
        )
        self.settings["boot_disk"] = {"size_gib": BOOT_DISK_GIB, "type": BOOT_DISK_TYPE}
        if minimum is None:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.IMAGE))
        if minimum > BOOT_DISK_GIB * GIB:
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.STORAGE))

    def _network(self, networks: dict[str, Any], subnets: dict[str, Any]) -> None:
        ready = {_get(n, "metadata", "id") for n in _items(networks) if _get(n, "status", "state") == "READY"}
        private = [
            s
            for s in _items(subnets)
            if _get(s, "status", "state") == "READY" and _get(s, "spec", "network_id") in ready and _cidrs(s, "private")
        ]
        self.settings["network"] = {
            "ready_networks": len(ready),
            "private_subnets": [_get(s, "metadata", "id") for s in private],
            "subnets_with_public_pools": sum(bool(_cidrs(s, "public")) for s in private),
            "public_address": "not needed: the VM's interface takes a private address only",
            "security_groups": "not read: verify the effective rules by hand (runbook, Before any write)",
        }
        if not private:
            complete = _complete(networks) and _complete(subnets)
            code = Code.OPTION_UNSUPPORTED if complete else Code.RESPONSE_UNUSABLE
            raise Stop(Outcome.UNSUPPORTED if complete else Outcome.UNKNOWN, Diagnostic(code, Field.NETWORK))

    # The quota stage: every question is asked, and each finding is kept.

    def quota(self) -> Outcome:
        found: list[tuple[Outcome, Diagnostic]] = []
        self.settings["allocation"] = NOT_ATTEMPTED

        def ask[T](question: Callable[[], T]) -> T | None:
            try:
                return question()
            except Stop as stop:
                found.append((stop.outcome, stop.diagnostic))
                return None

        self._headroom(found, ask)
        self._inventory(found, ask)
        self._advice(found, ask)
        self._charges(found, ask)
        self.diagnostics += [diagnostic for _, diagnostic in found]
        outcomes = {outcome for outcome, _ in found}
        return next((o for o in PRECEDENCE if o in outcomes), Outcome.PASSED)

    def _allowances(self, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """The allowances of the profile's region, by quota name."""
        return {
            str(_get(a, "metadata", "name")): a for a in _items(data) if _get(a, "spec", "region") == self.profile.site
        }

    def _state(self, allowances: dict[str, dict[str, Any]] | None, resource: Resource) -> tuple[State, list[dict[str, Any]]]:
        """Sufficient only when every quota the resource needs has room; insufficient when one has
        not; otherwise unavailable: a quota that is not listed, not active, or not counted is never zero."""
        states, seen = [], []
        for name, amount, kind in NEEDS[resource]:
            allowance = (allowances or {}).get(name)
            limit, used = _count(_get(allowance, "spec", "limit")), _count(_get(allowance, "status", "usage"))
            unit = str(_get(allowance, "status", "unit") or "")
            scale = 1 if kind == "count" else SIZE_UNITS.get(unit.strip().lower())
            need = None if scale is None else amount * (GIB if kind == "size" else 1) // scale
            active = _get(allowance, "status", "state") == "STATE_ACTIVE"
            usage_state = _get(allowance, "status", "usage_state")
            if usage_state in UNCOUNTED_USAGE:  # the SDK writes such a usage as 0: it is not counted, never zero
                used = None
            seen.append(
                {
                    "quota": name,
                    "limit": limit,
                    "usage": used,
                    "usage_state": usage_state or UNKNOWN,
                    "unit": unit or UNKNOWN,
                    "needed": need,
                    "active": active,
                }
            )
            if allowance is None or not active or limit is None or used is None or need is None:
                states.append(State.UNAVAILABLE)
            else:
                states.append(State.SUFFICIENT if limit - used >= need else State.INSUFFICIENT)
        for state in (State.INSUFFICIENT, State.UNAVAILABLE):
            if state in states:
                return state, seen
        return State.SUFFICIENT, seen

    def _headroom(self, found: list[tuple[Outcome, Diagnostic]], ask: Callable[[Callable[[], Any]], Any]) -> None:
        operation = "quotas.v1.QuotaAllowanceService.List"
        levels = {Level.PROJECT: (self.profile.scope, Field.QUOTA, True), Level.TENANT: (self.tenant, Field.TENANT, False)}
        allowances: dict[Level, dict[str, dict[str, Any]] | None] = {}
        for level, (parent, field, in_project) in levels.items():
            data = ask(lambda p=parent, f=field, i=in_project: self.session.read(operation, {"parent_id": p, "page_size": PAGE}, f, in_project=i))
            allowances[level] = None if data is None else self._allowances(data)
        record: dict[str, Any] = {"source": "quota allowances of the project and of the tenant, in the region"}
        for resource in Resource:
            for level in Level:
                state, seen = self._state(allowances[level], resource)
                record[f"{resource}_{level}"] = {"headroom": state.value, "quotas": seen}
                self.lines.append(Line((Topic.HEADROOM, resource, level, state)))
                if state == State.INSUFFICIENT:
                    found.append((Outcome.NO_CAPACITY, Diagnostic(Code.QUOTA_EXHAUSTED, RESOURCE_FIELDS[resource])))
                elif state == State.UNAVAILABLE and allowances[level] is not None:
                    field = RESOURCE_FIELDS[resource] if level == Level.PROJECT else Field.TENANT
                    found.append((Outcome.UNKNOWN, Diagnostic(Code.QUOTA_UNREPORTED, field)))
        self.settings["headroom"] = record

    def _inventory(self, found: list[tuple[Outcome, Diagnostic]], ask: Callable[[Callable[[], Any]], Any]) -> None:
        """The project's VMs: a stopped one still holds its quota (Compute's VM lifecycle)."""
        data = ask(lambda: self._pages("compute.v1.InstanceService.List", {"parent_id": self.profile.scope}, Field.INVENTORY))
        vms = _items(data) if data is not None else []
        complete = data is not None and _complete(data)
        if data is not None and not complete:
            found.append((Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.INVENTORY)))
        stopped = [vm for vm in vms if _get(vm, "status", "state") in ("STOPPED", "STOPPING")]
        self.settings["inventory"] = {
            "complete": complete,
            "vms": [
                {
                    "id": _get(vm, "metadata", "id"),
                    "state": _get(vm, "status", "state"),
                    "platform": _get(vm, "spec", "resources", "platform"),
                    "preset": _get(vm, "spec", "resources", "preset"),
                }
                for vm in vms
            ],
        }
        for word, count in ((Word.VMS, len(vms)), (Word.STOPPED, len(stopped))):
            self.lines.append(Line((Topic.INVENTORY, word), count) if complete else Line((Topic.INVENTORY, word, State.UNAVAILABLE)))
        if stopped:
            found.append((Outcome.PASSED, Diagnostic(Code.STOPPED_INVENTORY, Field.INVENTORY)))

    def _advice(self, found: list[tuple[Outcome, Diagnostic]], ask: Callable[[Callable[[], Any]], Any]) -> None:
        """The Capacity Advisor's advice for a regular VM of the preset: a hint, as of its own timestamp."""
        data = ask(
            lambda: self._pages("capacity.v1.ResourceAdviceService.List", {"parent_id": self.tenant}, Field.AVAILABILITY, in_project=False)
        )
        matches = [
            item
            for item in (_items(data) if data is not None else [])
            if _get(item, "spec", "region") == self.profile.site
            and _get(item, "spec", "compute_instance", "platform") == self.platform
            and _get(item, "spec", "compute_instance", "preset", "name") == self.profile.shape
        ]
        best = max(matches, key=lambda item: _count(_get(item, "status", "on_demand", "available")) or 0, default=None)
        now = datetime.now(UTC)
        regular, spot = (_observation(_get(best, "status", kind), now) for kind in ("on_demand", "preemptible"))
        moment, age, available = regular.moment, regular.age, regular.available
        if not regular.counted or age is None or available is None:  # no advice, no timestamp, or none it could tell
            advice = Advice.MISSING
        elif not regular.fresh:
            advice = Advice.STALE
        elif regular.level != "AVAILABILITY_LEVEL_LIMIT_REACHED" and available >= 1:
            advice = Advice.AVAILABLE
        elif spot.counted and spot.fresh and spot.level != "AVAILABILITY_LEVEL_LIMIT_REACHED" and (spot.available or 0) >= 1:
            # A preemptible offer counts only as of its own fresh timestamp; the age shown stays the regular one's.
            advice = Advice.PREEMPTIBLE_ONLY
        else:
            advice = Advice.NO_STOCK
        self.settings["advice"] = {
            "matches": len(matches),
            "observed_at": UNKNOWN if moment is None else moment.isoformat(),
            "preemptible_observed_at": UNKNOWN if spot.moment is None else spot.moment.isoformat(),
            "read_at": now.isoformat(),
            "age_s": UNKNOWN if age is None else round(age),
            "preemptible_age_s": UNKNOWN if spot.age is None else round(spot.age),
            "fresh_bound_s": ADVICE_FRESH_S,
            "category": advice.value,
            "status": _get(best, "status") or UNKNOWN,
            "meaning": "a hint, from quotas and physical capacity at its timestamp; no guarantee at creation",
        }
        shown = None if age is None else max(0, round(age))
        self.lines.append(Line((Topic.ADVICE, advice, *((Word.AGE,) if shown is not None else ())), shown, "s" if shown is not None else ""))
        findings = {
            Advice.NO_STOCK: (Outcome.NO_CAPACITY, Code.NO_STOCK),
            Advice.PREEMPTIBLE_ONLY: (Outcome.NO_CAPACITY, Code.PREEMPTIBLE_ONLY),
            Advice.STALE: (Outcome.UNKNOWN, Code.OBSERVATION_STALE),
            Advice.MISSING: (Outcome.UNKNOWN, Code.OBSERVATION_MISSING),
        }
        if advice in findings and data is not None:  # a read that failed has said why already
            outcome, code = findings[advice]
            found.append((outcome, Diagnostic(code, Field.AVAILABILITY)))

    def _charges(self, found: list[tuple[Outcome, Diagnostic]], ask: Callable[[Callable[[], Any]], Any]) -> None:
        """The calculator's hourly estimates, the compute and the boot disk apart, then the bounds."""
        profile = self.profile
        metadata = {"parent_id": profile.scope}
        specs = {
            Word.COMPUTE: {
                "compute_instance_spec": {
                    "metadata": metadata,
                    "spec": {"resources": {"platform": self.platform, "preset": profile.shape}},
                }
            },
            Word.DISK: {
                "compute_disk_spec": {"metadata": metadata, "spec": {"size_gibibytes": BOOT_DISK_GIB, "type": BOOT_DISK_TYPE}}
            },
        }
        hourly: dict[Word, float | None] = {}
        for word, spec in specs.items():
            data = ask(
                lambda s=spec: self.session.read(
                    "billing.v1alpha1.CalculatorService.Estimate", {"resource_spec": s}, Field.PRICE, in_project=False
                )
            )
            hourly[word] = None if data is None else _usd(_get(data, "hourly_cost", "general", "total", "cost"))
            if data is not None and hourly[word] is None:
                found.append((Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.PRICE)))
            self.lines.append(Line((Topic.CHARGE, word, State.UNAVAILABLE if hourly[word] is None else State.ESTIMATED)))
        compute, disk = hourly[Word.COMPUTE], hourly[Word.DISK]
        pricing: dict[str, Any] = {
            "currency": CURRENCY,
            "compute_hourly": UNKNOWN if compute is None else compute,
            "disk_hourly": UNKNOWN if disk is None else disk,
            "billing": "per second, priced per hour; a stopped VM's disks keep billing (Nebius pricing)",
        }
        if compute is not None and disk is not None:
            rate = compute + disk
            total = rate * profile.deadline_minutes / 60
            self.costs.update(compute_hourly=compute, disk_hourly=disk, hourly=rate, total_for_deadline=total)
            pricing.update(hourly=rate, total_for_deadline=total)
            for word, amount, bound, field in (
                (Word.HOURLY, rate, profile.max_hourly_usd, Field.MAX_HOURLY_USD),
                (Word.TOTAL, total, profile.max_total_usd, Field.MAX_TOTAL_USD),
            ):
                within = amount <= bound
                self.lines.append(Line((Topic.BUDGET, word, State.WITHIN if within else State.OVER)))
                if not within:
                    found.append((Outcome.UNSUPPORTED, Diagnostic(Code.BUDGET_EXCEEDED, field)))
        else:
            self.lines += [Line((Topic.BUDGET, word, State.UNAVAILABLE)) for word in (Word.HOURLY, Word.TOTAL)]
        self.settings["pricing"] = pricing


def run(profile: Profile, host: Host) -> Summary:
    """The preflight, then the quota: their diagnostics, the report and the decision on the
    terminal, the evidence kept privately."""
    started = datetime.now(UTC)
    transport = connect()
    session = Session(transport, time.monotonic() + DEADLINE_S)
    probe = Probe(profile, session)
    records: list[StageRecord] = []
    try:
        for stage, step in ((Stage.PREFLIGHT, probe.preflight), (Stage.QUOTA, probe.quota)):
            begun, asked, said = datetime.now(UTC), len(session.calls), len(session.messages)
            try:
                outcome = step()
            except Stop as stop:
                outcome = stop.outcome
                probe.diagnostics.append(stop.diagnostic)
            except (KeyError, TypeError, AttributeError, ValueError):  # an answer of another shape: its message may quote it
                outcome = Outcome.UNKNOWN
                probe.diagnostics.append(Diagnostic(Code.RESPONSE_UNUSABLE, Field.PROBE))
            message = "\n".join(session.messages[said:])
            records.append(StageRecord(stage, outcome, begun, datetime.now(UTC), len(session.calls) - asked, message))
            if outcome != Outcome.PASSED:
                break
    finally:
        transport.close()
    probe.settings.update(
        site=profile.site,
        bounds={
            "deadline_minutes": profile.deadline_minutes,
            "max_hourly_usd": profile.max_hourly_usd,
            "max_total_usd": profile.max_total_usd,
        },
        probe_limits={"request_timeout_s": REQUEST_TIMEOUT_S, "deadline_s": DEADLINE_S, "max_calls": MAX_CALLS},
        calls=session.calls,
        diagnostics=[d.render() for d in probe.diagnostics],
        report=[line.render() for line in probe.lines],
    )
    probe.settings.setdefault("allocation", NOT_ATTEMPTED)
    evidence = PrivateEvidence(
        provider=Provider.NEBIUS,
        started_at=started,
        scope=profile.scope,
        hardware=probe.hardware,
        release={"image_digest": profile.image_digest, "model_revision": profile.model_revision},
        settings=probe.settings,
        costs=probe.costs,
        cleanup={"created": 0, "nothing_to_clean": True},
        origin=ORIGIN,
        stages=tuple(records),
        created=0,
        deleted=0,
    )
    for diagnostic in sorted(set(probe.diagnostics)):
        print(diagnostic.render())
    for line in probe.lines:
        print(line.render())
    summary = summarize(evidence)
    try:
        write_evidence(evidence, host.state)
    except OSError:
        print(Diagnostic(Code.ACCESS_MISSING, Field.STATE).render())
        summary = dataclasses.replace(summary, outcome=Outcome.FAILED)
    print(Line((Topic.DECISION, DECISIONS.get(summary.outcome, Decision.INCONCLUSIVE))).render())
    return summary
