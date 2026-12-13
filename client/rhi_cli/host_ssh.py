"""`rhi host ssh`, `rhi host ssh-config` and `rhi host proxy`: the system's `ssh` to a host
(agent hosts, sections 5.3, 6.1 and 17).

**The stanza.** `Host rhi-*`, in the file `ssh_config` of the CLI's folder (`store.config_dir()`),
gives `ssh` what a connection to a host needs: the user `ubuntu`; the student's key pair alone
(`IdentityFile`, `IdentitiesOnly yes`); the CLI's known-hosts file and no global one; strict
checking of the host's key, which `ssh` never updates; a keepalive of 60 seconds; no connection
shared by several commands; and the proxy command. Paths are written whole, between double quotes
with `\\` and `"` escaped, and each `%` doubled, as `ssh` reads its configuration.
`rhi host ssh-config` writes the file, new and renamed over the old, and prints the one `Include`
line the student adds at the top of their own SSH configuration: it edits no file of theirs.

**The proxy command** runs the CLI the student is running, whatever their `PATH` holds: the
interpreter that runs it, by its whole path, `-m rhi_cli host proxy` and `ssh`'s token `%n`, the
alias as typed (`rhi-web`). On Linux and macOS `ssh` gives the line to a shell, so each word is
quoted for one; Windows' OpenSSH starts it with no shell, so each word is between double quotes
(S13, `proxy_command` and `windows_word`). A `%` of the interpreter's path is doubled.

**`rhi host ssh <name> [-- <command>]`** checks the name, finds the system's `ssh` (`ssh.exe` on
Windows), makes the key pair if there is none (`ssh_files.key_pair`), and runs `ssh` to the alias
`rhi-<name>` with each setting of the stanza as an option `-o`, so it works whether or not the
stanza is included, and with the command when there is one. Options end with `--` before the
alias, so a command that begins with `-` is the host's, not an option of `ssh`. It returns `ssh`'s
status.

**`rhi host proxy <alias>`** takes the host's name from the alias `rhi-<name>` that the stanza's
`%n` gives it, and runs the proxy (`rhi_cli.proxy.run`); any other argument is refused.

Every failure is one fixed sentence on the error stream, after the command's name.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from rhi_cli import ssh_files, store

CONFIG_FILE = "ssh_config"
PATTERN = ssh_files.ALIAS_PREFIX + "*"
USER = "ubuntu"
SSH = "ssh"
# Section 17: the SSH keepalive.
KEEPALIVE_SECONDS = 60
# What the proxy command runs after the interpreter, and the token `ssh` replaces with the alias.
PROXY_WORDS = ("-m", "rhi_cli", "host", "proxy")
ALIAS_TOKEN = "%n"
# What ends the options of `rhi host ssh`: the words after it are the host's command.
SEPARATOR = "--"
HELP = ("-h", "--help")

# The fixed sentences.
NOT_A_NAME = "That is not a host's name: nothing was run."
NOT_AN_ALIAS = "That is not a host's alias, rhi- and the host's name: no connection was asked for."
NO_SSH = "ssh was not found: install OpenSSH's client, then run the command again."
NOT_STARTED = "ssh could not be started."
NO_NAME = "the host's name is required"
NO_SEPARATOR = "the command to run on the host goes after --"
INCLUDE_HINT = "Add this line at the top of your own SSH configuration, ~/.ssh/config, to use ssh rhi-<name>:"

# A host's name as the hosts API gives it (`rhi_common.hosts`).
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
# What the pattern of an `Include` reads as its own: the escape and the wildcards.
_GLOB = re.compile(r"[\\*?\[\]]")


def _is_windows(platform: str) -> bool:
    return platform.startswith("win32")


def windows_word(word: str) -> str:
    """A word between double quotes, as a program of Windows reads its command line (the rules of
    its C runtime): a backslash is itself unless backslashes come before a double quote, where two
    are one, and one more makes the quote a character of the word (S13, `windows_word`)."""
    quoted, slashes = ['"'], 0
    for character in word:
        if character == "\\":
            slashes += 1
            continue
        quoted.append("\\" * (2 * slashes + 1 if character == '"' else slashes) + character)
        slashes = 0
    return "".join([*quoted, "\\" * (2 * slashes), '"'])


def proxy_command(platform: str = sys.platform, executable: str = sys.executable) -> str:
    """The proxy command, as `ssh` takes it: one line, every `%` of the interpreter's path doubled,
    and the token `%n` last. Each word is quoted for a shell on Linux and macOS, and between double
    quotes on Windows, whose OpenSSH starts the line with no shell."""
    quote = windows_word if _is_windows(platform) else shlex.quote
    line = " ".join(quote(word) for word in (executable, *PROXY_WORDS))
    return f"{line.replace('%', '%%')} {quote(ALIAS_TOKEN)}"


def config_word(path: Path | str) -> str:
    """A path as `ssh` reads a value of its configuration: whole, between double quotes, with a
    backslash and a double quote escaped, and each `%` doubled, which `ssh` would read as a token."""
    escaped = str(path).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def config_path() -> Path:
    """The file of the stanza, `ssh_config` of the CLI's folder."""
    return store.config_dir() / CONFIG_FILE


def settings(platform: str = sys.platform, executable: str = sys.executable) -> list[tuple[str, str]]:
    """The stanza's settings, in order, each value as `ssh` reads it."""
    folder = ssh_files.ssh_dir()
    return [
        ("User", USER),
        ("IdentityFile", config_word(folder / ssh_files.PRIVATE_FILE)),
        ("IdentitiesOnly", "yes"),
        ("UserKnownHostsFile", config_word(folder / ssh_files.KNOWN_HOSTS_FILE)),
        ("GlobalKnownHostsFile", "none"),
        ("StrictHostKeyChecking", "yes"),
        ("UpdateHostKeys", "no"),
        ("ServerAliveInterval", str(KEEPALIVE_SECONDS)),
        ("ControlMaster", "no"),
        ("ControlPath", "none"),
        ("ProxyCommand", proxy_command(platform, executable)),
    ]


def stanza(platform: str = sys.platform, executable: str = sys.executable) -> str:
    """The text of the file `ssh_config`: `Host rhi-*` and its settings."""
    lines = [f"Host {PATTERN}", *(f"    {key} {value}" for key, value in settings(platform, executable))]
    return "\n".join(lines) + "\n"


def include_line(path: Path | None = None, platform: str = sys.platform) -> str:
    """The line that includes the stanza from the student's SSH configuration. `ssh` reads the
    path of an `Include` as a pattern of files, so a backslash and each of `*`, `?`, `[` and `]`
    are escaped for it first, and the path names the file itself; on Windows the path's
    backslashes, its separators, are written as slashes, which its OpenSSH also reads."""
    text = str(path or config_path())
    if _is_windows(platform):
        text = text.replace("\\", "/")
    pattern = _GLOB.sub(r"\\\g<0>", text)
    return f"Include {config_word(pattern)}"


def write_config(
    platform: str = sys.platform,
    executable: str = sys.executable,
    replace: Callable[[Path, Path], object] = os.replace,
    sleep: Callable[[float], object] = time.sleep,
) -> Path:
    """Write the stanza's file, a new file of the CLI's folder renamed over the old; its path.

    Raises `ssh_files.SshFilesError` with a fixed sentence when the folder cannot be written.
    """
    path = config_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        raise ssh_files.SshFilesError(ssh_files.UNREADABLE) from error
    content = stanza(platform, executable).encode("utf-8")
    ssh_files._replace(path, content, platform, replace, sleep)
    return path


def ssh_command(found: str, name: str, command: Sequence[str] = (), platform: str = sys.platform) -> list[str]:
    """The command line of `ssh` to the host `name`: every setting of the stanza as an option,
    `--`, the alias and the command, if any."""
    options = [word for key, value in settings(platform) for word in ("-o", f"{key}={value}")]
    return [found, *options, "--", ssh_files.alias(name), *command]


def _say(err: TextIO, prefix: str, sentence: str) -> None:
    print(f"{prefix}{sentence}", file=err)


def ssh(
    name: str,
    command: Sequence[str] = (),
    *,
    platform: str = sys.platform,
    which: Callable[[str], str | None] | None = None,
    run: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    err: TextIO | None = None,
) -> int:
    """Run the system's `ssh` to the host `name`, with the command if there is one; `ssh`'s status,
    or 1 with one fixed sentence when it cannot run."""
    which, run, err = which or shutil.which, run or subprocess.run, err or sys.stderr
    prefix = "rhi host ssh: "
    if _NAME.fullmatch(name) is None:
        _say(err, prefix, NOT_A_NAME)
        return 1
    found = which(ssh_files.program(SSH, platform))
    if found is None:
        _say(err, prefix, NO_SSH)
        return 1
    try:
        ssh_files.key_pair(platform, which, run)
    except ssh_files.SshFilesError as error:
        _say(err, prefix, str(error))
        return 1
    try:
        return run(ssh_command(found, name, command, platform), check=False).returncode
    except FileNotFoundError:
        _say(err, prefix, NO_SSH)
    except KeyboardInterrupt:
        return 130
    except (OSError, subprocess.SubprocessError):
        _say(err, prefix, NOT_STARTED)
    return 1


def ssh_config(*, platform: str = sys.platform, out: TextIO | None = None, err: TextIO | None = None) -> int:
    """Write the stanza's file and print the line that includes it; 0, or 1 with a fixed sentence."""
    out, err = out or sys.stdout, err or sys.stderr
    try:
        path = write_config(platform)
    except ssh_files.SshFilesError as error:
        _say(err, "rhi host ssh-config: ", str(error))
        return 1
    print(INCLUDE_HINT, file=out)
    print(include_line(path, platform), file=out)
    return 0


def host_name(alias: str) -> str | None:
    """The host's name an alias `rhi-<name>` carries, or None for any other argument."""
    prefix = ssh_files.ALIAS_PREFIX
    name = alias[len(prefix) :] if alias.startswith(prefix) else ""
    return name if _NAME.fullmatch(name) else None


def proxy(alias: str, *, err: TextIO | None = None) -> int:
    """Run the proxy for the host the alias names; its status, or 1 with a fixed sentence."""
    from rhi_cli import proxy as proxy_module  # the proxy imports `rhi_cli.host`, which imports this module

    name = host_name(alias)
    if name is None:
        _say(err or sys.stderr, proxy_module.PREFIX, NOT_AN_ALIAS)
        return 1
    return proxy_module.run(name)


class NameAndCommand(argparse.Action):
    """The words of `rhi host ssh`, the host's name and the command after `--`, if any, into
    `name` and `command`. argparse is given them whole (`nargs=argparse.REMAINDER`) because it
    drops a `--` before a positional's words, after which a command typed without one would look
    the same; only the words after `--` are the host's command, and a help request before it
    prints the help, so `ssh` never starts for either."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[object] | None,
        option_string: str | None = None,
    ) -> None:
        words = [str(word) for word in values or ()]
        if words[:1] == [SEPARATOR]:  # `rhi host ssh -- web`: the name after the separator
            words = words[1:]
        name, rest = (words[0], words[1:]) if words else (None, [])
        if rest[:1] == [SEPARATOR]:
            rest, command = [], rest[1:]
        else:
            command = []
        if name in HELP or any(word in HELP for word in rest):
            parser.print_help()
            parser.exit()
        if name is None:
            parser.error(NO_NAME)
        if rest:
            parser.error(NO_SEPARATOR)
        namespace.name, namespace.command = name, command


def run_ssh(arguments: argparse.Namespace) -> int:
    return ssh(arguments.name, arguments.command)


def run_ssh_config(arguments: argparse.Namespace) -> int:
    return ssh_config()


def run_proxy(arguments: argparse.Namespace) -> int:
    return proxy(arguments.alias)
