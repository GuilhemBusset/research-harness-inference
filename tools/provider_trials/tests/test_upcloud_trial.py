"""UpCloud's trial module, run through the real CLI (`run upcloud`, `status`, `reconcile`) against
a scripted UpCloud API on the one send (`upcloud._send`; sockets stay closed), with the site's
reconciler and relay (`cleanup.Reconciler`, `channel.Relay`) on the same mailbox and fake clock.
Before any GPU create, the owner's gates hold and the independent expiry rehearsal is proven from
the mailbox; the create is one private request, never repeated; and nothing the provider did not
prove the attempt's is deleted."""

from __future__ import annotations

import dataclasses
import email.utils
import hashlib
import importlib
import itertools
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from provider_trials import channel as channels
from provider_trials import cleanup, controller, expiry, upcloud, upcloud_trial
from provider_trials import plan as plans
from provider_trials import worker as workers
from provider_trials.__main__ import Host, main
from provider_trials.channel import CLEANUP, CONTROLLER, RELAY, Channel, DirectoryMailbox, public_text
from provider_trials.controller import Crash, FakeClock, Resource

SCOPE, CLEANUP_ACCOUNT, ZONE = "trials-workspace", "trials-cleanup", "zone-1"
SHAPE, FIXTURE_SHAPE = "GPU-16xCPU-80GB-1xRTXPRO6000", "1xCPU-2GB"
NETWORK, HELPER, PROTECTED, FIXTURE_TEMPLATE = (f"0{n}000000-0000-4000-8000-00000000000{n}" for n in range(1, 5))
LAUNCH_TOKEN, CLEANUP_TOKEN = "launch-token-sentinel-5b1e", "cleanup-token-sentinel-77d0"
MESSAGE = "provider-message-sentinel-c3a9"
BOOTSTRAP = "ab" * 32
RATE = 3.5
WORKER_ADDRESS, HELPER_ADDRESS = "10.255.0.20", "10.255.0.10"
GPU, FIXTURE = "attempt-gpu-0001", "rehearsal-0001"
SECRETS = (LAUNCH_TOKEN, CLEANUP_TOKEN, BOOTSTRAP, MESSAGE)
START = datetime(2027, 1, 1, tzinfo=UTC)


class TickingClock(FakeClock):
    """A fake clock whose every sleep also lets the helper act (`others`), as conftest's."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self.others: list[Any] = []

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        for other in self.others:
            other()


def _iso(moment: datetime) -> str:
    return moment.isoformat()


class FakeUpCloud:
    """UpCloud's API 1.3 as far as the trial uses it, scripted. `create` is ok, reject (with
    `reject_status`), lose (the server lands `lands_after` later, or never if None) or vanish."""

    def __init__(self, clock: TickingClock) -> None:
        self.clock = clock
        self.ids = (f"{n:08x}-aaaa-4bbb-8ccc-{n:012x}" for n in itertools.count(0x100))
        self.servers: dict[str, dict[str, Any]] = {HELPER: self._summary(HELPER, "rhi-helper", FIXTURE_SHAPE, [])}
        self.storages: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str, dict[str, list[str]]]] = []
        self.bodies: list[dict[str, Any]] = []
        self.stock, self.gpu_limit, self.denied = 1, 2, set[str]()
        self.create, self.reject_status, self.lands_after = "ok", 409, None
        self.landing: tuple[datetime, dict[str, Any]] | None = None
        self.leaves: str | None = None  # storage or backup: what a cascading delete leaves behind
        self.disguise: str | None = None  # the name a lost create's late server lands under, if not its own
        self.after_create: Any = None
        self.protected_visible = False  # a protected server the trial's tokens can read: the scope is not isolated
        self.maxiops_used = 50  # GiB of the MaxIOPS allowance (10240) in use
        self.hidden_from_launch: set[str] = set()  # servers only the cleanup member's listing shows
        self.members = {f"Bearer {LAUNCH_TOKEN}": SCOPE, f"Bearer {CLEANUP_TOKEN}": CLEANUP_ACCOUNT}

    @staticmethod
    def _summary(uuid: str, name: str, plan: str, labels: list[dict[str, str]]) -> dict[str, Any]:
        return {"uuid": uuid, "hostname": name, "title": name, "zone": ZONE, "plan": plan, "state": "started", "labels": {"label": labels}}

    def posts(self, path: str = "/server") -> int:
        return sum(m == "POST" and p == path for m, p, _ in self.requests)

    def make(self, body: dict[str, Any]) -> dict[str, Any]:
        server = body["server"]
        uuid, disk = next(self.ids), next(self.ids)
        device = server["storage_devices"]["storage_device"][0]
        self.storages[disk] = {
            "uuid": disk,
            "title": device["title"],
            "size": device["size"],
            "type": "normal",
            "created": _iso(self.clock.now()),
            "servers": {"server": [uuid]},
            "backups": {"backup": []},
        }
        details = self._summary(uuid, server["hostname"], server["plan"], server["labels"]["label"])
        details.update(
            storage_devices={"storage_device": [{"storage": disk, "storage_title": device["title"], "type": "disk"}]},
            networking={"interfaces": {"interface": server["networking"]["interfaces"]["interface"]}},
            ip_addresses={"ip_address": [{"access": "utility", "address": "10.1.0.5", "family": "IPv4"}]},
        )
        self.servers[uuid] = details
        if self.after_create:
            self.after_create(uuid, disk)
        return details

    def _answer(self, status: int, data: object = None, headers: dict[str, str] | None = None) -> upcloud.Reply:
        body = json.dumps(data).encode() if data is not None else json.dumps({"error": {"error_message": MESSAGE}}).encode()
        return upcloud.Reply(status, headers or {}, body)

    def send(self, request: Any, timeout: float) -> upcloud.Reply:
        parts = urllib.parse.urlsplit(request.full_url)
        path, query = parts.path.removeprefix("/1.3"), urllib.parse.parse_qs(parts.query)
        method = request.get_method()
        self.requests.append((method, path, query))
        user = self.members[request.get_header("Authorization")]
        if user in self.denied:
            return self._answer(401)
        if self.landing and self.clock.now() >= self.landing[0]:
            self.make(self.landing[1])
            self.landing = None
        segments = path.strip("/").split("/")
        if method == "POST" and path == "/server":
            return self._create(json.loads(request.data))
        if method == "POST" and segments[-1] == "stop" and segments[1] in self.servers:
            self.servers[segments[1]]["state"] = "stopped"
            return self._answer(202, {"server": self.servers[segments[1]]})
        if method == "DELETE":
            return self._delete(segments[1], query)
        return self._get(user, path, segments, query)

    def _create(self, body: dict[str, Any]) -> upcloud.Reply:
        self.bodies.append(body)
        if self.create == "reject":
            return self._answer(self.reject_status)
        if self.create == "lose":
            if self.lands_after is not None:
                landed = json.loads(json.dumps(body))
                if self.disguise:
                    landed["server"]["hostname"] = landed["server"]["title"] = self.disguise
                self.landing = (self.clock.now() + self.lands_after, landed)
            raise TimeoutError
        return self._answer(202, {"server": self.make(body)})

    def _delete(self, uuid: str, query: dict[str, list[str]]) -> upcloud.Reply:
        server = self.servers.get(uuid)
        if server is None:
            return self._answer(404)
        if server["state"] != "stopped":
            return self._answer(400)
        del self.servers[uuid]
        for device in server.get("storage_devices", {}).get("storage_device", []):
            disk = self.storages[device["storage"]]
            if self.leaves == "backup":
                backup = next(self.ids)
                self.storages[backup] = {"uuid": backup, "title": "backup", "type": "backup", "origin": disk["uuid"], "servers": {"server": []}}
            if query.get("storages") == ["1"] and self.leaves != "storage":
                del self.storages[disk["uuid"]]
            else:
                disk["servers"]["server"] = []
        return self._answer(204, {})

    def _get(self, user: str, path: str, segments: list[str], query: dict[str, list[str]]) -> upcloud.Reply:
        if path == "/account":
            limits = {"gpus": self.gpu_limit, "cores": 200, "memory": 524288, "storage_maxiops": 10240, "storage_total": 40960}
            return self._answer(200, {"account": {"username": user, "resource_limits": limits}})
        if path == "/account/resource-usage":
            return self._answer(200, {"gpus": 0, "cores": 8, "memory": 8192, "storage_maxiops": self.maxiops_used, "storage_total": 50})
        if path == "/plan":
            gpu = {"name": SHAPE, "family": "gpu", "gpu_model": "NVIDIA RTX PRO 6000", "gpu_amount": 1, "core_number": 16, "memory_amount": 81920, "storage_size": 0, "current_offering": "yes"}
            cpu = {"name": FIXTURE_SHAPE, "core_number": 1, "memory_amount": 2048, "storage_size": 50}
            return self._answer(200, {"plans": {"plan": [gpu, cpu]}})
        if path == f"/storage/{upcloud.GPU_TEMPLATE}":
            title = "Ubuntu Server 24.04 LTS (with NVIDIA drivers & CUDA)"
            gpu = {"uuid": upcloud.GPU_TEMPLATE, "type": "template", "state": "online", "size": 20, "title": title, "template_type": "native"}
            return self._answer(200, {"storage": gpu})
        if path == f"/storage/{FIXTURE_TEMPLATE}":
            cpu = {"uuid": FIXTURE_TEMPLATE, "type": "template", "state": "online", "size": 10, "template_type": "cloud-init"}
            return self._answer(200, {"storage": cpu})
        if path == "/network/":
            return self._answer(200, {"networks": {"network": [{"type": "utility", "zone": ZONE}, {"type": "private", "zone": ZONE, "uuid": NETWORK}]}})
        if path == f"/network/{NETWORK}":
            return self._answer(200, {"network": {"uuid": NETWORK, "type": "private", "zone": ZONE}})
        if path == "/price":
            prices = {"name": ZONE, f"server_plan_{SHAPE}": {"price": RATE}, "storage_maxiops": {"price": 0.01, "amount": 1}}
            return self._answer(200, {"prices": {"currency": "XTS", "zone": [prices]}})
        if path == "/device/availability":
            date = email.utils.formatdate(usegmt=True)  # the provider's clock: the real one
            return self._answer(200, {ZONE: {"gpu_plans": {SHAPE: {"amount": self.stock}}}}, {"date": date})
        if path == "/server":
            label = query.get("label", [""])[0]
            listed = [s for s in self.servers.values() if not label or tuple(label.split("=", 1)) in {(i["key"], i["value"]) for i in s["labels"]["label"]}]
            listed = [s for s in listed if user != SCOPE or s["uuid"] not in self.hidden_from_launch]
            return self._answer(200, {"servers": {"server": [{k: s[k] for k in ("uuid", "hostname", "title", "zone", "plan", "state", "labels")} for s in listed]}})
        if segments[0] == "server":
            if segments[1] == PROTECTED:
                return self._answer(200, {"server": {"uuid": PROTECTED}}) if self.protected_visible else self._answer(403)
            return self._answer(200, {"server": self.servers[segments[1]]}) if segments[1] in self.servers else self._answer(404)
        if path in ("/storage/private", "/storage/backup"):
            kind = "backup" if path.endswith("backup") else "normal"
            return self._answer(200, {"storages": {"storage": [s for s in self.storages.values() if s["type"] == kind]}})
        if segments[0] == "storage" and segments[1] in self.storages:
            return self._answer(200, {"storage": self.storages[segments[1]]})
        return self._answer(404)

    def attempt_server(self, attempt: str) -> str | None:
        return next((u for u, s in self.servers.items() if s["hostname"] == f"rhi-trial-{attempt}"), None)


class FakeWorker:
    """The GPU VM's worker on the private network, as the relay reaches it."""

    def __init__(self, cloud: FakeUpCloud) -> None:
        self.cloud, self.key, self.answers, self.challenge = cloud, Ed25519PrivateKey.generate(), True, None
        self.reports = True  # whether the check it took ever reports
        self.secret = BOOTSTRAP  # the bootstrap secret it was given

    def request(self, method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
        vm = self.cloud.attempt_server(GPU)
        parts = urllib.parse.urlsplit(url)
        if vm is None or not self.answers or parts.hostname != WORKER_ADDRESS:
            return 0, b""
        key = public_text(self.key.public_key())
        if parts.path == "/ready":
            proof = workers.attestation(bytes.fromhex(self.secret), attempt=GPU, generation=1, vm=vm, key=key)
            return 200, json.dumps({"ready": True, "key": key, "vm": vm, "attestation": proof}).encode()
        if parts.path == "/check" and body is not None:
            self.challenge = json.loads(body)["challenge"]
            return 202, b""
        if parts.path == "/result" and self.challenge and self.reports:
            tests = dict.fromkeys(workers.TESTS, "passed")
            report = {"attempt": GPU, "generation": 1, "vm": vm, "challenge": self.challenge, "passed": True, "step": "passed", "tests": tests, "timings": {"end": 60}}
            return 200, workers.sign_report(report, self.key)
        return 204, b""


def _private(path: Path, text: str | bytes) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    path.chmod(0o600)
    return path


def _plan(attempt: str, **changes: Any) -> dict[str, Any]:
    fixture = attempt == FIXTURE
    return {
        "attempt": attempt,
        "provider": "upcloud",
        "scope": SCOPE,
        "site": ZONE,
        "shape": FIXTURE_SHAPE if fixture else SHAPE,
        "image_digest": "sha256:" + "0" * 64,
        "model_revision": "a" * 40,
        "unit_price_usd_per_hour": 0.05 if fixture else RATE,
        "billing_increment_seconds": 3600,
        "max_duration_minutes": 15 if fixture else 60,
        "expires_at": START + timedelta(days=1),
        "spend_ceiling_usd": 2.0 if fixture else 10.0,
        "cleanup_allowance_usd": 0.5 if fixture else 1.0,
        "approved_writes": sorted(upcloud_trial.WRITES),
        "charges": {"storage": 0.2, "network": 0.0, "helper": 0.5, "other": 0.0},
        **changes,
    }


@dataclasses.dataclass
class Env:
    root: Path
    clock: TickingClock
    cloud: FakeUpCloud
    worker: FakeWorker
    keys: dict[str, Ed25519PrivateKey]
    mailbox: DirectoryMailbox
    capsys: pytest.CaptureFixture[str]
    parties: list[Any] = dataclasses.field(default_factory=list)
    fixture_vm: str = ""
    outputs: list[str] = dataclasses.field(default_factory=list)
    helper_site: dict[str, Any] = dataclasses.field(default_factory=dict)  # where the helper's site file differs

    @property
    def state(self) -> Path:
        return self.root / "state"

    @property
    def site(self) -> Path:
        return self.state / upcloud_trial.SITE_FILE

    def values(self, attempt: str) -> dict[str, Any]:
        return _plan(attempt, launch_credential_file=str(self.root / "config" / "launch"), cleanup_credential_file=str(self.root / "config" / "cleanup"))

    def plan(self, attempt: str) -> plans.Plan:
        plan, found = plans.parse_table(self.values(attempt))
        assert plan is not None, found
        return plan

    def plan_file(self, attempt: str) -> Path:
        values = self.values(attempt)
        fields = [f"{k} = {v.isoformat() if isinstance(v, datetime) else json.dumps(v)}" for k, v in values.items() if k != "charges"]
        charges = [f"{k} = {v}" for k, v in values["charges"].items()]
        return _private(self.root / "config" / f"{attempt}.toml", "\n".join(["[trial]", *fields, "[trial.charges]", *charges]) + "\n")

    def write_site(self, role: str = "controller", **changes: Any) -> Path:
        values = {
            "role": role,
            "network": NETWORK,
            "worker_address": WORKER_ADDRESS,
            "helper_address": HELPER_ADDRESS,
            "worker_port": 8080,
            "bundle_port": 8081,
            "bundle_sha256": "c" * 64,
            "boot_disk_gib": 100,
            "price_list_rate": RATE,
            "cleanup_account": CLEANUP_ACCOUNT,
            "protected": [PROTECTED],
            "helpers": [HELPER],
            "mechanism": "management-host",
            "identity": "broad",  # as UpCloud's members are, behind the module's constrained cleaner
            "constrained_interface": True,
            "rehearsal_attempt": FIXTURE,
            "fixture_template": FIXTURE_TEMPLATE,
            **(self.helper_site if role == "helper" else {}),
            **changes,
        }
        lines = ["[site]", *(f"{k} = {json.dumps(v)}" for k, v in values.items())]
        if role == "controller":
            lines += ["[controller]", f'channels = "{self.state / "expiry"}"', f'approval = "{self.root / "config" / "approval.toml"}"']
            return _private(self.site, "\n".join(lines) + "\n")
        lines += ["[helper]", f'relay_state = "{self.root / "helper" / "relay"}"', f'bootstrap_key = "{self.root / "helper" / "bootstrap.key"}"']
        return _private(self.root / "helper" / upcloud_trial.SITE_FILE, "\n".join(lines) + "\n")

    def approve_scope(self, *, scope: str = SCOPE, expires: datetime | None = None, digest: str | None = None, setup: bool = True) -> None:
        digest = digest or upcloud_trial.load_site(self.site).digest
        expires = expires or START + timedelta(days=2)
        text = ""
        if setup:
            text += f"[setup]\nauthorized_at = {_iso(START)}\nretire_by = {_iso(START + timedelta(days=3))}\nceiling_usd = 20.0\n"
        text += (
            f'[scope]\nscope = "{scope}"\nsite = "{ZONE}"\nsite_digest = "{digest}"\n'
            f'cleanup_key = "{public_text(self.keys[CLEANUP].public_key())}"\nrelay_key = "{public_text(self.keys[RELAY].public_key())}"\n'
            f"approved_at = {_iso(START)}\nexpires_at = {_iso(expires)}\n"
        )
        _private(self.root / "config" / "approval.toml", text)

    def channel_config(self, attempt: str) -> Path:
        key = self.root / "config" / "controller.pem"
        peers = "\n".join(f'{r} = "{public_text(k.public_key())}"' for r, k in self.keys.items() if r != CONTROLLER)
        return _private(
            self.state / "expiry" / f"{attempt}.toml",
            f'[channel]\nrole = "controller"\nattempt = "{attempt}"\ngeneration = 1\nstate = "{self.state / "expiry" / (attempt + "-state")}"\n'
            f'signing_key = "{key}"\n[channel.peers]\n{peers}\n[mailbox]\ndirectory = "{self.mailbox.root}"\n',
        )

    def channel(self, role: str, attempt: str) -> Channel:
        peers = {r: k.public_key() for r, k in self.keys.items() if r != role}
        state = self.root / "helper" / f"{role}-{attempt}"
        return Channel(self.mailbox, attempt=attempt, generation=1, role=role, signer=self.keys[role], peers=peers, state=state)

    def start_helper(self, attempt: str) -> cleanup.Reconciler:
        """The site's reconciler (and, for the GPU attempt, its relay) for `attempt`, on the helper's
        own site file, ticking on every sleep of the clock."""
        plan = self.plan(attempt)
        trial = upcloud_trial.Trial(plan, upcloud_trial.load_site(self.write_site("helper")))
        cleaner = upcloud_trial.Cleaner(trial)
        reconciler = cleanup.Reconciler(
            self.root / "helper" / f"reconciler-{attempt}",
            binding=expiry.Binding.from_plan(plan, 1),
            path=trial.site.path,
            channel=self.channel(CLEANUP, attempt),
            controller_key=self.keys[CONTROLLER].public_key(),
            cleaner=cleaner,
            clock=self.clock,
            charges=cleaner,
        )
        relay = channels.Relay(self.channel(RELAY, attempt), upcloud_trial.Worker(trial), scope=SCOPE, plan_digest=plan.digest, latest=plan.expires_at, clock=self.clock)
        busy = False

        def tick() -> None:
            nonlocal busy
            if not busy:
                busy = True
                try:
                    reconciler.tick()
                    relay.tick()
                finally:
                    busy = False

        self.clock.others[:] = [tick]
        self.parties = [reconciler, relay]
        return reconciler

    def cli(self, *argv: str | Path, answer: str | None = None) -> tuple[int, str]:
        self.capsys.readouterr()
        host = Host(os.getuid(), self.root / "checkout", self.state, "", (), lambda: True, lambda a: subprocess.CompletedProcess(a, 1), lambda p: 2**40)
        code = main([str(w) for w in argv], host=host, importer=importlib.import_module, clock=self.clock, ask=lambda question: answer)
        out = self.capsys.readouterr()
        self.outputs.append(out.out + out.err)
        return code, out.out + out.err

    def approve(self, attempt: str) -> str:
        """`approve --plan`, the digest retyped; the attempt's reference."""
        path = self.plan_file(attempt)
        self.channel_config(attempt)
        code, out = self.cli("approve", "--plan", path, answer=self.plan(attempt).digest)
        assert code == 0, out
        return next(line.split()[1] for line in out.splitlines() if line.startswith("trial "))

    def wait(self, minutes: float) -> None:
        for _ in range(int(minutes * 4)):
            self.clock.sleep(15)

    def module(self, *argv: str | Path) -> tuple[int, str]:
        self.capsys.readouterr()
        code = upcloud_trial.main([str(w) for w in argv])
        out = self.capsys.readouterr()
        self.outputs.append(out.out + out.err)
        return code, out.out + out.err

    def rehearse(self, how: str = "offline") -> None:
        """The non-GPU rehearsal, as the runbook runs it: the fixture created, WSL lost, the
        helper's expiry at the deadline, then WSL back and the attempt settled. `online` keeps WSL
        up (its own cleanup and cancellation); `cancelled` cancels it while WSL is away, so the
        helper deletes it on request; `vanished` removes the fixture behind the helper."""
        ref = self.approve(FIXTURE)
        self.start_helper(FIXTURE)
        if how == "online":
            assert self.cli("run", "upcloud")[0] == 1
        else:
            lose_wsl(self)
            self.fixture_vm = self.cloud.attempt_server(FIXTURE) or ""
            self.wait(2)  # the helper binds the fixture
            if how == "vanished":  # someone else deletes it, disk and all, before the deadline
                server = self.cloud.servers.pop(self.cloud.attempt_server(FIXTURE) or "")
                for device in server["storage_devices"]["storage_device"]:
                    del self.cloud.storages[device["storage"]]
            if how == "cancelled":  # an early cancellation, not an expiry: the helper deletes, on request
                assert expiry.cancel(channels.load_config(self.state / "expiry" / f"{FIXTURE}.toml").open())
            self.wait(35)
            self.cli("reconcile", ref, answer=ref)
        assert self.cloud.attempt_server(FIXTURE) is None

    def secrets_kept(self) -> None:
        """No token, bootstrap secret or provider message in anything the trial printed or kept."""
        kept = [*self.outputs, *(p.read_text(errors="replace") for p in self.state.rglob("*") if p.is_file() and p.suffix in (".json", ""))]
        kept += [p.read_text() for p in self.mailbox.root.rglob("*.json")]
        assert not [s for s in SECRETS if any(s in text for text in kept)]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Env:
    for folder in ("state", "config", "helper", "checkout"):
        (tmp_path / folder).mkdir(mode=0o700)
    clock = TickingClock(START)
    cloud = FakeUpCloud(clock)
    keys = {role: Ed25519PrivateKey.generate() for role in (CONTROLLER, CLEANUP, RELAY)}
    made = Env(tmp_path, clock, cloud, FakeWorker(cloud), keys, DirectoryMailbox(tmp_path / "mailbox"), capsys)
    pem = keys[CONTROLLER].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    _private(tmp_path / "config" / "controller.pem", pem)
    _private(tmp_path / "config" / "launch", LAUNCH_TOKEN)
    _private(tmp_path / "config" / "cleanup", CLEANUP_TOKEN)
    _private(tmp_path / "helper" / "bootstrap.key", BOOTSTRAP)
    made.write_site()
    made.approve_scope()
    monkeypatch.setattr(upcloud, "_send", cloud.send)
    monkeypatch.setattr(upcloud_trial, "CLOCK", clock)
    monkeypatch.setattr(upcloud_trial, "site_path", lambda: made.site)
    monkeypatch.setattr(upcloud_trial, "worker_request", made.worker.request)
    return made


def lose_wsl(env: Env) -> None:
    """`run upcloud`, with WSL gone at the first readiness poll after the create."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upcloud_trial.Worker, "_bound", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            env.cli("run", "upcloud")


def _gpu_run(env: Env) -> tuple[str, int, str]:
    ref = env.approve(GPU)
    env.start_helper(GPU)
    code, out = env.cli("run", "upcloud")
    return ref, code, out


# A clean pass.


def test_a_rehearsed_attempt_creates_one_private_vm_and_leaves_nothing(env: Env) -> None:
    env.rehearse()
    assert env.module("rehearsal", "--plan", env.plan_file(GPU)) == (0, "rehearsal proven\n")
    ref, code, out = _gpu_run(env)
    assert code == 0 and f"trial {ref} upcloud deleted" in out and '"outcome": "passed"' in out
    body = env.cloud.bodies[-1]
    assert env.cloud.posts() == 2 and body["server"]["plan"] == SHAPE  # the fixture's, then the GPU's
    assert upcloud_trial.private_body(body, upcloud_trial.load_site(env.site), SECRETS[:3])
    assert body["server"]["labels"]["label"] == [{"key": "rhi-trial-attempt", "value": GPU}]
    assert "ssh_keys" not in json.dumps(body) and BOOTSTRAP not in body["server"]["user_data"]
    deletes = [(m, p, q) for m, p, q in env.cloud.requests if m in ("POST", "DELETE") and p != "/server"]
    assert [m for m, _, _ in deletes][-2:] == ["POST", "DELETE"] and deletes[-1][2] == {"storages": ["1"], "backups": ["delete"]}
    assert not [r for r in env.cloud.requests if PROTECTED in r[1] and r[0] != "GET"]
    reconciler = env.parties[0]
    env.wait(1)
    assert reconciler.result == cleanup.Result.CLEAN
    assert env.module("inventory", "--plan", env.plan_file(GPU)) == (0, "inventory servers 0 disks 0 backups 0\n")
    record = json.loads((env.state / upcloud_trial.RECORDS / f"{GPU}.json").read_text())
    assert record["label"] == f"rhi-trial-attempt={GPU}" and record["status"] == "succeeded"
    env.secrets_kept()


# Refusals before anything is created.


def _rekeyed_after_proof(env: Env) -> None:
    """The rehearsal proven, then the cleanup key replaced everywhere and approved: what the
    channel accepted under the old key proves nothing under the new one."""
    assert env.module("rehearsal", "--plan", env.plan_file(GPU))[0] == 0
    env.keys[CLEANUP] = Ed25519PrivateKey.generate()
    env.channel_config(FIXTURE)
    env.approve_scope()


def _helper_site(**changes: Any) -> Any:
    """The helper's site file, from the GPU attempt on, with `changes` WSL's does not have."""

    def gate(env: Env) -> None:
        env.helper_site.update(changes)

    return gate


def _declared_owned_only(env: Env) -> None:
    """A site file that declares the identity owned-only, so nothing would need demonstrating,
    while the helper the cleaner must see is gone."""
    env.write_site(identity="owned-only", constrained_interface=False)
    env.approve_scope()
    env.cloud.servers.pop(HELPER)


def _helper_with_wsls_site_file(env: Env) -> None:
    """The helper given WSL's own site file, byte for byte: every value its cleaner applies
    matches, but its role is `controller`, under which it keeps no baseline of its own."""
    write = env.write_site

    def copied(role: str = "controller", **changes: Any) -> Path:
        path = write(role, **changes)
        if role == "helper":
            path.write_bytes(env.site.read_bytes())
        return path

    env.write_site = copied


def _cleanup_member_replaced(env: Env) -> None:
    """Another cleanup member since the rehearsal, on both hosts and approved, under the same keys:
    what the first member's token was shown to do says nothing of this one's."""
    env.cloud.members[f"Bearer {CLEANUP_TOKEN}"] = "trials-cleanup-2"
    env.helper_site.update(cleanup_account="trials-cleanup-2")
    env.write_site(cleanup_account="trials-cleanup-2")
    env.approve_scope()


def _foreign_to_launch(env: Env) -> None:
    other = "0f000000-0000-4000-8000-0000000000dd"
    env.cloud.servers[other] = env.cloud._summary(other, "someone-elses", FIXTURE_SHAPE, [])
    env.cloud.hidden_from_launch.add(other)


@pytest.mark.parametrize(
    ("change", "line"),
    [
        (lambda cloud: setattr(cloud, "stock", 0), "error no-stock availability"),
        (lambda cloud: setattr(cloud, "gpu_limit", 0), "error quota-exhausted quota"),
        (lambda cloud: cloud.denied.add(SCOPE), "error access-denied account"),
        (lambda cloud: cloud.denied.add(CLEANUP_ACCOUNT), "error access-denied account"),
    ],
    ids=["no-stock", "no-quota", "launch-denied", "cleanup-denied"],
)
def test_no_stock_no_quota_or_denied_access_refuses_before_the_guard_or_the_create(env: Env, change: Any, line: str) -> None:
    change(env.cloud)
    ref, code, out = _gpu_run(env)
    assert code == 1 and line in out.splitlines() and f"trial {ref} upcloud cancelled-before-dispatch" in out
    assert env.cloud.posts() == 0 and not list(env.mailbox.root.rglob(f"{GPU}/g1/controller/*"))
    env.secrets_kept()


@pytest.mark.parametrize(
    ("rehearsal", "gate", "line"),
    [
        ("offline", lambda env: (env.root / "config" / "approval.toml").unlink(), "error setup-unauthorized approval"),
        ("offline", lambda env: env.approve_scope(expires=START + timedelta(minutes=10)), "error scope-approval-missing approval"),
        ("offline", lambda env: env.approve_scope(scope="another-workspace"), "error scope-approval-missing approval"),
        ("offline", lambda env: env.approve_scope(digest="sha256:" + "f" * 64), "error scope-approval-missing approval"),
        ("offline", lambda env: env.write_site(boot_disk_gib=200), "error scope-approval-missing approval"),
        ("offline", lambda env: env.write_site(worker_address="100.64.0.20"), "error public-exposure-refused site"),
        ("offline", lambda env: env.write_site(helper_address="0.0.0.0"), "error public-exposure-refused site"),
        ("offline", lambda env: setattr(env.cloud, "protected_visible", True), "error scope-unsafe scope"),
        (None, lambda env: None, "error rehearsal-unproven rehearsal"),
        ("online", lambda env: None, "error rehearsal-unproven rehearsal"),
        ("cancelled", lambda env: None, "error rehearsal-unproven rehearsal"),
        ("offline", lambda env: env.cloud.servers.update({env.fixture_vm: {**env.cloud.servers[HELPER], "uuid": env.fixture_vm}}), "error rehearsal-unproven rehearsal"),
        ("vanished", lambda env: None, "error rehearsal-unproven rehearsal"),
        ("offline", lambda env: (env.keys.update({CLEANUP: Ed25519PrivateKey.generate()}), env.approve_scope()), "error rehearsal-unproven rehearsal"),
        ("offline", _rekeyed_after_proof, "error rehearsal-unproven rehearsal"),
        ("offline", _helper_site(network="0f000000-0000-4000-8000-0000000000ee"), "error guard-evidence-stale guard"),
        ("offline", _helper_site(protected=[]), "error guard-evidence-stale guard"),
        ("offline", _helper_with_wsls_site_file, "error guard-evidence-stale guard"),
        ("offline", _cleanup_member_replaced, "error rehearsal-unproven rehearsal"),
        ("offline", _declared_owned_only, "error cleaner-unproven guard"),
        ("offline", _foreign_to_launch, "error scope-unsafe scope"),
        ("offline", lambda env: (env.write_site(price_list_rate=RATE - 1), env.approve_scope()), "error plan-changed price"),
        ("offline", lambda env: setattr(env.cloud, "maxiops_used", 10200), "error quota-exhausted storage"),
        (None, lambda env: env.write_site(constrained_interface=False), "error cleaner-unproven guard"),
        ("offline", lambda env: env.cloud.servers.pop(HELPER), "error cleaner-unproven guard"),
    ],
    ids=[
        "no-approval",
        "expired",
        "other-scope",
        "other-site",
        "site-changed",
        "public-worker",
        "wildcard-helper",
        "protected-visible",
        "no-rehearsal",
        "rehearsal-cleaned-by-wsl",
        "rehearsal-cancelled",
        "fixture-still-there",
        "fixture-vanished",
        "other-cleanup-signer",
        "signer-replaced-after-proof",
        "helper-on-other-network",
        "helper-protects-less",
        "helper-with-wsls-site-file",
        "cleanup-member-replaced",
        "owned-only-declared",
        "server-only-the-cleaner-sees",
        "price-changed",
        "no-room-for-the-disk",
        "broad-cleaner-undemonstrated",
        "helper-invisible-to-cleaner",
    ],
)
def test_a_gate_that_does_not_hold_creates_no_gpu(env: Env, rehearsal: str | None, gate: Any, line: str) -> None:
    if rehearsal:
        env.rehearse(rehearsal)
    gate(env)
    posts = env.cloud.posts()
    ref, code, out = _gpu_run(env)
    assert code == 1 and line in out.splitlines() and f"trial {ref} upcloud cancelled-before-dispatch" in out
    assert env.cloud.posts() == posts and env.cloud.attempt_server(GPU) is None


def test_an_approval_that_lapses_while_the_guard_arms_sends_no_create(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.rehearse()
    lapse = env.clock.now() + timedelta(minutes=10)
    env.approve_scope(expires=lapse)
    arm = expiry.RemoteGuard.arm

    def slow(guard: expiry.RemoteGuard, *args: Any) -> controller.ExpiryProof:
        proof = arm(guard, *args)
        env.clock.moment = lapse - timedelta(seconds=30)  # armed, and the approval runs out before the create's deadline
        return dataclasses.replace(proof, issued_at=env.clock.now())

    monkeypatch.setattr(expiry.RemoteGuard, "arm", slow)
    ref, code, out = _gpu_run(env)
    assert code == 1 and "error scope-approval-missing approval" in out and f"trial {ref} upcloud cancelled-before-dispatch" in out
    assert env.cloud.posts() == 1 and not (env.state / upcloud_trial.RECORDS / f"{GPU}.json").exists()


# The create's outcomes.


@pytest.mark.parametrize("status", [409, 403, 402], ids=["stock-or-quota", "denied", "credit"])
def test_a_create_the_provider_refuses_is_settled_as_rejected(env: Env, status: int) -> None:
    env.rehearse()
    env.cloud.create, env.cloud.reject_status = "reject", status
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud rejected" in out and "reason create-rejected" in out
    assert env.cloud.posts() == 2
    env.secrets_kept()


def test_a_lost_reply_is_never_repeated_and_a_late_server_is_proven_and_deleted(env: Env) -> None:
    env.rehearse()
    env.cloud.create, env.cloud.lands_after = "lose", timedelta(minutes=20)
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud unresolved" in out
    env.wait(10)  # the server lands, unannounced
    assert env.cloud.attempt_server(GPU) is not None
    code, out = env.cli("reconcile", ref)
    assert code == 0 and f"trial {ref} upcloud deleted" in out
    assert env.cloud.posts() == 2 and env.cloud.attempt_server(GPU) is None  # one create for each attempt, ever
    env.secrets_kept()


def _stages(out: str) -> dict[str, str]:
    return {s["stage"]: s["outcome"] for s in json.loads(out.split("summary ", 1)[1])["stages"]}


def test_a_worker_that_never_answers_fails_boot_though_its_vm_was_bound(env: Env) -> None:
    env.rehearse()
    env.worker.answers = False
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud deleted" in out and "reason readiness-timeout" in out
    assert _stages(out)["boot"] == "failed" and env.cloud.attempt_server(GPU) is None


def test_a_result_that_never_comes_ends_at_its_deadline_and_the_vm_is_still_deleted(env: Env) -> None:
    env.rehearse()
    env.worker.reports = False
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud deleted" in out and "reason deadline-reached" in out
    assert _stages(out)["boot"] == "passed" and env.cloud.attempt_server(GPU) is None


def test_after_wsl_is_lost_the_helper_keeps_the_result_and_deletes_the_vm_at_its_deadline(env: Env) -> None:
    env.rehearse()
    ref = env.approve(GPU)
    reconciler = env.start_helper(GPU)
    lose_wsl(env)
    assert env.cli("status", ref) == (0, f"trial {ref} upcloud created\n")
    env.wait(80)  # WSL stays off past the deadline
    assert reconciler.result == cleanup.Result.CLEAN and env.cloud.attempt_server(GPU) is None
    env.capsys.readouterr()
    assert channels.main(["retrieve", "--config", str(env.state / "expiry" / f"{GPU}.toml")]) == 0
    assert env.capsys.readouterr().out == "certified check passed cleanup clean\n"
    code, out = env.cli("reconcile", ref, answer=ref)
    assert code == 0 and f"trial {ref} upcloud resolved-by-operator" in out
    assert env.cloud.posts() == 2
    env.secrets_kept()


@pytest.mark.parametrize("leaves", ["storage", "backup"])
def test_a_storage_or_backup_left_behind_keeps_the_attempt_outstanding_until_it_is_removed(env: Env, leaves: str) -> None:
    env.rehearse()
    env.cloud.leaves = leaves
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud unresolved" in out and "reason cleanup-unresolved" in out
    assert _stages(out)["cleanup"] != "passed" and env.cloud.attempt_server(GPU) is None
    env.wait(100)  # the helper, past its deadline and attention window: it never deletes a storage on its own
    reconciler = env.parties[0]
    assert reconciler.result == cleanup.Result.ATTENTION and cleanup.Flag.DELETION_UNAPPLIED in reconciler.flags
    code, out = env.module("inventory", "--plan", env.plan_file(GPU))
    assert code == 1 and out == ("inventory servers 0 disks 1 backups 0\n" if leaves == "storage" else "inventory servers 0 disks 0 backups 1\n")
    env.cloud.storages.clear()  # the owner removes it (the runbook's removal)
    assert env.cli("reconcile", ref)[1].startswith(f"trial {ref} upcloud deleted")
    env.wait(1)
    assert reconciler.result == cleanup.Result.CLEAN


# Ownership: proven independently of the label, and exclusive before any cascading delete.


def _impostor(env: Env) -> None:
    """After a lost reply, a server under the attempt's label that the proof does not name."""
    env.cloud.create, env.cloud.lands_after, env.cloud.disguise = "lose", timedelta(), "someone-elses"


def _shared(env: Env) -> None:
    env.cloud.after_create = lambda uuid, disk: env.cloud.storages[disk]["servers"]["server"].append(HELPER)


def _foreign_backup(env: Env) -> None:
    def add(uuid: str, disk: str) -> None:
        env.cloud.storages["0f000000-0000-4000-8000-00000000000f"] = {"uuid": "0f000000-0000-4000-8000-00000000000f", "type": "backup", "origin": HELPER}
        env.cloud.storages[disk]["backups"]["backup"].append("0f000000-0000-4000-8000-00000000000f")

    env.cloud.after_create = add


def _old_disk(env: Env) -> None:
    """A disk made before the attempt, retitled after its boot disk and attached to its VM alone."""

    def attach(uuid: str, boot: str) -> None:
        disk = next(env.cloud.ids)
        env.cloud.storages[disk] = {**env.cloud.storages[boot], "uuid": disk, "servers": {"server": [uuid]}}
        env.cloud.servers[uuid]["storage_devices"]["storage_device"].append({"storage": disk, "type": "disk"})

    env.cloud.after_create = attach


def _unknown(block: str) -> Any:
    """UpCloud's reply without the backups of the disk, or without the server's addresses."""

    def omit(env: Env) -> None:
        def change(uuid: str, disk: str) -> None:
            if block == "backups":
                env.cloud.storages[disk]["backups"] = None
            else:
                env.cloud.servers[uuid].update(networking=None, ip_addresses=None)

        env.cloud.after_create = change

    return omit


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_impostor, "cleanup-blocked"),
        (_shared, "cleanup-blocked"),
        (_foreign_backup, "cleanup-blocked"),
        (_old_disk, "cleanup-blocked"),
        (_unknown("backups"), "cleanup-unresolved"),
        (_unknown("addresses"), "cleanup-unresolved"),
    ],
    ids=["unproven-label", "shared-disk", "foreign-backup", "unexplained-disk", "backups-unknown", "addresses-unknown"],
)
def test_what_is_not_proven_the_attempts_alone_is_never_deleted(env: Env, change: Any, reason: str) -> None:
    env.rehearse()
    change(env)
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud unresolved" in out and f"reason {reason}" in out
    assert [r for r in env.cloud.requests if r[0] == "DELETE"][1:] == []  # only the fixture's, in the rehearsal


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s["networking"]["interfaces"]["interface"].append({"type": "public", "ip_addresses": {"ip_address": [{"family": "IPv4"}]}}),
        lambda s: s["networking"]["interfaces"]["interface"][1]["ip_addresses"]["ip_address"][0].update(floating="yes"),
        lambda s: s["networking"]["interfaces"]["interface"][1].update(network="0f000000-0000-4000-8000-0000000000ff"),
        lambda s: s["login_user"].update(ssh_keys={"ssh_key": ["ssh-ed25519 AAAA"]}),
        lambda s: s.update(password_delivery="email"),
        lambda s: s.update(metadata="no"),
        lambda s: s.update(user_data=s["user_data"] + f"\n# {LAUNCH_TOKEN}\n"),
        lambda s: s.update(simple_backup="0100,dailies"),
    ],
    ids=["public-interface", "floating-address", "other-network", "ssh-key", "password", "no-metadata", "token", "backups"],
)
def test_a_create_body_that_is_not_private_and_credential_free_is_refused(env: Env, change: Any) -> None:
    site = upcloud_trial.load_site(env.site)
    body = upcloud_trial.create_body(env.plan(GPU), site, fixture=False)
    assert upcloud_trial.private_body(body, site, (LAUNCH_TOKEN,))
    change(body["server"])
    assert not upcloud_trial.private_body(body, site, (LAUNCH_TOKEN,))


def test_the_relay_trusts_a_worker_key_only_with_its_vms_attestation(env: Env) -> None:
    site = upcloud_trial.load_site(env.write_site("helper"))
    relay_end = upcloud_trial.Worker(upcloud_trial.Trial(env.plan(GPU), site))
    vm = env.cloud.make(upcloud_trial.create_body(env.plan(GPU), site, fixture=False))["uuid"]
    assert relay_end.ready(Resource(vm, SCOPE, GPU))
    assert not relay_end.ready(Resource(HELPER, SCOPE, GPU))  # it attests another VM than this one
    env.worker.secret = "cd" * 32  # whoever answers at the address without the attempt's secret
    assert not relay_end.ready(Resource(vm, SCOPE, GPU))


# The commands as the runbook gives them, and the configuration it ships.


def test_the_documented_commands_load_the_module_without_the_test_path() -> None:
    repo = Path(__file__).resolve().parents[3]
    load = "import importlib; from tools.provider_trials import controller as c; c.load_module(c.Provider.UPCLOUD, importlib.import_module)"
    done = subprocess.run(
        [sys.executable, "-E", "-c", load],
        cwd=repo,
        capture_output=True,
        check=False,
        env={"PATH": os.environ.get("PATH", "")},
    )
    assert done.returncode == 0, done.stderr[-400:]


def test_the_examples_cleanup_path_rehearses_once_its_cleaner_is_demonstrated(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    example = tomllib.loads(Path(upcloud_trial.__file__).with_name("example-upcloud-site.toml").read_text())["site"]
    path = {k: example[k] for k in ("mechanism", "identity", "constrained_interface")}
    write = env.write_site
    monkeypatch.setattr(env, "write_site", lambda role="controller", **changes: write(role, **path, **changes))
    env.write_site()  # on both hosts, the helper's when it starts
    assert env.module("cleaner", "--plan", env.plan_file(FIXTURE)) == (
        0,
        "cleaner refused helpers 1 protected 1 writes 0\n",
    )
    env.rehearse()
    assert env.cloud.posts() == 1 and env.module("rehearsal", "--plan", env.plan_file(GPU))[0] == 0
    assert not [r for r in env.cloud.requests if HELPER in r[1] and r[0] != "GET"]


def test_the_inventory_is_certified_only_for_the_configured_cleanup_member(env: Env) -> None:
    env.rehearse()
    assert env.module("inventory", "--plan", env.plan_file(GPU)) == (0, "inventory servers 0 disks 0 backups 0\n")
    _private(env.root / "config" / "cleanup", LAUNCH_TOKEN)
    assert env.module("inventory", "--plan", env.plan_file(GPU)) == (
        1,
        "error scope-unsafe account\ninventory: failed\n",
    )


RUNBOOK = Path(__file__).resolve().parents[3] / "docs" / "runbooks" / "provider-trials-upcloud.md"


def _recipe(marker: str) -> str:
    """The runbook's one shell block that holds `marker`, as the owner runs it."""
    blocks = re.findall(r" +```sh\n(.*?)\n +```", RUNBOOK.read_text(encoding="utf-8"), re.DOTALL)
    (block,) = [b for b in blocks if marker in b]
    return block


def _bash(script: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", script], cwd=cwd, capture_output=True, text=True, check=False)


def test_the_documented_bundle_copy_keeps_the_bootstrap_secret_private_from_the_start(tmp_path: Path) -> None:
    recipe = _recipe("bootstrap.key").replace("/srv/rhi-trial-bundle/<attempt>", "served").replace("/etc/rhi-trial-relay/", "relay/")
    stubs = f"""umask 022
mkdir relay
sudo() {{ :; }}
chown() {{ :; }}
python3() {{ "{sys.executable}" "$@"; }}
install() {{ local a=(); while (($#)); do case $1 in -o|-g) shift 2 ;; *) a+=("$1"); shift ;; esac; done; command install "${{a[@]}}"; }}
set -e
"""
    done = _bash(stubs + recipe, tmp_path)
    assert done.returncode == 0, done.stderr
    served, relay = tmp_path / "served" / "bootstrap.key", tmp_path / "relay" / "bootstrap.key"
    assert served.stat().st_mode & 0o077 == 0 and relay.stat().st_mode & 0o777 == 0o600
    assert served.read_text() == relay.read_text() and len(served.read_text().strip()) == 64


def _served_bundle(root: Path, *, digest: str | None = None, tamper: bool = False) -> str:
    """A bundle as the bundle server serves it, and the index digest the read-back is given."""
    files = {"runtime.tar": b"runtime", "model/weights.bin": b"weights"}
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    index = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items())
    (root / "bundle.sha256").write_text(index)
    real = hashlib.sha256(index.encode()).hexdigest()
    (root / "worker.toml").write_text(f'bundle_sha256 = "{real}"\n')
    if tamper:
        (root / "model" / "weights.bin").write_bytes(b"other")
    return digest or real


@pytest.mark.parametrize(
    ("case", "markers"),
    [
        ("as-built", ["served-bundle-ok", "served-config-ok"]),
        ("other-index", []),
        ("tampered-file", []),
        ("partial:runtime.tar", []),  # the transfer ended early (curl's exit 18), whatever it had delivered
        ("partial:worker.toml", ["served-bundle-ok"]),
    ],
)
def test_the_documented_read_back_reports_success_only_when_every_check_passed(tmp_path: Path, case: str, markers: list[str]) -> None:
    source, work = tmp_path / "source", tmp_path / "work"
    source.mkdir()
    work.mkdir()
    digest = _served_bundle(source, digest="0" * 64 if case == "other-index" else None, tamper=case == "tampered-file")
    recipe = _recipe("served-bundle-ok").replace("<bundle_sha256>", digest).replace("/var/tmp", str(work))
    stubs = f"""curl() {{
  local out="" url=""
  while (($#)); do case $1 in -o) out=$2; shift 2 ;; -*) shift ;; *) url=$1; shift ;; esac; done
  local file="{source}/${{url#*/<attempt>/}}"
  [ -f "$file" ] || return 22
  if [ -n "$out" ]; then cat "$file" > "$out"; else cat "$file"; fi
  if [ "${{url##*/}}" = "{case.removeprefix("partial:")}" ]; then return 18; fi
}}
"""
    done = _bash(stubs + recipe, tmp_path)
    assert [line for line in done.stdout.splitlines() if line.startswith("served-")] == markers


# The create: the checked authority, after its record, in the template's own login.


def test_a_cloud_init_template_gets_a_discarded_key_and_nothing_else_to_log_in_with(env: Env) -> None:
    env.rehearse()
    fixture = env.cloud.bodies[0]["server"]["login_user"]  # the fixture's template is a cloud-init one
    assert set(fixture) == {"ssh_keys"} and fixture["ssh_keys"]["ssh_key"][0].startswith("ssh-ed25519 ")
    site = upcloud_trial.load_site(env.site)
    key = upcloud_trial.discarded_login_key()
    body = upcloud_trial.create_body(env.plan(GPU), site, fixture=False, cloud_init=True, login_key=key)
    assert upcloud_trial.private_body(body, site, (LAUNCH_TOKEN,), key)
    assert not upcloud_trial.private_body(
        body, site, (LAUNCH_TOKEN,), upcloud_trial.discarded_login_key()
    )  # another key
    assert not list(env.root.rglob("*.pem"))[1:]  # only the controller's channel key: no login key kept


@pytest.mark.parametrize(
    "slept",
    [timedelta(days=4), controller.PROOF_MAX_AGE + timedelta(seconds=1)],
    ids=["approval-lapsed", "guard-proof-stale"],
)
def test_a_create_whose_record_write_outlived_its_authorization_sends_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, slept: timedelta
) -> None:
    env.rehearse()
    begin = upcloud_trial.Records.begin

    def suspended(records: upcloud_trial.Records, *args: Any) -> bool:
        written = begin(records, *args)
        env.clock.moment += slept  # the host slept while the record was written
        return written

    monkeypatch.setattr(upcloud_trial.Records, "begin", suspended)
    ref, code, out = _gpu_run(env)
    assert code == 1 and f"trial {ref} upcloud cancelled-before-dispatch" in out and env.cloud.posts() == 1
    assert json.loads((env.state / upcloud_trial.RECORDS / f"{GPU}.json").read_text())["status"] == "unsent"


def test_the_create_goes_out_with_the_launch_token_the_preflight_checked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.rehearse()
    arm = expiry.RemoteGuard.arm

    def rotated(guard: expiry.RemoteGuard, *args: Any) -> controller.ExpiryProof:
        proof = arm(guard, *args)
        _private(env.root / "config" / "launch", CLEANUP_TOKEN)  # the file now holds another member's token
        return proof

    monkeypatch.setattr(expiry.RemoteGuard, "arm", rotated)
    sent: list[str | None] = []
    send = env.cloud.send

    def record(request: Any, timeout: float) -> upcloud.Reply:
        if (request.get_method(), urllib.parse.urlsplit(request.full_url).path) == ("POST", "/1.3/server"):
            sent.append(request.get_header("Authorization"))
        return send(request, timeout)

    monkeypatch.setattr(upcloud, "_send", record)
    _, code, _ = _gpu_run(env)
    assert code == 0 and sent == [f"Bearer {LAUNCH_TOKEN}"]


# The helper alone, with WSL gone: what it proves, keeps and certifies.


def _offline_fixture(env: Env) -> cleanup.Reconciler:
    env.approve(FIXTURE)
    helper = env.start_helper(FIXTURE)
    lose_wsl(env)
    env.wait(2)  # the helper binds the fixture
    return helper


def test_the_helper_deletes_a_fixture_whose_disk_reports_no_creation_time(env: Env) -> None:
    env.cloud.after_create = lambda uuid, disk: env.cloud.storages[disk].pop("created")  # as UpCloud's normal disks
    helper = _offline_fixture(env)
    env.wait(35)
    assert env.cloud.attempt_server(FIXTURE) is None and helper.result == cleanup.Result.CLEAN


def test_a_delete_upcloud_refused_is_no_expiry_proof_whatever_removes_the_fixture(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = _offline_fixture(env)
    vm = env.cloud.attempt_server(FIXTURE)
    with monkeypatch.context() as refused:
        refused.setattr(env.cloud, "_delete", lambda *a: env.cloud._answer(403))
        env.wait(35)
    assert vm in env.cloud.servers
    env.cloud.servers.pop(vm)  # removed some other way
    env.cloud.storages.clear()
    env.wait(1)
    assert helper.result == cleanup.Result.CLEAN
    assert env.module("rehearsal", "--plan", env.plan_file(GPU)) == (
        1,
        "error rehearsal-unproven rehearsal\nrehearsal: failed\n",
    )


def test_a_look_alike_of_the_bound_fixture_is_an_incident_and_is_never_deleted(env: Env) -> None:
    helper = _offline_fixture(env)
    first = env.cloud.attempt_server(FIXTURE) or ""
    server = env.cloud.servers.pop(first)
    for device in server["storage_devices"]["storage_device"]:
        del env.cloud.storages[device["storage"]]
    second = env.cloud.make(env.cloud.bodies[-1])["uuid"]  # the same label, names and plan, made later
    env.wait(35)
    assert second in env.cloud.servers and cleanup.Flag.OWNERSHIP_UNCERTAIN in helper.flags
    assert not [r for r in env.cloud.requests if second in r[1] and r[0] != "GET"]


@pytest.mark.parametrize(
    ("swapped_in", "original"),
    [({"size": 10}, {}), ({}, {"title": "detached-original"})],
    ids=["another-size", "a-perfect-copy-and-the-original-renamed"],
)
def test_a_disk_swapped_in_before_the_helper_looked_is_never_deleted(
    env: Env, swapped_in: dict[str, Any], original: dict[str, Any]
) -> None:
    env.approve(FIXTURE)
    helper = env.start_helper(FIXTURE)
    lose_wsl(env)
    vm = env.cloud.attempt_server(FIXTURE) or ""
    env.cloud.servers[vm]["state"] = "stopped"
    device = env.cloud.servers[vm]["storage_devices"]["storage_device"][0]
    boot = env.cloud.storages[device["storage"]]
    swapped = next(env.cloud.ids)  # made later, titled as the boot disk, attached to the VM alone
    env.cloud.storages[swapped] = {**boot, "uuid": swapped, **swapped_in}
    boot.update(servers={"server": []}, **original)  # the create's own disk: detached, and still billed
    device["storage"] = swapped
    env.wait(37)
    assert swapped in env.cloud.storages and vm in env.cloud.servers
    assert not [r for r in env.cloud.requests if r[0] == "DELETE"]
    assert helper.result == cleanup.Result.ATTENTION and cleanup.Flag.OWNERSHIP_UNCERTAIN in helper.flags
    del env.cloud.storages[boot["uuid"]]  # the original goes: what took its place is no better explained
    env.start_helper(FIXTURE)  # nor after a restart: what the helper saw is kept
    env.wait(2)
    assert swapped in env.cloud.storages and vm in env.cloud.servers
    assert not [r for r in env.cloud.requests if r[0] == "DELETE"]


@pytest.mark.parametrize("unanswered", ["/storage/backup", "/account", "/server"])
def test_a_swapped_disk_seen_in_a_look_that_failed_part_way_is_still_never_deleted(
    env: Env, monkeypatch: pytest.MonkeyPatch, unanswered: str
) -> None:
    env.approve(FIXTURE)
    helper = env.start_helper(FIXTURE)
    lose_wsl(env)
    vm = env.cloud.attempt_server(FIXTURE) or ""
    env.cloud.servers[vm]["state"] = "stopped"
    device = env.cloud.servers[vm]["storage_devices"]["storage_device"][0]
    boot = env.cloud.storages[device["storage"]]
    swapped = next(env.cloud.ids)
    env.cloud.storages[swapped] = {**boot, "uuid": swapped}
    boot.update(servers={"server": []}, title="detached-original")
    device["storage"] = swapped
    get = env.cloud._get

    def disks_only(user: str, path: str, segments: list[str], query: dict[str, list[str]]) -> upcloud.Reply:
        return env.cloud._answer(503) if path == unanswered else get(user, path, segments, query)

    with monkeypatch.context() as outage:  # the helper's only look at both disks: a later read does not answer
        outage.setattr(env.cloud, "_get", disks_only)
        helper.tick()
    del env.cloud.storages[boot["uuid"]]  # the original goes before any complete look
    env.wait(37)
    assert swapped in env.cloud.storages and vm in env.cloud.servers
    assert not [r for r in env.cloud.requests if r[0] == "DELETE"]
    assert helper.result == cleanup.Result.ATTENTION and cleanup.Flag.OWNERSHIP_UNCERTAIN in helper.flags


def test_a_backup_of_another_disk_made_since_the_baseline_leaves_the_fixture_unproven(env: Env) -> None:
    other = "0f000000-0000-4000-8000-0000000000bb"  # what was backed up is gone: the fixture's first disk, perhaps
    env.cloud.after_create = lambda uuid, disk: env.cloud.storages.update(
        {other: {"uuid": other, "title": "kept", "type": "backup", "origin": HELPER, "servers": {"server": []}}}
    )
    helper = _offline_fixture(env)
    env.wait(35)
    assert env.cloud.attempt_server(FIXTURE) is not None and not [r for r in env.cloud.requests if r[0] == "DELETE"]
    assert helper.result == cleanup.Result.ATTENTION and cleanup.Flag.OWNERSHIP_UNCERTAIN in helper.flags


def test_a_restarted_helper_still_finds_the_backup_of_the_disk_it_deleted(env: Env) -> None:
    env.cloud.leaves = "backup"
    helper = _offline_fixture(env)
    authorization = helper.authorization
    assert authorization is not None
    env.clock.moment = authorization.deadline
    helper.tick()  # the server and its disk deleted; a backup of the disk left
    assert env.cloud.attempt_server(FIXTURE) is None and env.cloud.storages
    restarted = env.start_helper(FIXTURE)
    env.wait(20)
    assert restarted.result == cleanup.Result.ATTENTION and cleanup.Flag.DELETION_UNAPPLIED in restarted.flags


def _second_member(env: Env, *, site: bool) -> None:
    """The helper's cleanup token replaced by another member's, with or without its site file."""
    token = CLEANUP_TOKEN + "-second"
    env.cloud.members[f"Bearer {token}"] = "trials-cleanup-2"
    if site:
        env.helper_site.update(cleanup_account="trials-cleanup-2")
    _private(env.root / "config" / "cleanup", token)


def _first_member_again(env: Env) -> tuple[int, str]:
    """The first member restored everywhere, and what `rehearsal` then says."""
    _private(env.root / "config" / "cleanup", CLEANUP_TOKEN)
    env.helper_site.clear()
    return env.module("rehearsal", "--plan", env.plan_file(GPU))


@pytest.mark.parametrize("site", [True, False], ids=["with-its-site-file", "token-alone"])
def test_a_helper_restarted_as_another_cleanup_member_deletes_nothing_of_the_attempt(env: Env, site: bool) -> None:
    _offline_fixture(env)  # armed, and the fixture bound, by the first member
    _second_member(env, site=site)
    restarted = env.start_helper(FIXTURE)
    env.wait(35)
    assert env.cloud.attempt_server(FIXTURE) is not None
    assert not [r for r in env.cloud.requests if r[0] == "DELETE" or r[1].endswith("/stop")]
    assert restarted.result == cleanup.Result.ATTENTION and cleanup.Flag.OWNERSHIP_UNCERTAIN in restarted.flags
    assert _first_member_again(env) == (1, "error rehearsal-unproven rehearsal\nrehearsal: failed\n")


def test_an_expiry_another_member_performed_is_no_rehearsal_of_the_one_that_armed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = expiry.RemoteGuard.arm

    def replaced(guard: expiry.RemoteGuard, *args: Any) -> controller.ExpiryProof:
        proof = arm(guard, *args)  # the first member said `armed`; then the helper starts over as the second,
        _second_member(env, site=True)  # without the record it kept, before the create is sent
        (env.root / "helper" / upcloud_trial.RECORDS / f"{FIXTURE}.json").unlink()
        env.start_helper(FIXTURE).tick()
        return proof

    monkeypatch.setattr(expiry.RemoteGuard, "arm", replaced)
    env.approve(FIXTURE)
    env.start_helper(FIXTURE)
    lose_wsl(env)
    env.wait(37)
    helper = env.parties[0]
    assert env.cloud.attempt_server(FIXTURE) is None and helper.result == cleanup.Result.CLEAN  # the second member's
    assert _first_member_again(env) == (1, "error rehearsal-unproven rehearsal\nrehearsal: failed\n")
    (env.root / "helper" / upcloud_trial.RECORDS / f"{FIXTURE}.json").unlink()
    env.start_helper(FIXTURE)  # the first member's helper again, with the result the second left it
    env.wait(1)
    assert _first_member_again(env) == (1, "error rehearsal-unproven rehearsal\nrehearsal: failed\n")


def test_the_inventory_counts_what_the_records_name_whatever_it_is_called_now(env: Env) -> None:
    env.rehearse()
    env.cloud.leaves = "storage"
    _gpu_run(env)
    (disk,) = env.cloud.storages.values()  # the GPU attempt's boot disk, left detached
    backup = next(env.cloud.ids)
    env.cloud.storages[backup] = {"uuid": backup, "type": "backup", "origin": disk["uuid"]}
    disk["title"] = "detached-original"
    assert env.module("inventory", "--plan", env.plan_file(GPU)) == (1, "inventory servers 0 disks 1 backups 1\n")
    disk["servers"] = {"server": [HELPER]}  # attached to the helper: still the record's disk, not the helper's own
    env.cloud.servers[HELPER]["storage_devices"] = {"storage_device": [{"storage": disk["uuid"]}]}
    assert env.module("inventory", "--plan", env.plan_file(GPU)) == (1, "inventory servers 0 disks 1 backups 1\n")
    (env.state / upcloud_trial.RECORDS / f"{GPU}.json").write_text("{")  # a record it cannot read: unknown, not empty
    env.cloud.storages.clear()
    assert env.module("inventory", "--plan", env.plan_file(GPU)) == (1, "error api-unavailable inventory\n")
