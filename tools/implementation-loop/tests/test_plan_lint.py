"""The plan lint and the triage filter, called directly. A plan entry's id names its item, so the
entry quotes nothing of it; the quotes that still bind are a `deferred` entry's words of the issue
it needs, and a triage objection's words of its item."""

import unittest

import helpers  # noqa: F401 - imported first, so `implement_loop` is the engine beside these tests
from implement_loop.gate import OpenIssue, keep_objection, lint_plan, repair_plan

ITEMS = {"D1": "the gateway rejects an unsigned request", "D2": "a runbook page describes the rollback",
         "A1": "the latency stays under fifty milliseconds", "A2": "the widget renders in the browser"}
OTHER = OpenIssue(7, "open", "Prerequisite widget", "ships the widget component")
LACKS = ["gpu:capacity"]


def lookup(n):
    return OTHER if n == OTHER.number else None


def entry(item_id, reading, proof, **rest):
    return {"id": item_id, "reading": reading, "proof": proof, **rest}


PLAN = [entry("D1", "covered by pytest", "test"),
        entry("D2", "judged by prose", "review"),
        entry("A1", "timed on hardware", "owner", capability="gpu:capacity", agent_part="a timing harness"),
        entry("A2", "waits for #7", "deferred", depends_on=7, depends_quote="ships the widget component")]


class PlanLintTests(unittest.TestCase):
    def test_a_complete_plan_needs_no_quote_of_its_items(self):
        for i in PLAN:
            self.assertNotIn("quote", i)
            self.assertFalse(set(i["reading"].split()) & set(ITEMS[i["id"]].split()))
        self.assertEqual(lint_plan(PLAN, list(ITEMS), ITEMS, LACKS, lookup), [])

    def test_a_deferred_entry_still_quotes_the_issue_it_needs(self):
        plan = [*PLAN[:3], entry("A2", "waits for #7", "deferred", depends_on=7, depends_quote="a faster gateway")]
        problems = lint_plan(plan, list(ITEMS), ITEMS, LACKS, lookup)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("A2:"))

    def test_a_repaired_entry_carries_no_quote(self):
        fixed, _ = repair_plan(PLAN[:3], list(ITEMS), ITEMS)
        self.assertEqual(fixed[3]["proof"], "review")
        self.assertNotIn("quote", fixed[3])


class ObjectionTests(unittest.TestCase):
    def test_a_misreading_objection_must_quote_its_item(self):
        unquoted = {"kind": "misreading", "text": "x", "item": "D1", "quote": "a signed request is fine"}
        quoted = {**unquoted, "quote": "rejects an unsigned request"}
        self.assertFalse(keep_objection(unquoted, ITEMS, lookup))
        self.assertTrue(keep_objection(quoted, ITEMS, lookup))


if __name__ == "__main__":
    unittest.main()
