"""install.sh installs what the agent hosts' image holds, each thing at its pin (agent hosts, 4.2).

A build of the image runs `services/hosts/image/install.sh` only in a deployment, so a script that
stops half-way, or a pin that no longer installs, would first show as a failed deployment. This
test runs the script as a build does, as root from a copy of the archive's layout (the files of
`services/hosts/image/` with the CLI's `client/` beside them), in a container of the official
image of Ubuntu 24.04, and then asks each thing it installed for its version.

A container runs no systemd and no snapd, and has no cloud-init and no EC2 Instance Connect. So a
stand-in is on the PATH for `snap`, the one program of snapd the script runs: it answers as on
Ubuntu's image for EC2, where the agent is a snap, and records what it is asked. The agent that
runs, the Docker daemon and the sshd that runs are checked on the image's test instance.
`systemctl` is the real one, which Ubuntu's packages bring with the SSH server: with no systemd
running it enables a unit by writing the unit's link, and can start nothing.

A host makes its SSH host keys at its first boot, and the enrolment command then runs
`rhi-host-enrol` as `ubuntu`. Here `ssh-keygen` makes the container's host keys for that one
check, which removes them and what the script wrote when it ends, so the image is as install.sh
left it for the checks around it. The key the script makes is no host's: no gateway knows it. The
login script's check enrols the same way, with an address on the container's loopback at which
nothing answers, and leaves the image as it found it too.

The script runs once, for every check: it downloads for some minutes. It needs a container
runtime and the network, so CI's job `container-tests` runs it and the local gate does not
(tests/container/README.md). Nothing here skips: without a runtime the fixture fails.
"""

from __future__ import annotations

import json
import runpy
import shlex
import shutil
import subprocess
import tomllib
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

import harnesses
from rhi_cli import harness
from rhi_common.keys import is_valid_key, key_hash

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / "services" / "hosts" / "image"
VERSIONS = tomllib.loads((FOLDER / "versions.toml").read_text(encoding="utf-8"))

# Docker Hub's official image, pinned by the digest of its multi-architecture index, as the
# repository's Dockerfiles pin their bases. The hosts are x86-64, and so is what the script
# downloads, whatever the runner is.
BASE = "ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391"
PLATFORM = "linux/amd64"

ARCHIVE = "/opt/archive"
STAND_INS = "/opt/stand-ins"
PATH = f"{STAND_INS}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# `snap`, as the script meets it on Ubuntu's image: snapd has installed the image's snaps, and
# the agent is one of them until it is removed. Any other request fails, and the script with it.
SNAP = f"""#!/bin/sh
echo "$*" >>{STAND_INS}/snap.calls
case "$*" in
  "wait system seed.loaded") ;;
  "list")
    echo "Name              Version  Rev  Tracking       Publisher  Notes"
    [ -e {STAND_INS}/agent-removed ] || echo "amazon-ssm-agent  0        1    latest/stable  aws        classic"
    echo "snapd             0        1    latest/stable  canonical  snap"
    ;;
  "remove --purge amazon-ssm-agent") touch {STAND_INS}/agent-removed ;;
  *) exit 64 ;;
esac
"""

ADDRESS = "https://example.com"
# Where OpenCode's and Pi's entries are, in the home of the hosts' user.
OPENCODE = "/home/ubuntu/.config/opencode/opencode.json"
PI = "/home/ubuntu/.pi/agent/models.json"

# The login script, and the line of /etc/bash.bashrc that sources it in a bash that is no login shell.
LOGIN = "/etc/profile.d/rhi-host-login.sh"
SOURCING = f"if [ -r {LOGIN} ]; then . {LOGIN}; fi"
# An https:// address on the container's loopback at which nothing listens: a call to it is refused.
NOWHERE = "https://127.0.0.1:9"
CODEX_PROFILE = "/home/ubuntu/.codex/rhi.config.toml"
# An interactive login shell of ubuntu, and an interactive bash of ubuntu that is no login shell.
SHELLS = {"login": ("bash", "--login", "-i", "-c"), "interactive": ("bash", "-i", "-c")}

START_SECONDS = 300
INSTALL_SECONDS = 900


def docker(*arguments: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    """Run one docker command to its end, whatever its result."""
    return subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=timeout, check=False)


def run(
    host: str, *command: str, user: str = "root", folder: str = "/", timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    """Run one command in the container, as `user` from `folder`, with the stand-ins first on its PATH."""
    return docker("exec", f"--user={user}", f"--workdir={folder}", "--env", f"PATH={PATH}", host, *command, timeout=timeout)


def installed(host: str, package: str) -> str:
    """The version of a package dpkg holds as installed: one it removed keeps its version, and is not."""
    held = run(host, "dpkg-query", "--show", "--showformat=${db:Status-Status} ${Version}", package)
    state, _, version = held.stdout.partition(" ")
    assert state == "installed", f"{package}: {held.stdout}{held.stderr}"
    return version


def tail(printed: str | bytes | None) -> str:
    """The end of what a command printed, which a command cut short leaves as bytes."""
    text = printed.decode(errors="replace") if isinstance(printed, bytes) else printed or ""
    return text[-4000:]


@pytest.fixture(scope="module")
def host(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A container in which install.sh has run once, to its end; the container is removed here."""
    archive = tmp_path_factory.mktemp("archive")
    shutil.copytree(FOLDER, archive, dirs_exist_ok=True)
    shutil.copytree(REPO / "client", archive / "client", ignore=shutil.ignore_patterns("__pycache__"))
    stand_ins = tmp_path_factory.mktemp("stand-ins")
    (stand_ins / "snap").write_text(SNAP, encoding="utf-8")
    (stand_ins / "snap").chmod(0o755)

    # Named before it exists, so that it is removed even when `docker run` does not return.
    name = f"rhi-hosts-image-{uuid4().hex}"
    try:
        started = docker(
            "run", "--detach", f"--name={name}", f"--platform={PLATFORM}", BASE, "sleep", "infinity", timeout=START_SECONDS
        )
        assert started.returncode == 0, f"the container did not start:\n{started.stderr}"
        for folder, target in ((archive, ARCHIVE), (stand_ins, STAND_INS)):
            copied = docker("cp", f"{folder}/.", f"{name}:{target}")
            assert copied.returncode == 0, copied.stderr
        try:
            # As a build runs it: as root, from the root of the unpacked archive.
            ended = run(name, "bash", "install.sh", folder=ARCHIVE, timeout=INSTALL_SECONDS)
        except subprocess.TimeoutExpired as late:
            # What it had printed says where it was: the exception alone does not show it.
            printed = f"{tail(late.stdout)}\n{tail(late.stderr)}"
            raise AssertionError(f"install.sh had not ended after {INSTALL_SECONDS} s:\n{printed}") from late
        assert ended.returncode == 0, f"install.sh failed:\n{tail(ended.stdout)}\n{tail(ended.stderr)}"
        yield name
    finally:
        docker("rm", "--force", "--volumes", name)


def test_each_package_is_installed_at_its_pin(host: str) -> None:
    # What apt installed, Ubuntu's packages and the projects' own package files, as dpkg holds it.
    packages = VERSIONS["ubuntu"]["packages"] | VERSIONS["docker"]["packages"] | {"gh": VERSIONS["gh"]["version"]}
    for package, version in packages.items():
        assert installed(host, package) == version, package
    # The rest, as each command prints it for the hosts' user.
    commands = {"uv": VERSIONS["uv"]["version"], "node": VERSIONS["node"]["version"]}
    commands |= {one.command: VERSIONS["harnesses"][one.name] for one in harnesses.HARNESSES}
    for command, version in commands.items():
        printed = run(host, command, "--version", user="ubuntu")
        assert printed.returncode == 0, f"{command}: {printed.stderr}"
        assert harnesses.printed_version(printed.stdout) == version, command


def test_the_agents_snap_gives_way_to_the_package_of_the_pinned_version(host: str) -> None:
    asked = run(host, "cat", f"{STAND_INS}/snap.calls").stdout.splitlines()
    assert "remove --purge amazon-ssm-agent" in asked
    # The package's version is the agent's, with the package's revision after it.
    assert installed(host, "amazon-ssm-agent").rpartition("-")[0] == VERSIONS["amazon-ssm-agent"]["version"]


def test_rhi_runs_for_the_hosts_user_and_finds_no_key(host: str) -> None:
    found = run(host, "sh", "-c", "command -v rhi", user="ubuntu")
    assert found.stdout.strip() == "/usr/local/bin/rhi"
    asked = run(host, "rhi", "token", user="ubuntu")
    assert asked.returncode == 1, asked.stdout + asked.stderr
    assert asked.stdout == ""
    assert "no key is stored" in asked.stderr


def test_sshd_keeps_the_images_settings_whatever_cloud_init_writes(host: str) -> None:
    # cloud-init's file, as a host's first boot may write it, and a key to read the settings with:
    # the image holds none.
    printed = run(
        host,
        "sh",
        "-ec",
        "mkdir -p /run/sshd /tmp/sshd-check; "
        "echo 'PasswordAuthentication yes' >/etc/ssh/sshd_config.d/50-cloud-init.conf; "
        "rm -f /tmp/sshd-check/key*; ssh-keygen -q -t ed25519 -N '' -f /tmp/sshd-check/key; "
        "/usr/sbin/sshd -T -h /tmp/sshd-check/key",
    )
    assert printed.returncode == 0, printed.stderr
    settings = dict(line.split(maxsplit=1) for line in printed.stdout.splitlines() if " " in line)
    assert settings["authenticationmethods"] == "publickey"
    assert settings["passwordauthentication"] == "no"
    assert settings["kbdinteractiveauthentication"] == "no"


def test_no_host_key_and_no_authorized_key_is_left(host: str) -> None:
    # On the whole file system of the container, and no other.
    names = ("(", "-name", "ssh_host_*", "-o", "-name", "authorized_keys*", ")")
    found = run(host, "find", "/", "-xdev", *names, "-not", "-path", "/usr/share/*")
    assert found.returncode == 0, found.stderr
    assert found.stdout == ""


def test_no_user_is_given_a_configuration_of_rhi(host: str) -> None:
    # The CLI's folder, `rhi` in a user's configuration folder: a login on a host makes it.
    found = run(host, "find", "/", "-xdev", "-path", "*/.config/rhi*")
    assert found.returncode == 0, found.stderr
    assert found.stdout == ""


def test_rhi_host_enrol_makes_the_hosts_key_and_prints_its_hash_and_the_host_key(host: str) -> None:
    try:
        made = run(host, "ssh-keygen", "-A")
        assert made.returncode == 0, made.stderr
        ended = run(host, "rhi-host-enrol", ADDRESS, user="ubuntu")
        assert ended.returncode == 0, ended.stderr
        lines = ended.stdout.splitlines()
        assert len(lines) == 2, ended.stdout

        asked = run(host, "rhi", "token", user="ubuntu")
        assert asked.returncode == 0, asked.stderr
        # Compared as a hash, and judged before the assertion: a failure's report shows no key.
        key = asked.stdout.removesuffix("\n")
        well_formed, hashed = is_valid_key(key), key_hash(key)
        assert well_formed
        assert lines[0] == hashed

        # The host key's type and body, without the comment that names the machine.
        public = run(host, "cat", "/etc/ssh/ssh_host_ed25519_key.pub").stdout.split()
        assert len(public) == 3, public
        assert lines[1] == " ".join(public[:2])

        # OpenCode's and Pi's entries, the student guide's for that address, in the user's home.
        for path, member, entry in (
            (OPENCODE, harness.OPENCODE_PROVIDERS, harness.opencode_entry(ADDRESS)),
            (PI, harness.PI_PROVIDERS, harness.pi_entry(ADDRESS)),
        ):
            owner = run(host, "stat", "--format=%U", path)
            assert owner.stdout.strip() == "ubuntu", owner.stdout + owner.stderr
            read = run(host, "cat", path, user="ubuntu")
            assert read.returncode == 0, read.stderr
            assert json.loads(read.stdout)[member][harness.NAME] == entry
    finally:
        # The image as install.sh left it: no host key, and none of the files the script wrote.
        written = f"/home/ubuntu/.config/rhi /home/ubuntu/.claude/settings.json {OPENCODE} {PI}"
        run(host, "sh", "-c", f"rm -rf /etc/ssh/ssh_host_* {written}")


def test_every_interactive_shell_of_ubuntu_gets_the_hosts_key_and_no_codex_profile_is_written(host: str) -> None:
    counted = run(host, "grep", "--count", "--line-regexp", "--fixed-strings", SOURCING, "/etc/bash.bashrc")
    assert counted.stdout.strip() == "1", counted.stdout + counted.stderr
    try:
        # Before the enrolment there is no key, and the variable is not set.
        unset = run(host, *SHELLS["login"], "printenv RHI_API_KEY", user="ubuntu")
        assert (unset.returncode, unset.stdout) == (1, "")
        # As a host's first boot and its enrolment do: the host keys as root, then the script as ubuntu.
        made = run(host, "ssh-keygen", "-A")
        assert made.returncode == 0, made.stderr
        ended = run(host, "rhi-host-enrol", NOWHERE, user="ubuntu")
        assert ended.returncode == 0, ended.stderr
        digest = ended.stdout.splitlines()[0]

        for name, shell in SHELLS.items():
            printed = run(host, *shell, "printenv RHI_API_KEY", user="ubuntu")
            assert printed.returncode == 0, f"{name}: {printed.stderr}"
            # Compared as a hash, and judged before the assertion: a failure's report shows no key.
            key = printed.stdout.removesuffix("\n")
            well_formed, hashed = is_valid_key(key), key_hash(key)
            assert well_formed, name
            assert hashed == digest, name

        # What each shell prints, with the file and with the file moved aside: the same.
        said = {name: run(host, *shell, "echo went-on", user="ubuntu") for name, shell in SHELLS.items()}
        assert run(host, "mv", LOGIN, f"{LOGIN}.aside").returncode == 0
        alone = {name: run(host, *shell, "echo went-on", user="ubuntu") for name, shell in SHELLS.items()}
        for name in SHELLS:
            assert (said[name].stdout, said[name].stderr) == (alone[name].stdout, alone[name].stderr), name
            assert "went-on" in said[name].stdout.splitlines(), name

        # The switch found no gateway at the address: it wrote nothing, and each login tries again.
        assert run(host, "sh", "-c", f"test -e {CODEX_PROFILE} || test -L {CODEX_PROFILE}").returncode == 1
    finally:
        # The image as install.sh left it: the login script in place, no host key, and none of the
        # files the enrolment and the logins wrote.
        written = f"/home/ubuntu/.config/rhi /home/ubuntu/.claude/settings.json {OPENCODE} {PI} /home/ubuntu/.codex"
        run(host, "sh", "-c", f"if [ -e {LOGIN}.aside ]; then mv {LOGIN}.aside {LOGIN}; fi; rm -rf /etc/ssh/ssh_host_* {written}")


def test_the_hosts_power_off_is_enabled_and_has_not_run(host: str) -> None:
    # Enabled for multi-user.target: the link systemd follows at every boot leads to the unit.
    unit = "/etc/systemd/system/rhi-host-expiry.service"
    link = "/etc/systemd/system/multi-user.target.wants/rhi-host-expiry.service"
    linked = run(host, "readlink", "--canonicalize-existing", link)
    assert linked.returncode == 0, linked.stderr
    assert linked.stdout.strip() == unit

    # What the unit runs is there: the interpreter, and the program at the path the unit names.
    printed = run(host, "cat", unit)
    assert printed.returncode == 0, printed.stderr
    starts = [line.removeprefix("ExecStart=") for line in printed.stdout.splitlines() if line.startswith("ExecStart=")]
    assert len(starts) == 1, printed.stdout
    interpreter, program = shlex.split(starts[0])
    assert run(host, "test", "-x", interpreter).returncode == 0, interpreter
    assert run(host, "test", "-s", program).returncode == 0, program

    # The program has not run: neither its file nor the folder it keeps it in has been written.
    state = runpy.run_path(str(FOLDER / "rhi_host_expiry.py"), run_name="rhi_host_expiry")["STATE"]
    assert state.is_relative_to("/var/lib")
    found = run(host, "find", "/", "-xdev", "-path", f"{state.parent}*")
    assert found.returncode == 0, found.stderr
    assert found.stdout == ""
