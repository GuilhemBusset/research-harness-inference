"""The hosts' four alarms in the hosts stack (`rhi.hosts.alarms`; agent hosts design, sections 7, 8.5
and 17): what each reads and when it fires, the guardrails stack's alerts topic they act on, read
through that stack's output, the namespace the sweeper may publish to, and none of it parked."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = config.load({"RHI_CONFIG": "example"})
WALL_CLOCK = {"WallClockWindow": {"Timezone": "UTC"}}
ALARM_IDS = ("SweeperRunCompleted", "OldestInstanceAge", "VcpusInUse", "ApiErrors")

Templates = dict[str, dict[str, Any]]


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r["Properties"] for name, r in template["Resources"].items() if r["Type"] == kind}


def alarms(template: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The hosts stack's alarms, by their construct ID, which begins each one's logical ID."""
    found = of_type(template, "AWS::CloudWatch::Alarm")
    assert len(found) == len(ALARM_IDS), sorted(found)
    named = {}
    for alarm_id in ALARM_IDS:
        (named[alarm_id],) = [alarm for name, alarm in found.items() if name.startswith(f"Alarms{alarm_id}")]
    return named


def stage_templates(outdir: Path, configuration: config.Config) -> Templates:
    """The stage's templates by their stack's name, as Fn::GetStackOutput names a stack."""
    import aws_cdk as cdk  # Once `conftest.app_module` has started jsii.

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(outdir), context=context, analytics_reporting=False)
    stage = EndpointStage(app, "Rhi", config=configuration)
    stacks = app.synth().get_nested_assembly(stage.artifact_id).stacks
    return {stack.stack_name: stack.template for stack in stacks}


@pytest.fixture(scope="module")
def stages(app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Templates]:
    """The example's stage, the same parked, and with a cap of 120 vCPUs and an alarm after 7 minutes."""
    del app_module  # It starts jsii.
    settings = dataclasses.replace(EXAMPLE.hosts, max_vcpus=120, sweeper_alarm_minutes=7)
    configurations = {
        "example": EXAMPLE,
        "parked": dataclasses.replace(EXAMPLE, parked=True),
        "settings": dataclasses.replace(EXAMPLE, hosts=settings),
    }
    return {
        name: stage_templates(tmp_path_factory.mktemp(name), configuration)
        for name, configuration in configurations.items()
    }


def test_the_four_alarms_of_the_example(stages: dict[str, Templates]) -> None:
    hosts = stages["example"]["Rhi-Hosts"]
    found = alarms(hosts)
    shape = {
        alarm_id: (
            alarm["Namespace"],
            alarm["MetricName"],
            alarm["Statistic"],
            alarm["Period"],
            alarm["EvaluationPeriods"],
            alarm["ComparisonOperator"],
            alarm["Threshold"],
            alarm["TreatMissingData"],
        )
        for alarm_id, alarm in found.items()
    }
    assert shape == {
        "SweeperRunCompleted": ("rhi/hosts", "RunCompleted", "Sum", 60, 5, "LessThanThreshold", 1, "breaching"),
        "OldestInstanceAge": (
            "rhi/hosts",
            "OldestInstanceAgeSeconds",
            "Maximum",
            60,
            1,
            "GreaterThanThreshold",
            29700,
            "notBreaching",
        ),
        "VcpusInUse": ("rhi/hosts", "VcpusInUse", "Average", 86400, 1, "GreaterThanThreshold", 48, "notBreaching"),
        "ApiErrors": ("AWS/Lambda", "Errors", "Sum", 300, 1, "GreaterThanThreshold", 0, "notBreaching"),
    }
    assert found["SweeperRunCompleted"]["DatapointsToAlarm"] == 5
    # The first two evaluate a wall-clock window of whole minutes.
    assert [a for a in ALARM_IDS if "EvaluationWindow" in found[a]] == ["SweeperRunCompleted", "OldestInstanceAge"]
    assert all(found[a]["EvaluationWindow"] == WALL_CLOCK for a in ("SweeperRunCompleted", "OldestInstanceAge"))
    assert all(isinstance(alarm["AlarmDescription"], str) and alarm["AlarmDescription"] for alarm in found.values())
    # The sweeper's numbers carry no dimension; the API's errors, the function's name alone.
    assert [a for a in ALARM_IDS if "Dimensions" in found[a]] == ["ApiErrors"]
    (dimension,) = found["ApiErrors"]["Dimensions"]
    (api,) = [
        name
        for name, f in of_type(hosts, "AWS::Lambda::Function").items()
        if f["Handler"] == "rhi_hosts.handler.handler"
    ]
    assert dimension == {"Name": "FunctionName", "Value": {"Ref": api}}


def test_each_acts_on_the_guardrails_topic_through_its_output_and_on_nothing_when_it_clears(
    stages: dict[str, Templates],
) -> None:
    stacks = stages["example"]
    guardrails = stacks["Rhi-Guardrails"]
    (topic,) = of_type(guardrails, "AWS::SNS::Topic")
    for alarm in alarms(stacks["Rhi-Hosts"]).values():
        assert not {"OKActions", "InsufficientDataActions"} & alarm.keys()
        ((function, read),) = [action.items() for action in alarm["AlarmActions"]][0]
        assert len(alarm["AlarmActions"]) == 1 and function == "Fn::GetStackOutput"
        assert read["StackName"] == "Rhi-Guardrails"
        output = guardrails["Outputs"][read["OutputName"]]
        assert output["Value"] == {"Ref": topic}
        assert "Export" not in output


def test_the_sweeper_publishes_to_rhi_hosts_alone(stages: dict[str, Templates]) -> None:
    hosts = stages["example"]["Rhi-Hosts"]
    publish = [
        statement
        for policy in of_type(hosts, "AWS::IAM::Policy").values()
        for statement in policy["PolicyDocument"]["Statement"]
        if "cloudwatch:PutMetricData" in statement["Action"]
    ]
    assert publish == [
        {
            "Action": "cloudwatch:PutMetricData",
            "Condition": {"StringEquals": {"cloudwatch:namespace": "rhi/hosts"}},
            "Effect": "Allow",
            "Resource": "*",
        }
    ]


def test_the_thresholds_come_from_the_hosts_settings(stages: dict[str, Templates]) -> None:
    found = alarms(stages["settings"]["Rhi-Hosts"])
    assert (found["VcpusInUse"]["Threshold"], found["SweeperRunCompleted"]["EvaluationPeriods"]) == (60, 7)
    assert found["SweeperRunCompleted"]["DatapointsToAlarm"] == 7


def test_parked_there_is_no_alarm_and_no_read_of_the_guardrails_stack(stages: dict[str, Templates]) -> None:
    parked = stages["parked"]
    assert of_type(parked["Rhi-Hosts"], "AWS::CloudWatch::Alarm") == {}
    assert "Rhi-Guardrails" not in json.dumps(parked["Rhi-Hosts"])
    assert "Outputs" not in parked["Rhi-Guardrails"]
