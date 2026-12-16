"""The ruleset on `main` keeps its guarantees (system design, section 8.4; evidence E26).

GitHub lets anyone with write access set a commit status of any name, unless the ruleset names the
source it expects for each required check. The coding agents write commit statuses, so a ruleset
that names no source would let an agent mark its own head green. A check that ran on a head that
does not hold `main`'s latest commit says nothing of the tree that lands, so the ruleset also
requires the branch to be up to date. This invariant reads the ruleset definition,
`setup/pr-only-main.json`, not a synthesized template.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

RULESET = Path(__file__).resolve().parents[2] / "setup" / "pr-only-main.json"

# The application ID of GitHub Actions, the same on every repository of github.com.
GITHUB_ACTIONS = 15368
REQUIRED_CHECK = "required"
# The pull-request rule, the rule against force-pushes and the rule against deletion.
REQUIRED_RULES = ("pull_request", "non_fast_forward", "deletion")
# GitHub's "Require branches to be up to date before merging".
STRICT = "strict_required_status_checks_policy"
NOT_UP_TO_DATE = "the checks may have run on a branch that is not up to date"
# GitHub's name for the default branch in a ruleset's conditions: the ruleset applies to it only.
DEFAULT_BRANCH = "~DEFAULT_BRANCH"
NOT_ONLY_DEFAULT_BRANCH = "the ruleset does not apply to the default branch alone"
APPROVALS = "required_approving_review_count"
APPROVALS_REQUIRED = "the pull-request rule may require an approving review"


def violations(ruleset: dict[str, Any]) -> list[str]:
    """What the ruleset lacks to be the fourth control of the trust boundary; empty when it holds."""
    found = []
    if ruleset.get("target") != "branch":
        found.append("the target is not a branch")
    ref_name = ruleset.get("conditions", {}).get("ref_name", {})
    if ref_name.get("include") != [DEFAULT_BRANCH] or ref_name.get("exclude") != []:
        found.append(NOT_ONLY_DEFAULT_BRANCH)
    if ruleset.get("enforcement") != "active":
        found.append("enforcement is not active")
    if ruleset.get("bypass_actors") != []:
        found.append("the bypass list is not empty")
    rules = ruleset.get("rules", [])
    types = {rule.get("type") for rule in rules}
    found.extend(f"the {name} rule is missing" for name in REQUIRED_RULES if name not in types)
    # The factory merges without a person: an approval would wait for one (system design, 8.4, control 5).
    pull_request_rules = [rule.get("parameters", {}) for rule in rules if rule.get("type") == "pull_request"]
    if any(parameters.get(APPROVALS) != 0 for parameters in pull_request_rules):
        found.append(APPROVALS_REQUIRED)
    status_rules = [rule.get("parameters", {}) for rule in rules if rule.get("type") == "required_status_checks"]
    checks = [check for parameters in status_rules for check in parameters.get("required_status_checks", [])]
    if REQUIRED_CHECK not in {check.get("context") for check in checks}:
        found.append(f"the check {REQUIRED_CHECK} is not required")
    found.extend(
        f"anyone can set the check {check.get('context')}"
        for check in checks
        if check.get("integration_id") != GITHUB_ACTIONS
    )
    # Only `true` makes GitHub refuse a branch that does not hold the default branch's head.
    if any(parameters.get(STRICT) is not True for parameters in status_rules):
        found.append(NOT_UP_TO_DATE)
    return found


def compliant() -> dict[str, Any]:
    """A ruleset built here, not read from `setup/`, that holds every guarantee."""
    return {
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [DEFAULT_BRANCH], "exclude": []}},
        "rules": [
            {"type": "pull_request", "parameters": {APPROVALS: 0}},
            {
                "type": "required_status_checks",
                "parameters": {
                    STRICT: True,
                    "required_status_checks": [{"context": REQUIRED_CHECK, "integration_id": GITHUB_ACTIONS}],
                },
            },
            {"type": "non_fast_forward"},
            {"type": "deletion"},
        ],
        "bypass_actors": [],
    }


def with_checks(checks: list[dict[str, Any]]) -> dict[str, Any]:
    ruleset = compliant()
    ruleset["rules"][1]["parameters"]["required_status_checks"] = copy.deepcopy(checks)
    return ruleset


def test_the_ruleset_definition_holds():
    assert violations(json.loads(RULESET.read_text(encoding="utf-8"))) == []


def test_a_compliant_ruleset_has_no_violation():
    assert violations(compliant()) == []


def test_detects_a_check_anyone_can_set():
    expected = ["anyone can set the check required"]
    assert violations(with_checks([{"context": REQUIRED_CHECK}])) == expected
    assert violations(with_checks([{"context": REQUIRED_CHECK, "integration_id": None}])) == expected
    assert violations(with_checks([{"context": REQUIRED_CHECK, "integration_id": GITHUB_ACTIONS + 1}])) == expected
    # Every required check names its source, not only the one named required.
    both = [{"context": REQUIRED_CHECK, "integration_id": GITHUB_ACTIONS}, {"context": "other"}]
    assert violations(with_checks(both)) == ["anyone can set the check other"]


def test_detects_a_bypass():
    ruleset = compliant()
    ruleset["bypass_actors"] = [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
    assert violations(ruleset) == ["the bypass list is not empty"]


def test_detects_that_the_required_check_is_not_required():
    expected = ["the check required is not required"]
    assert violations(with_checks([])) == expected
    assert violations(with_checks([{"context": "other", "integration_id": GITHUB_ACTIONS}])) == expected


def test_detects_checks_that_may_run_on_a_branch_that_is_not_up_to_date():
    for policy in (False, None, "true"):
        ruleset = compliant()
        ruleset["rules"][1]["parameters"][STRICT] = policy
        assert violations(ruleset) == [NOT_UP_TO_DATE]
    ruleset = compliant()
    del ruleset["rules"][1]["parameters"][STRICT]
    assert violations(ruleset) == [NOT_UP_TO_DATE]


def test_detects_an_enforcement_that_is_not_active():
    for enforcement in ("disabled", "evaluate"):
        ruleset = compliant()
        ruleset["enforcement"] = enforcement
        assert violations(ruleset) == ["enforcement is not active"]


@pytest.mark.parametrize("missing", REQUIRED_RULES)
def test_detects_a_missing_rule(missing: str):
    ruleset = compliant()
    ruleset["rules"] = [rule for rule in ruleset["rules"] if rule["type"] != missing]
    assert violations(ruleset) == [f"the {missing} rule is missing"]


def test_detects_a_target_other_than_a_branch():
    for target in ("tag", "push", None):
        ruleset = compliant()
        ruleset["target"] = target
        assert violations(ruleset) == ["the target is not a branch"]


def test_detects_a_ruleset_that_does_not_apply_to_the_default_branch_alone():
    for include, exclude in (
        (["refs/heads/main"], []),
        ([DEFAULT_BRANCH, "refs/heads/other"], []),
        (["~ALL"], []),
        ([], []),
        ([DEFAULT_BRANCH], ["refs/heads/main"]),
        ([DEFAULT_BRANCH], None),
    ):
        ruleset = compliant()
        ruleset["conditions"]["ref_name"] = {"include": include, "exclude": exclude}
        assert violations(ruleset) == [NOT_ONLY_DEFAULT_BRANCH]
    ruleset = compliant()
    del ruleset["conditions"]
    assert violations(ruleset) == [NOT_ONLY_DEFAULT_BRANCH]


def test_detects_a_required_approving_review():
    for count in (1, 2, None):
        ruleset = compliant()
        ruleset["rules"][0]["parameters"][APPROVALS] = count
        assert violations(ruleset) == [APPROVALS_REQUIRED]
    ruleset = compliant()
    del ruleset["rules"][0]["parameters"][APPROVALS]
    assert violations(ruleset) == [APPROVALS_REQUIRED]
