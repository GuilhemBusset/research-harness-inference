"""Regression for the engine fault 8a5fa42bd3 (#317): #85's last answered call was an examination
that left a blocking finding open, after a build whose requests the other vendor had refused. The
decisions on the last build's requests did not reach the build after the failed examination, which
replaced the feedback.

The engine runs are real (git, the verifier, merges into a bare remote); agents and GitHub are
the fakes of `test_verifier_feedback`."""

import pytest

from test_verifier_feedback import ISSUE, L, Loop, Phase

REFUSAL = "the path is outside what the issue asks for"
FINDING = f"blocking finding E{ISSUE}-1-1"   # the engine numbers it by round


class Agents(L.agents.FakeAgents):
    """The first build asks for a protected path the issue does not name, refused with `REFUSAL`; the first
    examination leaves a blocking finding."""

    def build(self, vendor, req, plan, worktree, feedback):
        result = super().build(vendor, req, plan, worktree, feedback)
        if self._built[ISSUE] == 1:
            result.requests.append(L.agents.Request("protected_change", ".github/b.txt as well",
                                                    paths=[".github/b.txt"]))
        return result

    def decide(self, vendor, req, worktree, requests):
        super().decide(vendor, req, worktree, requests)
        return [L.agents.Decision(r["id"], False, REFUSAL) for r in requests]

    def feedback(self, k):
        return "\n".join([c for c in self.calls if c[0] == "build"][k - 1][3])


@pytest.fixture
def loop():
    run = Loop()
    yield run
    run.repo.cleanup()


def test_the_build_after_a_failed_examination_knows_its_refused_requests(loop):
    agents = Agents({ISSUE: L.agents.Script(files={"docs/a.txt": "alpha"}, findings=1)})
    st = loop.run(agents)

    assert FINDING in agents.feedback(2) and REFUSAL in agents.feedback(2)
    assert st.phase == Phase.DONE, loop.failures()

