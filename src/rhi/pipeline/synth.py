"""The pipeline's synth step (system design, section 8.2, step 2).

The synth step is the one place that knows the real configuration. In this order, it:

1. installs a pinned uv and the CDK CLI of `package-lock.json`;
2. runs `uv sync --locked`;
3. puts the folders of pytest's import path in PYTHONPATH, for every command that follows;
4. fetches the configuration from SSM into the file RHI_CONFIG_FILE names
   (`scripts/pipeline/fetch_config.py`);
5. runs the leak check: no value of a private key of that configuration is in the source tree
   (`scripts/pipeline/leak_check.py`; section 10);
6. synthesizes with lookups off, from that file (`RHI_CONFIG=file`), bundling the functions;
7. runs the tests of `tests/synth` and `tests/policy`, with four workers; they read the example
   configuration whatever the environment.

**The template and policy tests only.** The step runs the tests of two folders: `tests/synth`, the
assertions over the synthesized templates, and `tests/policy`, the security invariants (section
8.4, control 2). They are checked again here, in CodeBuild, on the exact commit the pipeline
deploys. The rest of the suite (`tests/unit`, the tools' tests, `tests/replay` and the others) is
not run here: it gates the merge in CI. The ruleset requires CI's `required` on a branch that is
up to date with `main`, so the tree that lands is one on which the whole suite passed, and the
whole suite here would repeat CI's `tests` job.

**The fetched file is outside the source tree.** The source the pipeline hands CodeBuild has no
`.git`, so the leak check cannot tell an untracked file from a tracked one, and would find a file
written in the checkout. RHI_CONFIG_FILE names a file in the build's temporary directory instead.

**A git work tree for the tests.** For the same reason a test that reads the tree through git
would find no work tree. None of the two folders does today; those of the rest of the suite that
do (the hygiene scan of the repository, for one) run in CI. Before the tests the step still makes
the checkout a work tree, with no commit: git then lists every file of the source as untracked,
and leaves out what `.gitignore` names, which is what the build added.

**The import path.** The project is not installed, so a script sees only its own folder. A
command of the step exports PYTHONPATH for those after it: the folders `pyproject.toml` puts on
pytest's import path, as `app.py` puts them on its own path. They are relative to the checkout,
the folder every command of the step runs in. The command reads the list when the build runs, so
its text is the same whatever the list holds. The variable is not in the project's environment:
the step runs before the self-update, and CDK Pipelines puts a hash of such a project in its
action's configuration. With the variable there, an edit of the list changed the pipeline, and
the merge that carried it restarted its execution (section 8.2, step 3).

**Four workers, on the large host.** Run one at a time, the whole suite took most of the step's
time and outgrew the memory of CodeBuild's small host. The step's project runs on the large one
(8 vCPUs, 15 GB), and pytest runs four workers, each test file on one of them: the two folders
keep both. The workers are on the command line, not in PYTEST_ADDOPTS, which every pytest a test
starts would inherit. The other projects of the pipeline keep the small host.

**The role** may read the parameters under the configuration prefix and nothing else of SSM, and
no secret: `tests/policy/test_pipeline.py` holds it to that.

The step is a step, not a construct: CDK Pipelines creates its project and role inside the
pipeline construct of `rhi.pipeline.stack`, whose acknowledgement file covers them.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import pipelines

from rhi import config

# The uv the step installs: the one CI pins (`.github/workflows/ci.yml`).
UV_VERSION = "0.11.28"
# The file the configuration is fetched into: in the build's temporary directory, outside the
# checkout, which CodeBuild places under its own source folder.
CONFIG_FILE = "/tmp/rhi-config.toml"

# Prints the folders of pytest's import path, joined as PYTHONPATH wants them. It runs in the
# checkout, when the build runs: its text names no folder of the list.
PRINT_IMPORT_PATH = (
    'import tomllib; settings = tomllib.load(open("pyproject.toml", "rb"))["tool"]["pytest"]["ini_options"]; '
    'print(":".join(settings["pythonpath"]))'
)

INSTALL_COMMANDS = [f"python3 -m pip install uv=={UV_VERSION}", "npm ci --ignore-scripts"]
COMMANDS = [
    "uv sync --locked",
    # The assignment first, on its own: it fails the build when the list cannot be read, which
    # `export NAME="$(...)"` would not. The build specification's commands share one shell, so the
    # export holds for those below.
    f"PYTHONPATH=\"$(uv run --locked python -c '{PRINT_IMPORT_PATH}')\" && export PYTHONPATH",
    "uv run --locked python scripts/pipeline/fetch_config.py",
    "uv run --locked python scripts/pipeline/leak_check.py",
    "RHI_CONFIG=file node_modules/.bin/cdk synth --lookups=false",
    "git init --quiet",
    # The template and policy tests only: the rest of the suite gated the merge, in CI.
    "uv run --locked pytest -n 4 --dist loadfile tests/synth tests/policy",
]


def import_path(pyproject: Path = config.REPO_ROOT / "pyproject.toml") -> list[str]:
    """The folders `pyproject.toml` puts on pytest's import path, relative to the repository root."""
    settings = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return list(settings["tool"]["pytest"]["ini_options"]["pythonpath"])


def config_reader(scope: cdk.Stack) -> iam.PolicyStatement:
    """The one read the step makes of SSM: every parameter under the configuration prefix, which is
    what the `ssm` source asks for, by path."""
    prefix = config.SSM_PREFIX.strip("/")
    parameters = f"arn:{scope.partition}:ssm:{scope.region}:{scope.account}:parameter/{prefix}"
    return iam.PolicyStatement(actions=["ssm:GetParametersByPath"], resources=[parameters, f"{parameters}/*"])


def synth_step(scope: cdk.Stack, source: pipelines.IFileSetProducer) -> pipelines.CodeBuildStep:
    """The synth step of the pipeline of `scope`, on `source`."""
    return pipelines.CodeBuildStep(
        "Synth",
        input=source,
        install_commands=INSTALL_COMMANDS,
        commands=COMMANDS,
        env={"RHI_CONFIG_FILE": CONFIG_FILE},
        build_environment=codebuild.BuildEnvironment(compute_type=codebuild.ComputeType.LARGE),
        role_policy_statements=[config_reader(scope)],
    )
