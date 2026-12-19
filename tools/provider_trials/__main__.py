"""The provider trials' operator CLI (docs/runbooks/provider-trials.md), run from the checkout's root:

    uv run --locked python -m tools.provider_trials doctor --profile <profile>
    uv run --locked python -m tools.provider_trials probe upcloud --profile <upcloud-profile>
    uv run --locked python -m tools.provider_trials probe nebius --profile <nebius-profile>

The commands are fixed. Anything else is refused before a file is read: another command or
provider, an extra argument, a URL, or what looks like a credential (an option naming one, or a
`key=value` word). A refusal names a code from `results.Code`, never the argument.

**doctor** is offline. It checks the host and one profile, and reads nothing secret:

- the profile (`config.py`) for the operation;
- the profile, the credential file it references, and the state folder (with its `runs` folder,
  once there): each must be the operator's (the running user's), open to nobody else (no group or
  other bits), open to the operator (a file readable, a folder rwx and no link, as
  `results.write_evidence` requires), and in no git work tree, this checkout included, and on no
  shared or Windows mount. For the credential file, only its metadata is read, never its content;
- the state folder: it has room for evidence;
- the checkout: it is the operator's, writable by nobody else, and has no local change, no
  untracked file, and no ignored file in this package but Python's byte-code cache;
- the prerequisites: `uv` and `git` on the `PATH`, systemd running, and the clock synchronised.

**probe** runs the same checks with the profile's stricter rules (no placeholder), then hands the
profile to its provider's module, `upcloud` (the read-only preflight of
docs/runbooks/provider-trials-upcloud.md) or `nebius` (that of
docs/runbooks/provider-trials-nebius.md), imported only then. A module that is not there, or has
no `run`, fails closed.

**A trial** (`controller.py`, `journal.py`) has six more commands:

    uv run --locked python -m tools.provider_trials plan --plan <plan>
    uv run --locked python -m tools.provider_trials approve --plan <plan>
    uv run --locked python -m tools.provider_trials run {upcloud,nebius}
    uv run --locked python -m tools.provider_trials {status,cancel,reconcile} <ref>

- `plan` checks a private plan file (`plan.py`) and prints its digest and worst-case estimate.
- `approve` is the operator's alone: the plan passes the doctor's private-file checks, the state
  folder is the operator's, and at a terminal the operator retypes the digest. It records one
  pending approval with a frozen copy of the plan, and prints its private reference.
- `run` takes a provider and nothing else: no path, endpoint, image or command. Its trial module,
  `upcloud_trial` or `trial_nebius`, is imported first and only then. A module that is not there
  fails closed before any approval is consumed; one that lacks a hook, the guard included, or
  cannot build them for the plan (UpCloud's without its site file) fails closed once the approval
  is consumed, and releases it undispatched. Then the trial runs (`controller.run`).
- `status`, `cancel` and `reconcile` act on an attempt by its reference, and check neither the
  launch authority nor the plan's expiry. `reconcile` at a terminal also takes the operator's
  resolution of an attempt that stays unresolved, or of a lost journal, once the provider's
  records are checked. It is not asked for, and none is recorded, while the cleaner's last answer
  shows the create still pending, something of the attempt still listed, or a resource of it that
  its last lookup still found or did not answer for (`unconfirmed <count>`).
- `run` exits 0 only for a trial that passed, was deleted, and whose evidence was written.

Every command, the doctor's included, uses one state folder: `.local/state/rhi-provider-trials`
under the operator's home as the account database gives it (`operator_state`). No variable of the
caller's environment, `HOME` or `XDG_STATE_HOME` among them, can move it, so every invocation of
the operator locks and reads the same journal, whichever provider it names.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from . import config, controller
from . import plan as plans
from .journal import Journal, JournalError, Phase, Trial
from .results import Code, Diagnostic, Field, Outcome, Provider, Severity, in_work_tree, render

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
PROBES = {Provider.UPCLOUD: "upcloud", Provider.NEBIUS: "nebius"}
PACKAGE = "tools/provider_trials"
STATE_FOLDER = "rhi-provider-trials"
MIN_FREE_BYTES = 512 * 2**20
# File systems another machine or Windows can write to: nothing private lives on one.
SHARED_FILESYSTEMS = frozenset({"9p", "drvfs", "v9fs", "virtiofs", "cifs", "smb3", "nfs", "nfs4", "fuse.sshfs"})
USAGE = (
    "usage: python -m tools.provider_trials {doctor | probe {upcloud,nebius}} --profile PATH\n"
    "       python -m tools.provider_trials {plan | approve} --plan PATH\n"
    "       python -m tools.provider_trials run {upcloud,nebius}\n"
    "       python -m tools.provider_trials {status | cancel | reconcile} REF"
)
REF = re.compile(r"[0-9a-f]{16}")
OPTIONS = {"doctor": "--profile", "probe": "--profile", "plan": "--plan", "approve": "--plan"}
BY_REFERENCE = frozenset({"status", "cancel", "reconcile"})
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
        return cls(
            uid=os.getuid(),
            checkout=ROOT,
            state=operator_state(),
            path=os.environ.get("PATH", ""),
            shared_roots=_shared_roots(),
            systemd=lambda: Path("/run/systemd/system").is_dir(),  # as sd_booted(3) tells
            run=_run,
            free_bytes=lambda path: shutil.disk_usage(path).free,
        )


def operator_state() -> Path:
    """The state folder of the running user, from the account database: no variable of the
    caller's environment moves it."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "state" / STATE_FOLDER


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
    try:
        resolved = path.resolve()  # a link into the checkout or onto a mount counts where it leads
        work_tree = in_work_tree(resolved)
    except OSError:  # a name too long, a loop: its message would quote the path
        return [Diagnostic(Code.PATH_UNUSABLE, field)]
    found = []
    if work_tree or _inside(resolved, host.checkout.resolve()):
        found.append(Diagnostic(Code.TRACKED_PATH, field))
    if any(_inside(resolved, root.resolve()) for root in host.shared_roots):
        found.append(Diagnostic(Code.SHARED_PATH, field))
    return found


def _private(path: Path, field: Field, host: Host, *, folder: bool) -> list[Diagnostic]:
    """Metadata only: the file or folder exists, is the operator's and nobody else's, in a folder
    that nobody else may change, and the operator may read the file, or use the folder to write
    evidence. A folder is the folder itself, never a link to one, as `results.write_evidence`
    requires."""
    try:
        info, parent = (path.lstat() if folder else path.stat()), path.resolve().parent.stat()
    except OSError:
        return [Diagnostic(Code.MISSING_PATH, field)]
    if stat.S_ISDIR(info.st_mode) != folder or not (folder or stat.S_ISREG(info.st_mode)):
        return [Diagnostic(Code.WRONG_KIND, field)]
    found = []
    if info.st_uid != host.uid:
        found.append(Diagnostic(Code.WRONG_OWNER, field))
    if info.st_mode & 0o077 or parent.st_mode & 0o022 or parent.st_uid not in (host.uid, 0):
        found.append(Diagnostic(Code.UNSAFE_PERMISSIONS, field))
    needed = 0o700 if folder else 0o400
    if info.st_mode & needed != needed:
        found.append(Diagnostic(Code.ACCESS_MISSING, field))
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
    # Every change, untracked files included, and ignored files where a probe would be imported
    # from: code that is not the pinned commit's is never dispatched to.
    argv = [git, "-C", str(host.checkout), "status", "--porcelain", "--untracked-files=all", "--ignored=matching"]
    status = host.run(argv)
    if status.returncode != 0 or any(_foreign(line) for line in status.stdout.splitlines()):
        found.append(Diagnostic(Code.CHECKOUT_MODIFIED, Field.CHECKOUT))
    return found


def _foreign(line: str) -> bool:
    """A line of `git status --porcelain --ignored` that is not the pinned commit's: any change, or
    an ignored file in the package, other than Python's byte-code cache (used only beside its source)."""
    if not line.startswith("!! "):
        return bool(line.strip())
    path = line.removeprefix("!! ").strip('"')
    return path.startswith(f"{PACKAGE}/") and "__pycache__" not in path.split("/")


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
    state = []
    runs = host.state / "runs"  # where `results.write_evidence` writes, once it exists
    for folder in (host.state, *([runs] if os.path.lexists(runs) else [])):
        state += _location(folder, Field.STATE, host) + _private(folder, Field.STATE, host, folder=True)
    if not state and host.free_bytes(host.state) < MIN_FREE_BYTES:
        state.append(Diagnostic(Code.STORAGE_LOW, Field.STATE))
    found += state + _checkout(host) + _prerequisites(host)
    found = sorted(set(found))
    return (None if any(d.severity == Severity.ERROR for d in found) else profile), found


# The command line.


@dataclasses.dataclass(frozen=True)
class Command:
    name: str
    provider: Provider | None = None
    path: Path | None = None
    ref: str | None = None


def parse_argv(argv: Sequence[str]) -> Command | Diagnostic:
    """The command and its one argument, or why the words are refused. The value of
    `--profile=PATH` or `--plan=PATH` is checked as a word of its own, like that of `--plan PATH`."""
    split = []
    for word in argv:
        option = next((o for o in ("--profile", "--plan") if word.startswith(o + "=")), None)
        split += [option, word.removeprefix(option + "=")] if option else [word]
    for word in split:
        if URL_WORD.search(word):
            return Diagnostic(Code.URL_ARGUMENT)
        if (word.startswith("-") and CREDENTIAL_WORD.search(word)) or "=" in word:
            return Diagnostic(Code.CREDENTIAL_ARGUMENT)
    words, options, rest = [], {}, list(split)
    while rest:
        word = rest.pop(0)
        if word in ("--profile", "--plan") and rest and word not in options:
            options[word] = rest.pop(0)
        else:
            words.append(word)
    name, providers = (words or [""])[0], {p.value for p in Provider}
    option = OPTIONS.get(name)
    if option is not None:
        value = options.pop(option, None)
        if options or not value or value.startswith("-"):
            return Diagnostic(Code.USAGE)
        if words in (["doctor"], ["plan"], ["approve"]):
            return Command(name, path=Path(value))
        if len(words) == 2 and name == "probe" and words[1] in providers:
            return Command(name, Provider(words[1]), Path(value))
        return Diagnostic(Code.USAGE)
    if options or len(words) != 2:
        return Diagnostic(Code.USAGE)
    if name == "run" and words[1] in providers:
        return Command(name, Provider(words[1]))
    if name in BY_REFERENCE and REF.fullmatch(words[1]):
        return Command(name, ref=words[1])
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


def ask_operator(prompt: str) -> str | None:
    """The operator's answer at a terminal; None where there is no terminal to ask at."""
    if not sys.stdin.isatty():
        return None
    try:
        return input(prompt).strip()
    except EOFError:
        return None


def _plan(path: Path, host: Host, now: datetime) -> tuple[plans.Plan | None, list[Diagnostic]]:
    """A private plan file, checked like a profile, then its own rules and its time and bounds."""
    try:
        found = _location(path, Field.PLAN, host) + _private(path, Field.PLAN, host, folder=False)
    except (OSError, ValueError):
        return None, [Diagnostic(Code.PATH_UNUSABLE, Field.PLAN)]
    if found:
        return None, sorted(set(found))
    plan, found = plans.load(path)
    found += controller.static_checks(plan, now) if plan else []
    return (None if found else plan), sorted(set(found))


def show(trial: Trial) -> None:
    unconfirmed = trial.known - {*trial.gone, *trial.absent}  # the last lookup still found it, or did not answer
    print(f"trial {trial.ref} {trial.provider or '-'} {trial.phase}")
    for line in (
        f"reason {trial.reason}" if trial.reason else "",
        "cancel-requested" if trial.cancel_requested and trial.outstanding else "",
        f"observed operation {trial.observed or '-'} listed {'-' if trial.listed is None else trial.listed}"
        if trial.phase == Phase.UNRESOLVED
        else "",
        f"unconfirmed {len(unconfirmed)}" if trial.phase in (Phase.CLEANUP_PENDING, Phase.UNRESOLVED) and unconfirmed else "",
        f"evidence runs/{trial.evidence}" if trial.evidence else "",
        f"summary {trial.summary}" if trial.summary else "",
    ):
        if line:
            print(line)


def _reconcile(ref: str, journal: Journal, importer: Callable[[str], ModuleType], clock: controller.Clock, ask: Callable[[str], str | None]) -> int:
    question = "After checking the provider's operation history and inventory, retype the reference to record its resolution: "
    if journal.damaged():
        print(Diagnostic(Code.JOURNAL_DAMAGED, Field.JOURNAL).render())
        if ask(question) != ref:
            print("reconcile: unresolved")
            return 1
        journal.recover_after_loss(ref, clock.now())
        show(journal.get(ref))
        return 0
    trial = controller.reconcile(ref, journal=journal, importer=importer, clock=clock)
    # The operator's word never outweighs the provider's: a create it shows pending, anything of
    # the attempt it still lists, or a resource it has not confirmed gone keeps the attempt outstanding.
    if trial.resolvable and ask(question) == ref:
        trial = journal.resolve(ref, clock.now())
    show(trial)
    return 1 if trial.outstanding else 0


def trial_command(
    command: Command,
    host: Host,
    importer: Callable[[str], ModuleType],
    clock: controller.Clock,
    ask: Callable[[str], str | None],
) -> int:
    """A trial command in `host.state`'s journal; a refusal is printed as its code."""
    try:
        return _trial_command(command, host, importer, clock, ask)
    except (JournalError, controller.Refused) as refusal:
        diagnostic = refusal.diagnostic if isinstance(refusal, controller.Refused) else Diagnostic(refusal.code, Field.JOURNAL)
        print(diagnostic.render())
        print(f"{command.name}: failed")
        return 1


def _trial_command(
    command: Command,
    host: Host,
    importer: Callable[[str], ModuleType],
    clock: controller.Clock,
    ask: Callable[[str], str | None],
) -> int:
    journal = Journal(host.state, host.uid)
    if command.path is not None:
        plan, found = _plan(command.path, host, clock.now())
        for diagnostic in found:
            print(diagnostic.render())
        if plan is None:
            print(f"{command.name}: failed")
            return 1
        print(f"digest {plan.digest}")
        print(f"estimate_usd {plans.estimate(plan)} ceiling_usd {plan.spend_ceiling_usd}")
        if command.name == "plan":
            print("plan: passed")
            return 0
        if ask("Retype the plan's digest to approve this exact plan: ") != plan.digest:
            print(Diagnostic(Code.NOT_OPERATOR, Field.PLAN).render())
            print("approve: failed")
            return 1
        trial = journal.approve(plan.provider, plan.attempt, json.dumps(plan.canonical(), sort_keys=True), plan.digest, clock.now())
        show(trial)
        return 0
    if command.provider is not None:
        report = controller.run(command.provider, journal=journal, state=host.state, importer=importer, clock=clock)
        for diagnostic in report.diagnostics:
            print(diagnostic.render())
        if report.trial is not None:
            show(report.trial)
        passed = report.summary is not None and report.summary.outcome == Outcome.PASSED and not report.diagnostics
        return 0 if passed and report.trial is not None and report.trial.phase == Phase.DELETED else 1
    assert command.ref is not None
    if command.name == "reconcile":
        return _reconcile(command.ref, journal, importer, clock, ask)
    trial = journal.request_cancel(command.ref, clock.now()) if command.name == "cancel" else journal.get(command.ref)
    show(trial)
    return 0


def main(
    argv: Sequence[str] | None = None,
    host: Host | None = None,
    importer: Callable[[str], ModuleType] = importlib.import_module,
    clock: controller.Clock | None = None,
    ask: Callable[[str], str | None] = ask_operator,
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
    host = host or Host.current()
    if parsed.name not in ("doctor", "probe"):
        return trial_command(parsed, host, importer, clock or controller.SystemClock(), ask)
    command, provider, path = parsed.name, parsed.provider, parsed.path
    assert path is not None
    try:
        profile, found = doctor(path, "probe" if provider else "doctor", host)
    except (OSError, ValueError):  # whatever the file system says may quote the path: it is not shown
        profile, found = None, [Diagnostic(Code.PATH_UNUSABLE)]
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
