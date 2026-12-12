"""The course's entries in the harnesses' settings: where the endpoint is, and how to ask for the key.

`rhi login` writes Claude Code's and Codex's; `rhi harness on` writes those of each of the four
harnesses, and `rhi harness off` takes them out (`rhi_cli.harness_switch`; agent hosts design,
section 6.4).

The key is in no file. Each harness is told to run `rhi token` (`rhi_cli.token`) when it needs
the key, or to read it from a variable of its shell, so a settings file that ends up in a commit
gives nothing away (system design, section 6.4, step 5).

**Claude Code**, in its user settings (`settings.json` in `~/.claude`, or in the folder
`CLAUDE_CONFIG_DIR` names), three members:

- `apiKeyHelper`: `rhi token`;
- `env.ANTHROPIC_BASE_URL`: the endpoint. Claude Code sends `claude-` model names, which the
  gateway maps to the default pool, so no model is named here.
- `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW`: `AUTO_COMPACT_WINDOW`, 200,000 tokens. Claude Code
  recognises its `claude-` names and, behind a custom base URL, gives a model that has one its 1M
  window, so it would compact a session only near 967,000 tokens and the engine would refuse the
  turn first. At 200,000, with the 32,000 tokens of output Claude Code asks for, a session stays
  inside the 262,144 the coursework pool serves (system design, section 4.2). This is the setting
  for every model; `CLAUDE_CODE_MAX_CONTEXT_TOKENS` applies to a recognised name only with
  compaction off. The value is a plain number: a `k` suffix needs Claude Code 2.1.304 or later.

**Codex**, in the profile `rhi`: the file `rhi.config.toml` in `~/.codex`, or in the folder
`CODEX_HOME` names. `codex --profile rhi` reads it over `config.toml`, which a login never touches.
A profile is a file of its own since Codex 0.134.0, which refuses `--profile` when `config.toml`
holds a table `[profiles.rhi]`. The profile holds:

- `model_provider = "rhi"`, and `model`, the default pool's model name as the gateway's
  `GET /v1/models` gives it (`default_model`): Codex sends the name its profile holds;
- `[model_providers.rhi]`: `name`, `base_url` (the endpoint's `/v1`) and `wire_api = "responses"`,
  the only format Codex accepts;
- `[model_providers.rhi.auth]`: `command = "rhi"`, `args = ["token"]`.

The profile sets no stream timeout: the gateway keeps no stream waiting (section 5.3), and Codex
keeps its own default. An earlier `rhi login` wrote `stream_idle_timeout_ms = 900000` in the
provider's table, for a gateway that did; a login removes that line (`WITHDRAWN`), and leaves any
other value, which is the student's own.

**OpenCode and Pi** get the entry the student guide gives (`docs/student-guide.md`, "OpenCode"
and "Pi"), a provider named `rhi` whose base address is the endpoint's `/v1` and whose model is
the default pool's name as the guide writes it, `coursework` (`MODEL`):

- OpenCode, in `opencode.json` in `~/.config/opencode`, or in the folder `opencode` of the one
  `XDG_CONFIG_HOME` names: the member `rhi` of `provider`. Its key is `{env:RHI_API_KEY}`:
  OpenCode reads the variable `RHI_API_KEY` of the shell that starts it, which nothing here sets
  or unsets;
- Pi, in `models.json` in `~/.pi/agent`, or in the folder `PI_CODING_AGENT_DIR` names: the member
  `rhi` of `providers`. Its key is `!rhi token`: Pi runs the command.

Those settings are the ones a login owns, and those two providers are the course's. Every other
setting in the four files keeps its value, and a file whose owned settings are already right is
not written: each `configure_` function returns the file's path when it wrote it and None when it
did not. A file that cannot be read as what it must be, or changed without touching another
setting, is left as it is and `HarnessError` says so.

**Taking them out.** Each `clear_` function removes the same settings from its file, whatever
value they hold and whoever wrote them, and nothing else: the withdrawn timeout goes at the value
a login wrote, and a table of Codex's profile goes with its last line. A file that holds none of
them, or that does not exist, is not written, and the function returns None.

**Editing as text.** Codex's profile is edited as text, the lines of each owned setting, so the
comments and the layout of what a student added to it stay. OpenCode's and Pi's files are too, the
provider `rhi` alone: both harnesses read their file with `//` comments and trailing commas, and
OpenCode with `/* */` comments, which a file written again as JSON would lose. The result is then
read back: it is written only if the owned settings are right, or gone, the withdrawn one is gone
and every other setting is what it was. Claude Code's settings are plain JSON, and are written
again whole.

A setting of the profile is known by its full name, its table's and then its key's
(`_statements`), so it is the same setting under its table's header, with a dotted key under a
table above (`auth.command` under `[model_providers.rhi]`) and with quotes around a name. Taking
one out (`_take_out`) also reaches it in an inline table, which is written again without it, on
one line. Writing one sets it where the profile has it, or adds it to its table's section, or
beside the dotted keys that make its table; it does not open an inline table, and a profile that
would need it is left as it is, by `rhi harness on` as by `rhi login`. A line counts as a header
or as a setting only where a statement starts (`_continued`): a string or an array written over
several lines is one setting, and what its lines look like is nothing to the editor.

**Changing a file.** A file is read, edited and written by one command at a time (`_change`): the
command holds a lock on it from before it reads it until what it wrote is on the disk, and another
command waits for it, `WAIT` seconds at most. Where no lock can be had, nothing is written.

A file is written in place, so that one a student keeps as a link, or with a mode or an access
list of their own, stays so, and stays the same file. Before a byte of it is written over, what it
holds is whole in a spare file beside it. The spare is its owner's alone, whatever the file's mode:
it holds the keys of the student's other providers. It has a name no file had, and a name that is
taken is left to the file that has it. Where the spare cannot be made, on a disk that takes no
write for one, nothing is written and the file is as it was. A write that stops part of the way is
undone: what the file held is written over it again, and if that stops too the spare takes the
file's name, with the file's owner, access list and mode where they can be given, and its owner's
alone where not: a list the spare got from its folder goes first, so that the file's mode opens it
to nobody the file was closed to. A write that ends removes the spare. Either way a file that could
not be changed holds what it held, byte for byte. A file that did not exist is made for the command
alone, and goes if it cannot be written, or if the command is stopped before it writes it (`_drop`),
unless another command holds it by then, which writes it.

**A file saved meanwhile.** A lock holds off another `rhi`, not an editor, which saves a file by
putting a new one in its place: the name is then that program's file, and the one the command holds
is nobody's. So the command looks at the name again (`_named`) before it undoes a write, and takes
nothing away from a name that is no longer its file's: what the other program saved stays, whole.
The look is the last thing before the spare takes the name: the spare is given the file's owner,
access list and mode first. The command looks once more when it is done with a file, one it wrote
or one it found with nothing to change: if the name went meanwhile, it starts again on the file that
has it, and says so in a `HarnessError` when `WAIT` seconds have gone. So a command that says it
wrote a file has written the one the harness reads, and an `off` that says nothing has read it. The
name is the one the harness opens, and where it is a link, the file the link leads to as well: a
link that another program replaced with a file, or pointed at another file, is a name that went. No
name can be held between a look and the step after it: a save that lands in that instant is the one
case left to the other program.

Undoing a write is about the file that was written over, under its own name, whatever the harness's
name leads to by then: a file whose link was pointed elsewhere meanwhile is still where it was, and
is put back there, and the link and the file it now leads to stay as that program left them. The
spare goes only when the file holds what it held again, or has no name left; a file that could be
put back under no name the command knows keeps its spare, which the `HarnessError` names.
"""

from __future__ import annotations

import contextlib
import copy
import errno
import fcntl
import itertools
import json
import os
import re
import stat
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

HELPER = ("rhi", "token")
NAME = "rhi"
# How full, in tokens, Claude Code lets a session's context get before it compacts it.
AUTO_COMPACT_WINDOW = 200_000

type Table = tuple[str, ...]

# The tables of Codex's profile that hold owned settings; the first is the file's top level.
TOP: Table = ()
PROVIDER: Table = ("model_providers", NAME)
AUTH: Table = (*PROVIDER, "auth")

# The settings of Codex's profile a login owns, table by table: the ones `configure_codex` sets.
CODEX_OWNED: dict[Table, tuple[str, ...]] = {
    TOP: ("model_provider", "model"),
    PROVIDER: ("name", "base_url", "wire_api"),
    AUTH: ("command", "args"),
}
# What an earlier `rhi login` wrote in Codex's profile and a login now removes, at that value alone.
WITHDRAWN: dict[Table, dict[str, Any]] = {PROVIDER: {"stream_idle_timeout_ms": 900_000}}

# The settings of Claude Code's `env` a login owns; `apiKeyHelper` is the third.
CLAUDE_CODE_ENV = ("ANTHROPIC_BASE_URL", "CLAUDE_CODE_AUTO_COMPACT_WINDOW")

# The default pool's model name, as the student guide's entries for OpenCode and Pi write it.
MODEL = "coursework"
# The variable OpenCode's entry reads the key from.
KEY_VARIABLE = "RHI_API_KEY"
# The member of each file that holds its providers.
OPENCODE_PROVIDERS = "provider"
PI_PROVIDERS = "providers"

# How long a command waits, in seconds, for another one to be done with a file.
WAIT = 10.0
# The attribute that holds a file's access list.
ACCESS_LIST = "system.posix_acl_access"
# What reading or removing it says of a file that has none, and on a disk that keeps none.
NO_LIST = (errno.ENODATA, errno.ENOTSUP)
LEFT = "it is left as it is"

# What a command makes of a file's text: the text to write, or None when the file is to stay as it is.
type Edit = Callable[[str], str | None]


class HarnessError(Exception):
    """A harness's settings file cannot be read or changed; the message is for the student."""


def claude_code_settings() -> Path:
    """Claude Code's user settings file."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def codex_profile() -> Path:
    """The file of Codex's profile `rhi`."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / f"{NAME}.config.toml"


def opencode_config() -> Path:
    """OpenCode's configuration file."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode" / "opencode.json"


def pi_models() -> Path:
    """Pi's file of providers."""
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent") / "models.json"


def opencode_entry(endpoint: str) -> dict[str, Any]:
    """The student guide's entry for OpenCode: the provider `rhi`, whose key OpenCode reads from `KEY_VARIABLE`."""
    return {
        "name": "Course endpoint",
        "npm": "@ai-sdk/openai-compatible",
        "options": {"baseURL": endpoint + "/v1", "apiKey": f"{{env:{KEY_VARIABLE}}}"},
        "models": {MODEL: {"name": "Coursework model"}},
    }


def pi_entry(endpoint: str) -> dict[str, Any]:
    """The student guide's entry for Pi: the provider `rhi`, whose key Pi asks `rhi token` for."""
    return {
        "baseUrl": endpoint + "/v1",
        "api": "openai-completions",
        "apiKey": "!" + " ".join(HELPER),
        "models": [{"id": MODEL}],
    }


def default_model(models: Any) -> str | None:
    """The model name that the body of the gateway's `GET /v1/models` marks as the default, None if none is."""
    entries = models.get("data") if isinstance(models, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("default") is True and isinstance(entry.get("id"), str):
            return entry["id"] or None
    return None


def _read(path: Path) -> str:
    """The file's text; empty when there is no file."""
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as error:
        raise HarnessError(f"{path} cannot be read: it is left as it is.") from error


def _fill(fd: int, content: bytes) -> None:
    """Write that content from the file's start, make the file that long, and wait until the disk holds it."""
    rest, at = memoryview(content), 0
    while at < len(rest):
        at += os.pwrite(fd, rest[at:], at)
    os.ftruncate(fd, len(rest))
    os.fsync(fd)


def _all(fd: int) -> bytes:
    """What the file holds from where it is read, to its end."""
    parts = []
    while part := os.read(fd, 1 << 20):
        parts.append(part)
    return b"".join(parts)


def _spare(target: Path, content: bytes) -> Path:
    """A new file beside that one, its owner's alone, that holds that content, whole and on the disk.

    Its name is one no file had: a name that is taken is left to its file. Nothing is left of the spare when
    it cannot be made.
    """
    made, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        _fill(made, content)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
    finally:
        os.close(made)
    return Path(name)


def _like(fd: int, spare: Path) -> None:
    """Give the spare the file's owner, access list and mode, as far as each can be given.

    A file with an access list shows in its mode what the list allows at most, not what its group may do: the
    mode alone would open the spare wider. That holds for the spare's own list too, the one a folder gives each
    file made in it: where the file has none, the spare's goes before the mode is given. Where a list cannot be
    read, given or taken away, the spare stays its owner's. So it does where it cannot be given the file's owner
    and group: the file's mode would then open it to a group, or a user, that the file was not open to.
    """
    status = os.fstat(fd)
    try:
        os.chown(spare, status.st_uid, status.st_gid)
        given = os.stat(spare)
    except OSError:
        return
    if (given.st_uid, given.st_gid) != (status.st_uid, status.st_gid):
        return
    try:
        access = os.getxattr(fd, ACCESS_LIST)
    except OSError as error:
        if error.errno not in NO_LIST:
            return
        access = None  # the file has no list of its own
    with contextlib.suppress(OSError):
        if access is not None:
            os.setxattr(spare, ACCESS_LIST, access)
        else:
            try:
                os.removexattr(spare, ACCESS_LIST)
            except OSError as error:
                if error.errno not in NO_LIST:
                    raise
        os.chmod(spare, stat.S_IMODE(status.st_mode))


def _named(fd: int, *names: Path) -> bool:
    """Whether each of those names is still the open file's: a program that saves a file by putting a new one in its
    place takes the name away, and what the name then holds is that program's."""
    try:
        return all(os.path.samestat(os.fstat(fd), os.stat(name)) for name in names)
    except OSError:
        return False


def _put_back(fd: int, target: Path, held: bytes, spare: Path | None, new: bool) -> str:
    """After a write that stopped: make the file hold what it held again, and say what is left of it.

    `target` is the file's own name, not a link to it: the file that was written over is put back where it is,
    wherever the harness's name leads by now. Nothing is taken from a name that is no longer the file's: what
    another program saved there meanwhile stays. The name is looked at last, with nothing between the look and
    the step that takes it.
    """
    if new:
        # The command made the file, and it held nothing.
        with contextlib.suppress(OSError):
            if _named(fd, target):
                target.unlink()
        return LEFT
    if spare is None:
        return LEFT  # no byte of it was written over
    try:
        _fill(fd, held)
    except OSError:
        kept = f"what it held is in {spare}"
        if _named(fd, target):
            _like(fd, spare)
            try:
                # A file saved while the spare was made like this one has the name by now, and keeps it.
                if _named(fd, target):
                    os.replace(spare, target)
                    return LEFT
            except OSError:
                return kept
        try:
            if os.fstat(fd).st_nlink:
                return kept  # the file is somewhere under another name, written over: the spare is all it held
        except OSError:
            return kept
    with contextlib.suppress(OSError):
        spare.unlink()
    return LEFT


def _lock(fd: int, until: float) -> None:
    """Hold the file for this command alone, once any other that holds it is done; `BlockingIOError` after `until`."""
    while True:
        try:
            return fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.02)


def _open(path: Path, target: Path, edit: Edit) -> tuple[int, bool] | None:
    """Open the file to read and write it, making it if there is none: the open file, and whether it was made.

    None when the file is to stay as it is: there is none and none is to be written, or it cannot be opened to
    be written, on a disk that is read-only or as a file of another user, and holds what it should.
    """
    unwritable = HarnessError(f"{path} cannot be written: {LEFT}.")
    for _ in range(3):
        try:
            return os.open(target, os.O_RDWR), False
        except FileNotFoundError:
            if edit("") is None:
                return None
        except OSError as error:
            if edit(_read(path)) is None:
                return None
            raise unwritable from error
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise unwritable from error
        try:
            return os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666), True
        except FileExistsError:
            continue  # another command made it first: it is opened as it is
        except OSError as error:
            raise unwritable from error
        except BaseException:
            # Stopped, by an interruption, as the file was made and before its descriptor was had.
            _drop(target)
            raise
    raise unwritable


def _drop(target: Path, fd: int | None = None) -> None:
    """Remove the file this command made, opened as `fd` or not opened yet, when the command stops before it writes it.

    A file left holding nothing would be taken for one written by the next command, which would leave it as it is.
    It goes only while it holds nothing, under its lock and under its name: another command that holds the lock
    may be writing it, and keeps it; one that waits for the lock finds the name gone, and makes the file again.
    """
    with contextlib.suppress(OSError):
        opened = os.open(target, os.O_RDWR | os.O_NOFOLLOW) if fd is None else fd
        try:
            fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
            status = os.fstat(opened)
            if stat.S_ISREG(status.st_mode) and not status.st_size and _named(opened, target):
                target.unlink()
        finally:
            if fd is None:
                os.close(opened)


def _change(path: Path, edit: Edit) -> Path | None:
    """Give the file the text that `edit` makes of the text it holds, or leave it holding what it held.

    One command at a time: the file is locked from before it is read until what is written is on the disk.
    The path when the file was written, None when `edit` gave None and it was not.
    """
    until = time.monotonic() + WAIT
    while True:
        target = Path(os.path.realpath(path))  # where a link puts the file
        opened = _open(path, target, edit)
        if opened is None:
            return None
        fd, new = opened
        try:
            try:
                _lock(fd, until)
                named = _named(fd, path, target)
                if not named and time.monotonic() < until:
                    continue  # the name went to another file while this one was waited for
                if not named or not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError(errno.EINVAL, "not a file that stays where it is")
                held = _all(fd)
                text = held.decode("utf-8")
            except BlockingIOError as error:
                raise HarnessError(f"{path} is held by another program: {LEFT}.") from error
            except (OSError, UnicodeDecodeError) as error:
                raise HarnessError(f"{path} cannot be read: {LEFT}.") from error
            except BaseException:
                # Stopped before the file was read, by an interruption among others: not left if this command made it.
                if new:
                    _drop(target, fd)
                raise
            new = new and not held
            spare = None
            try:
                edited = edit(text)
                if edited is None:
                    _put_back(fd, target, held, None, new)
                    if new:
                        return None
                else:
                    content = edited.encode("utf-8")
                    if not new:
                        # What the file holds is whole in a spare beside it before a byte of it is written over.
                        spare = _spare(target, held)
                    _fill(fd, content)
            except BaseException as error:
                left = _put_back(fd, target, held, spare, new)
                if isinstance(error, (OSError, UnicodeEncodeError)):
                    raise HarnessError(f"{path} cannot be written: {left}.") from error
                raise
            if spare is not None:
                with contextlib.suppress(OSError):
                    spare.unlink()
            if _named(fd, path, target):
                return None if edited is None else path
            # Another program put a file of its own in this one's place meanwhile, while it was read or written:
            # that one is the file the harness reads, and it is edited, or found to need nothing.
            if time.monotonic() >= until:
                raise HarnessError(f"{path} is saved by another program again and again: {LEFT}.")
        finally:
            os.close(fd)


def _dump(value: Any, margin: str = "") -> str:
    """A value as JSON over several lines, each after the first behind `margin`.

    Half a surrogate pair, which a JSON text can name and UTF-8 cannot hold, is written as its
    escape: the value reads back as it was.
    """
    text = json.dumps(value, indent=2, ensure_ascii=False).replace("\n", "\n" + margin)
    return re.sub(r"[\ud800-\udfff]", lambda half: f"\\u{ord(half.group()):04x}", text)


def _held(path: Path, reader: str, settings: Any, member: str) -> dict[str, Any]:
    """The object that `member` of a settings file holds, an empty one when it has no such member."""
    held = settings.get(member, {}) if isinstance(settings, dict) else None
    if not isinstance(held, dict):
        raise HarnessError(f"{path} is not the JSON object {reader} reads: it is left as it is.")
    return held


def _claude_code(owned: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]) -> Path | None:
    """Write Claude Code's settings as `owned` makes them of what they hold and of their `env`, unless they are so."""
    path = claude_code_settings()

    def edit(text: str) -> str | None:
        try:
            settings = json.loads(text) if text.strip() else {}
        except (ValueError, RecursionError) as error:
            raise HarnessError(f"{path} is not valid JSON: {LEFT}.") from error
        wanted = owned(settings, _held(path, "Claude Code", settings, "env"))
        return None if wanted == settings else _dump(wanted) + "\n"

    return _change(path, edit)


def configure_claude_code(endpoint: str) -> Path | None:
    """Point Claude Code at the endpoint, with `rhi token` as its key helper."""
    owned = dict(zip(CLAUDE_CODE_ENV, (endpoint, str(AUTO_COMPACT_WINDOW)), strict=True))
    return _claude_code(
        lambda settings, environment: {**settings, "apiKeyHelper": " ".join(HELPER), "env": {**environment, **owned}}
    )


def clear_claude_code() -> Path | None:
    """Take out of Claude Code's settings the three a login owns."""

    def without(settings: dict[str, Any], environment: dict[str, Any]) -> dict[str, Any]:
        kept = {name: value for name, value in settings.items() if name != "apiKeyHelper"}
        if "env" in kept:
            kept["env"] = {name: value for name, value in environment.items() if name not in CLAUDE_CODE_ENV}
        return kept

    return _claude_code(without)


class _Member(NamedTuple):
    """One member of a JSON object in a file's text: its name, its value, and where it is."""

    name: str
    value: Any
    start: int  # where its name starts
    at: int  # where its value starts
    end: int  # where its value ends
    comma: int | None  # where the comma after it is; None when it has none, so only for the last


# What may stand between two tokens of a file of providers: white space and comments of either kind.
_BLANK = re.compile(r"(?:\s|//[^\n]*|/\*.*?\*/)*", re.DOTALL)
# A string, or what may be a number or a literal: `json.loads` says whether it is one.
_SCALAR = re.compile(r'"(?:[^"\\]|\\.)*"|[-+.\w]+')


def _past(text: str, at: int) -> int:
    """Where the next token starts, at that place or after it."""
    blank = _BLANK.match(text, at)
    return blank.end() if blank else at


def _scan(text: str, at: int) -> tuple[Any, int]:
    """The JSON value that starts there, with comments and trailing commas allowed, and where it ends.

    ValueError when it is not one.
    """
    if text.startswith("{", at):
        members, end = _object(text, at)
        return {member.name: member.value for member in members}, end
    if text.startswith("[", at):
        items = []
        at = _past(text, at + 1)
        while not text.startswith("]", at):
            item, at = _scan(text, at)
            items.append(item)
            at = _past(text, at)
            if text.startswith(",", at):
                at = _past(text, at + 1)
            elif not text.startswith("]", at):
                raise ValueError("an array with no end")
        return items, at + 1
    token = _SCALAR.match(text, at)
    if token is None:
        raise ValueError("no value")
    return json.loads(token.group()), token.end()


def _object(text: str, at: int) -> tuple[list[_Member], int]:
    """The members of the object that opens there, in the text's order, and where the object ends."""
    members = []
    at = _past(text, at + 1)
    while not text.startswith("}", at):
        start = at
        name, at = _scan(text, at)
        at = _past(text, at)
        if not isinstance(name, str) or not text.startswith(":", at):
            raise ValueError("a member with no name")
        value_at = _past(text, at + 1)
        value, end = _scan(text, value_at)
        at = _past(text, end)
        comma = at if text.startswith(",", at) else None
        if comma is not None:
            at = _past(text, comma + 1)
        elif not text.startswith("}", at):
            raise ValueError("an object with no end")
        members.append(_Member(name, value, start, value_at, end, comma))
    return members, at + 1


def _document(text: str) -> tuple[Any, int]:
    """What a file of providers holds, and where that value starts in its text, after a byte order mark if any."""
    start = _past(text, 1 if text.startswith("\ufeff") else 0)
    value, end = _scan(text, start)
    if _past(text, end) != len(text):
        raise ValueError("text after the value")
    return value, start


def _insert(text: str, at: int, members: list[_Member], name: str, value: Any, depth: int) -> str:
    """The text with one more member, the first, in the object that opens at `at`, `depth` objects deep."""
    margin = "  " * depth
    member = f"\n{margin}{json.dumps(name)}: {_dump(value, margin)}"
    return text[: at + 1] + member + ("," if members else "\n" + margin[2:]) + text[at + 1 :]


def _cut(text: str, members: list[_Member], index: int) -> str:
    """The text without one member of an object, and without the comma that set it apart from the others."""
    member = members[index]
    start, end = member.start, member.end if member.comma is None else member.comma + 1
    # Its lines go whole when they hold nothing else.
    first, last = text.rfind("\n", 0, start) + 1, text.find("\n", end)
    last = len(text) if last < 0 else last + 1
    if not text[first:start].strip() and not text[end:last].strip():
        start, end = first, last
    text = text[:start] + text[end:]
    before = members[index - 1].comma if index and member.comma is None else None
    return text if before is None else text[:before] + text[before + 1 :]


def _with_provider(text: str, start: int, member: str, entry: dict[str, Any] | None) -> str:
    """The text of a file of providers with the provider `rhi` set to `entry`, or taken out when `entry` is None."""
    holder = next((one for one in reversed(_object(text, start)[0]) if one.name == member), None)
    if holder is None:
        return _insert(text, start, _object(text, start)[0], member, {NAME: entry}, 1)
    while True:
        providers = _object(text, holder.at)[0]
        # A name the file gives twice holds its last value: that one is set, and each one is taken out.
        ours = [index for index, one in enumerate(providers) if one.name == NAME]
        if entry is None and ours:
            text = _cut(text, providers, ours[-1])
        elif entry is None:
            return text
        elif ours:
            one = providers[ours[-1]]
            margin = text[text.rfind("\n", 0, one.start) + 1 : one.start]
            return text[: one.at] + _dump(entry, "" if margin.strip() else margin) + text[one.end :]
        else:
            return _insert(text, holder.at, providers, NAME, entry, 2)


def _set_provider(path: Path, reader: str, member: str, entry: dict[str, Any] | None) -> Path | None:
    """Set the provider `rhi` of a file of providers to `entry`, or take it out, whoever wrote it, when `entry` is None.

    The text of every other provider and setting stays as it is, with its comments.
    """

    def edit(text: str) -> str | None:
        try:
            settings, start = _document(text) if text.strip() else ({}, 0)
        except (ValueError, RecursionError) as error:
            raise HarnessError(f"{path} is not valid JSON: {LEFT}.") from error
        providers = _held(path, reader, settings, member)
        if (entry is None and NAME not in providers) or (entry is not None and providers.get(NAME) == entry):
            return None
        others = {name: value for name, value in providers.items() if name != NAME}
        wanted = {**settings, member: others if entry is None else {**others, NAME: entry}}
        try:
            edited = _with_provider(text, start, member, entry) if text.strip() else _dump(wanted) + "\n"
            after = _document(edited)[0]
        except (ValueError, RecursionError):
            edited, after = text, None
        if after != wanted:
            raise HarnessError(f"{path} holds its providers in a form that rhi cannot change: {LEFT}.")
        return edited

    return _change(path, edit)


def configure_opencode(endpoint: str) -> Path | None:
    """Give OpenCode the student guide's provider `rhi` for the endpoint."""
    return _set_provider(opencode_config(), "OpenCode", OPENCODE_PROVIDERS, opencode_entry(endpoint))


def clear_opencode() -> Path | None:
    """Take the provider `rhi` out of OpenCode's configuration."""
    return _set_provider(opencode_config(), "OpenCode", OPENCODE_PROVIDERS, None)


def configure_pi(endpoint: str) -> Path | None:
    """Give Pi the student guide's provider `rhi` for the endpoint."""
    return _set_provider(pi_models(), "Pi", PI_PROVIDERS, pi_entry(endpoint))


def clear_pi() -> Path | None:
    """Take the provider `rhi` out of Pi's providers."""
    return _set_provider(pi_models(), "Pi", PI_PROVIDERS, None)


def _profile(path: Path, text: str) -> dict[str, Any]:
    """What the text of Codex's profile holds."""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise HarnessError(f"{path} is not valid TOML: {LEFT}.") from error


def _stale(profile: Mapping[str, Any]) -> dict[Table, dict[str, Any]]:
    """The withdrawn settings a profile holds, at the value an earlier login wrote."""
    return {table: values for table, values in _owned(profile, WITHDRAWN).items() if values == WITHDRAWN[table]}


def _unchangeable(path: Path, then: str) -> HarnessError:
    return HarnessError(
        f"{path} holds its settings in a form that rhi cannot change, so it is left as it is: "
        f"remove its settings {' and '.join(CODEX_OWNED[TOP])} and its table {'.'.join(PROVIDER)} yourself{then}."
    )


def configure_codex(endpoint: str, model: str) -> Path | None:
    """Give Codex the profile `rhi`: the endpoint as its provider, `rhi token` and the model, and no stream timeout."""
    path = codex_profile()
    wanted: dict[Table, dict[str, Any]] = {
        TOP: {"model_provider": NAME, "model": model},
        PROVIDER: {"name": NAME, "base_url": endpoint + "/v1", "wire_api": "responses"},
        AUTH: {"command": HELPER[0], "args": list(HELPER[1:])},
    }

    def edit(text: str) -> str | None:
        before = _profile(path, text)
        stale = _stale(before)
        if _owned(before, wanted) == wanted and not stale:
            return None

        lines = text.removesuffix("\n").split("\n") if text else []
        try:
            for table, values in wanted.items():
                held = _table(before, table)
                _set(
                    lines, table, {key: value for key, value in values.items() if key not in held or held[key] != value}
                )
            _take_out(lines, stale)
            edited = "\n".join(lines) + "\n"
            after = tomllib.loads(edited)
        except tomllib.TOMLDecodeError:
            edited, after = text, None
        # What the login may change: its own settings, and the withdrawn ones it removes.
        changed = {table: {**values, **stale.get(table, {})} for table, values in wanted.items()}
        if (
            after is None
            or _owned(after, wanted) != wanted
            or any(_owned(after, stale).values())
            or _others(after, changed) != _others(before, changed)
        ):
            raise _unchangeable(path, ", then run the command again")
        return edited

    return _change(path, edit)


def clear_codex() -> Path | None:
    """Take out of Codex's profile `rhi` the settings a login owns, and the tables that leaves with no line."""
    path = codex_profile()

    def edit(text: str) -> str | None:
        before = _profile(path, text)
        stale = _stale(before)
        # What goes: every owned setting the profile holds, and the withdrawn ones at a login's value.
        gone = {table: (*keys, *stale.get(table, {})) for table, keys in CODEX_OWNED.items()}
        if not any(_owned(before, gone).values()):
            return None

        lines = text.removesuffix("\n").split("\n")
        try:
            _take_out(lines, gone)
            while lines and not lines[-1].strip():
                lines.pop()
            edited = "".join(line + "\n" for line in lines)
            after = tomllib.loads(edited)
        except tomllib.TOMLDecodeError:
            edited, after = text, None
        if after is None or any(_owned(after, gone).values()) or _others(after, gone) != _others(before, gone):
            raise _unchangeable(path, "")
        return edited

    return _change(path, edit)


def _table(document: Mapping[str, Any], table: Table) -> Mapping[str, Any]:
    """The table at that path of a parsed file; an empty one when the file has none."""
    at: Any = document
    for name in table:
        at = at.get(name) if isinstance(at, dict) else None
    return at if isinstance(at, dict) else {}


def _owned(document: Mapping[str, Any], wanted: Mapping[Table, Iterable[str]]) -> dict[Table, dict[str, Any]]:
    """What a parsed file holds for the settings a login owns."""
    return {
        table: {key: held[key] for key in values if key in held}
        for table, values in wanted.items()
        for held in [_table(document, table)]
    }


def _names(wanted: Mapping[Table, Iterable[str]]) -> set[Table]:
    """The full name of each of those settings: its table's, then its key."""
    return {(*table, key) for table, keys in wanted.items() for key in keys}


def _without(held: Mapping[str, Any], names: Iterable[Table]) -> dict[str, Any]:
    """A table without the settings of those names, and without the tables on their way that this leaves empty."""
    rest = copy.deepcopy(dict(held))
    # The deepest first: a table goes only once the tables under it have.
    for name in sorted(names, key=len, reverse=True):
        path = [rest]
        for part in name[:-1]:
            inner = path[-1].get(part)
            if not isinstance(inner, dict):
                break
            path.append(inner)
        else:
            path[-1].pop(name[-1], None)
        for depth in range(len(path) - 1, 0, -1):
            if not path[depth]:
                del path[depth - 1][name[depth - 1]]
    return rest


def _others(document: Mapping[str, Any], wanted: Mapping[Table, Iterable[str]]) -> dict[str, Any]:
    """A parsed file without the settings a login owns, and without the tables that leaves empty."""
    return _without(document, _names(wanted))


def _value(value: Any) -> str:
    """A value as TOML writes it on one line."""
    if isinstance(value, dict):
        members = (
            f"{name if _BARE.fullmatch(name) else _value(name)} = {_value(item)}" for name, item in value.items()
        )
        return "{ " + ", ".join(members) + " }" if value else "{}"
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, str):
        # JSON's escapes are TOML's; the one character JSON leaves as it is and TOML does not take is escaped.
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, bool):
        return "true" if value else "false"
    return value.isoformat() if hasattr(value, "isoformat") else repr(value)  # a date or a time, or a number


# A key with no dot, as TOML lets a file write it: bare, or between quotes of either kind.
_BARE = re.compile(r"[A-Za-z0-9_-]+")
_PART = rf"""(?:{_BARE.pattern}|"(?:[^"\\]|\\.)*"|'[^']*')"""
_DOTTED = rf"{_PART}(?:[ \t]*\.[ \t]*{_PART})*"
# The line of a table's header, of one table or of an array of them, and the start of a setting, up to its `=`.
_HEADER = re.compile(rf"\s*(\[\[?)\s*({_DOTTED})\s*\]\]?\s*(?:#.*)?")
_SETTING = re.compile(rf"\s*({_DOTTED})\s*=")


class _Statement(NamedTuple):
    """One statement of a profile's lines: a table's header, or a setting."""

    start: int  # its first line
    stop: int  # the line after its last: a value written over several lines is one setting
    header: bool
    table: Table | None  # the table it is in, or the one it opens; None in an array of tables, which holds none of ours
    name: Table | None  # a setting's full name, its table's and then its key's, dotted or not
    key: str  # a setting's key as the file writes it, up to the `=`


def _continued(lines: list[str]) -> list[bool]:
    """For each line, whether it goes on with a value an earlier line opened, a string over several lines or an
    array, and so starts no statement of its own."""
    marks = []
    quote = ""  # the three quotes that end the string that is open
    depth = 0  # how many brackets and braces are open
    for line in lines:
        marks.append(bool(quote) or depth > 0)
        at = 0
        while at < len(line):
            char = line[at]
            if quote and line.startswith(quote, at):
                # The string ends with the last three of up to five quotes: one or two before them are its own.
                more = line[at + 3 : at + 5]
                at += 3 + len(more) - len(more.lstrip(char))
                quote = ""
            elif quote:
                at += 2 if char == "\\" and quote == '"""' else 1
            elif char == "#":
                break
            elif line.startswith(('"""', "'''"), at):
                quote = line[at : at + 3]
                at += 3
            elif char in "\"'":
                # A string of one line: to its closing quote.
                at += 1
                while at < len(line) and line[at] != char:
                    at += 2 if line[at] == "\\" and char == '"' else 1
                at += 1
            else:
                depth = max(0, depth + (char in "[{") - (char in "]}"))
                at += 1
    return marks


def _parts(key: str) -> Table | None:
    """The names a dotted key is made of, as TOML reads them; None when it is no key."""
    try:
        at: Any = tomllib.loads(key + " = 0")
    except tomllib.TOMLDecodeError:
        return None
    parts = []
    while isinstance(at, dict):
        ((part, at),) = at.items()
        parts.append(part)
    return tuple(parts)


def _statements(lines: list[str]) -> list[_Statement]:
    """The headers and the settings of a profile's lines, in the file's order.

    A line counts only where a statement starts (`_continued`): what the lines of a string or of an array look
    like is nothing to the editor.
    """
    starts = [index for index, continued in enumerate(_continued(lines)) if not continued]
    found = []
    table: Table | None = TOP
    for start, stop in itertools.pairwise([*starts, len(lines)]):
        header, setting = _HEADER.fullmatch(lines[start]), _SETTING.match(lines[start])
        if header:
            table = _parts(header[2]) if header[1] == "[" else None
            found.append(_Statement(start, stop, True, table, None, ""))
        elif setting:
            parts = _parts(setting[1])
            name = None if table is None or parts is None else (*table, *parts)
            found.append(_Statement(start, stop, False, table, name, setting[0]))
    return found


def _take_out(lines: list[str], gone: Mapping[Table, Iterable[str]]) -> None:
    """Take those settings out of a profile's lines, however the file writes each: under its table's header, with a
    dotted key under a table above, or in an inline table, which is written again without it. A header whose section
    this leaves with no line goes too, as the provider's and its helper's do."""
    names = _names(gone)
    emptied: set[Table | None] = {PROVIDER, AUTH}
    for statement in reversed(_statements(lines)):
        name = statement.name
        if name is None:
            continue
        inside = {full[len(name) :] for full in names if full[: len(name)] == name}
        if () in inside:
            lines[statement.start : statement.stop] = []
        elif inside:
            # An inline table that holds some of them: the setting's own key leads to it.
            held: Any = tomllib.loads("\n".join(lines[statement.start : statement.stop]))
            for part in name[len(statement.table or ()) :]:
                held = held[part]
            kept = _without(held, inside) if isinstance(held, dict) else held
            if kept == held:
                continue
            lines[statement.start : statement.stop] = [f"{statement.key} {_value(kept)}"] if kept else []
        else:
            continue
        emptied.add(statement.table)
    end = len(lines)
    for statement in reversed(_statements(lines)):
        if not statement.header:
            continue
        if statement.table in emptied and not any(line.strip() for line in lines[statement.stop : end]):
            del lines[statement.start : end]
        end = statement.start


def _set(lines: list[str], table: Table, values: Mapping[str, Any]) -> None:
    """Set the keys of one table in a profile's lines: each where the file sets it; a new one in the table's section,
    or after the dotted keys that make the table under a table above, or in a new section at the end."""
    new = dict(values)
    for statement in reversed(_statements(lines)):
        if statement.name is not None and statement.name[:-1] == table and statement.name[-1] in new:
            lines[statement.start : statement.stop] = [f"{statement.key} {_value(new.pop(statement.name[-1]))}"]
    if not new:
        return
    statements = _statements(lines)
    headers = [statement for statement in statements if statement.header]
    opened = next((header for header in headers if header.table == table), None)
    # A setting whose dotted key goes through the table: TOML takes the table's other keys only beside it.
    dotted = next(
        (
            one
            for one in reversed(statements)
            if one.name is not None and one.table is not None and one.name[: len(table)] == table
            if len(one.table) < len(table) < len(one.name)
        ),
        None,
    )
    if opened is not None or table == TOP:
        start = opened.start if opened else -1
        end = next((header.start for header in headers if header.start > start), len(lines))
        # After the section's last line that holds something, so above the blank lines that end it.
        below = max((index for index in range(start + 1, end) if lines[index].strip()), default=start) + 1
        lines[below:below] = [f"{key} = {_value(value)}" for key, value in new.items()]
    elif dotted is not None and dotted.table is not None:
        prefix = ".".join(table[len(dotted.table) :])
        lines[dotted.stop : dotted.stop] = [f"{prefix}.{key} = {_value(value)}" for key, value in new.items()]
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"[{'.'.join(table)}]")
        lines.extend(f"{key} = {_value(value)}" for key, value in new.items())
