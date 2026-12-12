"""The agent hosts' login script (services/hosts/image/rhi-host-login.sh; docs/design/agent-hosts.md,
sections 4.3 and 6.3): every interactive shell of a host gets RHI_API_KEY from `rhi token`, once, and
a login with no Codex profile runs `rhi harness on codex`, quietly and for 5 seconds at most.

The file is sourced here under dash and under bash, with a temporary home and stand-ins first on
the PATH: an `rhi` that records what it is asked and answers as each case needs, and a `timeout`
that records its arguments and runs the system's own. Each run is compared with the same shell
sourcing an empty file at the same path. The key the stand-in prints is made here.
install.sh is not run: its step runs with an `install` that says what it was asked, against a
temporary bash.bashrc, and tests/container/test_hosts_image_install.py runs the script.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from rhi_cli import harness

REPO = Path(__file__).resolve().parents[3]
FOLDER = REPO / "services" / "hosts" / "image"
SCRIPT = FOLDER / "rhi-host-login.sh"
INSTALLED = "/etc/profile.d/rhi-host-login.sh"
SOURCING = f"if [ -r {INSTALLED} ]; then . {INSTALLED}; fi"

# Found before any PATH is changed; a host without them fails here rather than skipping.
def found(name: str) -> str:
    path = shutil.which(name)
    assert path, f"the tests need {name}"
    return path


TIMEOUT, DASH, BASH = found("timeout"), found("dash"), found("bash")
SHELLS = {"dash": [DASH], "bash": [BASH, "--norc", "--noprofile"]}

TOKEN, CODEX = "token", "harness on codex"
# How the stand-in answers each request: `key` prints the test's key with the count of tokens
# asked so far after it, `write` writes Codex's profile, `noisy` and `fail` print on both streams
# (`noisy` exits 0), `empty` prints nothing, and `hang` never ends until SIGINT.
RHI = """#!/bin/sh
dir="$(dirname "$0")"
echo "$*" >>"$dir/calls"
echo "$* stdin=$(readlink /proc/$$/fd/0)" >>"$dir/inputs"
case "$*" in
  token) mode="$(cat "$dir/token.mode")" ;;
  "harness on codex") mode="$(cat "$dir/codex.mode")" ;;
  *) exit 64 ;;
esac
case "$mode" in
  key) echo "$(cat "$dir/key")$(grep -c '^token$' "$dir/calls")" ;;
  write) mkdir -p "${CODEX_HOME:-$HOME/.codex}" && echo 'model = "m"' >"${CODEX_HOME:-$HOME/.codex}/rhi.config.toml" ;;
  noisy) echo "$(cat "$dir/key")1"; echo out-noise; echo err-noise >&2 ;;
  fail) echo out-noise; echo err-noise >&2; exit 1 ;;
  empty) ;;
  hang) trap 'echo "$* INT" >>"$dir/calls"; exit 130' INT; while :; do sleep 0.1; done ;;
esac
"""


@dataclass
class Host:
    """A home, the stand-ins' folder, and a copy of the file (or an empty one) to source."""

    root: Path

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def bin(self) -> Path:
        return self.root / "bin"

    @property
    def sourced(self) -> Path:
        return self.root / "login.sh"

    @property
    def key(self) -> str:
        return (self.bin / "key").read_text(encoding="utf-8")

    def answer(self, token: str = "key", codex: str = "fail") -> None:
        (self.bin / "token.mode").write_text(token, encoding="utf-8")
        (self.bin / "codex.mode").write_text(codex, encoding="utf-8")

    def calls(self) -> list[str]:
        log = self.bin / "calls"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def run(
        self,
        shell: str,
        script: str,
        *,
        interactive: bool = True,
        with_file: bool = True,
        env: dict[str, str] | None = None,
        before: str = "",
    ) -> subprocess.CompletedProcess[str]:
        """One shell that runs `before`, sources the file (or an empty one in its place) and then runs `script`.

        The shell stops at the first command that fails, and its standard input is a pipe, so a
        command of the file that does not read /dev/null shows.
        """
        self.sourced.write_bytes(SCRIPT.read_bytes() if with_file else b"")
        base = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin"} | (env or {})
        options = ["-i"] if interactive else []
        command = [*SHELLS[shell], *options, "-c", f"set -eu; {before} . {self.sourced}; {script}"]
        return subprocess.run(command, input="", env=base, cwd=self.root, capture_output=True, text=True, timeout=60, check=False)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    made = Host(tmp_path)
    made.home.mkdir()
    made.bin.mkdir()
    (made.bin / "rhi").write_text(RHI, encoding="utf-8")
    (made.bin / "timeout").write_text(f'#!/bin/sh\necho "timeout $*" >>"$(dirname "$0")/calls"\nexec {TIMEOUT} "$@"\n', "utf-8")
    for name in ("rhi", "timeout"):
        (made.bin / name).chmod(0o755)
    (made.bin / "key").write_text("rhi-" + secrets.token_urlsafe(24), encoding="utf-8")
    made.answer()
    return made


def environment(host: Host, name: str) -> dict[str, str]:
    lines = (host.root / name).read_text(encoding="utf-8").splitlines()
    return dict(line.partition("=")[::2] for line in lines if "=" in line)


# What a shell does after the file: says it went on, and writes its exported environment.
AFTER = "echo went-on; env >env-{0}; echo \"$-\" >opts-{0}; set -o >>opts-{0}"


@pytest.mark.parametrize("shell", SHELLS)
def test_a_shell_that_is_not_interactive_runs_nothing_and_is_left_as_it_was(host: Host, shell: str) -> None:
    ran = host.run(shell, AFTER.format("with"), interactive=False)
    alone = host.run(shell, AFTER.format("without"), interactive=False, with_file=False)
    assert host.calls() == []
    assert (ran.stdout, ran.stderr) == (alone.stdout, alone.stderr) == ("went-on\n", "")
    assert environment(host, "env-with") == environment(host, "env-without")
    assert (host.root / "opts-with").read_bytes() == (host.root / "opts-without").read_bytes()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(("token", "codex"), [("key", "fail"), ("noisy", "noisy"), ("fail", "fail"), ("hang", "write")])
def test_an_interactive_shell_prints_what_it_prints_without_the_file(host: Host, shell: str, token: str, codex: str) -> None:
    host.answer(token, codex)
    ran = host.run(shell, AFTER.format("with"))
    alone = host.run(shell, AFTER.format("without"), with_file=False)
    assert (ran.stdout, ran.stderr) == (alone.stdout, alone.stderr)
    assert "went-on" in ran.stdout.splitlines()


@pytest.mark.parametrize("shell", SHELLS)
def test_an_interactive_shell_exports_the_key_rhi_token_printed_and_nothing_else(host: Host, shell: str) -> None:
    host.run(shell, AFTER.format("with"))
    host.run(shell, AFTER.format("without"), with_file=False)
    with_file, without = environment(host, "env-with"), environment(host, "env-without")
    assert with_file.pop("RHI_API_KEY") == host.key + "1"
    assert with_file == without
    # Each command reads /dev/null, under timeout's SIGINT after 5 seconds and nothing else.
    # The switch runs in a shell started to look at the profile's path, as the CLI sees it.
    asked = host.calls()
    assert asked[:2] == [f"timeout --signal=INT 5 rhi {TOKEN}", TOKEN]
    assert asked[2].startswith("timeout --signal=INT 5 /bin/sh -c ")
    assert asked[3:] == [CODEX]
    inputs = (host.bin / "inputs").read_text(encoding="utf-8").splitlines()
    assert inputs == [f"{TOKEN} stdin=/dev/null", f"{CODEX} stdin=/dev/null"]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("token", ["fail", "empty"])
@pytest.mark.parametrize("before", [None, "set-before"])
def test_a_token_that_fails_or_prints_nothing_leaves_the_variable_as_it_was(
    host: Host, shell: str, token: str, before: str | None
) -> None:
    host.answer(token)
    host.run(shell, AFTER.format("with"), env={"RHI_API_KEY": before} if before else None)
    assert environment(host, "env-with").get("RHI_API_KEY") == before


@pytest.mark.parametrize("shell", SHELLS)
def test_a_traced_shell_prints_what_it_prints_without_the_file_and_keeps_its_options(host: Host, shell: str) -> None:
    ran = host.run(shell, AFTER.format("with"), before="set -a -x;")
    alone = host.run(shell, AFTER.format("without"), with_file=False, before="set -a -x;")
    assert ran.returncode == alone.returncode == 0
    assert (ran.stdout, ran.stderr) == (alone.stdout, alone.stderr)
    assert environment(host, "env-with")["RHI_API_KEY"] == host.key + "1"
    assert (host.root / "opts-with").read_bytes() == (host.root / "opts-without").read_bytes()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("before", ["", "set -a;"])
def test_sourced_twice_it_runs_once_and_a_shell_started_from_it_runs_again(host: Host, shell: str, before: str) -> None:
    # A shell that exports every variable it sets (`set -a`) does not export the mark either.
    child = " ".join([*SHELLS[shell], "-i", "-c", f"'. {host.sourced}; printenv RHI_API_KEY'"])
    ran = host.run(shell, f". {host.sourced}; env >env-with; echo child >>bin/calls; {child}", before=before)
    host.run(shell, "env >env-without", with_file=False, before=before)
    asked = host.calls()
    parent, children = asked[: asked.index("child")], asked[asked.index("child") + 1 :]
    assert parent.count(TOKEN) == 1
    assert parent.count(CODEX) <= 1
    assert children.count(TOKEN) == 1
    # The mark is not inherited: the child asked again, and has the key of its own ask.
    assert ran.stdout.splitlines()[-1] == host.key + "2"
    with_file, without = environment(host, "env-with"), environment(host, "env-without")
    assert set(with_file) - set(without) == {"RHI_API_KEY"}


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("codex_home", [None, "", "codex-home"])
def test_each_login_runs_the_codex_switch_until_a_profile_is_there(host: Host, shell: str, codex_home: str | None) -> None:
    env = {} if codex_home is None else {"CODEX_HOME": str(host.root / codex_home) if codex_home else ""}
    profile = (host.root / codex_home if codex_home else host.home / ".codex") / "rhi.config.toml"

    def logins() -> int:
        host.run(shell, "true", env=env)
        return host.calls().count(CODEX)

    # A switch that fails is tried again at the next login, and one that wrote the profile is not.
    host.answer(codex="fail")
    assert [logins(), logins()] == [1, 2]
    host.answer(codex="write")
    assert logins() == 3
    assert profile.exists()
    assert [logins(), logins()] == [3, 3]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("codex_home", [None, "codex-home"])
@pytest.mark.parametrize("held", ["empty", "link", "dangling-link", "switched-on-then-off"])
def test_anything_at_the_profiles_path_is_left_alone(
    host: Host, shell: str, codex_home: str | None, held: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CODEX_HOME": str(host.root / codex_home)} if codex_home else {}
    monkeypatch.setenv("HOME", str(host.home))
    if codex_home:
        monkeypatch.setenv("CODEX_HOME", env["CODEX_HOME"])
    else:
        monkeypatch.delenv("CODEX_HOME", raising=False)
    profile = harness.codex_profile()
    profile.parent.mkdir(parents=True, exist_ok=True)
    if held == "empty":
        profile.write_text("", encoding="utf-8")
    elif held == "link":
        (host.root / "elsewhere.toml").write_text("", encoding="utf-8")
        profile.symlink_to(host.root / "elsewhere.toml")
    elif held == "dangling-link":
        profile.symlink_to(host.root / "nowhere.toml")
    else:
        # The CLI's own `on` and then `off`: the file is left, emptied.
        harness.configure_codex("https://example.com", "coursework")
        harness.clear_codex()
        assert profile.read_text(encoding="utf-8").strip() == ""

    host.run(shell, "true", env=env)
    assert CODEX not in host.calls()
    assert TOKEN in host.calls()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("held", ["default", "unexported"])
def test_the_profile_looked_at_is_the_one_the_cli_sees_through_an_exported_codex_home_alone(
    host: Host, shell: str, held: str
) -> None:
    # CODEX_HOME set in the shell and not exported is not the CLI's: the profile is the one in .codex.
    profile = (host.home / ".codex" if held == "default" else host.root / "unexported") / "rhi.config.toml"
    profile.parent.mkdir()
    profile.write_text("", encoding="utf-8")
    host.run(shell, "true", before=f"CODEX_HOME={host.root / 'unexported'};")
    assert (CODEX in host.calls()) == (held == "unexported")


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("hangs", ["token", "codex"])
def test_a_command_that_never_ends_is_interrupted_and_the_shell_goes_on(host: Host, shell: str, hangs: str) -> None:
    host.answer(token="hang" if hangs == "token" else "key", codex="hang" if hangs == "codex" else "fail")
    started = time.monotonic()
    ran = host.run(shell, "echo went-on")
    took = time.monotonic() - started
    assert "went-on" in ran.stdout.splitlines()
    assert took < 8, took
    hung = TOKEN if hangs == "token" else CODEX
    assert f"{hung} INT" in host.calls()


def install_step(work: Path, bashrc: Path) -> subprocess.CompletedProcess[str]:
    script = (FOLDER / "install.sh").read_text(encoding="utf-8")
    step = script.split("# --- The login script", 1)[1].split("\n# --- ", 1)[0].partition("\n")[2]
    assert "/etc/bash.bashrc" in step
    before = f"""set -euo pipefail; shopt -s inherit_errexit; here='{FOLDER}' work='{work}'
install() {{ echo "install ${{*:1:$#-2}} ${{*: -1}}"; cp "${{@: -2:1}}" "$work/$(basename "${{*: -1}}")"; }}
"""
    return subprocess.run(
        [BASH, "-c", before + step.replace("/etc/bash.bashrc", str(bashrc))],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("ended", [True, False])
def test_install_puts_the_file_in_profile_d_and_sources_it_once_from_bash_bashrc(tmp_path: Path, ended: bool) -> None:
    # A bash.bashrc whose last line has no line end keeps that line whole, and the sourcing line stands alone.
    bashrc = tmp_path / "bash.bashrc"
    others = '[ -z "$PS1" ] && return\n# shopt -s checkwinsize' + ("\n" if ended else "")
    bashrc.write_text(others, encoding="utf-8")

    first = install_step(tmp_path, bashrc)
    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines() == [f"install --owner root --group root --mode 0644 {INSTALLED}"]
    assert (tmp_path / Path(INSTALLED).name).read_bytes() == SCRIPT.read_bytes()
    after_first = bashrc.read_text(encoding="utf-8")
    assert after_first == others + ("" if ended else "\n") + SOURCING + "\n"

    second = install_step(tmp_path, bashrc)
    assert second.returncode == 0, second.stderr
    assert bashrc.read_text(encoding="utf-8") == after_first
