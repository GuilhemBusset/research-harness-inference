"""The worker's synthetic check passes only on the verified engine, on the one whole card, and its
report counts only when the bound VM signed it for this attempt and challenge. No GPU, container
runtime or network: a fake host answers for the VM."""

from __future__ import annotations

import dataclasses
import email.message
import hashlib
import http.server
import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import urllib.response
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from provider_trials import worker
from provider_trials.controller import CheckResult, Resource
from provider_trials.worker import GPU_NAME, Step

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NOW = datetime(2027, 1, 1, tzinfo=UTC)
REVISION = "c3a462cc3d38cf351f3b26cbd763469eeb74ef81"  # the coursework pool's, in config.example.toml
CANARY = "canary-prompt-text-and-secret"
ALL_PASSED = b"".join(f"{test} passed\n".encode() for test in worker.TESTS)
UUID = "GPU-11111111-2222-3333-4444-555555555555"
GPU_ROW = f"{GPU_NAME}, {UUID}, 97887, 580.95.05, Disabled"
# Some of the fields `nvidia-smi --help-query-gpu` lists: it refuses any other, `virtualization_mode` among them.
QUERY_FIELDS = frozenset({"name", "uuid", "memory.total", "driver_version", "mig.mode.current", "pci.bus_id"})
SMI_Q = """==============NVSMI LOG==============

Driver Version                            : 580.95.05
CUDA Version                              : {cuda}

Attached GPUs                             : 1
GPU 00000000:01:00.0
    Product Name                          : NVIDIA RTX PRO 6000 Blackwell Server Edition
    GPU Virtualization Mode
        Virtualization Mode               : {virtualization}
        Host VGPU Mode                    : N/A
        vGPU Heterogeneous Mode           : N/A
"""


_SOCKET = socket.socket  # before the package's conftest refuses every socket, test by test


class _LoopbackOnly(_SOCKET):
    """A socket that binds and connects on loopback alone: no test reaches the network."""

    def bind(self, address: Any) -> None:
        assert worker.is_loopback(address[0])
        super().bind(address)

    def connect(self, address: Any) -> None:
        assert worker.is_loopback(address[0])
        super().connect(address)


@pytest.fixture
def loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "socket", _LoopbackOnly)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def oci_archive(path: Path, *, cuda: str = "12.9.1", corrupt: bool = False, loader: bool = True) -> tuple[str, str]:
    """A small OCI image archive, as `skopeo copy` writes it, with the loader's manifest that
    `bundle image` adds: its manifest's digest and its config's."""
    layer = b"a layer"
    config = json.dumps({"config": {"Env": ["PATH=/usr/bin", f"CUDA_VERSION={cuda}"]}}).encode()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "config": {"digest": _digest(config), "size": len(config)},
            "layers": [{"digest": _digest(layer), "size": len(layer)}],
        }
    ).encode()
    index = json.dumps({"schemaVersion": 2, "manifests": [{"digest": _digest(manifest), "size": len(manifest)}]})
    blobs = {_digest(blob): blob for blob in (layer, config, manifest)}
    if corrupt:
        blobs[_digest(layer)] = b"A LAYER"  # the same size, other bytes
    with tarfile.open(path, "w") as archive:
        members = {"index.json": index.encode(), "oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}
        members |= {f"blobs/sha256/{name.removeprefix('sha256:')}": blob for name, blob in blobs.items()}
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    if loader:
        worker.add_loader_manifest(path)
    return _digest(manifest), _digest(config)


def _add(archive: tarfile.TarFile, name: str, data: bytes = b"", *, mode: int = 0o644, link: str = "") -> None:
    info = tarfile.TarInfo(name)
    info.mode = mode
    if link:
        info.type, info.linkname = tarfile.SYMTYPE, link
    else:
        info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


def runtime_archive(site: Site, *, without: str = "", change: str = "") -> None:
    """The runtime archive of step 3: the repository's files, and a uv environment whose
    interpreter is a link, through a version folder's link, to a managed Python."""
    manifest = worker.select_manifest(site.repo, REVISION)
    python = "runtime/python/cpython-3.13.14-linux-x86_64-gnu/bin/python3.13"
    with tarfile.open(site.root / worker.RUNTIME_ARCHIVE, "w") as archive:
        for name in worker.runtime_files(site.repo, manifest):
            data = (site.repo / name).read_bytes()
            if f"repo/{name}" != without:
                _add(archive, f"repo/{name}", data + (b"# changed\n" if f"repo/{name}" == change else b""))
        entries = {
            "runtime/venv/pyvenv.cfg": b"home = /opt/rhi-trial/bundle/runtime/python/cpython-3.13/bin\n",
            python: b"\x7fELF",
            **{f"runtime/venv/lib/python3.13/site-packages/{p}/__init__.py": b"" for p in worker.RUNTIME_PACKAGES},
        }
        for name, data in entries.items():
            if name != without:
                _add(archive, name, data, mode=0o755 if name == python else 0o644)
        if without != worker.RUNTIME_PYTHON:
            _add(
                archive, worker.RUNTIME_PYTHON, link="/opt/rhi-trial/bundle/runtime/python/cpython-3.13/bin/python3.13"
            )
        _add(archive, "runtime/python/cpython-3.13", link="cpython-3.13.14-linux-x86_64-gnu")


@dataclasses.dataclass
class Site:
    """A bundle as the VM holds it, the repository it runs from, and its configuration."""

    root: Path
    repo: Path
    config: worker.WorkerConfig
    config_digest: str

    def reindex(self) -> None:
        self.config = dataclasses.replace(self.config, bundle_sha256=worker.write_index(self.root))

    def start(self, **changes: Any) -> worker.Start:
        fields: dict[str, Any] = {"attempt": "attempt-0001", "generation": 1, "vm": "vm-1", "challenge": "c" * 43}
        fields["deadline"] = NOW + timedelta(minutes=30)
        fields.update(changes)
        return worker.Start(**fields)


@pytest.fixture
def site(tmp_path: Path) -> Site:
    repo, root = tmp_path / "repo", tmp_path / "bundle"
    (repo / "models" / "manifests").mkdir(parents=True)
    shipped = worker.runtime_files(worker.REPO, worker.select_manifest(worker.REPO, REVISION))
    for name in (name for name in shipped if not name.startswith("models/")):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(worker.REPO / name, repo / name)
    (root / "model").mkdir(parents=True)
    files = {"config.json": b'{"model_type": "qwen3"}', "model.safetensors": b"weights" * 100}
    for name, data in files.items():
        (root / "model" / name).write_bytes(data)
    entries = [{"path": n, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in files.items()]
    manifest = {"repository": "Qwen/Qwen3.8-27B-FP8", "revision": REVISION, "files": entries}
    (repo / "models" / "manifests" / "coursework.json").write_text(json.dumps(manifest))
    image_digest, config_digest = oci_archive(root / worker.IMAGE_ARCHIVE)
    config = worker.WorkerConfig("attempt-0001", 1, image_digest, REVISION, NOW + timedelta(hours=2), "0" * 64, root)
    found = Site(root, repo, config, config_digest)
    runtime_archive(found)
    found.reindex()
    return found


class FakeHost:
    """The VM: its GPU, its container runtime, the engine's loopback port and the contract's child."""

    def __init__(self, site: Site) -> None:
        self.site, self.clock = site, 0.0
        self.gpus, self.cuda, self.virtualization, self.probe = [GPU_ROW], "13.0", "Pass-Through", UUID
        self.image_id = site.config_digest
        self.health = 200
        self.before: dict[str, Any] = {}  # the running container, as inspected before the contract
        self.after: dict[str, Any] = {}  # and after it
        self.listen: tuple[str, ...] = ("127.0.0.1",)
        self.listen_after: tuple[str, ...] | None = None
        self.outcomes, self.contract_status = ALL_PASSED + f"{CANARY}\n".encode(), 0
        self.tokens = [10.0, 60.0]
        self.during_contract: Callable[[], None] = lambda: None
        self.fail: str | None = None  # a docker subcommand that raises
        self.down: str | None = None  # a docker subcommand that exits 1
        self.calls: list[list[str]] = []
        self.secret_env: dict[str, str] = {}
        self.contract_env: dict[str, str] | None = None
        self.engine: list[str] | None = None
        self.contracted = self.removed = self.stopped = 0
        self.containers: set[str] = set()  # the containers Docker holds, by name

    def now(self) -> datetime:
        return NOW + timedelta(seconds=self.clock)

    def monotonic(self) -> float:
        return self.clock

    def sleep(self, seconds: float) -> None:
        self.clock += seconds

    def _state(self) -> dict[str, Any]:
        assert self.engine is not None
        image = self.engine.index("--entrypoint") + 2
        state = {
            "running": True,
            "image": self.engine[image],
            "args": self.engine[image + 1 :],
            "mounts": [{"Source": str(self.site.root / "model"), "Destination": "/var/lib/rhi-model", "RW": False}],
            "ports": {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]},
            "network": "bridge",
        }
        return state | (self.after if self.contracted else self.before)

    def run(self, argv: Sequence[str], timeout: float, secret_env: Mapping[str, str] | None = None) -> tuple[int, str]:
        argv = list(argv)
        self.calls.append(argv)
        assert timeout > 0
        if self.fail is not None and argv[:2] == ["docker", self.fail]:
            raise RuntimeError(CANARY)
        if self.down is not None and argv[:2] == ["docker", self.down]:
            return 1, CANARY
        match argv:
            case ["nvidia-smi", "-q"]:
                return 0, SMI_Q.format(cuda=self.cuda, virtualization=self.virtualization)
            case ["nvidia-smi", query, "--format=csv,noheader,nounits"] if query.startswith("--query-gpu="):
                if not set(query.removeprefix("--query-gpu=").split(",")) <= QUERY_FIELDS:
                    return 2, CANARY  # "Field ... is not a valid field to query."
                return 0, "\n".join(self.gpus)
            case ["docker", "version", *_]:
                return 0, CANARY
            case ["docker", "load", "--input", archive]:
                return self._load(Path(archive)), CANARY
            case ["docker", "image", "inspect", *_]:
                return 0, json.dumps(self.image_id)
            case ["docker", "run", "--rm", *_]:
                return 0, self.probe
            case ["docker", "run", "--detach", "--name", name, *_]:
                self.engine, self.secret_env = argv, dict(secret_env or {})
                self.containers.add(name)
                return 0, "a-container"
            case ["docker", "rm", "--force", *names]:
                self.removed += 1
                gone = self.containers.intersection(names)
                self.containers -= gone
                return (0 if gone == set(names) else 1), ""
            case ["docker", "ps", "--all", "--quiet", "--filter", worker.CONTAINER_FILTER]:
                return 0, "\n".join(f"id-{name}" for name in sorted(self.containers))
            case ["docker", "inspect", "--format", worker.INSPECT, worker.CONTAINER]:
                return 0, json.dumps(self._state())
            case ["docker", "inspect", *_]:
                return 0, json.dumps(self._state()["running"])
        raise AssertionError(f"an unexpected command {argv[:3]}")

    def _load(self, archive: Path) -> int:
        """Docker's classic image store, as the VM's daemon is configured: it loads an archive by
        its `manifest.json`, whose configuration's digest becomes the image's ID."""
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            listed = tar.extractfile("manifest.json") if "manifest.json" in names else None
            entries = json.loads(listed.read()) if listed else []
            if len(entries) != 1 or not all(n in names for n in [entries[0]["Config"], *entries[0]["Layers"]]):
                return 1
        return 0

    def contract(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        self.contract_env, self.contracted = dict(env), self.contracted + 1
        self.during_contract()
        return self.contract_status, self.outcomes

    def get(self, url: str, timeout: float) -> tuple[int, bytes]:
        if url.endswith("/health"):
            return self.health, b""
        value = self.tokens.pop(0) if self.tokens else 0.0
        text = f'# TYPE vllm:generation_tokens counter\nvllm:generation_tokens_total{{model_name="x"}} {value}\n'
        return 200, text.encode()

    def listeners(self, port: int) -> tuple[str, ...]:
        return self.listen_after if self.contracted and self.listen_after is not None else self.listen

    def stop_children(self) -> None:
        self.stopped += 1


def check(site: Site, host: FakeHost, **start: Any) -> dict[str, Any]:
    report = worker.run_check(host, site.config, site.start(**start), site.repo)
    text = json.dumps(report)
    bearer = host.secret_env.get("VLLM_API_KEY")
    assert CANARY not in text and (bearer is None or bearer not in text)
    assert host.removed >= 1 and host.stopped >= 1  # the trial's containers and every child, on every exit
    assert host.calls[-2] == ["docker", "rm", "--force", *worker.CONTAINERS] and not host.containers
    return report


def test_the_check_passes_on_the_verified_engine_with_a_fresh_bearer(site: Site) -> None:
    host = FakeHost(site)
    report = check(site, host)
    assert (report["passed"], report["step"]) == (True, "passed")
    assert report["tests"] == dict.fromkeys(worker.TESTS, "passed")
    assert set(report["timings"]) == set(worker.TIMINGS) and all(type(v) is int for v in report["timings"].values())

    # The bearer is the check's own, in the environment of the engine and of the contract only.
    assert host.engine is not None and host.contract_env is not None
    bearer = host.secret_env["VLLM_API_KEY"]
    assert host.secret_env == {"VLLM_API_KEY": bearer, "RHI_POOL_SECRET": bearer} and len(bearer) >= 43
    assert not any(bearer in argument for call in host.calls for argument in call)
    assert host.contract_env["RHI_POOL_SECRET"] == bearer
    assert (host.contract_env["RHI_ENGINE_URL"], host.contract_env["RHI_ENGINE_NAME"]) == (
        "http://127.0.0.1:8000",
        "vllm",
    )
    assert f"type=bind,source={site.root / 'model'},target=/var/lib/rhi-model,readonly" in host.engine
    assert "127.0.0.1:8000:8000" in host.engine and "--trust-remote-code" not in host.engine
    assert worker.run_check(FakeHost(site), site.config, site.start(), site.repo)[
        "passed"
    ]  # another check, another bearer


GPU_CASES = {
    "two-gpus": ({"gpus": [GPU_ROW, GPU_ROW.replace("1111", "9999")]}, Step.DEVICE_MISMATCH),
    "another-card": ({"gpus": [GPU_ROW.replace("Server Edition", "Workstation Edition")]}, Step.DEVICE_MISMATCH),
    "a-slice": ({"gpus": [GPU_ROW.replace("97887", "48000")]}, Step.DEVICE_MISMATCH),
    "mig-on": ({"gpus": [GPU_ROW.replace("Disabled", "Enabled")]}, Step.DEVICE_MISMATCH),
    "vgpu": ({"virtualization": "VGPU"}, Step.DEVICE_MISMATCH),
    "host-vgpu": ({"virtualization": "Host VGPU"}, Step.DEVICE_MISMATCH),
    "no-device": ({"gpus": []}, Step.DEVICE_MISMATCH),
    "old-driver": ({"gpus": [GPU_ROW.replace("580.95.05", "570.124.06")]}, Step.DRIVER_INCOMPATIBLE),
    "old-cuda": ({"cuda": "12.4"}, Step.DRIVER_INCOMPATIBLE),
    "container-blind": ({"probe": "GPU-other"}, Step.CONTAINER_GPU),
    "image-id": ({"image_id": "sha256:" + "e" * 64}, Step.IMAGE_MISMATCH),
    "no-runtime": ({"down": "version"}, Step.CONTAINER_UNAVAILABLE),
    "no-load": ({"down": "load"}, Step.IMAGE_MISMATCH),
}


@pytest.mark.parametrize("case", GPU_CASES)
def test_the_wrong_hardware_or_runtime_fails_before_the_engine_starts(site: Site, case: str) -> None:
    changes, step = GPU_CASES[case]
    host = FakeHost(site)
    for name, value in changes.items():
        setattr(host, name, value)
    report = check(site, host)
    assert (report["passed"], report["step"]) == (False, step.value)
    assert host.engine is None and host.contracted == 0


def _rewrite(path: Path, data: bytes) -> None:
    path.write_bytes(data)


def _image(site: Site, **options: Any) -> None:
    oci_archive(site.root / worker.IMAGE_ARCHIVE, **options)


INPUT_CASES: dict[str, tuple[Callable[[Site], None], bool, Step]] = {
    # (what changes, whether the index is written again after it, the step)
    "no-image": (lambda s: (s.root / worker.IMAGE_ARCHIVE).unlink(), False, Step.INPUTS_MISSING),
    "no-index": (lambda s: (s.root / worker.INDEX).unlink(), False, Step.INPUTS_MISSING),
    "no-manifests": (lambda s: shutil.rmtree(s.repo / "models"), False, Step.INPUTS_MISSING),
    "no-model-file": (lambda s: (s.root / "model" / "config.json").unlink(), False, Step.INPUTS_MISSING),
    "model-code": (lambda s: _rewrite(s.root / "model" / "modeling.py", b"import os"), False, Step.INPUTS_UNEXPECTED),
    "listed-code": (lambda s: _rewrite(s.root / "model" / "modeling.py", b"import os"), True, Step.INPUTS_UNEXPECTED),
    "stray-file": (lambda s: _rewrite(s.root / "extra.bin", b"x"), False, Step.INPUTS_UNEXPECTED),
    "model-hash": (
        lambda s: _rewrite(s.root / "model" / "config.json", b'{"model_type": "qwen9"}'),
        True,
        Step.HASH_MISMATCH,
    ),
    "unindexed-change": (lambda s: _rewrite(s.root / worker.RUNTIME_ARCHIVE, b"changed"), False, Step.HASH_MISMATCH),
    "image-blob": (lambda s: _image(s, corrupt=True), True, Step.IMAGE_MISMATCH),
    "other-image": (lambda s: _image(s, cuda="12.8.0"), True, Step.IMAGE_MISMATCH),
    "unloadable-image": (lambda s: _image(s, loader=False), True, Step.IMAGE_MISMATCH),
    "empty-runtime": (lambda s: tarfile.open(s.root / worker.RUNTIME_ARCHIVE, "w").close(), True, Step.INPUTS_MISSING),
    "no-worker": (lambda s: runtime_archive(s, without="repo/tools/provider_trials/worker.py"), True, Step.INPUTS_MISSING),
    "no-contract": (lambda s: runtime_archive(s, without="repo/tests/contract/test_engine_contract.py"), True, Step.INPUTS_MISSING),
    "no-runtime-manifest": (lambda s: runtime_archive(s, without="repo/models/manifests/coursework.json"), True, Step.INPUTS_MISSING),
    "no-python": (lambda s: runtime_archive(s, without=worker.RUNTIME_PYTHON), True, Step.INPUTS_MISSING),
    "no-mock-cache": (lambda s: runtime_archive(s, without="repo/services/engine/mock/rhi_mock_engine/cache.py"), True, Step.INPUTS_MISSING),
    "no-package-init": (lambda s: runtime_archive(s, without="repo/services/gateway/rhi_gateway/__init__.py"), True, Step.INPUTS_MISSING),
    "no-pytest": (lambda s: runtime_archive(s, without="runtime/venv/lib/python3.13/site-packages/pytest/__init__.py"), True, Step.INPUTS_MISSING),
    "another-worker": (lambda s: runtime_archive(s, change="repo/tools/provider_trials/worker.py"), True, Step.HASH_MISMATCH),
}  # fmt: skip


@pytest.mark.parametrize("case", INPUT_CASES)
def test_missing_or_mismatched_inputs_fail_before_the_device_is_used(site: Site, case: str) -> None:
    change, reindex, step = INPUT_CASES[case]
    change(site)
    if reindex:
        site.reindex()
    host = FakeHost(site)
    report = check(site, host)
    assert (report["passed"], report["step"]) == (False, step.value)
    assert not [call for call in host.calls if call[0] == "nvidia-smi"]


def test_a_plan_of_another_revision_or_index_fails(site: Site) -> None:
    site.config = dataclasses.replace(site.config, model_revision="b" * 40)
    assert check(site, FakeHost(site))["step"] == Step.REVISION_MISMATCH.value
    site.config = dataclasses.replace(site.config, model_revision=REVISION, bundle_sha256="f" * 64)
    assert check(site, FakeHost(site))["step"] == Step.HASH_MISMATCH.value


def _arguments(site: Site, change: Callable[[list[str]], list[str]]) -> list[str]:
    manifest = worker.select_manifest(site.repo, REVISION)
    return ["serve", *change(list(worker.expected_arguments(site.repo, manifest)))]


RUNNING_CASES: dict[str, tuple[str, Callable[[Site], dict[str, Any]], Step]] = {
    # (before or after the contract, what the running container shows, the step)
    "image": ("before", lambda s: {"image": "sha256:" + "e" * 64}, Step.IMAGE_MISMATCH),
    "fingerprint": ("before", lambda s: {"args": _arguments(s, lambda a: [x.replace("262144", "4096") for x in a])}, Step.FINGERPRINT_MISMATCH),
    "unknown-option": ("before", lambda s: {"args": _arguments(s, lambda a: [*a, "--host", "0.0.0.0"])}, Step.FINGERPRINT_MISMATCH),
    "remote-code": ("before", lambda s: {"args": _arguments(s, lambda a: [*a, "--trust-remote-code"])}, Step.FINGERPRINT_MISMATCH),
    "writable": ("before", lambda s: {"mounts": [{"Source": str(s.root / "model"), "Destination": "/var/lib/rhi-model", "RW": True}]}, Step.MODEL_MOUNT),
    "published": ("before", lambda s: {"ports": {"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8000"}]}}, Step.ENGINE_EXPOSED),
    "host-network": ("before", lambda s: {"network": "host"}, Step.ENGINE_EXPOSED),
    "exited": ("before", lambda s: {"running": False}, Step.ENGINE_UNREADY),
    "image-later": ("after", lambda s: {"image": "sha256:" + "e" * 64}, Step.IMAGE_CHANGED),
    "fingerprint-later": ("after", lambda s: {"args": _arguments(s, lambda a: [x.replace("8192", "4096") for x in a])}, Step.FINGERPRINT_CHANGED),
}  # fmt: skip


@pytest.mark.parametrize("case", RUNNING_CASES)
def test_the_running_identity_is_checked_before_and_after_warm_up(site: Site, case: str) -> None:
    when, state, step = RUNNING_CASES[case]
    host = FakeHost(site)
    setattr(host, when, state(site))
    report = check(site, host)
    assert (report["passed"], report["step"]) == (False, step.value)
    assert host.contracted == (1 if when == "after" else 0)


def test_the_model_is_hashed_again_after_warm_up(site: Site) -> None:
    host = FakeHost(site)
    host.during_contract = lambda: _rewrite(site.root / "model" / "config.json", b'{"model_type": "qwen9"}')
    assert check(site, host)["step"] == Step.MODEL_CHANGED.value


# One line of /proc/net/tcp6 and three of /proc/net/tcp, port 8000 (1F40), in state LISTEN (0A).
TCP6 = "  sl local_address rem_address st\n   0: 00000000000000000000000001000000:1F40 00000000000000000000000000000000:0000 0A\n"
TCP = "  sl local_address rem_address st\n   0: 0100007F:1F40 00000000:0000 0A\n   1: 0500000A:1F90 00000000:0000 0A\n"


@pytest.mark.parametrize("when", ["before", "after"])
def test_an_engine_port_reachable_off_loopback_fails(site: Site, when: str) -> None:
    assert worker.listening([TCP, TCP6], 8000) == ("127.0.0.1", "::1")
    wildcard = TCP + "   2: 00000000:1F40 00000000:0000 0A\n"
    exposed = worker.listening([wildcard, TCP6], 8000)
    host = FakeHost(site)
    if when == "before":
        host.listen = exposed
    else:
        host.listen_after = exposed
    assert check(site, host)["step"] == Step.ENGINE_EXPOSED.value


def test_the_deadline_bounds_the_check(site: Site) -> None:
    # An engine that never becomes healthy, on a fake clock: the check times out and cleans up.
    host = FakeHost(site)
    host.health = 503
    report = check(site, host, deadline=NOW + timedelta(minutes=10))
    assert (report["passed"], report["step"]) == (False, Step.TIMEOUT.value) and host.clock >= 600
    # A start at or past its deadline, or past the plan's expiry, runs nothing.
    for deadline in (NOW, NOW + timedelta(days=1)):
        late = FakeHost(site)
        late.clock = timedelta(hours=3).total_seconds() if deadline > NOW else 0
        assert check(site, late, deadline=deadline)["step"] == Step.TIMEOUT.value and late.calls[:-2] == []


def test_a_check_passes_only_once_its_containers_are_gone(site: Site) -> None:
    host = FakeHost(site)
    host.during_contract = lambda: setattr(host, "down", "rm")  # Docker stops removing containers
    report = worker.run_check(host, site.config, site.start(), site.repo)
    assert (report["passed"], report["step"]) == (False, Step.CLEANUP_FAILED.value)
    removals = [call for call in host.calls if call[:2] == ["docker", "rm"]]
    assert host.containers == {worker.CONTAINER} and len(removals) == 1 + worker.CLEANUP_TRIES  # bounded


def test_a_check_that_ends_past_its_deadline_fails_after_its_cleanup(site: Site) -> None:
    host = FakeHost(site)
    run = host.run

    def slow_removal(
        argv: Sequence[str], timeout: float, secret_env: Mapping[str, str] | None = None
    ) -> tuple[int, str]:
        if list(argv[:2]) == ["docker", "rm"] and host.contracted:
            host.sleep(min(5, timeout))
        return run(argv, timeout, secret_env)

    host.run = slow_removal
    report = check(site, host, deadline=NOW + timedelta(seconds=2))
    assert (report["passed"], report["step"]) == (False, Step.TIMEOUT.value) and report["timings"]["end"] == 5


def test_a_probe_past_its_time_is_removed(site: Site) -> None:
    # Docker started the probe, then its client timed out: `--rm` alone would leave it running.
    host = FakeHost(site)
    run = host.run

    def stuck_probe(
        argv: Sequence[str], timeout: float, secret_env: Mapping[str, str] | None = None
    ) -> tuple[int, str]:
        if list(argv[:4]) == ["docker", "run", "--rm", "--name"]:
            host.containers.add(argv[4])
            raise TimeoutError
        return run(argv, timeout, secret_env)

    host.run = stuck_probe
    report = check(site, host)
    assert (report["passed"], report["step"]) == (False, Step.TIMEOUT.value) and host.engine is None


def test_an_exception_fails_the_check_and_says_nothing(site: Site) -> None:
    host = FakeHost(site)
    host.fail = "inspect"
    report = check(site, host)
    assert (report["passed"], report["step"]) == (False, Step.WORKER_ERROR.value) and host.engine is not None


# The contract.


@pytest.mark.parametrize(
    ("url", "name"),
    [
        (None, "vllm"),
        ("", "vllm"),
        ("http://10.0.0.5:8000", "vllm"),
        ("https://127.0.0.1:8000", "vllm"),
        ("http://localhost:8000", "vllm"),
        ("http://127.0.0.1", "vllm"),
        ("http://127.0.0.1:8000/v1", "vllm"),
        ("http://127.0.0.1:8000", None),
        ("http://127.0.0.1:8000", ""),
        ("http://127.0.0.1:8000", "mock"),
        ("http://127.0.0.1:8000", "another-engine"),
    ],
)
def test_a_missing_or_mock_target_is_refused_before_pytest(site: Site, url: str | None, name: str | None) -> None:
    host = FakeHost(site)
    with pytest.raises(worker.Failed) as refused:
        worker.run_contract(host, worker.Budget(host, 60), url, name, "a-bearer", site.repo)
    assert refused.value.step is Step.TARGET_REFUSED and str(refused.value) == "target-refused"
    assert host.contracted == 0


OUTCOME_CASES = {
    "skipped": ALL_PASSED.replace(b"test_metrics passed", b"test_metrics skipped"),
    "error": ALL_PASSED.replace(b"test_health passed", b"test_health error"),
    "failed": ALL_PASSED.replace(b"test_inference passed", b"test_inference failed"),
    "missing": ALL_PASSED.replace(b"test_bearer_secret passed\n", b""),
    "duplicated": ALL_PASSED + b"test_metrics failed\n",
    "malformed": ALL_PASSED.replace(b"test_metrics passed", b"test_metrics passed " + CANARY.encode()),
    "untrusted": ALL_PASSED.replace(b"test_metrics passed", "test_metrics pa\u00dfed".encode()),
    "nothing": b"",
}


COUNTERS = {"engine-unused": [10.0, 10.0], "not-a-number": [10.0, float("nan")], "infinite": [10.0, float("inf")],
            "negative": [-50.0, 10.0], "nan-before": [float("nan"), 60.0]}  # fmt: skip


@pytest.mark.parametrize("case", [*OUTCOME_CASES, "pytest-failed", *COUNTERS])
def test_only_four_passed_tests_on_the_live_engine_pass(site: Site, case: str) -> None:
    host = FakeHost(site)
    host.outcomes = OUTCOME_CASES.get(case, ALL_PASSED) + CANARY.encode()
    if case == "pytest-failed":
        host.contract_status = 1
    # Every test passed, and the engine's counter did not grow, or is not a count.
    host.tokens = COUNTERS.get(case, host.tokens)
    report = check(site, host)
    assert report["passed"] is False
    assert report["step"] == (Step.ENGINE_UNUSED if case in COUNTERS else Step.CONTRACT_FAILED).value


@pytest.mark.usefixtures("loopback")
def test_the_contract_against_the_mock_on_loopback_cannot_pass(tmp_path: Path) -> None:
    """A real pytest, as the worker runs it, against the mock engine served on a loopback port."""
    secret = secrets.token_urlsafe(32)
    child_code = (
        "import os, socket, uvicorn; from rhi_mock_engine.app import Settings, create_app; "
        "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); print(s.getsockname()[1], flush=True); "
        "uvicorn.Server(uvicorn.Config(create_app(Settings.from_env(os.environ)), log_level='error')).run(sockets=[s])"
    )
    paths = os.pathsep.join(str(worker.REPO / p) for p in ("services/engine/mock", "services/common"))
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": paths, "RHI_POOL_SECRET": secret}
    mock = subprocess.Popen(
        [sys.executable, "-c", child_code], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    try:
        assert mock.stdout is not None
        url = f"http://127.0.0.1:{int(mock.stdout.readline())}"
        host = worker.SystemHost()
        health, metrics = host.get(f"{url}/health", 10), host.get(f"{url}/metrics", 10)
        outcomes = worker.run_contract(host, worker.Budget(host, 300), url, "vllm", secret)
    finally:
        mock.kill()
        mock.wait()
    assert health[0] == 200 and metrics[0] == 200 and b"# TYPE" in metrics[1]  # the worker's own reads
    # The run itself worked (the metrics test ran and failed: the mock is not vLLM), and a pytest
    # that failed leaves no test passed.
    assert set(outcomes) == set(worker.TESTS) and outcomes["test_metrics"] == "failed"
    assert "passed" not in outcomes.values()


def test_a_child_past_its_time_is_killed() -> None:
    host = worker.SystemHost()
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        host.run(["sleep", "30"], 0.2)
    assert time.monotonic() - began < 10 and not host._children


@pytest.mark.usefixtures("loopback")
def test_an_engine_answering_slowly_is_cut_off_at_the_deadline(site: Site) -> None:
    """A health answer that trickles in past the deadline holds the check no longer than that."""

    class Trickle(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            for _ in range(100):
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.05)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Trickle) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, system = FakeHost(site), worker.SystemHost()
        host.monotonic = time.monotonic  # the real clock, for a real server
        port = server.server_address[1]
        host.get = lambda url, timeout: system.get(f"http://127.0.0.1:{port}/health", timeout)
        began = time.monotonic()
        report = check(site, host, deadline=NOW + timedelta(seconds=0.5))
        elapsed = time.monotonic() - began
        server.shutdown()
    assert report["step"] == Step.TIMEOUT.value and elapsed < 2.0


# The report and the channel to the relay.


def _report(**changes: Any) -> dict[str, Any]:
    report = {
        "attempt": "attempt-0001",
        "generation": 1,
        "vm": "vm-1",
        "challenge": "c" * 43,
        "passed": True,
        "step": "passed",
        "tests": dict.fromkeys(worker.TESTS, "passed"),
        "timings": {"inputs": 3, "end": 900},
    }
    return report | changes


BOUND: dict[str, Any] = {"attempt": "attempt-0001", "generation": 1, "vm": "vm-1", "challenge": "c" * 43}


def test_a_report_counts_only_from_the_bound_key_for_this_check() -> None:
    key, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    good = worker.sign_report(_report(), key)
    assert worker.accept_report(good, key.public_key(), **BOUND) == CheckResult(True, worker.render_detail(_report()))

    refused = {
        "an unbound responder's key": worker.sign_report(_report(), other),
        "a stale challenge": worker.sign_report(_report(challenge="d" * 43), key),
        "another attempt": worker.sign_report(_report(attempt="attempt-0002"), key),
        "another generation": worker.sign_report(_report(generation=2), key),
        "another VM": worker.sign_report(_report(vm="vm-2"), key),
        "a forged pass": worker.sign_report(_report(step="contract-failed"), key),
        "a word not in the vocabulary": worker.sign_report(
            _report(tests={**_report()["tests"], "test_metrics": CANARY}), key
        ),
        "a timing not in it": worker.sign_report(_report(timings={CANARY: 1}), key),
        "no signature": json.dumps({"report": _report()}).encode(),
        "a bad signature": json.dumps({"report": _report(), "signature": CANARY}).encode(),
        "not JSON": CANARY.encode(),
        "too long": good + b" " * worker.REPORT_LIMIT,
    }
    raw = json.loads(good)
    raw["report"]["passed"] = False  # signed as passed, edited afterwards
    refused["a flipped outcome"] = json.dumps(raw).encode()
    raw["report"] |= {"passed": True, "timings": {"end": 1}}  # a timing edited afterwards
    refused["an edited report"] = json.dumps(raw).encode()
    for reason, data in refused.items():
        assert worker.accept_report(data, key.public_key(), **BOUND) is None, reason
    failed = worker.accept_report(
        worker.sign_report(_report(passed=False, step="timeout"), key), key.public_key(), **BOUND
    )
    assert failed is not None and failed.passed is False and CANARY not in failed.detail


class Network:
    """The test network, in memory: each URL's host answers with its own worker."""

    def __init__(self, workers: dict[str, worker.Worker]) -> None:
        self.workers, self.sent = workers, []

    def __call__(self, method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
        found = self.workers[url.split("/")[2]]
        path, _, query = url.partition("//")[2].partition("/")[2].partition("?")
        if (method, path) == ("GET", "ready"):
            return 200, json.dumps(found.ready()).encode()
        if (method, path) == ("POST", "check"):
            self.sent.append(json.loads(body or b"{}"))
            return found.start(json.loads(body or b"{}")), b""
        report = found.result(query.removeprefix("challenge="))
        return (200, report) if report is not None else (204, b"")


def test_the_relay_accepts_the_bound_workers_report_alone(site: Site, tmp_path: Path) -> None:
    bound_host = FakeHost(site)
    bound = worker.Worker(site.config, bound_host, repo=site.repo)
    impostor = worker.Worker(site.config, FakeHost(site), repo=site.repo)
    network = Network({"10.0.0.5:8080": bound, "10.0.0.6:8080": impostor})
    resource, deadline = Resource("vm-1", "trials-project", "attempt-0001"), NOW + timedelta(minutes=30)

    def channel(url: str, key: Ed25519PrivateKey) -> worker.RemoteWorker:
        locate = lambda r: worker.Binding(url, key.public_key()) if r == resource else None
        state = tmp_path / url.rpartition("/")[2].replace(":", "-")
        return worker.RemoteWorker(locate, generation=1, state=state, request=network)

    # The worker at the address announces another key than the bound one: it is not ready, and
    # its report, valid under its own key, does not count.
    misrouted = channel("http://10.0.0.6:8080", bound.key)
    assert misrouted.ready(resource) is False
    misrouted.check(resource, deadline)
    assert impostor.thread is not None
    impostor.thread.join()
    assert misrouted.result(resource) is None

    relay = channel("http://10.0.0.5:8080", bound.key)
    assert relay.ready(resource) is True
    relay.check(resource, deadline)
    assert bound.thread is not None
    bound.thread.join()
    result = relay.result(resource)
    assert result is not None and result.passed is True and CANARY not in result.detail
    challenge = network.sent[-1]["challenge"]
    assert worker.CHALLENGE.fullmatch(challenge) and challenge != network.sent[0]["challenge"]

    # Another start for the same worker (a replay or another relay) starts nothing and reads nothing.
    assert bound.start(network.sent[-1] | {"challenge": "e" * 43}) == 409
    assert bound.result("e" * 43) is None
    assert bound.start(network.sent[-1] | {"attempt": "attempt-0002"}) == 400
    assert channel("http://10.0.0.5:8080", bound.key).ready(Resource("vm-2", "trials-project", "attempt-0001")) is False

    # The relay sends nothing to a worker that is not on a private address of the test network.
    public = Network({"8.8.8.8:8080": bound, "127.0.0.1:8080": bound, "10.0.0.5:8080": bound})
    for url in ("http://8.8.8.8:8080", "http://127.0.0.1:8080", "https://10.0.0.5:8080", "http://10.0.0.5",
                "http://10.0.0.5:8080/elsewhere", "http://user@10.0.0.5:8080", "http://example.com:8080"):  # fmt: skip
        relay = worker.RemoteWorker(
            lambda r, url=url: worker.Binding(url, bound.key.public_key()),
            generation=1,
            state=tmp_path / "public",
            request=public,
        )
        assert relay.ready(resource) is False and relay.result(resource) is None, url
        relay.check(resource, deadline)
    assert public.sent == []


def test_the_relay_follows_no_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    class Found(urllib.response.addinfourl):
        msg = "Found"

    def redirected(handler: object, request: urllib.request.Request) -> urllib.response.addinfourl:
        opened.append(request.full_url)
        headers = email.message.Message()
        headers["Location"] = "http://8.8.8.8:8080/ready"  # off the test network
        return Found(io.BytesIO(b""), headers, request.full_url, 302)

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", redirected)
    assert worker._request("GET", "http://10.0.0.5:8080/ready", None, 5) == (302, b"")
    assert opened == ["http://10.0.0.5:8080/ready"]


def test_closing_the_worker_cancels_its_running_check(site: Site) -> None:
    # SIGTERM or SIGINT while the image loads: the check starts nothing more, and closing returns
    # once its children are stopped and its containers removed.
    host = FakeHost(site)
    loading, released = threading.Event(), threading.Event()
    run = host.run

    def slow_load(argv: Sequence[str], timeout: float, secret_env: Mapping[str, str] | None = None) -> tuple[int, str]:
        if list(argv[:2]) == ["docker", "load"]:
            loading.set()
            released.wait(5)
        return run(argv, timeout, secret_env)

    host.run = slow_load
    stop = host.stop_children

    def stop_and_release() -> None:
        stop()
        released.set()

    host.stop_children = stop_and_release
    running = worker.Worker(site.config, host, repo=site.repo)
    request = dataclasses.asdict(site.start()) | {"deadline": site.start().deadline.isoformat()}
    assert running.start(request) == 202 and loading.wait(5)
    running.close()
    assert running.thread is not None and not running.thread.is_alive()
    assert host.contracted == 0 and host.engine is None and not host.containers
    assert host.calls[-2] == ["docker", "rm", "--force", *worker.CONTAINERS]
    report = json.loads(running.result(site.start().challenge) or b"{}")["report"]
    assert (report["passed"], report["step"]) == (False, Step.CANCELLED.value)
    assert running.start(request | {"challenge": "e" * 43}) == 503  # and no check after it


def test_the_worker_listens_on_its_private_address_only() -> None:
    for address in ("0.0.0.0", "::", "127.0.0.1", "::1", "8.8.8.8"):
        with pytest.raises(ValueError, match="private"):
            worker.listen_address(address)
    assert worker.listen_address("10.0.0.5") == "10.0.0.5"


def test_a_bound_worker_attests_its_key_for_its_vm_alone(site: Site, tmp_path: Path) -> None:
    """The configuration the VM's bootstrap completes (the metadata's VM and the bootstrap
    secret's file, appended): `ready` attests the key for that VM, never sends the secret, and a
    start for another VM is refused."""
    secret = tmp_path / "bootstrap.key"
    secret.write_text("ab" * 32)
    secret.chmod(0o600)
    config_file = tmp_path / "worker.toml"
    config_file.write_text(worker.render_config(site.config) + f'vm = "vm-1"\nattestation_key = "{secret}"\n')
    config = worker.load_config(config_file)
    bound = worker.Worker(config, FakeHost(site), repo=site.repo)
    said = bound.ready()
    expected = worker.attestation(bytes.fromhex("ab" * 32), attempt="attempt-0001", generation=1, vm="vm-1", key=str(said["key"]))
    assert said["vm"] == "vm-1" and said["attestation"] == expected and "ab" * 32 not in json.dumps(said)
    other = dataclasses.asdict(site.start(vm="vm-2"))
    assert bound.start({**other, "deadline": other["deadline"].isoformat()}) == 400
    secret.chmod(0o644)  # a secret others can read is no secret
    with pytest.raises(PermissionError):
        bound.ready()


def test_the_bundle_is_verified_before_any_gpu_is_paid_for(
    site: Site, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_file = tmp_path / "worker.toml"
    config_file.write_text(worker.render_config(site.config))
    assert worker.load_config(config_file) == site.config
    host = FakeHost(site)
    argv = ["bundle", "verify", str(site.root), "--config", str(config_file)]
    assert worker.main(argv, host, site.repo) == 0
    assert capsys.readouterr().out == "bundle verified\n"
    (site.root / "model" / "config.json").unlink()
    assert worker.main(argv, host, site.repo) == 1
    assert capsys.readouterr().out == "bundle inputs-missing\n"
    assert host.calls == []  # nothing ran on the device


def test_a_worker_given_a_bootstrap_key_endorses_its_own_key_for_its_attempt_alone(site: Site, tmp_path: Path) -> None:
    bootstrap = Ed25519PrivateKey.generate()
    pem = bootstrap.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    key_file = tmp_path / "bootstrap.pem"
    key_file.write_bytes(pem)
    key_file.chmod(0o600)
    config = dataclasses.replace(site.config, bootstrap=key_file)
    rendered = tmp_path / "worker.toml"
    rendered.write_text(worker.render_config(config))
    assert worker.load_config(rendered) == config
    said = worker.Worker(config, FakeHost(site), repo=site.repo).ready()
    key, endorsement = str(said["key"]), said["endorsement"]
    assert worker.endorsed(bootstrap.public_key(), config.attempt, config.generation, key, endorsement)
    assert not worker.endorsed(bootstrap.public_key(), "another-attempt", config.generation, key, endorsement)
    assert not worker.endorsed(Ed25519PrivateKey.generate().public_key(), config.attempt, config.generation, key, endorsement)
    assert "endorsement" not in worker.Worker(site.config, FakeHost(site), repo=site.repo).ready()
