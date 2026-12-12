"""The log groups the admin's export reads for a student's hosts lines (`rhi_admin.privacy`; agent
hosts design, section 6.6): the hosts API's, the sweeper's and the host issuer's, by the fixed
names the export holds, are those of the synthesized hosts stack, unparked and parked.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config
from rhi_admin import privacy

if TYPE_CHECKING:
    from types import ModuleType

REPO = Path(__file__).resolve().parents[2]
HOSTS = "Rhi-Hosts"


def hosts_template(outdir: Path, *, parked: bool) -> dict[str, Any]:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(outdir), context=context, analytics_reporting=False)
    configuration = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=parked)
    stage = EndpointStage(app, "Rhi", config=configuration)
    stacks = app.synth().get_nested_assembly(stage.artifact_id).stacks
    (template,) = [stack.template for stack in stacks if stack.stack_name == HOSTS]
    return template


@pytest.fixture(scope="module")
def templates(app_module: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[bool, dict[str, Any]]:
    return {parked: hosts_template(tmp_path_factory.mktemp("cdk.out"), parked=parked) for parked in (False, True)}


def log_group_names(template: dict[str, Any]) -> dict[str, str]:
    """Each log group's name, by its logical ID."""
    return {
        logical_id: resource["Properties"]["LogGroupName"]
        for logical_id, resource in template["Resources"].items()
        if resource["Type"] == "AWS::Logs::LogGroup"
    }


@pytest.mark.parametrize("parked", [False, True], ids=["unparked", "parked"])
def test_the_export_names_the_hosts_functions_log_groups(templates: dict[bool, dict[str, Any]], parked: bool) -> None:
    from rhi.hosts import api, issuer, sweeper

    # The handler of each function whose log group the export reads, by the export's word for it.
    handlers = {"hosts_api": api.HANDLER, "sweeper": sweeper.HANDLER, "host_issuer": issuer.HANDLER}
    template = templates[parked]
    names = log_group_names(template)
    exported = dict(privacy.HOSTS_LOG_GROUPS)
    assert set(exported) == set(handlers) and set(exported.values()) <= set(names.values())
    if parked:
        return
    # Unparked, each is the log group of the function the export's word names.
    for source, handler in handlers.items():
        (function,) = [
            resource["Properties"]
            for resource in template["Resources"].values()
            if resource["Type"] == "AWS::Lambda::Function" and resource["Properties"]["Handler"] == handler
        ]
        assert names[function["LoggingConfig"]["LogGroup"]["Ref"]] == exported[source]
