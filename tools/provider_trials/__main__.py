"""The provider trials' operator CLI (docs/runbooks/provider-trials.md), run from the checkout's root:

    uv run --locked python -m tools.provider_trials doctor --profile <profile>
    uv run --locked python -m tools.provider_trials probe upcloud --profile <upcloud-profile>
    uv run --locked python -m tools.provider_trials probe nebius --profile <nebius-profile>

The commands are fixed. Anything else is refused before a file is read: another command or
provider, an extra argument, a URL, or what looks like a credential (an option naming one, or a
`key=value` word). A refusal names a code from `results.Code`, never the argument.

**doctor** is offline. It checks the host and one profile, and reads nothing secret:

- the profile (`config.py`) for the operation;
- the profile, the credential file it references, and the state folder: each must be the
  operator's (the running user's), open to nobody else (no group or other bits), and in no git
  work tree, this checkout included, and on no shared or Windows mount. For the credential file,
  only its metadata is read, never its content;
- the state folder: it has room for evidence;
- the checkout: it is the operator's, writable by nobody else, and has no local change;
- the prerequisites: `uv` and `git` on the `PATH`, systemd running, and the clock synchronised.

**probe** runs the same checks with the profile's stricter rules (no placeholder), then hands the
profile to its provider's module, `probe_upcloud` or `probe_nebius`, imported only then. A module
that is not there, or has no `run`, fails closed: this change provides neither.
"""

from __future__ import annotations

import dataclasses
import importlib
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from . import config
from .results import Code, Diagnostic, Field, Outcome, Provider, Severity, render

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
PROBES = {Provider.UPCLOUD: "probe_upcloud", Provider.NEBIUS: "probe_nebius"}
STATE_FOLDER = "rhi-provider-trials"
MIN_FREE_BYTES = 512 * 2**20
# File systems another machine or Windows can write to: nothing private lives on one.
SHARED_FILESYSTEMS = frozenset({"9p", "drvfs", "v9fs", "virtiofs", "cifs", "smb3", "nfs", "nfs4", "fuse.sshfs"})
USAGE = "usage: python -m tools.provider_trials {doctor | probe {upcloud,nebius}} --profile PATH"
CREDENTIAL_WORD = re.compile(r"token|secret|passw|credential|api.?key|private.?key|bearer|auth", re.IGNORECASE)
URL_WORD = re.compile(r"://|^(?:https?|ftp|ssh|file|s3):|^www\.", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class Host:
    """What the doctor looks at, so that a test can stand in for every part of it."""

    uid: int
    checkout: Path
    state: Path
    path: str
    shared_roots: tuple[Path, ...]
    systemd: Callable[[], bool]
    run: Callable[[list[str]], subprocess.CompletedProcess[str]]
    free_bytes: Callable[[Path], int]

    @classmethod
    def current(cls) -> Host:
        state_home = os.environ.get("XDG_STATE_HOME", "")
        base = Path(state_home) if state_home.startswith("/") else Path.home() / ".local" / "state"
        return cls(
            uid=os.getuid(),
            checkout=ROOT,
            state=base / STATE_FOLDER,
            path=os.environ.get("PATH", ""),
            shared_roots=_shared_roots(),
            systemd=lambda: Path("/run/systemd/system").is_dir(),  # as sd_booted(3) tells
            run=_run,
            free_bytes=lambda path: shutil.disk_usage(path).free,
        )


def _shared_roots() -> tuple[Path, ...]:
    roots = {Path("/mnt")}  # where WSL mounts the Windows drives
    try:
        mounts = Path("/proc/self/mounts").read_text(encoding="utf-8").splitlines()
    except OSError:
        mounts = []
    for line in mounts:
        fields = line.split()
        if len(fields) > 2 and fields[2] in SHARED_FILESYSTEMS and fields[1] != "/":
            roots.add(Path(fields[1].replace("\\040", " ")))
    return tuple(sorted(roots))


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """A child's result. Its output is compared, never shown, and it gets no secret in its environment."""
    env = {"PATH": os.environ.get("PATH", ""), "LC_ALL": "C", "HOME": os.environ.get("HOME", "/")}
    try:
        return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=20, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(argv, 127, "", "")


# The doctor.


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _location(path: Path, field: Field, host: Host) -> list[Diagnostic]:
    resolved = path.resolve()  # a link into the checkout or onto a mount counts where it leads
    found = []
    work_tree = any((folder / ".git").exists() for folder in (resolved, *resolved.parents))
    if work_tree or _inside(resolved, host.checkout.resolve()):
        found.append(Diagnostic(Code.TRACKED_PATH, field))
    if any(_inside(resolved, root.resolve()) for root in host.shared_roots):
        found.append(Diagnostic(Code.SHARED_PATH, field))
    return found


def _private(path: Path, field: Field, host: Host, *, folder: bool) -> list[Diagnostic]:
    """Metadata only: the file or folder exists, is the operator's and nobody else's, in a folder
    that nobody else may change."""
    try:
        info, parent = path.stat(), path.resolve().parent.stat()
    except OSError:
        return [Diagnostic(Code.MISSING_PATH, field)]
    found = []
    if stat.S_ISDIR(info.st_mode) != folder or not (folder or stat.S_ISREG(info.st_mode)):
        found.append(Diagnostic(Code.WRONG_KIND, field))
    if info.st_uid != host.uid:
        found.append(Diagnostic(Code.WRONG_OWNER, field))
    if info.st_mode & 0o077 or parent.st_mode & 0o022 or parent.st_uid not in (host.uid, 0):
        found.append(Diagnostic(Code.UNSAFE_PERMISSIONS, field))
    return found


def _checkout(host: Host) -> list[Diagnostic]:
    try:
        info = host.checkout.stat()
    except OSError:
        return [Diagnostic(Code.MISSING_PATH, Field.CHECKOUT)]
    found = []
    if info.st_uid != host.uid:
        found.append(Diagnostic(Code.WRONG_OWNER, Field.CHECKOUT))
    if info.st_mode & 0o022:
        found.append(Diagnostic(Code.UNSAFE_PERMISSIONS, Field.CHECKOUT))
    git = shutil.which("git", path=host.path)
    if git is None:
        return [*found, Diagnostic(Code.MISSING_PREREQUISITE, Field.GIT)]
    status = host.run([git, "-C", str(host.checkout), "status", "--porcelain", "--untracked-files=no"])
    if status.returncode != 0 or status.stdout.strip():
        found.append(Diagnostic(Code.CHECKOUT_MODIFIED, Field.CHECKOUT))
    return found


def _prerequisites(host: Host) -> list[Diagnostic]:
    found = []
    if shutil.which("uv", path=host.path) is None:
        found.append(Diagnostic(Code.MISSING_PREREQUISITE, Field.UV))
    if not host.systemd():
        found.append(Diagnostic(Code.MISSING_PREREQUISITE, Field.SYSTEMD))
    timedatectl = shutil.which("timedatectl", path=host.path)
    clock = host.run([timedatectl, "show", "--property=NTPSynchronized", "--value"]) if timedatectl else None
    if clock is None or clock.returncode != 0 or clock.stdout.strip() != "yes":
        found.append(Diagnostic(Code.MISSING_PREREQUISITE, Field.CLOCK))
    return found


def doctor(path: Path, operation: config.Operation, host: Host) -> tuple[config.Profile | None, list[Diagnostic]]:
    """The profile, when nothing is wrong, and every finding, sorted."""
    found = _location(path, Field.PROFILE, host) + _private(path, Field.PROFILE, host, folder=False)
    profile = None
    if not any(d.code in (Code.MISSING_PATH, Code.WRONG_KIND) for d in found):
        profile, more = config.load(path, operation)
        found += more
    if profile is not None and (credential := profile.credential_path) is not None:
        found += _location(credential, Field.CREDENTIAL_FILE, host)
        found += _private(credential, Field.CREDENTIAL_FILE, host, folder=False)
    state = _location(host.state, Field.STATE, host) + _private(host.state, Field.STATE, host, folder=True)
    if not state and host.free_bytes(host.state) < MIN_FREE_BYTES:
        state.append(Diagnostic(Code.STORAGE_LOW, Field.STATE))
    found += state + _checkout(host) + _prerequisites(host)
    found = sorted(set(found))
    return (None if any(d.severity == Severity.ERROR for d in found) else profile), found


# The command line.


def parse_argv(argv: Sequence[str]) -> tuple[str, Provider | None, Path] | Diagnostic:
    """The command, its provider and the profile's path, or why the words are refused."""
    for word in argv:
        if URL_WORD.search(word):
            return Diagnostic(Code.URL_ARGUMENT)
        option = word.startswith("-") and not word.startswith("--profile=")
        if (option and CREDENTIAL_WORD.search(word)) or ("=" in word and not word.startswith("--profile=")):
            return Diagnostic(Code.CREDENTIAL_ARGUMENT)
    words, profile, rest = [], None, list(argv)
    while rest:
        word = rest.pop(0)
        if word == "--profile" and rest and profile is None:
            profile = rest.pop(0)
        elif word.startswith("--profile=") and profile is None:
            profile = word.removeprefix("--profile=")
        else:
            words.append(word)
    if not profile or profile.startswith("-"):
        return Diagnostic(Code.USAGE)
    if words == ["doctor"]:
        return "doctor", None, Path(profile)
    if len(words) == 2 and words[0] == "probe" and words[1] in {p.value for p in PROBES}:
        return "probe", Provider(words[1]), Path(profile)
    return Diagnostic(Code.USAGE)


def _probe(provider: Provider, profile: config.Profile, host: Host, importer: Callable[[str], ModuleType]) -> int:
    """Hand the profile to the provider's module, imported only now; fail closed without one."""
    try:
        module = importer(f"{__package__ or 'provider_trials'}.{PROBES[provider]}")
    except ImportError:
        module = None
    run = getattr(module, "run", None)
    if not callable(run):
        print(Diagnostic(Code.PROBE_UNAVAILABLE, Field.PROBE).render())
        print("probe: failed")
        return 1
    summary = run(profile, host)
    print(render(summary))
    return 0 if summary.outcome == Outcome.PASSED else 1


def main(
    argv: Sequence[str] | None = None,
    host: Host | None = None,
    importer: Callable[[str], ModuleType] = importlib.import_module,
) -> int:
    words = sys.argv[1:] if argv is None else argv
    if list(words) in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    parsed = parse_argv(words)
    if isinstance(parsed, Diagnostic):
        print(parsed.render())
        print(USAGE)
        return 2
    command, provider, path = parsed
    host = host or Host.current()
    profile, found = doctor(path, "probe" if provider else "doctor", host)
    if provider is not None and profile is not None and profile.provider != provider:
        found, profile = [*found, Diagnostic(Code.PROVIDER_MISMATCH, Field.PROFILE)], None
    for diagnostic in found:
        print(diagnostic.render())
    if profile is None:
        print(f"{command}: failed")
        return 1
    if provider is None:
        print("doctor: passed")
        return 0
    return _probe(provider, profile, host, importer)


if __name__ == "__main__":
    sys.exit(main())
