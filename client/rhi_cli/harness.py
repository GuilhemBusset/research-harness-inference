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

Codex's profile is edited as text, a line per owned setting, so the comments and the layout of what
a student added to it stay. The result is then read back: it is written only if the owned settings
are right, or gone, the withdrawn one is gone and every other setting is what it was.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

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


def _write(path: Path, text: str) -> None:
    # In place, so that a file a student keeps as a link, or with a mode of their own, stays so.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as error:
        raise HarnessError(f"{path} cannot be written.") from error


def _settings(path: Path, reader: str, member: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """A JSON settings file as an object, an empty one when there is no file, and the object its `member` holds."""
    text = _read(path)
    try:
        settings = json.loads(text) if text.strip() else {}
    except ValueError as error:
        raise HarnessError(f"{path} is not valid JSON: it is left as it is.") from error
    held = settings.get(member, {}) if isinstance(settings, dict) else None
    if not isinstance(held, dict):
        raise HarnessError(f"{path} is not the JSON object {reader} reads: it is left as it is.")
    return settings, held


def _rewrite(path: Path, settings: dict[str, Any], wanted: dict[str, Any]) -> Path | None:
    """Write a JSON settings file as `wanted`, unless that is what it holds; its path when it was written."""
    if wanted == settings:
        return None
    _write(path, json.dumps(wanted, indent=2, ensure_ascii=False) + "\n")
    return path


def configure_claude_code(endpoint: str) -> Path | None:
    """Point Claude Code at the endpoint, with `rhi token` as its key helper."""
    path = claude_code_settings()
    settings, environment = _settings(path, "Claude Code", "env")
    owned = dict(zip(CLAUDE_CODE_ENV, (endpoint, str(AUTO_COMPACT_WINDOW)), strict=True))
    return _rewrite(path, settings, {**settings, "apiKeyHelper": " ".join(HELPER), "env": {**environment, **owned}})


def clear_claude_code() -> Path | None:
    """Take out of Claude Code's settings the three a login owns."""
    path = claude_code_settings()
    settings, environment = _settings(path, "Claude Code", "env")
    kept = {name: value for name, value in settings.items() if name != "apiKeyHelper"}
    if "env" in kept:
        kept["env"] = {name: value for name, value in environment.items() if name not in CLAUDE_CODE_ENV}
    return _rewrite(path, settings, kept)


def _configure_provider(path: Path, reader: str, member: str, entry: dict[str, Any]) -> Path | None:
    """Set the provider `rhi` of a JSON file of providers, and keep every other provider and setting."""
    settings, providers = _settings(path, reader, member)
    return _rewrite(path, settings, {**settings, member: {**providers, NAME: entry}})


def _clear_provider(path: Path, reader: str, member: str) -> Path | None:
    """Take the provider `rhi` out of a JSON file of providers, whoever wrote it."""
    settings, providers = _settings(path, reader, member)
    if NAME not in providers:
        return None
    kept = {name: value for name, value in providers.items() if name != NAME}
    return _rewrite(path, settings, {**settings, member: kept})


def configure_opencode(endpoint: str) -> Path | None:
    """Give OpenCode the student guide's provider `rhi` for the endpoint."""
    return _configure_provider(opencode_config(), "OpenCode", OPENCODE_PROVIDERS, opencode_entry(endpoint))


def clear_opencode() -> Path | None:
    """Take the provider `rhi` out of OpenCode's configuration."""
    return _clear_provider(opencode_config(), "OpenCode", OPENCODE_PROVIDERS)


def configure_pi(endpoint: str) -> Path | None:
    """Give Pi the student guide's provider `rhi` for the endpoint."""
    return _configure_provider(pi_models(), "Pi", PI_PROVIDERS, pi_entry(endpoint))


def clear_pi() -> Path | None:
    """Take the provider `rhi` out of Pi's providers."""
    return _clear_provider(pi_models(), "Pi", PI_PROVIDERS)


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


def _section(lines: list[str], table: Table) -> tuple[int, int] | None:
    """Where one table's section is in the file's lines: its header's line (-1 for the top level,
    whose section is the lines before the first table) and the line after its last; None when the
    file has no such section."""
    name = r"\s*\.\s*".join(map(_key, table))
    header = re.compile(rf"\s*\[\s*{name}\s*\]\s*(?:#.*)?")
    start = next((index for index, line in enumerate(lines) if header.fullmatch(line)), None) if table else -1
    if start is None:
        return None
    end = next((index for index in range(start + 1, len(lines)) if lines[index].lstrip().startswith("[")), len(lines))
    return start, end


def _remove(lines: list[str], table: Table, keys: Iterable[str]) -> None:
    """Take the lines that set those keys out of one table's section."""
    start, end = _section(lines, table) or (0, 0)
    settings = [_setting(key) for key in keys]
    lines[start + 1 : end] = [
        line for line in lines[start + 1 : end] if not any(setting.match(line) for setting in settings)
    ]


def _drop_empty(lines: list[str], table: Table) -> None:
    """Take a table's header out of the file's lines, with the blank lines under it, when its section holds no other."""
    start, end = _section(lines, table) or (-1, 0)
    if start >= 0 and not any(line.strip() for line in lines[start + 1 : end]):
        del lines[start:end]


def _set(lines: list[str], table: Table, values: Mapping[str, Any]) -> None:
    """Set the keys of one table in the file's lines: in its section when it has one, in a new one at the end."""
    if not values:
        return
    start, end = _section(lines, table) or (None, 0)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"[{'.'.join(table)}]")
        lines.extend(f"{key} = {_value(value)}" for key, value in values.items())
        return
    added = []
    for key, value in values.items():
        setting = _setting(key)
        at = next((index for index in range(start + 1, end) if setting.match(lines[index])), None)
        if at is None:
            added.append(f"{key} = {_value(value)}")
        else:
            lines[at] = f"{key} = {_value(value)}"
    # After the section's last line that holds something, so above the blank lines that end it.
    below = max((index for index in range(start + 1, end) if lines[index].strip()), default=start) + 1
    lines[below:below] = added
