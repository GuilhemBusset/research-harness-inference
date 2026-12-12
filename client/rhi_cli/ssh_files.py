"""The student's SSH key pair and the known-hosts file the CLI keeps (agent hosts, section 6.1).

Both live in the folder `ssh` of the CLI's folder (`store.config_dir()`), which only its owner can
read. Nothing here touches the network: the proxy (`rhi host proxy`) and `rhi host connect` call it.

- **The key pair**, `id_ed25519` and `id_ed25519.pub`, is made at the first use by the system's
  `ssh-keygen`, of the type ed25519 and with no passphrase, since `ssh` and its proxy use it with no
  one to type one. A pair already there is used as it is. A private half without its public half,
  a public half without its private half, and a public half that is not one ed25519 key are refused
  with a fixed sentence and never replaced: a student may hold them on purpose. The private half is
  never read, printed or sent; the public half is given as the route `connect` takes it:
  `ssh-ed25519`, one space and the base64, with no comment.
- **The known-hosts file**, `known_hosts`, holds one line per host's alias, `rhi-<name>`, with the
  host's key and its launch ID as the line's comment. Writing a host's entry adds it, replaces the
  entry of another launch, leaves the file as it is for the same launch and key, and refuses for
  the same launch and another key. The write is a new file of the same folder, for its owner
  alone, renamed over the old, and the read and the rename are made under the CLI's own lock, so
  two proxies writing at once each keep the other's entry. Lines the module did not write are kept
  byte for byte: its own are the alias, one ed25519 key and a launch ID with nothing else, and any
  other line, even under the same alias, is the student's. Windows refuses a rename over a file another program holds open, as `ssh` does
  while it reads it: there the rename is tried again, as S13's proxy does.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import NamedTuple

from rhi_cli import store

SSH_FOLDER = "ssh"
PRIVATE_FILE = "id_ed25519"
PUBLIC_FILE = PRIVATE_FILE + ".pub"
KNOWN_HOSTS_FILE = "known_hosts"
LOCK_FILE = "lock"
ALIAS_PREFIX = "rhi-"

KEY_TYPE = "ed25519"
KEYGEN = "ssh-keygen"
# What Windows adds to the name of a program (S13, `program`).
EXECUTABLE = ".exe"
KEYGEN_TIMEOUT = 60
# How often a rename that Windows refuses while another program holds the file open is tried, and
# the seconds between two tries: S13's `HELD_OPEN_TRIES` and `HELD_OPEN_EVERY`.
HELD_OPEN_TRIES = 30
HELD_OPEN_EVERY = 0.1

# The fixed sentences.
NO_PUBLIC_HALF = "The CLI's SSH key has no public half beside it: put id_ed25519.pub back, or move id_ed25519 away."
NO_PRIVATE_HALF = (
    "The CLI's SSH public key has no private half beside it: put id_ed25519 back, or move id_ed25519.pub away."
)
NOT_ED25519 = "The CLI's SSH public key is not one ed25519 key: it is kept as it is, and not used."
NO_KEYGEN = "ssh-keygen was not found: install OpenSSH's client, then run the command again."
KEYGEN_FAILED = "ssh-keygen could not make the CLI's SSH key."
UNREADABLE = "The CLI's SSH folder cannot be read or written."
NOT_A_HOST_KEY = "The host's key is not one ed25519 key: nothing was written."
NOT_A_HOST = "The host's name or launch ID is not one the hosts API gives: nothing was written."
CHANGED_KEY = "The host's key differs from the one known for the same launch: the connection is refused."
HELD_OPEN = "The known-hosts file is held open by another program and cannot be replaced."

# A host's key as the issuer accepts it (`rhi_issuer.host_command.is_host_key`).
_HOST_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]+={0,2})")
_KEY_START = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)
# A host's name and launch ID as the hosts API gives them (`rhi_common.hosts`).
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_LAUNCH_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)


class SshFilesError(Exception):
    """The key pair or the known-hosts file cannot be used or written as it must be; one fixed sentence."""


class KeyPair(NamedTuple):
    """Where the private half is, for `ssh`, and the public half as `connect` takes it."""

    private: Path
    public: str


def is_host_key(text: str) -> bool:
    """Whether a text is one ed25519 key: `ssh-ed25519`, one space and a base64 body with nothing
    after it, which decodes to the type's name and the 32 bytes of a key, written as OpenSSH writes them."""
    found = _HOST_KEY.fullmatch(text)
    if found is None:
        return False
    try:
        blob = base64.b64decode(found[1], validate=True)
    except binascii.Error:
        return False
    whole = len(blob) == len(_KEY_START) + 32 and blob.startswith(_KEY_START)
    return whole and base64.b64encode(blob).decode("ascii") == found[1]


def ssh_dir() -> Path:
    """The folder `ssh` of the CLI's folder."""
    return store.config_dir() / SSH_FOLDER


def _private_folder() -> Path:
    """The folder `ssh`, made if there is none, and readable by its owner alone whatever its earlier mode."""
    folder = ssh_dir()
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
    except OSError as error:
        raise SshFilesError(UNREADABLE) from error
    return folder


@contextlib.contextmanager
def _locked(folder: Path) -> Generator[None]:
    """Hold the CLI's lock of the folder `ssh` until the block ends."""
    try:
        fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise SshFilesError(UNREADABLE) from error
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the file lets the lock go


def program(name: str, platform: str = sys.platform) -> str:
    """The name the system gives a program: `name` on Linux and on macOS, `name.exe` on Windows."""
    return name + EXECUTABLE if platform.startswith("win32") else name


def _public_half(path: Path) -> str:
    """The public half of the pair, `ssh-ed25519` and its base64, without the comment that may follow."""
    try:
        content = path.read_bytes()
    except OSError as error:
        raise SshFilesError(UNREADABLE) from error
    # The comment, in whatever encoding the student wrote it, is neither decoded nor kept.
    lines = content.splitlines()
    public = b" ".join(lines[0].split(None, 2)[:2]) if len(lines) == 1 else b""
    if not public.isascii() or not is_host_key(public.decode("ascii")):
        raise SshFilesError(NOT_ED25519)
    return public.decode("ascii")


def key_pair(
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> KeyPair:
    """The student's key pair, made with the system's `ssh-keygen` at the first use, read after.

    Raises `SshFilesError` with a fixed sentence for half a pair, a public half that is not one
    ed25519 key, and an `ssh-keygen` that is missing or fails; no file is then replaced.
    """
    folder = _private_folder()
    private, public = folder / PRIVATE_FILE, folder / PUBLIC_FILE
    with _locked(folder):
        has_private, has_public = os.path.lexists(private), os.path.lexists(public)
        if has_private and not has_public:
            raise SshFilesError(NO_PUBLIC_HALF)
        if has_public and not has_private:
            raise SshFilesError(NO_PRIVATE_HALF)
        if not has_private:
            _make(private, platform, which, run)
        return KeyPair(private, _public_half(public))


def _make(
    private: Path,
    platform: str,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> None:
    """Make the pair with `ssh-keygen`; what a failed run left is removed, since no pair was there before."""
    found = which(program(KEYGEN, platform))
    if found is None:
        raise SshFilesError(NO_KEYGEN)
    command = [found, "-q", "-t", KEY_TYPE, "-N", "", "-C", "", "-f", str(private)]
    try:
        made = run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=KEYGEN_TIMEOUT, check=False)
    except FileNotFoundError as error:
        raise SshFilesError(NO_KEYGEN) from error
    except (OSError, subprocess.SubprocessError) as error:
        _remove_pair(private)
        raise SshFilesError(KEYGEN_FAILED) from error
    if made.returncode != 0 or not private.is_file() or not Path(f"{private}.pub").is_file():
        _remove_pair(private)
        raise SshFilesError(KEYGEN_FAILED)


def _remove_pair(private: Path) -> None:
    for path in (private, Path(f"{private}.pub")):
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def alias(name: str) -> str:
    """The alias of a host's key in the known-hosts file."""
    return ALIAS_PREFIX + name


def write_host_entry(
    name: str,
    launch_id: str,
    host_key: str,
    platform: str = sys.platform,
    replace: Callable[[Path, Path], object] = os.replace,
    sleep: Callable[[float], object] = time.sleep,
) -> bool:
    """Write a host's entry in the known-hosts file: whether the file was written.

    No entry for the alias: added. An entry of another launch: replaced. The same launch and key:
    the file is left as it is. The same launch and another key: `SshFilesError`, and the file is
    left as it is. A key that is not one ed25519 key is refused before anything is written.
    """
    if not is_host_key(host_key):
        raise SshFilesError(NOT_A_HOST_KEY)
    if _NAME.fullmatch(name) is None or _LAUNCH_ID.fullmatch(launch_id) is None:
        raise SshFilesError(NOT_A_HOST)
    folder = _private_folder()
    path = folder / KNOWN_HOSTS_FILE
    mine, key, launch = alias(name).encode("ascii"), host_key.encode("ascii"), launch_id.encode("ascii")
    wanted = b"%s %s %s\n" % (mine, key, launch)
    with _locked(folder):
        try:
            old = path.read_bytes()
        except FileNotFoundError:
            old = b""
        except OSError as error:
            raise SshFilesError(UNREADABLE) from error
        lines = old.splitlines(keepends=True)
        entries = [line.split() for line in lines if _is_entry(line, mine)]
        if any(fields[3] == launch and fields[1:3] != key.split() for fields in entries):
            raise SshFilesError(CHANGED_KEY)
        if entries == [wanted.split()]:
            return False
        kept: list[bytes] = []  # the other lines as they are, the alias's first entry replaced, any other dropped
        for line in lines:
            if not _is_entry(line, mine):
                kept.append(line)
            elif wanted not in kept:
                kept.append(wanted)
        if wanted not in kept:
            if kept and not kept[-1].endswith(b"\n"):
                kept[-1] += b"\n"
            kept.append(wanted)
        _replace(path, b"".join(kept), platform, replace, sleep)
    return True


def _is_entry(line: bytes, mine: bytes) -> bool:
    """Whether a line is an entry this module writes for the alias: the alias, one ed25519 key and a
    launch ID, with nothing else. Any other line, even one under the same alias, is the student's."""
    fields = line.split()
    if len(fields) != 4 or fields[0] != mine or not all(field.isascii() for field in fields):
        return False
    return is_host_key(b" ".join(fields[1:3]).decode("ascii")) and _LAUNCH_ID.fullmatch(fields[3].decode()) is not None


def _replace(
    path: Path,
    content: bytes,
    platform: str,
    replace: Callable[[Path, Path], object],
    sleep: Callable[[float], object],
) -> None:
    """Write a new file of the same folder, for its owner alone, and rename it over the old.

    On Windows a rename refused while another program holds the old file open is tried again,
    `HELD_OPEN_TRIES` times at most; the new file is removed whenever no rename took it.
    """
    try:
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    except OSError as error:
        raise SshFilesError(UNREADABLE) from error
    new = Path(name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        tries = HELD_OPEN_TRIES if platform.startswith("win32") else 1
        for left in reversed(range(tries)):
            try:
                replace(new, path)
                return
            except PermissionError as error:
                if not left:
                    raise SshFilesError(HELD_OPEN if tries > 1 else UNREADABLE) from error
                sleep(HELD_OPEN_EVERY)
    except BaseException as error:
        with contextlib.suppress(OSError):
            new.unlink(missing_ok=True)
        if isinstance(error, OSError):
            raise SshFilesError(UNREADABLE) from error
        raise
