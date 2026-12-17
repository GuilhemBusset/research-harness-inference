"""A provider's profile: the example holds placeholders only, which the doctor accepts and a probe
refuses, and an incomplete or unsafe profile is refused for either operation."""

from __future__ import annotations

import tomllib
from typing import Any

import pytest

from provider_trials import config
from provider_trials.__main__ import ROOT
from provider_trials.results import Code, Diagnostic, Field, Provider

EXAMPLE = tomllib.loads((ROOT / "tools" / "provider_trials" / "example.toml").read_text(encoding="utf-8"))
GOOD = {
    "scope": "trials-project",
    "site": "region-1",
    "shape": "gpu-preset-1",
    "image_digest": "sha256:" + "f" * 64,
    "model_revision": "0" * 40,
    "credential_file": "/run/credential",
    "deadline_minutes": 60,
    "max_hourly_usd": 5.0,
    "max_total_usd": 10,
}
# A value that is no path, where a profile names a file: what a pasted credential looks like. It is
# no credential, and it is planted outside the profile's table so that no secret scanner reads it as one.
PLANTED = "AbCdEf0123456789planted"


@pytest.mark.parametrize("provider", list(Provider))
def test_the_example_holds_a_placeholder_only_profile_per_provider(provider: Provider) -> None:
    table = EXAMPLE[provider.value]
    assert set(EXAMPLE) == {p.value for p in Provider}
    assert all(config.is_placeholder(value) for value in table.values() if isinstance(value, str))
    profile, found = config.parse({provider.value: table}, "doctor")
    assert profile is not None
    assert profile.credential_path is None
    assert {d.code for d in found} == {Code.PLACEHOLDER}
    profile, found = config.parse({provider.value: table}, "probe")
    assert profile is None
    assert {d.code for d in found} == {Code.PLACEHOLDER_REFUSED}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"site": None}, Diagnostic(Code.MISSING_FIELD, Field.SITE)),
        ({"extra": "x"}, Diagnostic(Code.UNKNOWN_FIELD, Field.PROFILE)),
        ({"scope": "https://console.example.com/project"}, Diagnostic(Code.URL_VALUE, Field.SCOPE)),
        ({"credential_file": PLANTED}, Diagnostic(Code.CREDENTIAL_INLINE, Field.CREDENTIAL_FILE)),
        ({"credential_file": "/run/../etc/shadow"}, Diagnostic(Code.INVALID_VALUE, Field.CREDENTIAL_FILE)),
        ({"image_digest": "latest"}, Diagnostic(Code.INVALID_VALUE, Field.IMAGE_DIGEST)),
        ({"model_revision": "main"}, Diagnostic(Code.INVALID_VALUE, Field.MODEL_REVISION)),
        ({"shape": 8}, Diagnostic(Code.INVALID_VALUE, Field.SHAPE)),
    ],
)
@pytest.mark.parametrize("operation", ["doctor", "probe"])
def test_an_incomplete_or_unsafe_profile_is_refused(change: dict[str, Any], expected: Diagnostic, operation: Any) -> None:
    table = {key: value for key, value in {**GOOD, **change}.items() if value is not None}
    profile, found = config.parse({"nebius": table}, operation)
    assert profile is None
    assert expected in found
    assert config.parse({"nebius": GOOD}, operation) == (config.Profile(Provider.NEBIUS, **GOOD), [])  # ty: ignore[invalid-argument-type] - the values are the profile's


def test_a_profile_names_exactly_one_provider() -> None:
    for document in ({}, {"aws": GOOD}, {"upcloud": GOOD, "nebius": GOOD}, {"nebius": "x"}):
        assert config.parse(document, "doctor") == (None, [Diagnostic(Code.PROFILE_PROVIDER, Field.PROFILE)])
