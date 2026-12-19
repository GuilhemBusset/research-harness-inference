"""What a provider trial keeps, and what it may show (docs/design/external-coursework-gpus.md, sections 5-7).

Two things, kept apart:

- **Private run evidence** (`PrivateEvidence`): the scope, the hardware, the release, the settings,
  the costs, the cleanup state and where each piece of evidence came from, with absolute times,
  provider messages and child output. It is written only under the operator's private state
  folder (`write_evidence`: a 0700 folder of the operator's, a 0600 file created whole), never to
  a terminal, the checkout, GitHub or CI.
- **A summary** (`Summary`): versioned, with allow-listed fields only: the provider, each stage
  with its fixed outcome, times relative to the run's start in whole seconds, and counts.
  `summarize` builds it from the evidence's typed fields and copies no free text, and `render` and
  `parse_summary` refuse a field, a type or an outcome outside the vocabulary.

The doctor's diagnostics come from the same kind of fixed vocabulary (`Code`, `Field`): a
diagnostic names a code and, at most, one known field, never a value, a path or a message.
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import stat
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

SCHEMA_VERSION = 1


class Provider(StrEnum):
    UPCLOUD = "upcloud"
    NEBIUS = "nebius"


class Stage(StrEnum):
    """The steps of a trial, in order."""

    PREFLIGHT = "preflight"
    QUOTA = "quota"
    CREATE = "create"
    BOOT = "boot"
    RELEASE = "release"
    ENGINE = "engine"
    CLEANUP = "cleanup"


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"
    DENIED = "denied"
    NO_CAPACITY = "no_capacity"
    UNKNOWN = "unknown"
    CLEANUP_PENDING = "cleanup_pending"
    CANCELLED = "cancelled"


class Severity(StrEnum):
    ERROR = "error"
    NOTICE = "notice"


class Code(StrEnum):
    """Everything the CLI and the doctor may say."""

    USAGE = "usage-refused"
    URL_ARGUMENT = "url-argument-refused"
    CREDENTIAL_ARGUMENT = "credential-argument-refused"
    PROFILE_UNREADABLE = "profile-unreadable"
    PROFILE_PROVIDER = "profile-provider-invalid"
    PROVIDER_MISMATCH = "profile-provider-mismatch"
    UNKNOWN_FIELD = "unknown-field"
    MISSING_FIELD = "missing-field"
    INVALID_VALUE = "invalid-value"
    URL_VALUE = "url-value-refused"
    CREDENTIAL_INLINE = "credential-inline-refused"
    BOUND_INVALID = "bound-invalid"
    PLACEHOLDER = "placeholder"
    PLACEHOLDER_REFUSED = "placeholder-refused"
    MISSING_PATH = "missing-path"
    WRONG_KIND = "wrong-kind"
    WRONG_OWNER = "wrong-owner"
    UNSAFE_PERMISSIONS = "unsafe-permissions"
    ACCESS_MISSING = "operator-access-missing"
    PATH_UNUSABLE = "path-unusable"
    TRACKED_PATH = "tracked-path"
    SHARED_PATH = "shared-path"
    STORAGE_LOW = "storage-low"
    MISSING_PREREQUISITE = "missing-prerequisite"
    CHECKOUT_MODIFIED = "checkout-modified"
    PROBE_UNAVAILABLE = "probe-unavailable"
    # A trial (controller.py, journal.py).
    TRIAL_UNAVAILABLE = "trial-unavailable"
    PLAN_INVALID = "plan-invalid"
    NOT_OPERATOR = "operator-confirmation-missing"
    APPROVAL_MISSING = "approval-missing"
    APPROVAL_AMBIGUOUS = "approval-ambiguous"
    ATTEMPT_OUTSTANDING = "attempt-outstanding"
    ATTEMPT_BUSY = "attempt-busy"
    UNKNOWN_REFERENCE = "unknown-reference"
    JOURNAL_DAMAGED = "journal-damaged"
    STATE_UNSAFE = "state-unsafe"
    PLAN_EXPIRED = "plan-expired"
    PLAN_CHANGED = "plan-changed"
    WRITE_UNAPPROVED = "write-unapproved"
    SCOPE_UNSAFE = "scope-unsafe"
    SITE_UNVERIFIED = "site-unverified"
    GUARD_STALE = "guard-evidence-stale"
    COST_UNCERTAIN = "cost-uncertain"
    ESTIMATE_EXCEEDED = "estimate-exceeds-bounds"
    CANCELLED = "cancelled"
    CREATE_REJECTED = "create-rejected"
    CREATE_UNCERTAIN = "create-uncertain"
    READINESS_TIMEOUT = "readiness-timeout"
    CHECK_FAILED = "synthetic-check-failed"
    DEADLINE_REACHED = "deadline-reached"
    CLEANUP_UNRESOLVED = "cleanup-unresolved"
    CLEANUP_BLOCKED = "cleanup-blocked"
    # What a provider's read-only probe may say: each names the provider resource it read.
    CREDENTIAL_UNREADABLE = "credential-unreadable"
    ACCESS_DENIED = "access-denied"
    WRONG_SCOPE = "wrong-scope"
    ENTITLEMENT_MISSING = "entitlement-missing"
    SHAPE_UNSUPPORTED = "shape-unsupported"
    OPTION_UNSUPPORTED = "option-unsupported"
    RESPONSE_UNUSABLE = "response-unusable"
    QUOTA_UNREPORTED = "quota-unreported"
    QUOTA_EXHAUSTED = "quota-exhausted"
    NO_STOCK = "no-stock"
    OBSERVATION_STALE = "observation-stale"
    RATE_LIMITED = "rate-limited"
    API_UNAVAILABLE = "api-unavailable"
    PRIVATE_NETWORK_MISSING = "private-network-missing"
    PRICE_UNREPORTED = "price-unreported"
    CREDENTIAL_REFUSED = "credential-refused"
    PREEMPTIBLE_ONLY = "preemptible-only"
    OBSERVATION_MISSING = "observation-missing"
    BUDGET_EXCEEDED = "budget-exceeded"
    STOPPED_INVENTORY = "stopped-inventory"
    # A trial module's gate before its one create (nebius_trial.py, upcloud_trial.py).
    SITE_CONFIG_INVALID = "site-config-invalid"
    SCOPE_UNAPPROVED = "scope-unapproved"
    REHEARSAL_UNPROVEN = "rehearsal-unproven"
    CLEANUP_BROAD = "cleanup-identity-broad"
    NETWORK_UNSAFE = "network-unsafe"
    SETUP_UNAUTHORIZED = "setup-unauthorized"
    ATTEMPT_REUSED = "attempt-reused"
    PUBLIC_EXPOSURE = "public-exposure-refused"
    CLEANER_UNPROVEN = "cleaner-unproven"


NOTICES = frozenset({Code.PLACEHOLDER, Code.PRIVATE_NETWORK_MISSING, Code.PRICE_UNREPORTED, Code.STOPPED_INVENTORY})


class Field(StrEnum):
    """The only things a diagnostic may name: a profile's known keys, the host's parts, and the
    provider's resources a probe reads."""

    PROFILE = "profile"
    SCOPE = "scope"
    SITE = "site"
    SHAPE = "shape"
    IMAGE_DIGEST = "image_digest"
    MODEL_REVISION = "model_revision"
    CREDENTIAL_FILE = "credential_file"
    DEADLINE_MINUTES = "deadline_minutes"
    MAX_HOURLY_USD = "max_hourly_usd"
    MAX_TOTAL_USD = "max_total_usd"
    STATE = "state"
    CHECKOUT = "checkout"
    UV = "uv"
    GIT = "git"
    SYSTEMD = "systemd"
    CLOCK = "clock"
    PROBE = "probe"
    PLAN = "plan"
    TRIAL = "trial"
    JOURNAL = "journal"
    GUARD = "guard"
    ACCOUNT = "account"
    IMAGE = "image"
    NETWORK = "network"
    STORAGE = "storage"
    PRICE = "price"
    QUOTA = "quota"
    CORES = "cores"
    MEMORY = "memory"
    USAGE = "usage"
    AVAILABILITY = "availability"
    PLATFORM = "platform"
    TENANT = "tenant"
    INSTANCES = "instances"
    INVENTORY = "inventory"
    APPROVAL = "approval"
    REHEARSAL = "rehearsal"
    WORKER = "worker"


@dataclasses.dataclass(frozen=True, order=True)
class Diagnostic:
    code: Code
    field: Field | None = None

    def __post_init__(self) -> None:
        # A plain string, which could carry anything, is refused: only the vocabulary renders.
        if type(self.code) is not Code or not (self.field is None or type(self.field) is Field):
            raise TypeError("a diagnostic is a Code and, at most, a Field")

    @property
    def severity(self) -> Severity:
        return Severity.NOTICE if self.code in NOTICES else Severity.ERROR

    def render(self) -> str:
        return f"{self.severity} {self.code}" + (f" {self.field}" if self.field else "")


# Private evidence: everything a trial observed, for the operator only.


@dataclasses.dataclass(frozen=True)
class StageRecord:
    stage: Stage
    outcome: Outcome
    started_at: datetime
    ended_at: datetime
    attempts: int
    provider_message: str = ""  # what the provider said, verbatim: private
    child_output: str = ""  # what a child process printed: private


@dataclasses.dataclass(frozen=True)
class PrivateEvidence:
    provider: Provider
    started_at: datetime
    scope: str
    hardware: Mapping[str, str]
    release: Mapping[str, str]
    settings: Mapping[str, Any]
    costs: Mapping[str, float]
    cleanup: Mapping[str, Any]
    origin: str  # where the evidence came from: the provider's API, an operator's observation, ...
    stages: tuple[StageRecord, ...]
    created: int
    deleted: int


def in_work_tree(path: Path) -> bool:
    """Whether `path`, where it leads, is in a git work tree (a `.git` folder or file above it)."""
    resolved = path.resolve()
    return any((folder / ".git").exists() for folder in (resolved, *resolved.parents))


def private_folder(info: os.stat_result, uid: int) -> bool:
    """A folder's own metadata (`lstat`: a link is no folder) is the operator's private folder:
    the operator's, open to them (rwx) and to nobody else. The doctor and `write_evidence` agree."""
    mode = info.st_mode
    return stat.S_ISDIR(mode) and info.st_uid == uid and stat.S_IMODE(mode) & 0o777 == 0o700


def write_evidence(evidence: PrivateEvidence, state: Path) -> Path:
    """Write the evidence as a new 0600 file under `state/runs`. Both folders must be the
    operator's private folders (0700, no link) and in no git work tree, checked where the file
    goes. Nothing is replaced, and the file's name is random, not a time or an ID."""
    runs = state / "runs"
    runs.mkdir(mode=0o700, exist_ok=True)
    for folder in (state, runs):
        if not private_folder(folder.lstat(), os.getuid()) or in_work_tree(folder):
            raise PermissionError("the evidence folder is not the operator's private folder")
    path = runs / f"{secrets.token_hex(8)}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(dataclasses.asdict(evidence), file, default=str, indent=1, sort_keys=True)
    return path


# The summary: allow-listed, versioned, and free of anything the evidence holds as text.


@dataclasses.dataclass(frozen=True)
class StageSummary:
    stage: Stage
    outcome: Outcome
    start_s: int  # seconds after the run started
    end_s: int
    attempts: int


@dataclasses.dataclass(frozen=True)
class Summary:
    provider: Provider
    outcome: Outcome
    stages: tuple[StageSummary, ...]
    created: int
    deleted: int
    schema: int = SCHEMA_VERSION


SUMMARY_FIELDS = frozenset(f.name for f in dataclasses.fields(Summary))
STAGE_FIELDS = frozenset(f.name for f in dataclasses.fields(StageSummary))


def _seconds(moment: datetime, start: datetime) -> int:
    return max(0, round((moment - start).total_seconds()))


def summarize(evidence: PrivateEvidence) -> Summary:
    """The summary of a run: cleanup is pending while fewer resources were deleted than created;
    otherwise the run passed only when every stage did, else it ends as its first stage that did not."""
    stages = tuple(
        StageSummary(
            stage=Stage(record.stage),
            outcome=Outcome(record.outcome),
            start_s=_seconds(record.started_at, evidence.started_at),
            end_s=_seconds(record.ended_at, evidence.started_at),
            attempts=max(0, int(record.attempts)),
        )
        for record in evidence.stages
    )
    if evidence.created > evidence.deleted:
        outcome = Outcome.CLEANUP_PENDING
    else:
        outcome = next((s.outcome for s in stages if s.outcome != Outcome.PASSED), Outcome.PASSED)
        outcome = outcome if stages else Outcome.UNKNOWN
    return Summary(Provider(evidence.provider), outcome, stages, max(0, evidence.created), max(0, evidence.deleted))


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("a count or a relative time is a non-negative integer")
    return value


def _member[E: StrEnum](kind: type[E], value: object) -> E:
    if not isinstance(value, str) or value not in {member.value for member in kind}:
        raise ValueError(f"not a {kind.__name__}")
    return kind(value)


def _stage(data: object) -> StageSummary:
    if not isinstance(data, dict) or set(data) != STAGE_FIELDS:
        raise ValueError("a stage holds exactly the allow-listed fields")
    stage = StageSummary(
        stage=_member(Stage, data["stage"]),
        outcome=_member(Outcome, data["outcome"]),
        start_s=_count(data["start_s"]),
        end_s=_count(data["end_s"]),
        attempts=_count(data["attempts"]),
    )
    if stage.end_s < stage.start_s:
        raise ValueError("a stage ends after it starts")
    return stage


def parse_summary(data: Mapping[str, Any]) -> Summary:
    """A summary read back: an unknown or missing field, another schema, or a value outside the
    vocabulary is refused, never passed through."""
    if not isinstance(data, dict) or set(data) != SUMMARY_FIELDS:
        raise ValueError("a summary holds exactly the allow-listed fields")
    if data["schema"] != SCHEMA_VERSION or type(data["schema"]) is not int:
        raise ValueError("an unknown summary schema")
    if not isinstance(data["stages"], list | tuple):
        raise ValueError("the stages are a list")  # noqa: TRY004 - every malformed summary is one refusal
    return Summary(
        provider=_member(Provider, data["provider"]),
        outcome=_member(Outcome, data["outcome"]),
        stages=tuple(_stage(stage) for stage in data["stages"]),
        created=_count(data["created"]),
        deleted=_count(data["deleted"]),
    )


def render(summary: Summary) -> str:
    """The summary as one JSON object, checked against the allow-list on the way out."""
    data = dataclasses.asdict(summary)
    data["stages"] = list(data["stages"])
    checked = parse_summary(data)  # refuses anything a caller put in a field by hand
    return json.dumps(dataclasses.asdict(checked), sort_keys=True)
