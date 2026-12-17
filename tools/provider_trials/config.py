"""A provider trial's profile: one private TOML file per provider, owned by the operator.

`example.toml` beside this file shows the shape with placeholders only (`<...>`). A profile is one
table named after its provider, `[upcloud]` or `[nebius]`, with exactly these keys:

- `scope`: the private scope the trial runs in, the provider's project or sub-account;
- `site` and `shape`: where, and on which GPU plan;
- `image_digest` and `model_revision`: the release inputs, the engine image's digest
  (`sha256:` and 64 hex digits) and the model's 40-hex revision;
- `credential_file`: a reference to the provider's credential, the absolute path of a file the
  probe reads. Never the credential itself: the doctor only looks at the file's metadata;
- `deadline_minutes`, `max_hourly_usd` and `max_total_usd`: the bounds of one trial, positive
  and at most `DEADLINE_MAX_MINUTES`, `HOURLY_MAX_USD` and `TOTAL_MAX_USD`.

What is checked depends on the operation. `doctor` accepts placeholders (reported as notices) and
refuses everything malformed or unsafe; `probe` also refuses a placeholder. Every finding is a
`results.Diagnostic`: it names the key, never the value.
"""

from __future__ import annotations

import dataclasses
import math
import re
import tomllib
from pathlib import Path
from typing import Any, Literal

from .results import Code, Diagnostic, Field, Provider, Severity

Operation = Literal["doctor", "probe"]

DEADLINE_MAX_MINUTES = 240
HOURLY_MAX_USD = 20.0
TOTAL_MAX_USD = 100.0

PLACEHOLDER = re.compile(r"<[a-z][a-z0-9-]{0,40}>")
URL = re.compile(r"://|^(?:https?|ftp|ssh|file|s3)[:.]|^www\.", re.IGNORECASE)
FORMATS = {
    Field.SCOPE: re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}"),
    Field.SITE: re.compile(r"[a-z0-9][a-z0-9-]{1,31}"),
    Field.SHAPE: re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"),
    Field.IMAGE_DIGEST: re.compile(r"sha256:[0-9a-f]{64}"),
    Field.MODEL_REVISION: re.compile(r"[0-9a-f]{40}"),
    Field.CREDENTIAL_FILE: re.compile(r"/[A-Za-z0-9._/-]{1,255}"),
}
BOUNDS = {
    Field.DEADLINE_MINUTES: DEADLINE_MAX_MINUTES,
    Field.MAX_HOURLY_USD: HOURLY_MAX_USD,
    Field.MAX_TOTAL_USD: TOTAL_MAX_USD,
}
KEYS = frozenset(field.value for field in (*FORMATS, *BOUNDS))


@dataclasses.dataclass(frozen=True)
class Profile:
    provider: Provider
    scope: str
    site: str
    shape: str
    image_digest: str
    model_revision: str
    credential_file: str
    deadline_minutes: int
    max_hourly_usd: float
    max_total_usd: float

    @property
    def credential_path(self) -> Path | None:
        """The credential's file, or None while the profile holds a placeholder for it."""
        return None if is_placeholder(self.credential_file) else Path(self.credential_file)


def is_placeholder(value: str) -> bool:
    return PLACEHOLDER.fullmatch(value) is not None


def _text(field: Field, value: object, operation: Operation) -> list[Diagnostic]:
    if not isinstance(value, str):
        return [Diagnostic(Code.INVALID_VALUE, field)]
    if URL.search(value):
        return [Diagnostic(Code.URL_VALUE, field)]
    if is_placeholder(value):
        return [Diagnostic(Code.PLACEHOLDER if operation == "doctor" else Code.PLACEHOLDER_REFUSED, field)]
    if field == Field.CREDENTIAL_FILE and not FORMATS[field].fullmatch(value):
        return [Diagnostic(Code.CREDENTIAL_INLINE, field)]  # a reference that is no path may be the credential itself
    if not FORMATS[field].fullmatch(value) or ".." in value.split("/"):
        return [Diagnostic(Code.INVALID_VALUE, field)]
    return []


def _bound(field: Field, value: object) -> list[Diagnostic]:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return [Diagnostic(Code.BOUND_INVALID, field)]
    if field == Field.DEADLINE_MINUTES and not isinstance(value, int):
        return [Diagnostic(Code.BOUND_INVALID, field)]
    if isinstance(value, float) and not math.isfinite(value):  # an int of any size compares exactly, unconverted
        return [Diagnostic(Code.BOUND_INVALID, field)]
    return [] if 0 < value <= BOUNDS[field] else [Diagnostic(Code.BOUND_INVALID, field)]


def parse_table(provider: Provider, table: object, operation: Operation) -> tuple[Profile | None, list[Diagnostic]]:
    """A provider's table checked for `operation`: the profile, when nothing is an error, and every finding."""
    if not isinstance(table, dict):
        return None, [Diagnostic(Code.PROFILE_PROVIDER, Field.PROFILE)]
    found = [Diagnostic(Code.UNKNOWN_FIELD, Field.PROFILE) for key in table if key not in KEYS]
    for field in (*FORMATS, *BOUNDS):
        if field.value not in table:
            found.append(Diagnostic(Code.MISSING_FIELD, field))
        elif field in FORMATS:
            found += _text(field, table[field.value], operation)
        else:
            found += _bound(field, table[field.value])
    if any(d.severity == Severity.ERROR for d in found):
        return None, sorted(set(found))
    values: dict[str, Any] = {key: table[key] for key in KEYS}
    values["max_hourly_usd"], values["max_total_usd"] = float(values["max_hourly_usd"]), float(values["max_total_usd"])
    return Profile(provider=provider, **values), sorted(set(found))


def parse(document: dict[str, Any], operation: Operation) -> tuple[Profile | None, list[Diagnostic]]:
    """A profile: exactly one table, named after a provider."""
    names = [name for name in document if name in {p.value for p in Provider}]
    if len(document) != 1 or len(names) != 1:
        return None, [Diagnostic(Code.PROFILE_PROVIDER, Field.PROFILE)]
    return parse_table(Provider(names[0]), document[names[0]], operation)


def load(path: Path, operation: Operation) -> tuple[Profile | None, list[Diagnostic]]:
    try:
        with path.open("rb") as file:
            document = tomllib.load(file)
    except (OSError, ValueError):  # TOMLDecodeError and UnicodeDecodeError are ValueErrors
        return None, [Diagnostic(Code.PROFILE_UNREADABLE, Field.PROFILE)]  # the parser's message may quote the file
    return parse(document, operation)
