"""The tool is a package under `tools`: put that folder on sys.path so the tests import
`provider_trials`. No test here may reach the network: creating a socket fails.

`machine` is a prepared operator host under a temporary folder: a private configuration folder
with a credential file, a private state folder, a clean checkout, `uv`, `git` and `timedatectl`
stand-ins on the `PATH`, systemd running and the clock synchronised. A test changes one part."""

from __future__ import annotations

import dataclasses
import importlib
import json
import math
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from provider_trials.__main__ import Host, main

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

SECRET = "provider-secret-sentinel-41c7"
GOOD = {
    "scope": "trials-sub-account",
    "site": "zone-1",
    "shape": "gpu-plan-1",
    "image_digest": "sha256:" + "0" * 64,
    "model_revision": "a" * 40,
    "deadline_minutes": 30,
    "max_hourly_usd": 4.5,
    "max_total_usd": 9,
}


class _NoNetwork(socket.socket):
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("a provider trial test opened a socket")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "socket", _NoNetwork)


def _toml(value: Any) -> str:
    if isinstance(value, float) and not math.isfinite(value):
        return "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")
    return json.dumps(value)  # a JSON string or number is also TOML's


@dataclasses.dataclass
class Machine:
    root: Path
    host: Host
    private: Path  # the operator's configuration folder
    credential: Path
    capsys: pytest.CaptureFixture[str]
    outputs: dict[str, tuple[int, str]] = dataclasses.field(default_factory=dict)

    def profile(self, provider: str = "upcloud", folder: Path | None = None, **changes: Any) -> Path:
        """A 0600 profile for `provider`: the good values, with `changes` (None removes a key)."""
        values = {**GOOD, "credential_file": str(self.credential), **changes}
        lines = [f"[{provider}]"] + [f"{key} = {_toml(value)}" for key, value in values.items() if value is not None]
        path = (folder or self.private) / f"{provider}.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        path.chmod(0o600)
        return path

    def child(self, name: str, code: int, stdout: str) -> None:
        """What the stand-in `name` (git, timedatectl) answers from now on."""
        self.outputs[name] = (code, stdout)

    def cli(self, *argv: str | Path, importer: Callable[[str], ModuleType] = importlib.import_module) -> tuple[int, str]:
        self.capsys.readouterr()
        code = main([str(word) for word in argv], host=self.host, importer=importer)
        captured = self.capsys.readouterr()
        return code, captured.out + captured.err


@pytest.fixture
def machine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Machine:
    private, state, checkout, bin_ = (tmp_path / name for name in ("config", "state", "checkout", "bin"))
    for folder, mode in ((private, 0o700), (state, 0o700), (checkout, 0o755), (bin_, 0o755)):
        folder.mkdir()
        folder.chmod(mode)
    for name in ("uv", "git", "timedatectl"):
        (bin_ / name).write_text("#!/bin/sh\nexit 99\n")  # found on the PATH, never run: `run` stands in
        (bin_ / name).chmod(0o755)
    credential = private / "credential"
    credential.write_text(SECRET, encoding="utf-8")
    credential.chmod(0o600)
    made: Machine

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        code, stdout = made.outputs[Path(argv[0]).name]
        return subprocess.CompletedProcess(argv, code, stdout, "")

    host = Host(
        uid=os.getuid(),
        checkout=checkout,
        state=state,
        path=str(bin_),
        shared_roots=(tmp_path / "mnt",),
        systemd=lambda: True,
        run=run,
        free_bytes=lambda path: 2**40,
    )
    made = Machine(tmp_path, host, private, credential, capsys, {"git": (0, ""), "timedatectl": (0, "yes\n")})
    return made
