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
from fnmatch import fnmatchcase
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
# What stands for the deploying partition, region and account where a statement names them.
PSEUDO = {"AWS::Partition": "aws", "AWS::Region": "region", "AWS::AccountId": "123456789012"}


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


def text(value: Any, names: dict[str, str]) -> str:
    """A resource of a statement as IAM would read it in the deploying account: a pseudo parameter
    by what stands for it, a document of `names` by its name, anything else by a word that no
    document's ARN holds."""
    if isinstance(value, str):
        return value
    ((function, argument),) = value.items()
    if function == "Fn::Join":
        return argument[0].join(text(part, names) for part in argument[1])
    if function == "Fn::Sub" and isinstance(argument, str):
        return re.sub(r"\$\{([^}]+)\}", lambda found: text({"Ref": found[1]}, names), argument)
    if function == "Ref":
        return PSEUDO.get(argument) or names.get(argument) or "{other}"
    return "{other}"


def statements(value: Any) -> Iterator[dict[str, Any]]:
    """Every policy statement anywhere in a template: in a policy, in a role, on a resource."""
    if isinstance(value, dict):
        if "Effect" in value:
            yield value
        value = list(value.values())
    if isinstance(value, list):
        for inner in value:
            yield from statements(inner)


def covers(statement: dict[str, Any], key: str, wanted: str, names: dict[str, str]) -> bool:
    """Whether what the statement gives as `key`, `Action` or `Resource`, takes in `wanted`: by a
    pattern, by a `Not` form that leaves it out of what it excludes, or by giving neither."""

    def named(patterns: Any) -> bool:
        listed = patterns if isinstance(patterns, list) else [patterns]
        return any(fnmatchcase(wanted.lower(), text(pattern, names).lower()) for pattern in listed)

    if "Not" + key in statement:
        return not named(statement["Not" + key])
    return key not in statement or named(statement[key])


def may_send(templates: dict[str, dict[str, Any]], name: str) -> list[tuple[str, dict[str, Any]]]:
    """The statements that allow `ssm:SendCommand` on the document `name` of the deploying account,
    each with its template's path."""
    arn = f"arn:aws:ssm:region:123456789012:document/{name}"
    found = []
    for path, template in templates.items():
        resources = template.get("Resources", {})
        names = {key: r["Properties"]["Name"] for key, r in resources.items() if r["Type"] == DOCUMENT}
        found += [
            (path, statement)
            for statement in statements(resources)
            if statement["Effect"] == "Allow"
            and covers(statement, "Action", SEND, names)
            and covers(statement, "Resource", arn, names)
        ]
    return found


def test_no_statement_of_the_app_allows_sending_the_document(templates: dict[str, dict[str, Any]]) -> None:
    from rhi.hosts.enrolment import DOCUMENT_NAME

    # The reading finds a grant that is there: the spikes' role may send the pools' contract check.
    assert may_send(templates, "rhi-engine-contract")
    assert may_send(templates, DOCUMENT_NAME) == []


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
