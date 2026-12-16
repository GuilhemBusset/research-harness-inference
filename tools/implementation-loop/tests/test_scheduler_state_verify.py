import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import HAS_PYTEST, TempRepo, git
from implement_loop import scheduler, verify
from implement_loop.model import CheckSpec, IssueState, Phase
from implement_loop.state import LockHeld, RepoClaims, RunLock, RunStore


class SchedulerTests(unittest.TestCase):
    def test_overlap_is_prefix_aware(self):
        self.assertTrue(scheduler.overlaps("packages/01/", "packages/01/labs/a.html"))
        self.assertTrue(scheduler.overlaps("a/b.txt", "a/b.txt"))
        self.assertFalse(scheduler.overlaps("packages/01", "packages/010/x"))
        self.assertFalse(scheduler.overlaps("a/b.txt", "a/b.txt.bak"))

    def test_shared_files_serialize_but_nested_readmes_do_not(self):
        self.assertTrue(scheduler.is_shared("README.md"))
        self.assertTrue(scheduler.is_shared(".github/workflows/ci.yml"))
        self.assertFalse(scheduler.is_shared("packages/01-fundamentals/README.md"))
        self.assertTrue(scheduler.conflicts(["AGENTS.md", "x/a"], [["README.md", "y/b"]]))
        self.assertFalse(scheduler.conflicts(["x/a"], [["y/b"]]))


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = RunStore(self.tmp / "run")

    def test_state_round_trips_and_events_are_sequenced(self):
        st = IssueState(number=7, phase=Phase.WAITING, calls=2, infra=1, grants=[{"path": "a", "protected": True}],
                        wait={"kind": "outage", "resume": "examine", "vendor": "codex"},
                        obligations=[{"item": "D2", "kind": "deferred", "detail": "#9", "issue": 9}])
        self.store.put(st)
        self.store.event("one", issue=7)
        self.store.event("two")
        again = RunStore(self.tmp / "run")
        self.assertEqual(again.issue(7).phase, Phase.WAITING)
        self.assertEqual(again.issue(7).grants, [{"path": "a", "protected": True}])
        self.assertEqual((again.issue(7).calls, again.issue(7).infra), (2, 1), "budgets persist across runs")
        self.assertEqual(again.issue(7).to_dict(), st.to_dict())
        self.assertEqual([e["seq"] for e in again.events()], [1, 2])
        again.event("three")
        self.assertEqual(again.events()[-1]["seq"], 3)

    def test_lock_blocks_a_live_holder_and_takes_over_a_dead_one(self):
        lock_path = self.tmp / "run" / "lock"
        with RunLock(lock_path), self.assertRaises(LockHeld):
            RunLock(lock_path).__enter__()
        lock_path.write_text(json.dumps({"pid": 2 ** 22 + 12345, "host": socket.gethostname()}))
        with RunLock(lock_path):
            self.assertEqual(json.loads(lock_path.read_text())["pid"], os.getpid())
        self.assertFalse(lock_path.exists())

    def test_repo_claims_are_exclusive_per_resource(self):
        repo = TempRepo()
        try:
            claims = RepoClaims(repo.work)
            self.assertTrue(claims.acquire("merge-queue", "run-1"))
            self.assertTrue(claims.acquire("merge-queue", "run-1"))
            self.assertFalse(claims.acquire("merge-queue", "run-2"))
            claims.release("merge-queue", "run-1")
            self.assertTrue(claims.acquire("merge-queue", "run-2"))
        finally:
            repo.cleanup()

    def test_a_run_state_saved_with_a_context_still_loads_and_a_new_one_has_none(self):
        """Engines up to 1.2.25 saved notes gathered at the run's start as its context."""
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "saved"
            saved.mkdir()
            (saved / "state.json").write_text(json.dumps({
                "version": 1, "context": "the notes of the run's start", "meta": {"root": 7},
                "issues": {"7": {"number": 7, "phase": "build", "branch": "loop/issue-7"}}}))
            store = RunStore(saved)
            self.assertEqual((store.issue(7).phase, store.issue(7).branch), (Phase.BUILD, "loop/issue-7"))
            self.assertEqual(store.state["meta"], {"root": 7})
            self.assertNotIn("context", RunStore(Path(tmp) / "new").state)

    def test_state_an_engine_with_the_deployment_wait_saved_still_reads(self):
        # As engine 1.2.26 saves every issue: with the deployment record and the counts of the revert.
        st = IssueState.from_dict({"number": 26, "phase": "delivered", "round": 2, "pr": 40, "head_sha": "abc",
                                   "obligations": [{"item": "D2", "kind": "capability"}], "deploy": {"sha": "def"},
                                   "fix_forwards": 1, "reverts": 0, "restarts": 1})
        self.assertEqual((st.phase, st.round, st.pr, st.head_sha, st.obligations),
                         (Phase.DELIVERED, 2, 40, "abc", [{"item": "D2", "kind": "capability"}]))
        for gone in ("deploy", "fix_forwards", "reverts", "restarts"):
            self.assertNotIn(gone, st.to_dict())
        # Waiting for a deployment verdict, or to resume that wait: merged, and on to the evidence step.
        saved: list[dict] = [{"number": 27, "phase": "deploying", "deploy": {"sha": "def"}}]
        saved += [{"number": 28, "phase": "waiting", "deploy": {"sha": "def"},
                   "wait": {"kind": kind, "resume": "deploying", "detail": "no verdict", "since": 1.0}}
                  for kind in ("deploy", "owner_approval", "github")]
        for d in saved:
            st = IssueState.from_dict(d)
            self.assertEqual((st.phase, st.wait), (Phase.MERGED, None), d)
            self.assertEqual(IssueState.from_dict(st.to_dict()).phase, Phase.MERGED)


class LegacyStateTests(unittest.TestCase):
    """State an earlier engine saved still reads: a field this engine no longer has is dropped,
    and a count it left null reads as 0."""

    def test_state_that_recorded_a_ci_rerun_still_loads(self):
        """Engines that re-ran a failed required check kept the heads re-run; the field is gone."""
        st = IssueState.from_dict({"number": 6, "phase": "land", "head_sha": "abc", "ci_rerun_heads": ["abc"]})
        self.assertEqual((st.phase, st.head_sha), (Phase.LAND, "abc"))
        self.assertNotIn("ci_rerun_heads", st.to_dict())

    def test_state_with_the_locks_zones_and_requests_of_an_earlier_engine_still_reads(self):
        st = IssueState.from_dict({"number": 25, "phase": "verify", "tests": ["tests/test_a.py"],
                                   "locked": {"tests/test_a.py": "digest"}, "manifest": {"*": ["tests/test_a.py::t"]},
                                   "dispositions": {"tests/test_a.py::u": "owner-run"}, "reverted": ["tests/test_a.py"],
                                   "last_ran": {"*": ["tests/test_a.py::t"]},
                                   "plan": {"items": [], "zones": ["docs/"], "notes": ""},
                                   "grants": [{"path": "docs/", "source": "plan", "protected": False}],
                                   "requests": [{"id": "R25-1", "kind": "test_change", "status": "pending"}]})
        self.assertEqual((st.phase, st.wait, st.plan, st.grants[0]["path"], st.requests[0]["kind"]),
                         (Phase.VERIFY, None, {"items": [], "zones": ["docs/"], "notes": ""}, "docs/", "test_change"))
        for gone in ("tests", "locked", "manifest", "dispositions", "reverted", "last_ran"):
            self.assertNotIn(gone, st.to_dict())

    def test_state_as_engine_1_2_27_saves_it_drops_its_probes_and_counts_examinations_from_0(self):
        saved = {"number": 29, "phase": "build", "branch": "loop/issue-29", "plan": {"items": [], "notes": ""},
                 "commands": [], "probes": ["checks/probe_29.sh"], "examinations": None, "fail": None}
        st = IssueState.from_dict(saved)
        self.assertEqual((st.phase, st.branch, st.examinations), (Phase.BUILD, "loop/issue-29", 0))
        self.assertNotIn("probes", st.to_dict())
        self.assertEqual(IssueState.from_dict(st.to_dict()).to_dict(), st.to_dict())


class StopTests(unittest.TestCase):
    def test_only_a_stop_older_than_the_invocation_is_cleared(self):
        import time
        store = RunStore(Path(tempfile.mkdtemp()) / "run")
        (store.dir / "STOP").write_text("stop\n")
        self.assertFalse(store.clear_stop(older_than=time.time() - 60), "a stop asked after the run started stays")
        self.assertTrue(store.stop_requested())
        self.assertTrue(store.clear_stop(older_than=time.time() + 60))
        self.assertFalse(store.stop_requested())


class UncommittedTests(unittest.TestCase):
    def test_a_modified_file_listed_first_keeps_its_whole_path(self):
        # the porcelain line " M setup/package.json" was stripped and cut to "etup/package.json"
        from implement_loop.workspace import Workspace
        repo = TempRepo()
        try:
            wt = repo.work
            git("switch", "-q", "-c", "feat/x", cwd=wt)
            (wt / "setup").mkdir()
            (wt / "setup" / "package.json").write_text("{}\n")
            git("add", "-A", cwd=wt)
            git("commit", "-q", "-m", "seed", cwd=wt)
            (wt / "setup" / "package.json").write_text('{"x": 1}\n')
            (wt / "new file.txt").write_text("x\n")
            ws = Workspace(wt, 1, Path("ship.sh"), base_dir=repo.loop_dir)
            self.assertEqual(sorted(ws.uncommitted(wt)), ["new file.txt", "setup/package.json"])
        finally:
            repo.cleanup()

    def test_changed_files_keep_non_ascii_paths_whole(self):
        # git quotes such paths in plain output, so a zone naming one never matched it
        from implement_loop.workspace import Workspace
        repo = TempRepo()
        try:
            wt = repo.work
            base = git("rev-parse", "HEAD", cwd=wt)
            git("switch", "-q", "-c", "feat/x", cwd=wt)
            (wt / "assets").mkdir()
            (wt / "assets" / "théorie λ.txt").write_text("x\n")
            git("add", "-A", cwd=wt)
            git("commit", "-q", "-m", "add", cwd=wt)
            (wt / "notes é.txt").write_text("y\n")
            ws = Workspace(wt, 1, Path("ship.sh"), base_dir=repo.loop_dir)
            self.assertEqual(ws.changed_files(wt, base), ["assets/théorie λ.txt", "notes é.txt"])
        finally:
            repo.cleanup()


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "checks").mkdir()
        (self.root / "checks" / "c.sh").write_text("test \"$(cat out.txt)\" = ok\n")
        (self.root / "out.txt").write_text("ok\n")
        self.work = self.root / ".work"

    def spec(self, cmd="bash checks/c.sh", **kw):
        return CheckSpec(criterion="A1", kind="command", command=cmd, **kw)

    def test_command_evidence_records_exit_and_head(self):
        ev, _ = verify.run_check(self.root, self.spec(), "abc123", self.work)
        self.assertTrue(ev.passed)
        self.assertEqual((ev.exit_code, ev.head_sha), (0, "abc123"))
        (self.root / "out.txt").write_text("no\n")
        ev, _ = verify.run_check(self.root, self.spec(), "abc123", self.work)
        self.assertFalse(ev.passed)

    def test_missing_cwd_fails_cleanly(self):
        ev, _ = verify.run_check(self.root, self.spec(cwd="nope"), "abc", self.work)
        self.assertFalse(ev.passed)
        self.assertIn("does not exist", ev.output_tail)


@unittest.skipUnless(HAS_PYTEST, "pytest is not installed")
class PytestVerifyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "tests").mkdir()
        self.test_file = self.root / "tests" / "test_x.py"

    def test_pytest_wrapped_in_a_script_is_still_accounted(self):
        (self.root / "run.sh").write_text(f"{sys.executable} -m pytest -q tests/test_x.py\n")
        self.test_file.write_text("import pytest\n\ndef test_a():\n    pytest.skip('later')\n")
        ok, _, problems = verify.verify(self.root, [CheckSpec("A1", "command", "bash run.sh")], "sha", self.root / ".w")
        self.assertFalse(ok)
        self.assertTrue(any("unexpected skip" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
