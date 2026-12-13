"""The check for AWS's Session Manager plugin, which `rhi host ssh` starts (agent hosts, sections 6.1 and 6.2).

The plugin is AWS's and not a Python package, so the CLI cannot bring it: the proxy calls `check`
before it asks the API for anything, so that a student without a plugin it can start is not handed
a session for nothing. `check` returns the plugin's path, or raises `PluginRefused` with a fixed
sentence:

1. It finds `session-manager-plugin` on the `PATH`, `session-manager-plugin.exe` on Windows.
2. It looks for a logging configuration, before it starts the plugin at all: the plugin reads one
   if it exists, and then writes the signed address to its log. On Linux and macOS it is
   `PLUGIN_LOGGING`; on Windows it is `seelog.xml` beside the plugin's program, beside the file a
   link to it leads to, and in the installer's folder under the system's program files. Any file
   there counts, whatever it holds. The file is the student's: the check never opens, changes or
   removes it, and says which one to remove.
3. It reads the version the plugin prints for `--version`, four numbers, and refuses one it cannot
   read and one below `MINIMUM_PLUGIN`. The plugin is started in `environ` without any variable
   whose name begins with `AWS_` (`without_aws`): a student's own AWS credentials never reach it
   (section 6.2).

No sentence carries an address, a path of the student's machine, or anything the plugin printed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

PLUGIN = "session-manager-plugin"
EXECUTABLE = ".exe"
# The version S13's run `linux` connected with, handing the session over through the environment
# variable (docs/measurements/s13.md). AWS's own minimum, the release that signs the opening, is
# 1.2.764.0 (section 6.2): choosing it instead is this one constant.
MINIMUM_PLUGIN = (1, 2, 896, 0)
MINIMUM = ".".join(str(part) for part in MINIMUM_PLUGIN)
# Seconds the plugin is given to print its version.
PLUGIN_TIMEOUT = 10
VERSION = re.compile(r"\d+(\.\d+){3}")

# Where the plugin reads its logging configuration on Linux and on macOS, wherever it is installed.
PLUGIN_LOGGING = Path("/usr/local/sessionmanagerplugin/seelog.xml")
SEELOG = "seelog.xml"
# The variable that names the system's program files on Windows, and the installer's folder in it.
PROGRAM_FILES = "ProgramFiles"
PLUGIN_FOLDER = ("Amazon", "SessionManagerPlugin")

INSTALL = (
    f"Install AWS's Session Manager plugin, version {MINIMUM} or later, from AWS's own installers, "
    "as the student guide's section on hosts says."
)
MISSING = f"The Session Manager plugin is not on the PATH. {INSTALL}"
UNREAD = f"The Session Manager plugin did not give its version in the form {MINIMUM}. {INSTALL}"
BELOW = f"The Session Manager plugin is older than {MINIMUM}. {INSTALL}"

_LOGS = (
    "The Session Manager plugin has a logging configuration, with which it would write the session's "
    "signed address to its log: remove {place}, and start again."
)
LOGGING_FIXED = _LOGS.format(place=str(PLUGIN_LOGGING))
LOGGING_BESIDE = _LOGS.format(place=f"the file {SEELOG} beside the plugin's program")
LOGGING_TARGET = _LOGS.format(place=f"the file {SEELOG} beside the program the plugin's link leads to")
LOGGING_INSTALLER = _LOGS.format(
    place=f"the file {SEELOG} in Amazon\\SessionManagerPlugin under the system's program files"
)

WINDOWS = "win32"
# The variables the plugin is never given: a student's own AWS credentials and configuration.
AWS_VARIABLES = "AWS_"


class PluginRefused(Exception):
    """The plugin cannot be started; the message is one of the module's fixed sentences."""


def is_windows(platform: str) -> bool:
    return platform.startswith(WINDOWS)


def find(platform: str = sys.platform, environ: Mapping[str, str] = os.environ) -> Path | None:
    """The plugin's program on the `PATH` of `environ`, by the name its system gives it, or None."""
    name = PLUGIN + EXECUTABLE if is_windows(platform) else PLUGIN
    found = shutil.which(name, path=environ.get("PATH", ""))
    return None if found is None else Path(os.path.abspath(found))


def logging_places(
    found: Path,
    platform: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
    logging: Path = PLUGIN_LOGGING,
) -> list[tuple[Path, str]]:
    """Where the plugin at `found` reads a logging configuration, each with the sentence that
    refuses it. `logging` is the place on Linux and macOS, given by the tests."""
    if not is_windows(platform):
        return [(logging, LOGGING_FIXED)]
    places = [(found.with_name(SEELOG), LOGGING_BESIDE)]
    target = Path(os.path.realpath(found)).with_name(SEELOG)
    if target != places[0][0]:
        places.append((target, LOGGING_TARGET))
    programs = environ.get(PROGRAM_FILES)
    if programs:
        places.append((Path(programs, *PLUGIN_FOLDER, SEELOG), LOGGING_INSTALLER))
    return places


def without_aws(environ: Mapping[str, str]) -> dict[str, str]:
    """`environ` without any variable whose name begins with `AWS_`, as the plugin is given it."""
    return {name: value for name, value in environ.items() if not name.startswith(AWS_VARIABLES)}


def version(found: Path, environ: Mapping[str, str] = os.environ) -> tuple[int, ...]:
    """The four numbers the plugin prints for `--version`, started in `environ` without its `AWS_`
    variables; refused when it prints anything else."""
    try:
        printed = subprocess.run(
            [str(found), "--version"],
            env=without_aws(environ),
            capture_output=True,
            text=True,
            timeout=PLUGIN_TIMEOUT,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        raise PluginRefused(UNREAD) from None
    if VERSION.fullmatch(printed) is None:
        raise PluginRefused(UNREAD)
    return tuple(int(part) for part in printed.split("."))


def check(
    platform: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
    logging: Path = PLUGIN_LOGGING,
) -> Path:
    """The plugin's path, when it is on the `PATH`, has no logging configuration and is at
    `MINIMUM_PLUGIN` or later; otherwise `PluginRefused` with the fixed sentence of the case. The
    plugin is not started while a logging configuration exists."""
    found = find(platform, environ)
    if found is None:
        raise PluginRefused(MISSING)
    for place, sentence in logging_places(found, platform, environ, logging):
        if os.path.lexists(place):
            raise PluginRefused(sentence)
    if version(found, environ) < MINIMUM_PLUGIN:
        raise PluginRefused(BELOW)
    return found
