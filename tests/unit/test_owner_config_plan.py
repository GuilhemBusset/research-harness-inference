"""The configuration module's plan of a writing to SSM, the writing it guards, and the pull of SSM's
configuration into a new file (src/rhi/owner_config.py), against a stand-in for SSM."""

from __future__ import annotations

import dataclasses
import json
import os
import stat
from pathlib import Path
from typing import Any

import boto3
import pytest

from rhi import config, owner_config

EXAMPLE = config.load({"RHI_CONFIG": "example"})
PREFIX = config.SSM_PREFIX
(MOCK,) = [pool for pool in EXAMPLE.pools if pool.engine == "mock"]
(GPU,) = [pool for pool in EXAMPLE.pools if pool.engine != "mock"]
# Other placeholders for the private keys, so that a test can tell the old value from the new.
OTHER_PRIVATE = {
    "domain": "example.org",
    "hosted_zone_id": "Z0EXAMPLE0OTHER0ZONE",
    "admin_email": "owner@example.org",
    "instructor_phone": "+15555550199",
    "login_client_id": "Iv1.1111example1111",
}
assert OTHER_PRIVATE.keys() == config.PRIVATE_KEYS


class SSM:
    """An SSM client, as far as the module uses one: parameters by name, read by path two to a
    page, and a record of what is put."""

    def __init__(self, loaded: config.Config | None = None) -> None:
        self.parameters: dict[str, str] = {}
        self.put: list[dict[str, Any]] = []
        if loaded is not None:
            config.write_ssm(loaded, self)
            self.put = []

    def get_parameters_by_path(self, **request: Any) -> dict[str, Any]:
        assert request["Path"] == PREFIX and request["Recursive"]
        names = sorted(self.parameters)
        start = int(request.get("NextToken", "0"))
        page: dict[str, Any] = {
            "Parameters": [{"Name": name, "Type": "String", "Value": self.parameters[name]} for name in names][
                start : start + 2
            ]
        }
        if start + 2 < len(names):
            page["NextToken"] = str(start + 2)
        return page

    def put_parameter(self, **request: Any) -> dict[str, Any]:
        self.put.append(request)
        self.parameters[request["Name"]] = request["Value"]
        return {"Version": 1}


class Zones:
    """An EC2 client for the zone check: a region of the example's zones, each offering every type."""

    def describe_availability_zones(self, **_request: Any) -> dict[str, Any]:
        return {"AvailabilityZones": [{"ZoneName": name} for name in EXAMPLE.zones or ()]}

    def describe_instance_type_offerings(self, **request: Any) -> dict[str, Any]:
        (asked,) = request["Filters"]
        kinds = asked["Values"]
        return {
            "InstanceTypeOfferings": [{"InstanceType": k, "Location": z} for z in EXAMPLE.zones or () for k in kinds]
        }


@pytest.fixture(autouse=True)
def _no_real_client(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_arguments: object, **_options: object) -> None:
        raise AssertionError("a test asked the SDK for a real client")

    monkeypatch.setattr(boto3, "client", refuse)


@dataclasses.dataclass
class Run:
    status: int
    lines: list[str]
    printed: str


def states(planned: Run) -> dict[str, str]:
    """Each parameter of the plan's lines, with its state."""
    return {
        line.split()[1].rstrip(":"): line.split()[0]
        for line in planned.lines
        if not line.startswith(("refused", "SSM"))
    }


def owner_file(tmp_path: Path, loaded: config.Config) -> Path:
    path = tmp_path / "owner.toml"
    path.unlink(missing_ok=True)
    config.write_file(loaded, path)
    return path


def run(capsys: pytest.CaptureFixture[str], ssm: SSM, *arguments: str) -> Run:
    status = owner_config.main(list(arguments), ssm, Zones())
    out, err = capsys.readouterr()
    return Run(status, out.splitlines(), out + err)


def test_a_file_older_than_ssm_is_refused_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # SSM: the GPU pool, its types allowed and itself the default. The file: the mock pool alone,
    # which derives the allowed types and the default pool from it.
    ssm = SSM(EXAMPLE)
    assert GPU.instance_types[0] in ssm.parameters[PREFIX + "allowed_instance_types"]
    assert ssm.parameters[PREFIX + "default_pool"] == GPU.name
    file = owner_file(
        tmp_path, dataclasses.replace(EXAMPLE, pools=(MOCK,), allowed_instance_types=None, default_pool=None)
    )

    planned = run(capsys, ssm, "plan", str(file))
    assert planned.status == 1
    planned_states = states(planned)
    assert planned_states[PREFIX + "allowed_instance_types"] == "changed"
    assert planned_states[PREFIX + "default_pool"] == "changed"
    assert planned_states[PREFIX + f"pools/{GPU.name}"] == "kept"
    assert any(line.startswith("refused:") for line in planned.lines)

    for accept in ([], ["--accept-changes"]):
        written = run(capsys, ssm, "write", str(file), *accept)
        assert written.status == 1
        assert ssm.put == []


def test_a_new_key_is_written_and_a_changed_one_only_when_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = owner_file(tmp_path, EXAMPLE)
    # SSM lacks one key the file gives: added, and written without --accept-changes.
    ssm = SSM(EXAMPLE)
    del ssm.parameters[PREFIX + "parked"]
    planned = run(capsys, ssm, "plan", str(file))
    assert planned.status == 0
    assert {name for name, state in states(planned).items() if state != "unchanged"} == {PREFIX + "parked"}
    assert f"added {PREFIX}parked" in planned.lines
    assert run(capsys, ssm, "write", str(file)).status == 0
    assert {"Name": PREFIX + "parked", "Value": "false", "Type": "String", "Overwrite": True} in ssm.put

    # The file changes a key SSM holds: refused without --accept-changes, written with it.
    file = owner_file(tmp_path, dataclasses.replace(EXAMPLE, gateway_tasks=EXAMPLE.gateway_tasks + 1))
    ssm = SSM(EXAMPLE)
    planned = run(capsys, ssm, "plan", str(file))
    assert planned.status == 0
    assert f"changed {PREFIX}gateway_tasks: {EXAMPLE.gateway_tasks} -> {EXAMPLE.gateway_tasks + 1}" in planned.lines
    refused = run(capsys, ssm, "write", str(file))
    assert refused.status == 1
    assert "gateway_tasks" in refused.printed
    assert ssm.put == []
    assert run(capsys, ssm, "write", str(file), "--accept-changes").status == 0
    assert ssm.parameters[PREFIX + "gateway_tasks"] == str(EXAMPLE.gateway_tasks + 1)


def test_any_other_text_is_a_change_shown_on_its_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = owner_file(tmp_path, EXAMPLE)
    # A text the ssm source reads to the same value is still replaced: a change, refused unasked.
    ssm = SSM(EXAMPLE)
    ssm.parameters[PREFIX + "parked"] = "False"
    planned = run(capsys, ssm, "plan", str(file))
    assert f"changed {PREFIX}parked: False -> false" in planned.lines
    assert run(capsys, ssm, "write", str(file)).status == 1
    assert ssm.put == []

    # A text of several lines stays on its line, its line breaks escaped.
    ssm = SSM(EXAMPLE)
    ssm.parameters[PREFIX + "allowed_instance_types"] = json.dumps(
        [*EXAMPLE.allowed_instance_types, "c7i.large"], indent=2
    )
    (line,) = [line for line in run(capsys, ssm, "plan", str(file)).lines if "allowed_instance_types" in line]
    assert line.startswith(f"changed {PREFIX}allowed_instance_types: [\\n")
    assert "c7i.large" in line and " -> " in line


def test_a_file_up_to_date_with_ssm_plans_every_parameter_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ssm = SSM(EXAMPLE)
    planned = run(capsys, ssm, "plan", str(owner_file(tmp_path, EXAMPLE)))
    assert planned.status == 0
    assert states(planned) == dict.fromkeys(ssm.parameters, "unchanged")
    assert ssm.put == []


@pytest.mark.parametrize("state", ["added", "changed", "unchanged"])
def test_no_private_value_is_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str], state: str) -> None:
    ssm = SSM(dataclasses.replace(EXAMPLE, **OTHER_PRIVATE) if state == "changed" else EXAMPLE)
    if state == "added":
        for key in config.PRIVATE_KEYS:
            del ssm.parameters[PREFIX + key]
    planned = run(capsys, ssm, "plan", str(owner_file(tmp_path, EXAMPLE)))

    assert planned.status == 0
    for key in config.PRIVATE_KEYS:
        assert f"{state} {PREFIX}{key}" in planned.lines
    values = [str(getattr(EXAMPLE, key)) for key in config.PRIVATE_KEYS] + list(OTHER_PRIVATE.values())
    assert [value for value in values if value in planned.printed] == []


def test_pull_writes_a_new_file_of_ssms_configuration_for_its_owner_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held = dataclasses.replace(EXAMPLE, gateway_tasks=EXAMPLE.gateway_tasks + 1)
    ssm = SSM(held)
    pulled = tmp_path / "pulled.toml"
    assert run(capsys, ssm, "pull", str(pulled)).status == 0
    assert stat.S_IMODE(pulled.stat().st_mode) == 0o600
    assert config.load({"RHI_CONFIG": "file", "RHI_CONFIG_FILE": str(pulled)}) == config.read_ssm(ssm) == held
    # The pulled file is up to date with SSM: its plan changes nothing.
    assert set(states(run(capsys, ssm, "plan", str(pulled))).values()) == {"unchanged"}

    # A path that exists is refused and left as it was.
    existing = tmp_path / "existing.toml"
    existing.write_text("kept = true\n", encoding="utf-8")
    refused = run(capsys, ssm, "pull", str(existing))
    assert refused.status == 1
    assert refused.printed.startswith("refused: ")
    assert existing.read_text(encoding="utf-8") == "kept = true\n"
    assert ssm.put == []


def test_pull_leaves_a_file_put_at_its_path_while_it_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pulled = tmp_path / "pulled.toml"
    other = tmp_path / "other.toml"
    other.write_text("kept = true\n", encoding="utf-8")
    fchmod = os.fchmod

    def replace_the_file(descriptor: int, mode: int) -> None:
        fchmod(descriptor, mode)
        other.replace(pulled)

    monkeypatch.setattr(os, "fchmod", replace_the_file)
    refused = run(capsys, SSM(EXAMPLE), "pull", str(pulled))
    assert refused.status == 1
    assert pulled.read_text(encoding="utf-8") == "kept = true\n"


def test_pull_whose_writing_fails_removes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pulled = tmp_path / "pulled.toml"
    other = tmp_path / "other.toml"
    other.write_text("kept = true\n", encoding="utf-8")

    def replace_then_fail(descriptor: int, mode: int) -> None:
        other.replace(pulled)
        raise OSError("the writing fails")

    monkeypatch.setattr(os, "fchmod", replace_then_fail)
    refused = run(capsys, SSM(EXAMPLE), "pull", str(pulled))
    assert refused.status == 1
    assert refused.printed.startswith("refused: ")
    # What another writer put at the path while pull failed is still there.
    assert pulled.read_text(encoding="utf-8") == "kept = true\n"
