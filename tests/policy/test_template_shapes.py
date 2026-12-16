"""The templates of the app hold only the shapes the policy tests read (system design, section 8.4).

The other tests of this folder read each template as it is written: they do not evaluate a
template's conditions, and they follow an import only to the export that writes the same literal
name. A literal name is a string with no dynamic reference (`{{resolve:`). So this test refuses
the shapes they do not read, in every template of the app, those of nested assemblies included:

- a `Conditions` section;
- a `Condition` on a resource or on an output;
- an `Fn::If`, at any depth;
- an export whose name is not a literal;
- an `Fn::ImportValue` whose name is not a literal.

It gives one finding for each resource, output or other section of a template that holds one of
them, with the template's path and the place. An IAM statement's own `Condition` and a listener
rule's `Conditions` are properties, not template conditions, and `Fn::Sub` or `Fn::Join` anywhere
but in an export's or an import's name is read by the other tests.

A shape that a change brings in fails here: that change writes the template another way, or
teaches the other tests that shape, in an issue that says so.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    Templates = Mapping[str, Mapping[str, Any]]

SHAPE = "a template shape the policy tests do not read"
DYNAMIC = "{{resolve:"


def literal(name: Any) -> bool:
    """Whether a name is a literal: a string with no dynamic reference."""
    return isinstance(name, str) and DYNAMIC not in name


def unread(value: Any) -> bool:
    """Whether a value holds, at any depth, an `Fn::If` or an import whose name is not a literal."""
    if isinstance(value, list):
        return any(unread(item) for item in value)
    if not isinstance(value, dict):
        return False
    return any(
        key == "Fn::If" or (key == "Fn::ImportValue" and not literal(item)) or unread(item)
        for key, item in value.items()
    )


def unread_entry(section: str, entry: Any) -> bool:
    """Whether a resource or an output holds a shape: its own `Condition`, an export of a name that
    is not a literal, or a shape in any of its values."""
    if not isinstance(entry, dict):
        return unread(entry)
    export = entry.get("Export")
    unread_name = (
        section == "Outputs" and "Export" in entry and not (isinstance(export, dict) and literal(export.get("Name")))
    )
    return "Condition" in entry or unread_name or unread(entry)


def shapes(templates: Templates) -> list[tuple[str, str, str]]:
    """Every place of the templates that holds a shape the policy tests do not read, as
    `(template path, place, SHAPE)`: `Resources/<logical ID>`, `Outputs/<name>`, or a section."""
    found = []
    for path, template in templates.items():
        for section, body in template.items():
            if section in ("Resources", "Outputs") and isinstance(body, dict):
                found += [
                    (path, f"{section}/{name}", SHAPE) for name, entry in body.items() if unread_entry(section, entry)
                ]
            elif section == "Conditions" or unread(body):
                found.append((path, section, SHAPE))
    return found


def test_the_templates_of_the_app_hold_only_shapes_the_policy_tests_read(templates: Templates) -> None:
    assert templates
    assert shapes(templates) == []


PATH = "assembly-Stage/StageExampleABCDEF12.template.json"
OTHER = "Pipeline.template.json"


def literal_template() -> dict[str, Any]:
    """A template written by hand with no shape: it holds an IAM statement's `Condition`, a listener
    rule's `Conditions`, `Fn::Sub` and `Fn::Join` outside names, a literal export and import, and a
    literal `Fn::GetStackOutput`."""
    statement = {
        "Effect": "Allow",
        "Action": "sns:Publish",
        "Resource": {"Ref": "Topic"},
        "Condition": {"Bool": {"aws:SecureTransport": "true"}},
    }
    rule = {
        "ListenerArn": {"Fn::ImportValue": "Network:Listener"},
        "Priority": 1,
        "Conditions": [{"Field": "path-pattern", "PathPatternConfig": {"Values": ["/v1/*"]}}],
        "Actions": [{"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "404"}}],
    }
    return {
        "Resources": {
            "Topic": {
                "Type": "AWS::SNS::Topic",
                "Properties": {"DisplayName": {"Fn::Join": ["-", ["rhi", {"Ref": "AWS::Region"}]]}},
            },
            "Policy": {
                "Type": "AWS::IAM::Policy",
                "Properties": {
                    "PolicyName": {"Fn::Sub": "rhi-${AWS::Region}"},
                    "PolicyDocument": {"Version": "2012-10-17", "Statement": [statement]},
                    "Roles": [{"Fn::GetStackOutput": {"StackName": "Network", "OutputName": "RoleName"}}],
                },
            },
            "Rule": {"Type": "AWS::ElasticLoadBalancingV2::ListenerRule", "Properties": rule},
        },
        "Outputs": {"TopicArn": {"Value": {"Ref": "Topic"}, "Export": {"Name": "Stage:TopicArn"}}},
    }


def setting(*keys: str | int, value: Any) -> Callable[[dict[str, Any]], None]:
    """A change that writes `value` at the keys of a template."""

    def change(template: dict[str, Any]) -> None:
        at: Any = template
        for key in keys[:-1]:
            at = at[key]
        at[keys[-1]] = value

    return change


STATEMENT = ("Resources", "Policy", "Properties", "PolicyDocument", "Statement", 0)
EXPORT_NAME = ("Outputs", "TopicArn", "Export", "Name")
LISTENER = ("Resources", "Rule", "Properties", "ListenerArn")


@pytest.mark.parametrize(
    ("change", "place"),
    [
        pytest.param(
            setting("Conditions", value={"Enabled": {"Fn::Equals": ["a", "a"]}}),
            "Conditions",
            id="a Conditions section",
        ),
        pytest.param(
            setting("Resources", "Topic", "Condition", value="Enabled"), "Resources/Topic", id="on a resource"
        ),
        pytest.param(
            setting("Outputs", "TopicArn", "Condition", value="Enabled"), "Outputs/TopicArn", id="on an output"
        ),
        pytest.param(
            setting(*STATEMENT, "Resource", value={"Fn::If": ["Enabled", {"Ref": "Topic"}, "*"]}),
            "Resources/Policy",
            id="an Fn::If nested in a property",
        ),
        pytest.param(
            setting(*EXPORT_NAME, value={"Fn::Sub": "${AWS::Region}:TopicArn"}),
            "Outputs/TopicArn",
            id="an export name by substitution",
        ),
        pytest.param(
            setting(*EXPORT_NAME, value="{{resolve:ssm:/example/export}}"),
            "Outputs/TopicArn",
            id="an export name by dynamic reference",
        ),
        pytest.param(
            setting(*LISTENER, value={"Fn::ImportValue": {"Fn::Sub": "${AWS::Region}:Listener"}}),
            "Resources/Rule",
            id="an import name by substitution",
        ),
        pytest.param(
            setting(*LISTENER, value={"Fn::ImportValue": "{{resolve:ssm:/example/listener}}"}),
            "Resources/Rule",
            id="an import name by dynamic reference",
        ),
    ],
)
def test_refuses_each_shape_the_policy_tests_do_not_read(change: Callable[[dict[str, Any]], None], place: str) -> None:
    templates = {PATH: literal_template(), OTHER: literal_template()}
    assert shapes(templates) == []
    change(templates[PATH])
    assert shapes(templates) == [(PATH, place, SHAPE)]
