"""How the CLI writes a file: whole, and without making it another file than it was.

`write` gives a file its content. The content is first written whole to a new file beside it, so a
write that cannot finish, on a full disk say, leaves the file as it was. The new file then takes
the file's place, but only when nothing but the content tells the two apart: the file has one
name, and both have the same owner, group, mode and extended attributes, an access list among
them. Otherwise the content is written into the file itself, so a file kept under two names, a
file whose access list says who reads it, and another user's file that this user may write all
stay what they were. That is also how a file is written where no new file can be made beside it,
and where the system cannot tell a file's attributes. A file written into is never cut first: the
content goes over what it holds, and a write that cannot finish puts back what it wrote over, so
the file is left as it was there too.

Writes take turns. A file that holds content is locked (`flock`) from before this write looks at
it until the write has finished or has put back what it wrote over, so another write here, of
this program or of one run beside it, waits and then finds one content, whole: it never writes
between this write's look at the file and what follows from that look. `reading` gives a reader
the same turn: what it reads is never half of one content and half of another. A program that
takes no turn is not held back; what it gave the file meanwhile is not undone, since a write puts
back only while the file is as it left it.

A link is never written through here: `write` refuses one and leaves it and what it leads to.
Whoever wants a link followed gives the file it leads to.
"""

from __future__ import annotations

import errno
import fcntl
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
    while True:
        try:
            held = os.lstat(file)
        except FileNotFoundError:
            held = None
        if held is not None and stat.S_ISLNK(held.st_mode):
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(file))
        if held is None or not stat.S_ISREG(held.st_mode):
            _make(file, data, private=private, there=held is not None)
            return
        # A file its owner made read-only is not replaced: that it cannot be opened is what says so.
        try:
            fd = _opened(file)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            # The file that waited its turn may no longer be the one of this name: another write
            # put a new one in its place.
            if _is_at(fd, file):
                _change(fd, file, data, private=private)
                return
        finally:
            os.close(fd)


def reading(fd: int) -> None:
    """Keep `write` out of the file open at `fd` until it is closed: what is read through it is one content, whole."""
    fcntl.flock(fd, fcntl.LOCK_SH)


def _opened(file: Path) -> int:
    """The file, open to be written and, where its mode lets it, read."""
    try:
        return os.open(file, os.O_RDWR | os.O_NOFOLLOW)
    except PermissionError:
        return os.open(file, os.O_WRONLY | os.O_NOFOLLOW)


def _is_at(fd: int, file: Path) -> bool:
    """Whether the open file is still the one of that name."""
    try:
        return os.path.samestat(os.fstat(fd), os.lstat(file))
    except FileNotFoundError:
        return False


def _make(file: Path, data: bytes, *, private: bool, there: bool) -> None:
    """Write where no content is held: no file, or what keeps none, a device say."""
    if not there:
        try:
            new = whole(file, data, 0o600 if private else None)
        except PermissionError:
            new = None  # the folder takes no other name than this one
        if new is not None:
            try:
                os.replace(new, file)
            finally:
                new.unlink(missing_ok=True)
            return
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600 if private else 0o666)
    with os.fdopen(fd, "wb") as opened:
        if private:
            os.fchmod(fd, 0o600)
        opened.write(data)


def _change(fd: int, file: Path, data: bytes, *, private: bool) -> None:
    """Give the file open at `fd`, which holds some content and is this write's alone, another."""
    held = os.fstat(fd)
    try:
        new = whole(file, data, 0o600 if private else stat.S_IMODE(held.st_mode))
    except PermissionError:
        new = None  # the folder takes no new file; the file itself may still be written
    if new is not None:
        try:
            if _stands_for(new, file, held):
                os.replace(new, file)
                return
        finally:
            new.unlink(missing_ok=True)
    _over(fd, data, private=private)


def _over(fd: int, data: bytes, *, private: bool) -> None:
    """Write the content into a file that holds some: over it, and cut to its length once all of it is there.

    A write that cannot finish puts back what it wrote over, the file's length and its mode. A
    file that cannot be read is not written: what it holds could not be put back. Nothing is put
    back into a file that a program which takes no turn has changed since this write read it:
    what this one read is no longer what the file should hold.
    """
    held = os.fstat(fd)
    before = _content(fd)
    written = 0
    try:
        if private:
            os.fchmod(fd, 0o600)
        while written < len(data):
            written += os.pwrite(fd, data[written:], written)
        os.ftruncate(fd, len(data))
    except BaseException:
        # Alone, this write left its own bytes and then the ones the file held. Anything else
        # is another program's, and stays.
        if _content(fd) == data[:written] + before[written:]:
            # Only what was written over goes back: the bytes the file kept need no room.
            over, back = before[:written], 0
            while back < len(over):
                back += os.pwrite(fd, over[back:], back)
            if os.fstat(fd).st_size != len(before):
                os.ftruncate(fd, len(before))
            if private:
                os.fchmod(fd, stat.S_IMODE(held.st_mode))
        raise


def _content(fd: int) -> bytes:
    """All that the file holds."""
    parts, size = [], 0
    while part := os.pread(fd, 1 << 16, size):
        parts.append(part)
        size += len(part)
    return b"".join(parts)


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
