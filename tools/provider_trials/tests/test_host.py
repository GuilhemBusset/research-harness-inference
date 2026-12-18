"""The operator CLI on a stand-in host (`machine`, in conftest.py), offline: the doctor diagnoses
what makes the host or a profile unsafe without reading a secret, and a probe whose module is not
there fails closed. UpCloud's probe itself is tested in test_upcloud.py."""

from __future__ import annotations

import builtins
import dataclasses
import io
import os
import re
import subprocess
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from provider_trials.__main__ import PROBES, ROOT, Host, _checkout, _private, _run
from provider_trials.results import Field, PrivateEvidence, Provider, write_evidence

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


def _linked_state(machine: Any) -> None:
    real = machine.host.state.rename(machine.root / "private-state")
    machine.host.state.symlink_to(real)


def _runs_in_a_work_tree(machine: Any) -> None:
    (machine.host.state / "runs" / ".git").mkdir(parents=True)
    (machine.host.state / "runs").chmod(0o700)


# Each case changes the prepared host, and may return the profile to check instead of the good one.
CASES: dict[str, tuple[Callable[[Any], object], str]] = {
    # Permissions and ownership.
    "profile readable by others": (lambda m: m.profile().chmod(0o644), "unsafe-permissions profile"),
    "profile in a shared folder": (lambda m: m.private.chmod(0o777), "unsafe-permissions profile"),
    "state open to the group": (lambda m: m.host.state.chmod(0o750), "unsafe-permissions state"),
    "credential readable by the group": (lambda m: m.credential.chmod(0o640), "unsafe-permissions credential_file"),
    "checkout writable by others": (lambda m: m.host.checkout.chmod(0o777), "unsafe-permissions checkout"),
    "someone else's files": (lambda m: _with(m, uid=os.getuid() + 1), "wrong-owner profile"),
    "credential the operator cannot read": (lambda m: m.credential.chmod(0), "operator-access-missing credential_file"),
    "state the operator cannot write": (lambda m: m.host.state.chmod(0o500), "operator-access-missing state"),
    "state is a link": (_linked_state, "wrong-kind state"),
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
    "evidence folder in a git work tree": (_runs_in_a_work_tree, "tracked-path state"),
    "checkout with local changes": (lambda m: m.child("git", 0, " M app.py\n"), "checkout-modified checkout"),
    "ignored code in the package": (
        lambda m: m.child("git", 0, "!! tools/provider_trials/probe_nebius.pyc\n"),
        "checkout-modified checkout",
    ),
    "a profile path the system cannot look up": (lambda m: Path("private-" + "x" * 300), "path-unusable profile"),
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
    try:
        code, out = machine.cli("doctor", "--profile", changed if isinstance(changed, Path) else profile)
    finally:
        for path, mode in ((machine.credential, 0o600), (machine.host.state, 0o700)):
            if path.exists():
                path.chmod(mode)  # so that pytest can clean up
    assert code == 1
    assert f"error {expected}" in out.splitlines()
    assert out.endswith("doctor: failed\n")
    assert "private-x" not in out


def test_a_state_folder_the_doctor_accepts_receives_evidence(machine: Any) -> None:
    (machine.host.state / "runs").mkdir(mode=0o700)
    machine.child("git", 0, "!! .venv/\n!! tools/provider_trials/__pycache__/\n")  # what a used checkout ignores
    assert machine.cli("doctor", "--profile", machine.profile())[0] == 0
    evidence = PrivateEvidence(Provider.NEBIUS, datetime.now(UTC), "scope", {}, {}, {}, {}, {}, "test", (), 0, 0)
    assert write_evidence(evidence, machine.host.state).is_file()


def test_untracked_code_in_the_checkout_is_a_local_change(machine: Any, tmp_path: Path) -> None:
    checkout = tmp_path / "pinned"
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    checkout.chmod(0o755)  # what the runbook's `chmod -R go-w` leaves, whatever the umask
    (checkout / ".git" / "info").mkdir(exist_ok=True)
    (checkout / ".git" / "info" / "exclude").write_text(".venv/\n__pycache__/\n*.pyc\n", encoding="utf-8")
    package = checkout / "tools" / "provider_trials"
    (package / "__pycache__").mkdir(parents=True)
    (package / "__pycache__" / "config.cpython-313.pyc").touch()
    (checkout / ".venv").mkdir()
    host = dataclasses.replace(machine.host, checkout=checkout, path=os.environ["PATH"], run=_run)
    assert _checkout(host) == []
    for name in ("probe_upcloud.py", "probe_nebius.pyc"):
        (package / name).touch()
        assert [d.render() for d in _checkout(host)] == ["error checkout-modified checkout"]
        (package / name).unlink()


def test_the_runbooks_profile_setup_gives_folders_the_doctor_accepts_under_a_shared_umask(tmp_path: Path) -> None:
    guide = (ROOT / "docs" / "runbooks" / "provider-trials.md").read_text(encoding="utf-8")
    setup = next(b for b in re.findall(r"```sh\n(.*?)```", guide, re.DOTALL) if "example.toml" in b and "upcloud.toml" in b)
    # Ubuntu's default umask, and a parent that the uv installer already left group-writable.
    (tmp_path / ".local").mkdir(mode=0o775)
    (tmp_path / ".local").chmod(0o775)
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
    subprocess.run(["bash", "-ec", setup], cwd=ROOT, env=env, umask=0o002, check=True)
    host = Host.current()
    config, state = tmp_path / ".config" / "rhi-provider-trials", tmp_path / ".local" / "state" / "rhi-provider-trials"
    assert _private(state, Field.STATE, host, folder=True) == []
    for name in ("upcloud.toml", "nebius.toml"):
        assert _private(config / name, Field.PROFILE, host, folder=False) == []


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
        ("max_total_usd", 10**310),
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
    # The dispatcher reads no credential either: only a provider's module does (test_upcloud.py).
    dispatched = machine.profile("nebius")

    outputs = [machine.cli("doctor", "--profile", profile)[1], machine.cli("probe", "nebius", "--profile", dispatched)[1]]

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
    assert asked == [f"provider_trials.{PROBES[Provider(provider)]}"]
    if provider == "nebius":  # the real import finds no Nebius module either: none exists yet
        assert machine.cli("probe", provider, "--profile", profile)[0] == 1
    # A module that is there without an entry point is refused the same way.
    empty = types.ModuleType(asked[0])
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
        (["doctor", "--profile=token=x"], "credential-argument-refused"),
        (["doctor", "--profile=file:/tmp/p.toml"], "url-argument-refused"),
    ],
)
def test_only_the_fixed_commands_are_accepted(machine: Any, argv: list[str], expected: str) -> None:
    code, out = machine.cli(*argv, importer=_never)
    assert code == 2
    assert out.splitlines()[0] == f"error {expected}"
