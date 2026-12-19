"""UpCloud's read-only preflight (docs/runbooks/provider-trials-upcloud.md), dispatched by

    uv run --locked python -m tools.provider_trials probe upcloud --profile <upcloud-profile>

It asks UpCloud's API 1.3 (https://developers.upcloud.com/1.3/) whether the profile's zone could
host one trial VM, and it changes nothing: every request is an HTTPS GET to a fixed list of read
paths, with the scoped token from `credential_file` in its `Authorization` header only. Each
request has its own timeout and the run a wall-clock deadline, both enforced on the whole
exchange (connection, headers and body), with a cap on requests; nothing is retried.

Two stages, in order:

- **preflight**: the token's account is the profile's `scope` (the isolated workspace); the
  profile's `shape` is a plan the account sees, currently offered, and it is the full, non-Spot
  plan with exactly one RTX PRO 6000 (every RTX PRO 6000 Blackwell carries 96 GB; the plan API
  reports no memory); the NVIDIA image template, read directly by its UUID, is `online` and
  reports its size (the boot disk's minimum); the zone has a utility or private network, so the VM
  needs no public interface; the zone's price list offers the boot disk's storage tier.
- **quota**: kept apart. The account's allowance (`resource_limits`: GPUs, cores, memory, the boot
  tier's storage and all storage), the account's usage of each (`/account/resource-usage`), the
  servers this token can see (inventory, recorded but never taken for usage), the GPUs the
  provider reports as deployable now on the plan in the zone (availability), and when that report
  was observed (the provider's `Date`, else this host's receipt, less any cache `Age`). A limit or
  a usage the API does not report is unknown, never zero; so is an availability report that is
  missing, malformed or stale. No stock is a fresh report for the zone that gives the plan 0, or
  omits it while naming only plans the account knows. Actual allocation is never claimed: this
  probe creates nothing.

The terminal gets fixed-vocabulary diagnostics (`results.Code`, `results.Field`) and the summary.
Everything else (the account's name, the plan's details, the observation time, the hourly rate,
the currency, the billing rule, the extras still unknown, the provider's own messages) goes to the
private evidence under the state folder (`results.write_evidence`).
"""

from __future__ import annotations

import dataclasses
import email.utils
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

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
    from collections.abc import Mapping

    from .__main__ import Host
    from .config import Profile

API = "https://api.upcloud.com/1.3"
ORIGIN = f"UpCloud API 1.3, read-only GET requests to {API}"  # the probe's evidence (`compare`)
# Ubuntu Server 24.04 LTS (with NVIDIA drivers & CUDA), the GPU guide's public template.
GPU_TEMPLATE = "01000000-0000-4000-8000-000030700200"
# The only paths the probe may read. Nothing else is ever requested, and only with GET.
READS = frozenset(
    {
        "/account",
        "/account/resource-usage",
        "/plan",
        "/price",
        f"/storage/{GPU_TEMPLATE}",  # the template's own details: no list, so no page to miss
        "/network/",
        "/server",
        "/device/availability",
    }
)
REQUEST_TIMEOUT_S = 10.0
DEADLINE_S = 60.0
MAX_REQUESTS = 10
MAX_BODY_BYTES = 4 * 2**20
FRESH_S = 120  # an availability report older than this, by the provider's clock, is stale
SERVER_PAGE = 100  # a full page may hide more servers: the visible inventory is then incomplete

GPU_MODEL = "RTXPRO6000"  # the card's name, upper case, letters and digits only
GPU_MEMORY = "96 GB: every RTX PRO 6000 Blackwell carries 96 GB; the plan API reports no memory"
BOOT_TIER = "maxiops"  # the GPU guide's default tier for the boot disk, billed apart from the plan
BOOT_MIN_GIB = 20  # the smallest boot disk the GPU guide allows
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{8,1024}")
UNKNOWN = "unknown"
NOT_ATTEMPTED = "not attempted: a read-only probe allocates nothing and proves no allocation"
STARTED_HOUR = "every started hour is billed as a full hour (UpCloud's GPU pricing; design, section 6)"


@dataclasses.dataclass(frozen=True)
class Reply:
    status: int
    headers: Mapping[str, str]  # names in lower case
    body: bytes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: the token goes to the API's own host only."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _send(request: urllib.request.Request, timeout: float) -> Reply:
    """The probe's one way out: one HTTPS request, no proxy, no redirect, no retry. A test
    replaces this function; nothing else in the module opens a connection."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            headers = {name.lower(): value for name, value in response.headers.items()}
            return Reply(response.status, headers, response.read(MAX_BODY_BYTES + 1))
    except urllib.error.HTTPError as error:
        with error:
            headers = {name.lower(): value for name, value in error.headers.items()}
            return Reply(error.code, headers, error.read(MAX_BODY_BYTES + 1))


def _within(request: urllib.request.Request, timeout: float) -> Reply:
    """`_send`, given at most `timeout` seconds of wall clock for the whole exchange. A socket
    timeout bounds each wait on the socket, not a body that trickles in: the exchange runs on a
    daemon thread, and one that has not finished in time is abandoned as a timeout."""
    box: list[Reply | BaseException] = []

    def exchange() -> None:
        try:
            box.append(_send(request, timeout))
        except BaseException as error:  # noqa: BLE001 - handed back to the caller, which sorts it
            box.append(error)

    worker = threading.Thread(target=exchange, name="upcloud-read", daemon=True)
    worker.start()
    worker.join(timeout)
    if not box:
        raise TimeoutError("the exchange outlasted its bound")
    if isinstance(box[0], BaseException):
        raise box[0]
    return box[0]


class Stop(Exception):
    """A stage ends here, with this outcome and diagnostic."""

    def __init__(self, outcome: Outcome, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.render())
        self.outcome, self.diagnostic = outcome, diagnostic


class Unusable(Exception):
    pass


@dataclasses.dataclass
class Session:
    token: str
    deadline: float  # time.monotonic()
    requests: list[dict[str, Any]] = dataclasses.field(default_factory=list)  # private
    messages: list[str] = dataclasses.field(default_factory=list)  # what the provider said: private

    def get(
        self,
        path: str,
        field: Field,
        query: Mapping[str, str | int] | None = None,
        *,
        optional: bool = False,
        absent_ok: bool = False,
    ) -> tuple[dict[str, Any], Reply] | None:
        """The JSON object at `path`, or None for an optional read that is forbidden or absent, or
        for a read `absent_ok` that answers 404. Everything else that is not a 200 with a JSON
        object ends the stage."""
        if path not in READS:
            raise ValueError("not a read path")  # a programming error, never a provider's answer
        remaining = self.deadline - time.monotonic()
        if len(self.requests) >= MAX_REQUESTS or remaining <= 0:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.API_UNAVAILABLE, field))
        url = API + urllib.parse.quote(path) + (f"?{urllib.parse.urlencode(query)}" if query else "")
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
                "User-Agent": "rhi-provider-trials",
            },
        )
        record: dict[str, Any] = {"path": path, "query": dict(query or {}), "status": None}
        self.requests.append(record)
        try:
            reply = _within(request, min(REQUEST_TIMEOUT_S, remaining))
        except (OSError, http.client.HTTPException, ValueError) as error:  # timeouts, TLS and URLError are OSErrors
            self.messages.append(f"{path}: {type(error).__name__}")
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.API_UNAVAILABLE, field)) from None
        record["status"] = reply.status
        if time.monotonic() > self.deadline:
            self.messages.append(f"{path}: the probe's deadline passed")
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.API_UNAVAILABLE, field))
        if reply.status != 200:
            self.messages.append(f"{path}: {reply.status} {reply.body[:2000].decode('utf-8', 'replace')}")
        if reply.status == 429:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RATE_LIMITED, field))
        if reply.status == 401 or (reply.status == 403 and not optional):
            raise Stop(Outcome.DENIED, Diagnostic(Code.ACCESS_DENIED, field))
        if (optional and reply.status in (403, 404)) or (absent_ok and reply.status == 404):
            return None
        if reply.status >= 500 or 300 <= reply.status < 400:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.API_UNAVAILABLE, field))
        if reply.status != 200:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, field))
        try:
            if len(reply.body) > MAX_BODY_BYTES:
                raise Unusable
            data = json.loads(reply.body)
        except (ValueError, Unusable):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, field)) from None
        if not isinstance(data, dict):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, field))
        return data, reply


def _items(data: Mapping[str, Any], outer: str, inner: str) -> list[dict[str, Any]]:
    """UpCloud's list shape, `{"plans": {"plan": [...]}}`."""
    items = data.get(outer, {}).get(inner) if isinstance(data.get(outer), dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise Unusable
    return items


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _full_single_card(plan: Mapping[str, Any]) -> bool:
    """The full, non-Spot plan with exactly one RTX PRO 6000."""
    name, model = plan.get("name"), plan.get("gpu_model")
    if not isinstance(name, str) or not isinstance(model, str):
        return False
    spot = "SPOT" in name.upper().split("-")
    return (
        plan.get("family") == "gpu"
        and not spot
        and _count(plan.get("gpu_amount")) == 1
        and GPU_MODEL in re.sub(r"[^A-Z0-9]", "", model.upper())
    )


def _deployable(data: Mapping[str, Any], site: str, shape: str, known: Mapping[str, Any]) -> int:
    """The units the availability report gives the plan in the zone. The documented shape is
    `{"<zone>": {"gpu_plans": {"<plan>": {"amount": <n>}}}}`. A plan the zone's map omits has 0
    only when every name in the map is a plan the account knows: a map keyed otherwise cannot say
    anything about the plan, and is unusable."""
    zone = data.get(site)
    offered = zone.get("gpu_plans") if isinstance(zone, dict) else None
    if not isinstance(offered, dict):
        raise Unusable
    amounts: dict[str, int] = {}
    for name, entry in offered.items():
        amount = _count(entry.get("amount")) if isinstance(entry, dict) else None
        if amount is None:
            raise Unusable
        amounts[name] = amount
    if shape in amounts:
        return amounts[shape]
    if all(name in known for name in amounts):
        return 0
    raise Unusable


def _observed_at(reply: Reply, received: datetime) -> tuple[datetime | None, str]:
    """When the report was produced, and by whose clock: the provider's `Date` when it sends one,
    else the moment this host (whose clock the doctor requires synchronised) received it; less
    any `Age` a cache added. A time that cannot be read is None: the report's freshness is unknown."""
    date = reply.headers.get("date")
    try:
        moment = received if date is None else email.utils.parsedate_to_datetime(date)
        age = int(reply.headers.get("age", "0"))
    except (TypeError, ValueError):
        return None, UNKNOWN
    if moment.tzinfo is None or age < 0:
        return None, UNKNOWN
    clock = "local receipt (no Date from the provider)" if date is None else "provider Date"
    return datetime.fromtimestamp(moment.timestamp() - age, UTC), clock


@dataclasses.dataclass
class Probe:
    profile: Profile
    session: Session
    diagnostics: list[Diagnostic] = dataclasses.field(default_factory=list)
    hardware: dict[str, str] = dataclasses.field(default_factory=dict)
    settings: dict[str, Any] = dataclasses.field(default_factory=dict)
    costs: dict[str, float] = dataclasses.field(default_factory=dict)
    plans: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    limits: dict[str, Any] = dataclasses.field(default_factory=dict)
    # What one VM needs of each limit: the amount (None when it cannot be established), the limit's
    # field, and the field of the resource that sets the amount.
    needs: dict[str, tuple[int | None, Field, Field]] = dataclasses.field(default_factory=dict)

    def _read(
        self,
        path: str,
        field: Field,
        query: Mapping[str, str | int] | None = None,
        *,
        optional: bool = False,
        absent_ok: bool = False,
    ) -> tuple[dict[str, Any], Reply] | None:
        return self.session.get(path, field, query, optional=optional, absent_ok=absent_ok)

    def preflight(self) -> Outcome:
        profile = self.profile
        account = self._shape(self._read("/account", Field.ACCOUNT), Field.ACCOUNT, lambda d: d["account"])
        username = account.get("username") if isinstance(account, dict) else None
        limits = account.get("resource_limits") if isinstance(account, dict) else None
        if not isinstance(username, str) or not isinstance(limits, dict):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.ACCOUNT))
        self.settings["account"] = {"username": username}
        if username != profile.scope:
            raise Stop(Outcome.DENIED, Diagnostic(Code.WRONG_SCOPE, Field.SCOPE))
        self.limits = limits

        plans = self._shape(self._read("/plan", Field.PLAN), Field.PLAN, lambda d: _items(d, "plans", "plan"))
        self.plans = {p["name"]: p for p in plans if isinstance(p.get("name"), str)}
        plan = self.plans.get(profile.shape)
        if plan is None:
            raise Stop(Outcome.DENIED, Diagnostic(Code.ENTITLEMENT_MISSING, Field.PLAN))
        self.hardware.update(
            plan=profile.shape,
            gpu_model=str(plan.get("gpu_model")),
            gpu_amount=str(plan.get("gpu_amount")),
            cores=str(plan.get("core_number")),
            memory_mib=str(plan.get("memory_amount")),
            current_offering=str(plan.get("current_offering")),
        )
        if not _full_single_card(plan):
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.SHAPE_UNSUPPORTED, Field.SHAPE))
        if plan.get("current_offering") != "yes":
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.PLAN))
        self.hardware.update(gpu_memory=GPU_MEMORY, spot="no", plan_storage_gib=str(plan.get("storage_size")))

        # The template's own details (`GET /storage/{uuid}`): one answer, whatever the catalog's
        # length. A 404 is UpCloud's "the storage does not exist".
        read = self._read(f"/storage/{GPU_TEMPLATE}", Field.IMAGE, absent_ok=True)
        image = None if read is None else self._shape(read, Field.IMAGE, lambda d: d["storage"])
        if image is not None and not isinstance(image, dict):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.IMAGE))
        if image is None or image.get("uuid") != GPU_TEMPLATE or image.get("type") != "template":
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.IMAGE))
        if "NVIDIA" not in str(image.get("title", "")).upper():
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.IMAGE))
        self.hardware.update(image_template=GPU_TEMPLATE, image_title=str(image.get("title")))
        self.hardware["image_state"] = str(image.get("state"))
        if "state" not in image:
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.IMAGE))
        if image["state"] != "online":  # error, maintenance, an operation under way: not usable now
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.IMAGE))
        # The boot disk holds the template: without the template's size, its minimum is unknown,
        # and so is whether the storage allowance fits it (quota, below), never a guess.
        image_gib = _count(image.get("size"))
        boot_min_gib = None if image_gib is None else max(BOOT_MIN_GIB, image_gib)
        self.needs = {
            "gpus": (1, Field.QUOTA, Field.PLAN),
            "cores": (_count(plan.get("core_number")), Field.CORES, Field.PLAN),
            "memory": (_count(plan.get("memory_amount")), Field.MEMORY, Field.PLAN),
            f"storage_{BOOT_TIER}": (boot_min_gib, Field.STORAGE, Field.IMAGE),
            "storage_total": (boot_min_gib, Field.STORAGE, Field.IMAGE),
        }

        networks = self._shape(
            self._read("/network/", Field.NETWORK, {"zone": profile.site}),
            Field.NETWORK,
            lambda d: _items(d, "networks", "network"),
        )
        in_zone = [n for n in networks if n.get("zone") == profile.site]
        utility = sum(n.get("type") == "utility" for n in in_zone)
        private = sum(n.get("type") == "private" for n in in_zone)
        self.settings["network"] = {
            "utility_networks": utility,
            "private_networks": private,
            "public_interface": "not needed" if utility or private else UNKNOWN,
        }
        if not utility and not private:
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.NETWORK))
        if not private:
            self.diagnostics.append(Diagnostic(Code.PRIVATE_NETWORK_MISSING, Field.NETWORK))

        read = self._read("/price", Field.PRICE)
        zones = self._shape(read, Field.PRICE, lambda d: _items(d, "prices", "zone"))
        currency = self._shape(read, Field.PRICE, lambda d: d["prices"]).get("currency")
        pricing: dict[str, Any] = {
            "currency": currency if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency) else UNKNOWN,
            "currency_source": "the price list's currency",
        }
        self.settings["pricing"] = pricing
        prices = next((z for z in zones if z.get("name") == profile.site), None)
        if prices is None:
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.SITE))
        storage_price = prices.get(f"storage_{BOOT_TIER}")
        self.settings["storage"] = {
            "boot_disk_tier": BOOT_TIER,
            "offered_in_zone": isinstance(storage_price, dict),
            "template_size_gib": UNKNOWN if image_gib is None else image_gib,
            "boot_disk_min_gib": UNKNOWN if boot_min_gib is None else boot_min_gib,
        }
        if not isinstance(storage_price, dict):
            raise Stop(Outcome.UNSUPPORTED, Diagnostic(Code.OPTION_UNSUPPORTED, Field.STORAGE))
        self._pricing(pricing, prices, image)
        return Outcome.PASSED

    def _pricing(self, pricing: dict[str, Any], prices: Mapping[str, Any], image: Mapping[str, Any]) -> None:
        """The plan's hourly rate and what is billed apart from it, private. The billing rule is
        UpCloud's published one: by the hour, each started hour in full. The unit of `price`, and
        what an account's own terms may change, are not in the API: unknown until the owner
        confirms them."""
        rate = prices.get(f"server_plan_{self.profile.shape}")
        price = rate.get("price") if isinstance(rate, dict) else None
        if isinstance(price, int | float) and not isinstance(price, bool):
            self.costs["plan_hourly_rate"] = float(price)
        else:
            self.diagnostics.append(Diagnostic(Code.PRICE_UNREPORTED, Field.PRICE))

        def per_unit(key: str) -> Any:
            entry = prices.get(key)
            return {"price": entry.get("price"), "amount": entry.get("amount")} if isinstance(entry, dict) else UNKNOWN

        pricing.update(
            plan_hourly_rate=self.costs.get("plan_hourly_rate", UNKNOWN),
            price_unit="as the price list reports it; the API reference does not state it",
            billing_unit="hour",
            started_hour_rounding=STARTED_HOUR,
            account_exceptions=UNKNOWN,
            stopped_server_charges="the boot disk and any public address keep billing (GPU FAQ)",
            extras={
                "boot_disk": {
                    "tier": BOOT_TIER,
                    "rate_per_gib": per_unit(f"storage_{BOOT_TIER}"),
                    "size_gib": "chosen at launch",
                    "total": UNKNOWN,
                },
                "image_license": image.get("license", UNKNOWN),
                "public_ipv4": {"planned": "no", "rate": per_unit("ipv4_address")},
                "backups": {"planned": "no", "rate": per_unit("storage_backup")},
                "traffic": UNKNOWN,
            },
        )

    def quota(self) -> Outcome:
        profile = self.profile
        found: list[tuple[Outcome, Diagnostic]] = []
        self.settings["allocation"] = NOT_ATTEMPTED

        read = self._read("/account/resource-usage", Field.USAGE, optional=True)
        usage = read[0] if read else None
        if usage is None:
            found.append((Outcome.UNKNOWN, Diagnostic(Code.QUOTA_UNREPORTED, Field.USAGE)))
        allowance: dict[str, Any] = {}
        for key, (need, field, source) in self.needs.items():
            limit = _count(self.limits.get(key))
            used = _count(usage.get(key)) if usage is not None else None
            allowance[key] = {
                "limit": UNKNOWN if limit is None else limit,
                "used": UNKNOWN if used is None else used,
                "needed": UNKNOWN if need is None else need,
            }
            if limit is not None and need is not None and limit < need:
                found.append((Outcome.NO_CAPACITY, Diagnostic(Code.QUOTA_EXHAUSTED, field)))
            elif limit is None:
                found.append((Outcome.UNKNOWN, Diagnostic(Code.QUOTA_UNREPORTED, field)))
            elif need is None:  # what one VM needs is not known: the plan or the template omits it
                found.append((Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, source)))
            elif used is None:
                if usage is not None:
                    found.append((Outcome.UNKNOWN, Diagnostic(Code.QUOTA_UNREPORTED, Field.USAGE)))
            elif limit - used < need:
                found.append((Outcome.NO_CAPACITY, Diagnostic(Code.QUOTA_EXHAUSTED, field)))
        self.settings["allowance"] = {
            "source": "account resource_limits, and /account/resource-usage for what is used",
            "gpu_limit": allowance["gpus"]["limit"],
            "gpus_used": allowance["gpus"]["used"],
            "resources": allowance,
        }

        # What this token can see: kept apart from the account's usage, never a substitute for it.
        listed = self._read("/server", Field.USAGE, {"limit": SERVER_PAGE, "offset": 0}, optional=True)
        visible: dict[str, Any] = {"servers_listed": UNKNOWN, "gpus_held": UNKNOWN, "complete": False}
        if listed is not None:
            servers = self._shape(listed, Field.USAGE, lambda d: _items(d, "servers", "server"))
            held: int | None = 0
            for server in servers:
                plan = self.plans.get(str(server.get("plan")))
                gpus = _count(plan.get("gpu_amount", 0)) if plan else None  # a plan it cannot name: unknown
                held = None if held is None or gpus is None else held + gpus
            visible.update(
                servers_listed=len(servers),
                gpus_held=UNKNOWN if held is None else held,
                complete=len(servers) < SERVER_PAGE,
            )
        self.settings["inventory"] = visible

        read = self._read("/device/availability", Field.AVAILABILITY, {"zone": profile.site, "type": "gpu"})
        data, reply = read if read else ({}, None)
        now = datetime.now(UTC)
        observed, clock = _observed_at(reply, now) if reply else (None, UNKNOWN)
        age = None if observed is None else (now - observed).total_seconds()
        fresh = age is not None and -FRESH_S <= age <= FRESH_S
        availability: dict[str, Any] = {
            "observed_at": UNKNOWN if observed is None else observed.isoformat(),
            "clock": clock,
            "age_s": UNKNOWN if age is None else round(age),
            "fresh": fresh,
            "fresh_bound_s": FRESH_S,
            "deployable_units": UNKNOWN,
        }
        self.settings["availability"] = availability
        try:
            units = _deployable(data, profile.site, profile.shape, self.plans)
        except Unusable:
            found.append((Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, Field.AVAILABILITY)))
        else:
            availability["reported_units"] = units
            if not fresh:
                found.append((Outcome.UNKNOWN, Diagnostic(Code.OBSERVATION_STALE, Field.AVAILABILITY)))
            else:
                availability["deployable_units"] = units
                if units < 1:
                    found.append((Outcome.NO_CAPACITY, Diagnostic(Code.NO_STOCK, Field.AVAILABILITY)))
        self.diagnostics += [diagnostic for _, diagnostic in found]
        outcomes = {outcome for outcome, _ in found}
        return next((o for o in (Outcome.NO_CAPACITY, Outcome.UNKNOWN) if o in outcomes), Outcome.PASSED)

    @staticmethod
    def _shape(read: tuple[dict[str, Any], Reply] | None, field: Field, pick: Any) -> Any:
        try:
            if read is None:
                raise Unusable
            picked = pick(read[0])
        except (Unusable, KeyError, TypeError, AttributeError):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, field)) from None
        if not isinstance(picked, dict | list):
            raise Stop(Outcome.UNKNOWN, Diagnostic(Code.RESPONSE_UNUSABLE, field))
        return picked


def _token(profile: Profile) -> str:
    path = profile.credential_path
    try:
        if path is None:
            raise ValueError
        with path.open("rb") as file:
            token = file.read(4097).decode("ascii").strip()
    except (OSError, ValueError):  # UnicodeDecodeError is a ValueError
        token = ""
    if not TOKEN.fullmatch(token):
        raise Stop(Outcome.FAILED, Diagnostic(Code.CREDENTIAL_UNREADABLE, Field.CREDENTIAL_FILE))
    return token


def run(profile: Profile, host: Host) -> Summary:
    """The preflight, then the quota: their diagnostics on the terminal, the evidence kept privately."""
    started = datetime.now(UTC)
    session = Session("", time.monotonic() + DEADLINE_S)
    probe = Probe(profile, session)
    records: list[StageRecord] = []
    for stage, step in ((Stage.PREFLIGHT, probe.preflight), (Stage.QUOTA, probe.quota)):
        begun, asked, said = datetime.now(UTC), len(session.requests), len(session.messages)
        try:
            if not session.token:
                session.token = _token(profile)
            outcome = step()
        except Stop as stop:
            outcome = stop.outcome
            probe.diagnostics.append(stop.diagnostic)
        except (KeyError, TypeError, AttributeError):  # an answer of another shape: its message may quote it
            outcome = Outcome.UNKNOWN
            probe.diagnostics.append(Diagnostic(Code.RESPONSE_UNUSABLE, Field.PROBE))
        message = "\n".join(session.messages[said:])
        records.append(StageRecord(stage, outcome, begun, datetime.now(UTC), len(session.requests) - asked, message))
        if outcome != Outcome.PASSED:
            break
    probe.settings.update(
        site=profile.site,
        bounds={
            "deadline_minutes": profile.deadline_minutes,
            "max_hourly_usd": profile.max_hourly_usd,
            "max_total_usd": profile.max_total_usd,
        },
        probe_limits={"request_timeout_s": REQUEST_TIMEOUT_S, "deadline_s": DEADLINE_S, "max_requests": MAX_REQUESTS},
        requests=session.requests,
        diagnostics=[d.render() for d in probe.diagnostics],
    )
    probe.settings.setdefault("allocation", NOT_ATTEMPTED)
    evidence = PrivateEvidence(
        provider=Provider.UPCLOUD,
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
    summary = summarize(evidence)
    try:
        write_evidence(evidence, host.state)
    except OSError:
        print(Diagnostic(Code.ACCESS_MISSING, Field.STATE).render())
        return dataclasses.replace(summary, outcome=Outcome.FAILED)
    return summary
