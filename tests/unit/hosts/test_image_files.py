"""The files a build of the agent hosts' image runs (services/hosts/image/; docs/design/agent-hosts.md,
section 4.2): the pins are full versions and follow the repository's own, the script names none,
and sshd admits a public key only.

The files are read here and nothing is installed: tests/container/test_hosts_image_install.py runs
the script.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

import harnesses

REPO = Path(__file__).resolve().parents[3]
FOLDER = REPO / "services" / "hosts" / "image"
VERSIONS: dict[str, Any] = tomllib.loads((FOLDER / "versions.toml").read_text(encoding="utf-8"))
SCRIPT = (FOLDER / "install.sh").read_text(encoding="utf-8")

# A moment of Ubuntu's archive, as its snapshot service writes one.
MOMENT = re.compile(r"[0-9]{8}T[0-9]{6}Z")
# One version as a package manager compares it: an optional epoch, then a number and what follows it.
PACKAGE_VERSION = re.compile(r"(?:[0-9]+:)?[0-9][0-9A-Za-z.+~-]*")


def is_full(version: str) -> bool:
    """Whether `version` is one whole version: not a range, a wildcard, a tag or a bare major number."""
    if PACKAGE_VERSION.fullmatch(version) is None or version.isdigit():
        return False
    return not {"x", "X"} & set(version.split("."))


def leaves(table: dict[str, Any], path: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Every value of the file, by the names that lead to it."""
    found: dict[tuple[str, ...], Any] = {}
    for key, value in table.items():
        found |= leaves(value, (*path, key)) if isinstance(value, dict) else {(*path, key): value}
    return found


@pytest.mark.parametrize("version", ["", "24", "1.x", "1.*", ">=1.2.3", "^1.2.3", "~1.2.3", "1.2 || 2", "latest", "stable"])
def test_a_range_a_wildcard_and_a_tag_are_not_full_versions(version: str) -> None:
    assert not is_full(version)


def test_the_pins_name_a_moment_of_ubuntus_archive_and_full_versions_only() -> None:
    values = leaves(VERSIONS)
    moment = values.pop(("ubuntu", "snapshot"))
    assert MOMENT.fullmatch(moment), moment
    # A moment that had passed on the day it was read: the archive of a later one was not there.
    taken = datetime.strptime(moment, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    assert taken.date() <= date.fromisoformat(VERSIONS["ubuntu"]["read"]) <= datetime.now(UTC).date()

    days = {path: value for path, value in values.items() if path[-1] == "read"}
    versions = {path: value for path, value in values.items() if path not in days}
    for path, version in versions.items():
        assert is_full(version), path
    for tool in ("gh", "uv", "node"):
        assert harnesses.is_exact(VERSIONS[tool]["version"]), tool
    # Each with the day it was read; Node.js and the harnesses have theirs in spikes/harnesses.py.
    assert {path[0] for path in days} == set(VERSIONS) - {"node", "harnesses"}
    for path, day in days.items():
        assert date.fromisoformat(day) <= datetime.now(UTC).date(), path


def test_the_pins_name_everything_a_host_is_given() -> None:
    # Python, git, tmux, the compiler toolchain and the SSH server are Ubuntu's packages.
    assert {"python3", "git", "tmux", "build-essential", "openssh-server"} <= set(VERSIONS["ubuntu"]["packages"])
    assert {"docker-ce", "docker-ce-cli", "docker-compose-plugin"} <= set(VERSIONS["docker"]["packages"])
    assert {"gh", "uv", "amazon-ssm-agent", "node", "harnesses"} <= set(VERSIONS)


def test_the_harnesses_and_node_are_the_ones_the_endpoint_was_tried_with() -> None:
    assert VERSIONS["harnesses"] == {harness.name: harness.version for harness in harnesses.HARNESSES}
    assert VERSIONS["node"] == {"version": harnesses.NODE_VERSION}
    # versions.toml names a harness; the script names the npm package it is installed from.
    for harness in harnesses.HARNESSES:
        assert f'[{harness.name}]="{harness.package}"' in SCRIPT, harness.name


def test_the_pins_are_written_in_the_one_form_the_script_reads() -> None:
    # install.sh reads the file with awk, before the machine has a TOML parser: a table's name on
    # its line, or `key = "value"`. Anything else TOML allows would be read here and not there.
    table, entry = re.compile(r"\[[a-z0-9.-]+\]"), re.compile(r'("?)[A-Za-z0-9_.-]+\1 = "[^"\s]+"')
    lines = (FOLDER / "versions.toml").read_text(encoding="utf-8").splitlines()
    for line in lines:
        assert not line or line.startswith("#") or table.fullmatch(line) or entry.fullmatch(line), line


def test_the_requirements_are_uvs_export_of_the_group_cli() -> None:
    committed = (FOLDER / "requirements.txt").read_text(encoding="utf-8")
    export = ("uv", "export", "--quiet", "--project", str(REPO), "--locked", "--only-group", "cli")
    exported = subprocess.run(
        [*export, "--format", "requirements-txt", "--no-header", "--no-annotate"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert committed == exported
    listed = re.split(r"\n(?=\S)", committed.strip())
    for requirement in listed:
        assert "--hash=sha256:" in requirement, requirement
    # What the CLI's package asks for is among them, at its pin.
    client = tomllib.loads((REPO / "client" / "pyproject.toml").read_text(encoding="utf-8"))
    for dependency in client["project"]["dependencies"]:
        assert [requirement for requirement in listed if requirement.split()[0] == dependency], dependency


def test_the_script_parses_and_names_no_version() -> None:
    parsed = subprocess.run(["bash", "-n", str(FOLDER / "install.sh")], capture_output=True, text=True, check=False)
    assert parsed.returncode == 0, parsed.stderr
    # Not in a command and not in a comment: every version and the moment are read from versions.toml.
    assert re.findall(r"[0-9]+\.[0-9]+", SCRIPT) == []
    assert MOMENT.search(SCRIPT) is None


def test_the_script_ends_by_removing_the_host_keys_and_writes_no_authorized_key() -> None:
    # Later steps are added to this script: the removal stays its last command.
    commands = [line for line in SCRIPT.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert commands[-1] == "rm -f /etc/ssh/ssh_host_*"
    assert "authorized_keys" not in SCRIPT


# A line of sshd's settings: a keyword, then spaces, tabs or one "=" among them, then its arguments.
SSHD_LINE = re.compile(r'([^\s="]+)(?:\s*=\s*|\s+)(.*)')


def sshd_arguments(text: str) -> list[str]:
    """What follows a keyword, parted as OpenSSH parts it (argv_split in its misc.c).

    Spaces and tabs part the arguments, a quote of either kind holds them together and is taken
    off, a "#" where an argument would start ends the line, and one inside an argument belongs to
    it. A quote left open is an error, as it is for sshd.
    """
    arguments: list[str] = []
    at = 0
    while at < len(text):
        if text[at] in " \t":
            at += 1
            continue
        if text[at] == "#":
            break
        argument, quote = "", ""
        while at < len(text):
            character, following = text[at], text[at + 1 : at + 2]
            if character == "\\" and following and (following in "'\"\\" or (not quote and following == " ")):
                argument += following
                at += 1
            elif not quote and character in " \t":
                break
            elif not quote and character in "'\"":
                quote = character
            elif character == quote:
                quote = ""
            else:
                argument += character
            at += 1
        if quote:
            raise ValueError(f"a quote is left open: {text}")
        arguments.append(argument)
    return arguments


def sshd_settings(text: str) -> dict[str, list[str]]:
    """What sshd holds after reading `text`: for a keyword, whatever its case, the first arguments it reads."""
    held: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            parted = SSHD_LINE.fullmatch(line.strip())
            assert parted is not None, line
            held.setdefault(parted[1].lower(), sshd_arguments(parted[2]))
    return held


def agent_step(snap: str) -> subprocess.CompletedProcess[str]:
    """Run the script's step for the agent, with `snap` as what snapd's command does.

    The commands that would install something print their names instead.
    """
    step = SCRIPT.split("# --- The Systems Manager agent", 1)[1].split("\n# --- ", 1)[0].partition("\n")[2]
    before = f"""set -euo pipefail; shopt -s inherit_errexit; agent=pin work=/nowhere
snap() {{ {snap} }}
package() {{ echo "package" >&2; }}
apt-get() {{ echo "apt-get" >&2; }}
"""
    return subprocess.run(["bash", "-c", before + step], capture_output=True, text=True, check=False)


LISTED = 'echo "Name Version Rev"; echo "amazon-ssm-agent 0 1";'


@pytest.mark.parametrize(
    "snap",
    [
        'echo "error: cannot communicate with server" >&2; return 1;',
        f'case "$1" in wait) ;; list) {LISTED} ;; *) return 1 ;; esac;',
    ],
    ids=["snapd does not answer", "the removal fails"],
)
def test_the_agents_package_is_not_installed_while_its_snap_may_be_there(snap: str) -> None:
    ended = agent_step(snap)
    assert ended.returncode != 0
    assert "package" not in ended.stderr
    assert "apt-get" not in ended.stderr


@pytest.mark.parametrize(("listed", "removals"), [(LISTED, 1), ('echo "Name Version Rev"; echo "snapd 0 1";', 0)])
def test_the_agents_snap_is_removed_before_its_package_is_installed(listed: str, removals: int) -> None:
    ended = agent_step(f'case "$1" in wait) ;; list) {listed} ;; remove) echo "removed $*" >&2 ;; esac;')
    assert ended.returncode == 0, ended.stderr
    assert ended.stderr.splitlines() == ["removed remove --purge amazon-ssm-agent"] * removals + ["package", "apt-get"]


@pytest.mark.parametrize(
    "line",
    [
        "PasswordAuthentication yes",
        "PasswordAuthentication\tyes",
        "  passwordauthentication \t yes  ",
        "PasswordAuthentication=yes",
        "PasswordAuthentication = yes",
        'PasswordAuthentication "yes"',
        "PasswordAuthentication yes # for now",
    ],
)
def test_sshd_keeps_the_first_value_of_a_keyword_however_the_line_parts_them(line: str) -> None:
    assert sshd_settings(f"# First\n{line}\nPasswordAuthentication no\n") == {"passwordauthentication": ["yes"]}


def test_a_quote_holds_a_comment_sign_in_the_value_and_one_left_open_is_refused() -> None:
    # sshd takes neither for "no": the first is another value, the second a line it cannot read.
    assert sshd_settings('PasswordAuthentication "no # comment"') == {"passwordauthentication": ["no # comment"]}
    assert sshd_settings("PasswordAuthentication no#comment") == {"passwordauthentication": ["no#comment"]}
    assert sshd_settings("PasswordAuthentication no yes") == {"passwordauthentication": ["no", "yes"]}
    for line in ('PasswordAuthentication "no', "PasswordAuthentication 'no # comment"):
        with pytest.raises(ValueError, match="quote"):
            sshd_settings(line)


def test_sshd_admits_a_public_key_only_and_sets_no_command_for_authorized_keys() -> None:
    held = sshd_settings((FOLDER / "sshd_config").read_text(encoding="utf-8"))
    # One argument each: sshd refuses a second one after "no", and a list of methods would admit more.
    assert held["authenticationmethods"] == ["publickey"]
    assert held["passwordauthentication"] == ["no"]
    assert held["kbdinteractiveauthentication"] == ["no"]
    # EC2 Instance Connect sets its own, and leaves alone an sshd that already sets one.
    assert not [keyword for keyword in held if keyword.startswith("authorizedkeyscommand")]


def test_the_enrolment_script_is_installed_as_a_command_on_the_clis_interpreter(tmp_path: Path) -> None:
    # The script's step, with an `install` that says what it was asked and keeps the file it was given.
    step = SCRIPT.split("# --- rhi-host-enrol", 1)[1].split("\n# --- ", 1)[0].partition("\n")[2]
    before = f"""set -euo pipefail; shopt -s inherit_errexit; here='{FOLDER}' work='{tmp_path}'
install() {{ echo "${{*:1:$#-2}} ${{*: -1}}"; cp "${{@: -2:1}}" "$work/$(basename "${{*: -1}}").installed"; }}
"""
    ended = subprocess.run(["bash", "-c", before + step], capture_output=True, text=True, check=False)
    assert ended.returncode == 0, ended.stderr
    # The interpreter of the environment the step before makes for the CLI.
    environment = re.search(r"^uv venv --python \S+ (\S+)$", SCRIPT, re.MULTILINE)
    assert environment is not None
    copy = f"{environment[1]}/rhi_host_enrol.py"
    # Root's, the script for every user to read and the command for every user to run.
    assert ended.stdout.splitlines() == [
        f"--owner root --group root --mode 0644 {copy}",
        "--owner root --group root --mode 0755 /usr/local/bin/rhi-host-enrol",
    ]
    assert (tmp_path / "rhi_host_enrol.py.installed").read_bytes() == (FOLDER / "rhi_host_enrol.py").read_bytes()
    command = (tmp_path / "rhi-host-enrol.installed").read_text(encoding="utf-8").splitlines()
    assert command == ["#!/bin/sh", f'exec {environment[1]}/bin/python {copy} "$@"']


def test_ty_checks_the_enrolment_script() -> None:
    # Its folder is no package root, so ty reads it only where ty.toml names it.
    checked = tomllib.loads((REPO / "ty.toml").read_text(encoding="utf-8"))["src"]["include"]
    assert "services/hosts/image/rhi_host_enrol.py" in checked
