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

A line of the profile counts as a table's header or as a setting only where a statement starts
(`_continued`): a string or an array written over several lines is one setting, and what its lines
look like is nothing to the editor.

**Writing.** A file is written in place (`_write`), so that one a student keeps as a link, or
with a mode of their own, stays so, and stays the same file. Nothing is cut off it before its new
content is all there, and a write that stops part of the way, on a full disk for one, puts back
what it wrote over. Where the file takes no write any more, so not that one either, a new file
beside it, with what it held and its mode, takes its name: either way the file's content is what
it was, byte for byte.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import re
import secrets
import tomllib
from collections.abc import Iterable, Mapping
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
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as error:
        raise HarnessError(f"{path} cannot be read: it is left as it is.") from error


def _fill(file: io.FileIO, content: bytes, size: int) -> None:
    """Write that content from the file's start, and make the file that long."""
    file.seek(0)
    rest = memoryview(content)
    while rest:
        rest = rest[file.write(rest) or 0 :]
    file.truncate(size)


def _put_back(path: Path, file: io.FileIO, before: bytes | None) -> bool:
    """Undo a write that stopped part of the way: the file holds `before` again, or is gone when it was not there
    (`before` is None). Whether it was undone."""
    target = Path(os.path.realpath(path))  # where a link put the file
    beside = target.with_name(f".{target.name}.{secrets.token_hex(8)}")
    try:
        if before is None:
            target.unlink()
            return True
        try:
            _fill(file, before[: file.tell()], len(before))
        except OSError:
            # The file takes no write: a new one, with what it held and its mode, takes its name.
            with open(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as spare:
                os.fchmod(spare.fileno(), os.fstat(file.fileno()).st_mode & 0o7777)
                spare.write(before)
                spare.flush()
                os.fsync(spare.fileno())
            os.replace(beside, target)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            beside.unlink()
        return False


def _write(path: Path, text: str) -> None:
    """Give the file that content, in place, or leave it as it was."""
    left = "it is left as it is"
    try:
        content = text.encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with open(os.open(os.fspath(path), os.O_RDWR | os.O_CREAT, 0o666), "r+b", buffering=0) as file:
            before = None if new else file.read()
            try:
                _fill(file, content, len(content))
            except OSError:
                if not _put_back(path, file, before):
                    left = "what the write changed of it could not be put back"
                raise
    except (OSError, UnicodeEncodeError) as error:
        raise HarnessError(f"{path} cannot be written: {left}.") from error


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


def _settings(path: Path) -> Any:
    """What Claude Code's settings file holds, an empty object when there is no file."""
    text = _read(path)
    try:
        return json.loads(text) if text.strip() else {}
    except (ValueError, RecursionError) as error:
        raise HarnessError(f"{path} is not valid JSON: it is left as it is.") from error


def _rewrite(path: Path, settings: Any, wanted: dict[str, Any]) -> Path | None:
    """Write Claude Code's settings as `wanted`, unless that is what they hold; the path when it was written."""
    if wanted == settings:
        return None
    _write(path, _dump(wanted) + "\n")
    return path


def configure_claude_code(endpoint: str) -> Path | None:
    """Point Claude Code at the endpoint, with `rhi token` as its key helper."""
    path = claude_code_settings()
    settings = _settings(path)
    environment = _held(path, "Claude Code", settings, "env")
    owned = dict(zip(CLAUDE_CODE_ENV, (endpoint, str(AUTO_COMPACT_WINDOW)), strict=True))
    return _rewrite(path, settings, {**settings, "apiKeyHelper": " ".join(HELPER), "env": {**environment, **owned}})


def clear_claude_code() -> Path | None:
    """Take out of Claude Code's settings the three a login owns."""
    path = claude_code_settings()
    settings = _settings(path)
    environment = _held(path, "Claude Code", settings, "env")
    kept = {name: value for name, value in settings.items() if name != "apiKeyHelper"}
    if "env" in kept:
        kept["env"] = {name: value for name, value in environment.items() if name not in CLAUDE_CODE_ENV}
    return _rewrite(path, settings, kept)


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
    text = _read(path)
    try:
        settings, start = _document(text) if text.strip() else ({}, 0)
    except (ValueError, RecursionError) as error:
        raise HarnessError(f"{path} is not valid JSON: it is left as it is.") from error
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
        raise HarnessError(f"{path} holds its providers in a form that rhi cannot change: it is left as it is.")
    _write(path, edited)
    return path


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


def _profile(path: Path) -> tuple[str, dict[str, Any]]:
    """Codex's profile: its text, empty when there is no file, and what it holds."""
    text = _read(path)
    try:
        return text, tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise HarnessError(f"{path} is not valid TOML: it is left as it is.") from error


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
    text, before = _profile(path)
    wanted: dict[Table, dict[str, Any]] = {
        TOP: {"model_provider": NAME, "model": model},
        PROVIDER: {"name": NAME, "base_url": endpoint + "/v1", "wire_api": "responses"},
        AUTH: {"command": HELPER[0], "args": list(HELPER[1:])},
    }
    stale = _stale(before)
    if _owned(before, wanted) == wanted and not stale:
        return None

    lines = text.removesuffix("\n").split("\n") if text else []
    for table, values in wanted.items():
        held = _table(before, table)
        _set(lines, table, {key: value for key, value in values.items() if key not in held or held[key] != value})
    for table, values in stale.items():
        _remove(lines, table, values)
    edited = "\n".join(lines) + "\n"
    try:
        after = tomllib.loads(edited)
    except tomllib.TOMLDecodeError:
        after = None
    # What the login may change: its own settings, and the withdrawn ones it removes.
    changed = {table: {**values, **stale.get(table, {})} for table, values in wanted.items()}
    if (
        after is None
        or _owned(after, wanted) != wanted
        or any(_owned(after, stale).values())
        or _others(after, changed) != _others(before, changed)
    ):
        raise _unchangeable(path, ", then run the command again")
    _write(path, edited)
    return path


def clear_codex() -> Path | None:
    """Take out of Codex's profile `rhi` the settings a login owns, and the tables that leaves with no line."""
    path = codex_profile()
    text, before = _profile(path)
    stale = _stale(before)
    # What goes: every owned setting the profile holds, and the withdrawn ones at a login's value.
    gone = {table: (*keys, *stale.get(table, {})) for table, keys in CODEX_OWNED.items()}
    if not any(_owned(before, gone).values()):
        return None

    lines = text.removesuffix("\n").split("\n")
    # The deepest table first: a table goes only once the tables under it have.
    for table in sorted(gone, key=len, reverse=True):
        _remove(lines, table, gone[table])
        _drop_empty(lines, table)
    while lines and not lines[-1].strip():
        lines.pop()
    edited = "".join(line + "\n" for line in lines)
    try:
        after = tomllib.loads(edited)
    except tomllib.TOMLDecodeError:
        after = None
    if after is None or any(_owned(after, gone).values()) or _others(after, gone) != _others(before, gone):
        raise _unchangeable(path, "")
    _write(path, edited)
    return path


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


def _others(document: Mapping[str, Any], wanted: Mapping[Table, Iterable[str]]) -> dict[str, Any]:
    """A parsed file without the settings a login owns, and without the tables that leaves empty."""
    rest = copy.deepcopy(dict(document))
    for table in sorted(wanted, key=len, reverse=True):
        path = [rest]
        for name in table:
            inner = path[-1].get(name)
            if not isinstance(inner, dict):
                break
            path.append(inner)
        else:
            for key in wanted[table]:
                path[-1].pop(key, None)
        for depth in range(len(path) - 1, 0, -1):
            if not path[depth]:
                del path[depth - 1][table[depth - 1]]
    return rest


def _value(value: Any) -> str:
    """A string, an integer or a list of them as TOML writes it."""
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def _key(name: str) -> str:
    """A pattern for one key as TOML lets a file write it: bare, or between quotes of either kind."""
    name = re.escape(name)
    return rf"""(?:{name}|"{name}"|'{name}')"""


def _setting(key: str) -> re.Pattern[str]:
    """A pattern for the start of a line that sets that key."""
    return re.compile(rf"\s*{_key(key)}\s*=")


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
            if quote:
                closed = line.startswith(quote, at)
                at += 3 if closed else 2 if char == "\\" and quote == '"""' else 1
                quote = "" if closed else quote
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


def _section(lines: list[str], table: Table) -> tuple[int, int] | None:
    """Where one table's section is in the file's lines: its header's line (-1 for the top level,
    whose section is the lines before the first table) and the line after its last; None when the
    file has no such section."""
    name = r"\s*\.\s*".join(map(_key, table))
    header = re.compile(rf"\s*\[\s*{name}\s*\]\s*(?:#.*)?")
    # The lines a table's header may be on: the ones that start a statement.
    starts = [index for index, continued in enumerate(_continued(lines)) if not continued]
    start = next((index for index in starts if header.fullmatch(lines[index])), None) if table else -1
    if start is None:
        return None
    end = next((index for index in starts if index > start and lines[index].lstrip().startswith("[")), len(lines))
    return start, end


def _settings_of(lines: list[str], table: Table, keys: Iterable[str]) -> list[tuple[int, int, str]]:
    """The settings of those keys in one table's section, the last first: the line each starts on, the line after
    its last, a setting over several lines being one, and its key."""
    start, end = _section(lines, table) or (0, 0)
    continued = _continued(lines)
    found = []
    for at in range(start + 1, end):
        key = None if continued[at] else next((key for key in keys if _setting(key).match(lines[at])), None)
        if key is not None:
            stop = next((index for index in range(at + 1, end) if not continued[index]), end)
            found.append((at, stop, key))
    return found[::-1]


def _remove(lines: list[str], table: Table, keys: Iterable[str]) -> None:
    """Take the lines of the settings of those keys out of one table's section."""
    for at, stop, _ in _settings_of(lines, table, tuple(keys)):
        del lines[at:stop]


def _drop_empty(lines: list[str], table: Table) -> None:
    """Take a table's header out of the file's lines, with the blank lines under it, when its section holds no other."""
    start, end = _section(lines, table) or (-1, 0)
    if start >= 0 and not any(line.strip() for line in lines[start + 1 : end]):
        del lines[start:end]


def _set(lines: list[str], table: Table, values: Mapping[str, Any]) -> None:
    """Set the keys of one table in the file's lines: in its section when it has one, in a new one at the end."""
    if not values:
        return
    if _section(lines, table) is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"[{'.'.join(table)}]")
        lines.extend(f"{key} = {_value(value)}" for key, value in values.items())
        return
    # Each key where the section sets it first, from the last line up so that the lines above keep their place.
    first = {key: (at, stop) for at, stop, key in _settings_of(lines, table, tuple(values))}
    for key, (at, stop) in sorted(first.items(), key=lambda held: held[1], reverse=True):
        lines[at:stop] = [f"{key} = {_value(values[key])}"]
    start, end = _section(lines, table) or (0, 0)
    # After the section's last line that holds something, so above the blank lines that end it.
    below = max((index for index in range(start + 1, end) if lines[index].strip()), default=start) + 1
    lines[below:below] = [f"{key} = {_value(value)}" for key, value in values.items() if key not in first]
