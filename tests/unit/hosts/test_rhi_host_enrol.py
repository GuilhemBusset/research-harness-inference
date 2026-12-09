"""`rhi-host-enrol` (services/hosts/image/rhi_host_enrol.py; docs/design/agent-hosts.md, sections 4.3
and 5.1): a host makes its own inference key, and prints the key's hash and its SSH public host key.

The script is loaded by its path, which is no package, and run with a temporary home and a
temporary SSH host key. A host holds no `rhi_common`: the shared module is imported here, and the
script's keys and hashes are held to it. Every key is made at each run.
"""

from __future__ import annotations

import ast
import base64
import contextlib
import importlib.util
import json
import os
import re
import resource
import secrets
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import pytest

from rhi_cli import files, harness, store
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
    for name in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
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


def test_a_second_run_writes_no_file_and_prints_the_same(home: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert enrol.main([ADDRESS]) == 0
    first, files = capfd.readouterr(), held(home)
    assert enrol.main([ADDRESS]) == 0
    second = capfd.readouterr()
    assert second.out == first.out
    assert len(second.out.splitlines()) == 2
    assert held(home) == files


def test_of_two_runs_at_once_the_first_key_stored_is_kept_and_both_print_its_hash(
    home: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    file, create, others = home / ".config" / "rhi" / "key", store.create_key_file, []

    def create_after_another_run(key: str) -> bool:
        # Another run does all of its work between this run's look at the key file and its making of it.
        if not others:
            others.append(None)
            others.append(enrol.main([ADDRESS]))
        return create(key)

    monkeypatch.setattr(store, "create_key_file", create_after_another_run)
    assert enrol.main([ADDRESS]) == 0
    assert others == [None, 0]
    other, this = capfd.readouterr().out.splitlines(keepends=True)[::2]
    assert this == other == key_hash(file.read_text(encoding="utf-8")) + "\n"


# The script as a process, with the SSH host key of the test. `CUT_SHORT` is one that may write 16
# bytes to a file and no more, as on a disk that fills: every write of a key, of the configuration
# or of the settings stops short.
PROCESS = """
import runpy, sys
from pathlib import Path
main = runpy.run_path(sys.argv[1])["main"]
main.__globals__["HOST_KEY_FILE"] = Path(sys.argv[2])
sys.exit(main(sys.argv[3:]))
"""
CUT_SHORT = f"""
import resource
resource.setrlimit(resource.RLIMIT_FSIZE, (16, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
{PROCESS}"""


def process(home: Path, program: str = PROCESS) -> tuple[list[str], dict[str, str]]:
    """The command of a run of the script with that home and the address, and its environment."""
    environment = {"HOME": str(home), "PYTHONPATH": str(REPO / "client"), "PYTHONDONTWRITEBYTECODE": "1"}
    return [sys.executable, "-c", program, str(PROGRAM), str(enrol.HOST_KEY_FILE), ADDRESS], environment


@pytest.mark.parametrize("meanwhile", ["before this run writes the settings", "while it puts back what it wrote over"])
def test_a_run_that_fails_leaves_the_settings_of_a_run_that_enrols_meanwhile(
    meanwhile: str, home: Path, host_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Settings kept under two names are written into, and a write into them that cannot finish
    # puts back what it wrote over.
    settings, other_name = harness.claude_code_settings(), home / "kept"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"theme": "dark"}, indent=2) + "\n", encoding="utf-8")
    os.link(settings, other_name)
    command, environment = process(home)
    write, pwrite, (soft, hard) = files.write, os.pwrite, resource.getrlimit(resource.RLIMIT_FSIZE)
    others: list[subprocess.Popen[str]] = []
    stopped: list[OSError] = []

    def another_run(wait: float) -> None:
        other = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, text=True)
        others.append(other)
        # It ends in that time unless it waits for this run.
        with contextlib.suppress(subprocess.TimeoutExpired):
            other.wait(timeout=wait)

    def write_after_another_run(file: Path, data: bytes, *, private: bool = False) -> None:
        # Another run enrols between this run's reading of the settings and its write into them.
        if meanwhile.startswith("before"):
            another_run(60)
        write(file, data, private=private)

    def write_as_on_a_disk_that_fills(fd: int, data: bytes, offset: int) -> int:
        if not stopped:
            # The file written into takes 16 bytes and no more.
            resource.setrlimit(resource.RLIMIT_FSIZE, (16, hard))
        elif not others:
            # This write puts back what the one that stopped wrote over. Another run starts
            # between this run's look at what it left in the file and what it puts back.
            another_run(2)
        try:
            return pwrite(fd, data, offset)
        except OSError as error:
            stopped.append(error)
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))  # the disk has room again
            raise

    monkeypatch.setattr(files, "write", write_after_another_run)
    monkeypatch.setattr(os, "pwrite", write_as_on_a_disk_that_fills)
    try:
        ended = enrol.main([ADDRESS])
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    assert ended != 0
    assert len(stopped) == 1
    # The other run enrolled and printed its two lines, and its settings are the ones kept, whole.
    (other,) = others
    printed, _ = other.communicate(timeout=60)
    assert other.returncode == 0
    key = (home / ".config" / "rhi" / "key").read_text(encoding="utf-8")
    assert printed == f"{key_hash(key)}\n{host_key}\n"
    written = json.loads(settings.read_text(encoding="utf-8"))
    assert (written["theme"], written["env"]["ANTHROPIC_BASE_URL"]) == ("dark", ADDRESS)
    assert harness.configure_claude_code(ADDRESS) is None
    assert settings.samefile(other_name)


@pytest.mark.parametrize(
    ("unwritten", "closed"),
    [
        ("the key", False),
        ("the configuration", False),
        ("the settings", False),
        # In a folder that takes no new file, the file itself is written: it holds what it held.
        ("the configuration", True),
        ("the settings", True),
    ],
)
def test_a_write_that_cannot_finish_leaves_what_was_kept_and_the_next_run_enrols(
    unwritten: str, closed: bool, home: Path, host_key: str, capfd: pytest.CaptureFixture[str]
) -> None:
    # A host that is enrolled but for one file, which the run has to write.
    folder, settings = home / ".config" / "rhi", harness.claude_code_settings()
    settings.parent.mkdir()
    settings.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    if unwritten != "the settings":
        harness.configure_claude_code(ADDRESS)
    installation = secrets.token_urlsafe(32)
    address = "https://other.example.com" if unwritten == "the configuration" else ADDRESS
    store.save_config(store.Config(endpoint=address, installation=installation))
    key = generate_key()
    if unwritten != "the key":
        assert store.create_key_file(key)

    def kept() -> dict[str, bytes | None]:
        return {name: entry[0] for name, entry in held(home).items()}

    before = kept()
    command, environment = process(home, CUT_SHORT)
    shut = (folder if unwritten == "the configuration" else settings.parent) if closed else None
    if shut is not None:
        shut.chmod(0o500)
    try:
        ended = subprocess.run(
            command,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        if shut is not None:
            shut.chmod(0o700)
    # No success is told, and no part of a file is left: not of a key, which would refuse every later run.
    assert ended.returncode != 0
    assert ended.stdout == ""
    assert kept() == before

    assert enrol.main([ADDRESS]) == 0
    stored = (folder / "key").read_text(encoding="utf-8")
    assert is_valid_key(stored)
    assert unwritten == "the key" or stored == key
    assert capfd.readouterr().out == f"{key_hash(stored)}\n{host_key}\n"
    assert store.load_config() == store.Config(endpoint=ADDRESS, installation=installation)
    written = json.loads(settings.read_text(encoding="utf-8"))
    assert (written["theme"], written["env"]["ANTHROPIC_BASE_URL"]) == ("dark", ADDRESS)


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
        pytest.param(
            (ADDRESS,), GOOD, None, '{"theme": "dark", "copy": "\\ud800"}', id="settings that cannot be written again"
        ),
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
    before = held(home)

    assert enrol.main([argument.format(key=key) for argument in arguments]) != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    # The key the file held, whole or with something after it, is in neither stream.
    assert key not in printed.err
    assert file.exists() == (key_file is not None)
    assert held(home) == before


def test_a_key_file_that_others_can_read_is_refused_and_left(home: Path, capfd: pytest.CaptureFixture[str]) -> None:
    key, file = generate_key(), home / ".config" / "rhi" / "key"
    file.parent.mkdir(parents=True, mode=0o700)
    file.write_text(key, encoding="utf-8")
    file.chmod(0o644)
    before = held(home)

    assert enrol.main([ADDRESS]) != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    assert key not in printed.err
    assert held(home) == before


def test_the_program_itself_exits_with_a_failure_and_prints_nothing_when_refused(home: Path) -> None:
    # As the command runs it: the file, on an interpreter that holds the CLI's package.
    environment = {"HOME": str(home), "PYTHONPATH": str(REPO / "client"), "PYTHONDONTWRITEBYTECODE": "1"}
    ended = subprocess.run(
        [sys.executable, str(PROGRAM)], env=environment, capture_output=True, text=True, timeout=60, check=False
    )
    assert ended.returncode == 1, ended.stderr
    assert ended.stdout == ""
    assert held(home) == {}
