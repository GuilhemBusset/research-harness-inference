"""How the CLI writes a file: whole, and without making it another file than it was.

`write` gives a file its content. The content is first written whole to a new file beside it, so a
write that cannot finish, on a full disk say, leaves the file as it was. The new file then takes
the file's place, but only when nothing but the content tells the two apart: the file has one
name, and both have the same owner, group, mode and extended attributes, an access list among
them. Otherwise the content is written into the file itself, so a file kept under two names, a
file whose access list says who reads it, and another user's file that this user may write all
stay what they were. That is also how a file is written where no new file can be made beside it,
and where the system cannot tell a file's attributes.

A link is never written through here: `write` refuses one and leaves it and what it leads to.
Whoever wants a link followed gives the file it leads to.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path


def whole(file: Path, data: bytes, mode: int | None) -> Path:
    """A new file beside `file` that holds all of `data`, with that mode; None is the mode the umask gives."""
    new = file.with_name(f".{file.name}.{secrets.token_hex(8)}")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(fd, "wb") as opened:
            if mode is not None:
                os.fchmod(fd, mode)  # whatever the umask
            opened.write(data)
            opened.flush()
            os.fsync(fd)
    except BaseException:
        new.unlink(missing_ok=True)
        raise
    return new


def write(file: Path, data: bytes, *, private: bool = False) -> None:
    """Give `file` its content; a private file is one only its owner can read or write, whatever its older mode."""
    try:
        held = os.lstat(file)
    except FileNotFoundError:
        held = None
    if held is not None and stat.S_ISLNK(held.st_mode):
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(file))
    mode = 0o600 if private else None if held is None else stat.S_IMODE(held.st_mode)
    # A file its owner made read-only is not replaced: writing into it is what says so.
    if held is None or (stat.S_ISREG(held.st_mode) and os.access(file, os.W_OK)):
        try:
            new = whole(file, data, mode)
        except PermissionError:
            new = None  # the folder takes no new file; the file itself may still be written
        if new is not None:
            try:
                if held is None or _stands_for(new, file, held):
                    os.replace(new, file)
                    return
            finally:
                new.unlink(missing_ok=True)
    # Here the content was written whole beside the file a moment ago, wherever the folder takes
    # a file: there was room for it.
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600 if private else 0o666)
    with os.fdopen(fd, "wb") as opened:
        if private:
            os.fchmod(fd, 0o600)
        opened.write(data)


def _stands_for(new: Path, file: Path, held: os.stat_result) -> bool:
    """Whether putting `new` in the place of `file` changes nothing but the content."""
    made = os.lstat(new)
    if held.st_nlink != 1 or (made.st_uid, made.st_gid) != (held.st_uid, held.st_gid):
        return False
    attributes = _attributes(file)
    return attributes is not None and attributes == _attributes(new)


def _attributes(file: Path) -> dict[str, bytes] | None:
    """A file's extended attributes, its access list among them; None when they cannot be told."""
    if not hasattr(os, "listxattr"):
        return None
    try:
        names = os.listxattr(file, follow_symlinks=False)
        return {name: os.getxattr(file, name, follow_symlinks=False) for name in names}
    except OSError as error:
        # A file system that keeps no attributes has none to lose.
        return {} if error.errno == errno.ENOTSUP else None
