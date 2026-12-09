"""How the CLI writes a file it keeps or a harness's settings (`rhi_cli.files`): whole, and as the file it was.

In scratch folders. The access list is a real one: the folder pytest works in is on a file system
that keeps them, as ext4 and tmpfs are.
"""

from __future__ import annotations

import json
import os
import resource
import stat
import struct
import threading
from pathlib import Path

import pytest

from rhi_cli import files, harness, store

ENDPOINT = "https://example.com"
ACCESS_LIST = "system.posix_acl_access"


def access_list() -> bytes:
    """An access list as Linux keeps one: the owner reads and writes, one named user reads, the group and others do not."""
    undefined = 0xFFFFFFFF
    owner, named, group, mask, other = 0x01, 0x02, 0x04, 0x10, 0x20
    entries = [
        (owner, 6, undefined),
        (named, 4, os.getuid()),
        (group, 0, undefined),
        (mask, 4, undefined),
        (other, 0, undefined),
    ]
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)


def test_the_configuration_is_not_saved_at_a_link_which_stays_with_what_it_leads_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    folder, managed = store.config_dir(), tmp_path / "managed.json"
    folder.mkdir(parents=True, mode=0o700)
    managed.write_text(json.dumps({"endpoint": ENDPOINT}), encoding="utf-8")
    before = managed.read_bytes()
    link = folder / store.CONFIG_FILE
    link.symlink_to(managed)

    with pytest.raises(OSError, match="symbolic link"):
        store.save_config(store.Config(endpoint="https://other.example.com"))
    assert link.is_symlink()
    assert link.readlink() == managed
    assert managed.read_bytes() == before
    assert list(folder.iterdir()) == [link]


def test_settings_keep_the_access_list_that_says_who_reads_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    settings = harness.claude_code_settings()
    settings.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    os.setxattr(settings, ACCESS_LIST, access_list())
    # With the list, the group's part of the mode is what the named user may do, not the group.
    assert stat.S_IMODE(settings.stat().st_mode) == 0o640

    assert harness.configure_claude_code(ENDPOINT) == settings
    assert os.getxattr(settings, ACCESS_LIST) == access_list()
    assert stat.S_IMODE(settings.stat().st_mode) == 0o640
    written = json.loads(settings.read_text(encoding="utf-8"))
    assert (written["theme"], written["env"]["ANTHROPIC_BASE_URL"]) == ("dark", ENDPOINT)
    assert list(tmp_path.iterdir()) == [settings]


@pytest.mark.parametrize("private", [False, True])
def test_a_file_kept_under_two_names_stays_one_file(private: bool, tmp_path: Path) -> None:
    file, other = tmp_path / "kept", tmp_path / "other"
    file.write_bytes(b"before")
    os.link(file, other)

    files.write(file, b"after", private=private)
    assert other.read_bytes() == b"after"
    assert file.samefile(other)
    assert sorted(tmp_path.iterdir()) == [file, other]


def test_a_file_is_written_where_its_folder_takes_no_new_file(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    file = folder / "kept"
    file.write_bytes(b"before")
    folder.chmod(0o500)
    try:
        files.write(file, b"after")
    finally:
        folder.chmod(0o700)
    assert file.read_bytes() == b"after"
    assert list(folder.iterdir()) == [file]


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("kept", ["under one name", "under two names", "where its folder takes no new file"])
def test_a_write_that_cannot_finish_leaves_what_the_file_held(kept: str, private: bool, tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    file, before = folder / "kept", b"before" * 8
    file.write_bytes(before)
    file.chmod(0o640)
    if kept == "under two names":
        os.link(file, folder / "other")
    names = sorted(folder.iterdir())
    if kept == "where its folder takes no new file":
        folder.chmod(0o500)
    # No file may be written past its 16th byte, as on a disk that fills.
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (16, hard))
    try:
        with pytest.raises(OSError, match="File too large"):
            files.write(file, b"after" * 16, private=private)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        folder.chmod(0o700)
    assert file.read_bytes() == before
    assert stat.S_IMODE(file.stat().st_mode) == 0o640
    assert sorted(folder.iterdir()) == names


def test_a_write_waits_for_the_one_that_puts_back_what_it_wrote_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file, other = tmp_path / "kept", tmp_path / "other"
    file.write_bytes(b"before" * 8)
    os.link(file, other)
    second = threading.Thread(target=files.write, args=(file, b"second" * 16))
    pwrite, (soft, hard), stopped = os.pwrite, resource.getrlimit(resource.RLIMIT_FSIZE), []

    def write_as_on_a_disk_that_fills(fd: int, data: bytes, offset: int) -> int:
        if not stopped:
            resource.setrlimit(resource.RLIMIT_FSIZE, (16, hard))
        elif second.ident is None:
            # The first write has looked at what it left in the file, and now puts back. The
            # second starts here: it ends in that time unless it waits.
            second.start()
            second.join(timeout=1)
        try:
            return pwrite(fd, data, offset)
        except OSError as error:
            stopped.append(error)
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))  # the disk has room again
            raise

    monkeypatch.setattr(os, "pwrite", write_as_on_a_disk_that_fills)
    try:
        with pytest.raises(OSError, match="File too large"):
            files.write(file, b"first" * 16)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    second.join(timeout=60)
    assert file.read_bytes() == b"second" * 16
    assert file.samefile(other)


def test_a_write_that_waited_writes_the_file_another_put_in_its_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "kept"
    file.write_bytes(b"before")
    file.chmod(0o640)
    second = threading.Thread(target=files.write, args=(file, b"second"))
    replace = os.replace

    def replace_while_another_write_waits(new: Path, old: Path) -> None:
        if second.ident is None:
            second.start()
            second.join(timeout=1)
        replace(new, old)

    monkeypatch.setattr(os, "replace", replace_while_another_write_waits)
    files.write(file, b"first")
    second.join(timeout=60)
    # Not in the file that held `before`, which has no name left.
    assert file.read_bytes() == b"second"
    assert stat.S_IMODE(file.stat().st_mode) == 0o640
    assert list(tmp_path.iterdir()) == [file]
