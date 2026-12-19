"""Compare the two provider trials (docs/runbooks/provider-trials.md, "Compare the two trials and
record the decision"), run from the checkout's root in the operator's shell:

    uv run --locked --offline python -m tools.provider_trials.compare --upcloud FILE --nebius FILE

Each FILE is one private evidence file of that provider: a trial's (`results.write_evidence`, shown
by `status <ref>` as `evidence runs/<file>`), or, for a site blocked before its GPU run, the file
its read-only probe wrote. Either may be left out: that site has no report. The comparison is
offline. It opens no connection, reads no credential, and prints only the fixed words of
`VOCABULARY`, never a value of the evidence: no scope, site, shape, price, reference, identifier,
provider message or child output.

It prints, for each provider:

- `site <provider> {present | missing | unreadable}`, and `evidence <provider> {trial |
  read-only-probe | synthetic | none}`: the controller's, a probe's, or the rehearsal's or a
  fixture's, which illustrates the format and qualifies nothing;
- `stage <provider> <stage> <category>`, in order, for each stage its kind of evidence records
  when nothing stops it (`EXPECTED`) and any other stage it records. The category is `observed`
  (it passed), `denied`, `unsupported`, `no-supply`, `failed`, or `unmeasured` (unknown,
  cancelled, cleanup pending, not recorded, or no report). A stage recorded twice counts as its
  first record that did not pass. Teardown is `observed` only once cleanup is settled, whatever
  the stage says;
- `hardware <provider> <gpu> <count>` or `hardware <provider> unmeasured`: the GPU the shape
  names, read by the provider's own fixed rule (`hardware`), and only once the preflight, which
  checks that shape at the site, was observed. A site's and a shape's names are the provider's
  own and are never compared or shown;
- `cleanup <provider> {settled | unresolved | unmeasured | nothing-created}` and
  `charges <provider> {bounded-estimate | unknown | nothing-created}`. The evidence holds the
  plan's worst case, never a charge: `bounded-estimate` means a numeric estimate within the
  ceiling with nothing left to bill. Only the provider's invoice, reconciled privately, says what
  was charged.

Then each finding (`finding <provider or both> <finding>`), and a verdict. Nothing is ranked:
`comparable` (exit 0) only says that both sites have complete, real trial evidence of one release,
one setting and one GPU, with cleanup settled and charges bounded. Any finding makes it
`not-comparable` (exit 1). The `unproven` lines name what no trial proves (design, sections 6 and 7).
A refused command line prints `error usage-refused`, `url-argument-refused` or
`credential-argument-refused`, and exits 2.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import sys
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import nebius, upcloud
from . import rehearsal as rehearsals
from .__main__ import CREDENTIAL_WORD, URL_WORD
from .journal import CLEAN, Phase
from .results import Code, Diagnostic, Outcome, PrivateEvidence, Provider, Stage

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

USAGE = "usage: python -m tools.provider_trials.compare [--upcloud FILE] [--nebius FILE]"
TRIAL_STAGES = (Stage.PREFLIGHT, Stage.CREATE, Stage.BOOT, Stage.ENGINE, Stage.CLEANUP)
ALLOCATED = frozenset({Stage.CREATE, Stage.BOOT, Stage.ENGINE})  # the stages only a GPU that was made can pass
ORIGIN = "provider-api"  # what the controller writes for a trial's evidence
PROBE_ORIGINS = {Provider.UPCLOUD: upcloud.ORIGIN, Provider.NEBIUS: nebius.ORIGIN}  # a read-only probe's
SETTINGS = ("max_duration_minutes",)  # the settings both trials share; the others are per attempt
RELEASE = ("image_digest", "model_revision")
EVIDENCE_FIELDS = frozenset(f.name for f in dataclasses.fields(PrivateEvidence))
RECORD_FIELDS = frozenset({"stage", "outcome"})
MAX_BYTES = 4 * 2**20


class Category(StrEnum):
    OBSERVED = "observed"
    DENIED = "denied"
    UNSUPPORTED = "unsupported"
    NO_SUPPLY = "no-supply"
    FAILED = "failed"
    UNMEASURED = "unmeasured"


CATEGORY = {
    Outcome.PASSED: Category.OBSERVED,
    Outcome.DENIED: Category.DENIED,
    Outcome.UNSUPPORTED: Category.UNSUPPORTED,
    Outcome.NO_CAPACITY: Category.NO_SUPPLY,
    Outcome.FAILED: Category.FAILED,
    Outcome.CANCELLED: Category.UNMEASURED,  # stopped by the operator: nothing was measured
    Outcome.UNKNOWN: Category.UNMEASURED,
    Outcome.CLEANUP_PENDING: Category.UNMEASURED,
}


class Kind(StrEnum):
    TRIAL = "trial"  # the controller's, from one approved GPU attempt
    PROBE = "read-only-probe"  # a provider's read-only probe: what a site blocked before its run shows
    SYNTHETIC = "synthetic"  # the rehearsal's or a fixture's
    NONE = "none"


# The stages each kind of evidence records when nothing stops it, and so the stages it is judged on.
# A probe never reaches a GPU, so its stages after the quota stay unmeasured.
EXPECTED = {
    Kind.TRIAL: TRIAL_STAGES,
    Kind.PROBE: (Stage.PREFLIGHT, Stage.QUOTA, *TRIAL_STAGES[1:]),
    Kind.SYNTHETIC: TRIAL_STAGES,
    Kind.NONE: TRIAL_STAGES,
}
# Where the shape is: a trial's evidence holds its plan's `shape`; each probe its provider's own name.
SHAPE_KEY = {(Kind.PROBE, Provider.UPCLOUD): "plan", (Kind.PROBE, Provider.NEBIUS): "preset"}
NOTHING = "nothing-created"


class Report(StrEnum):
    PRESENT = "present"
    MISSING = "missing"
    UNREADABLE = "unreadable"


class Cleanup(StrEnum):
    SETTLED = "settled"
    UNRESOLVED = "unresolved"
    UNMEASURED = "unmeasured"
    NOTHING = NOTHING  # a read-only probe's: it made nothing


class Charges(StrEnum):
    BOUNDED = "bounded-estimate"
    NOTHING = NOTHING
    UNKNOWN = "unknown"


class Gpu(StrEnum):
    RTX_PRO_6000 = "rtx-pro-6000"
    UNLISTED = "unlisted"  # a GPU the shape names, of no class this comparison knows


class Finding(StrEnum):
    REPORT_MISSING = "report-missing"
    REPORT_UNREADABLE = "report-unreadable"
    SYNTHETIC = "synthetic-evidence"  # a rehearsal or a fixture: it cannot qualify a site
    INCOMPLETE = "incomplete-evidence"  # a stage not observed
    RELEASE_UNRECORDED = "release-unrecorded"
    SETTINGS_UNRECORDED = "settings-unrecorded"
    HARDWARE_UNMEASURED = "hardware-unmeasured"
    CHARGES_UNKNOWN = "charges-unknown"
    CLEANUP_UNRESOLVED = "cleanup-unresolved"
    RELEASE_MISMATCH = "release-mismatch"
    SETTINGS_MISMATCH = "settings-mismatch"
    HARDWARE_MISMATCH = "hardware-mismatch"


BOTH = "both"
UNPROVEN = ("aws-relay", "full-class-capacity", "data-approvals", "cost-parity")
COUNTS = tuple(str(n) for n in range(1, 9))
VOCABULARY = frozenset(
    {
        "site", "stage", "hardware", "cleanup", "charges", "finding", "verdict", "ranking", "none", "unproven",
        "comparable", "not-comparable", "unmeasured", "evidence", BOTH,
        *Provider, *Stage, *Kind, *Category, *Report, *Cleanup, *Charges, *Gpu, *Finding, *UNPROVEN, *COUNTS,
    }
)  # fmt: skip

# The provider's own rule for the GPU a shape names. UpCloud's plan names its card
# (`GPU-16xCPU-80GB-1xRTXPRO6000`); Nebius's preset names only the count (`1gpu-24vcpu-218gb`), and
# the trial module admits it only on an RTX PRO 6000 platform (`nebius.PLATFORMS`) at preflight.
UPCLOUD_SHAPE = re.compile(r"GPU-\d+xCPU-\d+GB-([1-8])x([A-Z0-9]+)")
NEBIUS_SHAPE = re.compile(r"([1-8])gpu-\d+vcpu-\d+gb")
NEBIUS_GPU = Gpu.RTX_PRO_6000


def hardware(provider: Provider, shape: object) -> tuple[Gpu, int] | None:
    """The GPU and the count the shape names, by the provider's rule; None for a shape that names
    no GPU (a fixture's CPU plan, a placeholder)."""
    if not isinstance(shape, str):
        return None
    if provider == Provider.UPCLOUD and (match := UPCLOUD_SHAPE.fullmatch(shape)):
        return (Gpu.RTX_PRO_6000 if match[2] == upcloud.GPU_MODEL else Gpu.UNLISTED), int(match[1])
    if provider == Provider.NEBIUS and (match := NEBIUS_SHAPE.fullmatch(shape)):
        return NEBIUS_GPU, int(match[1])
    return None


@dataclasses.dataclass(frozen=True)
class Site:
    """One provider's side of the comparison: fixed words only, and the values compared, which are
    never shown."""

    provider: Provider
    report: Report = Report.MISSING
    kind: Kind = Kind.NONE
    stages: tuple[tuple[Stage, Category], ...] = tuple((stage, Category.UNMEASURED) for stage in TRIAL_STAGES)
    gpu: tuple[Gpu, int] | None = None
    cleanup: Cleanup = Cleanup.UNMEASURED
    charges: Charges = Charges.UNKNOWN
    release: tuple[str, ...] | None = None
    settings: tuple[Any, ...] | None = None

    def findings(self) -> list[Finding]:
        if self.report != Report.PRESENT:
            return [Finding.REPORT_MISSING if self.report == Report.MISSING else Finding.REPORT_UNREADABLE]
        found = [Finding.SYNTHETIC] if self.kind == Kind.SYNTHETIC else []
        found += [Finding.INCOMPLETE] if any(category != Category.OBSERVED for _, category in self.stages) else []
        found += [Finding.RELEASE_UNRECORDED] if self.release is None else []
        found += [Finding.SETTINGS_UNRECORDED] if self.settings is None else []
        found += [Finding.HARDWARE_UNMEASURED] if self.gpu is None else []
        found += [Finding.CHARGES_UNKNOWN] if self.charges not in (Charges.BOUNDED, Charges.NOTHING) else []
        found += [Finding.CLEANUP_UNRESOLVED] if self.cleanup not in (Cleanup.SETTLED, Cleanup.NOTHING) else []
        return found


def _texts(table: object, keys: Sequence[str]) -> tuple[str, ...] | None:
    if not isinstance(table, dict) or not all(isinstance(table.get(key), str) and table[key] for key in keys):
        return None
    return tuple(table[key] for key in keys)


def _number(value: object) -> float | None:
    """A finite, non-negative number, or None: a value of another type, or one too large for a float."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _records(records: object) -> list[tuple[Stage, Outcome]] | None:
    """Every stage record's stage and outcome, or None when one is not a record of known words."""
    if not isinstance(records, list):
        return None
    found = []
    for record in records:
        if not isinstance(record, dict) or not RECORD_FIELDS <= set(record):
            return None
        stage, outcome = record["stage"], record["outcome"]
        if not isinstance(stage, str) or not isinstance(outcome, str):
            return None
        if stage not in {s.value for s in Stage} or outcome not in {o.value for o in Outcome}:
            return None
        found.append((Stage(stage), Outcome(outcome)))
    return found


def _kind(provider: Provider, data: Mapping[str, Any], path: Path) -> Kind:
    """A trial's, a read-only probe's, or else synthetic. The rehearsal uses the same controller, so
    its origin is a trial's: its attempt, its scope, its placeholder release and its folder tell it
    apart."""
    settings, release, origin = data["settings"], data["release"], data["origin"]
    attempt = settings.get("attempt") if isinstance(settings, dict) else None
    rehearsed = (
        (isinstance(attempt, str) and attempt.startswith(rehearsals.ATTEMPT_PREFIX))
        or data["scope"] == rehearsals.SCOPE
        or (isinstance(release, dict) and any(release.get(key) == value for key, value in rehearsals.RELEASE.items()))
        or rehearsals.FOLDER in path.resolve().parts
    )
    if rehearsed or not isinstance(origin, str):
        return Kind.SYNTHETIC
    if origin == ORIGIN:
        return Kind.TRIAL
    return Kind.PROBE if origin == PROBE_ORIGINS[provider] else Kind.SYNTHETIC


def _cleanup(data: Mapping[str, Any], kind: Kind, records: Sequence[tuple[Stage, Outcome]]) -> Cleanup:
    """A trial's is settled only when the journal's phase is a clean end, every resource made was
    deleted, and its teardown stage passed. A probe's is `nothing-created` only when it says it made
    nothing. Anything else is unresolved: a pending, unresolved or operator-resolved phase, a
    stopped resource still there (created and not deleted), counts that do not add up, a clean end
    that contradicts them (`deleted` with nothing made, or a refusal or a cancellation with
    something made), a stage left `cleanup_pending`, or a teardown that did not pass."""
    created, deleted, table = data["created"], data["deleted"], data["cleanup"]
    if type(created) is not int or type(deleted) is not int or not isinstance(table, dict):
        return Cleanup.UNMEASURED
    pending = any(outcome == Outcome.CLEANUP_PENDING for _, outcome in records)
    if kind == Kind.PROBE:
        nothing = created == deleted == 0 and table.get("nothing_to_clean") is True and not pending
        return Cleanup.NOTHING if nothing else Cleanup.UNRESOLVED
    phase = table.get("phase")
    if not isinstance(phase, str):
        return Cleanup.UNMEASURED
    teardown = [outcome for stage, outcome in records if stage == Stage.CLEANUP]
    made = (created > 0) == (phase == Phase.DELETED)  # only a deletion follows an allocation
    clean = phase in {p.value for p in CLEAN} and 0 <= created == deleted and made and not pending
    return Cleanup.SETTLED if clean and teardown and set(teardown) == {Outcome.PASSED} else Cleanup.UNRESOLVED


def _stages(
    records: Sequence[tuple[Stage, Outcome]], kind: Kind, cleanup: Cleanup, allocated: bool
) -> tuple[tuple[Stage, Category], ...]:
    """Each stage the evidence's kind expects, and any other it records, in order. A stage recorded
    more than once is its first record that did not pass, so no later pass hides a failure. A stage
    that needs a GPU made (`ALLOCATED`) is never observed when the evidence says none was: a
    refused create with nothing made proves no create, boot or engine, whatever they say."""
    outcomes: dict[Stage, list[Outcome]] = {}
    for stage, outcome in records:
        outcomes.setdefault(stage, []).append(outcome)
    shown = []
    for stage in Stage:
        if stage not in outcomes and stage not in EXPECTED[kind]:
            continue
        found = outcomes.get(stage, [])
        category = CATEGORY[next((o for o in found if o != Outcome.PASSED), Outcome.PASSED)] if found else Category.UNMEASURED
        if stage == Stage.CLEANUP and category == Category.OBSERVED and cleanup != Cleanup.SETTLED:
            category = Category.UNMEASURED  # never shown as torn down while anything may remain
        if stage in ALLOCATED and category == Category.OBSERVED and not allocated:
            category = Category.UNMEASURED
        shown.append((stage, category))
    return tuple(shown)


def read(provider: Provider, path: Path | None) -> Site:
    """One site's evidence, as fixed words. A file that cannot be read, that is not one evidence
    record, or that is another provider's is unreadable: nothing of it is used."""
    if path is None:
        return Site(provider)
    unreadable = Site(provider, Report.UNREADABLE)
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (OSError, ValueError, RecursionError):  # whatever the file system or the parser says stays unsaid
        return unreadable
    if not isinstance(data, dict) or set(data) != EVIDENCE_FIELDS or data["provider"] != provider.value:
        return unreadable
    records = _records(data["stages"])
    if records is None:
        return unreadable
    try:
        return _site(provider, data, path, records)
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError):  # a value of another shape is unreadable, never a traceback
        return unreadable


def _site(provider: Provider, data: Mapping[str, Any], path: Path, records: Sequence[tuple[Stage, Outcome]]) -> Site:
    kind = _kind(provider, data, path)
    cleanup = _cleanup(data, kind, records)
    created = data["created"]
    stages = _stages(records, kind, cleanup, allocated=type(created) is int and created > 0)
    costs, table = data["costs"], data["hardware"]
    estimate, ceiling = (_number(costs.get(key)) if isinstance(costs, dict) else None for key in ("estimate_usd", "ceiling_usd"))
    if cleanup == Cleanup.NOTHING:
        charges = Charges.NOTHING
    else:
        bounded = estimate is not None and ceiling is not None and estimate <= ceiling and cleanup == Cleanup.SETTLED
        charges = Charges.BOUNDED if bounded else Charges.UNKNOWN
    settings = data["settings"]
    shared = tuple(settings.get(key) for key in SETTINGS) if isinstance(settings, dict) else ()
    preflight = dict(stages).get(Stage.PREFLIGHT) == Category.OBSERVED
    shape = table.get(SHAPE_KEY.get((kind, provider), "shape")) if isinstance(table, dict) else None
    return Site(
        provider,
        Report.PRESENT,
        kind,
        stages,
        gpu=hardware(provider, shape) if preflight else None,
        cleanup=cleanup,
        charges=charges,
        release=_texts(data["release"], RELEASE),
        settings=shared if shared and all(_number(value) is not None for value in shared) else None,
    )


def compare(upcloud_site: Site, nebius_site: Site) -> tuple[list[str], bool]:
    """The lines to print, and whether the two are comparable."""
    sites = (upcloud_site, nebius_site)
    lines: list[str] = []
    findings: list[str] = []
    for site in sites:
        p = site.provider
        lines += [f"site {p} {site.report}", f"evidence {p} {site.kind}"]
        lines += [f"stage {p} {stage} {category}" for stage, category in site.stages]
        lines.append(f"hardware {p} {site.gpu[0]} {site.gpu[1]}" if site.gpu else f"hardware {p} unmeasured")
        lines += [f"cleanup {p} {site.cleanup}", f"charges {p} {site.charges}"]
        findings += [f"finding {p} {finding}" for finding in site.findings()]
    if upcloud_site.release and nebius_site.release and upcloud_site.release != nebius_site.release:
        findings.append(f"finding {BOTH} {Finding.RELEASE_MISMATCH}")
    if upcloud_site.settings and nebius_site.settings and upcloud_site.settings != nebius_site.settings:
        findings.append(f"finding {BOTH} {Finding.SETTINGS_MISMATCH}")
    gpus = [site.gpu for site in sites]
    if all(gpus) and (gpus[0] != gpus[1] or Gpu.UNLISTED in {gpu[0] for gpu in gpus if gpu}):
        findings.append(f"finding {BOTH} {Finding.HARDWARE_MISMATCH}")
    comparable = not findings
    lines += findings
    lines += [f"unproven {item}" for item in UNPROVEN]
    lines += ["ranking none", f"verdict {'comparable' if comparable else 'not-comparable'}"]
    return lines, comparable


def parse_argv(argv: Sequence[str]) -> dict[Provider, Path] | Diagnostic:
    """The evidence file of each provider named, or why the words are refused."""
    split: list[str] = []
    for word in argv:
        option = next((f"--{p}" for p in Provider if word.startswith(f"--{p}=")), None)
        split += [option, word.removeprefix(option + "=")] if option else [word]
    for word in split:
        if URL_WORD.search(word):
            return Diagnostic(Code.URL_ARGUMENT)
        if (word.startswith("-") and CREDENTIAL_WORD.search(word)) or "=" in word:
            return Diagnostic(Code.CREDENTIAL_ARGUMENT)
    files: dict[Provider, Path] = {}
    while split:
        option, value = split.pop(0), split.pop(0) if split else ""
        provider = next((p for p in Provider if option == f"--{p}"), None)
        if provider is None or provider in files or not value or value.startswith("-"):
            return Diagnostic(Code.USAGE)
        files[provider] = Path(value)
    return files


def main(argv: Sequence[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else argv
    if list(words) in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    files = parse_argv(words)
    if isinstance(files, Diagnostic):
        print(files.render())
        print(USAGE)
        return 2
    lines, comparable = compare(read(Provider.UPCLOUD, files.get(Provider.UPCLOUD)), read(Provider.NEBIUS, files.get(Provider.NEBIUS)))
    print("\n".join(lines))
    return 0 if comparable else 1


if __name__ == "__main__":
    sys.exit(main())
