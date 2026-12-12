"""rhi_cli.ssh_files: the student's SSH key pair and the CLI's known-hosts file (agent hosts, section 6.1)."""

from __future__ import annotations

import base64
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from rhi_cli import ssh_files
from rhi_cli.ssh_files import SshFilesError

REPO = Path(__file__).resolve().parents[3]
START = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)
LAUNCH_A, LAUNCH_B = "a" * 32, "b" * 32


def made_up_key(fill: int) -> str:
    """An ed25519 host key of no host: the wire form's start and 32 bytes of one value."""
    return "ssh-ed25519 " + base64.b64encode(START + bytes([fill]) * 32).decode("ascii")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "rhi" / "ssh"


def snapshot(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.name != ssh_files.LOCK_FILE}


# The key pair, made by the system's ssh-keygen.


def test_a_first_use_makes_a_private_pair_and_a_second_reads_it(folder: Path) -> None:
    first = ssh_files.key_pair()
    private = folder / "id_ed25519"
    assert first.private == private
    assert mode(folder) == 0o700 and mode(private) == 0o600
    assert folder.stat().st_uid == private.stat().st_uid == os.getuid()
    made = private.stat().st_ino, private.read_bytes()
    assert ssh_files.key_pair() == first
    assert (private.stat().st_ino, private.read_bytes()) == made


def test_the_public_half_is_the_type_and_the_base64_alone(folder: Path) -> None:
    public = ssh_files.key_pair().public
    found = re.fullmatch(r"ssh-ed25519 ([A-Za-z0-9+/]+={0,2})", public)
    assert found is not None
    assert base64.b64decode(found[1]).startswith(START)
    (folder / "id_ed25519.pub").write_text(f"{public} étudiant@example.com\n", encoding="utf-8")
    assert ssh_files.key_pair().public == public


def test_ssh_keygen_is_looked_for_by_the_name_of_its_system() -> None:
    asked: list[str] = []
    for platform in ("linux", "darwin", "win32"):
        with pytest.raises(SshFilesError):
            ssh_files.key_pair(platform=platform, which=lambda name: asked.append(name))
    assert asked == ["ssh-keygen", "ssh-keygen", "ssh-keygen.exe"]


@pytest.mark.parametrize(
    ("files", "sentence"),
    [
        ({"id_ed25519": b"held on purpose\n"}, ssh_files.NO_PUBLIC_HALF),
        ({"id_ed25519": b"held\n", "id_ed25519.pub": b"ssh-rsa AAAAB3NzaC1yc2E= rsa\n"}, ssh_files.NOT_ED25519),
        ({}, ssh_files.NO_KEYGEN),
    ],
    ids=["no-public-half", "not-ed25519", "no-ssh-keygen"],
)
def test_a_pair_it_cannot_use_is_refused_and_kept(folder: Path, files: dict[str, bytes], sentence: str) -> None:
    folder.mkdir(parents=True)
    for name, body in files.items():
        (folder / name).write_bytes(body)

    def never(*_: object, **__: object) -> subprocess.CompletedProcess[bytes]:
        raise AssertionError("ssh-keygen ran")

    with pytest.raises(SshFilesError) as refused:
        ssh_files.key_pair(which=lambda _: None, run=never)
    assert str(refused.value) == sentence
    assert snapshot(folder) == files


def test_a_failed_ssh_keygen_leaves_no_half_pair(folder: Path) -> None:
    def fails(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        Path(command[-1]).write_bytes(b"half")
        return subprocess.CompletedProcess(command, 1)

    with pytest.raises(SshFilesError, match=re.escape(ssh_files.KEYGEN_FAILED)):
        ssh_files.key_pair(run=fails)
    assert snapshot(folder) == {}


# The known-hosts file.


def test_an_entry_is_added_replaced_kept_or_refused(folder: Path) -> None:
    known = folder / "known_hosts"
    key, other = made_up_key(1), made_up_key(2)
    assert ssh_files.write_host_entry("web", LAUNCH_A, key)
    assert known.read_bytes() == f"rhi-web {key} {LAUNCH_A}\n".encode()
    assert ssh_files.write_host_entry("db", LAUNCH_A, other)
    assert ssh_files.write_host_entry("web", LAUNCH_B, other)  # the name reused by a new host
    assert known.read_bytes() == f"rhi-web {other} {LAUNCH_B}\nrhi-db {other} {LAUNCH_A}\n".encode()

    before, inode = known.read_bytes(), known.stat().st_ino

    def never(*_: object) -> None:
        raise AssertionError("the file was replaced")

    assert not ssh_files.write_host_entry("web", LAUNCH_B, other, replace=never)
    with pytest.raises(SshFilesError, match=re.escape(ssh_files.CHANGED_KEY)):
        ssh_files.write_host_entry("web", LAUNCH_B, key, replace=never)
    assert (known.read_bytes(), known.stat().st_ino) == (before, inode)

    known.write_bytes(before.rstrip(b"\n"))  # the same entry, with no line end after it
    assert not ssh_files.write_host_entry("db", LAUNCH_A, other, replace=never)
    assert known.read_bytes() == before.rstrip(b"\n")


def test_lines_it_did_not_write_are_kept_and_the_file_is_private(folder: Path) -> None:
    folder.mkdir(parents=True, mode=0o755)
    known = folder / "known_hosts"
    theirs = b"# the student's own\nexample.com ssh-ed25519 AAAA kept\n"
    theirs += b"rhi-web " + made_up_key(4).encode() + b" personal entry\n"
    known.write_bytes(theirs + b"rhi-web " + made_up_key(1).encode() + b" " + LAUNCH_A.encode())
    ssh_files.write_host_entry("web", LAUNCH_B, made_up_key(2))
    ssh_files.write_host_entry("db", LAUNCH_A, made_up_key(3))
    assert known.read_bytes() == theirs + (
        f"rhi-web {made_up_key(2)} {LAUNCH_B}\nrhi-db {made_up_key(3)} {LAUNCH_A}\n".encode()
    )
    assert mode(known) == 0o600 and mode(folder) == 0o700
    assert sorted(path.name for path in folder.iterdir()) == ["known_hosts", "lock"]


@pytest.mark.parametrize(
    "host_key",
    [
        "ssh-rsa " + base64.b64encode(START + bytes(32)).decode(),
        f"{made_up_key(1)} {made_up_key(2)}",
        f"{made_up_key(1)} comment",
        f"{made_up_key(1)}\n",
        "ssh-ed25519 not*base64",
        "ssh-ed25519 " + base64.b64encode(START + bytes(31)).decode(),
    ],
    ids=["rsa", "two-keys", "comment", "line-end", "not-base64", "short"],
)
def test_a_key_that_is_not_one_ed25519_key_is_refused_before_any_write(folder: Path, host_key: str) -> None:
    with pytest.raises(SshFilesError, match=re.escape(ssh_files.NOT_A_HOST_KEY)):
        ssh_files.write_host_entry("web", LAUNCH_A, host_key)
    assert not folder.exists()


# Each racer says it is ready, waits for the other, then writes its host's entry again and again.
RACER = """
import sys
from pathlib import Path
from rhi_cli import ssh_files
name, key, start = sys.argv[1], sys.argv[2], Path(sys.argv[3])
(start / name).touch()
while len(list(start.iterdir())) < 2:
    pass
for turn in range(400):
    ssh_files.write_host_entry(name, f"{turn:032x}", key)
"""


def test_two_writers_racing_keep_each_others_entry(folder: Path, tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO / "client"), os.environ.get("PYTHONPATH", "")])}
    start = tmp_path / "start"
    start.mkdir()
    racers = [
        subprocess.Popen([sys.executable, "-c", RACER, name, made_up_key(fill), str(start)], env=env)
        for name, fill in (("web", 1), ("db", 2))
    ]
    assert [racer.wait(timeout=120) for racer in racers] == [0, 0]
    last = f"{399:032x}"
    lines = sorted((folder / "known_hosts").read_text(encoding="ascii").splitlines())
    assert lines == [f"rhi-db {made_up_key(2)} {last}", f"rhi-web {made_up_key(1)} {last}"]


def test_a_rename_windows_refuses_while_the_file_is_held_is_tried_again(folder: Path) -> None:
    tried: list[float] = []
    calls = 0

    def held_twice(new: Path, old: Path) -> None:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise PermissionError(13, "held open")
        os.replace(new, old)

    assert ssh_files.write_host_entry("web", LAUNCH_A, made_up_key(1), "win32", held_twice, tried.append)
    assert calls == 3 and tried == [ssh_files.HELD_OPEN_EVERY] * 2
    assert sorted(path.name for path in folder.iterdir()) == ["known_hosts", "lock"]

    before = (folder / "known_hosts").read_bytes()

    def held(new: Path, old: Path) -> None:
        raise PermissionError(13, "held open")

    with pytest.raises(SshFilesError, match=re.escape(ssh_files.HELD_OPEN)):
        ssh_files.write_host_entry("web", LAUNCH_B, made_up_key(2), "win32", held, tried.append)
    assert len(tried) == 2 + ssh_files.HELD_OPEN_TRIES - 1
    assert (folder / "known_hosts").read_bytes() == before
    assert sorted(path.name for path in folder.iterdir()) == ["known_hosts", "lock"]
