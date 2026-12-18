"""A trial's plan: the private, owner-approved description of exactly one attempt
(docs/runbooks/provider-trials.md, "Run one trial").

A plan is one private TOML file of the operator's with one table, `[trial]`, shaped like
`example-plan.toml` beside this file (placeholders only). It names:

- `attempt`: the attempt's immutable identity, the label the provider's resources carry;
- `provider`, `scope`, `site` and `shape`: where it runs, on one single-GPU shape;
- `image_digest` and `model_revision`: the approved inputs;
- `launch_credential_file` and `cleanup_credential_file`: references to two separate
  credentials, never their content. Cleanup needs no launch authority;
- `unit_price_usd_per_hour` and `billing_increment_seconds`: the price and how it is billed;
- `max_duration_minutes` and `expires_at` (a TOML date-time with an offset): how long it may run,
  and the absolute moment after which it may not start or run;
- `spend_ceiling_usd` and `cleanup_allowance_usd`: the most it may cost, cleanup included;
- `approved_writes`: the write operations the provider's trial module may perform. It must hold
  at least `REQUIRED_WRITES`, the writes the controller itself always makes;
- `[trial.charges]`: an explicit private bound, in dollars for the whole trial, for each of
  `storage`, `network`, `helper` and `other`. A missing one is an uncertain cost.

`parse` checks the shape and the caps of `config.py`. A placeholder is refused. `digest` is the
digest of the plan's canonical form: an approval freezes that form and its digest, and a run
refuses a frozen plan whose digest no longer matches (`controller.preflight`). `estimate` and
`billable_seconds` count in exact decimals, the numbers as written, so that no rounding admits a
plan that cannot pay for what it may run.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
import tomllib
from datetime import datetime
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from . import config
from .results import Code, Diagnostic, Field, Provider

if TYPE_CHECKING:
    from pathlib import Path

CHARGES = ("storage", "network", "helper", "other")
ATTEMPT = re.compile(r"[a-z0-9][a-z0-9-]{7,39}")
WRITE = re.compile(r"[a-z][a-z0-9-]{1,40}")
BILLING_INCREMENT_MAX_SECONDS = 3600
# What every trial writes, whatever its module: arming (and disarming) the provider-side expiry, the
# one create, and cleanup's delete.
REQUIRED_WRITES = frozenset({"arm-expiry", "create-server", "delete-server"})
TEXT = {
    "scope": Field.SCOPE,
    "site": Field.SITE,
    "shape": Field.SHAPE,
    "image_digest": Field.IMAGE_DIGEST,
    "model_revision": Field.MODEL_REVISION,
    "launch_credential_file": Field.CREDENTIAL_FILE,
    "cleanup_credential_file": Field.CREDENTIAL_FILE,
}
NUMBERS = {  # key: (the cap, whether it must be a whole number, whether zero is allowed)
    "unit_price_usd_per_hour": (config.HOURLY_MAX_USD, False, False),
    "billing_increment_seconds": (BILLING_INCREMENT_MAX_SECONDS, True, False),
    "max_duration_minutes": (config.DEADLINE_MAX_MINUTES, True, False),
    "spend_ceiling_usd": (config.TOTAL_MAX_USD, False, False),
    "cleanup_allowance_usd": (config.TOTAL_MAX_USD, False, True),
}
KEYS = frozenset({"attempt", "provider", "expires_at", "approved_writes", "charges", *TEXT, *NUMBERS})


@dataclasses.dataclass(frozen=True)
class Plan:
    attempt: str
    provider: Provider
    scope: str
    site: str
    shape: str
    image_digest: str
    model_revision: str
    launch_credential_file: str
    cleanup_credential_file: str
    unit_price_usd_per_hour: float
    billing_increment_seconds: int
    max_duration_minutes: int
    expires_at: datetime
    spend_ceiling_usd: float
    cleanup_allowance_usd: float
    approved_writes: frozenset[str]
    charges: dict[str, float]

    def canonical(self) -> dict[str, Any]:
        """The plan as JSON values, in one form: what an approval freezes."""
        data = dataclasses.asdict(self)
        data["provider"] = self.provider.value
        data["expires_at"] = self.expires_at.isoformat()
        data["approved_writes"] = sorted(self.approved_writes)
        return data

    @property
    def digest(self) -> str:
        return digest(self.canonical())


def digest(canonical: dict[str, Any]) -> str:
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _number(value: object, cap: float, whole: bool, zero: bool) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or (whole and not isinstance(value, int)):
        return None
    if not math.isfinite(value) or value > cap or value < 0 or (value == 0 and not zero):
        return None
    return value


def parse_table(table: object) -> tuple[Plan | None, list[Diagnostic]]:
    """A `[trial]` table, or a frozen plan read back: the plan, or every finding."""
    invalid = Diagnostic(Code.PLAN_INVALID, Field.PLAN)
    if not isinstance(table, dict) or set(table) != KEYS:
        return None, [invalid]
    found: list[Diagnostic] = []
    for key, field in TEXT.items():
        found += config._text(field, table[key], "probe")
    values: dict[str, Any] = {key: table[key] for key in TEXT}
    for key, (cap, whole, zero) in NUMBERS.items():
        values[key] = _number(table[key], cap, whole, zero)
        found += [Diagnostic(Code.BOUND_INVALID, Field.PLAN)] if values[key] is None else []
    attempt, provider, expires = table["attempt"], table["provider"], table["expires_at"]
    if isinstance(expires, str):  # a frozen plan holds its moment as ISO text
        try:
            expires = datetime.fromisoformat(expires)
        except ValueError:
            expires = None
    if not (isinstance(attempt, str) and ATTEMPT.fullmatch(attempt)):
        found.append(invalid)
    if provider not in {p.value for p in Provider}:
        found.append(Diagnostic(Code.PROFILE_PROVIDER, Field.PLAN))
    if not isinstance(expires, datetime) or expires.tzinfo is None:
        found.append(invalid)
    writes = table["approved_writes"]
    if not isinstance(writes, list) or not all(isinstance(w, str) and WRITE.fullmatch(w) for w in writes):
        found.append(invalid)
    elif not REQUIRED_WRITES <= set(writes):
        found.append(Diagnostic(Code.WRITE_UNAPPROVED, Field.PLAN))
    charges = table["charges"]
    bounds = {key: _number(charges.get(key), config.TOTAL_MAX_USD, False, True) for key in CHARGES} if isinstance(charges, dict) else {}
    if not isinstance(charges, dict) or set(charges) != set(CHARGES) or None in bounds.values():
        found.append(Diagnostic(Code.COST_UNCERTAIN, Field.PLAN))
    if found:
        return None, sorted(set(found))
    assert isinstance(expires, datetime)
    plan = Plan(
        attempt=attempt,
        provider=Provider(provider),
        expires_at=expires,
        approved_writes=frozenset(writes),
        charges={key: float(value) for key, value in bounds.items() if value is not None},
        **{key: values[key] for key in TEXT},
        **{key: (int(values[key]) if NUMBERS[key][1] else float(values[key])) for key in NUMBERS},
    )
    return plan, []


def parse(document: dict[str, Any]) -> tuple[Plan | None, list[Diagnostic]]:
    if set(document) != {"trial"}:
        return None, [Diagnostic(Code.PLAN_INVALID, Field.PLAN)]
    return parse_table(document["trial"])


def load(path: Path) -> tuple[Plan | None, list[Diagnostic]]:
    try:
        with path.open("rb") as file:
            document = tomllib.load(file)
    except (OSError, ValueError):  # the parser's message may quote the file
        return None, [Diagnostic(Code.PROFILE_UNREADABLE, Field.PLAN)]
    return parse(document)


def _exact(value: float) -> Fraction:
    """A plan's number exactly as written: 0.1 is one tenth, not its nearest binary fraction."""
    return Fraction(repr(value))


def _per_increment(plan: Plan) -> Fraction:
    return Fraction(plan.billing_increment_seconds, 3600) * _exact(plan.unit_price_usd_per_hour)


def exact_estimate(plan: Plan) -> Fraction:
    """The worst case the plan admits: the instance for its whole maximum duration, rounded up to
    whole billing increments, plus every other charge's bound and the cleanup allowance."""
    increments = math.ceil(Fraction(plan.max_duration_minutes * 60, plan.billing_increment_seconds))
    extras = sum((_exact(value) for value in plan.charges.values()), Fraction(0))
    return increments * _per_increment(plan) + extras + _exact(plan.cleanup_allowance_usd)


def exceeds(plan: Plan, bound: float) -> bool:
    return exact_estimate(plan) > _exact(bound)


def estimate(plan: Plan) -> float:
    """The worst case, for display: rounded up to the micro-dollar, never down."""
    return float(Fraction(math.ceil(exact_estimate(plan) * 10**6), 10**6))


def billable_seconds(plan: Plan) -> int:
    """How long the instance may run, from its dispatch, before the next billing increment would
    take the spend past the ceiling with the other charges and the cleanup allowance reserved."""
    extras = sum((_exact(value) for value in plan.charges.values()), Fraction(0))
    left = _exact(plan.spend_ceiling_usd) - extras - _exact(plan.cleanup_allowance_usd)
    return max(0, math.floor(left / _per_increment(plan))) * plan.billing_increment_seconds
