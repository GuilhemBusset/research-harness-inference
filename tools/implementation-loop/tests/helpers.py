"""Shared test scaffolding: a throwaway repo with a bare remote, and a merge that really
happens in that remote, so the engine's git, ship and verify code runs for real."""

from __future__ import annotations

import importlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
# The tests judge the engine beside them. A verifier that records this run has already imported
# its own engine's `implement_loop` (its pytest plugin, `implement_loop.loop_pytest`): forget that
# package here, so the imports below load this tree's. The plugin keeps the module it was given.
_loaded = sys.modules.get("implement_loop")
if _loaded is not None and Path(_loaded.__path__[0]).resolve().parent != HERE.parent:
    for _name in [n for n in sys.modules if n == "implement_loop" or n.startswith("implement_loop.")]:
        del sys.modules[_name]

from implement_loop import config, sandbox  # the engine is on sys.path only from here

# Every test module imports this one first, so two defaults of the engine are set here for the
# whole suite. Tests drive fake agents and real check commands in temporary directories, where
# there is nothing to isolate and, in CI, no bubblewrap that may create namespaces: every launch
# goes through the engine's sandbox hook as in a run, and the hook passes the command through.
# The real sandbox is tested by name (test_sandbox.py, with `REAL_SANDBOX`). And their throwaway
# repositories hold no hygiene scanner, so the standing checks and the history checks are off
# unless a test turns them on (`STANDING_CHECKS` and `HISTORY_CHECKS` are the engine's own values).
sandbox.use(sandbox.PassThrough())
STANDING_CHECKS = config.STANDING_CHECKS
HISTORY_CHECKS = config.HISTORY_CHECKS
config.STANDING_CHECKS = ()
config.HISTORY_CHECKS = ()

# The safety invariants, as the engine takes them: from loop.toml alone. A test that needs a finding
# to name one takes it from here, so renaming one in loop.toml leaves the tests' meaning intact.
LOOP_TOML = HERE.parent / "loop.toml"
INVARIANTS = tuple(config.load_policy(LOOP_TOML)["invariants"])

REPO_ROOT = HERE.parents[2]
SHIP = REPO_ROOT / "scripts" / "ship.sh"
HOOKS = REPO_ROOT / ".githooks"
FIXTURE = HERE / "fixtures" / "epic10.json"

HAS_PYTEST = subprocess.run([sys.executable, "-c", "import pytest"], capture_output=True, check=False).returncode == 0


def present[T](value: T | None) -> T:
    """`value`, which the test needs to be there: a None fails the test here."""
    if value is None:
        raise AssertionError("expected a value, found None")
    return value


def git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {proc.stderr}")
    return proc.stdout.strip()


def identify(path: Path) -> None:
    git("config", "user.name", "Loop Test", cwd=path)
    git("config", "user.email", "loop-test@example.invalid", cwd=path)
    git("config", "commit.gpgsign", "false", cwd=path)


# git starts no maintenance in a repository of a `TempRepo`: its clones are made with this setting,
# and its remote starts none for a push it receives (`receive.autogc`). A fetch, a commit, a merge
# and a received push each end by starting `git maintenance run --auto`, which detaches: it is still
# at work in the repository while the next command runs. git 2.56 has it prune worktrees by default
# (git 2.53 did not), and `git worktree prune` takes the entry that `git worktree add` has just
# made, and not yet marked `locked`, for an abandoned one. It deletes it, and the `add` dies
# (`could not open '.git/worktrees/coord/locked' for writing`). The engine adds a worktree right
# after a fetch, so on a busy machine a step of an engine run crashed now and then, in any test,
# and left its issue waiting for a new engine version. The tests judge the engine, and nothing of
# git's runs behind them.
NO_MAINTENANCE = "maintenance.auto=false"


def load_fixture() -> dict:
    return json.loads(FIXTURE.read_text())


class TempRepo:
    """remote.git (bare) <- work (the engine's repo) ; merger (performs squash merges). git starts
    no background maintenance in any of them (`NO_MAINTENANCE`)."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="implement-loop-"))
        self.remote = self.tmp / "remote.git"
        git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.tmp)
        git("config", "receive.autogc", "false", cwd=self.remote)
        seed = self.tmp / "seed"
        git("clone", "-q", "-c", NO_MAINTENANCE, str(self.remote), str(seed), cwd=self.tmp)
        identify(seed)
        (seed / "README.md").write_text("test repo\n")
        git("add", "README.md", cwd=seed)
        git("commit", "-q", "-m", "seed", cwd=seed)
        git("push", "-q", "origin", "HEAD:main", cwd=seed)
        self.work = self.tmp / "work"
        git("clone", "-q", "-c", NO_MAINTENANCE, str(self.remote), str(self.work), cwd=self.tmp)
        identify(self.work)
        git("config", "core.hooksPath", str(HOOKS), cwd=self.work)
        self.merger = self.tmp / "merger"
        git("clone", "-q", "-c", NO_MAINTENANCE, str(self.remote), str(self.merger), cwd=self.tmp)
        identify(self.merger)
        self.loop_dir = self.tmp / "loop"

    def merge(self, branch: str, sha: str) -> str:
        git("fetch", "-q", "origin", cwd=self.merger)
        git("checkout", "-q", "main", cwd=self.merger)
        git("reset", "-q", "--hard", "origin/main", cwd=self.merger)
        git("merge", "-q", "--squash", sha, cwd=self.merger)
        git("commit", "-q", "-m", f"Squash {branch}", cwd=self.merger)
        git("push", "-q", "origin", "HEAD:main", cwd=self.merger)
        return git("rev-parse", "HEAD", cwd=self.merger)

    def main_file(self, path: str) -> str | None:
        try:
            return git("show", f"origin/main:{path}", cwd=self.merger)
        except RuntimeError:
            return None

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


def issue_body(branch: str, deliverables: list[str], acceptance: list[str]) -> str:
    lines = [f"Suggested branch: `{branch}`", "", "## Context", "Test issue.", "", "## Deliverables"]
    lines += [f"- [ ] {d}" for d in deliverables] + ["", "## Acceptance criteria"]
    lines += [f"- [ ] {a}" for a in acceptance]
    return "\n".join(lines) + "\n"


class Case(unittest.TestCase):
    pass


def loop_beside_these_tests() -> SimpleNamespace:
    """The modules of the `implement_loop` beside these tests, which is the one they judge. The
    verifier's pytest plugin belongs to the engine that runs the loop, and loading it imports that
    engine's `implement_loop`. It drops the package again only in the pytest that records, not in
    an xdist worker, so the tests of `scripts/check.sh engine-tests` would find there the running
    engine, not the change being built. There, the package beside these tests is loaded whole under
    another name, with the two defaults set above."""
    mine = HERE.parent / "implement_loop"
    name = beside = "implement_loop"
    if Path(present(config.__file__)).resolve().parent != mine:
        name = "implement_loop_beside_these_tests"
        spec = present(importlib.util.spec_from_file_location(name, mine / "__init__.py",
                                                              submodule_search_locations=[str(mine)]))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        present(spec.loader).exec_module(sys.modules[name])
    modules = SimpleNamespace(**{m: importlib.import_module(f"{name}.{m}") for m in (
        "agents", "config", "engine", "github", "graph", "model", "report", "sandbox", "state", "workspace")})
    if name != beside:
        modules.sandbox.use(modules.sandbox.PassThrough())
        modules.config.STANDING_CHECKS = modules.config.HISTORY_CHECKS = ()
    return modules


L = loop_beside_these_tests()
