"""What spike S13 adds to the fixture (agent hosts design, sections 6.2 and 12): the connect role,
trusted by the deploying account alone, with its three statements and nothing else, the Session
document `rhi-host-ssh` with its port fixed, and neither in a parked stage (section 8.5).

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
ACKNOWLEDGED = REPO / "tests" / "policy" / "acknowledged" / "hosts_connect.toml"
ROLE_PATH = "/rhi/hosts-connect/"
ROLE = "AWS::IAM::Role"
POLICY = "AWS::IAM::Policy"
DOCUMENT = "AWS::SSM::Document"
START_SESSION = "ssm:StartSession"
OPEN_DATA_CHANNEL = "ssmmessages:OpenDataChannel"
# The deploying account and region, as `text` writes the pseudo parameters.
HERE = "${AWS::Region}:${AWS::AccountId}"


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r.get("Properties", {}) for name, r in template.get("Resources", {}).items() if r["Type"] == kind}


def text(value: Any) -> str:
    """A value of the template as `Fn::Sub` would write it."""
    if isinstance(value, str):
        return value
    ((function, argument),) = value.items()
    if function == "Fn::Join":
        return argument[0].join(text(part) for part in argument[1])
    assert function == "Ref", value
    return "${" + argument + "}"


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    stack = stage.hosts  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / stack.template_file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


@pytest.fixture(scope="module")
def role(hosts: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The connect role, the stack's one role under its path, by its logical ID."""
    ((name, properties),) = [(n, p) for n, p in of_type(hosts, ROLE).items() if p.get("Path") == ROLE_PATH]
    return name, properties


@pytest.fixture(scope="module")
def statements(hosts: dict[str, Any], role: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The statements of the one policy that names the role, each of which allows one action."""
    name, _ = role
    (policy,) = [p for p in of_type(hosts, POLICY).values() if {"Ref": name} in p["Roles"]]
    assert policy["Roles"] == [{"Ref": name}]
    found = policy["PolicyDocument"]["Statement"]
    assert all(s["Effect"] == "Allow" and isinstance(s["Action"], str) for s in found)
    return found


def test_the_role_trusts_the_deploying_account_alone_for_an_hour_at_most(role: tuple[str, dict[str, Any]]) -> None:
    _, properties = role
    (trust,) = properties["AssumeRolePolicyDocument"]["Statement"]
    assert set(trust) == {"Effect", "Action", "Principal"}
    assert (trust["Effect"], trust["Action"]) == ("Allow", "sts:AssumeRole")
    assert list(trust["Principal"]) == ["AWS"]
    assert text(trust["Principal"]["AWS"]) == "arn:${AWS::Partition}:iam::${AWS::AccountId}:root"
    assert properties["MaxSessionDuration"] == 3600
    assert "ManagedPolicyArns" not in properties
    assert "Policies" not in properties


def test_the_role_holds_three_statements_of_two_actions_and_no_bare_wildcard(statements: list[dict[str, Any]]) -> None:
    assert sorted(s["Action"] for s in statements) == [START_SESSION, START_SESSION, OPEN_DATA_CHANNEL]
    for statement in statements:
        assert set(statement) <= {"Effect", "Action", "Resource", "Condition"}
        assert "*" not in [text(resource) for resource in as_list(statement["Resource"])]
    # No action is granted on every resource, so the module's file lists none.
    assert set(tomllib.loads(ACKNOWLEDGED.read_text(encoding="utf-8"))) == {"nag"}


def test_a_session_starts_on_a_tagged_host_with_either_ssh_document(statements: list[dict[str, Any]]) -> None:
    starts = {
        frozenset(text(r) for r in as_list(s["Resource"])): s.get("Condition")
        for s in statements
        if s["Action"] == START_SESSION
    }
    assert starts == {
        # The tag's condition alone: none on the document check, under any operator.
        frozenset({f"arn:${{AWS::Partition}}:ec2:{HERE}:instance/*"}): {"Null": {"ssm:resourceTag/rhi-host": "false"}},
        # AWS's document, whose ARN holds no account, and the stack's: no condition on a document.
        frozenset(
            {
                "arn:${AWS::Partition}:ssm:${AWS::Region}::document/AWS-StartSSHSession",
                f"arn:${{AWS::Partition}}:ssm:{HERE}:document/rhi-host-ssh",
            }
        ): None,
    }


def test_no_statement_checks_the_document_or_names_the_default_shell(statements: list[dict[str, Any]]) -> None:
    for statement in statements:
        keys = {key for operator in statement.get("Condition", {}).values() for key in operator}
        assert "ssm:SessionDocumentAccessCheck" not in keys
        assert "SSM-SessionManagerRunShell" not in json.dumps(statement.get("Condition", {}))
        assert not any("SSM-SessionManagerRunShell" in text(r) for r in as_list(statement["Resource"]))


def test_the_data_channel_opens_on_the_callers_own_sessions(statements: list[dict[str, Any]]) -> None:
    (opening,) = [s for s in statements if s["Action"] == OPEN_DATA_CHANNEL]
    assert text(opening["Resource"]) == f"arn:${{AWS::Partition}}:ssm:{HERE}:session/*"
    assert opening["Condition"] == {"StringEquals": {"ssm:resourceTag/aws:ssmmessages:session-id": "${aws:userid}"}}


def test_the_document_is_a_port_session_to_port_22_with_no_parameter(hosts: dict[str, Any]) -> None:
    # The stack's one Session document: the enrolment document beside it is of type Command.
    (document,) = [p for p in of_type(hosts, DOCUMENT).values() if p["DocumentType"] == "Session"]
    assert document["Name"] == "rhi-host-ssh"
    assert document["UpdateMethod"] == "NewVersion"
    assert document.get("DocumentFormat", "JSON") == "JSON"
    content = document["Content"]
    assert content["sessionType"] == "Port"
    assert content["properties"] == {"portNumber": "22"}
    assert "parameters" not in content
    # Nothing of the content is filled in by a caller: no `{{ name }}` anywhere in it.
    assert "{{" not in json.dumps(content)


def test_parked_holds_neither(app_module: ModuleType, tmp_path: Path) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    assert stage.hosts.connect is None
    stacks = {stack.stack_name: stack.template for stack in app.synth().get_nested_assembly(stage.artifact_id).stacks}
    built = stacks["Rhi-Hosts"]
    assert [name for name, p in of_type(built, ROLE).items() if p.get("Path") == ROLE_PATH] == []
    assert [name for name, p in of_type(built, DOCUMENT).items() if p.get("DocumentType") == "Session"] == []
