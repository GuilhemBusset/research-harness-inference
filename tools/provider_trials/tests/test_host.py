"""The operator CLI on a stand-in host (`machine`, in conftest.py), offline: the doctor diagnoses
what makes the host or a profile unsafe without reading a secret, and a probe whose module is not
there fails closed."""

from __future__ import annotations

import builtins
import dataclasses
import io
import os
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from provider_trials.__main__ import ROOT

if TYPE_CHECKING:
    from collections.abc import Callable


def test_a_private_profile_on_a_prepared_host_passes(machine: Any) -> None:
    assert machine.cli("doctor", "--profile", machine.profile()) == (0, "doctor: passed\n")
    # The example's placeholders are reported, and pass the doctor: only a probe needs real values.
    placeholder = machine.profile("nebius", scope="<project>", credential_file="<credential-file>")
    code, out = machine.cli("doctor", f"--profile={placeholder}")
    assert code == 0
    assert out.splitlines() == ["notice placeholder credential_file", "notice placeholder scope", "doctor: passed"]


def _with(machine: Any, **changes: Any) -> None:
    machine.host = dataclasses.replace(machine.host, **changes)


def _state(machine: Any, folder: Path) -> None:
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    _with(machine, state=folder)


def _work_tree(machine: Any) -> Path:
    (machine.root / "repo" / ".git").mkdir(parents=True)
    return machine.profile(folder=machine.root / "repo")


# Each case changes the prepared host, and may return the profile to check instead of the good one.
CASES: dict[str, tuple[Callable[[Any], object], str]] = {
    # Permissions and ownership.
    "profile readable by others": (lambda m: m.profile().chmod(0o644), "unsafe-permissions profile"),
    "profile in a shared folder": (lambda m: m.private.chmod(0o777), "unsafe-permissions profile"),
    "state open to the group": (lambda m: m.host.state.chmod(0o750), "unsafe-permissions state"),
    "credential readable by the group": (lambda m: m.credential.chmod(0o640), "unsafe-permissions credential_file"),
    "checkout writable by others": (lambda m: m.host.checkout.chmod(0o777), "unsafe-permissions checkout"),
    "someone else's files": (lambda m: _with(m, uid=os.getuid() + 1), "wrong-owner profile"),
    # Shared and tracked paths.
    "profile in a git work tree": (_work_tree, "tracked-path profile"),
    "profile in the checkout": (lambda m: m.profile(folder=m.host.checkout), "tracked-path profile"),
    "profile on a Windows mount": (lambda m: m.profile(folder=m.root / "mnt" / "c"), "shared-path profile"),
    "credential on a Windows mount": (
        lambda m: m.profile(credential_file=str(m.root / "mnt" / "c" / "credential")),
        "shared-path credential_file",
    ),
    "state in the checkout": (lambda m: _state(m, m.host.checkout / "state"), "tracked-path state"),
    "state on a Windows mount": (lambda m: _state(m, m.root / "mnt" / "state"), "shared-path state"),
    "checkout with local changes": (lambda m: m.child("git", 0, " M app.py\n"), "checkout-modified checkout"),
    # Missing prerequisites.
    "no uv": (lambda m: (Path(m.host.path) / "uv").unlink(), "missing-prerequisite uv"),
    "no git": (lambda m: (Path(m.host.path) / "git").unlink(), "missing-prerequisite git"),
    "no systemd": (lambda m: _with(m, systemd=lambda: False), "missing-prerequisite systemd"),
    "clock not synchronised": (lambda m: m.child("timedatectl", 0, "no\n"), "missing-prerequisite clock"),
    "no state folder": (lambda m: m.host.state.rmdir(), "missing-path state"),
    "state folder full": (lambda m: _with(m, free_bytes=lambda path: 1), "storage-low state"),
    "credential file missing": (lambda m: m.credential.unlink(), "missing-path credential_file"),
}


@pytest.mark.parametrize("case", CASES)
def test_the_doctor_diagnoses_an_unsafe_host(machine: Any, case: str) -> None:
    profile = machine.profile()
    change, expected = CASES[case]
    changed = change(machine)
    code, out = machine.cli("doctor", "--profile", changed if isinstance(changed, Path) else profile)
    assert code == 1
    assert f"error {expected}" in out.splitlines()
    assert out.endswith("doctor: failed\n")


def test_the_profiles_of_this_checkout_are_refused(machine: Any) -> None:
    code, out = machine.cli("doctor", "--profile", ROOT / "tools" / "provider_trials" / "example.toml")
    assert code == 1
    # The example holds two providers and sits in a git work tree, the real checkout.
    assert "error profile-provider-invalid profile" in out.splitlines()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("deadline_minutes", -1),
        ("deadline_minutes", 0),
        ("deadline_minutes", 1.5),
        ("deadline_minutes", float("nan")),
        ("deadline_minutes", 241),
        ("deadline_minutes", "30"),
        ("max_hourly_usd", 0),
        ("max_hourly_usd", float("inf")),
        ("max_hourly_usd", 20.5),
        ("max_total_usd", -5),
        ("max_total_usd", float("nan")),
        ("max_total_usd", 1000),
        ("max_total_usd", True),
    ],
)
def test_the_doctor_refuses_malformed_bounds(machine: Any, field: str, value: Any) -> None:
    code, out = machine.cli("doctor", "--profile", machine.profile(**{field: value}))
    assert code == 1
    assert f"error bound-invalid {field}" in out.splitlines()


def test_the_doctor_and_the_probe_never_read_the_credential(machine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = machine.credential.read_text(encoding="utf-8")
    opened: list[str] = []
    real_open, real_os_open = io.open, os.open

    def spy(file: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(os.fspath(file) if isinstance(file, str | os.PathLike) else "")
        return real_open(file, *args, **kwargs)

    def os_spy(path: Any, *args: Any, **kwargs: Any) -> int:
        opened.append(os.fspath(path))
        return real_os_open(path, *args, **kwargs)

    for module in (io, builtins):
        monkeypatch.setattr(module, "open", spy)
    monkeypatch.setattr(os, "open", os_spy)
    monkeypatch.setenv("UPCLOUD_PASSWORD", secret)
    monkeypatch.setenv("NEBIUS_IAM_TOKEN", secret)
    profile = machine.profile()

    outputs = [machine.cli("doctor", "--profile", profile)[1], machine.cli("probe", "upcloud", "--profile", profile)[1]]

    assert str(profile) in opened
    assert str(machine.credential) not in opened
    assert not [out for out in outputs if secret in out]


@pytest.mark.parametrize("provider", ["upcloud", "nebius"])
def test_a_probe_without_its_module_fails_closed(machine: Any, provider: str) -> None:
    profile = machine.profile(provider)
    asked: list[str] = []

    def missing(name: str) -> types.ModuleType:
        asked.append(name)
        raise ModuleNotFoundError(name=name)

    assert machine.cli("probe", provider, "--profile", profile, importer=missing) == (
        1,
        "error probe-unavailable probe\nprobe: failed\n",
    )
    assert asked == [f"provider_trials.probe_{provider}"]
    # The real import finds no module either: this change provides none.
    assert machine.cli("probe", provider, "--profile", profile)[0] == 1
    # A module that is there without an entry point is refused the same way.
    empty = types.ModuleType(f"provider_trials.probe_{provider}")
    assert machine.cli("probe", provider, "--profile", profile, importer=lambda name: empty)[1].startswith(
        "error probe-unavailable probe\n"
    )


def _never(name: str) -> types.ModuleType:
    raise AssertionError(f"imported {name}")


def test_a_probe_is_dispatched_only_with_its_own_complete_profile(machine: Any) -> None:
    assert machine.cli("doctor", "--profile", machine.profile(), importer=_never)[0] == 0
    code, out = machine.cli("probe", "nebius", "--profile", machine.profile("upcloud"), importer=_never)
    assert (code, out.splitlines()[0]) == (1, "error profile-provider-mismatch profile")
    code, out = machine.cli("probe", "nebius", "--profile", machine.profile("nebius", site="<region>"), importer=_never)
    assert (code, out.splitlines()[0]) == (1, "error placeholder-refused site")


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], "usage-refused"),
        (["shell", "--profile", "p.toml"], "usage-refused"),
        (["probe", "--profile", "p.toml"], "usage-refused"),
        (["probe", "aws", "--profile", "p.toml"], "usage-refused"),
        (["doctor", "--profile", "p.toml", "extra"], "usage-refused"),
        (["doctor", "--profile", "p.toml", "--profile", "q.toml"], "usage-refused"),
        (["doctor", "--profile", "https://example.com/p.toml"], "url-argument-refused"),
        (["probe", "nebius", "--profile", "p.toml", "--endpoint", "api.example.com://x"], "url-argument-refused"),
        (["doctor", "--profile", "p.toml", "--token", "x"], "credential-argument-refused"),
        (["probe", "upcloud", "--profile", "p.toml", "--api-key"], "credential-argument-refused"),
        (["probe", "upcloud", "--profile", "p.toml", "password=x"], "credential-argument-refused"),
    ],
)
def test_only_the_fixed_commands_are_accepted(machine: Any, argv: list[str], expected: str) -> None:
    code, out = machine.cli(*argv, importer=_never)
    assert code == 2
    assert out.splitlines()[0] == f"error {expected}"
