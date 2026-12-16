"""A Claude call cut off by a login refresh: the host's login is refreshed about every 8 hours, and a
call in flight then can end on "OAuth session expired". The live adapter, metered by the engine's
own `before`, `after` and `spent`, makes that attempt again at once, once per call, charged to no
call and no infrastructure attempt; everything else keeps its handling (ADR 0001, amendment 18)."""

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from helpers import SHIP
from implement_loop import environment, live
from implement_loop.agents import CeilingReached, FakeAgents
from implement_loop.config import Caps, Config
from implement_loop.engine import Engine
from implement_loop.graph import build_plan
from implement_loop.model import Phase
from implement_loop.state import RunStore
from implement_loop.workspace import Workspace
from test_engine import EPIC, EngineCase

MESSAGE = "Failed to authenticate: OAuth session expired and could not be refreshed"
BUILT = {"status": "done", "note": "built", "tests": [], "commands": [], "decisions": [], "requests": []}


def expired_result(cost: float) -> dict:
    """The JSON result the two recorded builds ended on, scrubbed."""
    return {"type": "result", "subtype": "success", "is_error": True, "terminal_reason": "api_error",
            "result": MESSAGE, "total_cost_usd": cost}


# Plays one attempt per invocation from EXPIRY_STEPS (comma-separated), logging each to EXPIRY_LOG.
FAKE = r'''#!{python}
import json, os, sys
sys.stdin.read()
log = os.environ["EXPIRY_LOG"]
n = len(open(log).read().split()) if os.path.exists(log) else 0
step = os.environ["EXPIRY_STEPS"].split(",")[n]
with open(log, "a") as f:
    f.write(step + "\n")
expired = {expired}
expired["total_cost_usd"] = float(os.environ.get("EXPIRY_COST", "6.15"))
answer = {{"type": "result", "is_error": False, "total_cost_usd": 0.01, "structured_output": {answer}}}
refused = {{"type": "result", "is_error": True, "total_cost_usd": 0, "api_error": "usage_limit_reached",
           "result": "You have hit your limit"}}
budget = {{"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 25}}
late = dict(expired, result="diagnostic " * 40 + expired["result"])   # the message after a long prefix
invalid = {{"type": "result", "is_error": False, "total_cost_usd": 0.01}}   # no structured answer
if step.endswith("+stderr") or step == "stderr":
    sys.stderr.write({message!r} + "\n")
if step == "crash":
    sys.stderr.write("Segmentation fault\n")
out = {{"expired0": expired, "expired1": expired, "answer+stderr": answer, "answer": answer,
       "refused+stderr": refused, "budget+stderr": budget, "late1": late, "invalid": invalid}}.get(step)
if out is not None:
    print(json.dumps(out))
sys.exit(0 if step in ("expired0", "answer", "answer+stderr", "invalid") else 1)
'''


class StubWorkspace:
    def __init__(self, root: Path):
        self.root = root

    def coord_path(self):
        return self.root


class SessionExpiryTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.add_work(2, "docs/a.txt", "alpha")
        self.epic(2)
        self.engine = Engine(build_plan(self.gh, EPIC, self.repo.work), RunStore.for_root(self.repo.work, EPIC),
                             self.gh, Workspace(self.repo.work, EPIC, SHIP, base_dir=self.repo.loop_dir),
                             FakeAgents(self.scripts), Config(repo="t/t", caps=Caps(ci_poll_s=0, queue_poll_s=0)),
                             repo_root=self.repo.work, log=lambda m: None, sleep=lambda s: None, policy=self.policy)
        self.engine._set_phase(2, Phase.BUILD)
        self.tmp = Path(tempfile.mkdtemp())
        self.claude = self.tmp / "claude"
        self.claude.write_text(FAKE.format(python=sys.executable, answer=repr(BUILT), message=MESSAGE,
                                           expired=repr(expired_result(0))))
        self.claude.chmod(self.claude.stat().st_mode | stat.S_IEXEC)
        self.log = self.tmp / "steps.txt"
        os.environ["EXPIRY_LOG"] = str(self.log)
        self.sleeps: list[tuple[float, int, int]] = []   # (seconds, infra charged, attempts made) at each backoff

    def tearDown(self):
        for key in ("EXPIRY_LOG", "EXPIRY_STEPS", "EXPIRY_COST"):
            os.environ.pop(key, None)
        super().tearDown()

    def live_agents(self, retries: int = 2) -> live.LiveAgents:
        roles = {"build": live.RoleSettings(timeout_s=60, max_budget_usd=25)}
        agents = live.LiveAgents("claude", self.tmp / "run", StubWorkspace(self.tmp), roles=roles,
                                 claude_bin=str(self.claude), codex_bin=str(self.claude), retries=retries,
                                 sleep=lambda s: self.sleeps.append((s, self.budget()["infra"], len(self.steps()))))
        agents.meter = self.engine
        return agents

    def play(self, *steps: str, cost: float | None = None):
        os.environ["EXPIRY_STEPS"] = ",".join(steps)
        if cost is not None:
            os.environ["EXPIRY_COST"] = str(cost)
        self.log.unlink(missing_ok=True)

    def build(self, agents: live.LiveAgents):
        return agents.call("claude", "build", self.tmp, "build #2", issue=2)

    def steps(self) -> list[str]:
        return self.log.read_text().split() if self.log.exists() else []

    def records(self) -> list[dict]:
        return [json.loads(line) for line in (self.tmp / "run" / "agents.jsonl").read_text().splitlines()]

    def budget(self) -> dict:
        b = self.engine.store.budget(2)
        return {"calls": b["calls"], "infra": b["infra"], "pending": b.get("pending", 0), "usd": b.get("usd", 0)}

    def expiry_then_answer(self, first: str, cost: float) -> None:
        self.play(first, "answer", cost=6.15)
        self.assertEqual(self.build(self.live_agents()), BUILT)
        self.assertEqual(self.steps(), [first, "answer"])
        self.assertEqual(self.sleeps, [], "no backoff")
        expired, answer = self.records()
        self.assertTrue(expired.get("session_expired"))
        self.assertNotIn("session_expired", answer)
        self.assertEqual((expired["attempt"], answer["attempt"]), (1, 1), "not one of the call's retries")
        b = self.budget()
        self.assertEqual((b["calls"], b["infra"], b["pending"]), (1, 0, 0), "only the answer is charged")
        self.assertAlmostEqual(b["usd"], cost + 0.01)

    def test_an_expired_result_with_exit_0_is_attempted_again_at_once(self):
        self.expiry_then_answer("expired0", 6.15)

    def test_an_expired_result_with_exit_1_is_attempted_again_at_once(self):
        self.expiry_then_answer("expired1", 6.15)

    def test_an_expiry_on_stderr_only_is_attempted_again_at_once(self):
        self.expiry_then_answer("stderr", 0)   # no JSON result: no reported cost

    def test_the_message_is_read_in_the_whole_result_text(self):
        self.play("late1", "answer")
        self.assertEqual(self.build(self.live_agents(retries=0)), BUILT)
        self.assertTrue(self.records()[0].get("session_expired"))

    def test_the_attempt_made_again_keeps_its_schema_feedback(self):
        self.play("invalid", "stderr", "answer")
        self.assertEqual(self.build(self.live_agents(retries=1)), BUILT)
        prompts = [f.read_text() for f in sorted((self.tmp / "run" / "calls").glob("*.prompt.md"))]
        self.assertIn("did not match the schema", prompts[1])
        self.assertEqual(prompts[1], prompts[2])

    def test_the_allowance_is_one_per_call(self):
        agents = self.live_agents(retries=0)
        for _ in range(2):   # each call has its own allowance, with no retries at all
            self.play("expired1", "answer")
            self.assertEqual(self.build(agents), BUILT)
        self.assertEqual(self.budget()["calls"], 2)
        self.assertEqual(self.budget()["infra"], 0)

        self.play("expired1", "expired1", "answer")
        self.assertEqual(self.build(self.live_agents(retries=2)), BUILT)
        # The second expiry is a crash, charged before the backoff that precedes the third attempt.
        self.assertEqual(self.sleeps, [(30, 1, 2)])
        last = self.records()[-3:]
        self.assertEqual([r.get("session_expired", False) for r in last], [True, False, False])
        self.assertEqual([r["outcome"] for r in last], ["session_expired", "crash", "answered"])

    def test_an_expiry_that_reaches_the_dollar_ceiling_is_not_attempted_again(self):
        self.play("expired1", "answer", cost=self.engine._usd_ceiling(2))
        with self.assertRaises(CeilingReached):
            self.build(self.live_agents())
        self.assertEqual(self.steps(), ["expired1"])
        self.assertEqual(self.budget()["calls"] + self.budget()["infra"] + self.budget()["pending"], 0)

    def test_answers_refusals_and_budget_stops_keep_their_handling_whatever_stderr_says(self):
        self.play("answer+stderr")
        self.assertEqual(self.build(self.live_agents(retries=0)), BUILT)
        for step, kind in (("refused+stderr", "outage"), ("budget+stderr", "crash")):
            with self.subTest(step):
                self.play(step, "answer")
                with self.assertRaises(live.AgentFailure) as caught:
                    self.build(self.live_agents(retries=0))
                self.assertEqual(caught.exception.kind, kind)
                self.assertEqual(self.steps(), [step])
        self.assertFalse(any(r.get("session_expired") for r in self.records()))
        self.assertEqual([r["outcome"] for r in self.records()], ["answered", "outage", "crash"])

    def test_an_unrelated_crash_adds_exactly_one_to_the_infrastructure_budget(self):
        self.play("crash")
        with self.assertRaises(live.AgentFailure):
            self.build(self.live_agents(retries=0))
        self.assertEqual((self.steps(), self.budget()["infra"], self.budget()["pending"]), (["crash"], 1, 0))

    def test_the_reachability_probe_stays_one_attempt(self):
        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, json.dumps(expired_result(0.01)), "")

        self.assertIs(environment.vendor_reachable("claude", runner), False)
        self.assertEqual(len(calls), 1)
