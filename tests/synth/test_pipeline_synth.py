"""The pipeline's synth step (src/rhi/pipeline/synth.py; system design, section 8.2, step 2): its
commands in order, the fetched configuration outside the source tree, the large host and the four
workers of the tests, the two folders whose tests it runs, the import path the step sets when the
build runs, and a role that reads the configuration's parameters and nothing else of SSM."""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import subprocess
import tomllib
from pathlib import PurePosixPath
from typing import Any

import pytest

from rhi import config

PIPELINE_TEMPLATE = "RhiPipeline.template.json"

# The step's commands, in the order they must run: each pattern matches one command.
IN_ORDER = [
    ("a pinned uv", r"python3 -m pip install uv==\d+\.\d+\.\d+"),
    ("the CDK CLI of the npm lock file", r"npm ci( .*)?"),
    ("the locked environment", r"uv sync --locked"),
    ("the import path", r'PYTHONPATH="\$\(.*\)" && export PYTHONPATH'),
    ("the configuration fetch", r"uv run --locked python scripts/pipeline/fetch_config\.py"),
    ("the leak check", r"uv run --locked python scripts/pipeline/leak_check\.py"),
    ("synthesis from the fetched file", r"RHI_CONFIG=file node_modules/\.bin/cdk synth --lookups=false"),
    ("a git work tree for the tests", r"git init( .*)?"),
    ("the tests", r"uv run --locked pytest( .*)?"),
]
# The tests' command up to the paths it names: pytest with four workers, each test file on one.
PYTEST_WITH_FOUR_WORKERS = ["uv", "run", "--locked", "pytest", "-n", "4", "--dist", "loadfile"]
# The folders whose tests the step runs: the template assertions and the policy invariants. The
# rest of the suite gates the merge in CI.
TEST_FOLDERS = {"tests/synth", "tests/policy"}
# Where CodeBuild checks the source out.
CODEBUILD_SOURCES = PurePosixPath("/codebuild")


def synth_project(templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The properties of the project the pipeline's synth action runs."""
    resources = templates[PIPELINE_TEMPLATE]["Resources"]
    (pipeline,) = [r["Properties"] for r in resources.values() if r["Type"] == "AWS::CodePipeline::Pipeline"]
    (build,) = [stage for stage in pipeline["Stages"] if stage["Name"] == "Build"]
    # The stage Build holds the mirror's step too, before the synthesis.
    (synth,) = [action for action in build["Actions"] if action["Name"] == "Synth"]
    return resources[synth["Configuration"]["ProjectName"]["Ref"]]["Properties"]


def environment_of(project: dict[str, Any]) -> dict[str, str]:
    return {variable["Name"]: variable["Value"] for variable in project["Environment"]["EnvironmentVariables"]}


def test_the_commands_run_in_order(templates: dict[str, dict[str, Any]]) -> None:
    phases = json.loads(synth_project(templates)["Source"]["BuildSpec"])["phases"]
    commands = [command for phase in ("install", "build") for command in phases[phase]["commands"]]
    at = {
        what: [index for index, command in enumerate(commands) if re.fullmatch(pattern, command)]
        for what, pattern in IN_ORDER
    }
    assert all(len(found) == 1 for found in at.values()), at
    order = [found[0] for found in at.values()]
    assert order == sorted(order), commands
    # Every command but the install runs in the build phase, after the install.
    assert phases["install"]["commands"] == commands[: order[2]]


def test_the_fetched_file_is_outside_the_source_tree(templates: dict[str, dict[str, Any]]) -> None:
    project = synth_project(templates)
    named = PurePosixPath(environment_of(project)["RHI_CONFIG_FILE"])
    assert named.is_absolute()
    assert ".." not in named.parts
    assert not named.is_relative_to(CODEBUILD_SOURCES)
    # No command names another file, or another source, than the step's.
    commands = json.loads(project["Source"]["BuildSpec"])["phases"]["build"]["commands"]
    assert not any("RHI_CONFIG_FILE" in command for command in commands)


def build_commands(project: dict[str, Any]) -> list[str]:
    return json.loads(project["Source"]["BuildSpec"])["phases"]["build"]["commands"]


def refuse_an_import_path_in_the_environment(project: dict[str, Any]) -> None:
    # CDK Pipelines hashes the project into the pipeline: there, an edit of pytest's list changes it.
    assert "PYTHONPATH" not in environment_of(project)


def test_the_synth_project_alone_runs_on_the_large_host(templates: dict[str, dict[str, Any]]) -> None:
    assert synth_project(templates)["Environment"]["ComputeType"] == "BUILD_GENERAL1_LARGE"
    hosts = [
        resource["Properties"]["Environment"]["ComputeType"]
        for resource in templates[PIPELINE_TEMPLATE]["Resources"].values()
        if resource["Type"] == "AWS::CodeBuild::Project"
    ]
    assert sorted(hosts) == ["BUILD_GENERAL1_LARGE", *["BUILD_GENERAL1_SMALL"] * (len(hosts) - 1)]
    assert len(hosts) > 1


def pytest_arguments(project: dict[str, Any]) -> list[str]:
    """The words of the tests' command, the step's last, after pytest and its four workers."""
    words = shlex.split(build_commands(project)[-1])
    assert words[: len(PYTEST_WITH_FOUR_WORKERS)] == PYTEST_WITH_FOUR_WORKERS
    return words[len(PYTEST_WITH_FOUR_WORKERS) :]


def test_the_tests_run_with_four_workers(templates: dict[str, dict[str, Any]]) -> None:
    project = synth_project(templates)
    # It refuses a command that does not start with pytest and its four workers.
    pytest_arguments(project)
    # On the command line only: every pytest a test starts would inherit the variable.
    assert "PYTEST_ADDOPTS" not in json.dumps(project)


def test_the_step_runs_the_template_and_policy_tests_only(templates: dict[str, dict[str, Any]]) -> None:
    # Nothing but the two folders, each once: no other path, and no option that selects or leaves
    # out tests.
    named = pytest_arguments(synth_project(templates))
    assert sorted(named) == sorted(TEST_FOLDERS)
    assert all((config.REPO_ROOT / folder).is_dir() for folder in TEST_FOLDERS)


def test_the_environment_holds_no_import_path(templates: dict[str, dict[str, Any]]) -> None:
    refuse_an_import_path_in_the_environment(synth_project(templates))


def test_an_import_path_in_the_environment_is_refused(templates: dict[str, dict[str, Any]]) -> None:
    project = copy.deepcopy(synth_project(templates))
    project["Environment"]["EnvironmentVariables"].append({"Name": "PYTHONPATH", "Type": "PLAINTEXT", "Value": "src"})
    with pytest.raises(AssertionError):
        refuse_an_import_path_in_the_environment(project)


def test_the_step_sets_pytests_import_path_when_the_build_runs(templates: dict[str, dict[str, Any]]) -> None:
    pyproject = tomllib.loads((config.REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    folders = pyproject["tool"]["pytest"]["ini_options"]["pythonpath"]
    [command] = [command for command in build_commands(synth_project(templates)) if "export PYTHONPATH" in command]
    # The step's own command, in the checkout, in a shell with no PYTHONPATH: what a command after
    # it inherits.
    shell = subprocess.run(
        ["sh", "-c", f"{command}\nsh -c 'printf %s \"$PYTHONPATH\"'"],
        cwd=config.REPO_ROOT,
        env={name: value for name, value in os.environ.items() if name != "PYTHONPATH"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert shell.stdout.split(":") == folders


def test_the_synth_role_reads_the_configuration_by_its_path(templates: dict[str, dict[str, Any]]) -> None:
    resources = templates[PIPELINE_TEMPLATE]["Resources"]
    role = synth_project(templates)["ServiceRole"]["Fn::GetAtt"][0]
    statements = [
        statement
        for policy in resources.values()
        if policy["Type"] == "AWS::IAM::Policy" and {"Ref": role} in policy["Properties"]["Roles"]
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
    ]
    (read,) = [statement for statement in statements if "ssm:" in json.dumps(statement["Action"])]
    assert read["Action"] == "ssm:GetParametersByPath"
    arns = ["".join(part if isinstance(part, str) else "<>" for part in r["Fn::Join"][1]) for r in read["Resource"]]
    assert arns == ["arn:<>:ssm:<>:<>:parameter/rhi/config", "arn:<>:ssm:<>:<>:parameter/rhi/config/*"]
    assert not any("secretsmanager:" in json.dumps(statement["Action"]) for statement in statements)
