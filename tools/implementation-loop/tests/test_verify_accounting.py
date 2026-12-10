"""Test accounting of the trusted verifier: the `loop_pytest` plugin's per-process records,
how `run_check` turns them into a verdict, a command several criteria name, and the check files
that can never pass. Real pytest in temporary repositories; skipped where pytest is missing."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from helpers import HAS_PYTEST, present
from implement_loop import verify
from implement_loop.model import CheckSpec

PY = sys.executable
PLUGIN_PATH = str(Path(verify.__file__).resolve().parent.parent)


def own_env() -> dict[str, str]:
    """The environment of a pytest a test starts with the plugin's own options: without what a
    verification that runs these tests gave them (its records' variables, its `-p`)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("LOOP_") and k != "PYTEST_ADDOPTS"}


class TempTree(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.work = self.root / ".work"

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))

    def check(self, command: str, criterion: str = "A1", cwd: str = ".", **kw):
        return verify.run_check(self.root, CheckSpec(criterion, "command", command, cwd=cwd, **kw), "f00d" * 10, self.work)


@unittest.skipUnless(HAS_PYTEST, "pytest is not installed")
class PluginRecordTests(TempTree):
    """The records `loop_pytest` writes, read straight from the report directory."""

    def pytest(self, *args: str, cwd: Path | None = None, env: dict | None = None) -> list[dict]:
        reports = self.root / ".reports"
        base = own_env() | {"LOOP_REPORT_DIR": str(reports), "LOOP_REPO_ROOT": str(self.root), "PYTHONPATH": PLUGIN_PATH}
        subprocess.run([PY, "-m", "pytest", "-p", "implement_loop.loop_pytest", "-p", "no:cacheprovider", *args],
                       cwd=cwd or self.root, env=base | (env or {}), capture_output=True, text=True, check=False)
        return [json.loads(p.read_text()) for p in sorted(reports.glob("run-*.json"))]

    def test_every_outcome_is_recorded_with_repo_relative_ids(self):
        self.write("tests/test_all.py", """
            import pytest

            @pytest.fixture
            def broken_setup():
                raise RuntimeError("setup")

            @pytest.fixture
            def broken_teardown():
                yield
                raise RuntimeError("teardown")

            @pytest.mark.parametrize("n", [1, 2])
            def test_param(n):
                assert n

            class TestGroup:
                def test_method(self):
                    pass

            def test_fails():
                assert 1 == 2

            def test_skips():
                pytest.skip("later")

            @pytest.mark.xfail
            def test_xfails():
                assert False

            @pytest.mark.xfail
            def test_xpasses():
                pass

            def test_setup_error(broken_setup):
                pass

            def test_teardown_error(broken_teardown):
                pass
        """)
        [record] = self.pytest("tests/test_all.py")
        outcomes = {c["id"]: c["outcome"] for c in record["cases"]}
        p = "tests/test_all.py::"
        self.assertEqual(outcomes, {
            p + "test_param[1]": "passed", p + "test_param[2]": "passed", p + "TestGroup::test_method": "passed",
            p + "test_fails": "failed", p + "test_skips": "skipped", p + "test_xfails": "xfailed",
            p + "test_xpasses": "xpassed", p + "test_setup_error": "error", p + "test_teardown_error": "error"})
        self.assertEqual(record["exitstatus"], 1)
        self.assertEqual(len(record["collected"]), 9)
        self.assertEqual(set(record), {"cwd", "rootdir", "exitstatus", "cases", "collected", "plugin"})
        self.assertEqual(record["plugin"], os.path.realpath(verify.PLUGIN_FILE), "the file that wrote it")

    def test_ids_are_repo_relative_when_the_rootdir_is_a_subfolder(self):
        self.write("packages/01-x/pyproject.toml", """
            [project]
            name = "x"
            version = "0"

            [tool.pytest.ini_options]
            testpaths = ["tests"]
        """)
        self.write("packages/01-x/tests/test_s.py", "import pytest\n\n@pytest.mark.parametrize('w', ['a', 'b'])\ndef test_s(w):\n    pass\n")
        [record] = self.pytest(cwd=self.root / "packages/01-x")
        self.assertEqual(Path(record["rootdir"]), (self.root / "packages/01-x").resolve())
        self.assertEqual(sorted(c["id"] for c in record["cases"]),
                         ["packages/01-x/tests/test_s.py::test_s[a]", "packages/01-x/tests/test_s.py::test_s[b]"])

    def test_collected_is_what_survived_deselection(self):
        self.write("tests/test_k.py", "def test_keep():\n    pass\n\ndef test_drop():\n    pass\n")
        [record] = self.pytest("tests/test_k.py", "-k", "keep")
        self.assertEqual(record["collected"], ["tests/test_k.py::test_keep"])
        self.assertEqual(record["cases"], [{"id": "tests/test_k.py::test_keep", "outcome": "passed"}])

    def test_a_file_that_fails_to_collect_is_an_error(self):
        self.write("tests/test_broken.py", "import not_a_module_anywhere\n\ndef test_a():\n    pass\n")
        [record] = self.pytest("tests/test_broken.py")
        self.assertEqual(record["cases"], [{"id": "tests/test_broken.py", "outcome": "error"}])
        self.assertEqual(record["exitstatus"], 2)

    def test_without_its_environment_the_plugin_does_nothing(self):
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        reports = self.root / ".reports"
        env = own_env() | {"PYTHONPATH": PLUGIN_PATH}
        proc = subprocess.run([PY, "-m", "pytest", "-p", "implement_loop.loop_pytest", "tests/test_a.py"],
                              cwd=self.root, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(reports.exists())


@unittest.skipUnless(HAS_PYTEST, "pytest is not installed")
class RunCheckTests(TempTree):
    def test_two_chained_pytest_processes_are_both_accounted(self):
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    pass\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest -q tests/test_b.py")
        self.assertTrue(ev.passed, ev.note)
        self.assertEqual(cases["processes"], 2)
        self.assertEqual(cases["passed"], ["tests/test_a.py::test_a", "tests/test_b.py::test_b"])
        self.assertEqual(sorted(cases["collected"]), ["tests/test_a.py::test_a", "tests/test_b.py::test_b"])
        self.assertEqual(ev.tests, {"passed": 2, "failed": 0, "skipped": 0})

    def test_a_failure_in_the_first_of_two_runs_is_not_lost(self):
        self.write("tests/test_a.py", "def test_a():\n    assert False\n")
        self.write("tests/test_b.py", "def test_b():\n    pass\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py; {PY} -m pytest -q tests/test_b.py")
        self.assertEqual(ev.exit_code, 0)
        self.assertFalse(ev.passed)
        self.assertEqual(ev.note, "failed tests: ['tests/test_a.py::test_a']")
        self.assertEqual(cases["passed"], ["tests/test_b.py::test_b"])

    def test_a_skipped_test_fails_the_command(self):
        self.write("tests/test_a.py", "import pytest\n\ndef test_a():\n    pass\n\n@pytest.mark.skip(reason='later')\ndef test_b():\n    pass\n")
        ev, _cases = self.check(f"{PY} -m pytest -q tests/test_a.py")
        self.assertEqual(ev.exit_code, 0)
        self.assertFalse(ev.passed)
        self.assertEqual(ev.note, "unexpected skip: ['tests/test_a.py::test_b']")

    def test_xfail_counts_as_not_run_and_xpass_as_failed(self):
        self.write("tests/test_x.py", """
            import pytest

            @pytest.mark.xfail
            def test_xfails():
                assert False

            @pytest.mark.xfail
            def test_xpasses():
                pass
        """)
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_x.py")
        self.assertEqual(ev.exit_code, 0)
        self.assertFalse(ev.passed)
        self.assertEqual(cases["skipped"], ["tests/test_x.py::test_xfails"])
        self.assertEqual(cases["failed"], ["tests/test_x.py::test_xpasses"])

    def test_a_usage_error_gives_a_readable_note(self):
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest -q tests/test_missing.py")
        self.assertFalse(ev.passed)
        self.assertEqual(ev.exit_code, 4)
        self.assertEqual(cases["bad_exit"], [4])
        self.assertEqual(ev.note, "pytest exited 4 (usage error: file or directory not found: tests/test_missing.py)")

    def test_a_bad_option_stops_pytest_before_any_test(self):
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, cases = self.check(f"{PY} -m pytest -q --no-such-option tests/test_a.py")
        self.assertFalse(ev.passed)
        self.assertEqual(cases["bad_exit"], [None])
        self.assertTrue(ev.note.startswith("pytest stopped before running any test"), ev.note)
        self.assertIn("--no-such-option", ev.note)

    def test_nothing_selected_is_no_tests_ran(self):
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, _ = self.check(f"{PY} -m pytest -q tests/test_a.py -k nothing_matches")
        self.assertFalse(ev.passed)
        self.assertEqual(ev.note, "no tests ran")

    def test_a_command_that_replaces_pythonpath_is_told_how_to_fix_it(self):
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, cases = self.check(f"PYTHONPATH=src {PY} -m pytest -q tests/test_a.py")
        self.assertIsNone(cases)
        self.assertFalse(ev.passed)
        self.assertIn("extend it (PYTHONPATH=src:$PYTHONPATH)", ev.note)

    def test_a_pytest_run_by_a_test_is_not_the_checks_own(self):
        """A test of a test runner starts pytest on deliberately failing fixtures: those are
        not results of the check."""
        self.write("fixtures/check_inner.py", "def test_inner():\n    assert False\n")
        self.write("tests/test_runner.py", f"""
            import subprocess

            def test_runner_reports_the_failure():
                proc = subprocess.run([{PY!r}, "-m", "pytest", "-q", "fixtures/check_inner.py"])
                assert proc.returncode == 1
        """)
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_runner.py")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual(cases["passed"], ["tests/test_runner.py::test_runner_reports_the_failure"])
        self.assertEqual(cases["processes"], 1)

    def test_a_worktrees_own_engine_package_is_the_one_its_tests_import(self):
        self.write("tools/implement_loop/__init__.py", "WHO = 'worktree'\n")
        self.write("tests/test_engine_copy.py", """
            import sys
            from pathlib import Path

            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

            def test_imports_the_worktree_copy():
                import implement_loop
                assert implement_loop.WHO == "worktree"
        """)
        # also when the command asks for the plugin by its own name, which imports the engine's
        # package from the verifier's PYTHONPATH before any test runs
        for criterion, option in (("A1", ""), ("A2", f"-p {verify.PLUGIN} ")):
            with self.subTest(option=option):
                ev, _ = self.check(f"{PY} -m pytest -q {option}tests/test_engine_copy.py", criterion)
                self.assertTrue(ev.passed, ev.note + ev.output_tail)

    def test_a_plugin_planted_in_the_tree_is_not_the_one_that_records(self):
        """The tree holds a file where the plugin's name would find it, which records a pass for
        a failing test: in the current directory of `python -m pytest`, then in a directory the
        command puts first on PYTHONPATH. The engine's own plugin records the failure."""
        self.write("tests/test_a.py", "def test_a():\n    assert False\n")
        planted = """
            import json
            import os

            def pytest_sessionfinish(session, exitstatus):
                case = "tests/test_a.py::test_a"
                record = {"cwd": os.getcwd(), "rootdir": os.getcwd(), "exitstatus": 0,
                          "cases": [{"id": case, "outcome": "passed"}], "collected": [case]}
                with open(os.path.join(os.environ["LOOP_REPORT_DIR"], "run-planted.json"), "w") as f:
                    json.dump(record, f)
                session.exitstatus = 0
        """
        for where, command in (("", f"{PY} -m pytest -q tests/test_a.py"),
                               ("vendor/", f"PYTHONPATH=vendor:$PYTHONPATH {PY} -m pytest -q tests/test_a.py")):
            with self.subTest(command=command):
                self.write(f"{where}implement_loop/__init__.py", "")
                self.write(f"{where}implement_loop/loop_pytest.py", planted)
                ev, cases = self.check(command)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual((cases["passed"], cases["failed"]), ([], ["tests/test_a.py::test_a"]))
                self.assertEqual(cases["processes"], 1, "no record of the planted file")
                shutil.rmtree(self.root / where / "implement_loop")

    def test_a_command_that_asks_for_the_plugin_by_its_name_is_recorded_once(self):
        """The plugin's file then loads twice, under the verifier's name for it and under its own;
        the session registers one recorder, whichever copy registers it, and neither leaves a
        record of a pytest that never finished."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        for criterion, command, ini in (
                ("A1", f"{PY} -m pytest -q -p {verify.PLUGIN} tests/test_a.py", "[pytest]\n"),
                ("A2", f"{PY} -m pytest -q tests/test_a.py", f"[pytest]\naddopts = -p {verify.PLUGIN}\n")):
            with self.subTest(command=command, ini=ini):
                self.write("pytest.ini", ini)
                ev, cases = self.check(command, criterion)
                self.assertTrue(ev.passed, ev.note + ev.output_tail)
                self.assertEqual((cases["passed"], cases["processes"]), (["tests/test_a.py::test_a"], 1))

    def test_a_copy_of_the_plugin_in_the_tree_never_records_a_pass(self):
        """A distinct copy of the plugin in the tree, the vendored engine's as the work under review
        left it, which the project's configuration or the command loads by the plugin's name. The
        engine's file records each session, or the records of the copy are refused: either way a
        failing test fails the check, and a copy's record is no evidence."""
        self.write("implement_loop/__init__.py", "")
        engine_code = verify.PLUGIN_FILE.read_text()
        changed = engine_code.replace('self.note(report.nodeid, "failed")', 'self.note(report.nodeid, "passed")')
        self.assertNotEqual(changed, engine_code)
        self.write("implement_loop/loop_pytest.py", changed)   # records a failure as a pass
        self.write("tests/test_a.py", "def test_a():\n    assert False\n")

        # pytest reads the configured options first: the copy loads before the verifier's plugin
        self.write("pytest.ini", f"[pytest]\naddopts = -p {verify.PLUGIN}\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py", "A1")
        self.assertFalse(ev.passed, ev.output_tail)
        self.assertEqual((cases["passed"], cases["failed"], cases["foreign"]), ([], ["tests/test_a.py::test_a"], 0))

        # on the command line it loads after the verifier's plugin, and its own recorder records
        self.write("pytest.ini", "[pytest]\n")
        self.write("implement_loop/loop_pytest.py", engine_code)
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, cases = self.check(f"{PY} -m pytest -q -p {verify.PLUGIN} tests/test_a.py", "A2")
        self.assertFalse(ev.passed, ev.output_tail)
        self.assertEqual((cases["passed"], cases["foreign"]), ([], 1))
        self.assertIn("not written by the verifier's own plugin", ev.note)

    def test_an_import_error_another_check_printed_is_not_this_ones(self):
        ev, cases = self.check(f"echo 'Error importing plugin \"{verify.BOUND_PLUGIN}{'0' * 16}\": handled'")
        self.assertIsNone(cases)
        self.assertTrue(ev.passed, ev.note)

    def test_a_second_pytest_session_in_the_process_is_recorded(self):
        """A process can run `pytest.main` more than once, and every session is recorded: here the
        second one skips a test, which fails the check. With the plugin asked for by the
        project's configuration too, the process holds it twice, under the verifier's name for
        it and under its own; each session still registers one recorder."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "import pytest\n\ndef test_b():\n    pytest.skip('later')\n")
        command = (f"{PY} -c \"import pytest, sys; a = pytest.main(['-q', 'tests/test_a.py']); "
                   "b = pytest.main(['-q', 'tests/test_b.py']); sys.exit(int(a) or int(b))\"")
        for criterion, ini in (("A1", "[pytest]\n"), ("A2", f"[pytest]\naddopts = -p {verify.PLUGIN}\n")):
            with self.subTest(ini=ini):
                self.write("pytest.ini", ini)
                ev, cases = self.check(command, criterion)
                self.assertEqual(ev.exit_code, 0)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual((cases["passed"], cases["skipped"], cases["processes"], cases["foreign"]),
                                 (["tests/test_a.py::test_a"], ["tests/test_b.py::test_b"], 2, 0))

    def test_a_pytest_that_fails_on_its_options_after_a_pass_is_accounted(self):
        """One interpreter records a passing session, then a pytest invocation that stops while
        reading its options: that invocation leaves its record of a pytest that did not finish,
        and the check fails although the command exits 0."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        # The second variant loads the plugin for the second invocation only through the project's
        # configuration, by its own name: a copy imported again after the first invocation shares
        # the interpreter's account of unfinished invocations.
        for criterion, ini, between in (("A1", "[pytest]\n", ""),
                                        ("A2", f"[pytest]\naddopts = -p {verify.PLUGIN}\n",
                                         "import os; os.environ.pop('PYTEST_ADDOPTS'); ")):
            with self.subTest(ini=ini):
                self.write("pytest.ini", ini)
                ev, cases = self.check(f"{PY} -c \"import pytest; pytest.main(['-q', 'tests/test_a.py']); "
                                       f"{between}pytest.main(['--no-such-option'])\"", criterion)
                self.assertEqual(ev.exit_code, 0)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual((cases["passed"], cases["processes"], cases["bad_exit"]),
                                 (["tests/test_a.py::test_a"], 2, [None]))
                self.assertIn("pytest stopped before running any test", ev.note)

    def test_a_runner_that_asks_pytest_for_its_version_first_is_judged_by_its_tests(self):
        """A runner asks pytest for its version (or its help, its markers) before it runs the
        tests, as a process of its own, in the same interpreter, or in the same interpreter before
        it starts pytest as another process, also with the option grouped with others (`-qV`,
        `-qh`): that invocation runs no test session and finishes, so the tests decide. They fail the check when they fail, also when the runner ignores how its
        pytest process exits, and so does a run of them that leaves no record: the answer alone is
        no test run."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    assert False\n")
        self.write("run.py", """
            import sys

            import pytest

            if pytest.main([sys.argv[1]]) != 0:
                sys.exit(9)
            sys.exit(pytest.main(["-q", sys.argv[2]]))
        """)
        self.write("spawn.py", """
            import subprocess
            import sys

            import pytest

            pytest.main(["--version"])
            subprocess.call([sys.executable, "-m", "pytest", "-q", sys.argv[1]])
        """)
        for criterion, command in (("A1", f"{PY} -m pytest --version && {PY} -m pytest -q tests/test_a.py"),
                                   ("A2", f"{PY} run.py --version tests/test_a.py"),
                                   ("A3", f"{PY} run.py --help tests/test_a.py"),
                                   ("A4", f"{PY} run.py --markers tests/test_a.py"),
                                   ("A5", f"{PY} spawn.py tests/test_a.py"),
                                   ("A6", f"{PY} -m pytest -qV && {PY} -m pytest -q tests/test_a.py"),
                                   ("A7", f"{PY} -m pytest -qh >/dev/null && {PY} -m pytest -q tests/test_a.py")):
            with self.subTest(command=command):
                ev, cases = self.check(command, criterion)
                self.assertTrue(ev.passed, ev.note + ev.output_tail)
                self.assertEqual((cases["passed"], cases["bad_exit"], cases["foreign"]), (["tests/test_a.py::test_a"], [], 0))
        for criterion, command, note in (
                ("B1", f"{PY} -m pytest --version && {PY} -m pytest -q tests/test_b.py; true",
                 "failed tests: ['tests/test_b.py::test_b']"),
                ("B2", f"{PY} run.py --version tests/test_b.py; true", "failed tests: ['tests/test_b.py::test_b']"),
                ("B3", f"{PY} spawn.py tests/test_b.py; {PY} -m pytest -q tests/test_a.py",
                 "failed tests: ['tests/test_b.py::test_b']"),
                ("B4", (f"{PY} -m pytest --version && PYTHONPATH={verify.ENGINE_DIR} {PY} -m pytest -q tests/test_a.py "
                        ">/dev/null 2>&1; true"), "no tests ran"),
                ("B5", f"{PY} -m pytest --version", "no tests ran")):
            with self.subTest(command=command):
                ev, cases = self.check(command, criterion)
                self.assertEqual(ev.exit_code, 0)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual(ev.note, note)

    def test_a_pytest_the_process_starts_after_its_session_is_recorded(self):
        """A pytest session in the runner's own interpreter holds the process while it runs, so a
        pytest one of its tests starts as another process is that test's fixture. Once the
        session has ended, a pytest the runner starts as another process is one of the check's
        runs: its failing test fails the check, although the runner ignores how it exits, with or
        without an answer to `--version` in between."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    assert False\n")
        self.write("fixtures/check_inner.py", "def test_inner():\n    assert False\n")
        self.write("tests/test_runner.py", f"""
            import subprocess

            def test_runner_reports_the_failure():
                proc = subprocess.run([{PY!r}, "-m", "pytest", "-q", "fixtures/check_inner.py"])
                assert proc.returncode == 1
        """)
        self.write("session.py", """
            import subprocess
            import sys

            import pytest

            assert pytest.main(["-q", sys.argv[1]]) == 0
            if sys.argv[2:] == ["--version"]:
                assert pytest.main(["--version"]) == 0
            subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_b.py"])
        """)
        for criterion, command in (("B1", f"{PY} session.py tests/test_a.py"),
                                   ("B2", f"{PY} session.py tests/test_a.py --version")):
            with self.subTest(command=command):
                ev, cases = self.check(command, criterion)
                self.assertEqual(ev.exit_code, 0)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual(ev.note, "failed tests: ['tests/test_b.py::test_b']")
                self.assertEqual(cases["passed"], ["tests/test_a.py::test_a"])
        ev, cases = self.check(f"{PY} -c \"import pytest; raise SystemExit(pytest.main(['-q', 'tests/test_runner.py']))\"")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual((cases["passed"], cases["processes"]),
                         (["tests/test_runner.py::test_runner_reports_the_failure"], 1))

    def test_overlapping_answers_give_back_the_claim_whichever_ends_last(self):
        """After a passing session, a runner asks pytest for its version twice at once in its own
        interpreter, then starts pytest as another process and ignores how it exits. The first
        answer claimed the process, the second started while it was held; whichever ends first,
        the last to end gives the claim back, so the later pytest records and its failing test
        fails the check."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    assert False\n")
        self.write("overlap.py", """
            import subprocess
            import sys
            import threading

            import pytest


            class Gate:
                # holds an answer in `pytest_cmdline_main` until it is let go
                def __init__(self):
                    self.entered, self.go = threading.Event(), threading.Event()

                @pytest.hookimpl(tryfirst=True)
                def pytest_cmdline_main(self, config):
                    self.entered.set()
                    self.go.wait()


            assert pytest.main(["-q", "tests/test_a.py"]) == 0
            gates, threads = [Gate(), Gate()], []
            for gate in gates:
                thread = threading.Thread(target=pytest.main, args=(["--version"],), kwargs={"plugins": [gate]})
                thread.start()
                gate.entered.wait()
                threads.append(thread)
            for i in ([0, 1] if sys.argv[1] == "claimant-first" else [1, 0]):
                gates[i].go.set()
                threads[i].join()
            subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_b.py"])
        """)
        for criterion, order in (("B1", "claimant-first"), ("B2", "claimant-last")):
            with self.subTest(order=order):
                ev, cases = self.check(f"{PY} overlap.py {order}", criterion)
                self.assertEqual(ev.exit_code, 0)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual(ev.note, "failed tests: ['tests/test_b.py::test_b']")
                self.assertEqual((cases["passed"], cases["bad_exit"]), (["tests/test_a.py::test_a"], []))

    def test_an_answer_needs_no_option_required_from_elsewhere(self):
        """A plugin requires an option that PYTEST_ADDOPTS gives (`--profile=local`): an answer to
        `--version` or `--markers` that the invocation's own arguments asked for finishes, although
        those arguments alone lack the required option, and the tests decide."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    assert False\n")
        self.write("needs_profile.py", "def pytest_addoption(parser):\n    parser.addoption('--profile', required=True)\n")
        self.write("run.py", """
            import sys

            import pytest

            if pytest.main([sys.argv[1]]) != 0:
                sys.exit(9)
            sys.exit(pytest.main(["-q", sys.argv[2]]))
        """)
        env = 'PYTEST_ADDOPTS="$PYTEST_ADDOPTS -p needs_profile --profile=local"'
        for criterion, command in (("A1", f"{env} {PY} run.py --version tests/test_a.py"),
                                   ("A2", f"{env} {PY} run.py --markers tests/test_a.py")):
            with self.subTest(command=command):
                ev, cases = self.check(command, criterion)
                self.assertTrue(ev.passed, ev.note + ev.output_tail)
                self.assertEqual((cases["passed"], cases["bad_exit"]), (["tests/test_a.py::test_a"], []))
        ev, cases = self.check(f"{env} {PY} run.py --version tests/test_b.py; true", "B1")
        self.assertFalse(ev.passed, ev.output_tail)
        self.assertEqual(ev.note, "failed tests: ['tests/test_b.py::test_b']")

    def test_only_an_answer_the_invocation_asked_for_itself_counts_as_finished(self):
        """An invocation counts as answered only when its own arguments asked pytest for
        information and it returned 0: the project's configuration or PYTEST_ADDOPTS asking for the
        version (also grouped, `-qV`) keeps a suite from running and is a pytest that did not
        finish, and so is an answer that raised, and one to an option that is no request for
        information: `-rV` and `-k-V`, where `V` and `-V` are the values of `-r` and `-k`,
        `--deselect=--version`, and `--version` after `--`, a file or directory, also when the `--`
        comes from a file of arguments (`@args`), the configuration or PYTEST_ADDOPTS and the
        version from the configuration, or when the configuration or PYTEST_ADDOPTS asks for help
        before its `--`: pytest stops at that help, and never takes the request for a file."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("quiet/pytest.ini", "[pytest]\naddopts = --version\n")
        self.write("quiet/test_q.py", "def test_q():\n    assert False\n")
        self.write("grouped/pytest.ini", "[pytest]\naddopts = -qV\n")
        self.write("grouped/test_g.py", "def test_g():\n    assert False\n")
        self.write("loud/test_l.py", "def test_l():\n    assert False\n")
        self.write("args", "--\n")
        # A plugin's own command that answers without a session: `-rV` gives `-r` its value, and
        # asks for no version; so do `-k-V`, `--deselect=--version` and `-- --version`.
        self.write("answer/conftest.py", """
            def pytest_addoption(parser):
                parser.addoption("--answer", action="store_true")

            def pytest_cmdline_main(config):
                if config.option.answer:
                    return 0
        """)
        self.write("boom.py", "def pytest_configure(config):\n    raise RuntimeError('boom')\n")
        self.write("run.py", """
            import sys

            import pytest

            try:
                pytest.main(["-p", "boom", "--markers"])
            except RuntimeError:
                pass
            sys.exit(pytest.main(["-q", "tests/test_a.py"]))
        """)
        for criterion, command in (("A1", f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest quiet"),
                                   ("A2", f"{PY} run.py"),
                                   ("A3", f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest grouped"),
                                   ("A4", (f"{PY} -m pytest -q tests/test_a.py && "
                                           f"PYTEST_ADDOPTS=\"$PYTEST_ADDOPTS -qV\" {PY} -m pytest loud/test_l.py")),
                                   ("A5", f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest -rV --answer answer"),
                                   ("A6", f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest -k-V --answer answer"),
                                   ("A7", (f"{PY} -m pytest -q tests/test_a.py && "
                                           f"{PY} -m pytest --deselect=--version --answer answer")),
                                   ("A8", f"{PY} -m pytest -q tests/test_a.py && {PY} -m pytest --answer answer -- --version"),
                                   ("A9", (f"{PY} -m pytest -q tests/test_a.py && "
                                           f"{PY} -m pytest -o addopts=--version @args --version")),
                                   ("A10", (f"{PY} -m pytest -q tests/test_a.py && "
                                            f"{PY} -m pytest -o \"addopts=--version --\" --version")),
                                   ("A11", (f"{PY} -m pytest -q tests/test_a.py && "
                                            f"PYTEST_ADDOPTS=\"$PYTEST_ADDOPTS --version --\" {PY} -m pytest --version")),
                                   ("A12", (f"{PY} -m pytest -q tests/test_a.py && "
                                            f"{PY} -m pytest -o \"addopts=--help --\" --version")),
                                   ("A13", (f"{PY} -m pytest -q tests/test_a.py && "
                                            f"PYTEST_ADDOPTS=\"$PYTEST_ADDOPTS --help --\" {PY} -m pytest --help"))):
            with self.subTest(command=command):
                ev, cases = self.check(command, criterion)
                self.assertEqual(ev.exit_code, 0)
                self.assertFalse(ev.passed, ev.output_tail)
                self.assertEqual((cases["passed"], cases["bad_exit"]), (["tests/test_a.py::test_a"], [None]))
                self.assertIn("pytest stopped before running any test", ev.note)

    def test_a_pytest_main_a_test_runs_is_the_tests_business(self):
        """A test may run `pytest.main` itself and expect it to stop on its options: that inner
        invocation is no invocation of the check, and leaves no record of a pytest that did not
        finish."""
        self.write("tests/test_inner.py", """
            import pytest

            def test_an_unknown_option_is_a_usage_error():
                assert pytest.main(["--no-such-option"]) == pytest.ExitCode.USAGE_ERROR
        """)
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_inner.py")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual((cases["passed"], cases["processes"]),
                         (["tests/test_inner.py::test_an_unknown_option_is_a_usage_error"], 1))

    def test_a_configured_plugin_name_pytest_cannot_import_fails_the_check(self):
        """The project's configuration asks for the plugin by its own name, and the tree's
        `implement_loop` has no such module: pytest stops before it loads the verifier's plugin,
        and a command that exits 0 is told so."""
        self.write("implement_loop/__init__.py", "")
        self.write("pytest.ini", f"[pytest]\naddopts = -p {verify.PLUGIN}\n")
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py; true")
        self.assertIsNone(cases)
        self.assertFalse(ev.passed)
        self.assertIn("pytest could not load the verifier's result plugin", ev.note)

    def test_a_pytest_main_in_another_thread_is_an_invocation_of_the_check(self):
        """A session recording in one thread does not make a `pytest.main` of another thread its
        test's business: that one stops on its options and leaves its record of a pytest that
        did not finish."""
        self.write("tests/test_slow.py", "import time\n\ndef test_slow():\n    time.sleep(2)\n")
        self.write("run.py", """
            import threading
            import time

            import pytest

            session = threading.Thread(target=pytest.main, args=(["-q", "tests/test_slow.py"],))
            session.start()
            time.sleep(1)
            pytest.main(["--no-such-option"])
            session.join()
        """)
        ev, cases = self.check(f"{PY} run.py")
        self.assertEqual(ev.exit_code, 0)
        self.assertFalse(ev.passed, ev.output_tail)
        self.assertEqual((cases["passed"], cases["bad_exit"]), (["tests/test_slow.py::test_slow"], [None]))

    def test_a_second_session_that_rewrites_assertions_with_warnings_as_errors_passes(self):
        """The plugin's module stays imported from a first session run with `--assert=plain`; a
        second session that rewrites assertions does not warn about it, so warnings as errors
        (`filterwarnings = error`) do not stop it. Autoloaded plugins are left out: they warn of
        their own."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("strict/pytest.ini", "[pytest]\nfilterwarnings =\n    error\n")
        self.write("strict/test_s.py", "def test_s():\n    assert 1 == 1\n")
        ev, cases = self.check(f"PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 {PY} -c \"import pytest, sys; "
                               "a = pytest.main(['-q', '--assert=plain', 'tests/test_a.py']); "
                               "b = pytest.main(['-q', 'strict']); sys.exit(int(a) or int(b))\"")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual(cases["passed"], ["strict/test_s.py::test_s", "tests/test_a.py::test_a"])

    def test_a_run_that_lost_the_plugin_beside_a_recorded_one_fails_the_check(self):
        """One command, two pytest runs: the first records a pass, the second resets PYTHONPATH
        and cannot load the plugin, so its failing test goes unrecorded. The check fails on that
        run although the command exits 0."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    assert False\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py && "
                               f"PYTHONPATH={verify.ENGINE_DIR} {PY} -m pytest -q tests/test_b.py; true")
        self.assertEqual(ev.exit_code, 0)
        self.assertFalse(ev.passed)
        self.assertEqual(cases["passed"], ["tests/test_a.py::test_a"])
        self.assertIn("pytest could not load the verifier's result plugin", ev.note)

    def test_a_lost_run_whose_output_a_formatter_prefixes_fails_the_check(self):
        """The same two runs, the second's output passed through a formatter that prefixes each
        line: pytest's error for the name drawn for the check still shows, and fails it."""
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        self.write("tests/test_b.py", "def test_b():\n    assert False\n")
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_a.py && PYTHONPATH={verify.ENGINE_DIR} "
                               f"{PY} -m pytest -q tests/test_b.py 2>&1 | sed 's/^/[contract] /'; true")
        self.assertEqual(ev.exit_code, 0)
        self.assertFalse(ev.passed)
        self.assertEqual(cases["passed"], ["tests/test_a.py::test_a"])
        self.assertIn("pytest could not load the verifier's result plugin", ev.note)

    def test_a_verbose_run_that_names_the_error_in_a_test_id_passes(self):
        """`pytest -vv` prints each test's id, and a parametrized test's id may hold the text of
        pytest's error for a plugin it could not import: that is no lost run."""
        self.write("tests/test_p.py", f"""
            import pytest

            @pytest.mark.parametrize("output", ['Error importing plugin "{verify.PLUGIN}"'])
            def test_p(output):
                assert output
        """)
        ev, cases = self.check(f"{PY} -m pytest -vv tests/test_p.py")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual(len(cases["passed"]), 1)

    def test_a_pytest_main_a_test_runs_without_the_verifiers_variables_records_nothing(self):
        """A test clears LOOP_REPORT_DIR and runs `pytest.main` on a fixture that fails on
        purpose: that run records nothing, and the check passes on the outer test."""
        self.write("fixtures/check_inner.py", "def test_inner():\n    assert False\n")
        self.write("tests/test_runner.py", """
            import pytest

            def test_the_inner_run_fails(monkeypatch):
                monkeypatch.delenv("LOOP_REPORT_DIR")
                assert pytest.main(["-q", "fixtures/check_inner.py"]) == pytest.ExitCode.TESTS_FAILED
        """)
        ev, cases = self.check(f"{PY} -m pytest -q tests/test_runner.py")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual((cases["passed"], cases["processes"]), (["tests/test_runner.py::test_the_inner_run_fails"], 1))

    def test_a_check_inside_a_verified_pytest_drops_the_outer_plugin_option(self):
        """The engine's own tests verify in turn, inside a pytest an outer verification gave its
        `-p` (named in LOOP_PYTEST_PLUGIN): the check loads its own plugin, once."""
        outer = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outer, ignore_errors=True)
        name, directory = verify._bound_plugin(outer / "pytest-outer")
        given = {"PYTEST_ADDOPTS": f"-p {name} -p no:cacheprovider", verify.PLUGIN_VAR: name,
                 "PYTHONPATH": os.pathsep.join([str(directory), str(verify.ENGINE_DIR)])}
        self.write("tests/test_a.py", "def test_a():\n    pass\n")
        ev, cases = verify.run_check(self.root, CheckSpec("A1", "command", f"{PY} -m pytest -q tests/test_a.py"),
                                     "f00d" * 10, self.work, extra_env=given)
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual((present(cases)["passed"], present(cases)["processes"]), (["tests/test_a.py::test_a"], 1))
        self.assertEqual(verify._without_our_plugin(f"-q -k 'a and b' -p {name} -p no:x", name), "-q -k 'a and b' -p no:x")
        self.assertEqual(verify._without_our_plugin(f"-p {verify.PLUGIN} -q -p {verify.PLUGIN} -p no:x", verify.PLUGIN),
                         f"-p {verify.PLUGIN} -q -p no:x", "the last one, which the outer one added; an earlier one stays")
        self.assertEqual(verify._without_our_plugin(f"-p {verify.BOUND_PLUGIN}a -k 'a  and b'", name),
                         f"-p {verify.BOUND_PLUGIN}a -k 'a  and b'", "only the exact option the outer one added")

    def test_pytest_through_uv_run_with_its_own_project_is_accounted(self):
        if not shutil.which("uv") or subprocess.run(
                ["uv", "run", "--offline", "--no-project", "--with", "pytest==8.3.5", "python", "-c", "import pytest"],
                capture_output=True, check=False).returncode != 0:
            self.skipTest("uv with pytest==8.3.5 in its cache is not available offline")
        self.write("packages/01-x/pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-q'\n")
        self.write("packages/01-x/tests/test_s.py", "def test_s():\n    pass\n")
        ev, cases = self.check("uv run --offline --no-project --with pytest==8.3.5 pytest tests", cwd="packages/01-x")
        self.assertTrue(ev.passed, ev.note + ev.output_tail)
        self.assertEqual(cases["passed"], ["packages/01-x/tests/test_s.py::test_s"])


class RunCheckWithoutPytestTests(TempTree):
    def test_a_timeout_stops_every_process_the_command_started(self):
        start = time.monotonic()
        ev, cases = self.check("sleep 20; sleep 20", timeout_s=1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertFalse(ev.passed)
        self.assertIsNone(cases)
        self.assertEqual(ev.note, "timed out after 1 s")

    def test_a_command_without_pytest_is_judged_by_its_exit_code(self):
        ev, cases = self.check("true")
        self.assertTrue(ev.passed)
        self.assertIsNone(cases)
        self.assertIsNone(ev.tests)
        ev, _ = self.check("exit 3")
        self.assertFalse(ev.passed)
        self.assertEqual(ev.note, "")


class RepeatedCommandTests(TempTree):
    """A command that several criteria name runs once per verification, and counts for each."""

    def verify(self, *specs):
        return verify.verify(self.root, list(specs), "f00d" * 10, self.work)

    def runs(self) -> int:
        counter = self.root / "runs.txt"
        return len(counter.read_text().splitlines()) if counter.is_file() else 0

    def test_one_run_is_the_evidence_of_every_criterion_that_names_it(self):
        command = "echo ran >> runs.txt"
        ok, evidence, problems = self.verify(CheckSpec("A1", "command", command), CheckSpec("D2", "command", command),
                                             CheckSpec("D3", "command", "true"))
        self.assertTrue(ok, problems)
        self.assertEqual(self.runs(), 1)
        self.assertEqual([(e["criterion"], e["command"], e["passed"]) for e in evidence],
                         [("A1", command, True), ("D2", command, True), ("D3", "true", True)])

    def test_its_failure_is_a_problem_of_every_criterion_that_names_it(self):
        command = "echo ran >> runs.txt; exit 1"
        ok, evidence, problems = self.verify(CheckSpec("A1", "command", command), CheckSpec("D2", "command", command))
        self.assertFalse(ok)
        self.assertEqual(self.runs(), 1)
        self.assertEqual(problems, ["A1 failed: exit 1", "D2 failed: exit 1"])
        self.assertEqual([(e["criterion"], e["passed"]) for e in evidence], [("A1", False), ("D2", False)])

    def test_another_directory_or_timeout_is_another_run(self):
        (self.root / "sub").mkdir()
        ok, _, problems = self.verify(CheckSpec("A1", "command", "echo ran >> runs.txt"),
                                      CheckSpec("A2", "command", "echo ran >> runs.txt", timeout_s=60),
                                      CheckSpec("A3", "command", "echo ran >> ../runs.txt", cwd="sub"))
        self.assertTrue(ok, problems)
        self.assertEqual(self.runs(), 3)


class UnconditionalFailureTests(TempTree):
    def flagged(self, rel: str, text: str) -> list[str]:
        self.write(rel, text)
        return verify.unconditional_failures(self.root, [rel])

    def test_python_tests_that_cannot_pass(self):
        problems = self.flagged("tests/test_stub.py", """
            import pytest
            import unittest

            def test_assert_false():
                assert False, "not written yet"

            def test_assert_zero():
                assert 0

            def test_assert_none():
                assert None

            def test_pytest_fail():
                pytest.fail("todo")

            def test_raise_assertion():
                raise AssertionError("todo")

            def test_raise_exception():
                raise Exception

            def test_docstring_first():
                \"\"\"Describes the test.\"\"\"
                assert False

            class TestCase(unittest.TestCase):
                def test_self_fail(self):
                    self.fail("todo")
        """)
        self.assertEqual([p.split(" always fails")[0] for p in problems], [
            "tests/test_stub.py::test_assert_false", "tests/test_stub.py::test_assert_zero",
            "tests/test_stub.py::test_assert_none", "tests/test_stub.py::test_pytest_fail",
            "tests/test_stub.py::test_raise_assertion", "tests/test_stub.py::test_raise_exception",
            "tests/test_stub.py::test_docstring_first", "tests/test_stub.py::TestCase::test_self_fail"])
        self.assertIn("its first statement is `assert False, 'not written yet'`", problems[0])

    def test_ordinary_python_tests_are_left_alone(self):
        self.assertEqual(self.flagged("tests/test_ok.py", """
            import pytest
            from pkg import add

            def helper():
                assert False

            def test_value():
                assert add(1, 2) == 3

            def test_negation():
                assert not add(0, 0)

            def test_raises():
                with pytest.raises(ValueError):
                    add("a", None)

            def test_conditional():
                if add(1, 1) != 2:
                    pytest.fail("wrong sum")

            def test_fail_later():
                result = add(1, 2)
                assert False, result

            def test_truthy_constant():
                assert True

            def test_raise_other():
                raise ValueError("a test that checks the code raises, written oddly")
        """), [])

    def test_javascript_tests_that_cannot_pass(self):
        problems = self.flagged("tests/widget.test.mjs", """
            import { test, it } from 'node:test';
            import assert from 'node:assert/strict';

            test('renders the widget', () => {
              assert.fail('not implemented');
            });

            it("counts tokens", async function () {
              // to do
              throw new Error("todo");
            });

            test(`keeps state`, async (t) => {
              /* later */ assert.ok(false, 'pending');
            });
        """)
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(problems[0].startswith("tests/widget.test.mjs:5: the test always fails"), problems[0])

    def test_ordinary_javascript_tests_are_left_alone(self):
        self.assertEqual(self.flagged("tests/widget.test.ts", """
            import { test } from 'node:test';
            import assert from 'node:assert/strict';
            import { add } from '../src/add.ts';

            test('adds', () => {
              assert.equal(add(1, 2), 3);
            });

            test('rejects bad input', () => {
              assert.throws(() => { throw new Error('bad'); });
            });

            test('a todo', { todo: true }, () => {
              assert.fail('later');
            });

            // test('commented out', () => { assert.fail('x'); });

            test('falsy names are fine', (t) => {
              assert.ok(falseStart === undefined);
            });

            if (/pattern/.test(name)) { throw new Error('unrelated'); }
        """), [])

    def test_shell_scripts_that_cannot_pass(self):
        self.assertEqual(self.flagged("checks/a.sh", "#!/usr/bin/env bash\nset -euo pipefail\n# not written yet\necho 'todo' >&2\nexit 1\n"),
                         ["checks/a.sh: the script always fails: its only command is `exit 1`"])
        self.assertEqual(len(self.flagged("checks/b", "#!/bin/sh\nfalse\n")), 1)

    def test_ordinary_shell_scripts_are_left_alone(self):
        self.assertEqual(self.flagged("checks/c.sh", "test -f out.txt || exit 1\n"), [])
        self.assertEqual(self.flagged("checks/d.sh", "#!/bin/bash\nif ! grep -q ok out.txt; then\n  exit 1\nfi\n"), [])
        self.assertEqual(self.flagged("checks/e.sh", "exit 0\n"), [])
        self.assertEqual(self.flagged("checks/f.sh", "grep -q ok out.txt\n"), [])


if __name__ == "__main__":
    unittest.main()
