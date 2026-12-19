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
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from provider_trials import cleanup, controller, expiry
from provider_trials import plan as plans
from provider_trials.__main__ import Host, main
from provider_trials.channel import CLEANUP, CONTROLLER, RELAY, Channel, DirectoryMailbox, public_text
from provider_trials.controller import CreateRecord, FakeClock, FakeCloud, NotOwned, Resource
from provider_trials.journal import Journal, OperationStatus, Trial
from provider_trials.results import Provider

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


# A trial's bench: a private state folder, a fake clock, one fake provider per provider, and the
# fixed table of trial modules answered by those fakes.

START = datetime(2027, 1, 1, tzinfo=UTC)
CHARGES = {"storage": 0.5, "network": 0.5, "helper": 0.0, "other": 0.0}
PLAN = {
    "attempt": "attempt-0001",
    "provider": "upcloud",
    "scope": "trials-project",
    "site": "site-1",
    "shape": "gpu-1",
    "image_digest": "sha256:" + "0" * 64,
    "model_revision": "a" * 40,
    "launch_credential_file": "/srv/trials/launch",
    "cleanup_credential_file": "/srv/trials/cleanup",
    "unit_price_usd_per_hour": 2.0,
    "billing_increment_seconds": 3600,
    "max_duration_minutes": 60,
    "expires_at": START + timedelta(days=1),
    "spend_ceiling_usd": 10.0,
    "cleanup_allowance_usd": 1.0,
    "approved_writes": ["arm-expiry", "create-server", "delete-server"],
    "charges": CHARGES,
}


@dataclasses.dataclass
class Bench:
    state: Path
    plan = PLAN
    clock: FakeClock
    clouds: dict[str, FakeCloud]
    journal: Journal

    @property
    def cloud(self) -> FakeCloud:
        return self.clouds["upcloud"]

    @property
    def creates(self) -> int:
        return sum(cloud.creates for cloud in self.clouds.values())

    def approve(self, digest: str | None = None, **changes: Any) -> Trial:
        """Record a pending approval of the good plan with `changes`, as `approve` freezes it."""
        made, found = plans.parse_table({**PLAN, **changes})
        assert made is not None, found
        canonical = json.dumps(made.canonical(), sort_keys=True)
        return self.journal.approve(made.provider, made.attempt, canonical, digest or made.digest, self.clock.now())

    def importer(self, name: str) -> ModuleType:
        provider = next((p for p, module in controller.TRIALS.items() if name.endswith("." + module)), None)
        if provider is None:
            raise ImportError(name)
        return types.SimpleNamespace(hooks=self.clouds[provider.value].hooks)  # ty: ignore[invalid-explicit-return] - a module's stand-in

    def run(self, provider: str = "upcloud", journal: Journal | None = None) -> controller.Report:
        return controller.run(
            Provider(provider), journal=journal or Journal(self.state), state=self.state, importer=self.importer, clock=self.clock
        )

    def reconcile(self, ref: str) -> Trial:
        return controller.reconcile(ref, journal=Journal(self.state), importer=self.importer, clock=self.clock)


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    state = tmp_path / "state"  # the same folder as `machine`'s, when a test uses both
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o700)
    clock = FakeClock(START)
    return Bench(state, clock, {p.value: FakeCloud(clock) for p in Provider}, Journal(state))


# A trial's expiry: the three parties' keys, the mailbox between them, one fake provider scope
# that holds an unrelated resource beside the attempt's, and the site-local reconciler.

DEADLINE = START + timedelta(hours=1)
REMOTE_PATH = expiry.CleanupPath(expiry.Mechanism.MANAGEMENT_HOST, expiry.IdentityScope.OWNED_ONLY)


class TickingClock(FakeClock):
    """A fake clock whose every sleep also lets the other site act (`others`)."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self.others: list[Callable[[], object]] = []

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        for other in self.others:
            other()


@dataclasses.dataclass
class Scope:
    """One provider scope, cleanup hooks only. `failing` makes every call fail; `removal` delays
    a delete's effect; `lands` makes a lost create appear at a time; `leaky` lists what is not
    the attempt's too."""

    clock: FakeClock
    scope: str = "trials-project"  # the plan's
    live: dict[str, Resource] = dataclasses.field(default_factory=lambda: {"other-1": Resource("other-1", "trials-project", "another-attempt")})
    status: OperationStatus = OperationStatus.UNKNOWN
    made: str | None = None
    failing: bool = False
    leaky: bool = False
    removal: dict[str, timedelta] = dataclasses.field(default_factory=dict)
    removing: dict[str, datetime] = dataclasses.field(default_factory=dict)
    lands: tuple[datetime, str] | None = None
    deletes: list[str] = dataclasses.field(default_factory=list)

    def create(self, ident: str, *, made: bool = True) -> None:
        self.live[ident] = Resource(ident, self.scope, "attempt-0001")
        if made:
            self.status, self.made = OperationStatus.SUCCEEDED, ident

    def _enter(self) -> None:
        if self.failing:
            raise TimeoutError
        if self.lands and self.clock.now() >= self.lands[0]:
            self.create(self.lands[1])
            self.lands = None
        for ident, at in list(self.removing.items()):
            if self.clock.now() >= at:
                self.live.pop(ident, None)
                del self.removing[ident]

    def operation(self, attempt: str) -> CreateRecord:
        self._enter()
        return CreateRecord(self.status, self.made if attempt == "attempt-0001" else None)

    def list_owned(self, attempt: str) -> tuple[Resource, ...]:
        self._enter()
        return tuple(r for r in self.live.values() if self.leaky or r.attempt == attempt)

    def lookup(self, ident: str) -> Resource | None:
        self._enter()
        return self.live.get(ident)

    def delete(self, resource: Resource) -> None:
        self._enter()
        if self.live.get(resource.ident) != resource:
            raise NotOwned
        self.deletes.append(resource.ident)
        self.removing.setdefault(resource.ident, self.clock.now() + self.removal.get(resource.ident, timedelta()))


@dataclasses.dataclass
class Sites:
    """WSL's controller end and the site's cleanup and relay ends, over one mailbox."""

    root: Path
    clock: TickingClock
    scope: Scope
    mailbox: DirectoryMailbox
    keys: dict[str, Ed25519PrivateKey]
    binding: expiry.Binding
    charges: Any = None
    helper: cleanup.Reconciler | None = None

    def channel(self, role: str, *, state: Path | None = None, attempt: str = PLAN["attempt"], generation: int = 1) -> Channel:
        peers = {r: k.public_key() for r, k in self.keys.items() if r != role}
        return Channel(
            self.mailbox, attempt=attempt, generation=generation, role=role, signer=self.keys[role], peers=peers, state=state or self.root / role
        )

    def start_helper(self, path: expiry.CleanupPath = REMOTE_PATH, folder: Path | None = None) -> cleanup.Reconciler:
        """A (re)started reconciler on the site's durable state (or a new one in `folder`), ticking on every sleep."""
        folder = folder or self.root
        self.helper = cleanup.Reconciler(
            folder / "helper",
            binding=self.binding,
            path=path,
            channel=self.channel(CLEANUP, state=folder / CLEANUP),
            controller_key=self.keys[CONTROLLER].public_key(),
            cleaner=self.scope,
            clock=self.clock,
            charges=self.charges,
        )
        self.clock.others[:] = [self.helper.tick]
        return self.helper

    def arm(self, deadline: datetime = DEADLINE) -> expiry.Authorization:
        return expiry.arm(self.channel(CONTROLLER), self.binding, REMOTE_PATH, deadline, self.clock)

    def configure(self, role: str, table: str, lines: str, *, digest: str | None = None) -> Path:
        """A site's 0600 configuration for `role`, with its own key file, the approved plan's copy
        (with the approved `digest` unless another is given) and `lines` in its `[table]`."""
        folder = self.root / f"site-{role}"
        folder.mkdir(mode=0o700, exist_ok=True)
        key = folder / "key.pem"
        if not key.exists():
            pem = self.keys[role].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            key.write_bytes(pem)
            key.chmod(0o600)
        plan = folder / "plan.toml"
        fields = [f"{k} = {v.isoformat() if isinstance(v, datetime) else json.dumps(v)}" for k, v in PLAN.items() if k != "charges"]
        charges = [f"{k} = {v}" for k, v in CHARGES.items()]
        plan.write_text("\n".join(["[trial]", *fields, "[trial.charges]", *charges]) + "\n")
        peers = "\n".join(f'{r} = "{public_text(k.public_key())}"' for r, k in self.keys.items() if r != role)
        config = folder / "site.toml"
        config.write_text(
            f'[channel]\nrole = "{role}"\nattempt = "{PLAN["attempt"]}"\ngeneration = 1\nstate = "{self.root / role}"\n'
            f'signing_key = "{key}"\n[channel.peers]\n{peers}\n[mailbox]\ndirectory = "{self.mailbox.root}"\n'
            f'[{table}]\nplan = "{plan}"\nplan_digest = "{digest or self.binding.plan_digest}"\n{lines}\n'
        )
        config.chmod(0o600)
        return config


class NoCharges:
    def residual(self, attempt: str) -> bool:
        return False


@pytest.fixture
def sites(tmp_path: Path) -> Sites:
    clock = TickingClock(START)
    made, found = plans.parse_table(PLAN)
    assert made is not None, found
    keys = {role: Ed25519PrivateKey.generate() for role in (CONTROLLER, CLEANUP, RELAY)}
    return Sites(tmp_path, clock, Scope(clock), DirectoryMailbox(tmp_path / "mailbox"), keys, expiry.Binding.from_plan(made, 1), NoCharges())
