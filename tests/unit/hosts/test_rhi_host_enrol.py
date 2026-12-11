"""`rhi-host-enrol` (services/hosts/image/rhi_host_enrol.py; docs/design/agent-hosts.md, sections 4.3
and 5.1): a host makes its own inference key, and prints the key's hash and its SSH public host key.

The script is loaded by its path, which is no package, and run with a temporary home and a
temporary SSH host key. A host holds no `rhi_common`: the shared module is imported here, and the
script's keys and hashes are held to it. Every key is made at each run.
"""

from __future__ import annotations

import ast
import base64
import importlib.util
import io
import json
import re
import secrets
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import keyring.backends.fail
import pytest

from rhi_cli import harness, harness_switch, store
from rhi_cli import main as cli
from rhi_common.keys import generate_key, is_valid_key, key_hash

REPO = Path(__file__).resolve().parents[3]
PROGRAM = REPO / "services" / "hosts" / "image" / "rhi_host_enrol.py"
ADDRESS = "https://example.com"
# The comment that ends the file of a host key names the machine, in whatever letters it likes.
COMMENT = "root@hôte.example.com"


def load() -> Any:
    spec = importlib.util.spec_from_file_location("rhi_host_enrol", PROGRAM)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes
    return module


enrol = load()


class MemoryKeychain(keyring.backend.KeyringBackend):
    """A keychain that keyring recommends, which `rhi login` would put the key in."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.entries[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.entries.pop((service, username), None)


def public_key(kind: str = "ssh-ed25519", size: int = 32) -> str:
    """The type and base64 body of a public key as OpenSSH writes one, with a random key of `size` bytes."""
    blob = len(kind).to_bytes(4) + kind.encode() + size.to_bytes(4) + secrets.token_bytes(size)
    return f"{kind} {base64.b64encode(blob).decode()}"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A home that holds nothing, on a machine with a keychain."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    for name in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)
    before = keyring.get_keyring()
    keyring.set_keyring(MemoryKeychain())
    yield folder
    keyring.set_keyring(before)


@pytest.fixture(autouse=True)
def host_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The host's SSH public host key, in the file the script reads: its type and body."""
    key = public_key()
    file = tmp_path / "ssh_host_ed25519_key.pub"
    file.write_text(f"{key} {COMMENT}\n", encoding="utf-8")
    monkeypatch.setattr(enrol, "HOST_KEY_FILE", file)
    return key


def held(home: Path) -> dict[str, tuple[bytes | None, int, int, int]]:
    """Every file and folder under the home: its content, its mode, and which file it is since when."""
    found = {}
    for path in sorted(home.rglob("*")):
        status = path.lstat()
        content = path.read_bytes() if path.is_file() else None
        found[str(path.relative_to(home))] = (content, status.st_mode, status.st_ino, status.st_mtime_ns)
    return found


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_script_imports_the_standard_library_and_the_clis_package_only() -> None:
    imported = set()
    for node in ast.walk(ast.parse(PROGRAM.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            assert node.module is not None
            imported.add(node.module.split(".")[0])
    assert "rhi_cli" in imported
    assert imported - {"rhi_cli"} <= sys.stdlib_module_names


def test_a_key_it_makes_is_one_the_gateway_accepts_and_hashes_the_same() -> None:
    for _ in range(200):
        key = enrol.make_key()
        assert is_valid_key(key)
        assert enrol.hash_of(key) == key_hash(key)
    # Its own check of a key file's content is the shared one.
    key = generate_key()
    other = "0" if key[-1] != "0" else "1"
    for candidate in (
        key,
        key[:-1] + other,
        key[:-1],
        key + "0",
        key + "\n",
        " " + key,
        key.replace("rhi_", "sk_"),
        "",
    ):
        assert enrol.is_well_formed(candidate) == is_valid_key(candidate)


def test_a_first_run_makes_the_key_and_prints_its_hash_and_the_host_key(
    home: Path, host_key: str, capfd: pytest.CaptureFixture[str]
) -> None:
    assert enrol.main([ADDRESS + "/"]) == 0
    printed = capfd.readouterr()

    folder = home / ".config" / "rhi"
    key = (folder / "key").read_text(encoding="utf-8")
    assert is_valid_key(key)
    # Two lines and nothing else, about the files or anything: the hash, and the key without its comment.
    assert printed.out == f"{key_hash(key)}\n{host_key}\n"
    assert re.fullmatch(r"[0-9a-f]{64}", printed.out.splitlines()[0])
    assert key not in printed.out + printed.err
    # The key file alone holds the key: no harness's file does.
    holding = [name for name, (content, *_) in held(home).items() if content is not None and key.encode() in content]
    assert holding == [".config/rhi/key"]

    # In the file, which its owner alone can read, and in no keychain.
    assert mode(folder / "key") == 0o600
    assert mode(folder) == 0o700
    assert keyring.get_password(store.SERVICE, store.USERNAME) is None
    # The address, as `rhi login --endpoint` stores it.
    assert store.load_config().endpoint == ADDRESS

    # What a harness's key helper runs.
    assert cli.main(["token"]) == 0
    assert capfd.readouterr().out == key + "\n"


def test_the_key_goes_into_a_folder_its_owner_alone_can_open_and_the_installation_is_kept(home: Path) -> None:
    # The CLI's folder, as an earlier command of this user may have left it.
    folder = home / ".config" / "rhi"
    folder.mkdir(parents=True, mode=0o755)
    folder.chmod(0o755)
    installation = secrets.token_urlsafe(32)
    store.save_config(store.Config(endpoint="https://other.example.com", installation=installation))

    assert enrol.main([ADDRESS]) == 0
    assert mode(folder) == 0o700
    assert mode(folder / "key") == 0o600
    assert store.load_config() == store.Config(endpoint=ADDRESS, installation=installation)


def test_claude_code_is_pointed_at_the_endpoint_and_codex_is_given_no_profile(home: Path) -> None:
    settings = harness.claude_code_settings()
    assert settings == home / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"theme": "dark", "env": {"EDITOR": "vi"}}), encoding="utf-8")

    assert enrol.main([ADDRESS]) == 0
    written = json.loads(settings.read_text(encoding="utf-8"))
    assert written["apiKeyHelper"] == "rhi token"
    assert written["env"]["ANTHROPIC_BASE_URL"] == ADDRESS
    # What the user set stays, and the file is what `rhi login` leaves: there is nothing to change.
    assert (written["theme"], written["env"]["EDITOR"]) == ("dark", "vi")
    assert harness.configure_claude_code(ADDRESS) is None
    assert not harness.codex_profile().parent.exists()


def test_it_leaves_the_files_that_the_clis_own_writers_leave(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def files(folder: Path) -> dict[str, tuple[bytes | None, int]]:
        return {name: (content, kind_and_mode) for name, (content, kind_and_mode, *_) in held(folder).items()}

    assert enrol.main([ADDRESS]) == 0
    left = files(home)
    key, _ = left[".config/rhi/key"]
    assert key is not None
    assert left.pop(f".config/rhi/{enrol.LOCK_FILE}") == (b"", stat.S_IFREG | 0o600)

    # What `rhi login` writes with the same address and key, on a machine with no keychain, then
    # `rhi harness on` for OpenCode and Pi; and no Codex profile.
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("HOME", str(other))
    keyring.set_keyring(keyring.backends.fail.Keyring())
    harness.configure_claude_code(ADDRESS)
    store.save_config(store.Config(endpoint=ADDRESS))
    store.save_key(key.decode())
    for name in ("opencode", "pi"):
        harness_switch.switch("on", name, out=io.StringIO())
    assert harness.opencode_config().exists()
    assert harness.pi_models().exists()
    assert files(other) == left


def test_settings_of_claude_code_kept_as_a_link_with_a_mode_of_their_own_stay_so(home: Path) -> None:
    kept = home / "dotfiles" / "claude.json"
    kept.parent.mkdir()
    kept.write_text('{"theme": "dark"}', encoding="utf-8")
    kept.chmod(0o640)
    file = kept.stat().st_ino
    settings = harness.claude_code_settings()
    settings.parent.mkdir()
    settings.symlink_to(kept)

    assert enrol.main([ADDRESS]) == 0
    assert settings.is_symlink()
    assert (kept.stat().st_ino, mode(kept)) == (file, 0o640)
    written = json.loads(kept.read_text(encoding="utf-8"))
    assert (written["theme"], written["env"]["ANTHROPIC_BASE_URL"]) == ("dark", ADDRESS)


@pytest.mark.parametrize("name", ["key", "config.json"])
def test_the_clis_writers_still_refuse_a_key_file_or_a_configuration_that_is_a_link(name: str, home: Path) -> None:
    # The store's writers are the ones `rhi login` has: none follows a link or puts a file in its place.
    keyring.set_keyring(keyring.backends.fail.Keyring())
    folder = home / ".config" / "rhi"
    folder.mkdir(parents=True, mode=0o700)
    kept = home / f"kept-{name}"
    kept.write_text("{}", encoding="utf-8")
    kept.chmod(0o600)
    (folder / name).symlink_to(kept)
    before = held(home)

    key = generate_key()
    writes = {
        "key": (lambda: store.save_key_file(key), lambda: store.save_key(key)),
        "config.json": (lambda: store.save_config(store.Config(endpoint=ADDRESS)),),
    }
    for write in writes[name]:
        with pytest.raises(OSError):
            write()
    assert held(home) == before
    # And a run finds a file it cannot read as this user's own: it is refused, and the link stays.
    assert enrol.main([ADDRESS]) != 0
    assert held(home)[f".config/rhi/{name}"] == before[f".config/rhi/{name}"]
    assert kept.read_text(encoding="utf-8") == "{}"


# A run of the script as a process, in which another writer makes Claude Code's settings, with what
# the run is about to write, just before the run opens them to write them.
OVERTAKEN = """
import os, runpy, sys
from pathlib import Path
main = runpy.run_path(sys.argv[1])["main"]
main.__globals__["HOST_KEY_FILE"] = Path(sys.argv[2])
settings, wanted, appeared = Path(sys.argv[3]), Path(sys.argv[4]).read_bytes(), []
def appear(event, arguments):
    if event == "open" and not appeared and arguments[0] == str(settings):
        if arguments[2] & (os.O_WRONLY | os.O_RDWR):
            appeared.append(True)
            settings.write_bytes(wanted)
sys.addaudithook(appear)
status = main(sys.argv[5:])
sys.exit(status if appeared else 70)
"""


def test_the_lock_is_the_only_guard_settings_another_process_writes_meanwhile_do_not_refuse_the_run(
    home: Path, host_key: str, tmp_path: Path
) -> None:
    settings, wanted = harness.claude_code_settings(), tmp_path / "wanted.json"
    harness.configure_claude_code(ADDRESS)
    settings.rename(wanted)

    command = [sys.executable, "-c", OVERTAKEN, str(PROGRAM), str(enrol.HOST_KEY_FILE), str(settings), str(wanted)]
    environment = {"HOME": str(home), "PYTHONPATH": str(REPO / "client"), "PYTHONDONTWRITEBYTECODE": "1"}
    ended = subprocess.run(
        [*command, ADDRESS], env=environment, capture_output=True, text=True, timeout=60, check=False
    )
    assert ended.returncode == 0, ended.stderr
    key = (home / ".config" / "rhi" / "key").read_text(encoding="utf-8")
    assert ended.stdout == f"{key_hash(key)}\n{host_key}\n"
    assert settings.read_bytes() == wanted.read_bytes()


def test_a_second_run_writes_no_file_and_prints_the_same(home: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert enrol.main([ADDRESS]) == 0
    first, files = capfd.readouterr(), held(home)
    assert enrol.main([ADDRESS]) == 0
    second = capfd.readouterr()
    assert second.out == first.out
    assert len(second.out.splitlines()) == 2
    assert held(home) == files


# A run of the script as a process, with the SSH host key of the test. It makes the file `reached`
# and waits for the file `go` at two places, both under the lock: before it stores the address,
# which it does after it wrote Claude Code's settings, and before it says on standard error why it
# is refused.
PROCESS = """
import runpy, sys, time
from pathlib import Path
from rhi_cli import store
main = runpy.run_path(sys.argv[1])["main"]
main.__globals__["HOST_KEY_FILE"] = Path(sys.argv[2])
reached, go, save_config, stderr = Path(sys.argv[3]), Path(sys.argv[4]), store.save_config, sys.stderr
def told():
    reached.touch()
    while not go.exists():
        time.sleep(0.01)
def save_when_told(config):
    told()
    save_config(config)
class SaysWhenTold:
    def write(self, text):
        told()
        return stderr.write(text)
    def flush(self):
        stderr.flush()
store.save_config = save_when_told
sys.stderr = SaysWhenTold()
sys.exit(main(sys.argv[5:]))
"""


def test_a_run_started_while_another_holds_the_lock_waits_until_that_one_exits(
    home: Path, host_key: str, tmp_path: Path
) -> None:
    command = [sys.executable, "-c", PROCESS, str(PROGRAM), str(enrol.HOST_KEY_FILE)]
    environment = {"HOME": str(home), "PYTHONPATH": str(REPO / "client"), "PYTHONDONTWRITEBYTECODE": "1"}
    options: dict[str, Any] = {"env": environment, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
    reached, go, other_reached = tmp_path / "reached", tmp_path / "go", tmp_path / "other-reached"
    other_address = "https://other.example.com"

    def claude_code_address() -> str:
        return json.loads(harness.claude_code_settings().read_text(encoding="utf-8"))["env"]["ANTHROPIC_BASE_URL"]

    runs = [subprocess.Popen([*command, str(reached), str(go), ADDRESS], **options)]
    try:
        # The first run holds the lock, between its two writes of the address.
        deadline = time.monotonic() + 60
        while not reached.exists():
            assert runs[0].poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.01)
        # A second run, with another address and nothing to wait for but the first: it would end
        # in that time, and has not got as far as the first.
        runs.append(subprocess.Popen([*command, str(other_reached), str(PROGRAM), other_address], **options))
        with pytest.raises(subprocess.TimeoutExpired):
            runs[1].wait(timeout=2)
        assert not other_reached.exists()
        assert claude_code_address() == ADDRESS
        go.touch()
        (first_out, first_err), (second_out, second_err) = (run.communicate(timeout=60) for run in runs)
    finally:
        for run in runs:
            run.kill()
            run.wait()
    assert [run.returncode for run in runs] == [0, 0], first_err + second_err
    # One key, which both runs print the hash of and neither prints.
    key = (home / ".config" / "rhi" / "key").read_text(encoding="utf-8")
    assert first_out == second_out == f"{key_hash(key)}\n{host_key}\n"
    assert key not in first_err + second_err
    # The second run did all of its work after the first: the CLI and Claude Code hold its address.
    assert store.load_config().endpoint == claude_code_address() == other_address


def test_a_refused_run_holds_the_lock_until_it_has_said_why(home: Path, host_key: str, tmp_path: Path) -> None:
    command = [sys.executable, "-c", PROCESS, str(PROGRAM), str(enrol.HOST_KEY_FILE)]
    environment = {"HOME": str(home), "PYTHONPATH": str(REPO / "client"), "PYTHONDONTWRITEBYTECODE": "1"}
    options: dict[str, Any] = {"env": environment, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
    reached, go = tmp_path / "reached", tmp_path / "go"
    host_key_file = enrol.HOST_KEY_FILE.read_bytes()
    enrol.HOST_KEY_FILE.unlink()

    runs = [subprocess.Popen([*command, str(reached), str(go), ADDRESS], **options)]
    try:
        # The first run found no SSH host key and is about to say so.
        deadline = time.monotonic() + 60
        while not reached.exists():
            assert runs[0].poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.01)
        # A second run, which nothing but the first holds back now that the host key is there.
        enrol.HOST_KEY_FILE.write_bytes(host_key_file)
        runs.append(subprocess.Popen([*command, str(tmp_path / "unused"), str(PROGRAM), ADDRESS], **options))
        with pytest.raises(subprocess.TimeoutExpired):
            runs[1].wait(timeout=2)
        assert not (home / ".config" / "rhi" / "key").exists()
        go.touch()
        (first_out, first_err), (second_out, second_err) = (run.communicate(timeout=60) for run in runs)
    finally:
        for run in runs:
            run.kill()
            run.wait()
    assert [run.returncode for run in runs] == [1, 0], first_err + second_err
    key = (home / ".config" / "rhi" / "key").read_text(encoding="utf-8")
    assert (first_out, second_out) == ("", f"{key_hash(key)}\n{host_key}\n")


# The host key file's content, for a refused run: a good key unless the case is about it.
GOOD = "good"


@pytest.mark.parametrize(
    ("arguments", "host_key_text", "key_file", "settings"),
    [
        pytest.param((), GOOD, "{key}", None, id="no address"),
        pytest.param((), GOOD, None, None, id="no address, and no key yet"),
        pytest.param((ADDRESS, ADDRESS), GOOD, "{key}", None, id="two arguments"),
        pytest.param(("http://example.com",), GOOD, "{key}", None, id="an address that is not https"),
        pytest.param((ADDRESS + "/?pool=other",), GOOD, None, None, id="an address with a query"),
        pytest.param(
            ("https://[{key}]",), GOOD, "{key}", None, id="an address that cannot be split, with the key in it"
        ),
        pytest.param((ADDRESS,), None, "{key}", None, id="no host key"),
        pytest.param((ADDRESS,), None, None, None, id="no host key, and no key yet"),
        pytest.param((ADDRESS,), public_key("ssh-rsa", 256), "{key}", None, id="a host key of another type"),
        pytest.param((ADDRESS,), "ssh-ed25519 AAAA", None, None, id="a host key cut short"),
        pytest.param((ADDRESS,), public_key().replace(" ", "\n"), None, None, id="a host key on two lines"),
        pytest.param((ADDRESS,), public_key() + "\n" + public_key(), None, None, id="two host keys"),
        pytest.param((ADDRESS,), GOOD, "not a key", None, id="a key file that holds no key"),
        pytest.param((ADDRESS,), GOOD, "{key}\n", None, id="a key file that holds a key and a line end"),
        pytest.param((ADDRESS,), GOOD, "{key}", "{", id="settings of Claude Code that are not JSON"),
        pytest.param((ADDRESS,), GOOD, None, "{", id="settings of Claude Code that are not JSON, and no key yet"),
    ],
)
def test_a_refused_run_prints_nothing_and_leaves_the_key_file_as_it_was(
    arguments: tuple[str, ...],
    host_key_text: str | None,
    key_file: str | None,
    settings: str | None,
    home: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    if host_key_text is None:
        enrol.HOST_KEY_FILE.unlink()
    elif host_key_text != GOOD:
        enrol.HOST_KEY_FILE.write_text(f"{host_key_text} {COMMENT}\n", encoding="utf-8")
    key, file = generate_key(), home / ".config" / "rhi" / "key"
    if key_file is not None:
        file.parent.mkdir(parents=True, mode=0o700)
        file.write_text(key_file.format(key=key), encoding="utf-8")
        file.chmod(0o600)
    if settings is not None:
        harness.claude_code_settings().parent.mkdir()
        harness.claude_code_settings().write_text(settings, encoding="utf-8")
    before = held(home).get(".config/rhi/key")

    assert enrol.main([argument.format(key=key) for argument in arguments]) != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    # The key the file held, whole or with something after it, is in neither stream.
    assert key not in printed.err
    # The key file is as it was: not there, or the same file with what it held.
    assert (before is None) == (key_file is None)
    assert held(home).get(".config/rhi/key") == before


@pytest.mark.parametrize("file", [harness.opencode_config, harness.pi_models], ids=["OpenCode", "Pi"])
@pytest.mark.parametrize("broken", ["not JSON", "a folder"])
def test_a_run_that_cannot_write_a_harnesss_entries_prints_nothing_and_makes_no_key(
    file: Any, broken: str, home: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    path: Path = file()
    path.parent.mkdir(parents=True)
    if broken == "a folder":
        path.mkdir()
    else:
        path.write_text("{", encoding="utf-8")

    assert enrol.main([ADDRESS]) == 1
    printed = capfd.readouterr()
    assert printed.out == ""
    assert ADDRESS not in printed.err
    assert not (home / ".config" / "rhi" / "key").exists()


def test_a_key_file_that_others_can_read_is_refused_and_left(home: Path, capfd: pytest.CaptureFixture[str]) -> None:
    key, file = generate_key(), home / ".config" / "rhi" / "key"
    file.parent.mkdir(parents=True, mode=0o700)
    file.write_text(key, encoding="utf-8")
    file.chmod(0o644)
    before = held(home)[".config/rhi/key"]

    assert enrol.main([ADDRESS]) != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    assert key not in printed.err
    assert held(home)[".config/rhi/key"] == before


def test_the_program_itself_exits_with_a_failure_and_prints_nothing_when_refused(home: Path) -> None:
    # As the command runs it: the file, on an interpreter that holds the CLI's package.
    environment = {"HOME": str(home), "PYTHONPATH": str(REPO / "client"), "PYTHONDONTWRITEBYTECODE": "1"}
    ended = subprocess.run(
        [sys.executable, str(PROGRAM)], env=environment, capture_output=True, text=True, timeout=60, check=False
    )
    assert ended.returncode == 1, ended.stderr
    assert ended.stdout == ""
    assert held(home) == {}
