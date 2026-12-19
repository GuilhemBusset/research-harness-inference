"""The synthetic engine check on a trial's disposable GPU worker, the same at both sites
(docs/design/external-coursework-gpus.md, sections 5 and 7; docs/runbooks/provider-trials-worker.md).

It is a feasibility check: can this VM run our engine? It qualifies neither the release's image
nor the AWS request path. Provider orchestration stays in the provider modules: this module is the
worker's side, and the relay's end of the worker channel (`RemoteWorker`).

**Inputs.** The owner-prepared bundle, at the same path on the operator host and on the VM
(`BUNDLE_ROOT`), holds an index (`bundle.sha256`, in `sha256sum`'s format), the approved test
image as an OCI archive that Docker's classic image store also loads (`bundle image` adds the
`manifest.json` of its loader), the model's files under `model/`, and the runtime archive (this
repository at a reviewed commit and its locked Python environment). The worker's configuration
comes from the approved plan (`config`): the attempt, its generation, the image's digest, the
model's revision, the plan's expiry and the index's own SHA-256. The model's manifest is the one of
`models/manifests/` that pins the plan's revision. Nothing is fetched from AWS or the model hub.

**One check** (`run_check`), every step bounded by the time left, and in this order:

1. inputs: the index has the configured digest; the folder holds what it lists and nothing else;
   every file has its hash; the model folder holds exactly the manifest's files, each with its
   size and SHA-256, none outside the weights' allow-list (no Python, no remote code); the image
   archive's manifest has the plan's digest, and every blob its own, and its loader manifest names
   that manifest's configuration and layers; the runtime archive holds the worker, the contract,
   every module of the repository they import at any depth, the pool's configuration and the
   selected manifest, each the same as the verifying checkout's, and a Python environment with
   an interpreter and the contract's packages; the coursework pool pins the same model and revision and runs no model code;
2. device: exactly one GPU, the `GPU_NAME`, the whole card (`FULL_MEMORY_MIB`, MIG off, no vGPU),
   a driver of `DRIVER_BRANCH_MIN` or later whose CUDA version is at least the image's;
3. image: the container runtime answers, the archive loads with its config digest as the image's
   ID, and a container of it sees that one GPU;
4. engine: vLLM starts in one container from the model folder mounted read-only at
   `MODEL_FOLDER`, its port published on loopback only, with a bearer drawn for this check alone,
   given through the environment and never in an argument or a file. Once it is healthy the
   running container's image, arguments (their launch fingerprint, `rhi_common.launch_settings`),
   mount and ports are read back, and the host's listening sockets on the engine's port must all
   be loopback ones (the metrics are served on the same port);
5. contract: the four tests an engine at an address answers, with `RHI_ENGINE_URL` the loopback
   URL and `RHI_ENGINE_NAME` `vllm`, refused before pytest for a missing, non-loopback or mock
   target. Only the outcome words on descriptor 3 are read (`rhi_contract_outcomes`); pytest's
   own output goes nowhere. All four must say `passed`, and the engine's generated-token counter
   must have grown: an in-process mock answers nothing on the engine;
6. recheck, after warm-up: the running image, arguments, mount, ports and listeners again, and
   every model file hashed again against the manifest.

Whatever happens, `run_check` kills every child's process group, removes the trial's containers
(the engine and the GPU probe) and confirms that none is left before it returns (`finally`). A check
passes only if that cleanup is confirmed and it all ended before the deadline. On SIGTERM or SIGINT,
`serve` closes the worker: no check starts any more, the running one is cancelled and waited for,
and the containers are removed.

**The report** holds the attempt, generation, VM and the relay's challenge, `passed`, one step
code (`Step`), the four tests' outcome words and whole seconds since the check started, and
nothing else: no text any program printed. The worker signs it with an Ed25519 key it draws when it
starts and never writes. Its public half is printed once, for the provider's bootstrap channel to
bind to the created VM and generation (design, section 5, "Private path"); the relay is given that
key by the provider module (`Binding`), so a report counts only if the bound VM's key signed it,
for this attempt, generation, VM and challenge. No report key is sent to whoever answers. A
provider module whose bootstrap channel is the VM's own user data gives the worker a one-time
bootstrap key there (`bootstrap` in its configuration): `ready` then also carries that key's
endorsement of the worker's key for the attempt and generation (`endorse`), which the provider
module checks against the bootstrap key's public half it reads from the VM at the provider. Where
the provider module binds the key through a bootstrap secret instead (`upcloud_trial`: the VM's
metadata identity and a per-attempt secret only the VM and the relay hold), the configuration
names the VM and the secret's file, `ready` adds the VM and an HMAC of the key (`attestation`),
and a start for another VM is refused.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import hashlib
import hmac
import http.server
import io
import ipaddress
import json
import math
import os
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from . import plan as plans
from .channel import ensure_private, load_signer, public_text
from .controller import GENERATION, CheckResult, Resource
from .journal import _write_whole

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

REPO = Path(__file__).resolve().parents[2]
BUNDLE_ROOT = Path("/opt/rhi-trial/bundle")
INDEX = "bundle.sha256"
IMAGE_ARCHIVE = "image.oci.tar"
LOADER_MANIFEST = "manifest.json"  # what Docker's classic image store loads an archive by
RUNTIME_ARCHIVE = "runtime.tar"
MODEL = "model"
EXTRACTED = frozenset({"repo", "runtime"})  # what the boot script unpacks from the runtime archive
POOL = "coursework"
POOL_CONFIG = "config.example.toml"
MODEL_SUFFIXES = frozenset({".json", ".safetensors", ".jinja", ".txt"})  # the weights' allow-list
# What the runtime archive must carry under `repo/`, each the same as the verifying checkout's: these
# files, every module of `tools/provider_trials/`, the selected manifest, and every module of the
# repository that the Python ones import, however deep (`runtime_files`); and under `runtime/venv/`.
RUNTIME_FILES = (
    "pyproject.toml",
    POOL_CONFIG,
    "services/engine/contract/rhi_contract_outcomes.py",
    "tests/contract/conftest.py",
    "tests/contract/test_engine_contract.py",
    "tools/provider_trials/worker.py",
)
# Where the worker's and the contract's imports are found: these, then pytest's `pythonpath` in
# `pyproject.toml`, which the contract runs under (`contract_environment` puts the plugin's first).
SOURCE_ROOTS = ("tools", "services/engine/contract")
RUNTIME_PYTHON = "runtime/venv/bin/python"
RUNTIME_PACKAGES = ("pytest", "httpx", "uvicorn", "prometheus_client", "cryptography")
SITE_PACKAGES = re.compile(r"runtime/venv/lib/python3\.\d+/site-packages/([A-Za-z0-9_]+)/__init__\.py")

GPU_NAME = "NVIDIA RTX PRO 6000 Blackwell Server Edition"
FULL_MEMORY_MIB = 90_000  # the whole card reports about 97,800 MiB; any slice of it at most half
DRIVER_BRANCH_MIN = 575  # the first driver branch for this card
VIRTUALIZATION = frozenset({"None", "Pass-Through"})
GPU_QUERY = "name,uuid,memory.total,driver_version,mig.mode.current"
# `nvidia-smi --query-gpu` has no field for it: the virtualization mode is read from `nvidia-smi -q`.
VIRTUALIZATION_LINE = re.compile(r"^\s*Virtualization Mode\s*:\s*(\S.*?)\s*$", re.MULTILINE)
CUDA_LINE = re.compile(r"^\s*CUDA Version\s*:\s*(\d+)\.(\d+)", re.MULTILINE)

CONTAINER = "rhi-trial-engine"
PROBE = "rhi-trial-probe"
CONTAINERS = (CONTAINER, PROBE)  # every container a check starts, each by its name
CONTAINER_FILTER = "name=^rhi-trial-"
LOOPBACK = "127.0.0.1"
# The engine's and the pools' code (`rhi`, `rhi_common`) is imported only where the check on the VM
# uses it: the relay's half of this module (`RemoteWorker`, `attestation`) loads on WSL and the
# helper from a plain `uv run --locked python -m tools.provider_trials`, which does not put the
# repository's source roots on the path (the VM's bootstrap does, `upcloud_trial.startup_script`).
# `runtime_files` still finds these imports: it reads every depth of the code.


def engine_port() -> int:
    from rhi.pools import vllm_command

    return vllm_command.PORT


def engine_url() -> str:
    return f"http://{LOOPBACK}:{engine_port()}"


# The image's environment (services/engine/vllm/Dockerfile), and the bearer under both names.
ENGINE_ENV = ("VLLM_NO_USAGE_STATS=1", "DO_NOT_TRACK=1", "HF_HUB_OFFLINE=1", "VLLM_HTTP_TIMEOUT_KEEP_ALIVE=1260")
BEARER_NAMES = ("VLLM_API_KEY", "RHI_POOL_SECRET")
INSPECT = (
    '{"running":{{json .State.Running}},"image":{{json .Image}},"args":{{json .Args}},'
    '"mounts":{{json .Mounts}},"ports":{{json .HostConfig.PortBindings}},"network":{{json .HostConfig.NetworkMode}}}'
)

TESTS = ("test_inference", "test_health", "test_metrics", "test_bearer_secret")
OUTCOMES = frozenset({"passed", "failed", "error", "skipped", "missing"})
OUTCOMES_FD = 3
TIMINGS = ("inputs", "device", "image", "engine", "contract", "recheck", "end")
TIMING_MAX = 86_400

COMMAND_SECONDS = 60
CLEANUP_SECONDS = 60  # given to cleanup even past the deadline; a check that ends past it fails
CLEANUP_TRIES = 3
CLOSE_SECONDS = 180  # how long closing waits for the running check
LOAD_SECONDS = 900
CONTRACT_SECONDS = 1200
POLL_SECONDS = 5
REQUEST_SECONDS = 10
OUTPUT_LIMIT = 1 << 16
RESPONSE_LIMIT = 1 << 20
REPORT_LIMIT = 1 << 14
SIGNED = b"rhi-trial-worker-report\n"
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
VM = re.compile(r"[A-Za-z0-9._:-]{1,128}")
DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
HEX = re.compile(r"[0-9a-f]{64}")


class Step(StrEnum):
    """Where a check ended: `passed`, or the first thing that failed."""

    PASSED = "passed"
    TIMEOUT = "timeout"
    INPUTS_MISSING = "inputs-missing"
    INPUTS_UNEXPECTED = "inputs-unexpected"
    HASH_MISMATCH = "hash-mismatch"
    REVISION_MISMATCH = "revision-mismatch"
    IMAGE_MISMATCH = "image-mismatch"
    DEVICE_MISMATCH = "device-mismatch"
    DRIVER_INCOMPATIBLE = "driver-incompatible"
    CONTAINER_UNAVAILABLE = "container-unavailable"
    CONTAINER_GPU = "container-gpu"
    ENGINE_UNREADY = "engine-unready"
    MODEL_MOUNT = "model-mount"
    ENGINE_EXPOSED = "engine-exposed"
    FINGERPRINT_MISMATCH = "fingerprint-mismatch"
    TARGET_REFUSED = "target-refused"
    CONTRACT_FAILED = "contract-failed"
    ENGINE_UNUSED = "engine-unused"
    IMAGE_CHANGED = "image-changed"
    MODEL_CHANGED = "model-changed"
    FINGERPRINT_CHANGED = "fingerprint-changed"
    CLEANUP_FAILED = "cleanup-failed"
    CANCELLED = "cancelled"
    WORKER_ERROR = "worker-error"


class Failed(Exception):
    """The check stops here. The message is the step's code alone."""

    def __init__(self, step: Step) -> None:
        super().__init__(step.value)
        self.step = step


# The host: every effect of the check goes through it, so that tests give their own.


class Host(Protocol):
    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
    # A command's exit status and its standard output, its error output discarded. `secret_env`
    # is added to its environment, never to its arguments. `TimeoutError` past `timeout`.
    def run(
        self, argv: Sequence[str], timeout: float, secret_env: Mapping[str, str] | None = None
    ) -> tuple[int, str]: ...
    # The contract's pytest: its exit status and what it wrote to descriptor 3, its other output discarded.
    def contract(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: float) -> tuple[int, bytes]: ...
    def get(self, url: str, timeout: float) -> tuple[int, bytes]: ...  # (0, b"") when nothing answered
    def listeners(self, port: int) -> tuple[str, ...]: ...  # the addresses a TCP socket listens on, on `port`
    def stop_children(self) -> None: ...


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _address(text: str) -> str:
    """An address of /proc/net/tcp or tcp6: little-endian 32-bit words of hexadecimal."""
    raw = bytes.fromhex(text)
    words = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    address = ipaddress.ip_address(words)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


def listening(tables: Sequence[str], port: int) -> tuple[str, ...]:
    """The local addresses of the sockets in state LISTEN on `port`, read from /proc/net/tcp texts."""
    found: list[str] = []
    for table in tables:
        for line in table.splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != "0A":
                continue
            host, _, hex_port = fields[1].partition(":")
            if int(hex_port, 16) == port:
                found.append(_address(host))
    return tuple(found)


def is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _left(end: float) -> float:
    left = end - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


_TRAMPOLINE = "import os, sys; fd = int(sys.argv[1]); os.dup2(fd, 3); fd == 3 or os.close(fd); os.execv(sys.argv[2], sys.argv[2:])"


class SystemHost:
    """The VM itself."""

    def __init__(self) -> None:
        self._children: set[int] = set()
        self._lock = threading.Lock()

    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(max(seconds, 0.0))

    def _spawn(
        self,
        argv: Sequence[str],
        env: Mapping[str, str],
        *,
        piped: bool,
        cwd: Path | None = None,
        keep: int | None = None,
    ) -> subprocess.Popen[bytes]:
        child = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if piped else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=dict(env),
            cwd=cwd,
            pass_fds=() if keep is None else (keep,),
            start_new_session=True,
        )
        with self._lock:
            self._children.add(child.pid)
        return child

    def _reap(self, child: subprocess.Popen[bytes]) -> None:
        _kill_group(child.pid)
        child.wait()
        with self._lock:
            self._children.discard(child.pid)

    def run(self, argv: Sequence[str], timeout: float, secret_env: Mapping[str, str] | None = None) -> tuple[int, str]:
        env = {**os.environ, **(secret_env or {})}
        child = self._spawn(argv, env, piped=True)
        try:
            out, _ = child.communicate(timeout=max(timeout, 0.0))
        except subprocess.TimeoutExpired:
            raise TimeoutError from None
        finally:
            self._reap(child)
        return child.returncode, out[:OUTPUT_LIMIT].decode("utf-8", "replace")

    def contract(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        read, write = os.pipe()
        # The plugin writes to descriptor 3: a trampoline moves the pipe there, then becomes pytest.
        shell = [sys.executable, "-I", "-c", _TRAMPOLINE, str(write), *argv]
        end = time.monotonic() + max(timeout, 0.0)
        try:
            child = self._spawn(shell, env, piped=False, cwd=cwd, keep=write)
        finally:
            os.close(write)
        chunks: list[bytes] = []
        try:
            size = 0
            while size <= OUTPUT_LIMIT:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                ready, _, _ = select.select([read], [], [], left)
                if not ready:
                    continue
                data = os.read(read, 4096)
                if not data:
                    break
                size += len(data)
                chunks.append(data)
            try:
                status = child.wait(timeout=max(end - time.monotonic(), 0.0))
            except subprocess.TimeoutExpired:
                raise TimeoutError from None
        finally:
            os.close(read)
            self._reap(child)
        return status, b"".join(chunks)[:OUTPUT_LIMIT]

    def get(self, url: str, timeout: float) -> tuple[int, bytes]:
        """One HTTP/1.0 GET on loopback, the whole of it, response included, within `timeout`: a
        server that keeps sending past it is cut off, and nothing answered."""
        parts = urllib.parse.urlsplit(url)
        end = time.monotonic() + max(timeout, 0.0)
        data = bytearray()
        try:
            if parts.scheme != "http" or not is_loopback(parts.hostname or "") or parts.port is None:
                return 0, b""
            request = f"GET {parts.path or '/'} HTTP/1.0\r\nHost: {parts.netloc}\r\nConnection: close\r\n\r\n"
            with socket.create_connection((parts.hostname, parts.port), timeout=_left(end)) as connection:
                connection.settimeout(_left(end))
                connection.sendall(request.encode("ascii"))
                while len(data) <= RESPONSE_LIMIT:
                    connection.settimeout(_left(end))
                    chunk = connection.recv(1 << 16)
                    if not chunk:
                        break
                    data += chunk
        except (OSError, ValueError):  # TimeoutError among them: past `timeout`
            return 0, b""
        head, found, body = bytes(data).partition(b"\r\n\r\n")
        status = re.match(rb"HTTP/1\.[01] ([1-5]\d\d) ", head)
        if not found or status is None or len(data) > RESPONSE_LIMIT:
            return 0, b""
        length = re.search(rb"^content-length:\s*(\d+)\s*$", head, re.IGNORECASE | re.MULTILINE)
        if length is not None and len(body) != int(length.group(1)):
            return 0, b""  # cut short
        return int(status.group(1)), body

    def listeners(self, port: int) -> tuple[str, ...]:
        tables = [Path(f"/proc/net/{name}").read_text(encoding="ascii") for name in ("tcp", "tcp6")]
        return listening(tables, port)

    def stop_children(self) -> None:
        with self._lock:
            children = tuple(self._children)
        for pid in children:
            _kill_group(pid)


class Budget:
    """The time left before the check's deadline, on the host's monotonic clock. Once `cancel` is
    set, no step gets any more time."""

    def __init__(self, host: Host, seconds: float, cancel: threading.Event | None = None) -> None:
        self.host, self.start = host, host.monotonic()
        self.end = self.start + seconds
        self.cancel = cancel or threading.Event()

    def left(self, cap: float | None = None) -> float:
        if self.cancel.is_set():
            raise Failed(Step.CANCELLED)
        left = self.end - self.host.monotonic()
        if left <= 0:
            raise TimeoutError
        return left if cap is None else min(left, cap)

    def expired(self) -> bool:
        return self.host.monotonic() >= self.end

    def elapsed(self) -> int:
        return max(0, min(TIMING_MAX, int(self.host.monotonic() - self.start)))


# The worker's configuration, from the approved plan.


@dataclasses.dataclass(frozen=True)
class WorkerConfig:
    attempt: str
    generation: int
    image_digest: str
    model_revision: str
    expires_at: datetime
    bundle_sha256: str
    bundle: Path = BUNDLE_ROOT
    port: int = 8080
    bootstrap: Path | None = None  # the one-time bootstrap key the provider delivered with the VM
    # The VM's bootstrap binding by a shared secret, when its provider gives one (`upcloud_trial`):
    # the created VM's identity, as its metadata service reports it, and the file of the attempt's
    # bootstrap secret.
    vm: str = ""
    attestation_key: Path | None = None


def config_from_plan(plan: plans.Plan, bundle_sha256: str, *, port: int = 8080) -> WorkerConfig:
    if not HEX.fullmatch(bundle_sha256):
        raise ValueError("a bundle's digest is 64 hexadecimal digits")
    return WorkerConfig(
        plan.attempt, GENERATION, plan.image_digest, plan.model_revision, plan.expires_at, bundle_sha256, port=port
    )


def render_config(config: WorkerConfig) -> str:
    values = {
        "attempt": config.attempt,
        "generation": config.generation,
        "image_digest": config.image_digest,
        "model_revision": config.model_revision,
        "bundle_sha256": config.bundle_sha256,
        "bundle": str(config.bundle),
        "port": config.port,
    }
    if config.bootstrap is not None:
        values["bootstrap"] = str(config.bootstrap)
    lines = [f"{key} = {json.dumps(value)}" for key, value in values.items()]
    return "[worker]\n" + "\n".join(lines) + f"\nexpires_at = {config.expires_at.isoformat()}\n"


def load_config(path: Path) -> WorkerConfig:
    table = tomllib.loads(path.read_text(encoding="utf-8"))["worker"]
    expires = table["expires_at"]
    config = WorkerConfig(
        str(table["attempt"]),
        int(table["generation"]),
        str(table["image_digest"]),
        str(table["model_revision"]),
        expires if isinstance(expires, datetime) else datetime.fromisoformat(str(expires)),
        str(table["bundle_sha256"]),
        Path(table.get("bundle", str(BUNDLE_ROOT))),
        int(table.get("port", 8080)),
        Path(table["bootstrap"]) if "bootstrap" in table else None,
        str(table.get("vm", "")),
        Path(table["attestation_key"]) if "attestation_key" in table else None,
    )
    if (
        (config.attestation_key is not None and not VM.fullmatch(config.vm))
        or config.expires_at.tzinfo is None
        or not DIGEST.fullmatch(config.image_digest)
        or not HEX.fullmatch(config.bundle_sha256)
    ):
        raise ValueError("an invalid worker configuration")
    return config


# Inputs.


class Manifest(NamedTuple):
    repository: str
    revision: str
    files: dict[str, tuple[int, str]]  # path: (size, sha256)
    name: str  # its path in the repository


class Image(NamedTuple):
    config_digest: str
    cuda: tuple[int, int]


@dataclasses.dataclass(frozen=True)
class Inputs:
    model: Path
    manifest: Manifest
    image: Image
    arguments: tuple[str, ...]
    fingerprint: str


def _relative(path: str) -> bool:
    parts = path.split("/")
    return bool(path) and not path.startswith("/") and all(part not in ("", ".", "..") for part in parts)


def sha256_file(path: Path, budget: Budget | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
            if budget is not None:
                budget.left()
    return digest.hexdigest()


def select_manifest(repo: Path, revision: str) -> Manifest:
    """The one manifest of `models/manifests/` that pins `revision`."""
    folder = repo / "models" / "manifests"
    if not folder.is_dir():
        raise Failed(Step.INPUTS_MISSING)
    found: list[Manifest] = []
    for path in sorted(folder.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("revision") != revision:
            continue
        files: dict[str, tuple[int, str]] = {}
        for entry in raw["files"]:
            name, size, sha = entry["path"], entry["size"], entry["sha256"]
            if not (
                _relative(name) and Path(name).suffix in MODEL_SUFFIXES and HEX.fullmatch(sha) and type(size) is int
            ):
                raise Failed(Step.INPUTS_UNEXPECTED)  # code, or what the allow-list does not name
            files[name] = (size, sha)
        found.append(Manifest(str(raw["repository"]), revision, files, path.relative_to(repo).as_posix()))
    if len(found) != 1:
        raise Failed(Step.REVISION_MISMATCH)
    return found[0]


def _files(folder: Path) -> Iterator[tuple[str, Path]]:
    """Every entry under `folder` that is not a folder, by its path relative to it."""
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_dir():
            yield path.relative_to(folder).as_posix(), path


def check_model(folder: Path, manifest: Manifest, budget: Budget, failure: Step = Step.HASH_MISMATCH) -> None:
    """The model folder holds exactly the manifest's files, regular ones, each of its size and hash."""
    if not folder.is_dir() or folder.is_symlink():
        raise Failed(Step.INPUTS_MISSING if failure is Step.HASH_MISMATCH else failure)
    found = dict(_files(folder))
    if set(manifest.files) - set(found):
        raise Failed(Step.INPUTS_MISSING if failure is Step.HASH_MISMATCH else failure)
    if set(found) - set(manifest.files) or any(not path.is_file() or path.is_symlink() for path in found.values()):
        raise Failed(Step.INPUTS_UNEXPECTED if failure is Step.HASH_MISMATCH else failure)
    for name, (size, sha) in manifest.files.items():
        path = found[name]
        if path.stat().st_size != size or sha256_file(path, budget) != sha:
            raise Failed(failure)


def read_index(text: str) -> dict[str, str]:
    listed: dict[str, str] = {}
    for line in text.splitlines():
        sha, sep, name = line.partition("  ")
        if not sep or not HEX.fullmatch(sha) or not _relative(name) or name in listed:
            raise Failed(Step.INPUTS_UNEXPECTED)
        listed[name] = sha
    return listed


def _blob_path(digest: object) -> str:
    found = DIGEST.fullmatch(str(digest))
    if found is None:
        raise Failed(Step.IMAGE_MISMATCH)
    return f"blobs/sha256/{found.group(1)}"


def loader_manifest(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `manifest.json` by which Docker's classic image store loads the archive: the image's
    configuration and layers, the very blobs of its OCI manifest, and no tag."""
    layers = [_blob_path(layer["digest"]) for layer in manifest["layers"]]
    return [{"Config": _blob_path(manifest["config"]["digest"]), "RepoTags": [], "Layers": layers}]


def _member_bytes(archive: tarfile.TarFile, name: str) -> bytes:
    member = archive.extractfile(name)
    if member is None:
        raise Failed(Step.IMAGE_MISMATCH)
    return member.read(OUTPUT_LIMIT)


def add_loader_manifest(path: Path) -> None:
    """Add to an OCI archive the `manifest.json` of its one manifest, unless it already has it."""
    try:
        with tarfile.open(path) as archive:
            names = {m.name.removeprefix("./") for m in archive.getmembers()}
            manifests = json.loads(_member_bytes(archive, "index.json"))["manifests"]
            if not isinstance(manifests, list) or len(manifests) != 1:
                raise Failed(Step.IMAGE_MISMATCH)
            wanted = loader_manifest(json.loads(_member_bytes(archive, _blob_path(manifests[0]["digest"]))))
            present = json.loads(_member_bytes(archive, LOADER_MANIFEST)) if LOADER_MANIFEST in names else None
    except (OSError, tarfile.TarError, ValueError, KeyError, TypeError, AttributeError):
        raise Failed(Step.IMAGE_MISMATCH) from None
    if present is not None:
        if present != wanted:
            raise Failed(Step.IMAGE_MISMATCH)
        return
    data = json.dumps(wanted, separators=(",", ":")).encode()
    with tarfile.open(path, "a") as archive:
        info = tarfile.TarInfo(LOADER_MANIFEST)
        info.size, info.mode = len(data), 0o644
        archive.addfile(info, io.BytesIO(data))


def check_image_archive(path: Path, digest: str, budget: Budget) -> Image:
    """The OCI archive's one manifest has `digest`, every blob it names is in it with its hash, and
    the loader's `manifest.json` names that manifest's configuration and layers."""
    match = DIGEST.fullmatch(digest)
    if match is None:
        raise Failed(Step.IMAGE_MISMATCH)
    try:
        with tarfile.open(path) as archive:
            members = {m.name.removeprefix("./"): m for m in archive.getmembers() if m.isfile()}

            def blob(descriptor: Mapping[str, Any], keep: bool) -> bytes:
                found = DIGEST.fullmatch(str(descriptor.get("digest")))
                member = members.get(f"blobs/sha256/{found.group(1)}") if found else None
                stream = archive.extractfile(member) if member else None
                if found is None or member is None or stream is None or member.size != descriptor.get("size"):
                    raise Failed(Step.IMAGE_MISMATCH)
                hashed, kept = hashlib.sha256(), bytearray()
                while chunk := stream.read(1 << 20):
                    hashed.update(chunk)
                    kept += chunk if keep else b""
                    budget.left()
                if hashed.hexdigest() != found.group(1):
                    raise Failed(Step.IMAGE_MISMATCH)
                return bytes(kept)

            index_member = members.get("index.json")
            index_file = archive.extractfile(index_member) if index_member else None
            if index_file is None:
                raise Failed(Step.IMAGE_MISMATCH)
            manifests = json.loads(index_file.read(OUTPUT_LIMIT)).get("manifests")
            if not isinstance(manifests, list) or len(manifests) != 1 or manifests[0].get("digest") != digest:
                raise Failed(Step.IMAGE_MISMATCH)
            manifest = json.loads(blob(manifests[0], keep=True))
            config_descriptor = manifest["config"]
            config = json.loads(blob(config_descriptor, keep=True))
            for layer in manifest["layers"]:
                blob(layer, keep=False)
            if LOADER_MANIFEST not in members or json.loads(_member_bytes(archive, LOADER_MANIFEST)) != loader_manifest(
                manifest
            ):
                raise Failed(Step.IMAGE_MISMATCH)  # Docker would load another image, or none
    except (OSError, tarfile.TarError, ValueError, KeyError, TypeError, AttributeError):
        raise Failed(Step.IMAGE_MISMATCH) from None
    env = dict(item.partition("=")[::2] for item in config.get("config", {}).get("Env") or [])
    cuda = re.fullmatch(r"(\d+)\.(\d+)(\.\d+)?", env.get("CUDA_VERSION", ""))
    if cuda is None:
        raise Failed(Step.DRIVER_INCOMPATIBLE)  # no CUDA version to compare the driver with
    return Image(str(config_descriptor["digest"]), (int(cuda.group(1)), int(cuda.group(2))))


def expected_arguments(repo: Path, manifest: Manifest) -> tuple[str, ...]:
    """The coursework pool's vLLM arguments on the download loader, without the AWS-only fetch:
    the model folder by position, then the arguments every such pool has (design, section 5)."""
    from rhi.pools import vllm_command
    from rhi_common.engine_metrics import VLLM
    from rhi_common.pool_config import parse_pools

    table = tomllib.loads((repo / POOL_CONFIG).read_text(encoding="utf-8"))
    pools = {pool.name: pool for pool in parse_pools(table["pools"])}
    pool = pools.get(POOL)
    if pool is None or pool.engine != VLLM or (pool.model, pool.revision) != (manifest.repository, manifest.revision):
        raise Failed(Step.REVISION_MISMATCH)
    if pool.trust_remote_code:
        raise Failed(Step.INPUTS_UNEXPECTED)
    built = vllm_command.arguments(dataclasses.replace(pool, loader="download"), bucket="example-bucket")
    if not built[0].startswith(vllm_command.FETCH_OPTION) or built[1] != vllm_command.MODEL_FOLDER:
        raise Failed(Step.FINGERPRINT_MISMATCH)
    return tuple(built[1:])


def source_roots(repo: Path) -> tuple[Path, ...]:
    table = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    configured = table.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("pythonpath", [])
    return tuple(repo / root for root in dict.fromkeys([*SOURCE_ROOTS, *configured]) if isinstance(root, str))


def _module_file(roots: Sequence[Path], module: str) -> list[Path]:
    """The repository's files Python runs to import `module`: each package's `__init__.py` on the
    way, then the module's own file; nothing for a module outside the repository (a library's)."""
    parts = module.split(".")
    for root in roots:
        if not (root / parts[0]).is_dir() and not (root / f"{parts[0]}.py").is_file():
            continue
        found: list[Path] = []
        for depth in range(1, len(parts) + 1):
            base = root.joinpath(*parts[:depth])
            if (base / "__init__.py").is_file():
                found.append(base / "__init__.py")
            elif base.with_suffix(".py").is_file() and depth == len(parts):
                found.append(base.with_suffix(".py"))
            elif not base.is_dir():
                break
        return found
    return []


def _imports(path: Path, package: str) -> Iterator[str]:
    """Every module a Python file may import, at any depth of its code: for `from a import b`,
    both `a` and `a.b`, since `b` may be a submodule."""
    for node in ast.walk(ast.parse(path.read_bytes(), str(path))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join([*anchor, *([base] if base else [])])
            if base:
                yield base
            yield from (f"{base}.{alias.name}" if base else alias.name for alias in node.names)


def runtime_files(repo: Path, manifest: Manifest) -> tuple[str, ...]:
    """The repository's files the runtime archive must carry, the same as `repo`'s: `RUNTIME_FILES`,
    the worker's package, the selected manifest and every repository module those import."""
    package = (path.relative_to(repo).as_posix() for path in (repo / "tools" / "provider_trials").glob("*.py"))
    wanted = {*RUNTIME_FILES, *package, manifest.name}
    roots = source_roots(repo)
    queue = sorted(name for name in wanted if name.endswith(".py"))
    while queue:
        path = repo / queue.pop()
        root = next((r for r in roots if path.is_relative_to(r)), None)
        dotted = ".".join(path.relative_to(root).with_suffix("").parts) if root else ""
        here = dotted.removesuffix(".__init__") if path.name == "__init__.py" else dotted.rpartition(".")[0]
        for module in _imports(path, here):
            for found in _module_file(roots, module):
                name = found.relative_to(repo).as_posix()
                if name not in wanted:
                    wanted.add(name)
                    queue.append(name)
    return tuple(sorted(wanted))


def _resolve(members: Mapping[str, tarfile.TarInfo], name: str) -> tarfile.TarInfo | None:
    """The regular member `name` leads to through the archive's links, as unpacked at `BUNDLE_ROOT`."""
    parts, done, hops = name.split("/"), [], 0
    while parts:
        part = parts.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not done:
                return None
            done.pop()
            continue
        member = members.get("/".join([*done, part]))
        if member is None or not member.issym():
            done.append(part)
            continue
        hops += 1
        target = PurePosixPath(member.linkname)
        if hops > 32:
            return None
        if target.is_absolute():
            if not target.is_relative_to(BUNDLE_ROOT):
                return None  # an interpreter outside the bundle: not the staged one
            done, target = [], target.relative_to(BUNDLE_ROOT)
        parts = [*target.parts, *parts]
    found = members.get("/".join(done))
    if found is not None and found.islnk():
        found = members.get(found.linkname.removeprefix("./"))
    return found if found is not None and found.isfile() else None


def check_runtime(path: Path, repo: Path, manifest: Manifest, budget: Budget) -> None:
    """The runtime archive holds the repository's files the check runs, each the same as `repo`'s,
    and a Python environment: an interpreter in the bundle and the contract's packages."""
    try:
        with tarfile.open(path) as archive:
            members: dict[str, tarfile.TarInfo] = {}
            for member in archive:
                name = member.name.removeprefix("./").rstrip("/")
                if not _relative(name) or name.split("/")[0] not in EXTRACTED:
                    raise Failed(Step.INPUTS_UNEXPECTED)
                if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
                    raise Failed(Step.INPUTS_UNEXPECTED)
                members[name] = member
                budget.left()
            for name in runtime_files(repo, manifest):
                member = members.get(f"repo/{name}")
                stream = archive.extractfile(member) if member is not None and member.isfile() else None
                if stream is None:
                    raise Failed(Step.INPUTS_MISSING)
                if hashlib.sha256(stream.read()).hexdigest() != sha256_file(repo / name, budget):
                    raise Failed(Step.HASH_MISMATCH)  # another worker, contract or selection than verified
    except (OSError, tarfile.TarError):
        raise Failed(Step.INPUTS_MISSING) from None
    python = _resolve(members, RUNTIME_PYTHON)
    packages = {found.group(1) for name in members if (found := SITE_PACKAGES.fullmatch(name))}
    if (
        "runtime/venv/pyvenv.cfg" not in members
        or python is None
        or not python.mode & 0o111
        or not set(RUNTIME_PACKAGES) <= packages
    ):
        raise Failed(Step.INPUTS_MISSING)


def verify_bundle(config: WorkerConfig, budget: Budget, repo: Path = REPO) -> Inputs:
    """Every input of the check, before anything runs; `Failed` with the first finding."""
    root = config.bundle
    index = root / INDEX
    if not index.is_file():
        raise Failed(Step.INPUTS_MISSING)
    data = index.read_bytes()
    if hashlib.sha256(data).hexdigest() != config.bundle_sha256:
        raise Failed(Step.HASH_MISMATCH)
    listed = read_index(data.decode("utf-8", "replace"))
    manifest = select_manifest(repo, config.model_revision)
    models = {name.removeprefix(f"{MODEL}/"): sha for name, sha in listed.items() if name.startswith(f"{MODEL}/")}
    others = set(listed) - {f"{MODEL}/{name}" for name in models}
    archives = {IMAGE_ARCHIVE, RUNTIME_ARCHIVE}
    if others - archives or set(models) - set(manifest.files):
        raise Failed(Step.INPUTS_UNEXPECTED)
    if archives - others or set(manifest.files) - set(models):
        raise Failed(Step.INPUTS_MISSING)
    if any(models[name] != sha for name, (_, sha) in manifest.files.items()):
        raise Failed(Step.HASH_MISMATCH)
    top = {path.name for path in root.iterdir()}
    if top - {INDEX, IMAGE_ARCHIVE, RUNTIME_ARCHIVE, MODEL, *EXTRACTED}:
        raise Failed(Step.INPUTS_UNEXPECTED)
    for name in sorted(others):
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise Failed(Step.INPUTS_MISSING)
        if sha256_file(path, budget) != listed[name]:
            raise Failed(Step.HASH_MISMATCH)
    check_model(root / MODEL, manifest, budget)
    check_runtime(root / RUNTIME_ARCHIVE, repo, manifest, budget)
    image = check_image_archive(root / IMAGE_ARCHIVE, config.image_digest, budget)
    from rhi_common.launch_settings import UNAVAILABLE, fingerprint

    arguments = expected_arguments(repo, manifest)
    expected = fingerprint(arguments)
    if expected == UNAVAILABLE:
        raise Failed(Step.FINGERPRINT_MISMATCH)
    return Inputs(root / MODEL, manifest, image, arguments, expected)


# The device and the container runtime.


class Gpu(NamedTuple):
    uuid: str


def check_device(host: Host, budget: Budget, image: Image) -> Gpu:
    code, out = host.run(
        ["nvidia-smi", f"--query-gpu={GPU_QUERY}", "--format=csv,noheader,nounits"], budget.left(COMMAND_SECONDS)
    )
    rows = [[field.strip() for field in line.split(",")] for line in out.splitlines() if line.strip()]
    if code != 0 or len(rows) != 1 or len(rows[0]) != 5:
        raise Failed(Step.DEVICE_MISMATCH)
    name, uuid, memory, driver, mig = rows[0]
    try:
        whole = int(memory) >= FULL_MEMORY_MIB
    except ValueError:
        whole = False
    if name != GPU_NAME or not whole or mig != "Disabled" or not uuid.startswith("GPU-"):
        raise Failed(Step.DEVICE_MISMATCH)
    code, out = host.run(["nvidia-smi", "-q"], budget.left(COMMAND_SECONDS))
    modes = VIRTUALIZATION_LINE.findall(out) if code == 0 else []
    if len(modes) != 1 or modes[0] not in VIRTUALIZATION:
        raise Failed(Step.DEVICE_MISMATCH)  # a vGPU, or not that one GPU
    branch = re.match(r"(\d+)\.", driver)
    if branch is None or int(branch.group(1)) < DRIVER_BRANCH_MIN:
        raise Failed(Step.DRIVER_INCOMPATIBLE)
    cuda = CUDA_LINE.search(out)
    if cuda is None or (int(cuda.group(1)), int(cuda.group(2))) < image.cuda:
        raise Failed(Step.DRIVER_INCOMPATIBLE)
    return Gpu(uuid)


def load_image(host: Host, budget: Budget, inputs: Inputs, gpu: Gpu, root: Path) -> None:
    if host.run(["docker", "version", "--format", "{{json .Server.Version}}"], budget.left(COMMAND_SECONDS))[0] != 0:
        raise Failed(Step.CONTAINER_UNAVAILABLE)
    if not remove_containers(host, budget.left(CLEANUP_SECONDS)):
        raise Failed(Step.CLEANUP_FAILED)  # a container of an earlier start that will not go
    if host.run(["docker", "load", "--input", str(root / IMAGE_ARCHIVE)], budget.left(LOAD_SECONDS))[0] != 0:
        raise Failed(Step.IMAGE_MISMATCH)
    ident = inputs.image.config_digest
    code, out = host.run(
        ["docker", "image", "inspect", "--format", "{{json .Id}}", ident], budget.left(COMMAND_SECONDS)
    )
    if code != 0 or _json(out) != ident:
        raise Failed(Step.IMAGE_MISMATCH)
    probe = ["docker", "run", "--rm", "--name", PROBE, "--network", "none", "--gpus", f"device={gpu.uuid}"]
    probe += ["--entrypoint", "nvidia-smi"]
    code, out = host.run([*probe, ident, "--query-gpu=uuid", "--format=csv,noheader"], budget.left(COMMAND_SECONDS))
    if code != 0 or [line.strip() for line in out.splitlines() if line.strip()] != [gpu.uuid]:
        raise Failed(Step.CONTAINER_GPU)


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def engine_command(inputs: Inputs, gpu: Gpu) -> list[str]:
    from rhi.pools import vllm_command

    mount = f"type=bind,source={inputs.model},target={vllm_command.MODEL_FOLDER},readonly"
    return [
        *("docker", "run", "--detach", "--name", CONTAINER, "--gpus", f"device={gpu.uuid}"),
        *("--publish", f"{LOOPBACK}:{engine_port()}:{engine_port()}", "--mount", mount, "--shm-size", "16g", "--log-driver", "none"),
        *(part for name in BEARER_NAMES for part in ("--env", name)),  # the value from the environment only
        *(part for value in ENGINE_ENV for part in ("--env", value)),
        *("--entrypoint", "vllm", inputs.image.config_digest, "serve", *inputs.arguments),
    ]


def remove_containers(host: Host, seconds: float) -> bool:
    """Remove the trial's containers, running or not, within `seconds`: True once Docker lists none
    of them. Docker's `--rm` removes a container only once it exits, so the probe is removed too."""
    end = host.monotonic() + seconds
    for _ in range(CLEANUP_TRIES):
        try:
            left = end - host.monotonic()
            if left <= 0:
                return False
            host.run(["docker", "rm", "--force", *CONTAINERS], left)  # nonzero for a name already gone
            left = end - host.monotonic()
            if left <= 0:
                return False
            code, out = host.run(["docker", "ps", "--all", "--quiet", "--filter", CONTAINER_FILTER], left)
        except Exception:  # noqa: BLE001, S112 - a failed try is tried again, and then not confirmed
            continue
        if code == 0 and not out.strip():
            return True
    return False


def check_running(host: Host, budget: Budget, inputs: Inputs, *, after_warm_up: bool) -> None:
    """The running container is the verified image, with the expected launch fingerprint, the
    model mounted read-only and its port published on loopback only; nothing else listens on it."""
    from rhi.pools import vllm_command
    from rhi_common.launch_settings import UNAVAILABLE, fingerprint

    code, out = host.run(["docker", "inspect", "--format", INSPECT, CONTAINER], budget.left(COMMAND_SECONDS))
    state = _json(out) if code == 0 else None
    if not isinstance(state, dict) or state.get("running") is not True:
        raise Failed(Step.ENGINE_UNREADY)
    if state.get("image") != inputs.image.config_digest:
        raise Failed(Step.IMAGE_CHANGED if after_warm_up else Step.IMAGE_MISMATCH)
    args = state.get("args")
    launched = args[1:] if isinstance(args, list) and all(isinstance(a, str) for a in args) else None
    if (
        launched is None
        or args[0] != "serve"
        or launched[:1] != [vllm_command.MODEL_FOLDER]
        or "--trust-remote-code" in launched
        or fingerprint(launched) == UNAVAILABLE
        or fingerprint(launched) != inputs.fingerprint
    ):
        raise Failed(Step.FINGERPRINT_CHANGED if after_warm_up else Step.FINGERPRINT_MISMATCH)
    mounts = state.get("mounts")
    wanted = (str(inputs.model), vllm_command.MODEL_FOLDER, False)
    if not isinstance(mounts, list) or [(m.get("Source"), m.get("Destination"), m.get("RW")) for m in mounts] != [
        wanted
    ]:
        raise Failed(Step.MODEL_MOUNT)
    published = {f"{engine_port()}/tcp": [{"HostIp": LOOPBACK, "HostPort": str(engine_port())}]}
    if state.get("ports") != published or state.get("network") == "host":
        raise Failed(Step.ENGINE_EXPOSED)
    if not all(is_loopback(address) for address in host.listeners(engine_port())):
        raise Failed(Step.ENGINE_EXPOSED)


def wait_healthy(host: Host, budget: Budget) -> None:
    while True:
        status, _ = host.get(f"{engine_url()}/health", budget.left(REQUEST_SECONDS))
        if status == 200:
            return
        code, out = host.run(
            ["docker", "inspect", "--format", "{{json .State.Running}}", CONTAINER], budget.left(COMMAND_SECONDS)
        )
        if code != 0 or _json(out) is not True:
            raise Failed(Step.ENGINE_UNREADY)
        host.sleep(budget.left(POLL_SECONDS))


def generated_tokens(host: Host, budget: Budget) -> float | None:
    """The engine's generated-token counter, read on loopback, or None."""
    from prometheus_client.parser import text_string_to_metric_families

    from rhi_common.engine_metrics import VLLM, Quantity, metric_names

    status, body = host.get(f"{engine_url()}/metrics", budget.left(REQUEST_SECONDS))
    budget.left()  # a request cut off at the deadline is the check's timeout
    if status != 200:
        return None
    name = metric_names(VLLM)[Quantity.OUTPUT_TOKENS]
    try:
        families = list(text_string_to_metric_families(body.decode("utf-8", "replace")))
    except (ValueError, TypeError, IndexError):
        return None
    values = [float(s.value) for f in families for s in f.samples if s.name in (name, f"{name}_total")]
    if not values or not all(math.isfinite(value) and value >= 0 for value in values):
        return None  # no counter, or no count: NaN, infinite or negative
    total = math.fsum(values)
    return total if math.isfinite(total) else None


# The contract.


def contract_target(url: str | None, name: str | None) -> tuple[str, str]:
    """The engine the contract runs against: a URL on loopback and a real engine's row, never the mock."""
    from rhi_common.engine_metrics import ENGINES, MOCK

    parts = urllib.parse.urlsplit(url or "")
    try:
        port = parts.port
    except ValueError:
        port = None
    loopback = parts.scheme == "http" and parts.hostname == LOOPBACK and port is not None and parts.path in ("", "/")
    if not url or not loopback or not name or name == MOCK or name not in ENGINES:
        raise Failed(Step.TARGET_REFUSED)
    return url.rstrip("/"), name


def contract_command(python: str = sys.executable) -> list[str]:
    nodes = [f"tests/contract/test_engine_contract.py::{test}" for test in TESTS]
    plugins = ["-p", "no:cacheprovider", "-p", "rhi_contract_outcomes", "--import-mode=importlib"]
    return [python, "-m", "pytest", *plugins, *nodes]


def contract_environment(repo: Path, url: str, name: str, bearer: str) -> dict[str, str]:
    roots = ("services/engine/contract", "services/common", "services/engine/mock", "src")
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": os.pathsep.join(str(repo / root) for root in roots),
        "PYTHONDONTWRITEBYTECODE": "1",
        "RHI_ENGINE_URL": url,
        "RHI_ENGINE_NAME": name,
        "RHI_POOL_SECRET": bearer,
    }


def read_outcomes(data: bytes) -> dict[str, str]:
    """Each test's outcome word, from the plugin's lines; `missing` for a test with none, `error`
    for one with two. Every other line is dropped unread."""
    seen: dict[str, list[str]] = {test: [] for test in TESTS}
    for line in data.decode("ascii", "replace").splitlines():
        words = line.split(" ")
        if len(words) == 2 and words[0] in seen and words[1] in OUTCOMES - {"missing"}:
            seen[words[0]].append(words[1])
    return {test: (said[0] if len(said) == 1 else "missing" if not said else "error") for test, said in seen.items()}


def run_contract(
    host: Host, budget: Budget, url: str | None, name: str | None, bearer: str, repo: Path = REPO
) -> dict[str, str]:
    """The four tests' outcomes against the engine at `url`, refused before pytest for a bad target."""
    target, engine = contract_target(url, name)
    if not bearer:
        raise Failed(Step.TARGET_REFUSED)
    env = contract_environment(repo, target, engine, bearer)
    status, data = host.contract(contract_command(), repo, env, budget.left(CONTRACT_SECONDS))
    outcomes = read_outcomes(data)
    return outcomes if status == 0 else {t: (o if o != "passed" else "error") for t, o in outcomes.items()}


# One check.


@dataclasses.dataclass(frozen=True)
class Start:
    attempt: str
    generation: int
    vm: str
    challenge: str
    deadline: datetime

    @classmethod
    def parse(cls, raw: object) -> Start | None:
        if not isinstance(raw, dict) or set(raw) != {"attempt", "generation", "vm", "challenge", "deadline"}:
            return None
        attempt, generation, vm, challenge, deadline = (
            raw[k] for k in ("attempt", "generation", "vm", "challenge", "deadline")
        )
        if not (
            isinstance(attempt, str) and type(generation) is int and isinstance(vm, str) and isinstance(challenge, str)
        ):
            return None
        if not (VM.fullmatch(vm) and CHALLENGE.fullmatch(challenge) and isinstance(deadline, str)):
            return None
        try:
            moment = datetime.fromisoformat(deadline)
        except ValueError:
            return None
        return cls(attempt, generation, vm, challenge, moment) if moment.tzinfo else None


def run_check(
    host: Host, config: WorkerConfig, start: Start, repo: Path = REPO, cancel: threading.Event | None = None
) -> dict[str, Any]:
    """One check, to its report (unsigned). Its children are stopped whatever happens, and it passes
    only if their containers are confirmed gone before the deadline."""
    from rhi_common.engine_metrics import VLLM

    seconds = (min(start.deadline, config.expires_at) - host.now()).total_seconds()
    budget = Budget(host, seconds, cancel)
    timings: dict[str, int] = {}
    tests = dict.fromkeys(TESTS, "missing")
    step = Step.WORKER_ERROR
    bearer = ""
    try:
        budget.left()
        if (start.attempt, start.generation) != (config.attempt, config.generation):
            raise Failed(Step.TARGET_REFUSED)
        inputs = verify_bundle(config, budget, repo)
        timings["inputs"] = budget.elapsed()
        gpu = check_device(host, budget, inputs.image)
        timings["device"] = budget.elapsed()
        load_image(host, budget, inputs, gpu, config.bundle)
        timings["image"] = budget.elapsed()
        bearer = secrets.token_urlsafe(32)  # this check's alone, discarded at its end
        code, _ = host.run(
            engine_command(inputs, gpu), budget.left(COMMAND_SECONDS), dict.fromkeys(BEARER_NAMES, bearer)
        )
        if code != 0:
            raise Failed(Step.ENGINE_UNREADY)
        wait_healthy(host, budget)
        check_running(host, budget, inputs, after_warm_up=False)
        timings["engine"] = budget.elapsed()
        before = generated_tokens(host, budget)
        tests = run_contract(host, budget, engine_url(), VLLM, bearer, repo)
        timings["contract"] = budget.elapsed()
        if any(outcome != "passed" for outcome in tests.values()):
            raise Failed(Step.CONTRACT_FAILED)
        after = generated_tokens(host, budget)
        if before is None or after is None or not after > before:
            raise Failed(Step.ENGINE_UNUSED)  # the answers did not come from this engine
        check_running(host, budget, inputs, after_warm_up=True)
        check_model(inputs.model, inputs.manifest, budget, Step.MODEL_CHANGED)
        timings["recheck"] = budget.elapsed()
        step = Step.PASSED
    except Failed as failure:
        step = failure.step
    except TimeoutError:
        step = Step.TIMEOUT
    except Exception:  # noqa: BLE001 - whatever went wrong, the check failed, and says nothing more
        step = Step.WORKER_ERROR
    finally:
        bearer = ""
        host.stop_children()
        clean = remove_containers(host, CLEANUP_SECONDS)  # even past the deadline
    if step is Step.PASSED and not clean:
        step = Step.CLEANUP_FAILED
    if step is Step.PASSED and budget.cancel.is_set():
        step = Step.CANCELLED
    if step is Step.PASSED and budget.expired():
        step = Step.TIMEOUT  # it ended past its deadline: no result counts
    timings["end"] = budget.elapsed()
    passed = step is Step.PASSED and all(outcome == "passed" for outcome in tests.values())
    return {
        "attempt": start.attempt,
        "generation": start.generation,
        "vm": start.vm,
        "challenge": start.challenge,
        "passed": passed,
        "step": step.value,
        "tests": tests,
        "timings": timings,
    }


# The report, signed by the worker's ephemeral key and checked by the relay.


def _canonical(report: Mapping[str, Any]) -> bytes:
    return SIGNED + json.dumps(report, sort_keys=True, separators=(",", ":")).encode()


def sign_report(report: Mapping[str, Any], signer: Ed25519PrivateKey) -> bytes:
    signature = base64.b64encode(signer.sign(_canonical(report))).decode()
    return json.dumps({"report": report, "signature": signature}, sort_keys=True).encode()


ENDORSED = b"rhi-trial-worker-key\n"


def _endorsed_bytes(attempt: str, generation: int, key: str) -> bytes:
    return ENDORSED + json.dumps({"attempt": attempt, "generation": generation, "key": key}, sort_keys=True).encode()


def endorse(signer: Ed25519PrivateKey, attempt: str, generation: int, key: str) -> str:
    """The bootstrap key's signature over the worker's public key, for this attempt and generation."""
    return base64.b64encode(signer.sign(_endorsed_bytes(attempt, generation, key))).decode()


def endorsed(public: Ed25519PublicKey, attempt: str, generation: int, key: str, endorsement: object) -> bool:
    """Whether `endorsement` is the bootstrap key's for that worker key, attempt and generation."""
    try:
        public.verify(base64.b64decode(str(endorsement), validate=True), _endorsed_bytes(attempt, generation, key))
    except (InvalidSignature, ValueError):
        return False
    return True


def _well_formed(report: object) -> bool:
    if not isinstance(report, dict) or set(report) != {
        "attempt",
        "generation",
        "vm",
        "challenge",
        "passed",
        "step",
        "tests",
        "timings",
    }:
        return False
    tests, timings, step = report["tests"], report["timings"], report["step"]
    if type(report["passed"]) is not bool or step not in {s.value for s in Step}:
        return False
    if not isinstance(tests, dict) or set(tests) != set(TESTS) or not all(o in OUTCOMES for o in tests.values()):
        return False
    if not isinstance(timings, dict) or not set(timings) <= set(TIMINGS):
        return False
    if not all(type(v) is int and 0 <= v <= TIMING_MAX for v in timings.values()):
        return False
    return report["passed"] == (step == Step.PASSED and all(o == "passed" for o in tests.values()))


def render_detail(report: Mapping[str, Any]) -> str:
    """The report in its own fixed words, for the relay's private record."""
    tests = " ".join(f"{test} {report['tests'][test]}" for test in TESTS)
    timings = " ".join(f"{name} {report['timings'][name]}" for name in TIMINGS if name in report["timings"])
    return f"step {report['step']} {tests} seconds {timings}".strip()


def accept_report(
    data: bytes, key: Ed25519PublicKey, *, attempt: str, generation: int, vm: str, challenge: str
) -> CheckResult | None:
    """The result a report says, only if the bound worker's key signed it for this attempt,
    generation, VM and challenge, in the report's own vocabulary; None otherwise."""
    if len(data) > REPORT_LIMIT:
        return None
    try:
        raw = json.loads(data)
        if not isinstance(raw, dict) or set(raw) != {"report", "signature"} or not isinstance(raw["signature"], str):
            return None
        report = raw["report"]
        if not _well_formed(report):
            return None
        key.verify(base64.b64decode(raw["signature"], validate=True), _canonical(report))
    except (ValueError, TypeError, InvalidSignature):
        return None
    bound = (report["attempt"], report["generation"], report["vm"], report["challenge"]) == (
        attempt,
        generation,
        vm,
        challenge,
    )
    return CheckResult(report["passed"], render_detail(report)) if bound else None


# The bootstrap binding: the worker's key bound to the created VM.

ATTESTED = b"rhi-trial-worker-attestation\n"


def attestation(secret: bytes, *, attempt: str, generation: int, vm: str, key: str) -> str:
    """The binding of the worker's public `key` to one VM of one attempt and generation, keyed
    by the attempt's bootstrap secret, which only the VM and the relay hold."""
    message = ATTESTED + json.dumps([attempt, generation, vm, key], separators=(",", ":")).encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def read_secret(path: Path) -> bytes:
    """A bootstrap secret file: 64 hexadecimal digits, in a file of this user's, mode 0600."""
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("a bootstrap secret must be this user's, mode 0600")
    text = path.read_text(encoding="ascii").strip()
    if not HEX.fullmatch(text):
        raise ValueError("a bootstrap secret is 64 hexadecimal digits")
    return bytes.fromhex(text)


# The worker's service, on its private test-network address.


class Worker:
    """One VM's worker: it answers `ready`, starts its one check on the first valid start and
    keeps its signed report for that start's challenge."""

    def __init__(
        self, config: WorkerConfig, host: Host, signer: Ed25519PrivateKey | None = None, repo: Path = REPO
    ) -> None:
        self.config, self.host, self.repo = config, host, repo
        self.key = signer or Ed25519PrivateKey.generate()  # never written anywhere
        self.bootstrap = load_signer(config.bootstrap) if config.bootstrap is not None else None
        self.start_request: Start | None = None
        self.report: bytes | None = None
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.cancel = threading.Event()  # set once the worker closes: no check runs any further

    def ready(self) -> dict[str, object]:
        """Ready, with its key; where the provider delivered a bootstrap key, that key's
        endorsement of it; and, where the VM is bound by a secret (`WorkerConfig.attestation_key`),
        the VM and that key's attestation. The secret itself is never sent."""
        key = public_text(self.key.public_key())
        said: dict[str, object] = {"ready": True, "key": key}
        if self.bootstrap is not None:
            said["endorsement"] = endorse(self.bootstrap, self.config.attempt, self.config.generation, key)
        if self.config.attestation_key is not None:
            secret = read_secret(self.config.attestation_key)
            c = self.config
            proof = attestation(secret, attempt=c.attempt, generation=c.generation, vm=c.vm, key=key)
            said.update(vm=c.vm, attestation=proof)
        return said

    def start(self, raw: object) -> int:
        start = Start.parse(raw)
        if start is None or (start.attempt, start.generation) != (self.config.attempt, self.config.generation):
            return 400
        if self.config.attestation_key is not None and start.vm != self.config.vm:
            return 400  # a start for another VM than the one this worker is bound to
        with self.lock:
            if self.cancel.is_set():
                return 503
            if self.start_request is not None:
                return 202 if self.start_request == start else 409
            if self.host.now() >= min(start.deadline, self.config.expires_at):
                return 410
            self.start_request = start
            self.thread = threading.Thread(target=self._check, args=(start,), daemon=True)
            self.thread.start()
        return 202

    def _check(self, start: Start) -> None:
        report = run_check(self.host, self.config, start, self.repo, self.cancel)
        with self.lock:
            self.report = sign_report(report, self.key)

    def result(self, challenge: str) -> bytes | None:
        with self.lock:
            if self.start_request is None or self.start_request.challenge != challenge:
                return None
            return self.report

    def close(self) -> None:
        """Cancel the check, stop its children, wait for its own cleanup, then remove the containers."""
        with self.lock:
            self.cancel.set()  # no start from now on, and no step of the running check
            thread = self.thread
        self.host.stop_children()
        if thread is not None:
            thread.join(CLOSE_SECONDS)
        self.host.stop_children()
        remove_containers(self.host, CLEANUP_SECONDS)


def listen_address(text: str) -> str:
    """A private address of the test network: never a wildcard, loopback or public one."""
    address = ipaddress.ip_address(text)
    if address.is_unspecified or address.is_loopback or address.is_multicast or not address.is_private:
        raise ValueError("the worker listens on its private test-network address only")
    return str(address)


def make_server(worker: Worker, address: str, port: int) -> http.server.ThreadingHTTPServer:
    host = listen_address(address)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def _answer(self, status: int, body: bytes = b"") -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parts = urllib.parse.urlsplit(self.path)
            if parts.path == "/ready":
                return self._answer(200, json.dumps(worker.ready()).encode())
            if parts.path == "/result":
                challenge = urllib.parse.parse_qs(parts.query).get("challenge", [""])[0]
                report = worker.result(challenge)
                return self._answer(200, report) if report is not None else self._answer(204)
            return self._answer(404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if self.path != "/check" or not 0 < length <= REPORT_LIMIT:
                return self._answer(400)
            return self._answer(worker.start(_json(self.rfile.read(length).decode("utf-8", "replace"))))

    return http.server.ThreadingHTTPServer((host, port), Handler)


# The relay's end of the worker channel.


class Binding(NamedTuple):
    """How the relay reaches one created VM's worker, and the key the provider bound to it."""

    url: str  # http://<private address>:<port>
    key: Ed25519PublicKey


def worker_url(url: str) -> str | None:
    """The worker's base URL, if `url` is `http://<private address>:<port>` and nothing more; else None."""
    parts = urllib.parse.urlsplit(url)
    try:
        port, address = parts.port, listen_address(parts.hostname or "")
    except ValueError:
        return None
    if parts.scheme != "http" or port is None or parts.username is not None or parts.password is not None:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    return f"http://[{address}]:{port}" if ":" in address else f"http://{address}:{port}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer of its own: the relay follows none out of the worker's endpoint."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs


def _request(method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(REPORT_LIMIT + 1)
    except urllib.error.HTTPError as error:
        return error.code, b""
    except (OSError, ValueError):
        return 0, b""


class RemoteWorker:
    """`controller.WorkerChannel` over the test network. `locate` is the provider module's: the
    worker's private URL and the public key its bootstrap channel bound to that VM and generation,
    or None. Nothing is sent to a URL that is not a private address of the test network. A report
    counts only under that key, for the challenge drawn here and kept in `state` (a private folder)
    before the start is sent."""

    def __init__(
        self,
        locate: Callable[[Resource], Binding | None],
        *,
        generation: int,
        state: Path,
        request: Callable[[str, str, bytes | None, float], tuple[int, bytes]] = _request,
    ) -> None:
        self.locate, self.generation, self.request = locate, generation, request
        self.state = ensure_private(state) / "worker-challenge.json"

    def _locate(self, resource: Resource) -> Binding | None:
        binding = self.locate(resource)
        url = worker_url(binding.url) if binding is not None else None
        return Binding(url, binding.key) if binding is not None and url is not None else None

    def _challenges(self) -> dict[str, str]:
        return json.loads(self.state.read_text(encoding="utf-8")) if self.state.exists() else {}

    def ready(self, resource: Resource) -> bool:
        binding = self._locate(resource)
        if binding is None:
            return False
        status, body = self.request("GET", f"{binding.url}/ready", None, REQUEST_SECONDS)
        said = _json(body.decode("utf-8", "replace")) if status == 200 else None
        return isinstance(said, dict) and said.get("ready") is True and said.get("key") == public_text(binding.key)

    def check(self, resource: Resource, deadline: datetime) -> None:
        binding = self._locate(resource)
        if binding is None:
            return
        challenges = self._challenges()
        challenge = challenges.setdefault(resource.ident, secrets.token_urlsafe(32))
        _write_whole(self.state, json.dumps(challenges))
        body = {
            "attempt": resource.attempt,
            "generation": self.generation,
            "vm": resource.ident,
            "challenge": challenge,
            "deadline": deadline.isoformat(),
        }
        self.request("POST", f"{binding.url}/check", json.dumps(body).encode(), REQUEST_SECONDS)

    def result(self, resource: Resource) -> CheckResult | None:
        binding = self._locate(resource)
        challenge = self._challenges().get(resource.ident)
        if binding is None or challenge is None:
            return None
        query = urllib.parse.urlencode({"challenge": challenge})
        status, body = self.request("GET", f"{binding.url}/result?{query}", None, REQUEST_SECONDS)
        if status != 200:
            return None
        return accept_report(
            body,
            binding.key,
            attempt=resource.attempt,
            generation=self.generation,
            vm=resource.ident,
            challenge=challenge,
        )


# The command line.

USAGE = (
    "usage: python -m tools.provider_trials.worker "
    "{config --plan PLAN --bundle-sha256 HEX | bundle image ARCHIVE | bundle index ROOT | "
    "bundle verify ROOT --config FILE | "
    "serve --config FILE --listen ADDRESS}"
)


def serve(config: WorkerConfig, address: str, host: Host) -> int:
    worker = Worker(config, host)
    server = make_server(worker, address, config.port)
    server.timeout = 1

    def stop(signum: int, frame: object) -> None:
        del signum, frame
        raise SystemExit(1)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"rhi-trial-worker key {public_text(worker.key.public_key())}", flush=True)
    try:
        while host.now() < config.expires_at:
            server.handle_request()
    finally:
        worker.close()
        server.server_close()
    return 0


def write_index(root: Path) -> str:
    """Write the bundle's index of its archives and model files; the index's own SHA-256."""
    names = [IMAGE_ARCHIVE, RUNTIME_ARCHIVE, *(f"{MODEL}/{name}" for name, _ in _files(root / MODEL))]
    lines = [f"{sha256_file(root / name)}  {name}\n" for name in names]
    data = "".join(lines).encode()
    (root / INDEX).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def main(argv: Sequence[str], host: Host | None = None, repo: Path = REPO) -> int:
    host = host or SystemHost()
    match list(argv):
        case ["config", "--plan", plan_file, "--bundle-sha256", digest]:
            plan, _ = plans.load(Path(plan_file))
            if plan is None:
                print("error plan-invalid plan", file=sys.stderr)
                return 2
            print(render_config(config_from_plan(plan, digest)), end="")
            return 0
        case ["bundle", "image", archive]:
            try:
                add_loader_manifest(Path(archive))
            except Failed as failure:
                print(f"bundle {failure.step.value}")
                return 1
            print("bundle image loadable")
            return 0
        case ["bundle", "index", root]:
            print(f"bundle {write_index(Path(root))}")
            return 0
        case ["bundle", "verify", root, "--config", file]:
            config = dataclasses.replace(load_config(Path(file)), bundle=Path(root))
            try:
                verify_bundle(config, Budget(host, (config.expires_at - host.now()).total_seconds()), repo)
            except Failed as failure:
                print(f"bundle {failure.step.value}")
                return 1
            except TimeoutError:
                print(f"bundle {Step.TIMEOUT.value}")
                return 1
            print("bundle verified")
            return 0
        case ["serve", "--config", file, "--listen", address]:
            return serve(load_config(Path(file)), address, host)
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
