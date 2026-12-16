"""A certified head that the land step brings up to date with main without a conflict keeps the
certificate and the verification of the head it merged (ADR 0001, amendments 14 and 19): it lands
with no new verification and no new examination, on the `required` check of its exact head. A head
that carries a certificate is held like one the examiner certified, and the head that resolves a
conflict with main, or that changes anything more, is verified and examined.

The engine runs are real (git, the verifier, squash merges into a bare remote); the agents and
GitHub are fakes. Main moves once the examiner has certified, so the land step finds it moved."""

from contextlib import contextmanager
from dataclasses import replace
from shlex import quote

import pytest

from helpers import SHIP, TempRepo, git, issue_body
from test_deploying import L  # the `implement_loop` beside these tests (`loop_beside_these_tests`)

FakeAgents, Script = L.agents.FakeAgents, L.agents.Script
Caps, Config = L.config.Caps, L.config.Config
Engine = L.engine.Engine
FakeGitHub = L.github.FakeGitHub
build_plan = L.graph.build_plan
Phase = L.model.Phase
RunStore = L.state.RunStore
Workspace = L.workspace.Workspace

EPIC, ISSUE = 1, 2


class Agents(FakeAgents):
    """The fake agents, with the heads the examiner saw, a hook run once after the first
    examination, a check added to every builder command, and a fix the builder makes."""

    def __init__(self, scripts):
        super().__init__(scripts)
        self.examined: list[str] = []
        self.after_certificate = lambda: None
        self.extra_check = ""
        self.fix = lambda worktree: None

    def build(self, vendor, req, plan, worktree, feedback):
        self.fix(worktree)
        result = super().build(vendor, req, plan, worktree, feedback)
        result.commands = [replace(c, command=f"{c.command}{self.extra_check}") for c in result.commands]
        return result

    def examine(self, vendor, req, plan, worktree, base_sha, head_sha, evidence, memory, requests, since):
        self.examined.append(head_sha)
        result = super().examine(vendor, req, plan, worktree, base_sha, head_sha, evidence, memory, requests, since)
        hook, self.after_certificate = self.after_certificate, lambda: None
        hook()
        return result


class MovingWorkspace(Workspace):
    """Each update from main first runs the next queued move of main, if any, given the worktree."""

    moves: list

    def update(self, path):
        if self.moves:
            self.moves.pop(0)(path)
        return super().update(path)


class Loop:
    def __init__(self, script, caps):
        self.caps = caps
        self.repo = TempRepo()
        self.fake = FakeGitHub(on_merge=self.repo.merge)
        body = issue_body(f"feat/issue-{ISSUE}", [f"`docs/f{ISSUE}.txt` contains `text {ISSUE}`."], ["The test passes."])
        self.fake.add_issue(ISSUE, f"Issue {ISSUE}", body, labels=("size:M",))
        self.fake.add_issue(EPIC, "Epic", "An epic.\n", subs=(ISSUE,))
        self.agents = Agents({ISSUE: script})
        self.ws = MovingWorkspace(self.repo.work, EPIC, SHIP, base_dir=self.repo.tmp / "loop")
        self.ws.moves = []
        self.store = RunStore.for_root(self.repo.work, EPIC)

    def run(self):
        Engine(build_plan(self.fake, EPIC, self.repo.work), self.store, self.fake, self.ws, self.agents,
               Config(repo="test/test", caps=Caps(ci_poll_s=0, queue_poll_s=0, **self.caps)), repo_root=self.repo.work,
               log=lambda m: None, sleep=lambda s: None, policy={"lacks": []}).run()

    def main_moves(self, path, text):
        clone = self.repo.merger
        git("fetch", "-q", "origin", cwd=clone)
        git("reset", "-q", "--hard", "origin/main", cwd=clone)
        (clone / path).parent.mkdir(parents=True, exist_ok=True)
        (clone / path).write_text(text)
        git("add", "--all", cwd=clone)
        git("commit", "-q", "-m", f"main moves: {path}", cwd=clone)
        git("push", "-q", "origin", "HEAD:main", cwd=clone)
        return git("rev-parse", "HEAD", cwd=clone)

    def then_main_moves(self, *moves):
        """Once the examiner has certified, each next update from main finds main moved by one of `moves`."""
        self.agents.after_certificate = lambda: self.ws.moves.extend(lambda path, m=m: self.main_moves(*m) for m in moves)

    def events(self, kind):
        return [e for e in self.store.events() if e.get("issue") == ISSUE and e["kind"] == kind]

    def merged(self):
        return [c[2] for c in self.fake.calls if c[0] == "merge_pr"]

    def parents(self, sha):
        return git("rev-list", "--parents", "-n1", sha, cwd=self.repo.work).split()[1:]


@contextmanager
def loop(script=None, **caps):
    run = Loop(script or Script(files={f"docs/f{ISSUE}.txt": f"text {ISSUE}"}), caps)
    try:
        yield run
    finally:
        run.repo.cleanup()


def test_a_clean_update_from_main_lands_on_the_certificate_of_the_head_it_merged(monkeypatch):
    with loop(ci_timeout_s=0) as run:
        run.then_main_moves(("docs/one.txt", "one\n"), ("docs/two.txt", "two\n"))   # main moves before each land entry
        run.fake.check_script = [None]   # the first `required` check gives no verdict: land is entered again
        read, merge, order = run.fake.required_check_run, run.fake.merge_pr, []

        def check(sha, name):
            found = read(sha, name)
            order.append(("check", sha, (found or {}).get("conclusion")))
            return found

        def merged(n, sha, *args):
            order.append(("merge", sha, None))
            return merge(n, sha, *args)
        monkeypatch.setattr(run.fake, "required_check_run", check)
        monkeypatch.setattr(run.fake, "merge_pr", merged)
        run.run()
        assert run.events("waiting") and run.store.issue(ISSUE).phase != Phase.DONE
        run.run()   # the second land entry

        assert run.store.issue(ISSUE).phase == Phase.DONE
        [certified] = run.agents.examined   # the examiner is not called again
        updates = [e for e in run.events("updated_from_main") if e["phase"] == "land"]
        carries = run.events("certificate_carried")
        assert [(e["certified"], e["head"], e["main"]) for e in carries] == [
            (certified, updates[0]["to"], updates[0]["main"]), (updates[0]["to"], updates[1]["to"], updates[1]["main"])]
        for e in carries:   # each merged head merges main into the head whose certificate it carries
            assert run.parents(e["head"]) == [e["certified"], e["main"]]
            assert not [v for v in run.events("verified") if v["head"] == e["head"]], "not verified again"
        landed = carries[-1]["head"]
        assert run.merged() == [landed]
        assert order.index(("check", landed, "success")) < order.index(("merge", landed, None))
        assert run.repo.main_file("docs/two.txt") == "two" and run.repo.main_file(f"docs/f{ISSUE}.txt") == f"text {ISSUE}"
        [pr] = run.fake.prs
        evidence = [c["body"] for c in run.fake.comments[pr] if "Evidence for" in c["body"]]
        assert evidence and certified in evidence[-1], "the evidence comment names the head the examiner certified"


@pytest.mark.parametrize("case", ["certified", "main moves"])
def test_a_carried_head_that_fails_a_later_verification_goes_back_to_the_builder_and_lands_on_its_certificate(
        case, tmp_path, monkeypatch):
    with loop() as run:
        run.then_main_moves(("docs/later.txt", "later\n"))
        outside = tmp_path / "format"   # what the check reads changes; the head does not
        outside.write_text("first\n")

        def check(word):
            return f" && (grep -qx {word} {quote(str(outside))} || (echo format-is-not-{word}; exit 1))"
        run.agents.extra_check = check("first")
        merge, record = run.fake.merge_pr, run.store.event

        def refuse_once(*args):   # GitHub refuses the carried head's merge once: it is verified again
            monkeypatch.setattr(run.fake, "merge_pr", merge)
            outside.write_text("second\n")
            raise L.github.GitHubError("merge refused")

        def repair_command(worktree):   # the builder repairs its command, not the commit
            if outside.read_text() == "second\n":
                run.agents.extra_check = check("second")

        def main_moves_once_repaired(kind, **fields):   # so the land step merges main into the repaired head
            record(kind, **fields)
            if case == "main moves" and kind == "verified" and fields["ok"] and run.events("round_failed"):
                monkeypatch.setattr(run.store, "event", record)
                run.main_moves("docs/second.txt", "second\n")
        monkeypatch.setattr(run.fake, "merge_pr", refuse_once)
        monkeypatch.setattr(run.store, "event", main_moves_once_repaired)
        run.agents.fix = repair_command
        run.run()

        assert run.store.issue(ISSUE).phase == Phase.DONE
        [examined] = run.agents.examined   # no second examination
        [carry, *later] = run.events("certificate_carried")
        [failed] = [v for v in run.events("verified") if not v["ok"]]
        assert failed["head"] == carry["head"] and run.events("round_failed")
        builds = [c[3] for c in run.agents.calls if c[0] == "build"]
        assert any("format-is-not-first" in f for f in builds[-1]), "the failure's output is the builder's feedback"
        assert [v["head"] for v in run.events("verified") if v["ok"] and v["seq"] > failed["seq"]] == [carry["head"]]
        [merged] = run.merged()
        if case == "certified":
            assert merged == carry["head"] and not later
        else:   # main moved: the head that lands carries the certificate and the evidence of the one verified again
            assert [(e["certified"], e["head"]) for e in later] == [(carry["head"], merged)]
            [pr] = run.fake.prs
            [evidence] = [c["body"] for c in run.fake.comments[pr] if L.report.EVIDENCE_MARKER in c["body"]]
            note = evidence.split("The examiner examined", 1)[1]
            assert examined in note and carry["head"] in note and merged in note and "not verified again" in note


def test_a_conflicting_update_goes_to_the_builder_and_its_resolution_is_examined():
    shared = "shared/suites.txt"
    with loop(Script(files={f"docs/f{ISSUE}.txt": f"text {ISSUE}"}, lines={shared: f"suite-for-{ISSUE}"})) as run:
        run.main_moves(shared, "base-suite\n")
        run.then_main_moves((shared, "base-suite\nmain-suite\n"))
        run.run()

        assert [e["phase"] for e in run.events("conflict")][:1] == ["land"]
        assert not run.events("certificate_carried")
        certified, resolved = run.agents.examined
        main_moved = git("rev-parse", "origin/main~1", cwd=run.repo.merger)   # main before the squash merge
        assert git("merge-base", "--is-ancestor", main_moved, resolved, cwd=run.repo.work) == ""
        assert resolved != certified and run.merged() == [resolved]
        assert run.store.issue(ISSUE).phase == Phase.DONE


def test_a_clean_merge_shipping_makes_at_the_push_carries_the_certificate(monkeypatch):
    with loop() as run:
        run.then_main_moves(("docs/first.txt", "first\n"))
        push = run.ws.push

        def move_and_push(path):   # main moves again between the land step's update and its push
            monkeypatch.setattr(run.ws, "push", push)
            run.main_moves("docs/second.txt", "second\n")
            return push(path)

        monkeypatch.setattr(run.ws, "push", move_and_push)
        run.run()

        [merged] = run.merged()
        certified, shipped_main = run.parents(merged)
        assert any(v["ok"] and v["head"] == merged for v in run.events("verified"))
        assert len(run.agents.examined) == 1
        assert [(e["certified"], e["main"]) for e in run.events("certificate_carried") if e["head"] == merged] == [
            (certified, shipped_main)]


def test_a_merge_shipping_pushed_before_the_run_stopped_is_verified_before_it_merges(monkeypatch):
    with loop() as run:
        run.then_main_moves(("docs/first.txt", "first\n"))
        push, shipped = run.ws.push, []

        def push_then_stop(path):   # main moves again, shipping merges it and pushes, and the run stops
            run.main_moves("docs/second.txt", "second\n")
            shipped.append(push(path))
            (run.store.dir / "STOP").touch()
            raise L.agents.AgentStopped("stopped just after the push")

        with monkeypatch.context() as patch:
            patch.setattr(run.ws, "push", push_then_stop)
            run.run()
        run.run()

        assert run.store.issue(ISSUE).phase == Phase.DONE
        [head] = shipped
        [merged] = run.events("merged")
        assert merged["head"] == head and len(run.agents.examined) == 1
        assert any(v["ok"] and v["head"] == head and v["seq"] < merged["seq"] for v in run.events("verified"))


@pytest.mark.parametrize("stop_after", ["merge", "updated_from_main", "certificate_carried"])
def test_a_run_stopped_right_after_the_land_steps_clean_merge_carries_the_certificate(stop_after, monkeypatch):
    with loop() as run:
        run.then_main_moves(("docs/later.txt", "later\n"))
        record, update, push, pushed, merges = run.store.event, run.ws.update, run.ws.push, [], []

        def stop(why):
            (run.store.dir / "STOP").touch()
            raise L.agents.AgentStopped(f"interrupted after {why}")

        def interrupt(kind, **fields):   # before the carry is journaled, or before its state is saved
            record(kind, **fields)
            if kind == stop_after and fields.get("phase", "land") == "land":
                stop(kind)

        def merge_then_stop(path):   # the land step's merge is made, and not journaled
            result = update(path)
            if result.status == "merged" and run.agents.examined:
                merges.append(git("rev-parse", "HEAD", cwd=path))
                if stop_after == "merge":
                    stop("the merge")
            return result

        def record_push(path):
            pushed.append(git("rev-parse", "HEAD", cwd=path))
            return push(path)
        monkeypatch.setattr(run.ws, "push", record_push)
        with monkeypatch.context() as patch:
            patch.setattr(run.store, "event", interrupt)
            patch.setattr(run.ws, "update", merge_then_stop)
            run.run()
        assert not pushed and not run.merged()
        run.run()

        assert run.store.issue(ISSUE).phase == Phase.DONE
        [head] = merges
        [carry] = run.events("certificate_carried")
        assert carry["head"] == head and len(run.agents.examined) == 1
        assert not [v for v in run.events("verified") if v["head"] == head]
        assert pushed == [head] and run.merged() == [head]


def test_a_merge_of_main_with_one_more_change_is_verified_and_examined_before_it_lands():
    with loop() as run:
        def merge_and_change(path):   # the branch is given main's merge, with one more change in it
            run.main_moves("docs/later.txt", "later\n")
            run.ws.fetch()
            git("merge", "-q", "--no-edit", run.ws.base_ref(), cwd=path)
            (path / "docs/extra.txt").write_text("one more change\n")
            git("add", "--all", cwd=path)
            git("commit", "-q", "--amend", "--no-edit", cwd=path)
        run.agents.after_certificate = lambda: run.ws.moves.append(merge_and_change)
        run.run()

        assert run.store.issue(ISSUE).phase == Phase.DONE
        certified, examined = run.agents.examined
        [changed] = run.events("head_changed_after_certificate")
        assert changed["head"] == examined and run.parents(examined)[0] == certified and len(run.parents(examined)) == 2
        assert not run.events("certificate_carried")
        assert any(v["ok"] and v["head"] == examined for v in run.events("verified"))
        assert run.merged() == [examined] and run.repo.main_file("docs/extra.txt") == "one more change"


def test_the_pull_request_attributes_the_examination_to_the_head_examined():
    with loop() as run:
        run.then_main_moves(("docs/later.txt", "later\n"))
        run.run()

        [pr] = run.fake.prs.values()
        [examined] = run.agents.examined
        assert pr["head"]["sha"] != examined and examined in pr["body"] and pr["head"]["sha"] in pr["body"]
        note = pr["body"].split("The examiner examined", 1)[1]
        assert f"evidence ran on `{examined}`" in note and "not verified again" in note
        assert "certified on this exact head" not in pr["body"]


def test_a_certificate_of_the_examiner_bound_is_not_attributed_to_the_examiner():
    # past the bound, the engine certifies the first examination although the examiner withholds
    with loop(Script(files={f"docs/f{ISSUE}.txt": f"text {ISSUE}"}, no_certify=1), examiner_bound=1) as run:
        run.then_main_moves(("docs/later.txt", "later\n"))
        run.run()

        [record] = run.events("certified_by_bound")
        [pr] = run.fake.prs
        [evidence] = [c["body"] for c in run.fake.comments[pr] if L.report.EVIDENCE_MARKER in c["body"]]
        [carry] = run.events("certificate_carried")
        note = evidence.split("The examiner examined", 1)[1]
        assert record["head"] in note and carry["head"] in note and f"evidence ran on `{record['head']}`" in note
        assert "codex certified it" not in evidence.lower() and "examiner bound" in evidence


def test_a_run_that_adopts_the_delivery_keeps_the_examined_head_in_the_evidence(monkeypatch):
    from test_deploying import DEPLOYED, SIGNS_IN, SMOKE, VERIFIED
    from test_deploying import Agents as DeployingAgents
    from test_deploying import loop as deploying_loop
    from test_discharge import RHI, push_main

    with deploying_loop(contexts=(), verified=VERIFIED, lacks=(DEPLOYED,), unverified=()) as run:
        run.deploy = replace(run.deploy, discharge_contexts=(RHI,))
        run.add_work(2, owner=((SIGNS_IN, DEPLOYED),), files=(SMOKE,))
        examine = DeployingAgents.examine

        def move_main(*args, **kwargs):   # main moves once the examiner has certified
            result = examine(*args, **kwargs)
            push_main(run)
            return result

        monkeypatch.setattr(DeployingAgents, "examine", move_main)
        run.run()
        [examination] = run.events("examined", 2)
        head, pr = examination["head"], run.issue(2).pr
        assert run.events("certificate_carried", 2) and head in run.comment(pr, L.report.EVIDENCE_MARKER)
        [merge] = run.fake.commits[2]
        run.fake.set_status(merge, RHI, "success", VERIFIED)
        init = DeployingAgents.__init__

        def other_operator(self, *args, **kwargs):   # the adopting run's operator is the other vendor
            init(self, *args, **kwargs)
            self.operator, self.other = "codex", "claude"

        monkeypatch.setattr(DeployingAgents, "__init__", other_operator)
        run.run(root=2)   # another run, rooted at the issue, discharges the owner's item

        assert run.issue(2, root=2).phase == Phase.DONE
        evidence = run.comment(pr, L.report.EVIDENCE_MARKER)
        assert head in evidence
        assert "claude examined" not in evidence.lower() and "claude certified" not in evidence.lower()
