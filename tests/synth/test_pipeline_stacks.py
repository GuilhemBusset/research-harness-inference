"""The deployment of the stage's stacks (src/rhi/pipeline/stack.py; system design, section 8.2,
step 5): each stack deploys in one CloudFormation action that creates or updates it, named
`<stack>.Deploy`, from the stack's template in the synthesized assembly, and no action of the
pipeline makes or runs a change set. The stacks deploy in the order they did with change sets,
unparked and parked (`ORDER`).

The app is built from the example configuration, unparked and parked, as `app.py` builds it. One
more test builds it with CDK Pipelines' change sets back on and shows that these checks refuse it.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

REPO = Path(__file__).resolve().parents[2]
PIPELINE_STACK = "RhiPipeline"
STAGE = "Rhi"
CHANGE_SET_MODES = {"CHANGE_SET_REPLACE", "CHANGE_SET_EXECUTE"}
# The order the stage's stacks deploy, by `parked`: the stacks, by their construct IDs, of each
# run order in turn. Unparked, one stack at a time. Parked, the stacks that drop their imports
# first (`rhi.stage.PARKED_ORDER`), the guardrails stack beside the gateway stack. The hosts stack
# is last both ways.
ORDER = {
    False: [{"Network"}, {"Access"}, {"Observability"}, {"Pools"}, {"Gateway"}, {"Guardrails"}, {"Hosts"}],
    True: [{"Gateway", "Guardrails"}, {"Observability"}, {"Access"}, {"Network"}, {"Pools"}, {"Hosts"}],
}


@dataclass(frozen=True)
class Built:
    """A synthesized app: its pipeline's stages, and its stage's stacks, each by its construct ID
    with the name it deploys under and its template's path in the cloud assembly."""

    parked: bool
    stages: list[dict[str, Any]]
    stacks: dict[str, tuple[str, str]]


def build(app_module: ModuleType, outdir: Path, *, parked: bool) -> Built:
    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    configuration = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=parked)
    assembly = app_module.build(configuration, outdir=str(outdir), context=context).synth()
    resources = assembly.get_stack_by_name(PIPELINE_STACK).template["Resources"].values()
    (pipeline,) = [r["Properties"] for r in resources if r["Type"] == "AWS::CodePipeline::Pipeline"]
    (stage,) = assembly.nested_assemblies
    return Built(
        parked=parked,
        stages=pipeline["Stages"],
        stacks={
            stack.stack_name.removeprefix(f"{STAGE}-"): (
                stack.stack_name,
                f"{stage.directory_name}/{stack.template_file}",
            )
            for stack in stage.nested_assembly.stacks_recursively
        },
    )


def mode(action: dict[str, Any]) -> str | None:
    return action.get("Configuration", {}).get("ActionMode")


def change_set_actions(built: Built) -> list[str]:
    """The name of every action of the pipeline, of any stage, that makes or runs a change set."""
    return [a["Name"] for stage in built.stages for a in stage["Actions"] if mode(a) in CHANGE_SET_MODES]


def deployments(built: Built) -> list[dict[str, Any]]:
    """The stage's CloudFormation actions, in the order of the template."""
    (stage,) = [stage for stage in built.stages if stage["Name"] == STAGE]
    return [action for action in stage["Actions"] if action["ActionTypeId"]["Provider"] == "CloudFormation"]


def deployed_by(built: Built) -> dict[str, list[tuple[str, str | None, str]]]:
    """Each stack the stage's actions name, by the name they deploy it under, with those actions:
    each one's name, its mode and the template it deploys, by its path in the cloud assembly."""
    found: dict[str, list[tuple[str, str | None, str]]] = {}
    for action in deployments(built):
        configuration = action["Configuration"]
        template = configuration.get("TemplatePath", "").partition("::")[2]
        found.setdefault(configuration["StackName"], []).append((action["Name"], mode(action), template))
    return found


def one_action_per_stack(built: Built) -> dict[str, list[tuple[str, str | None, str]]]:
    """What `deployed_by` gives when each stack of the stage deploys in one action that creates or
    updates it from its own template."""
    return {name: [(f"{stack}.Deploy", "CREATE_UPDATE", template)] for stack, (name, template) in built.stacks.items()}


def order(built: Built) -> list[set[str]]:
    """The stacks the stage's actions create or update, by their construct IDs, of each run order
    in turn: the actions of one run order run together."""
    stacks = {name: stack for stack, (name, _) in built.stacks.items()}
    creates = [action for action in deployments(built) if mode(action) == "CREATE_UPDATE"]
    return [
        {stacks[action["Configuration"]["StackName"]] for action in creates if action["RunOrder"] == run_order}
        for run_order in sorted({action["RunOrder"] for action in creates})
    ]


@pytest.fixture(scope="module", params=[False, True], ids=["unparked", "parked"])
def built(request: pytest.FixtureRequest, app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> Built:
    """The app of the example configuration, unparked and then parked."""
    return build(app_module, tmp_path_factory.mktemp("cdk.out"), parked=request.param)


def test_each_stack_deploys_in_one_action_that_creates_or_updates_it(built: Built) -> None:
    assert deployed_by(built) == one_action_per_stack(built)


def test_no_action_makes_or_runs_a_change_set(built: Built) -> None:
    assert change_set_actions(built) == []


def test_the_stacks_deploy_in_order(built: Built) -> None:
    assert order(built) == ORDER[built.parked]


@pytest.mark.parametrize("parked", [False, True], ids=["unparked", "parked"])
def test_a_pipeline_built_with_change_sets_is_refused(
    parked: bool, app_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pipeline stack as it is, but for the one setting: CDK Pipelines is given change sets."""
    from aws_cdk import pipelines  # The CDK is loaded by the fixture (`conftest.app_module`).

    code_pipeline = pipelines.CodePipeline

    def with_change_sets(scope: Any, construct_id: str, **properties: Any) -> pipelines.CodePipeline:
        properties["use_change_sets"] = True
        return code_pipeline(scope, construct_id, **properties)

    monkeypatch.setattr(pipelines, "CodePipeline", with_change_sets)
    built = build(app_module, tmp_path, parked=parked)
    # A change set made and a change set run for each stack: two actions, and none creates or updates.
    assert sorted(change_set_actions(built)) == sorted(
        f"{stack}.{action}" for stack in built.stacks for action in ("Prepare", "Deploy")
    )
    assert deployed_by(built) != one_action_per_stack(built)
    assert all(len(actions) == 2 for actions in deployed_by(built).values())
    assert order(built) == []
