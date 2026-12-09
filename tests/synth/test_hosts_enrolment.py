"""The enrolment document of the hosts stack (`rhi.hosts.enrolment`; agent hosts design, sections
4.3, 5.1 and 8.5): one Command document, `rhi-host-enrol`, with no parameter, whose one step runs
the enrolment program as ubuntu with the endpoint's address and nothing else; no role of the app
may send it; and a parked stage holds none.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from itertools import chain, product, zip_longest
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
DOCUMENT = "AWS::SSM::Document"
SEND = "ssm:SendCommand"
# The step's line for the example configuration, whose domain is example.com.
LINE = "sudo -H -u ubuntu /usr/local/bin/rhi-host-enrol https://example.com"
# What a template leaves to the deployment, which may be any text, and what stands for the
# deploying partition, region and account where a statement names them. `AWS::NoValue` leaves a
# value out: it stands for a text that no pattern is and that no pattern takes in.
ANYTHING = "\0"
PSEUDO = {"AWS::Partition": "aws", "AWS::Region": "region", "AWS::AccountId": "123456789012", "AWS::NoValue": "\1"}


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    stack = stage.hosts  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / stack.template_file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


def documents(template: dict[str, Any]) -> list[dict[str, Any]]:
    return [r["Properties"] for r in template["Resources"].values() if r["Type"] == DOCUMENT]


def test_one_command_document_runs_the_program_as_ubuntu_with_the_endpoint_s_address(hosts: dict[str, Any]) -> None:
    from rhi.hosts.enrolment import DOCUMENT_NAME, TIMEOUT_SECONDS

    (document,) = [d for d in documents(hosts) if d["DocumentType"] == "Command"]
    assert document["Name"] == DOCUMENT_NAME == "rhi-host-enrol"
    # A change to the content is a new version of the same document.
    assert document["UpdateMethod"] == "NewVersion"

    content = document["Content"]
    assert "parameters" not in content
    # Nothing of the content is filled in by whoever sends it: no `{{ name }}` anywhere in it.
    assert "{{" not in json.dumps(content)
    (step,) = content["mainSteps"]
    assert step["action"] == "aws:runShellScript"
    assert set(step["inputs"]) == {"runCommand", "timeoutSeconds"}
    # One line, and so one command: the program, as ubuntu with ubuntu's home (`-H`), and the address.
    assert step["inputs"]["runCommand"] == [LINE]
    # The plugin's input `timeoutSeconds` is a string of decimal digits, not a number.
    timeout = step["inputs"]["timeoutSeconds"]
    assert isinstance(timeout, str)
    assert timeout.isdigit()
    assert int(timeout) == TIMEOUT_SECONDS > 0


def test_the_address_is_one_argument_whatever_the_domain_holds() -> None:
    from rhi.hosts.enrolment import command, content

    assert command("example.com") == LINE
    # A change of the domain is a change of the content, hence a new version.
    assert content("other.example.com") != content("example.com")
    # A domain the shell would split, expand or end the command at: the fixed words stay as they
    # are, and a shell that reads the rest hands on the whole address as one argument.
    odd = "a b;c$(id)`id`'d\"*\n&e"
    fixed, program, rest = command(odd).partition("/usr/local/bin/rhi-host-enrol ")
    assert (fixed, program) == ("sudo -H -u ubuntu ", "/usr/local/bin/rhi-host-enrol ")
    read = subprocess.run(["sh", "-c", f"printf '%s\\0' {rest}"], capture_output=True, check=True)
    assert read.stdout == f"https://{odd}\0".encode()


def readings(value: Any, template: dict[str, Any]) -> set[str]:
    """Every text `value` may be once `template` is deployed, whatever is chosen at deployment: a
    function this reading follows by each text it may give, both branches of a condition, a
    document by its name, a pseudo parameter by what stands for it, and anything else (a parameter,
    an attribute, an import, another function) by `ANYTHING`."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return set().union(*(readings(inner, template) for inner in value))
    if not isinstance(value, dict) or len(value) != 1:
        return {ANYTHING}
    ((function, argument),) = value.items()
    if function == "Ref":
        resource = template.get("Resources", {}).get(argument, {})
        if resource.get("Type") == DOCUMENT:
            return readings(resource["Properties"].get("Name", ANYTHING), template)
        return {PSEUDO.get(argument, ANYTHING)}
    if function == "Fn::If":
        return readings(argument[1:], template)
    if function == "Fn::Select" and isinstance(argument[1], list):
        return readings(argument[1], template)
    if function == "Fn::Join" and isinstance(argument[1], list):
        return {argument[0].join(parts) for parts in product(*(readings(part, template) for part in argument[1]))}
    if function == "Fn::Sub":
        string, own = argument if isinstance(argument, list) else (argument, {})
        # Every second piece is the name of a variable: one of the function's own, an attribute, or
        # what `Ref` reads. `${!name}` is the text `${name}`, which no ARN holds.
        pieces = re.split(r"\$\{([^!}][^}]*)\}", string)
        variables = [
            readings(own.get(name, {"Fn::GetAtt": name} if "." in name else {"Ref": name}), template)
            for name in pieces[1::2]
        ]
        texts = [{text} for text in pieces[::2]]
        each = chain.from_iterable(zip_longest(texts, variables, fillvalue={""}))
        return {"".join(chosen) for chosen in product(*each)}
    return {ANYTHING}


def matches(wanted: str, pattern: str, *, surely: bool = False) -> bool:
    """Whether `pattern` takes in `wanted` as IAM reads a pattern: `*` is any text, `?` any one
    character, and case does not count. What may be anything takes in any text, unless the match
    must hold `surely`, whatever the deployment makes of it."""
    wild = {"*": ".*", "?": "."} | ({} if surely else {ANYTHING: ".*"})
    expression = "".join(wild.get(character, re.escape(character)) for character in pattern)
    return re.fullmatch(expression, wanted, re.IGNORECASE | re.DOTALL) is not None


def statements(value: Any) -> Iterator[dict[str, Any]]:
    """Every policy statement anywhere in a template: in a policy, in a role, on a resource, under
    a condition."""
    if isinstance(value, dict):
        if "Effect" in value:
            yield value
        value = list(value.values())
    if isinstance(value, list):
        for inner in value:
            yield from statements(inner)


def covers(statement: dict[str, Any], key: str, wanted: str, template: dict[str, Any]) -> bool:
    """Whether what the statement gives as `key`, `Action` or `Resource`, may take in `wanted` once
    deployed: by one reading of a pattern, by a `Not` form that does not surely exclude it, or by
    giving neither."""
    if "Not" + key in statement:
        excluded = statement["Not" + key]
        each = [readings(pattern, template) for pattern in (excluded if isinstance(excluded, list) else [excluded])]
        return not any(len(only) == 1 and matches(wanted, *only, surely=True) for only in each)
    return key not in statement or any(matches(wanted, pattern) for pattern in readings(statement[key], template))


def may_send(templates: dict[str, dict[str, Any]], name: str) -> list[tuple[str, dict[str, Any]]]:
    """The statements that may allow `ssm:SendCommand` on the document `name` of the deploying
    account, each with its template's path."""
    arn = f"arn:aws:ssm:region:123456789012:document/{name}"
    return [
        (path, statement)
        for path, template in templates.items()
        for statement in statements(template.get("Resources", {}))
        if covers(statement, "Effect", "Allow", template)
        and covers(statement, "Action", SEND, template)
        and covers(statement, "Resource", arn, template)
    ]


def test_no_statement_of_the_app_allows_sending_the_document(templates: dict[str, dict[str, Any]]) -> None:
    from rhi.hosts.enrolment import DOCUMENT_NAME

    # The reading finds a grant that is there: the spikes' role may send the pools' contract check.
    assert may_send(templates, "rhi-engine-contract")
    assert may_send(templates, DOCUMENT_NAME) == []


def policy(**statement: Any) -> dict[str, dict[str, Any]]:
    """The templates of an app whose one stack holds the enrolment document and a policy of the
    one statement given."""
    document = {"Type": DOCUMENT, "Properties": {"Name": "rhi-host-enrol"}}
    held = {"Type": "AWS::IAM::Policy", "Properties": {"PolicyDocument": {"Statement": [statement]}}}
    return {"Probe.template.json": {"Resources": {"Enrolment": document, "Policy": held}}}


# The ARN of a document as a template writes it, and the two documents the statements below name.
PREFIX = "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:document/"
ENROL, CONTRACT = {"Fn::Sub": PREFIX + "rhi-host-enrol"}, {"Fn::Sub": PREFIX + "rhi-engine-contract"}
ALLOW = {"Effect": "Allow", "Action": SEND}


@pytest.mark.parametrize(
    "statement",
    [
        ALLOW | {"Resource": ENROL},
        ALLOW | {"Resource": {"Fn::Sub": [PREFIX + "${Name}", {"Name": "rhi-host-enrol"}]}},
        ALLOW | {"Resource": {"Fn::If": ["Off", CONTRACT, ENROL]}},
        ALLOW | {"Resource": [CONTRACT, {"Fn::Select": [1, [CONTRACT, ENROL]]}]},
        ALLOW | {"Resource": {"Fn::Join": ["", ["arn:aws:ssm:*:*:document/", {"Ref": "Enrolment"}]]}},
        ALLOW | {"Resource": {"Fn::Sub": PREFIX + "${Enrolment}"}},
        ALLOW | {"Resource": {"Fn::Sub": PREFIX + "rhi-${Chosen}"}},
        ALLOW | {"Resource": {"Fn::ImportValue": "elsewhere"}},
        ALLOW | {"NotResource": {"Fn::If": ["Off", ENROL, CONTRACT]}},
        ALLOW | {"NotResource": {"Fn::Sub": PREFIX + "rhi-${Chosen}"}},
        {"Effect": "Allow", "Action": {"Fn::If": ["Off", "s3:GetObject", "ssm:Send*"]}, "Resource": "*"},
        {"Effect": {"Fn::If": ["Off", "Deny", "Allow"]}, "NotAction": "s3:*", "Resource": ENROL},
        {"Fn::If": ["Off", {"Ref": "AWS::NoValue"}, ALLOW | {"Resource": ENROL}]},
    ],
)
def test_a_grant_is_found_however_the_template_composes_it(statement: dict[str, Any]) -> None:
    assert may_send(policy(**statement), "rhi-host-enrol")


@pytest.mark.parametrize(
    "statement",
    [
        ALLOW | {"Resource": {"Fn::Sub": [PREFIX + "${Name}", {"Name": "rhi-engine-contract"}]}},
        ALLOW | {"Resource": {"Fn::If": ["Off", CONTRACT, {"Ref": "AWS::NoValue"}]}},
        ALLOW | {"Resource": {"Fn::Sub": "arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:instance/*"}},
        ALLOW | {"NotResource": [CONTRACT, ENROL]},
        {"Effect": "Deny", "Action": SEND, "Resource": ENROL},
        {"Effect": "Allow", "Action": "ssm:StartSession", "Resource": ENROL},
    ],
)
def test_a_grant_on_something_else_is_not_one_on_the_document(statement: dict[str, Any]) -> None:
    assert may_send(policy(**statement), "rhi-host-enrol") == []


def test_parked_holds_no_document(app_module: ModuleType, tmp_path: Path) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    assert stage.hosts.enrolment is None
    stacks = {stack.stack_name: stack.template for stack in app.synth().get_nested_assembly(stage.artifact_id).stacks}
    assert documents(stacks["Rhi-Hosts"]) == []
