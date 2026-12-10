"""The test a new image of the agent hosts must pass (`services/hosts/image/test.sh`; agent hosts
design, section 4.2).

The script runs here as the image's test runs it, with bash and no argument, against a temporary
root. `PATH` holds the tools it may call, `ssh-keygen` among them, and stand-ins for the programs
of an instance: systemd's two commands, sshd, dpkg, Docker, the Systems Manager agent, `runuser`,
the four harnesses, and `id` and `getent` for what the instance knows of a user. A call to any
other program fails the run. The stand-ins answer as an
instance started from a good image would, and each fault below changes one thing of it.

Every stand-in also says, on its error output and wherever its own output is not one exact value,
what a program of an instance may say of it: an instance ID, a private address, a host name, a key
and a fingerprint. The five are made at each run: the key is the instance's ed25519 host key,
which `ssh-keygen` makes, and the fingerprint is that key's.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

FOLDER = Path(__file__).resolve().parents[3] / "services/hosts/image"
SCRIPT = FOLDER / "test.sh"
VERSIONS: dict[str, Any] = tomllib.loads((FOLDER / "versions.toml").read_text(encoding="utf-8"))

AGENT: str = VERSIONS["amazon-ssm-agent"]["version"]
# The engine's version is its package's, between the epoch and the package's revision.
ENGINE: str = VERSIONS["docker"]["packages"]["docker-ce"].partition(":")[2].partition("-")[0]
# Each harness's command, with its name in versions.toml and what its `--version` prints around
# the version.
HARNESSES = {
    "claude": ("claude_code", "{} (Claude Code)"),
    "codex": ("codex", "codex-cli {}"),
    "opencode": ("opencode", "{}"),
    "pi": ("pi", "{}"),
}

# The checks, in the order of their lines.
CHECKS = [
    "agent-active",
    "agent-version",
    "docker-daemon",
    "instance-connect-installed",
    "sshd-authorized-keys-command",
    "sshd-authentication-methods",
    "sshd-password-authentication",
    "sshd-kbd-interactive-authentication",
    "sshd-no-match-block",
    "host-key-ed25519",
    "host-keys-after-boot",
    "no-authorized-key",
    "no-inference-key",
    *(f"harness-{command}" for command in HARNESSES),
]

# The command of sshd's unit as systemd holds it on Ubuntu's image for EC2: the unit of
# openssh-server, `sshd -D $SSHD_OPTS`, with the two options the drop-in of the package
# ec2-instance-connect puts before the variable.
SSHD = ["/usr/sbin/sshd", "-D"]
# The program of that package which sshd runs for a user's keys, as a file of the root.
EIC_PROGRAM = "usr/share/ec2-instance-connect/eic_run_authorized_keys"
EIC = ["-o", f"AuthorizedKeysCommand /{EIC_PROGRAM} %u %f"]
EIC_USER = ["-o", "AuthorizedKeysCommandUser ec2-instance-connect"]
UNIT = [*SSHD, *EIC, *EIC_USER, "$SSHD_OPTS"]

# sshd's configuration, as Ubuntu's begins and with the example it holds of a block for one user;
# the file of the machine's options for sshd, which sshd's unit reads its variables from; and the
# ed25519 host key.
CONFIG = "etc/ssh/sshd_config"
UBUNTU = "Include /etc/ssh/sshd_config.d/*.conf\nUsePAM yes\n#Match User anoncvs\n#\tPermitTTY no\n"
OPTIONS = "etc/default/ssh"
ED25519 = "etc/ssh/ssh_host_ed25519_key"

# The programs of an instance that every run of the script calls, each a stand-in here.
PROGRAMS = [
    "systemctl",
    "busctl",
    "sshd",
    "dpkg-query",
    "docker",
    "amazon-ssm-agent",
    "getent",
    "runuser",
    *HARNESSES,
]

# The tools the script may call beside the stand-ins.
TOOLS = ["bash", "python3", "awk", "sed", "grep", "cat", "dirname", "stat", "timeout", "env", "ssh-keygen"]

STAND_IN = '''#!@python@
"""Each program of an instance that test.sh calls, by the name it is called under."""
import argparse
import glob
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

name, arguments = os.path.basename(sys.argv[0]), sys.argv[1:]
root = Path(os.environ["RHI_IMAGE_TEST_ROOT"])
state = Path(os.environ["RHI_TEST_STATE"])
instance = json.loads((state / "instance.json").read_text(encoding="utf-8"))
with (state / "calls").open("a", encoding="utf-8") as calls:
    calls.write(name + "\\n")
identity = instance["identity"]
said = " ".join(identity.values())
print(name, "on", said, file=sys.stderr)
if name in instance["silent"]:
    # A program that gives no answer: it outlasts any run of the script that waits for it.
    time.sleep(300)
SSHD_UNIT = ["org.freedesktop.systemd1", "/org/freedesktop/systemd1/unit/ssh_2eservice"]
status = 0


def refuse(status=1):
    sys.exit(status)


def read(lines):
    """Each keyword of some lines of sshd's settings, with its values in their order."""
    kept = {}
    for line in lines:
        found = re.fullmatch(r"\\s*([A-Za-z]+)(?:\\s*=\\s*|\\s+)(.*?)\\s*", line)
        if found:
            # A value as sshd prints it: a command as it is written, quotes and all, and any other
            # without its quotes and without a comment after it.
            keyword, value = found[1].lower(), found[2]
            if keyword != "authorizedkeyscommand":
                value = " ".join(shlex.split(value, comments=True))
            kept.setdefault(keyword, []).append(value)
    return kept


if name == "systemctl" and arguments == ["is-active", "--quiet", "amazon-ssm-agent.service"]:
    status = 0 if instance["agent_active"] else 3
elif name == "systemctl" and arguments == ["start", "ssh.service"]:
    # The unit's runtime folder, which sshd refuses to go without.
    (root / "run/sshd").mkdir(parents=True, exist_ok=True)
elif name == "busctl" and arguments == [
    "--json=short",
    "get-property",
    *SSHD_UNIT,
    "org.freedesktop.systemd1.Service",
    "ExecStart",
    "Environment",
    "EnvironmentFiles",
]:
    # One JSON value on a line for each property, as busctl prints them.
    command = [instance["unit"][0], instance["unit"], False, 0, 0, 0, 0, 0, 0, 0]
    files = [["/etc/default/ssh", True]]
    for kind, data in (("a(sasbttttuii)", [command]), ("as", instance["environment"]), ("a(sb)", files)):
        print(json.dumps({"type": kind, "data": data}, separators=(",", ":")))
elif name == "sshd":
    # As sshd reads its settings when it is asked for those of no connection in particular: the
    # options of its command line, then its configuration, with each file an `Include` names
    # where the `Include` stands, and the first value read for a keyword is the one kept. A
    # `Match` block lasts to the end of its file. What a block sets for some connections is not
    # among the settings, and what a `Match all` block sets is, over any other value.
    parser = argparse.ArgumentParser()
    parser.add_argument("-T", action="store_true", required=True)
    parser.add_argument("-D", action="store_true")
    parser.add_argument("-o", action="append", default=[])
    parser.add_argument("-f", default="/etc/ssh/sshd_config")
    given = parser.parse_args(arguments)
    if not (root / "run/sshd").is_dir():
        refuse(255)

    def named(pattern):
        """The files a pattern names, as the shell finds them: more than sshd finds for a pattern
        with `[:alnum:]`, which changes no setting here, where such a file holds only a block."""
        listed = 'IFS=; shopt -s nullglob; for found in $1; do echo "$found"; done'
        found = subprocess.run(["bash", "-c", listed, "bash", pattern], capture_output=True, text=True, check=True)
        return found.stdout.splitlines()

    def lines(file, outer):
        """Each line of a file that sets something, with the block it is in: "" for none, "all"
        for one that is for every connection, "some" for any other."""
        block = outer
        for line in Path(file).read_text(encoding="utf-8").splitlines():
            keyword, *values = shlex.split(line, comments=True) or [""]
            if keyword.lower() == "match":
                # A block of a file included in a block for some connections is for no more.
                block = "all" if outer != "some" and [value.lower() for value in values] == ["all"] else "some"
            elif keyword.lower() == "include":
                for value in values:
                    for included in named(f"{root}{'' if value.startswith('/') else '/etc/ssh/'}{value}"):
                        yield from lines(included, block)
            else:
                yield block, line

    defaults = {
        "authorizedkeyscommand": ["none"],
        "authorizedkeyscommanduser": ["none"],
        "authenticationmethods": ["any"],
        "passwordauthentication": ["yes"],
        "kbdinteractiveauthentication": ["yes"],
        "authorizedkeysfile": [".ssh/authorized_keys .ssh/authorized_keys2"],
        "hostkey": [f"/etc/ssh/ssh_host_{kind}_key" for kind in ("rsa", "ecdsa", "ed25519")],
    }
    # A configuration that is not named from the root is one of the folder sshd is started in.
    config = Path(str(root) + given.f) if given.f.startswith("/") else Path.cwd() / given.f
    found = list(lines(config, ""))
    kept = defaults | read([*given.o, *(line for block, line in found if not block)])
    kept |= read(line for block, line in found if block == "all")
    for keyword, values in kept.items():
        for value in values if keyword == "hostkey" else values[:1]:
            print(keyword, value)
    print("versionaddendum", said)
elif name == "dpkg-query" and arguments == ["--show", "--showformat=${db:Status-Status}", "ec2-instance-connect"]:
    if not instance["instance_connect"]:
        refuse()
    print("installed", end="")
elif name == "docker" and arguments == ["version", "--format", "{{.Server.Version}}"]:
    if instance["docker"] is None:
        refuse()
    print(instance["docker"])
elif name == "amazon-ssm-agent" and arguments == ["-version"]:
    print("SSM Agent version:", instance["agent"])
elif name == "id" and arguments[:-1] == ["--groups", "--name", "--zero", "--"] and arguments[-1] in instance["users"]:
    print(*instance["users"][arguments[-1]]["groups"], sep="\\0", end="\\0")
elif name == "id" and arguments[:-1] == ["--user", "--"] and arguments[-1] in instance["users"]:
    print(instance["users"][arguments[-1]]["number"])
elif name == "getent" and arguments[:-1] == ["passwd", "--"]:
    # An account by its name or, as getent also answers, by its number.
    accounts = [(who, user) for who, user in instance["users"].items() if arguments[-1] in (who, str(user["number"]))]
    if not accounts:
        refuse(2)
    (who, user), *_ = accounts
    print(who, "x", user["number"], user["number"], "", user["home"], "/usr/sbin/nologin", sep=":")
elif name == "runuser" and arguments[:1] == ["--login"] and arguments[2:] == ["ubuntu"]:
    # As runuser does with `--command`: the user's shell runs in a session of its own, and when
    # runuser is told to end it ends that shell, and nothing the shell started.
    option, _, command = arguments[1].partition("=")
    if option != "--command":
        refuse()
    user = os.environ | {"RHI_TEST_USER": "ubuntu"}
    shell = subprocess.Popen(["bash", "-c", command], start_new_session=True, env=user)

    def end(*_):
        shell.terminate()
        sys.exit(143)

    signal.signal(signal.SIGTERM, end)
    status = shell.wait()
elif name in instance["harnesses"] and arguments == ["--version"] and os.environ.get("RHI_TEST_USER") == "ubuntu":
    if instance["harnesses"][name] is None:
        refuse()
    print(instance["harnesses"][name])
    # All but the address, which has the form of a version.
    print(*(value for what, value in identity.items() if what != "address"))
    if name in instance["workers"]:
        # A harness that waits for a program it started, which holds the harness's output open
        # and leaves a file when it ends by itself.
        sys.stdout.flush()
        worker = "import sys, time; time.sleep(20); open(sys.argv[1], 'w').close()"
        started = subprocess.Popen([sys.executable, "-c", worker, str(state / "worker-ended")])
        (state / "worker").write_text(str(started.pid), encoding="utf-8")
        started.wait()
else:
    refuse()
if name in instance["lingers"]:
    # A program that answers and does not end: it too outlasts any run of the script.
    sys.stdout.flush()
    time.sleep(300)
if status:
    sys.exit(status)
'''


@dataclass(frozen=True)
class Outcome:
    """One run of the script: how it ended, what it printed, and what it was run against."""

    status: int
    output: str
    errors: str
    calls: frozenset[str]
    identity: dict[str, str]

    def checks(self) -> dict[str, str]:
        """Each check's name with `passed` or `failed`, from lines that hold nothing else."""
        lines = self.output.splitlines()
        for line in lines:
            assert re.fullmatch(r"[a-z0-9-]+ (passed|failed)", line), "a line that is not a check's"
        assert [line.split()[0] for line in lines] == CHECKS
        return dict(line.split() for line in lines)

    def failed(self) -> set[str]:
        return {name for name, result in self.checks().items() if result == "failed"}


class Instance:
    """A temporary root as an instance started from a good image has it, and the stand-ins."""

    # The private addresses of the instances made so far: as in a network, no two share one.
    addresses: ClassVar[set[str]] = set()

    def __init__(self, folder: Path) -> None:
        self.root, self.state, self.bin = folder / "root", folder / "state", folder / "bin"
        for made in (self.root, self.state, self.bin):
            made.mkdir()
        for tool in TOOLS:
            found = shutil.which(tool)
            assert found is not None, tool
            (self.bin / tool).symlink_to(found)
        stand_in = self.state / "stand-in"
        stand_in.write_text(STAND_IN.replace("@python@", sys.executable), encoding="utf-8")
        stand_in.chmod(0o755)
        for name in (*PROGRAMS, "id"):
            (self.bin / name).symlink_to(stand_in)

        # A private address, as an instance has: one of 10.0.0.0/8.
        address = ""
        while not address or address in self.addresses:
            address = ".".join(("10", *(str(secrets.randbelow(250) + 1) for _ in range(3))))
        self.addresses.add(address)
        self.identity = {
            "instance": "-".join(("i", secrets.token_hex(9)[:17])),
            "address": address,
            "host": f"ip-{address.replace('.', '-')}.{secrets.token_hex(6)}.internal",
        }
        self.answers: dict[str, Any] = {
            "identity": self.identity,
            "agent_active": True,
            "agent": AGENT,
            "docker": ENGINE,
            "instance_connect": True,
            "unit": UNIT,
            "environment": [],
            # What the instance knows of a user: the two of a host, the account Instance Connect's
            # package makes for its command, and one that holds others' keys.
            "users": {
                "root": {"number": 0, "home": "/root", "groups": ["root"]},
                "ubuntu": {"number": 1000, "home": "/home/ubuntu", "groups": ["ubuntu", "adm", "sudo"]},
                "ec2-instance-connect": {"number": 110, "home": "/nonexistent", "groups": ["nogroup"]},
                "keys": {"number": 990, "home": "/var/lib/keys", "groups": ["keys"]},
            },
            "silent": [],
            "lingers": [],
            "workers": [],
            "harnesses": {
                command: printed.format(VERSIONS["harnesses"][name]) for command, (name, printed) in HARNESSES.items()
            },
        }

        # The instance booted ten minutes ago, and cloud-init made its host keys half a minute later.
        self.boot = int(time.time()) - 600
        self.write("proc/stat", f"cpu  4705 356 584 3699176\nbtime {self.boot}\nprocesses 2915\n")
        for kind in ("rsa", "ecdsa", "ed25519"):
            self.host_key(kind, kind)
            for name in (f"ssh_host_{kind}_key", f"ssh_host_{kind}_key.pub"):
                self.written(name, self.boot + 30)
        key = (self.root / (ED25519 + ".pub")).read_text(encoding="utf-8").split()[1]
        digest = hashlib.sha256(base64.b64decode(key)).digest()
        self.identity |= {"key": key, "fingerprint": "SHA256:" + base64.b64encode(digest).decode().rstrip("=")}
        # sshd's settings: Ubuntu's configuration, which reads the image's file, then cloud-init's of
        # this boot, before its own, and no option of the machine's.
        self.write(CONFIG, UBUNTU)
        self.write("etc/ssh/sshd_config.d/00-rhi.conf", (FOLDER / "sshd_config").read_text(encoding="utf-8"))
        self.write("etc/ssh/sshd_config.d/50-cloud-init.conf", "PasswordAuthentication yes\n")
        self.write("etc/default/ssh", "# Options to pass to sshd\nSSHD_OPTS=\n")
        # Instance Connect's program, which its package installs. Nothing here runs it.
        self.write(EIC_PROGRAM, "#!/bin/sh\n")
        (self.root / EIC_PROGRAM).chmod(0o755)
        # The two users, with the empty file of authorized keys cloud-init leaves each.
        for home in ("root", "home/ubuntu"):
            self.write(f"{home}/.ssh/authorized_keys", "")

    def write(self, path: str, text: str) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def host_key(self, name: str, kind: str) -> None:
        """A new host key of one kind, with its public half, under the name of a kind's."""
        key = self.root / f"etc/ssh/ssh_host_{name}_key"
        key.parent.mkdir(parents=True, exist_ok=True)
        for old in (key, key.with_suffix(".pub")):
            old.unlink(missing_ok=True)
        made = [self.bin / "ssh-keygen", "-q", "-t", kind, "-N", "", "-C", f"root@{self.identity['host']}", "-f", key]
        subprocess.run(made, check=True)

    def written(self, host_key: str, moment: int) -> None:
        """The second a host key was last written in."""
        os.utime(self.root / "etc/ssh" / host_key, (moment, moment))

    def run(self, script: Path = SCRIPT, wait: int | None = None) -> Outcome:
        """One run of the script; with `wait`, it waits that many seconds for a program, not its own."""
        (self.state / "instance.json").write_text(json.dumps(self.answers), encoding="utf-8")
        environment = {
            "PATH": str(self.bin),
            "RHI_IMAGE_TEST_ROOT": str(self.root),
            "RHI_TEST_STATE": str(self.state),
        }
        if wait is not None:
            environment["RHI_IMAGE_TEST_WAIT"] = str(wait)
        command = [str(self.bin / "bash"), str(script)]
        ended = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=120, check=False)
        calls = frozenset((self.state / "calls").read_text(encoding="utf-8").split())
        return Outcome(ended.returncode, ended.stdout, ended.stderr, calls, self.identity)


def answers(**changed: object) -> Callable[[Instance], None]:
    """A fault in what the stand-ins answer."""
    return lambda instance: instance.answers.update(changed)


def harness(command: str, printed: str | None) -> Callable[[Instance], None]:
    """A fault of one harness: what its `--version` prints, or None when it fails."""
    return lambda instance: instance.answers["harnesses"].update({command: printed})


def file(path: str, text: str) -> Callable[[Instance], None]:
    """A fault that is one file of the root; `{key}` in its text is the key made for the run, and so on."""
    return lambda instance: instance.write(path, text.format(**instance.identity))


def home(user: str, folder: str) -> Callable[[Instance], None]:
    """Another home than the usual one, in what the instance knows of a user."""
    return lambda instance: instance.answers["users"][user].update(home=folder)


def written(host_key: str, seconds_after_boot: int) -> Callable[[Instance], None]:
    return lambda instance: instance.written(host_key, instance.boot + seconds_after_boot)


def every(*faults: Callable[[Instance], None]) -> Callable[[Instance], None]:
    """A fault that takes several changes."""

    def change(instance: Instance) -> None:
        for fault in faults:
            fault(instance)

    return change


def behind_a_link(host_key: str, seconds_after_boot: int) -> Callable[[Instance], None]:
    """A host key that is a link made now, to a file last written at another moment."""

    def link(instance: Instance) -> None:
        key = instance.root / "etc/ssh" / host_key
        key.rename(key.with_name("kept"))
        key.symlink_to("kept")
        instance.written("kept", instance.boot + seconds_after_boot)

    return link


def mode(path: str, bits: int) -> Callable[[Instance], None]:
    return lambda instance: (instance.root / path).chmod(bits)


def without(*paths: str) -> Callable[[Instance], None]:
    def remove(instance: Instance) -> None:
        for path in paths:
            (instance.root / path).unlink()

    return remove


# A file of sshd's settings that sshd reads before the image's, and one it reads after every other.
FIRST = "etc/ssh/sshd_config.d/00-first.conf"
LAST = "etc/ssh/sshd_config.d/99-last.conf"
A_KEY = "ssh-ed25519 {key} someone\n"
ANOTHER_KEY = "ssh-ed25519 " + base64.b64encode(secrets.token_bytes(51)).decode() + " root\n"

MATCH = "sshd-no-match-block"
# A block for one user, which changes none of the settings sshd gives to no connection in particular.
BLOCK = "Match User root\n    PermitTTY no\n"

# Each fault: the one check it fails, and what it changes of the instance. A version one digit
# longer than its pin begins with the pin.
FAULTS: dict[str, tuple[str, Callable[[Instance], None]]] = {
    "an agent of another version": ("agent-version", answers(agent=AGENT + "1")),
    "an agent that is not active": ("agent-active", answers(agent_active=False)),
    "a daemon that does not answer": ("docker-daemon", answers(docker=None)),
    "a daemon of another version": ("docker-daemon", answers(docker=ENGINE + "1")),
    "no Instance Connect": ("instance-connect-installed", answers(instance_connect=False)),
    "no command for a user's keys": ("sshd-authorized-keys-command", answers(unit=[*SSHD, "$SSHD_OPTS"])),
    "another program for a user's keys": (
        "sshd-authorized-keys-command",
        answers(unit=[*SSHD, "-o", "AuthorizedKeysCommand /usr/local/bin/keys %u %f", *EIC_USER, "$SSHD_OPTS"]),
    ),
    "Instance Connect asked for the keys of another user": (
        "sshd-authorized-keys-command",
        answers(unit=[*SSHD, "-o", EIC[1].replace("%u", "root"), *EIC_USER, "$SSHD_OPTS"]),
    ),
    # sshd makes one argument of what one pair of quotes holds: the program is given no fingerprint.
    "Instance Connect given the user and the fingerprint as one argument": (
        "sshd-authorized-keys-command",
        answers(unit=[*SSHD, "-o", EIC[1].replace("%u %f", '"%u %f"'), *EIC_USER, "$SSHD_OPTS"]),
    ),
    # sshd looks for the program before it runs it, and without one asks no one for a user's keys.
    "Instance Connect's program for a user's keys is not there": (
        "sshd-authorized-keys-command",
        without(EIC_PROGRAM),
    ),
    "Instance Connect's program for a user's keys is a file that cannot be run": (
        "sshd-authorized-keys-command",
        mode(EIC_PROGRAM, 0o644),
    ),
    # sshd looks the account up when a user logs in, and without one runs no command for their keys.
    "Instance Connect's command run as an account the instance does not have": (
        "sshd-authorized-keys-command",
        answers(unit=[*SSHD, *EIC, "-o", "AuthorizedKeysCommandUser instance-connect", "$SSHD_OPTS"]),
    ),
    "Instance Connect's command run as an account named by its number, which sshd does not look up": (
        "sshd-authorized-keys-command",
        answers(unit=[*SSHD, *EIC, "-o", "AuthorizedKeysCommandUser 110", "$SSHD_OPTS"]),
    ),
    "a password login admitted by a settings file": (
        "sshd-password-authentication",
        file(FIRST, "PasswordAuthentication yes\n"),
    ),
    "a password login admitted on sshd's command line": (
        "sshd-password-authentication",
        answers(unit=[*SSHD, "-o", "PasswordAuthentication yes", *EIC, *EIC_USER, "$SSHD_OPTS"]),
    ),
    "a password login admitted by the machine's options for sshd": (
        "sshd-password-authentication",
        file(OPTIONS, "SSHD_OPTS=-o PasswordAuthentication=yes\n"),
    ),
    "a password login admitted by an option of the machine's in quotes": (
        "sshd-password-authentication",
        file(OPTIONS, """SSHD_OPTS='-D -o "PasswordAuthentication yes"'\n"""),
    ),
    "a password login admitted by a variable of sshd's unit": (
        "sshd-password-authentication",
        every(answers(environment=["SSHD_OPTS=-oPasswordAuthentication=yes"]), file(OPTIONS, "# nothing set\n")),
    ),
    "a keyboard-interactive login admitted": (
        "sshd-kbd-interactive-authentication",
        file(FIRST, "KbdInteractiveAuthentication yes\n"),
    ),
    "a login by another method than a public key": (
        "sshd-authentication-methods",
        file(FIRST, "AuthenticationMethods publickey password\n"),
    ),
    # What a `Match` block sets is for some connections only: the block itself is the fault, and
    # the settings sshd gives to no connection in particular are those of a good image.
    "a Match block in a file sshd reads": (
        MATCH,
        file(LAST, "Match User ubuntu Address {address}\n    PasswordAuthentication yes\n"),
    ),
    "a Match block in sshd's configuration itself": (
        MATCH,
        file(CONFIG, UBUNTU + "match host {host}\n    X11Forwarding no\n"),
    ),
    "a Match block in a file that an included file includes, by a name under sshd's folder": (
        MATCH,
        every(
            file(LAST, "Include more/*.conf\n"),
            file("etc/ssh/more/keys.conf", "Match User ubuntu\n    AuthorizedKeysFile .ssh/more\n"),
        ),
    ),
    "a Match block in an included file whose name is not ASCII": (
        MATCH,
        every(file(LAST, "Include extras/sécurité.conf\n"), file("etc/ssh/extras/sécurité.conf", BLOCK)),
    ),
    "a Match block in a file included by a pattern with a class of characters": (
        MATCH,
        every(file(LAST, "Include extras/[[:digit:]]*.conf\n"), file("etc/ssh/extras/10-policy.conf", BLOCK)),
    ),
    # sshd's own reading of a pattern: only a `!` turns a set around, so a `^` is one of this set.
    "a Match block in a file included by a pattern with a set that holds a ^": (
        MATCH,
        every(file(LAST, "Include extras/[^a]*.conf\n"), file("etc/ssh/extras/a.conf", BLOCK)),
    ),
    # And sshd's own end of a pattern, after the set that holds `[:alnum:]`: this one names `a`.
    "a Match block in the file that a pattern with the class alnum names for sshd": (
        MATCH,
        every(file(LAST, "Include extras/[[:alnum:]].conf\n"), file("etc/ssh/extras/a", BLOCK)),
    ),
    "a Match block in a file included by a name in quotes": (
        MATCH,
        every(
            file(LAST, 'Include "extras/local settings.conf"\n'),
            file("etc/ssh/extras/local settings.conf", BLOCK),
        ),
    ),
    "a Match block in the configuration sshd's command line names": (
        MATCH,
        every(
            answers(unit=[*SSHD, "-f", "/etc/ssh/other_config", *EIC, *EIC_USER, "$SSHD_OPTS"]),
            file("etc/ssh/other_config", UBUNTU + BLOCK),
        ),
    ),
    "a Match block in the configuration sshd's command line names from the folder sshd starts in": (
        MATCH,
        every(
            answers(unit=[*SSHD, "-f", "etc/ssh/other_config", *EIC, *EIC_USER, "$SSHD_OPTS"]),
            file("etc/ssh/other_config", UBUNTU + BLOCK),
        ),
    ),
    # The block is the one fault: no key is held by root or ubuntu in a file sshd reads for them.
    "a Match block that names an empty file of keys, in quotes": (
        MATCH,
        every(
            file(LAST, 'Match User ubuntu\n    AuthorizedKeysFile ".ssh/their keys"\n'),
            file("home/ubuntu/.ssh/their keys", ""),
        ),
    ),
    "a Match block for another user, with a key in that user's file": (
        MATCH,
        every(
            file(LAST, "Match User nobody\n    AuthorizedKeysFile /etc/ssh/service-keys/nobody\n"),
            file("etc/ssh/service-keys/nobody", A_KEY),
        ),
    ),
    "a Match block for every connection that reads no file of keys, over a file sshd is told": (
        MATCH,
        every(
            file(FIRST, "AuthorizedKeysFile /etc/ssh/keys/%u\n"),
            file("etc/ssh/keys/root", A_KEY),
            file(LAST, "Match all\n    AuthorizedKeysFile none\n"),
        ),
    ),
    "a host key older than the boot": ("host-keys-after-boot", written("ssh_host_rsa_key.pub", -86400)),
    "a host key written in the second of the boot": ("host-keys-after-boot", written("ssh_host_ecdsa_key", 0)),
    "a host key older than the boot behind a link made since": (
        "host-keys-after-boot",
        behind_a_link("ssh_host_rsa_key", -30),
    ),
    "a host key older than the boot under a name sshd is told": (
        "host-keys-after-boot",
        every(
            file(FIRST, "HostKey /etc/ssh/ssh_host_ed25519_key\nHostKey /etc/ssh/keys/host\n"),
            file("etc/ssh/keys/host", "{key}\n"),
            written("keys/host", -30),
        ),
    ),
    "no ed25519 host key": ("host-key-ed25519", without(ED25519, ED25519 + ".pub")),
    "a key of another kind where the ed25519 host key is": (
        "host-key-ed25519",
        lambda instance: instance.host_key("ed25519", "ecdsa"),
    ),
    "the public half of another key beside the ed25519 host key": (
        "host-key-ed25519",
        file(ED25519 + ".pub", ANOTHER_KEY),
    ),
    "an ed25519 host key that sshd does not present": (
        "host-key-ed25519",
        file(FIRST, "HostKey /etc/ssh/ssh_host_ecdsa_key\n"),
    ),
    "an authorized key of ubuntu": ("no-authorized-key", file("home/ubuntu/.ssh/authorized_keys", A_KEY)),
    "an authorized key of root": ("no-authorized-key", file("root/.ssh/authorized_keys2", "# cloud\n" + A_KEY)),
    "an authorized key of ubuntu in a file sshd is told, by a name in quotes": (
        "no-authorized-key",
        every(file(FIRST, 'AuthorizedKeysFile ".ssh/their keys"\n'), file("home/ubuntu/.ssh/their keys", A_KEY)),
    ),
    "an authorized key of ubuntu in a file sshd's command line names": (
        "no-authorized-key",
        every(
            answers(unit=[*SSHD, "-o", "AuthorizedKeysFile=none /etc/ssh/keys/%u", *EIC, *EIC_USER, "$SSHD_OPTS"]),
            file("etc/ssh/keys/ubuntu", A_KEY),
        ),
    ),
    "an authorized key of root in a folder for every user's": (
        "no-authorized-key",
        every(file(FIRST, "AuthorizedKeysFile /etc/ssh/keys/%u\n"), file("etc/ssh/keys/root", A_KEY)),
    ),
    "an authorized key of ubuntu in the home the instance holds for the account": (
        "no-authorized-key",
        every(home("ubuntu", "/srv/student"), file("srv/student/.ssh/authorized_keys", A_KEY)),
    ),
    "an authorized key of ubuntu in a file sshd is told, under a home whose name is not ASCII": (
        "no-authorized-key",
        every(
            home("ubuntu", "/srv/étudiant"),
            file(FIRST, "AuthorizedKeysFile .ssh/student_keys\n"),
            file("srv/étudiant/.ssh/student_keys", A_KEY),
        ),
    ),
    "a key file of the CLI in the home the instance holds for ubuntu": (
        "no-inference-key",
        every(home("ubuntu", "/srv/student"), file("srv/student/.config/rhi/key", "{key}\n")),
    ),
    "a key file of the CLI in the home the instance holds for root": (
        "no-inference-key",
        every(home("root", "/var/root"), file("var/root/.config/rhi/key", "{key}\n")),
    ),
    "a key file of the CLI for ubuntu": ("no-inference-key", file("home/ubuntu/.config/rhi/key", "{key}\n")),
    "a key file of the CLI for root": ("no-inference-key", file("root/.config/rhi/key", "{key}\n")),
}
for _command, (_name, _printed) in HARNESSES.items():
    _pin = VERSIONS["harnesses"][_name]
    FAULTS[f"{_command} fails"] = (f"harness-{_command}", harness(_command, None))
    # One digit longer, and with a build's name after it: neither is the pin.
    for _fault, _other in (("another version", _pin + "1"), ("its pin with more after it", _pin + "+local")):
        FAULTS[f"{_command} prints {_fault}"] = (f"harness-{_command}", harness(_command, _printed.format(_other)))


@pytest.fixture(scope="module")
def outcome(tmp_path_factory: pytest.TempPathFactory) -> Callable[..., Outcome]:
    """The run against an instance with the faults named, each instance run once for the module."""

    @functools.cache
    def run(*faults: str) -> Outcome:
        instance = Instance(tmp_path_factory.mktemp("instance"))
        for fault in faults:
            FAULTS[fault][1](instance)
        return instance.run()

    return run


def test_every_check_passes_on_an_instance_of_a_good_image(outcome: Callable[..., Outcome]) -> None:
    ended = outcome()

    assert ended.checks() == dict.fromkeys(CHECKS, "passed")
    assert ended.status == 0
    assert ended.errors == ""


@pytest.mark.parametrize("fault", FAULTS)
def test_a_fault_fails_its_check_and_no_other(outcome: Callable[..., Outcome], fault: str) -> None:
    ended = outcome(fault)

    assert ended.failed() == {FAULTS[fault][0]}
    assert ended.status != 0
    assert ended.errors == ""


@pytest.mark.parametrize(
    ("unit", "options"),
    [
        (UNIT, """SSHD_OPTS='-o "PasswordAuthentication no"'\n"""),
        (UNIT, """SSHD_OPTS="-o 'PasswordAuthentication no'"\n"""),
        (UNIT, "SSHD_OPTS=-o PasswordAuthentication=no\n"),
        ([*SSHD, "-o", "${SSHD_OPTS}", *EIC, *EIC_USER], "SSHD_OPTS=  PasswordAuthentication no\n"),
    ],
)
def test_sshd_is_asked_with_its_options_as_systemd_gives_them(tmp_path: Path, unit: list[str], options: str) -> None:
    # A settings file admits a password login, and an option of the machine's, which sshd reads
    # first, refuses it: every check passes only if that option reaches sshd as one argument.
    instance = Instance(tmp_path)
    instance.answers["unit"] = unit
    instance.write(FIRST, "PasswordAuthentication yes\n")
    instance.write(OPTIONS, options)

    ended = instance.run()

    assert ended.checks() == dict.fromkeys(CHECKS, "passed")
    assert ended.status == 0


@pytest.mark.parametrize(
    "change",
    [
        every(
            file(LAST, 'Include "extras/local settings.conf" none/*.conf\n'),
            file("etc/ssh/extras/local settings.conf", "LogLevel INFO\n"),
        ),
        answers(unit=[*UNIT, "-f", "etc/ssh/sshd_config"]),
        every(
            file(FIRST, "AuthorizedKeysFile = '.ssh/their keys' none # no other\n"),
            file("home/ubuntu/.ssh/their keys", "# none yet\n"),
        ),
        # sshd removes the quotes when it makes the command's arguments: the same two.
        answers(unit=[*SSHD, "-o", EIC[1].replace("%u %f", "\"%u\"  '%f'"), *EIC_USER, "$SSHD_OPTS"]),
        # The user who logs in is an account of the instance.
        answers(unit=[*SSHD, *EIC, "-o", "AuthorizedKeysCommandUser %u", "$SSHD_OPTS"]),
        # sshd's own reading of a pattern ends after the set that holds `[:alnum:]`: it names a
        # file `a` and not this one, which sshd never reads.
        every(file(LAST, "Include extras/[[:alnum:]].conf\n"), file("etc/ssh/extras/a.conf", BLOCK)),
    ],
    ids=[
        "a file included by a name in quotes",
        "a configuration named from sshd's folder",
        "an empty file of keys",
        "Instance Connect's arguments in quotes",
        "Instance Connect's command run as the user who logs in",
        "a Match block in a file sshd's reading of an Include does not name",
    ],
)
def test_settings_written_in_another_way_that_sshd_reads_pass_every_check(
    tmp_path: Path, change: Callable[[Instance], None]
) -> None:
    instance = Instance(tmp_path)
    change(instance)

    ended = instance.run()

    assert ended.checks() == dict.fromkeys(CHECKS, "passed")
    assert ended.status == 0


@pytest.mark.parametrize(
    ("block", "keys", "theirs"),
    [
        ("Match User ubuntu Address {other}\n    AuthorizedKeysFile .ssh/sibling\n", "home/ubuntu/.ssh/sibling", True),
        ("match address {other}\n\tauthorizedkeysfile=none /etc/ssh/keys/%u # theirs\n", "etc/ssh/keys/root", True),
        ("Match User root\n    AuthorizedKeysFile ~root/.ssh/custom\n", "root/.ssh/custom", True),
        ('Match User ubuntu\n    AuthorizedKeysFile ".ssh/their keys"\n', "home/ubuntu/.ssh/their keys", True),
        ("Match Group sudo\n    AuthorizedKeysFile /etc/ssh/keys/%u-%U\n", "etc/ssh/keys/ubuntu-1000", True),
        ("Match Address {other}\n    AuthorizedKeysFile ~keys/%u\n", "var/lib/keys/root", True),
        # A file sshd reads for no login of root or of ubuntu: for another user, for a group that
        # root is not in, and for every user but the one whose name the file has.
        ("Match User nobody Address {other}\n    AuthorizedKeysFile /etc/ssh/keys/root\n", "etc/ssh/keys/root", False),
        ("Match Group sudo\n    AuthorizedKeysFile /etc/ssh/keys/%u\n", "etc/ssh/keys/root", False),
        ("Match User !ubuntu,*\n    AuthorizedKeysFile %h/.ssh/kept\n", "home/ubuntu/.ssh/kept", False),
    ],
)
def test_a_key_in_a_file_a_match_block_names_fails_its_check_too_when_the_block_is_for_root_or_ubuntu(
    tmp_path: Path, block: str, keys: str, theirs: bool
) -> None:
    # The block is one fault. A key in the file it names is another when sshd reads that file for
    # some login of root or ubuntu, here one from another address than the instance's.
    instance = Instance(tmp_path)
    other = ".".join(("10", *(str(255 - int(part)) for part in instance.identity["address"].split(".")[1:])))
    instance.write(LAST, block.format(other=other))
    instance.write(keys, A_KEY.format(**instance.identity))

    ended = instance.run()

    assert ended.failed() == ({MATCH, "no-authorized-key"} if theirs else {MATCH})
    assert ended.status != 0
    assert ended.errors == ""
    assert ended.identity["key"] not in ended.output


def test_a_match_block_for_every_connection_fails_the_check_of_a_setting_it_changes_too(tmp_path: Path) -> None:
    # sshd gives what a `Match all` block sets to every connection, over what it read before.
    instance = Instance(tmp_path)
    instance.write(LAST, "Match all\n    KbdInteractiveAuthentication yes\n")

    ended = instance.run()

    assert ended.failed() == {MATCH, "sshd-kbd-interactive-authentication"}
    assert ended.status != 0


# What sshd's settings decide: with none read, each of these checks fails. Its command line is
# read first, and names its configuration: without it, the checks of the files sshd reads fail too.
SSHD_CHECKS = {
    "sshd-authorized-keys-command",
    "sshd-authentication-methods",
    "sshd-password-authentication",
    "sshd-kbd-interactive-authentication",
    "host-key-ed25519",
    "host-keys-after-boot",
}
FILES_CHECKS = {MATCH, "no-authorized-key"}


def test_one_run_names_every_failure(outcome: Callable[..., Outcome]) -> None:
    # The first check, one in the middle and the last: none ends the run before the others.
    ended = outcome("an agent that is not active", "no ed25519 host key", "pi fails")

    assert ended.failed() == {"agent-active", "host-key-ed25519", "harness-pi"}
    assert ended.status != 0


@pytest.mark.parametrize("answer", ["silent", "lingers"])
@pytest.mark.parametrize(
    ("program", "failed"),
    [
        ("docker", {"docker-daemon"}),
        ("amazon-ssm-agent", {"agent-version"}),
        ("dpkg-query", {"instance-connect-installed"}),
        ("systemctl", {"agent-active"} | FILES_CHECKS | SSHD_CHECKS),
        ("busctl", FILES_CHECKS | SSHD_CHECKS),
        ("sshd", SSHD_CHECKS),
        ("getent", {"sshd-authorized-keys-command", "no-authorized-key", "no-inference-key"}),
        ("codex", {"harness-codex"}),
    ],
)
def test_a_program_that_does_not_end_fails_its_checks_and_the_others_still_run(
    tmp_path: Path, program: str, failed: set[str], answer: str
) -> None:
    # The run ends long before the program would: the script stops waiting for it, and goes on.
    # A program that is "silent" gives no answer, and one that "lingers" gives the right one and
    # does not end: what it printed before it was ended passes nothing.
    instance = Instance(tmp_path)
    instance.answers[answer] = [program]

    ended = instance.run(wait=1)

    assert ended.failed() == failed
    assert ended.status != 0
    assert ended.errors == ""


@pytest.mark.parametrize(
    ("path", "failed"),
    [
        ("home/ubuntu/.ssh/authorized_keys", {"no-authorized-key"}),
        (ED25519, {"host-key-ed25519"}),
        (ED25519 + ".pub", {"host-key-ed25519"}),
        (OPTIONS, FILES_CHECKS | SSHD_CHECKS),
        (CONFIG, FILES_CHECKS | SSHD_CHECKS),
        ("proc/stat", {"host-keys-after-boot"}),
    ],
)
def test_a_file_that_gives_nothing_to_read_fails_its_checks_and_the_others_still_run(
    tmp_path: Path, path: str, failed: set[str]
) -> None:
    # A pipe that no one writes to, where the file is: a program that opens it waits without end.
    instance = Instance(tmp_path)
    (instance.root / path).unlink()
    os.mkfifo(instance.root / path)

    ended = instance.run(wait=1)

    assert ended.failed() == failed
    assert ended.status != 0
    assert ended.errors == ""


def test_a_harness_is_waited_for_no_longer_than_its_time_when_a_program_it_started_goes_on(tmp_path: Path) -> None:
    instance = Instance(tmp_path)
    instance.answers["workers"] = ["codex"]

    ended = instance.run(wait=1)

    # The program codex started has not ended by itself: the run did not wait for it.
    waited = (instance.state / "worker-ended").exists()
    with contextlib.suppress(ProcessLookupError):
        os.kill(int((instance.state / "worker").read_text(encoding="utf-8")), signal.SIGKILL)
    assert not waited
    assert ended.failed() == {"harness-codex"}
    assert ended.status != 0
    assert ended.errors == ""


def test_a_pin_the_script_cannot_read_fails_the_checks_that_need_it(tmp_path: Path) -> None:
    # The script in an archive whose versions.toml names no agent: no version is the script's own.
    archive = tmp_path / "archive"
    archive.mkdir()
    shutil.copy(SCRIPT, archive / "test.sh")
    pins = (FOLDER / "versions.toml").read_text(encoding="utf-8")
    assert "[amazon-ssm-agent]" in pins
    (archive / "versions.toml").write_text(pins.replace("[amazon-ssm-agent]", "[another-agent]"), encoding="utf-8")

    ended = Instance(tmp_path).run(archive / "test.sh")

    assert ended.failed() == {"agent-version"}
    assert ended.status != 0


def test_a_pin_whose_reader_does_not_end_fails_the_checks_that_need_it(tmp_path: Path) -> None:
    # The reader of versions.toml prints the agent's pin and then does not end: the pin it
    # printed before it was ended is not one the script read.
    instance = Instance(tmp_path)
    awk, sleep = (instance.bin / "awk").resolve(), shutil.which("sleep")
    (instance.bin / "awk").unlink()
    (instance.bin / "awk").write_text(
        f"#!{instance.bin / 'bash'}\n"
        f'if [[ "$*" != *amazon-ssm-agent* ]]; then exec {awk} "$@"; fi\n'
        f'{awk} "$@"\n'
        f"exec {sleep} 300\n",
        encoding="utf-8",
    )
    (instance.bin / "awk").chmod(0o755)

    ended = instance.run(wait=1)

    assert ended.failed() == {"agent-version"}
    assert ended.status != 0
    assert ended.errors == ""


def test_the_output_names_nothing_of_the_instance(outcome: Callable[..., Outcome]) -> None:
    runs = [outcome(), *(outcome(fault) for fault in FAULTS)]

    for ended in runs:
        # Every stand-in was called, and each says the five values on its error output.
        assert ended.calls == set(PROGRAMS)
        for name, value in ended.identity.items():
            assert value not in ended.output + ended.errors, name
    # Made at each run: no two instances share a value.
    for name in runs[0].identity:
        assert len({ended.identity[name] for ended in runs}) == len(runs), name
