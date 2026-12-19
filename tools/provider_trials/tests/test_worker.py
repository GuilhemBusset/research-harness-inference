"""The worker's synthetic check passes only on the verified engine, on the one whole card, and its
report counts only when the bound VM signed it for this attempt and challenge. No GPU, container
runtime or network: a fake host answers for the VM."""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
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
GPU_ROW = f"{GPU_NAME}, {UUID}, 97887, 580.95.05, Disabled, Pass-Through"


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def oci_archive(path: Path, *, cuda: str = "12.9.1", corrupt: bool = False) -> tuple[str, str]:
    """A small OCI image archive: its manifest's digest and its config's."""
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
    return _digest(manifest), _digest(config)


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
    shutil.copy(worker.REPO / worker.POOL_CONFIG, repo / worker.POOL_CONFIG)
    (root / "model").mkdir(parents=True)
    files = {"config.json": b'{"model_type": "qwen3"}', "model.safetensors": b"weights" * 100}
    for name, data in files.items():
        (root / "model" / name).write_bytes(data)
    entries = [{"path": n, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in files.items()]
    manifest = {"repository": "Qwen/Qwen3.8-27B-FP8", "revision": REVISION, "files": entries}
    (repo / "models" / "manifests" / "coursework.json").write_text(json.dumps(manifest))
    image_digest, config_digest = oci_archive(root / worker.IMAGE_ARCHIVE)
    (root / worker.RUNTIME_ARCHIVE).write_bytes(b"the repository and its locked environment")
    config = worker.WorkerConfig("attempt-0001", 1, image_digest, REVISION, NOW + timedelta(hours=2), "0" * 64, root)
    found = Site(root, repo, config, config_digest)
    found.reindex()
    return found


class FakeHost:
    """The VM: its GPU, its container runtime, the engine's loopback port and the contract's child."""

    def __init__(self, site: Site) -> None:
        self.site, self.clock = site, 0.0
        self.gpus, self.cuda, self.probe = [GPU_ROW], "13.0", UUID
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
            case ["nvidia-smi"]:
                return 0, f"| NVIDIA-SMI 580.95.05   Driver Version: 580.95.05   CUDA Version: {self.cuda} |"
            case ["nvidia-smi", *_]:
                return 0, "\n".join(self.gpus)
            case ["docker", "version", *_] | ["docker", "load", *_]:
                return 0, CANARY
            case ["docker", "image", "inspect", *_]:
                return 0, json.dumps(self.image_id)
            case ["docker", "run", "--rm", *_]:
                return 0, self.probe
            case ["docker", "run", "--detach", *_]:
                self.engine, self.secret_env = argv, dict(secret_env or {})
                return 0, "a-container"
            case ["docker", "rm", "--force", worker.CONTAINER]:
                self.removed += 1
                return 0, ""
            case ["docker", "inspect", "--format", worker.INSPECT, worker.CONTAINER]:
                return 0, json.dumps(self._state())
            case ["docker", "inspect", *_]:
                return 0, json.dumps(self._state()["running"])
        raise AssertionError(f"an unexpected command {argv[:3]}")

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
    assert host.removed >= 1 and host.stopped >= 1  # the engine's container and every child, on every exit
    if host.engine is not None:
        assert host.calls[-1] == ["docker", "rm", "--force", worker.CONTAINER]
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
    "vgpu": ({"gpus": [GPU_ROW.replace("Pass-Through", "VGPU")]}, Step.DEVICE_MISMATCH),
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
}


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
        assert check(site, late, deadline=deadline)["step"] == Step.TIMEOUT.value and late.calls[:-1] == []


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


@pytest.mark.parametrize("case", [*OUTCOME_CASES, "pytest-failed", "engine-unused"])
def test_only_four_passed_tests_on_the_live_engine_pass(site: Site, case: str) -> None:
    host = FakeHost(site)
    host.outcomes = OUTCOME_CASES.get(case, ALL_PASSED) + CANARY.encode()
    if case == "pytest-failed":
        host.contract_status = 1
    if case == "engine-unused":  # every test passed against something that is not this engine
        host.tokens = [10.0, 10.0]
    report = check(site, host)
    assert report["passed"] is False
    assert report["step"] == (Step.ENGINE_UNUSED if case == "engine-unused" else Step.CONTRACT_FAILED).value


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
        outcomes = worker.run_contract(host, worker.Budget(host, 300), url, "vllm", secret)
    finally:
        mock.kill()
        mock.wait()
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

    # On SIGTERM or SIGINT, `serve` closes the worker: its children are stopped and the engine removed.
    stopped = bound_host.stopped
    bound.close()
    assert bound_host.stopped == stopped + 1 and bound_host.calls[-1] == ["docker", "rm", "--force", worker.CONTAINER]


def test_the_worker_listens_on_its_private_address_only() -> None:
    for address in ("0.0.0.0", "::", "127.0.0.1", "::1", "8.8.8.8"):
        with pytest.raises(ValueError, match="private"):
            worker.listen_address(address)
    assert worker.listen_address("10.0.0.5") == "10.0.0.5"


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
