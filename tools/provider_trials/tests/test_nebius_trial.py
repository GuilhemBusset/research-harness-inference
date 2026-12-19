"""Nebius's trial module through the operator's CLI (`run nebius`, `status`, `reconcile`), the
helper's reconciler and the relay, against a scripted Nebius: no network, no SDK call, no AWS.

`Nebius` answers every call the module makes from a small inventory of its own, records each
call with the service account that made it, and can refuse, time out, land a create late, keep a
deletion running, fail one, or leave a disk, a snapshot or an address behind the VM. `Rig` is the
operator's host, the helper's two roles and one mailbox between them, on one ticking fake clock."""

from __future__ import annotations

import copy
import dataclasses
import importlib
import json
import os
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from provider_trials import channel, cleanup, controller, nebius, nebius_trial, worker
from provider_trials import plan as plans
from provider_trials.__main__ import Host, main
from provider_trials.channel import CLEANUP, CONTROLLER, RELAY, public_text
from provider_trials.controller import Crash, FakeClock
from provider_trials.journal import Journal, OperationStatus, Phase
from provider_trials.nebius_trial import LABEL, CallFailed
from provider_trials.results import Provider

START = datetime(2027, 1, 1, tzinfo=UTC)  # conftest's


class TickingClock(FakeClock):
    """A fake clock whose every sleep also lets the helper act (`others`), as conftest's."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self.others: list[Any] = []

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        for other in list(self.others):
            other()


SCOPE, REGION, TENANT = "project-trials", "eu-north1", "tenant-1"
GPU_PRESET, CPU_PRESET = "1gpu-24vcpu-218gb", "4vcpu-16gb"
ATTEMPT, FIXTURE = "nebius-gpu-0001", "nebius-cpu-0001"
LAUNCH_SA, CLEANUP_SA = "serviceaccount-launch", "serviceaccount-cleanup"
RELAY_IP, WORKER_IP = "10.20.0.10", "10.20.0.7"
TOKEN, MESSAGE, BUNDLE_KEY = "token-sentinel-93af", "provider-message-sentinel-5d1e", "bundle-key-sentinel-77c2"
HELPER = {"instance": "computeinstance-helper", "disk": "computedisk-helper", "allocation": "vpcallocation-helper"}


def rule(
    direction: str,
    access: str,
    cidrs: list[str],
    priority: int,
    *,
    protocol: str = "ANY",
    ports: list[int] | None = None,
) -> dict[str, Any]:
    side = "source" if direction == "INGRESS" else "destination"
    match = {f"{side}_cidrs": cidrs, **({"destination_ports": ports} if ports else {})}
    spec = {"access": access, "protocol": protocol, direction.lower(): match}
    return {"spec": spec, "status": {"direction": direction, "effective_priority": priority, "state": "READY"}}


SAFE_RULES = [
    rule("INGRESS", "ALLOW", [f"{RELAY_IP}/32"], 100, protocol="TCP", ports=[8080]),
    rule("EGRESS", "ALLOW", [f"{RELAY_IP}/32"], 110),
    rule("EGRESS", "ALLOW", ["10.30.0.0/24"], 120, protocol="TCP", ports=[443]),
    rule("INGRESS", "DENY", [], 900),
    rule("EGRESS", "DENY", [], 900),
]
ALLOW_ALL = [rule("INGRESS", "ALLOW", [], 1000), rule("EGRESS", "ALLOW", [], 1000)]  # the network's default group


@dataclasses.dataclass
class Nebius:
    """One trials project at Nebius, scripted."""

    clock: TickingClock
    accounts: dict[str, str]  # credential file -> service account
    items: dict[str, dict[str, dict[str, Any]]] = dataclasses.field(default_factory=dict)
    operations: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    calls: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    fail: dict[str, str] = dataclasses.field(default_factory=dict)  # operation -> status, every time
    permits: dict[str, list[tuple[str, str]]] = dataclasses.field(default_factory=dict)
    rules: dict[str, list[dict[str, Any]]] = dataclasses.field(default_factory=dict)
    subnet_public: bool = False
    gpu_used: int = 0
    create: str = "ok"  # ok, lose (lands `lands_after` later), or a status that refuses it
    lands_after: timedelta = timedelta(minutes=3)
    lands_at: datetime | None = None
    running_after: timedelta = timedelta(minutes=2)
    public_address: bool = False
    at_running: dict[str, Any] = dataclasses.field(
        default_factory=dict
    )  # what the interface's status shows once the VM runs
    image: dict[str, Any] = dataclasses.field(default_factory=lambda: {"spec": {}, "min_gib": 50})
    failed_create: bool = False  # the create's operation ends with an error, the VM still there
    delete_polls: int = 1  # operation reads before a deletion is done
    failing_deletes: set[str] = dataclasses.field(default_factory=set)  # IDs whose deletion fails
    left_behind: list[tuple[str, str]] = dataclasses.field(default_factory=list)  # (kind, id) the VM leaves
    created: int = 0
    _attempt: str = ""
    _pending: dict[str, Any] = dataclasses.field(default_factory=dict)

    def __post_init__(self) -> None:
        for kind in nebius_trial.KINDS:
            self.items.setdefault(kind, {})
        for kind, ident in HELPER.items():
            self.items[kind][ident] = {"metadata": {"id": ident, "parent_id": SCOPE, "labels": {"role": "helper"}}}
        self.permits = {LAUNCH_SA: [(SCOPE, "editor")], CLEANUP_SA: [(SCOPE, "compute.deleter")]}
        self.rules = {
            "vpcsecuritygroup-trial": copy.deepcopy(SAFE_RULES),
            "vpcsecuritygroup-default": copy.deepcopy(ALLOW_ALL),
        }

    def connect(self) -> Any:
        cloud, account = self, [""]

        class Connection:
            def exchange(self, credential: Path, timeout: float) -> int:
                if str(credential) not in cloud.accounts:
                    raise nebius.Failure(nebius.Kind.UNAUTHENTICATED, MESSAGE)
                account[0] = cloud.accounts[str(credential)]
                return 3600

            def call(self, operation: str, request: dict[str, Any], timeout: float) -> dict[str, Any]:
                assert operation in nebius_trial.CALLS, operation  # never a call the module does not list
                return cloud.answer(account[0], operation, request)

            def close(self) -> None:
                pass

        return Connection()

    def labelled(self, attempt: str) -> list[str]:
        return sorted(
            f"{k}:{i}"
            for k, items in self.items.items()
            for i, item in items.items()
            if item["metadata"].get("labels", {}).get(LABEL) == attempt
        )

    def writes(self, operation: str) -> list[str]:
        return [account for account, called in self.calls if called == operation]

    def _instance(self, ident: str) -> dict[str, Any]:
        item = self.items["instance"][ident]
        running = self.clock.now() >= item["created_at"] + self.running_after if "created_at" in item else True
        item.setdefault("status", {})["state"] = "RUNNING" if running else "CREATING"
        if running and "created_at" in item:
            item["status"]["network_interfaces"][0].update(self.at_running)
        return item

    def _land(self, request: dict[str, Any]) -> str:
        self.created += 1
        ident, labels = f"computeinstance-{self.created}", request["metadata"]["labels"]
        nic: dict[str, Any] = {
            "name": "eth0",
            "ip_address": {"address": f"{WORKER_IP}/32"},
            "security_groups": [{"id": "vpcsecuritygroup-trial"}],
        }
        if self.public_address:
            nic["public_ip_address"] = {"address": "203.0.113.9/32"}
        self.items["instance"][ident] = {
            "metadata": {**request["metadata"], "id": ident},
            "spec": request["spec"],
            "status": {"network_interfaces": [nic]},
            "created_at": self.clock.now(),
        }
        self.items["disk"][f"computedisk-boot-{self.created}"] = {
            "metadata": {"id": f"computedisk-boot-{self.created}", "parent_id": SCOPE, "labels": labels},
            "of": ident,
        }
        self.operations[f"op-create-{self.created}"] = {
            "id": f"op-create-{self.created}",
            "resource_id": ident,
            "create": ident,
        }
        return ident

    def _delete(self, kind: str, ident: str) -> None:
        self.items[kind].pop(ident, None)
        if kind == "instance":
            for op in self.operations.values():
                if op.get("create") == ident and "status" not in op:
                    op["status"] = {"code": 10, "message": MESSAGE}  # deleted while it was being made: aborted
            for disk in [d for d, item in self.items["disk"].items() if item.get("of") == ident]:
                del self.items["disk"][disk]  # its managed boot disk goes with it
            for left, left_id in self.left_behind:
                labels = {LABEL: self._attempt}
                self.items[left][left_id] = {"metadata": {"id": left_id, "parent_id": SCOPE, "labels": labels}}
            self.left_behind = []

    def _operation(self, ident: str) -> dict[str, Any]:
        op = self.operations[ident]
        if (
            "create" in op
            and "status" not in op
            and op["create"] in self.items["instance"]
            and self._instance(op["create"])["status"]["state"] == "RUNNING"
        ):
            op["status"] = {"code": 9 if self.failed_create else 0, "message": MESSAGE}
        if "delete" in op and "status" not in op:
            op["polls"] -= 1
            if op["polls"] <= 0:
                kind, target = op["delete"]
                op["status"] = {"code": 9 if target in self.failing_deletes else 0, "message": MESSAGE}
                if target not in self.failing_deletes:
                    self._delete(kind, target)
        return {key: value for key, value in op.items() if key in ("id", "resource_id", "status")}

    def answer(self, account: str, operation: str, request: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((account, operation))
        if operation in self.fail:
            raise CallFailed(self.fail[operation], MESSAGE)
        if request.get("page_size", 0) > 100:
            raise CallFailed("INVALID_ARGUMENT", MESSAGE)  # the service's limit for a page
        if self.lands_at is not None and self.clock.now() >= self.lands_at:
            self.lands_at = None
            self._land(self._pending)
        service, _, method = operation.rpartition(".")
        kind = next((k for k, s in nebius_trial.KINDS.items() if s == service), None)
        extra = {"message": MESSAGE, "token": TOKEN}  # what no report may show
        if operation == "iam.v1.ProfileService.Get":
            return {"service_account_profile": {"info": {"metadata": {"id": account, "parent_id": SCOPE}}}, **extra}
        if operation == "iam.v2.ProjectService.Get":
            return {
                "metadata": {"id": SCOPE, "parent_id": TENANT},
                "spec": {"region": REGION},
                "status": {"project_state": "ACTIVE"},
            }
        if operation == "compute.v1.PlatformService.List":
            gpu = {
                "metadata": {"name": "gpu-rtx6000"},
                "spec": {"gpu_memory_gigabytes": 96, "presets": [{"name": GPU_PRESET, "resources": {"gpu_count": 1}}]},
            }
            cpu = {
                "metadata": {"name": "cpu-d3"},
                "spec": {"presets": [{"name": CPU_PRESET, "resources": {"vcpu_count": 4}}]},
            }
            return {"items": [gpu, cpu]}
        if operation == "vpc.v1.SubnetService.Get":
            pools = {
                "ipv4_private_pools": [{"cidrs": ["10.20.0.0/24"]}],
                **({"ipv4_public_pools": [{"cidrs": ["203.0.113.0/24"]}]} if self.subnet_public else {}),
            }
            return {
                "metadata": {"id": request["id"], "parent_id": SCOPE},
                "spec": {"network_id": "vpcnetwork-1"},
                "status": {"state": "READY", **pools},
            }
        if operation == "vpc.v1.SecurityGroupService.List":
            named = {
                "metadata": {"id": "vpcsecuritygroup-trial"},
                "spec": {"network_id": "vpcnetwork-1"},
                "status": {"default": False},
            }
            default = {
                "metadata": {"id": "vpcsecuritygroup-default"},
                "spec": {"network_id": "vpcnetwork-1"},
                "status": {"default": True},
            }
            return {"items": [named, default]}
        if operation == "vpc.v1.SecurityRuleService.List":
            return {"items": self.rules[request["parent_id"]]}
        if operation == "quotas.v1.QuotaAllowanceService.List":
            gpu = {
                "metadata": {"name": nebius.GPU_QUOTA},
                "spec": {"region": REGION, "limit": "1"},
                "status": {"usage": str(self.gpu_used), "state": "STATE_ACTIVE"},
            }
            return {"items": [gpu]}
        if operation == "iam.v1.GroupMembershipService.ListMemberOf":
            return {"items": [{"metadata": {"id": f"group-{request['subject_id']}"}}]}
        if operation == "iam.v1.AccessPermitService.List":
            permits = self.permits[request["parent_id"].removeprefix("group-")]
            return {"items": [{"spec": {"resource_id": r, "role": role}} for r, role in permits]}
        if operation == "billing.v1alpha1.CalculatorService.Estimate":
            return {"hourly_cost": {"general": {"total": {"cost": "0.9"}}}}
        if method == "ListOperationsByParent":  # every operation of that service, as a get shows each
            listed = []
            for ident, op in list(self.operations.items()):
                verb, (of, target) = ("Create", ("instance", op["create"])) if "create" in op else ("Delete", op["delete"])
                if of == kind:
                    sent = f"type.googleapis.com/nebius.compute.v1.{verb}{of.capitalize()}Request"
                    listed.append({**self._operation(ident), "resource_id": target, "request": {"@type": sent}})
            return {"operations": listed}
        if operation.endswith("OperationService.Get"):
            if request["id"] not in self.operations:
                raise CallFailed("NOT_FOUND", MESSAGE)
            return self._operation(request["id"])
        if operation == "compute.v1.InstanceService.GetByName":
            found = [i for i, item in self.items["instance"].items() if item["metadata"].get("name") == request["name"]]
            if not found:
                raise CallFailed("NOT_FOUND", MESSAGE)
            return self._instance(found[0])
        if operation == "compute.v1.InstanceService.Create":
            self._attempt = request["metadata"]["labels"][LABEL]
            if self.create not in ("ok", "lose"):
                raise CallFailed(self.create, MESSAGE)
            if self.create == "lose":
                self.lands_at, self._pending = self.clock.now() + self.lands_after, request
                raise CallFailed("DEADLINE_EXCEEDED", MESSAGE)
            ident = self._land(request)
            return {"id": f"op-create-{self.created}", "resource_id": ident}
        if kind == "image" and method == "Get" and request["id"].startswith("computeimage-public"):
            status = {"state": "READY", "min_disk_size_bytes": str(self.image["min_gib"] * 2**30)}
            return {"metadata": {"id": request["id"]}, "spec": self.image["spec"], "status": status}
        assert kind is not None, operation
        if method == "List":
            items = [self._instance(i) if kind == "instance" else item for i, item in self.items[kind].items()]
            start = int(request.get("page_token") or 0)
            end = start + request["page_size"]
            return {"items": items[start:end], **({"next_page_token": str(end)} if end < len(items) else {})}
        if request["id"] not in self.items[kind]:
            raise CallFailed("NOT_FOUND", MESSAGE)
        if method == "Get":
            return self._instance(request["id"]) if kind == "instance" else self.items[kind][request["id"]]
        assert method == "Delete"
        ident = f"op-delete-{len(self.operations)}"
        self.operations[ident] = {"id": ident, "delete": (kind, request["id"]), "polls": self.delete_polls}
        return self._operation(ident) if self.delete_polls <= 0 else {"id": ident}


def plan_table(attempt: str, shape: str) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "provider": "nebius",
        "scope": SCOPE,
        "site": REGION,
        "shape": shape,
        "image_digest": "sha256:" + "0" * 64,
        "model_revision": "a" * 40,
        "launch_credential_file": "/srv/trials/nebius-launch.json",
        "cleanup_credential_file": "/srv/trials/nebius-cleanup.json",
        "unit_price_usd_per_hour": 2.0,
        "billing_increment_seconds": 3600,
        "max_duration_minutes": 60,
        "expires_at": START + timedelta(days=1),
        "spend_ceiling_usd": 10.0,
        "cleanup_allowance_usd": 1.0,
        "approved_writes": sorted(nebius_trial.WRITES),
        "charges": {"storage": 0.5, "network": 0.5, "helper": 1.0, "other": 0.0},
    }


def _private(path: Path, text: str) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


@dataclasses.dataclass
class Rig:
    root: Path
    clock: TickingClock
    cloud: Nebius
    host: Host
    keys: dict[str, Ed25519PrivateKey]
    capsys: pytest.CaptureFixture[str]
    site_changes: dict[str, Any] = dataclasses.field(default_factory=dict)
    starts: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    worker_signer: Ed25519PrivateKey = dataclasses.field(default_factory=Ed25519PrivateKey.generate)
    check_passes: bool = True

    def plan(self, attempt: str = ATTEMPT) -> plans.Plan:
        made, found = plans.parse_table(plan_table(attempt, CPU_PRESET if attempt == FIXTURE else GPU_PRESET))
        assert made is not None, found
        return made

    def config(self, role: str, attempt: str, table: str = "", lines: str = "") -> Path:
        folder = self.root / "sites" / f"{role}-{attempt}"
        key = folder / "key.pem"
        if not key.exists():
            pem = self.keys[role].private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            _private(key, pem.decode())
        peers = "\n".join(f'{r} = "{public_text(k.public_key())}"' for r, k in self.keys.items() if r != role)
        text = (
            f'[channel]\nrole = "{role}"\nattempt = "{attempt}"\ngeneration = 1\nstate = "{folder / "state"}"\n'
            f'signing_key = "{key}"\n[channel.peers]\n{peers}\n[mailbox]\ndirectory = "{self.root / "mailbox"}"\n'
        )
        if table:
            plan = self.plan(attempt)
            fields = [
                f"{k} = {v.isoformat() if isinstance(v, datetime) else json.dumps(v)}"
                for k, v in plan_table(attempt, plan.shape).items()
                if k != "charges"
            ]
            charges = [f"{k} = {v}" for k, v in plan.charges.items()]
            copy = _private(folder / "plan.toml", "\n".join(["[trial]", *fields, "[trial.charges]", *charges]) + "\n")
            text += f'[{table}]\nplan = "{copy}"\nplan_digest = "{plan.digest}"\n{lines}\n'
        return _private(folder / "site.toml", text)

    def write_site(self, attempt: str = ATTEMPT, **changes: Any) -> None:
        values: dict[str, Any] = {
            "state": str(self.root / "nebius-state"),
            "channel": str(self.config(CONTROLLER, attempt)),
            "launch_account": LAUNCH_SA,
            "cleanup_account": CLEANUP_SA,
            "subnet": "vpcsubnet-trial",
            "security_group": "vpcsecuritygroup-trial",
            "relay_cidrs": [f"{RELAY_IP}/32"],
            "egress_cidrs": ["10.30.0.0/24"],
            "protected": [f"{k}:{i}" for k, i in HELPER.items()],
            "deletion_roles": ["compute.deleter"],
            "mechanism": "management-host",
            "bundle_sha256": "b" * 64,
            "bundle_url": "https://objects.example.com/bundles/trial",
            "bundle_region": REGION,
            "bundle_netrc": str(
                _private(
                    self.root / "config" / "bundle.netrc",
                    f"machine objects.example.com login id password {BUNDLE_KEY}\n",
                )
            ),
            **self.site_changes,
            **changes,
        }
        approval = {
            "scope": SCOPE,
            "plan_digest": self.plan(attempt).digest,
            "expires_at": "2027-01-02T00:00:00+00:00",
        } | values.pop("approval", {})
        lines = ["[nebius]", *(f"{k} = {json.dumps(v)}" for k, v in values.items())]
        lines += ["[nebius.gpu]", 'platform = "gpu-rtx6000"', 'image = "computeimage-public-cuda"']
        lines += [
            "[nebius.fixture]",
            'platform = "cpu-d3"',
            'image = "computeimage-public-plain"',
            f'attempt = "{FIXTURE}"',
        ]
        lines += [f'channel = "{self.config(CONTROLLER, FIXTURE)}"']
        lines += [
            "[nebius.approval]",
            *(f"{k} = {v if k == 'expires_at' else json.dumps(v)}" for k, v in approval.items()),
        ]
        _private(self.root / "config" / "nebius-trial.toml", "\n".join(lines) + "\n")

    def approve(self, attempt: str = ATTEMPT) -> str:
        plan = self.plan(attempt)
        self.write_site(attempt)
        canonical = json.dumps(plan.canonical(), sort_keys=True)
        return Journal(self.host.state).approve(Provider.NEBIUS, attempt, canonical, plan.digest, self.clock.now()).ref

    def helper(self, attempt: str = ATTEMPT) -> tuple[cleanup.Reconciler, channel.Relay]:
        """The helper's reconciler and relay for `attempt`, ticking on every sleep of the clock."""
        protected = json.dumps([f"{k}:{i}" for k, i in HELPER.items()])
        lines = f'mechanism = "management-host"\nidentity = "owned-only"\n[nebius]\nprotected = {protected}\n'
        lines += 'subnet = "vpcsubnet-trial"\nsecurity_group = "vpcsecuritygroup-trial"'
        reconciler = cleanup.build(self.config(CLEANUP, attempt, "cleanup", lines), self.clock, importlib.import_module)
        relay = channel.build_relay(self.config(RELAY, attempt, "relay"), self.clock, importlib.import_module)
        self.clock.others[:] = [reconciler.tick, relay.tick]
        return reconciler, relay

    def worker(self, method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
        """The VM's worker on the test network, as the relay reaches it."""
        parts = urllib.parse.urlsplit(url)
        assert parts.hostname == WORKER_IP
        if parts.path == "/ready":
            key = public_text(self.worker_signer.public_key())
            vm = [item for item in self.cloud.items["instance"].values() if "created_at" in item][-1]
            document = json.loads(vm["spec"]["cloud_init_user_data"].removeprefix("#cloud-config\n"))
            pem = next(f["content"] for f in document["write_files"] if f["path"] == nebius_trial.BOOTSTRAP_FILE)
            bootstrap = serialization.load_pem_private_key(pem.encode(), None)
            assert isinstance(bootstrap, Ed25519PrivateKey)
            endorsement = worker.endorse(bootstrap, vm["metadata"]["labels"][LABEL], 1, key)
            return 200, json.dumps({"ready": True, "key": key, "endorsement": endorsement}).encode()
        if parts.path == "/check":
            self.starts.append(json.loads(body or b"{}"))
            return 202, b""
        start = self.starts[-1]
        outcome = "passed" if self.check_passes else "failed"
        report = {
            **{k: start[k] for k in ("attempt", "generation", "vm", "challenge")},
            "passed": self.check_passes,
            "step": "passed" if self.check_passes else "contract",
            "tests": dict.fromkeys(worker.TESTS, outcome),
            "timings": {"end": 60},
        }
        return 200, worker.sign_report(report, self.worker_signer)

    def cli(self, *argv: str, ask: Any = None) -> tuple[int, str]:
        self.capsys.readouterr()
        code = main(
            list(argv),
            host=self.host,
            importer=importlib.import_module,
            clock=self.clock,
            ask=ask or (lambda question: None),
        )
        captured = self.capsys.readouterr()
        return code, captured.out + captured.err

    def trial(self, ref: str) -> Any:
        return Journal(self.host.state).get(ref)

    def record(self, attempt: str = ATTEMPT) -> dict[str, Any]:
        return json.loads((self.root / "nebius-state" / f"{attempt}.json").read_text())

    def advance(self, until: datetime) -> None:
        while self.clock.now() < until:
            self.clock.sleep(15)

    def rehearse(self, **changes: Any) -> None:
        """The fixture's rehearsal as its mailbox holds it, signed by each role: `changes` alter it."""
        deadline = changes.get("deadline", START - timedelta(hours=1))
        wsl = channel.load_config(self.config(CONTROLLER, FIXTURE)).open()
        body = {
            "attempt": FIXTURE,
            "generation": 1,
            "plan_digest": self.plan(FIXTURE).digest,
            "scope": changes.get("scope", SCOPE),
        }
        wsl.send(
            "arm",
            {
                **body,
                "nonce": "n" * 32,
                "issued_at": (deadline - timedelta(hours=1)).isoformat(),
                "deadline": deadline.isoformat(),
            },
        )
        if changes.get("cancelled"):
            wsl.send("cancel", {"nonce": "n" * 32})
        site = channel.load_config(self.config(CLEANUP, FIXTURE)).open()
        if changes.get("forged"):
            site.signer = Ed25519PrivateKey.generate()
        nonce = {"nonce": "n" * 32}
        armed = {
            "deadline": deadline.isoformat(),
            "mechanism": "management-host",
            "enumeration": "ok",
            "enumerated_at": deadline.isoformat(),
        }
        site.send("armed", {**nonce, **armed, "account": changes.get("account", CLEANUP_SA)})
        site.send("bind-operation", {**nonce, "status": "succeeded"})
        site.send("bind-vm", {**nonce, "vm": "instance:computeinstance-fixture", "address": WORKER_IP})
        deleter = changes.get("deleter", CLEANUP_SA)
        if deleter is not None:  # the helper's own delete of the VM, under the account that sent it
            sent = {"resource": "instance:computeinstance-fixture", "operation": "op-delete-fixture", "account": deleter}
            site.send("deleting", {**nonce, **sent})
        for result in changes.get("results", ("pending", "clean")):
            retired = (
                {"retired": ["instance:computeinstance-fixture"]}
                if result == "clean" and not changes.get("unretired")
                else {}
            )
            site.send("reconciled", {**nonce, "result": result, "flags": [], **retired})


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Rig:
    for name in ("config", "state", "checkout", "mailbox"):
        (tmp_path / name).mkdir(mode=0o700)
    clock = TickingClock(START)
    accounts = {"/srv/trials/nebius-launch.json": LAUNCH_SA, "/srv/trials/nebius-cleanup.json": CLEANUP_SA}
    cloud = Nebius(clock, accounts)
    host = Host(
        os.getuid(),
        tmp_path / "checkout",
        tmp_path / "state",
        "",
        (),
        lambda: True,
        lambda argv: None,  # ty: ignore[invalid-argument-type] - `run` and the doctor are not used
        lambda path: 2**40,
    )
    made = Rig(
        tmp_path,
        clock,
        cloud,
        host,
        {role: Ed25519PrivateKey.generate() for role in (CONTROLLER, CLEANUP, RELAY)},
        capsys,
    )
    monkeypatch.setattr(nebius_trial, "connect", cloud.connect)
    monkeypatch.setattr(nebius_trial, "clock", clock)
    monkeypatch.setattr(nebius_trial, "pause", lambda seconds: None)
    monkeypatch.setattr(nebius_trial, "site_path", lambda: tmp_path / "config" / "nebius-trial.toml")
    monkeypatch.setattr(nebius_trial, "worker_request", made.worker)
    return made


def private(rig: Rig, out: str) -> None:
    """No secret and nothing Nebius said is on the terminal, in the evidence or in the record."""
    texts = (
        [out, *(p.read_text() for p in (rig.host.state / "runs").glob("*.json"))]
        if (rig.host.state / "runs").exists()
        else [out]
    )
    texts += (
        [p.read_text() for p in (rig.root / "nebius-state").glob("*.json")]
        if (rig.root / "nebius-state").exists()
        else []
    )
    for text in texts:
        assert TOKEN not in text and MESSAGE not in text and BUNDLE_KEY not in text and "srv/trials" not in text


# A clean pass, and what it leaves.


def test_a_rehearsed_gpu_trial_runs_from_the_cli_and_leaves_nothing_but_the_helper(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    reconciler, _ = rig.helper()
    code, out = rig.cli("run", "nebius")
    assert code == 0, out
    assert rig.trial(ref).phase == Phase.DELETED and "summary" in out
    assert rig.cloud.labelled(ATTEMPT) == [] and len(rig.starts) == 1
    assert rig.cloud.writes("compute.v1.InstanceService.Create") == [LAUNCH_SA]
    deletes = {account for account, called in rig.cloud.calls if called.endswith(".Delete")}
    assert deletes == {CLEANUP_SA}  # cleanup needs no launch authority
    record = rig.record()
    assert (
        record["outcome"] == "replied" and record["operation"] == "op-create-1" and record["vm"] == "computeinstance-1"
    )
    assert len(record["request_sha256"]) == 64 and all(HELPER[k] not in json.dumps(record) for k in HELPER)
    rig.advance(rig.clock.now() + timedelta(minutes=2))  # the cancellation reaches the helper
    assert reconciler.result == cleanup.Result.CLEAN and all(i in rig.cloud.items[k] for k, i in HELPER.items())
    private(rig, out)


def test_the_create_request_is_a_regular_private_vm_without_management_credentials(rig: Rig) -> None:
    rig.write_site()
    site = nebius_trial.load_site(nebius_trial.site_path())
    plan = rig.plan()
    data = nebius_trial.user_data(plan, site)
    request = nebius_trial.create_request(plan, site, site.gpu, data)
    spec = request["spec"]
    assert spec["on_demand"] == {} and spec["reservation_policy"] == {"policy": "FORBID"} and "preemptible" not in spec
    assert "service_account_id" not in spec and spec["resources"] == {"platform": "gpu-rtx6000", "preset": GPU_PRESET}
    (nic,) = spec["network_interfaces"]
    assert "public_ip_address" not in nic and nic["security_groups"] == [{"id": "vpcsecuritygroup-trial"}]
    assert request["metadata"]["labels"][LABEL] == ATTEMPT == spec["boot_disk"]["managed_disk"]["labels"][LABEL]
    keys = [p.read_text() for p in (rig.root / "sites").glob("*/key.pem")]
    assert (
        keys and not any(key in data for key in keys) and "nebius-launch" not in data and "nebius-cleanup" not in data
    )
    assert '"users": []' in data and "ssh.service" in data
    config = _private(rig.root / "worker.toml", nebius_trial.worker_config(plan, "b" * 64, bootstrap=True))
    assert worker.load_config(config) == dataclasses.replace(
        worker.config_from_plan(plan, "b" * 64), bootstrap=Path(nebius_trial.BOOTSTRAP_FILE)
    )
    # The real SDK builds the request, and its adapter refuses what the module does not list.
    transport = nebius_trial.SdkTransport()
    assert transport.build("compute.v1.InstanceService.Create", request).spec.resources.preset == GPU_PRESET
    with pytest.raises(nebius_trial.NotAllowed):
        transport.call("compute.v1.InstanceService.Update", {}, 1)
    assert all(nebius_trial.CALLS[op][2] in ("create", "delete") for op in nebius_trial.WRITE_CALLS)


# The rehearsal: the fixture, removed by the independent expiry while WSL is off.


def test_the_fixture_is_removed_while_wsl_is_off_and_its_mailbox_then_admits_the_gpu_trial(rig: Rig) -> None:
    ref = rig.approve(FIXTURE)
    reconciler, relay = rig.helper(FIXTURE)
    crashed: list[bool] = []

    def wsl_off() -> None:  # the host goes away once the VM exists
        if rig.cloud.items["instance"].keys() - {HELPER["instance"]} and not crashed:
            crashed.append(True)
            raise Crash

    rig.clock.others.insert(0, wsl_off)
    with pytest.raises(Crash):
        rig.cli("run", "nebius")
    rig.clock.others[:] = [reconciler.tick, relay.tick]
    assert rig.cloud.labelled(FIXTURE)  # still there: nothing on WSL deletes it now
    rig.advance(START + timedelta(hours=2))
    assert rig.cloud.labelled(FIXTURE) == [] and reconciler.result == cleanup.Result.CLEAN
    told = [e.body for e in reconciler.channel.sent("deleting")]  # each delete it sent, once, under its account
    assert sorted((d["resource"], d["account"]) for d in told) == [
        ("disk:computedisk-boot-1", CLEANUP_SA),
        ("instance:computeinstance-1", CLEANUP_SA),
    ]
    assert channel.main(["retrieve", "--config", str(rig.config(CONTROLLER, FIXTURE))], rig.clock) == 0
    assert "certified check passed step passed cleanup clean" in rig.capsys.readouterr().out
    code, out = rig.cli("reconcile", ref, ask=lambda question: ref)  # WSL is back: settle its journal
    assert not rig.trial(ref).outstanding, out
    gpu = rig.approve()
    rig.helper()
    code, out = rig.cli("run", "nebius")
    assert code == 0 and rig.trial(gpu).phase == Phase.DELETED, out


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({}, "rehearsal-unproven guard"),  # no rehearsal at all
        ({"rehearse": {"cancelled": True}}, "rehearsal-unproven guard"),  # cleaned after a cancellation
        ({"rehearse": {"results": ("clean",)}}, "rehearsal-unproven guard"),  # nothing left to delete at expiry
        ({"rehearse": {"scope": "project-other"}}, "rehearsal-unproven guard"),
        ({"rehearse": {"deadline": START - timedelta(days=8)}}, "rehearsal-unproven guard"),
        ({"rehearse": {"forged": True}}, "rehearsal-unproven guard"),
        ({"rehearse": {"unretired": True}}, "rehearsal-unproven guard"),  # gone at expiry, not by the helper's delete
        ({"rehearse": {"account": LAUNCH_SA}}, "rehearsal-unproven guard"),  # armed under another identity
        ({"rehearse": {"deleter": LAUNCH_SA}}, "rehearsal-unproven guard"),  # deleted under another identity
        ({"rehearse": {"deleter": None}}, "rehearsal-unproven guard"),  # no delete it names at all
        ({"rehearse": {}, "approval": {"expires_at": "2026-12-31T00:00:00+00:00"}}, "scope-unapproved scope"),
        ({"rehearse": {}, "approval": {"plan_digest": "sha256:" + "1" * 64}}, "scope-unapproved scope"),
    ],
)
def test_without_live_gate_evidence_nothing_is_created(rig: Rig, change: dict[str, Any], code: str) -> None:
    if "rehearse" in change:
        rig.rehearse(**change["rehearse"])
    rig.site_changes = {"approval": change.get("approval", {})}
    ref = rig.approve()
    status, out = rig.cli("run", "nebius")
    assert status == 1 and f"error {code}" in out and rig.cloud.created == 0
    assert (
        rig.cloud.writes("compute.v1.InstanceService.Create") == []
        and rig.trial(ref).phase == Phase.CANCELLED_BEFORE_DISPATCH
    )
    private(rig, out)


# What the preflight reads now: authority, the network, the inventory, the supply.


def test_a_cleanup_editor_is_refused_whatever_the_site_file_claims(rig: Rig) -> None:
    rig.rehearse()
    rig.cloud.permits[CLEANUP_SA] = [(SCOPE, "editor")]
    rig.site_changes["constrained_interface"] = True  # the cleaner calls Nebius itself: no claim narrows it
    rig.approve()
    status, out = rig.cli("run", "nebius")
    assert (
        status == 1
        and "error cleanup-identity-broad account" in out
        and rig.cloud.writes("compute.v1.InstanceService.Create") == []
    )


def test_a_helper_whose_own_credential_is_not_the_verified_cleanup_account_arms_nothing(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    reconciler, relay = rig.helper()
    path = rig.plan().cleanup_credential_file

    def helper_tick() -> None:  # on the helper, the same file authenticates as the launch editor
        verified, rig.cloud.accounts[path] = rig.cloud.accounts[path], LAUNCH_SA
        try:
            reconciler.tick()
        finally:
            rig.cloud.accounts[path] = verified

    rig.clock.others[:] = [helper_tick, relay.tick]
    status, out = rig.cli("run", "nebius")
    assert (
        status == 1
        and "error guard-evidence-stale guard" in out
        and rig.cloud.writes("compute.v1.InstanceService.Create") == []
    )
    assert rig.trial(ref).phase == Phase.CANCELLED_BEFORE_DISPATCH


@pytest.mark.parametrize("missing", ["protected", "subnet", "security_group"])
def test_a_helper_without_its_protected_resources_or_network_is_never_built(rig: Rig, missing: str) -> None:
    rig.rehearse()
    rig.approve()
    protected = json.dumps([f"{k}:{i}" for k, i in HELPER.items()])
    entries = {"protected": protected, "subnet": '"vpcsubnet-trial"', "security_group": '"vpcsecuritygroup-trial"'}
    lines = 'mechanism = "management-host"\nidentity = "owned-only"\n[nebius]\n'
    lines += "\n".join(f"{k} = {v}" for k, v in entries.items() if k != missing)
    with pytest.raises(controller.Refused):
        cleanup.build(rig.config(CLEANUP, ATTEMPT, "cleanup", lines), rig.clock, importlib.import_module)


def test_a_rehearsal_signed_by_a_replaced_cleanup_key_proves_nothing(rig: Rig) -> None:
    rig.rehearse()
    channel.load_config(rig.config(CONTROLLER, FIXTURE)).open().receive(CLEANUP)  # accepted and cached
    rig.keys[CLEANUP] = Ed25519PrivateKey.generate()
    rig.approve()  # both controller channel files now name the new key
    status, out = rig.cli("run", "nebius")
    assert status == 1 and "error rehearsal-unproven guard" in out and rig.cloud.created == 0


@pytest.mark.parametrize("how", ["listing-failed", "delete-refused"])
def test_a_fixture_gone_at_expiry_without_the_helpers_delete_proves_no_rehearsal(rig: Rig, how: str) -> None:
    ref = rig.approve(FIXTURE)
    reconciler, relay = rig.helper(FIXTURE)

    def wsl_off() -> None:
        if rig.cloud.created:
            raise Crash

    rig.clock.others.insert(0, wsl_off)
    with pytest.raises(Crash):
        rig.cli("run", "nebius")
    rig.clock.others[:] = [reconciler.tick, relay.tick]
    rig.advance(START + timedelta(minutes=5))
    assert reconciler.authorization is not None
    if how == "listing-failed":
        rig.cloud._delete("instance", "computeinstance-1")  # removed by someone else, before the deadline
        rig.cloud.fail["compute.v1.InstanceService.List"] = "UNAVAILABLE"  # and the listing fails at expiry
        rig.advance(reconciler.authorization.deadline + timedelta(seconds=1))
    else:
        rig.cloud.fail["compute.v1.InstanceService.Delete"] = "PERMISSION_DENIED"  # the helper's delete is refused
        rig.advance(reconciler.authorization.deadline + timedelta(seconds=1))
        assert rig.cloud.writes("compute.v1.InstanceService.Delete")  # it asked, and was refused
        rig.cloud._delete("instance", "computeinstance-1")  # then the owner removed it
    rig.cloud.fail.clear()
    rig.clock.sleep(15)
    assert reconciler.result == cleanup.Result.CLEAN and rig.cloud.labelled(FIXTURE) == []
    rig.cli("reconcile", ref, ask=lambda question: ref)
    rig.approve()
    rig.helper()
    status, out = rig.cli("run", "nebius")
    assert status == 1 and "error rehearsal-unproven guard" in out and rig.cloud.created == 1


def test_a_fixture_deleted_by_a_helper_restarted_under_the_launch_editor_proves_no_rehearsal(rig: Rig) -> None:
    ref = rig.approve(FIXTURE)
    rig.helper(FIXTURE)  # armed under the verified cleanup account

    def wsl_off() -> None:
        if rig.cloud.created:
            raise Crash

    rig.clock.others.insert(0, wsl_off)
    with pytest.raises(Crash):
        rig.cli("run", "nebius")
    path = rig.plan(FIXTURE).cleanup_credential_file
    rig.cloud.accounts[path] = LAUNCH_SA  # the helper restarts with the editor's credential in that file
    restarted, _ = rig.helper(FIXTURE)
    assert restarted.authorization is not None
    rig.advance(restarted.authorization.deadline + timedelta(minutes=2))
    assert restarted.result == cleanup.Result.CLEAN and rig.cloud.labelled(FIXTURE) == []  # removed all the same
    assert rig.cloud.writes("compute.v1.InstanceService.Delete") == [LAUNCH_SA]
    rig.cloud.accounts[path] = CLEANUP_SA
    rig.write_site()  # the site file already names the GPU attempt's channel: the fixture's own is still read
    rig.cli("reconcile", ref, ask=lambda question: ref)
    assert not rig.trial(ref).outstanding
    rig.approve()
    rig.helper()
    status, out = rig.cli("run", "nebius")
    assert status == 1 and "error rehearsal-unproven guard" in out and rig.cloud.created == 1


def test_an_approval_that_expires_while_the_guard_arms_sends_no_create(rig: Rig) -> None:
    rig.rehearse()
    rig.site_changes = {"approval": {"expires_at": (START + timedelta(seconds=1)).isoformat()}}
    ref = rig.approve()
    rig.helper()  # arming takes a few seconds of the clock: the approval lapses meanwhile
    status, out = rig.cli("run", "nebius")
    assert (
        status == 1 and "reason create-rejected" in out and rig.cloud.writes("compute.v1.InstanceService.Create") == []
    )
    assert rig.record()["outcome"] == "unsent" and not rig.trial(ref).outstanding


def test_a_create_suspended_while_its_request_is_written_sends_nothing_once_its_approval_lapsed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.rehearse()
    rig.site_changes = {"approval": {"expires_at": (START + timedelta(minutes=10)).isoformat()}}
    ref = rig.approve()
    rig.helper()
    write = nebius_trial.Records.update

    def suspended(self: nebius_trial.Records, attempt: str, **fields: object) -> None:
        write(self, attempt, **fields)
        if "request_sha256" in fields:  # the host sleeps right after the request is kept
            FakeClock.sleep(rig.clock, 25 * 60)

    monkeypatch.setattr(nebius_trial.Records, "update", suspended)
    status, out = rig.cli("run", "nebius")
    assert status == 1 and rig.cloud.writes("compute.v1.InstanceService.Create") == [], out
    assert rig.record()["outcome"] == "unsent" and not rig.trial(ref).outstanding


def test_a_host_suspended_during_the_last_read_of_the_site_file_sends_nothing_past_the_creates_deadline(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.rehearse()
    ref = rig.approve()  # an approval good for a day: only the preflight's age and the deadline can lapse
    rig.helper()
    read = nebius_trial.load_site

    def suspended(path: Path) -> nebius_trial.Site:
        site = read(path)
        kept = rig.root / "nebius-state" / f"{ATTEMPT}.json"
        if kept.exists() and rig.record().get("outcome") == "sending":
            FakeClock.sleep(rig.clock, 25 * 60)  # the host sleeps inside the read that precedes the send
        return site

    monkeypatch.setattr(nebius_trial, "load_site", suspended)
    status, out = rig.cli("run", "nebius")
    assert status == 1 and rig.cloud.writes("compute.v1.InstanceService.Create") == [], out
    assert rig.record()["outcome"] == "unsent" and not rig.trial(ref).outstanding


def deny_all_missing(cloud: Nebius) -> None:
    cloud.rules["vpcsecuritygroup-trial"] = SAFE_RULES[:3]  # the default group's allow-all decides the rest


@pytest.mark.parametrize(
    ("script", "code"),
    [
        (lambda c: c.permits.update({CLEANUP_SA: [(SCOPE, "editor")]}), "cleanup-identity-broad account"),
        (lambda c: c.permits.update({CLEANUP_SA: [(TENANT, "compute.deleter")]}), "cleanup-identity-broad account"),
        (lambda c: c.permits.update({CLEANUP_SA: []}), "cleanup-identity-broad account"),  # no authority shown at all
        (
            lambda c: c.accounts.update({"/srv/trials/nebius-cleanup.json": "serviceaccount-other"}),
            "wrong-scope account",
        ),
        (lambda c: c.permits.update({LAUNCH_SA: [(TENANT, "editor")]}), "scope-unsafe account"),
        (lambda c: setattr(c, "subnet_public", True), "network-unsafe network"),
        (deny_all_missing, "network-unsafe network"),
        (
            lambda c: [
                r["status"].update(state="DELETING")
                for r in c.rules["vpcsecuritygroup-trial"]
                if r["spec"]["access"] == "DENY"
            ],
            "network-unsafe network",
        ),
        (lambda c: c.image.update(min_gib=500), "option-unsupported storage"),
        (
            lambda c: c.image.update(spec={"unsupported_presets": [{"platform": "gpu-rtx6000", "preset": GPU_PRESET}]}),
            "option-unsupported image",
        ),
        (lambda c: c.image.update(spec={"recommended_platforms": ["gpu-h100-sxm"]}), "option-unsupported image"),
        (
            lambda c: c.rules["vpcsecuritygroup-trial"].insert(
                0, rule("INGRESS", "ALLOW", ["0.0.0.0/0"], 50, protocol="TCP", ports=[22])
            ),
            "network-unsafe network",
        ),
        (
            lambda c: c.rules["vpcsecuritygroup-trial"].insert(0, rule("EGRESS", "ALLOW", ["10.0.0.0/8"], 50)),
            "network-unsafe network",
        ),
        (
            lambda c: c.items["disk"].update(
                {"computedisk-x": {"metadata": {"id": "computedisk-x", "parent_id": SCOPE}}}
            ),
            "scope-unsafe scope",
        ),
        (lambda c: c.items["disk"][HELPER["disk"]]["metadata"].update(labels={LABEL: ATTEMPT}), "scope-unsafe scope"),
        (lambda c: setattr(c, "gpu_used", 1), "quota-exhausted quota"),
        (lambda c: c.fail.update({"compute.v1.PlatformService.List": "PERMISSION_DENIED"}), "access-denied platform"),
        (lambda c: c.fail.update({"vpc.v1.SubnetService.Get": "DEADLINE_EXCEEDED"}), "api-unavailable network"),
    ],
)
def test_an_unproven_identity_a_public_network_or_no_supply_refuses_before_any_create(
    rig: Rig, script: Any, code: str
) -> None:
    rig.rehearse()
    ref = rig.approve()
    script(rig.cloud)
    status, out = rig.cli("run", "nebius")
    assert status == 1 and f"error {code}" in out, out
    assert (
        rig.cloud.writes("compute.v1.InstanceService.Create") == []
        and rig.trial(ref).phase == Phase.CANCELLED_BEFORE_DISPATCH
    )
    private(rig, out)


# The create: refused, lost, late, unsafe.


@pytest.mark.parametrize(
    ("status", "refusal"), [("RESOURCE_EXHAUSTED", "quota-or-stock"), ("PERMISSION_DENIED", "denied")]
)
def test_a_create_refused_for_stock_quota_or_access_is_rejected_and_the_attempt_released(
    rig: Rig, status: str, refusal: str
) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.create = status
    code, out = rig.cli("run", "nebius")
    assert code == 1 and "reason create-rejected" in out and rig.trial(ref).phase == Phase.REJECTED
    assert rig.record()["refusal"] == refusal and len(rig.cloud.writes("compute.v1.InstanceService.Create")) == 1
    private(rig, out)


def test_a_lost_reply_is_never_repeated_and_waits_for_the_owner(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.create, rig.cloud.lands_after = "lose", timedelta(days=30)  # nothing Nebius shows, for now
    code, out = rig.cli("run", "nebius")
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED and "reason cleanup-unresolved" in out
    for command in ("status", "reconcile"):
        rig.cli(command, ref)
    assert len(rig.cloud.writes("compute.v1.InstanceService.Create")) == 1 and rig.trial(ref).outstanding
    private(rig, out)


def test_a_create_that_lands_after_its_reply_was_lost_is_found_by_its_name_and_deleted(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.create = "lose"
    code, out = rig.cli("run", "nebius")
    assert code == 1 and rig.cloud.created == 1, out
    assert rig.trial(ref).phase == Phase.DELETED and rig.cloud.labelled(ATTEMPT) == []
    assert rig.record()["outcome"] == "lost"


def test_a_vm_read_back_with_a_public_address_stops_the_run_and_is_cleaned_up(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.public_address = True
    code, out = rig.cli("run", "nebius")
    assert code == 1 and "reason create-uncertain" in out and rig.starts == []
    assert (
        rig.trial(ref).phase == Phase.DELETED
        and rig.cloud.labelled(ATTEMPT) == []
        and rig.record()["outcome"] == "unsafe"
    )


def stranger(rig: Rig) -> Any:
    """A responder at the VM's address with a key of its own, which no bootstrap key endorsed."""
    key = Ed25519PrivateKey.generate()

    def respond(method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
        if url.endswith("/ready"):
            return 200, json.dumps({"ready": True, "key": public_text(key.public_key())}).encode()
        if method == "POST":
            rig.starts.append(json.loads(body or b"{}"))
            return 202, b""
        start = rig.starts[-1]
        report = {
            **{k: start[k] for k in ("attempt", "generation", "vm", "challenge")},
            "passed": True,
            "step": "passed",
        }
        return 200, worker.sign_report(
            {**report, "tests": dict.fromkeys(worker.TESTS, "passed"), "timings": {"end": 1}}, key
        )

    return respond


@pytest.mark.parametrize("responder", [stranger, lambda rig: lambda *call: (503, b""), None])
def test_without_a_worker_the_bootstrap_key_endorsed_boot_fails_nothing_starts_and_the_vm_is_deleted(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, responder: Any
) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    if responder is None:
        rig.clock.others.pop()  # no relay at all
    else:
        monkeypatch.setattr(nebius_trial, "worker_request", responder(rig))
    code, out = rig.cli("run", "nebius")
    summary = json.loads(out.split("summary ")[-1])
    boot = [s["outcome"] for s in summary["stages"] if s["stage"] == "boot"]
    assert code == 1 and "reason readiness-timeout" in out and boot == ["failed"] and rig.starts == []
    assert rig.trial(ref).phase == Phase.DELETED and rig.cloud.labelled(ATTEMPT) == []


# Cleanup of what outlives the VM, and of what is not the attempt's.


@pytest.mark.parametrize(
    "shown",
    [
        {"public_ip_address": {"address": "203.0.113.9/32"}},
        {"security_groups": [{"id": "vpcsecuritygroup-default"}]},
        {"security_groups": []},  # no group shown in effect: its protection is unproven
    ],
)
def test_a_public_address_or_another_group_in_effect_once_the_vm_runs_binds_nothing_and_the_vm_is_deleted(
    rig: Rig, shown: dict[str, Any]
) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.at_running = shown  # not there at the read back, there once it runs
    code, out = rig.cli("run", "nebius")
    assert code == 1 and "reason readiness-timeout" in out and rig.starts == [] and rig.record()["outcome"] == "unsafe"
    sent = channel.load_config(rig.config(CONTROLLER, ATTEMPT)).open().receive(CLEANUP)
    assert not any(e.kind == "bind-vm" for e in sent) and rig.trial(ref).phase == Phase.DELETED


def test_a_create_whose_operation_failed_is_never_certified_and_what_it_left_is_deleted(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.failed_create = True  # the VM runs, its create operation ends with an error
    code, out = rig.cli("run", "nebius")
    assert code == 1 and rig.starts == [] and rig.record()["outcome"] == "failed", out
    assert rig.trial(ref).phase == Phase.DELETED and rig.cloud.labelled(ATTEMPT) == []


def test_a_vm_only_ever_seen_creating_and_then_gone_leaves_its_create_pending(rig: Rig) -> None:
    rig.write_site()
    site = nebius_trial.load_site(nebius_trial.site_path())
    vm = rig.cloud._land(nebius_trial.create_request(rig.plan(), site, site.gpu, ""))
    rig.cloud.operations.clear()  # no operation Nebius still lists for it
    cleaner = nebius_trial.hooks(rig.plan()).cleaner
    assert cleaner.operation(ATTEMPT).status == OperationStatus.PENDING
    del rig.cloud.items["instance"][vm]  # no longer found by its name
    assert cleaner.operation(ATTEMPT).status == OperationStatus.PENDING


def unfinished_deletes(cloud: Nebius) -> Any:
    """From now on the resources disappear and their delete operations never end; the call that ends them all."""
    answer = cloud._operation

    def unfinished(ident: str) -> dict[str, Any]:
        op = answer(ident)
        if "delete" in cloud.operations[ident]:
            op.pop("status", None)
        return op

    cloud._operation = unfinished
    return lambda: setattr(cloud, "_operation", answer)


def test_deletes_nebius_has_not_finished_keep_the_attempt_outstanding_across_reconciliations(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    end = unfinished_deletes(rig.cloud)
    rig.cli("run", "nebius")
    assert rig.trial(ref).phase == Phase.UNRESOLVED and rig.cloud.labelled(ATTEMPT) == []
    assert rig.record()["pending_deletes"]
    rig.cli("reconcile", ref)
    assert rig.trial(ref).outstanding
    end()
    code, _ = rig.cli("reconcile", ref)
    assert code == 0 and rig.trial(ref).phase == Phase.DELETED and not rig.record()["pending_deletes"]


def test_a_restarted_helper_still_waits_for_the_deletes_it_sent(rig: Rig) -> None:
    rig.approve(FIXTURE)
    reconciler, relay = rig.helper(FIXTURE)

    def wsl_off() -> None:
        if rig.cloud.created:
            raise Crash

    rig.clock.others.insert(0, wsl_off)
    with pytest.raises(Crash):
        rig.cli("run", "nebius")
    rig.clock.others[:] = [reconciler.tick, relay.tick]
    end = unfinished_deletes(rig.cloud)
    assert reconciler.authorization is not None
    rig.advance(reconciler.authorization.deadline + timedelta(seconds=1))
    assert rig.cloud.labelled(FIXTURE) == [] and reconciler.result != cleanup.Result.CLEAN
    restarted, _ = rig.helper(FIXTURE)  # the same configuration and state
    rig.clock.sleep(15)
    assert restarted.result != cleanup.Result.CLEAN
    end()
    rig.clock.sleep(15)
    assert restarted.result == cleanup.Result.CLEAN


def test_the_operator_keeps_an_attempt_while_a_delete_the_helper_sent_is_still_running(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    helper, _ = rig.helper()
    rig.cloud.fail["compute.v1.InstanceService.Delete"] = "PERMISSION_DENIED"  # WSL's own delete is refused
    rig.cli("run", "nebius")
    rig.cloud.fail.clear()
    end = unfinished_deletes(rig.cloud)
    assert helper.authorization is not None
    rig.advance(helper.authorization.deadline + timedelta(minutes=1))  # the helper deletes at expiry
    assert rig.cloud.labelled(ATTEMPT) == [] and helper.result != cleanup.Result.CLEAN
    rig.clock.others.clear()  # the helper stops: what it published is enough to follow its delete
    for word in (None, ref):  # nor does the operator's word release it
        _, out = rig.cli("reconcile", ref, ask=lambda question, word=word: word)
        assert rig.trial(ref).outstanding and rig.trial(ref).phase == Phase.UNRESOLVED, out
    end()
    code, out = rig.cli("reconcile", ref)  # its operations are done: it has not said that these were all it sent
    assert code == 1 and rig.trial(ref).outstanding and rig.record()["followed"], out
    helper.tick()  # the helper sees them done too, and says so
    assert helper.result == cleanup.Result.CLEAN
    code, out = rig.cli("reconcile", ref)
    assert code == 0 and rig.trial(ref).phase == Phase.DELETED, out
    private(rig, out)


@pytest.mark.parametrize("established_by", ["the helper, once its mailbox answers", "the owner, in the console"])
def test_a_helper_that_deletes_at_expiry_and_cannot_publish_it_leaves_no_proof_that_its_deletes_ended(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, established_by: str
) -> None:
    rig.rehearse()
    ref = rig.approve()
    helper, _ = rig.helper()
    rig.cloud.fail["compute.v1.InstanceService.Delete"] = "PERMISSION_DENIED"  # WSL's own delete is refused
    rig.cli("run", "nebius")
    rig.cloud.fail.clear()
    end = unfinished_deletes(rig.cloud)
    put, offline = helper.channel.mailbox.put, [True]

    def helper_put(name: str, data: bytes) -> None:
        if offline:
            raise channel.MailboxError
        put(name, data)

    monkeypatch.setattr(helper.channel.mailbox, "put", helper_put)  # the helper reaches Nebius, not the mailbox
    assert helper.authorization is not None
    rig.advance(helper.authorization.deadline + timedelta(minutes=5))  # it deletes at expiry all the same
    assert rig.cloud.labelled(ATTEMPT) == [] and helper.channel.undelivered()
    rig.clock.others.clear()
    for word in (None, ref):  # WSL reads the mailbox whole, and Nebius still lists the deletes as running
        code, out = rig.cli("reconcile", ref, ask=lambda question, word=word: word)
        assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED, out
    end()
    code, out = rig.cli("reconcile", ref)  # nothing left to see at Nebius: still no word that the helper is done
    assert code == 1 and rig.trial(ref).outstanding, out
    if established_by == "the owner, in the console":
        code, out = rig.cli("reconcile", ref, ask=lambda question: ref)
        assert code == 0 and rig.trial(ref).phase == Phase.RESOLVED, out
        return
    offline.clear()
    helper.tick()
    assert helper.result == cleanup.Result.CLEAN and not helper.channel.undelivered()
    code, out = rig.cli("reconcile", ref)
    assert code == 0 and rig.trial(ref).phase == Phase.DELETED, out


def test_an_inventory_longer_than_one_page_is_read_whole_within_the_services_page_limit(rig: Rig) -> None:
    rig.write_site()
    for n in range(150):
        ident = f"computedisk-left-{n}"
        rig.cloud.items["disk"][ident] = {"metadata": {"id": ident, "parent_id": SCOPE, "labels": {LABEL: ATTEMPT}}}
    cleaner = nebius_trial.hooks(rig.plan()).cleaner
    assert len(cleaner.list_owned(ATTEMPT)) == 150  # a page above 100 is refused by the scripted service


@pytest.mark.parametrize("unreadable", ["no site file", "no protected list"])
def test_without_the_helpers_list_nothing_is_deleted_not_even_a_labelled_helper_disk(rig: Rig, unreadable: str) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.fail["compute.v1.InstanceService.Delete"] = "PERMISSION_DENIED"
    rig.cli("run", "nebius")
    rig.cloud.fail.clear()
    rig.cloud.items["disk"][HELPER["disk"]]["metadata"]["labels"] = {LABEL: ATTEMPT}
    path = nebius_trial.site_path()
    if unreadable == "no site file":
        path.unlink()
    else:  # the rest of the file is valid: a missing list is no empty one
        path.write_text(
            "".join(line for line in path.read_text().splitlines(True) if not line.startswith("protected ="))
        )
    rig.cloud.calls.clear()
    _, out = rig.cli("reconcile", ref)
    assert HELPER["disk"] in rig.cloud.items["disk"] and rig.trial(ref).phase == Phase.UNRESOLVED, out
    assert not any(called.endswith(".Delete") for _, called in rig.cloud.calls)


def test_residual_disks_snapshots_and_addresses_keep_the_attempt_outstanding_until_removed(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    reconciler, _ = rig.helper()
    rig.cloud.left_behind = [
        ("disk", "computedisk-volume"),
        ("snapshot", "computesnapshot-1"),
        ("allocation", "vpcallocation-1"),
    ]
    rig.cloud.delete_polls, rig.cloud.failing_deletes = 3, {"computesnapshot-1"}
    code, out = rig.cli("run", "nebius")
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED, out
    assert rig.cloud.labelled(ATTEMPT) == ["snapshot:computesnapshot-1"]  # the VM, its volume and its address are gone
    rig.advance(START + timedelta(hours=2))  # the helper, at its deadline, cannot remove it either
    assert reconciler.result == cleanup.Result.ATTENTION and cleanup.Flag.DELETION_UNAPPLIED in reconciler.flags
    assert reconciler.charges is not None and reconciler.charges.residual(ATTEMPT) is True
    rig.cloud.failing_deletes = set()
    code, out = rig.cli("reconcile", ref)
    assert code == 0 and rig.trial(ref).phase == Phase.DELETED and rig.cloud.labelled(ATTEMPT) == []
    assert all(i in rig.cloud.items[k] for k, i in HELPER.items())  # the helper's own resources are never touched
    assert not any(HELPER["disk"] in str(op.get("delete")) for op in rig.cloud.operations.values())


def lose_delete_reply(cloud: Nebius, kind: str, target: str) -> Any:
    """Nebius takes the delete of `target` and removes it, its operation never ends, and the reply
    is lost. The call that ends that operation."""
    answer = cloud.answer

    def respond(account: str, operation: str, request: dict[str, Any]) -> dict[str, Any]:
        result = answer(account, operation, request)
        if operation == nebius_trial.KINDS[kind] + ".Delete" and request["id"] == target:
            cloud.operations[result["id"]]["polls"] = 10**6
            cloud._delete(kind, target)
            raise CallFailed("DEADLINE_EXCEEDED", MESSAGE)
        return result

    cloud.answer = respond
    return lambda: [op.update(polls=0) for op in cloud.operations.values() if op.get("delete") == (kind, target)]


@pytest.mark.parametrize(("kind", "target"), [("snapshot", "computesnapshot-1"), ("allocation", "vpcallocation-1")])
def test_a_lost_reply_to_a_snapshot_or_address_delete_is_released_only_by_the_owner(
    rig: Rig, kind: str, target: str
) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.left_behind = [(kind, target)]
    lose_delete_reply(rig.cloud, kind, target)
    code, out = rig.cli("run", "nebius")
    # Nothing of the attempt is listed, and no operation of these kinds can be: that is no completion.
    assert rig.cloud.labelled(ATTEMPT) == [] and list(rig.record()["delete_intents"]) == [f"{kind}:{target}"]
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED and "cleanup passed" not in out, out
    code, out = rig.cli("reconcile", ref)
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED, out
    code, out = rig.cli("reconcile", ref, ask=lambda question: ref)  # the owner read its operations in the console
    assert code == 0 and rig.trial(ref).phase == Phase.RESOLVED, out
    private(rig, out)


@pytest.mark.parametrize(("kind", "target"), [("snapshot", "computesnapshot-1"), ("allocation", "vpcallocation-1")])
def test_a_helper_whose_snapshot_or_address_delete_lost_its_reply_never_ends_clean(
    rig: Rig, kind: str, target: str
) -> None:
    rig.approve(FIXTURE)
    reconciler, relay = rig.helper(FIXTURE)
    rig.cloud.left_behind = [(kind, target)]
    end = lose_delete_reply(rig.cloud, kind, target)

    def wsl_off() -> None:
        if rig.cloud.created:
            raise Crash

    rig.clock.others.insert(0, wsl_off)
    with pytest.raises(Crash):
        rig.cli("run", "nebius")
    rig.clock.others[:] = [reconciler.tick, relay.tick]
    rig.advance(START + timedelta(hours=2))
    assert rig.cloud.labelled(FIXTURE) == [] and reconciler.result == cleanup.Result.ATTENTION
    end()  # even ended, that operation is nowhere the helper can read
    restarted, _ = rig.helper(FIXTURE)
    rig.advance(rig.clock.now() + timedelta(minutes=5))
    assert restarted.result == cleanup.Result.ATTENTION
    assert not any(e.body.get("result") == "clean" for e in restarted.channel.sent("reconciled"))


def test_a_lost_reply_to_a_disk_delete_is_settled_by_the_projects_operation_list(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.left_behind = [("disk", "computedisk-volume")]
    end = lose_delete_reply(rig.cloud, "disk", "computedisk-volume")
    code, out = rig.cli("run", "nebius")
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED and rig.record()["delete_intents"], out
    code, out = rig.cli("reconcile", ref, ask=lambda question: ref)  # still running at Nebius: no word releases it
    assert code == 1 and rig.trial(ref).outstanding, out
    end()
    code, out = rig.cli("reconcile", ref)
    assert code == 0 and rig.trial(ref).phase == Phase.DELETED and not rig.record()["delete_intents"], out


def test_a_resource_no_longer_labelled_as_the_attempts_is_never_deleted(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()

    def relabel() -> None:
        for item in rig.cloud.items["instance"].values():
            if item["metadata"].get("labels", {}).get(LABEL) == ATTEMPT and rig.starts:
                item["metadata"]["labels"] = {LABEL: "another-attempt"}

    rig.clock.others.append(relabel)
    code, out = rig.cli("run", "nebius")
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED and "reason cleanup-blocked" in out
    assert rig.cloud.writes("compute.v1.InstanceService.Delete") == []
    assert len(rig.cloud.items["instance"]) == 2  # the helper's, and the one that is no longer proven the attempt's
    private(rig, out)


def test_after_cleanup_access_ends_the_operator_reconciles_later_with_the_cleanup_credential_alone(rig: Rig) -> None:
    rig.rehearse()
    ref = rig.approve()
    rig.helper()
    rig.cloud.fail["compute.v1.InstanceService.Delete"] = "PERMISSION_DENIED"
    code, _ = rig.cli("run", "nebius")
    assert code == 1 and rig.trial(ref).phase == Phase.UNRESOLVED
    del rig.cloud.fail["compute.v1.InstanceService.Delete"]
    rig.cloud.fail["iam.v1.ProfileService.Get"] = "UNAUTHENTICATED"  # launch authority gone: nothing asks for it
    rig.cloud.calls.clear()
    code, out = rig.cli("reconcile", ref)
    assert code == 0 and rig.trial(ref).phase == Phase.DELETED, out
    assert {account for account, _ in rig.cloud.calls} == {CLEANUP_SA}


def test_a_helper_resource_is_never_deleted_even_labelled_as_the_attempts(rig: Rig) -> None:
    rig.write_site()
    rig.cloud.items["disk"][HELPER["disk"]]["metadata"]["labels"] = {LABEL: ATTEMPT}
    cleaner = nebius_trial.hooks(rig.plan()).cleaner
    (found,) = cleaner.list_owned(ATTEMPT)
    with pytest.raises(controller.NotOwned):
        cleaner.delete(found)
    assert rig.cloud.writes("compute.v1.DiskService.Delete") == [] and HELPER["disk"] in rig.cloud.items["disk"]
