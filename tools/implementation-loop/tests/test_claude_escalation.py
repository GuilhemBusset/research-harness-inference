"""Escalated builds (ADR 0001, amendment 15): a build runs on the role's `claude_model`, and on its
`claude_escalated_model` when the issue's deliverables name a protected path, when its branch
already changes one since its merge base with `main`, or once it has been examined `Caps.examiner_bound` times since
its latest plan; on its `claude_fallback_model` while the escalated model refuses calls. Driven
through the live adapter's `build` against a fake `claude` that records the model each call asks
for. No tokens spent."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import INVARIANTS, git, identify
from implement_loop import live
from implement_loop.agents import IssueRequest
from implement_loop.config import Caps
from implement_loop.issue_parser import parse
from implement_loop.model import Issue
from test_refused_build import BUILT, FAKE, StubWorkspace

OPUS, FABLE = "claude-opus-5-5", "claude-fable-5-2"


def issue(*deliverables: str) -> Issue:
    lines = "\n".join(f"- [ ] Write `{path}`" for path in deliverables)
    body = f"## Context\nA change.\n\n## Deliverables\n{lines}\n\n## Acceptance\n- [ ] It holds\n"
    return Issue(number=7, title="A change", state="open", body=body, labels=[], db_id=7)


class ClaudeEscalationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        claude = self.tmp / "claude"
        claude.write_text(FAKE.format(python=sys.executable, answer=repr(BUILT)))
        claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
        self.log = self.tmp / "models.txt"
        os.environ["REFUSED_BUILD_LOG"] = str(self.log)
        os.environ["REFUSED_BUILD_MODELS"] = ""
        self.agents = live.LiveAgents("claude", self.tmp / "run", StubWorkspace(self.tmp), roles=live.load_roles(),
                                      claude_bin=str(claude), codex_bin=str(claude), sleep=lambda s: None)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.repo)
        identify(self.repo)
        self.commit({"docs/notes.md": "notes\n", "tools/hygiene/hygiene.toml": "rules = []\n"})
        git("checkout", "-q", "-b", "work", cwd=self.repo)   # the issue's branch; `main` is its base ref

    def tearDown(self):
        for key in ("REFUSED_BUILD_LOG", "REFUSED_BUILD_MODELS"):
            os.environ.pop(key, None)

    def commit(self, files: dict[str, str]) -> str:
        for rel, text in files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            git("add", rel, cwd=self.repo)
        git("commit", "-q", "-m", "change", cwd=self.repo)
        return git("rev-parse", "HEAD", cwd=self.repo)

    def build(self, *deliverables: str, examinations: int = 0, base_ref: str | None = "main"):
        it = issue(*(deliverables or ("docs/notes.md",)))
        facts = {"invariants": list(INVARIANTS), "examinations": examinations,
                 "examiner_bound": Caps().examiner_bound, "base_ref": base_ref}
        req = IssueRequest(issue=it, spec=parse(it), context="", facts=facts)
        return self.agents.build("claude", req, {"items": []}, self.repo, [])

    def models(self):
        return self.log.read_text().split()

    def records(self):
        return [json.loads(line) for line in (self.tmp / "run" / "agents.jsonl").read_text().splitlines()]

    def test_an_ordinary_build_runs_on_opus(self):
        self.commit({"docs/notes.md": "more notes\n"})
        self.assertEqual(self.build("docs/notes.md").status, "done")
        self.assertEqual(self.models(), [OPUS])

    def test_a_build_whose_deliverables_name_a_protected_path_runs_on_fable(self):
        self.build("docs/notes.md", "tools/implementation-loop/implement_loop/engine.py")
        self.build(".github/workflows/ci.yml")
        self.build("tools/implementation-loop/loop.toml")   # the safety surface too
        self.assertEqual(self.models(), [FABLE] * 3)

    def test_a_protected_directory_named_without_its_slash_runs_on_fable(self):
        named = ("tests/policy", "tools/hygiene", "src/rhi/pipeline/", "setup/bootstrap", ".github", ".githooks",
                 ".claude", ".agents", ".codex", "scripts/./check.sh")
        for directory in named:
            self.build("docs/notes.md", directory)
        self.assertEqual(self.models(), [FABLE] * len(named))

    def test_a_directory_above_a_protected_one_is_not_a_protected_path(self):
        self.build("tools/", "scripts/")
        self.assertEqual(self.models(), [OPUS])

    def test_a_build_on_a_branch_that_already_changes_a_protected_path_runs_on_fable(self):
        self.commit({"tools/hygiene/hygiene.toml": "rules = ['x']\n"})   # a granted protected change
        self.build("docs/notes.md")
        self.assertEqual(self.models(), [FABLE])

    def test_a_protected_change_main_brought_in_is_not_the_branchs(self):
        self.commit({"docs/notes.md": "the branch's notes\n"})
        git("checkout", "-q", "main", cwd=self.repo)
        self.commit({"tools/hygiene/hygiene.toml": "rules = ['from another issue']\n"})
        git("checkout", "-q", "work", cwd=self.repo)
        git("merge", "-q", "--no-edit", "main", cwd=self.repo)   # the round's update from main
        git("checkout", "-q", "main", cwd=self.repo)
        self.commit({"tools/hygiene/hygiene.toml": "rules = ['and a later one']\n"})   # main moves on
        git("checkout", "-q", "work", cwd=self.repo)
        self.build("docs/notes.md")
        self.assertEqual(self.models(), [OPUS], "read from the merge base, not from main's tip")

    def test_without_a_base_ref_only_the_deliverables_and_the_count_decide(self):
        self.commit({"tools/hygiene/hygiene.toml": "rules = ['x']\n"})
        self.build("docs/notes.md", base_ref=None)
        self.assertEqual(self.models(), [OPUS])

    def test_a_branch_without_a_merge_base_runs_on_fable(self):
        self.build("docs/notes.md", base_ref="no-such-ref")
        self.assertEqual(self.models(), [FABLE])

    def test_a_build_runs_on_fable_once_the_examiner_bound_is_reached(self):
        bound = Caps().examiner_bound
        self.assertEqual(bound, 3)
        for examined in range(bound + 2):
            self.build("docs/notes.md", examinations=examined)
        self.assertEqual(self.models(), [OPUS] * bound + [FABLE] * 2)

    def test_an_escalated_build_is_recorded_as_one(self):
        self.build("docs/notes.md")
        self.build("docs/notes.md", examinations=Caps().examiner_bound)
        records = self.records()
        self.assertNotIn("escalated", records[0])
        self.assertTrue(records[1]["escalated"])

    def test_an_escalated_build_refused_by_fable_is_answered_on_opus_at_once(self):
        os.environ["REFUSED_BUILD_MODELS"] = FABLE
        self.assertEqual(self.build("tools/hygiene/scan.py").status, "done")
        self.assertEqual(self.models(), [FABLE, OPUS])
        self.build("tools/hygiene/scan.py")
        self.assertEqual(self.models(), [FABLE, OPUS, OPUS], "the role keeps the fallback while the window lasts")

    def test_an_ordinary_build_refused_by_opus_waits_as_an_outage(self):
        os.environ["REFUSED_BUILD_MODELS"] = OPUS
        with self.assertRaises(live.AgentFailure) as caught:
            self.build("docs/notes.md")
        self.assertEqual(caught.exception.kind, "outage")
        self.assertEqual(self.models(), [OPUS] * 3, "Opus is its own fallback: no other model is asked")


if __name__ == "__main__":
    unittest.main()
