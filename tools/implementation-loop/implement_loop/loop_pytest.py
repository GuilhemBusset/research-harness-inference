"""pytest plugin of the trusted verifier: every pytest process a check command starts records
what it selected and how each test ended. PYTEST_DONT_REWRITE: it holds no assertion, and a
process that runs pytest again keeps the module it imported.

The verifier loads it through PYTEST_ADDOPTS (`-p`), so it reaches pytest however the command
starts it (`pytest A && pytest B`, `bash run.sh`, `uv run pytest`, `make test`): this file, under
a module name drawn for each check, from a directory of the verifier's first on PYTHONPATH
(`verify.run_check`). A process may load it more than once, when the command or the project's
pytest configuration asks for `-p implement_loop.loop_pytest` too: each pytest session then
registers one recorder, whichever copy registers it first, and the verifier refuses the records
of a copy that is not the engine's file (`plugin`).
Each pytest session writes `<LOOP_REPORT_DIR>/run-<pid>-<time_ns>.json`:

    {"cwd", "rootdir", "exitstatus", "cases": [{"id", "outcome"}], "collected": [ids], "plugin"}

`outcome` is passed, failed, skipped, error (setup or teardown failed, or a file failed to
collect), xfailed or xpassed. Ids are relative to LOOP_REPO_ROOT, whatever pytest's rootdir
is: `services/api/tests/test_x.py::TestA::test_b[1]`. `collected` is what the
session selected, after `-k`/`-m` deselection. `plugin` is the resolved path of the file that
wrote the record: the verifier takes the records of the engine's own file alone. A pytest
invocation that runs no session records itself too: one that answered with information its own
arguments asked for (`--version`, `--help`, `--markers`) as a run that finished with no test
(`exitstatus` 0, no cases), and one that did not finish at exit (`exitstatus` null).

A pytest invocation started without both LOOP_REPORT_DIR and LOOP_REPO_ROOT records nothing;
this is read for each invocation, as the plugin is registered for it, so a test that clears or
sets them around a `pytest.main` of its own is followed. Nor does a pytest record that a
recording pytest started as another process while it ran (a test of a test runner, an xdist
worker): that run's tests are fixtures of the outer test, not the check's. A pytest the process
starts once its invocations have finished records. It runs inside whatever Python the
command uses, so it keeps to the standard library and to Python 3.8 syntax.
"""

from __future__ import annotations

import atexit
import json
import os
import shlex
import sys
import threading
import time

import pytest

OWNER = "LOOP_PYTEST_PID"   # the recording pytest process; its child processes inherit it

# The pytest invocations of this interpreter that record (one plugin manager each: a command
# line, a `pytest.main`), each with its directories, the directory it started in, and whether it
# is unfinished: from the moment the plugin is registered for it until its session records
# itself, or it records the information its own arguments asked for (`pytest_cmdline_main`),
# unless a test of a session recording now in the same thread runs it (that is the test's
# business, not an invocation of the check); per thread, the sessions recording now; whether the
# interpreter holds the claim on its process (OWNER), made by whichever of its invocations found
# it unset and given back once none is unfinished, whichever ends last; and the lock that
# registering an invocation and giving the claim back hold, so neither sees the other half done.
# Every copy of this file the interpreter loads shares them, on `sys`; nothing outside the
# interpreter (its environment, which a command can set and `exec` keeps) says an invocation
# recorded.
_KEY = "_implement_loop_pytest"
_FIRST = not hasattr(sys, _KEY)   # this copy makes them, and registers the exit record: once per interpreter
if _FIRST:
    setattr(sys, _KEY, ({}, threading.local(), {"held": False}, threading.Lock()))
INVOCATIONS, _THREAD, _CLAIM, _LOCK = getattr(sys, _KEY)


def _recording() -> dict | None:
    """What an invocation that starts now records into: the verifier's directories, or None when
    they are not both set or another process records this one (OWNER). One that finds OWNER unset
    claims this process for the interpreter (`_CLAIM`). Called with `_LOCK` held."""
    report_dir, repo_root = os.environ.get("LOOP_REPORT_DIR"), os.environ.get("LOOP_REPO_ROOT")
    if not (report_dir and repo_root) or os.environ.get(OWNER, str(os.getpid())) != str(os.getpid()):
        return None
    if OWNER not in os.environ:
        os.environ[OWNER] = str(os.getpid())
        _CLAIM["held"] = True
    return {"report_dir": report_dir, "repo_root": repo_root}


def _running() -> list:
    """The sessions recording now in this thread."""
    if not hasattr(_THREAD, "sessions"):
        _THREAD.sessions = []
    return _THREAD.sessions

# a later outcome of the same test only ever makes it worse
SEVERITY = {"passed": 0, "xfailed": 1, "skipped": 2, "xpassed": 3, "failed": 4, "error": 5}

THIS_FILE = os.path.realpath(__file__)


def _write(record: dict, report_dir: str) -> bool:
    try:
        os.makedirs(report_dir, exist_ok=True)
        name = f"run-{os.getpid()}-{time.time_ns()}.json"
        tmp = os.path.join(report_dir, f".{name}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({**record, "plugin": THIS_FILE}, f)
        os.replace(tmp, os.path.join(report_dir, name))
    except OSError as e:
        sys.stderr.write(f"implement-loop: cannot write the pytest result record: {e}\n")
        return False
    return True


def _at_exit() -> None:
    """An invocation ended before its session could record itself (a bad option, a broken
    plugin): leave a record of it anyway, so the verifier knows a pytest ran and did not finish.
    One per such invocation, however many copies of this file the interpreter loaded."""
    for invocation in list(INVOCATIONS.values()):
        if invocation["unfinished"]:
            invocation["unfinished"] = False
            _write({"cwd": invocation["cwd"], "rootdir": None, "exitstatus": None, "cases": [], "collected": []},
                   invocation["report_dir"])


def _forget_engine_package() -> None:
    """A command or the project's configuration that asks for the plugin by its own name
    (`-p implement_loop.loop_pytest`) can import the engine's `implement_loop` package. Drop it
    from the module cache, so tests of a worktree's own `implement_loop` import that copy, not
    this one."""
    here = os.path.dirname(THIS_FILE)
    for name in [n for n in sys.modules if n == "implement_loop" or n.startswith("implement_loop.")]:
        path = getattr(sys.modules[name], "__file__", None) or ""
        if path and os.path.dirname(os.path.realpath(path)) == here:
            del sys.modules[name]


class Recorder:
    """One per pytest session (a process can call `pytest.main` more than once)."""

    def __init__(self, config, invocation: dict) -> None:
        self.config = config
        self.invocation = invocation
        rootdir = getattr(config, "rootpath", None) or getattr(config, "rootdir", None) or os.getcwd()
        self.rootdir = os.path.realpath(str(rootdir))
        self.repo_root = os.path.realpath(invocation["repo_root"])
        self.ids: dict[str, str] = {}
        self.outcomes: dict[str, str] = {}
        self.collected: list[str] = []

    def repo_id(self, nodeid: str, path=None) -> str:
        """`nodeid` with its file part made relative to the repository root."""
        if nodeid in self.ids:
            return self.ids[nodeid]
        file_part, sep, rest = nodeid.partition("::")
        full = os.path.realpath(str(path) if path is not None else os.path.join(self.rootdir, file_part))
        rel = os.path.relpath(full, self.repo_root)
        if rel == os.pardir or rel.startswith(os.pardir + os.sep):
            rel = full   # outside the repository: keep it absolute rather than guess
        rel = rel.replace(os.sep, "/")
        if rel == ".":
            rel = ""
        return rel + sep + rest

    def note(self, nodeid: str, outcome: str) -> None:
        key = self.repo_id(nodeid)
        if key not in self.outcomes or SEVERITY[outcome] > SEVERITY[self.outcomes[key]]:
            self.outcomes[key] = outcome

    def pytest_collection_finish(self, session) -> None:
        self.collected = []
        for item in session.items:
            path = getattr(item, "path", None) or getattr(item, "fspath", None)
            self.ids[item.nodeid] = self.repo_id(item.nodeid, path)
            self.collected.append(self.ids[item.nodeid])

    def pytest_collectreport(self, report) -> None:
        if report.failed:
            self.note(report.nodeid, "error")
        elif report.skipped:
            self.note(report.nodeid, "skipped")

    def pytest_runtest_logreport(self, report) -> None:
        xfail = hasattr(report, "wasxfail")
        if report.when == "call":
            if report.passed:
                self.note(report.nodeid, "xpassed" if xfail else "passed")
            elif report.failed:
                self.note(report.nodeid, "failed")
            elif report.skipped:
                self.note(report.nodeid, "xfailed" if xfail else "skipped")
        elif report.failed:   # setup or teardown
            self.note(report.nodeid, "error")
        elif report.skipped:  # skipped in setup: skip marks, skipif, xfail(run=False)
            self.note(report.nodeid, "xfailed" if xfail else "skipped")

    def pytest_sessionstart(self, session) -> None:
        running = _running()
        running.append(self)
        self.config.add_cleanup(lambda: running.remove(self) if self in running else None)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session, exitstatus) -> None:
        status = getattr(session, "exitstatus", exitstatus)
        record = {"cwd": os.getcwd(), "rootdir": self.rootdir, "exitstatus": int(status),
                  "cases": [{"id": k, "outcome": v} for k, v in self.outcomes.items()],
                  "collected": self.collected}
        if _write(record, self.invocation["report_dir"]):
            self.invocation["unfinished"] = False
        else:
            session.exitstatus = 3   # no record means no evidence: fail rather than pass unaccounted


def pytest_addoption(parser, pluginmanager) -> None:
    """Called as the plugin is registered for an invocation, before pytest reads its options:
    whether the invocation records is decided here, from the environment as it is now."""
    with _LOCK:
        if pluginmanager not in INVOCATIONS:
            recording = _recording()
            if recording is not None:
                INVOCATIONS[pluginmanager] = {**recording, "cwd": os.getcwd(), "unfinished": not _running()}


def _asks_for_information(config) -> bool:
    """Whether an invocation's own arguments (its command line, the list given `pytest.main`, not
    the project's configuration or PYTEST_ADDOPTS) ask pytest for information instead of tests:
    its version, its help or the markers. They are read token by token, not parsed again: pytest's
    parser would check them alone against an option a plugin requires and PYTEST_ADDOPTS gives,
    and run the project's own option actions. Up to `--` (what follows is files), a request is
    `--version`, `--help` or `--markers` as a whole token (pytest takes no abbreviation), or `V` or
    `h` in a group of short options (`-V`, `-qV`) before the first that takes a value: that one
    takes the rest of the group (`-rV`, `-k-V`: `V` and `-V` are values). Which short options take
    a value is read from the options pytest parsed with, and one it does not know ends the group.
    An option's value as the next token is no request either: pytest's parser never gives an
    option a token that starts with one of its options (`-k --version` is a usage error). Before
    it parses, pytest's parser replaces every token that starts with `@` by the arguments of the
    file it names (`fromfile_prefix_chars`), which can make what follows a file (`--`) or a value:
    such a token before the request is not read here, and that answer stays unfinished. So does a
    request that pytest took for a file (it is in `file_or_dir`): the project's configuration and
    PYTEST_ADDOPTS come before the invocation's own arguments, and a `--` there makes them files.
    When they ask for help before that `--`, pytest stops at the help and never reads what
    follows, so `file_or_dir` stays empty: no answer is counted when the configuration's `addopts`
    (`pytest.ini`, `-o addopts=...`) or PYTEST_ADDOPTS holds `--` or a token that starts with `@`,
    wherever it stands, nor when either cannot be read as pytest reads it."""
    args = getattr(getattr(config, "invocation_params", None), "args", None)
    if args is None:
        return False
    try:
        configured = config.getini("addopts")
        if not isinstance(configured, (list, tuple)):
            return False
        before = [str(word) for word in configured] + shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
    except Exception:  # noqa: BLE001 - whatever keeps them from being read, the answer is not counted
        return False
    if any(word == "--" or word.startswith("@") for word in before):
        return False
    optparser = getattr(getattr(config, "_parser", None), "optparser", None)
    actions = getattr(optparser, "_option_string_actions", None) or {}
    files = [str(path) for path in getattr(getattr(config, "option", None), "file_or_dir", None) or ()]
    for arg in (str(arg) for arg in args):
        if arg == "--" or arg.startswith("@"):
            return False
        if arg in ("--version", "--help", "--markers"):
            return arg not in files
        if arg.startswith("-") and not arg.startswith("--"):
            for char in arg[1:]:
                if char in "Vh":
                    return arg not in files
                if getattr(actions.get("-" + char), "nargs", None) != 0:
                    break   # takes the rest of the group as its value, or pytest knows no such option
    return False


@pytest.hookimpl(hookwrapper=True)
def pytest_cmdline_main(config):
    """An invocation that answers with information its own arguments asked for (`pytest
    --version` before the tests) runs no session: when it returns 0, it records a pytest that
    finished and ran no test, rather than one that did not finish. One that raised or returned
    another status still leaves, at exit, the record of a pytest that did not finish.

    When an invocation ends and none of the interpreter's is unfinished, the interpreter gives
    back its claim on this process (OWNER), whichever invocation made it, so the last of
    overlapping invocations to end gives it back: a pytest the process starts afterwards is one
    of the command's own runs, recorded, not a fixture of a test. A pytest that a test starts as
    another process while the session runs records nothing."""
    outcome = yield
    invocation = INVOCATIONS.get(config.pluginmanager)
    if invocation is None:
        return
    if (invocation["unfinished"] and outcome.excinfo is None and outcome.get_result() == 0
            and _asks_for_information(config)
            and _write({"cwd": invocation["cwd"], "rootdir": None, "exitstatus": 0, "cases": [], "collected": []},
                       invocation["report_dir"])):
        invocation["unfinished"] = False
    with _LOCK:
        if _CLAIM["held"] and not any(other["unfinished"] for other in list(INVOCATIONS.values())):
            os.environ.pop(OWNER, None)
            _CLAIM["held"] = False


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config) -> None:
    if early_config.pluginmanager in INVOCATIONS:
        _forget_engine_package()


def pytest_configure(config) -> None:
    invocation = INVOCATIONS.get(config.pluginmanager)
    if invocation is not None and not config.pluginmanager.has_plugin("implement-loop-recorder"):
        config.pluginmanager.register(Recorder(config, invocation), "implement-loop-recorder")


if _FIRST:
    atexit.register(_at_exit)
