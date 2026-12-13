"""rhi_cli.host_ssh: the stanza for rhi-*, the proxy command, rhi host ssh and rhi host proxy (agent hosts, section 6.1)."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from rhi_cli import host_ssh, main, proxy, ssh_files

KEYS = [
    "User",
    "IdentityFile",
    "IdentitiesOnly",
    "UserKnownHostsFile",
    "GlobalKnownHostsFile",
    "StrictHostKeyChecking",
    "UpdateHostKeys",
    "ServerAliveInterval",
    "ControlMaster",
    "ControlPath",
    "ProxyCommand",
]


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


def unquote(value: str) -> str:
    """A value as ssh reads it: the double quotes and escapes removed, and `%%` one `%`."""
    assert value.startswith('"') and value.endswith('"')
    return re.sub(r"\\(.)", r"\1", value[1:-1]).replace("%%", "%")


def test_the_stanza_is_host_rhi_star_with_every_setting(home: Path) -> None:
    lines = host_ssh.stanza("linux", "/opt/py/bin/python").splitlines()
    assert lines[0] == "Host rhi-*"
    found = dict(line.strip().split(" ", 1) for line in lines[1:])
    assert list(found) == KEYS
    folder = home / "config" / "rhi" / "ssh"
    assert unquote(found.pop("IdentityFile")) == str(folder / "id_ed25519")
    assert unquote(found.pop("UserKnownHostsFile")) == str(folder / "known_hosts")
    assert found == {
        "User": "ubuntu",
        "IdentitiesOnly": "yes",
        "GlobalKnownHostsFile": "none",
        "StrictHostKeyChecking": "yes",
        "UpdateHostKeys": "no",
        "ServerAliveInterval": "60",
        "ControlMaster": "no",
        "ControlPath": "none",
        "ProxyCommand": "/opt/py/bin/python -m rhi_cli host proxy %n",
    }


def test_a_path_is_quoted_whole_for_ssh() -> None:
    word = host_ssh.config_word('/a b/c"d\\e/100%/id')
    assert word == '"/a b/c\\"d\\\\e/100%%/id"'
    assert unquote(word) == '/a b/c"d\\e/100%/id'


def test_ssh_config_replaces_the_file_whole_and_prints_the_include_line(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / "config" / "rhi" / "ssh_config"
    path.parent.mkdir(parents=True)
    path.write_text("Host old\n    User someone\n" * 50)
    old = path.stat().st_ino
    before = {p for p in home.rglob("*")}
    assert main.main(["host", "ssh-config"]) == 0
    assert path.read_text() == host_ssh.stanza()
    assert path.stat().st_ino != old  # a new file renamed over the old
    assert {p for p in home.rglob("*")} == before  # nothing else written, not even beside it
    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if line.startswith("Include")] == [f'Include "{path}"']


@pytest.mark.parametrize(
    ("platform", "path", "expected"),
    [
        (
            "linux",
            '/opt/Class [1]/a*b?\\c%"d/ssh_config',
            r'Include "/opt/Class \\[1\\]/a\\*b\\?\\\\c%%\"d/ssh_config"',
        ),
        ("win32", "C:\\Program Files [x86]\\rhi\\ssh_config", r'Include "C:/Program Files \\[x86\\]/rhi/ssh_config"'),
    ],
)
def test_the_include_line_names_the_file_itself_not_a_pattern(platform: str, path: str, expected: str) -> None:
    assert host_ssh.include_line(Path(path), platform) == expected


def test_ssh_config_writes_no_file_outside_the_clis_folder(home: Path) -> None:
    (home / "home" / ".ssh").mkdir(parents=True)
    (home / "home" / ".ssh" / "config").write_text("Host *\n")
    assert main.main(["host", "ssh-config"]) == 0
    written = {p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file()}
    assert written == {"home/.ssh/config", "config/rhi/ssh_config"}
    assert (home / "home" / ".ssh" / "config").read_text() == "Host *\n"


@pytest.mark.parametrize(
    "executable", ["/opt/py/bin/python", "/opt/my py/bin/python", '/opt/a"b/python', "/opt/100%/py"]
)
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_the_proxy_command_is_quoted_for_a_shell(platform: str, executable: str) -> None:
    line = host_ssh.proxy_command(platform, executable)
    assert line.endswith(" %n") and line.count("%") == 2 * executable.count("%") + 1
    assert shlex.split(line.replace("%%", "%")) == [executable, "-m", "rhi_cli", "host", "proxy", "%n"]


@pytest.mark.parametrize(
    ("executable", "expected"),
    [
        ("C:\\Python\\python.exe", '"C:\\Python\\python.exe"'),
        ("C:\\Program Files\\Py\\python.exe", '"C:\\Program Files\\Py\\python.exe"'),
        ('C:\\a\\"b\\python.exe', '"C:\\a\\\\\\"b\\python.exe"'),
        ("C:\\100%\\python.exe", '"C:\\100%%\\python.exe"'),
    ],
)
def test_the_proxy_command_is_between_double_quotes_on_windows(executable: str, expected: str) -> None:
    assert host_ssh.proxy_command("win32", executable) == f'{expected} "-m" "rhi_cli" "host" "proxy" "%n"'


class Ssh:
    """A stand-in for the system's ssh: which finds it, run records its command line."""

    def __init__(self, found: str | None = "/usr/bin/ssh", status: int = 0) -> None:
        self.found, self.status, self.looked, self.commands = found, status, [], []

    def which(self, name: str) -> str | None:
        self.looked.append(name)
        return self.found

    def run(self, command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, self.status)


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch) -> Ssh:
    fake = Ssh(status=7)
    monkeypatch.setattr("shutil.which", fake.which)
    monkeypatch.setattr("subprocess.run", fake.run)
    monkeypatch.setattr(ssh_files, "key_pair", lambda *_: ssh_files.KeyPair(Path("id"), "ssh-ed25519 AAAA"))
    return fake


def test_rhi_host_ssh_runs_ssh_with_every_setting_as_an_option(system: Ssh) -> None:
    assert main.main(["host", "ssh", "web"]) == 7
    [command] = system.commands
    assert command[0] == "/usr/bin/ssh" and command[-2:] == ["--", "rhi-web"]
    options = command[1:-2]
    assert options[::2] == ["-o"] * len(KEYS)
    assert options[1::2] == [f"{key}={value}" for key, value in host_ssh.settings()]


def test_rhi_host_ssh_passes_the_command_after_the_alias(system: Ssh) -> None:
    assert main.main(["host", "ssh", "web", "--", "true"]) == 7
    assert system.commands[0][-3:] == ["--", "rhi-web", "true"]


@pytest.mark.parametrize("words", [["web", "true"], ["web", "--help"], ["web", "-x", "--", "true"], []])
def test_only_the_words_after_the_separator_are_the_hosts_command(words: list[str], system: Ssh) -> None:
    with pytest.raises(SystemExit):
        main.main(["host", "ssh", *words])
    assert system.commands == []


def test_rhi_host_ssh_makes_the_key_pair_first(monkeypatch: pytest.MonkeyPatch, system: Ssh) -> None:
    def refused(*_: object) -> None:
        raise ssh_files.SshFilesError(ssh_files.NO_KEYGEN)

    monkeypatch.setattr(ssh_files, "key_pair", refused)
    assert main.main(["host", "ssh", "web"]) == 1
    assert system.commands == []


def test_rhi_host_ssh_looks_for_ssh_exe_on_windows(system: Ssh) -> None:
    assert host_ssh.ssh("web", platform="win32", which=system.which, run=system.run) == 7
    assert system.looked[0] == "ssh.exe"


def test_a_name_that_is_not_a_hosts_runs_nothing(system: Ssh, capsys: pytest.CaptureFixture[str]) -> None:
    assert main.main(["host", "ssh", "Web;x"]) == 1
    assert capsys.readouterr().err == f"rhi host ssh: {host_ssh.NOT_A_NAME}\n"
    assert system.commands == []


def test_a_missing_ssh_is_a_fixed_sentence(system: Ssh, capsys: pytest.CaptureFixture[str]) -> None:
    system.found = None
    assert main.main(["host", "ssh", "web"]) == 1
    assert capsys.readouterr().err == f"rhi host ssh: {host_ssh.NO_SSH}\n"

    def gone(*_: object, **__: object) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError(2, "No such file", "/usr/bin/ssh")

    assert host_ssh.ssh("web", which=Ssh().which, run=gone) == 1
    assert capsys.readouterr().err == f"rhi host ssh: {host_ssh.NO_SSH}\n"


@pytest.fixture
def proxied(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names: list[str] = []
    monkeypatch.setattr(proxy, "run", lambda name: names.append(name) or 5)
    return names


def test_rhi_host_proxy_runs_the_proxy_for_the_aliass_host(proxied: list[str]) -> None:
    assert main.main(["host", "proxy", "rhi-web"]) == 5
    assert proxied == ["web"]


@pytest.mark.parametrize("argument", ["web", "rhi-", "ssh-web", "rhi-Web", "rhi-web-", "rhi-a b", "xrhi-web"])
def test_any_other_argument_of_the_proxy_is_refused(
    argument: str, proxied: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main.main(["host", "proxy", argument]) == 1
    assert capsys.readouterr().err == f"rhi host proxy: {host_ssh.NOT_AN_ALIAS}\n"
    assert proxied == []


def test_python_m_rhi_cli_is_the_rhi_command() -> None:
    client = Path(__file__).resolve().parents[3] / "client"
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join([str(client), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(
        [sys.executable, "-m", "rhi_cli", "host", "--help"],
        check=False,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0
    assert {"ssh", "ssh-config", "proxy"} <= set(done.stdout.split())
