"""Spike S18 (`spikes/s18_roles.py`): the hosts stack's five roles found by their construct paths,
each case of the table simulated against its role alone, the rows, the verdict, the refusals and
the record, against stand-ins of CloudFormation and IAM. Nothing here calls AWS.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

import s18_roles as s18
from rhi_common import host_settings
from rhi_hosts import handler as api_handler

REPO = Path(__file__).resolve().parents[3]
ACCOUNT = "123456789012"
REGION = "eu-west-3"
FAMILY = "m7i-flex"
# What the stand-in's stacks name each resource, by construct path.
ROLE_NAMES = {
    s18.HOSTS_API: "Rhi-Hosts-ApiRoleExample-S18A",
    s18.SWEEPER: "Rhi-Hosts-SweeperRoleExample-S18B",
    s18.HOST_ISSUER: "Rhi-Hosts-IssuerRoleExample-S18C",
    s18.IMAGE_EXECUTION: "Rhi-Hosts-ImageExecutionRoleExample-S18D",
    s18.BUILD_INSTANCE: "Rhi-Hosts-ImageBuildRoleExample-S18E",
}
IDS = {
    "launch_template": "lt-1234567890abcdef0",
    "instance_role": "Rhi-Hosts-InstanceRoleExample-S18F",
    "seat_group": "sg-1234567890abcdef0",
    "image_group": "sg-0abcdef1234567890",
    "hosts_table": "Rhi-Hosts-TablesHostsExample-S18G",
    "private_subnet": "subnet-1234567890abcdef0",
    "public_subnet": "subnet-0abcdef1234567890",
    "keys_table": "Rhi-Access-TablesKeysExample-S18H",
}
# A role the stack holds whose path is near the hosts API's: it is never the one simulated.
DECOY = ("Rhi/Hosts/Connect/Role/Resource", "Rhi-Hosts-ConnectRoleExample-S18I")


def role_arn(name: str) -> str:
    return f"arn:aws:iam::{ACCOUNT}:role/{name}"


class Stage:
    """Stands for CloudFormation: the three stacks of a deployed stage, each with its template, in
    which each resource records its construct path, and its resources listed in two pages."""

    def __init__(self, *, parked: bool = False, without: tuple[str, ...] = (), unreadable: str = "") -> None:
        self.unreadable = unreadable
        self.calls: list[str] = []
        held: dict[str, dict[str, str]] = {s18.HOSTS_STACK: {}, s18.NETWORK_STACK: {}, s18.ACCESS_STACK: {}}
        held[s18.HOSTS_STACK][DECOY[0]] = DECOY[1]
        for label, (stack, path) in s18.RESOURCES.items():
            held[stack][path] = IDS[label]
        if not parked:
            for role, path in s18.ROLES.items():
                held[s18.HOSTS_STACK][path] = ROLE_NAMES[role]
            held[s18.HOSTS_STACK][s18.API_FUNCTION_PATH] = "Rhi-Hosts-ApiFunctionExample-S18J"
        else:
            del held[s18.HOSTS_STACK][s18.LAUNCH_TEMPLATE_PATH]
        for stack in held.values():
            for path in without:
                stack.pop(path, None)
        self.stacks = held

    def _stack(self, name: str) -> dict[str, str]:
        self.calls.append(name)
        if name == self.unreadable:
            raise RuntimeError(f"Stack with id {name} does not exist")
        return self.stacks[name]

    @staticmethod
    def logical(path: str) -> str:
        return "R" + "".join(character for character in path if character.isalnum())[::-1]

    def describe_stacks(self, *, StackName: str) -> dict[str, Any]:
        self._stack(StackName)
        return {"Stacks": [{"StackId": f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{StackName}/s18-example"}]}

    def get_template(self, *, StackName: str, TemplateStage: str) -> dict[str, Any]:
        assert TemplateStage == "Original"
        resources: dict[str, Any] = {
            self.logical(path): {"Type": "AWS::Example", "Metadata": {s18.PATH_KEY: path}}
            for path in self._stack(StackName)
        }
        function = resources.get(self.logical(s18.API_FUNCTION_PATH))
        if function is not None:
            settings = json.dumps({"family": FAMILY, "seats": 48})
            function["Properties"] = {"Environment": {"Variables": {s18.SETTINGS_VARIABLE: settings}}}
        # The SDK gives a JSON template as a mapping, another as its text.
        template = {"Resources": resources}
        return {"TemplateBody": template if StackName == s18.HOSTS_STACK else json.dumps(template)}

    def list_stack_resources(self, *, StackName: str, NextToken: str | None = None) -> dict[str, Any]:
        summaries = [
            {"LogicalResourceId": self.logical(path), "PhysicalResourceId": physical, "ResourceType": "AWS::Example"}
            for path, physical in self._stack(StackName).items()
        ]
        if NextToken is None:
            return {"StackResourceSummaries": summaries[:3], "NextToken": "page-2"}
        return {"StackResourceSummaries": summaries[3:]}


class Simulator:
    """Stands for IAM's simulator: it allows the requests it was told to and denies the others, and
    keeps every request."""

    def __init__(self, allowed: set[str] | None = None) -> None:
        self.allowed = allowed
        self.calls: list[dict[str, Any]] = []

    def simulate_principal_policy(self, **request: Any) -> dict[str, Any]:
        self.calls.append(request)
        decision = "allowed" if self.allowed is not None and identity(request) in self.allowed else "implicitDeny"
        (action,), (resource,) = request["ActionNames"], request["ResourceArns"]
        if resource == "*":
            return {"EvaluationResults": [{"EvalActionName": action, "EvalResourceName": "*", "EvalDecision": decision}]}
        # As IAM answers now: the resource type's pattern above, the resource's own decision below.
        specific = {"EvalResourceName": resource, "EvalResourceDecision": decision}
        result = {
            "EvalActionName": action,
            "EvalResourceName": "arn:${Partition}:example:${Region}:${Account}:${ResourceName}",
            "EvalDecision": decision,
            "ResourceSpecificResults": [specific],
        }
        return {"EvaluationResults": [result]}


class Session:
    """The SDK's session: its region, its credentials and the clients it opens, which are kept."""

    def __init__(self, stage: Stage, simulator: Simulator, *, signed_in: bool = True) -> None:
        self.region_name = REGION if signed_in else None
        self.stage, self.simulator = stage, simulator
        self.opened: list[str] = []

    def get_credentials(self) -> object | None:
        return object() if self.region_name else None

    def client(self, name: str) -> Any:
        self.opened.append(name)
        return {"cloudformation": self.stage, "iam": self.simulator}[name]


def identity(request: dict[str, Any]) -> str:
    return json.dumps(request, sort_keys=True)


def keys_of(request: dict[str, Any]) -> dict[str, list[str]]:
    return {entry["ContextKeyName"]: entry["ContextKeyValues"] for entry in request["ContextEntries"]}


def found() -> s18.Found:
    return s18.find(Stage(), REGION)


def as_the_table_says(*, deny: tuple[str, str] | None = None, allow: tuple[str, str] | None = None) -> set[str]:
    """The requests of every allowed case, but those of the case `deny`, and with those of `allow`."""
    where = found()
    chosen = [case for case in s18.CASES if (case.allowed and (case.role, case.name) != deny)]
    chosen += [case for case in s18.CASES if (case.role, case.name) == allow]
    return {identity(request) for case in chosen for request in s18.requests_of(case, where)}


def git(checkout: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=checkout, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit, which holds the script. No git variable of the caller and no user
    or system git configuration reaches it."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    path = tmp_path / "checkout"
    (path / "spikes").mkdir(parents=True)
    (path / "spikes" / "s18_roles.py").write_bytes((REPO / "spikes" / "s18_roles.py").read_bytes())
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    return path


def take(checkout: Path, stage: Stage, simulator: Simulator, **options: Any) -> tuple[int, str, Session]:
    printed: list[str] = []
    session = Session(stage, simulator, **options)
    status = s18.main([], checkout=checkout, session=session, out=printed.append)
    return status, "\n".join(printed), session


def measurement_format() -> Any:
    """The format's own test, `tests/unit/test_measurements.py`."""
    spec = importlib.util.spec_from_file_location("measurement_format", REPO / "tests/unit/test_measurements.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def written(checkout: Path) -> tuple[dict[str, Any], str]:
    text = (checkout / s18.RECORD).read_text(encoding="utf-8")
    assert measurement_format().file_problems(text, s18.RECORD.name) == []
    prose = text.partition("+++\n")[2].partition("+++\n")[2]
    return measurement_format().front_matter(text), prose


def test_the_five_roles_are_found_by_their_construct_paths() -> None:
    where = found()
    assert where.roles == {role: role_arn(name) for role, name in ROLE_NAMES.items()}
    assert where.ids == {**IDS, "instance_role": role_arn(IDS["instance_role"])}
    assert (where.partition, where.account, where.region, where.family) == ("aws", ACCOUNT, REGION, FAMILY)
    # Nothing it read is shown.
    assert ACCOUNT not in repr(where) and "arn:" not in repr(where)


@pytest.mark.parametrize(
    ("change", "sentence"),
    [
        ({"parked": True}, s18.PARKED),
        *(({"without": (path,)}, s18.NO_ROLE) for path in s18.ROLES.values()),
        *(
            ({"without": (path,)}, s18.NO_RESOURCE)
            for _, path in s18.RESOURCES.values()
            if path != s18.LAUNCH_TEMPLATE_PATH
        ),
        ({"without": (s18.API_FUNCTION_PATH,)}, s18.NO_RESOURCE),
        *(({"unreadable": stack}, s18.UNREAD) for stack in (s18.HOSTS_STACK, s18.NETWORK_STACK, s18.ACCESS_STACK)),
    ],
)
def test_what_is_missing_stops_the_run_before_any_simulation(
    checkout: Path, change: dict[str, Any], sentence: str
) -> None:
    simulator = Simulator(as_the_table_says())
    status, printed, _ = take(checkout, Stage(**change), simulator)
    assert status == 2
    assert sentence in printed
    assert simulator.calls == []
    assert not (checkout / s18.RECORD).exists()


def test_no_credentials_or_no_region_stops_the_run(checkout: Path) -> None:
    stage, simulator = Stage(), Simulator()
    status, printed, _ = take(checkout, stage, simulator, signed_in=False)
    assert (status, stage.calls, simulator.calls) == (2, [], [])
    assert s18.hosts_fixture.Refusal.NO_CREDENTIALS.value in printed


def test_each_case_is_simulated_against_its_role_alone(checkout: Path) -> None:
    simulator = Simulator(as_the_table_says())
    status, _, session = take(checkout, Stage(), simulator)
    assert status == 0
    # It opens CloudFormation and IAM, and nothing else.
    assert sorted(set(session.opened)) == ["cloudformation", "iam"]
    values = {
        "partition": "aws",
        "account": ACCOUNT,
        "region": REGION,
        **IDS,
        "instance_role": role_arn(IDS["instance_role"]),
        "build_role": role_arn(ROLE_NAMES[s18.BUILD_INSTANCE]),
        **{size: f"{FAMILY}.{suffix}" for size, suffix in s18.SUFFIXES.items()},
        "other_type": f"{FAMILY}.{s18.OTHER_SUFFIX}",
    }
    calls = iter(simulator.calls)
    asked: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for case in s18.CASES:
        for target in case.resources:
            request = next(calls)
            assert request == {
                "PolicySourceArn": role_arn(ROLE_NAMES[case.role]),
                "ActionNames": [case.action],
                "ResourceArns": [target.arn.format_map(values)],
                "ContextEntries": [
                    {
                        "ContextKeyName": entry.name,
                        "ContextKeyValues": [value.format_map(values) for value in entry.values],
                        "ContextKeyType": entry.type,
                    }
                    for entry in (*case.context, *target.context)
                ],
            }
            asked.setdefault((case.role, case.name), []).append(request)
    assert next(calls, None) is None

    # The resources carry the account and the region read, and what the stacks name.
    ec2 = f"arn:aws:ec2:{REGION}:{ACCOUNT}"
    launch = asked[s18.HOSTS_API, "launch_small"]
    assert [request["ResourceArns"][0] for request in launch] == [
        f"{ec2}:launch-template/{IDS['launch_template']}",
        f"{ec2}:instance/*",
        f"{ec2}:volume/*",
        f"{ec2}:network-interface/*",
        f"{ec2}:subnet/{IDS['private_subnet']}",
        f"{ec2}:security-group/{IDS['seat_group']}",
        f"arn:aws:ec2:{REGION}::image/*",
    ]
    context = [keys_of(request) for request in launch]
    assert all(keys["ec2:LaunchTemplate"] == [f"{ec2}:launch-template/{IDS['launch_template']}"] for keys in context)
    assert all(keys["aws:TagKeys"] == ["rhi-host", "rhi-seat"] for keys in context)
    assert context[1]["ec2:InstanceType"] == [f"{FAMILY}.large"]
    (passed,) = asked[s18.HOSTS_API, "pass_instance_role_to_ec2"]
    assert passed["ResourceArns"] == [role_arn(IDS["instance_role"])]

    def channel(name: str) -> dict[str, list[str]]:
        (request,) = asked[s18.HOSTS_API, name]
        return keys_of(request)

    own, other = channel("channel_of_own_session"), channel("channel_of_another_session")
    tag = "ssm:resourceTag/aws:ssmmessages:session-id"
    assert own[tag] == own["aws:userid"] == other["aws:userid"] != other[tag]


def test_every_case_has_a_row_and_the_verdict_passes_when_every_case_is_as_the_table_says(checkout: Path) -> None:
    status, printed, _ = take(checkout, Stage(), Simulator(as_the_table_says()))
    assert status == 0
    assert "verdict: pass" in printed
    record, _ = written(checkout)
    assert (record["id"], record["verdict"]) == ("S18", "pass")
    assert [(run["run"], run["verdict"]) for run in record["runs"]] == [(s18.RUN, "pass")]
    rows = {(row["labels"]["role"], row["labels"]["action"], row["labels"]["case"]): row for row in record["rows"]}
    assert len(rows) == len(record["rows"]) == len(s18.CASES)
    for case in s18.CASES:
        row = rows[case.role, case.action, case.name]
        assert (row["name"], row["value"], row["labels"]["run"]) == ("allowed", case.allowed, s18.RUN)


@pytest.mark.parametrize(
    "change",
    [{"deny": (s18.HOSTS_API, "channel_of_own_session")}, {"allow": (s18.HOSTS_API, "key_for_root")}],
    ids=["an allowed case denied", "a denied case allowed"],
)
def test_the_verdict_fails_when_one_case_is_not_as_the_table_says(checkout: Path, change: dict[str, Any]) -> None:
    status, printed, _ = take(checkout, Stage(), Simulator(as_the_table_says(**change)))
    assert status == 1
    assert "not as the table says" in printed
    record, _ = written(checkout)
    assert (record["verdict"], record["runs"][0]["verdict"]) == ("fail", "fail")
    ((role, name),) = change.values()
    (row,) = [row for row in record["rows"] if (row["labels"]["role"], row["labels"]["case"]) == (role, name)]
    assert row["value"] is ("allow" in change)


def test_an_answer_iam_does_not_give_records_nothing(checkout: Path) -> None:
    class Failing(Simulator):
        def simulate_principal_policy(self, **request: Any) -> dict[str, Any]:
            raise RuntimeError(f"User: {request['PolicySourceArn']} is not authorized")

    status, printed, _ = take(checkout, Stage(), Failing())
    assert status == 1
    assert s18.NOT_SIMULATED in printed and "arn:" not in printed
    assert not (checkout / s18.RECORD).exists()


def test_the_table_holds_an_allowed_and_a_denied_case_near_it_for_each_role() -> None:
    for role in s18.ROLES:
        assert {case.allowed for case in s18.CASES if case.role == role} == {True, False}, role
    names = [(case.role, case.name) for case in s18.CASES]
    assert len(set(names)) == len(names)

    def cases(action: str) -> dict[str, s18.Case]:
        return {case.name: case for case in s18.CASES if case.role == s18.HOSTS_API and case.action == action}

    def given(case: s18.Case, name: str) -> tuple[str, ...]:
        keys = (*case.context, *(entry for target in case.resources for entry in target.context))
        return next((entry.values for entry in keys if entry.name == name), ())

    push = cases("ec2-instance-connect:SendSSHPublicKey")
    assert {(given(case, "ec2:osuser"), case.allowed) for case in push.values()} == {
        (("ubuntu",), True),
        (("root",), False),
        (("ubuntu",), False),
    }
    assert not given(push["key_to_untagged_instance"], "aws:ResourceTag/rhi-host")
    sessions = cases("ssm:StartSession")
    documents = {
        target.arn.rsplit("/", 1)[1]: case.allowed
        for case in sessions.values()
        if given(case, "ssm:resourceTag/rhi-host")
        for target in case.resources
        if ":document/" in target.arn
    }
    assert documents == {"rhi-host-ssh": True, "AWS-StartSSHSession": False, "SSM-SessionManagerRunShell": False}
    channels = cases("ssmmessages:OpenDataChannel")
    tag = "ssm:resourceTag/aws:ssmmessages:session-id"
    assert {(given(case, tag) == given(case, "aws:userid"), case.allowed) for case in channels.values()} == {
        (True, True),
        (False, False),
    }

    # A denied case is not one of the allowed cases asked again: one of its requests at least is
    # asked by no allowed case of its role.
    where = found()
    for case in s18.CASES:
        if not case.allowed:
            allowed = {
                identity(request)
                for other in s18.CASES
                if other.allowed and other.role == case.role
                for request in s18.requests_of(other, where)
            }
            assert any(identity(request) not in allowed for request in s18.requests_of(case, where)), case.name


def test_every_untried_case_is_of_the_table_and_names_its_proof() -> None:
    names = {(case.role, case.name) for case in s18.CASES}
    for untried in s18.UNTRIED:
        assert untried.cases and set(untried.cases) <= names
        assert untried.proved_by in s18.PROOFS
        assert untried.proved_by in s18.PROSE
    assert {untried.proved_by for untried in s18.UNTRIED} == set(s18.PROOFS)


def test_the_copies_of_the_stage_s_names_are_equal() -> None:
    assert s18.SUFFIXES == {size.name: size.suffix for size in host_settings.SIZES}
    assert s18.SETTINGS_VARIABLE == api_handler.SETTINGS_VARIABLE
    # The settings the script reads the family from, as the stack writes them (`rhi.hosts.sweeper`).
    assert host_settings.settings_table(host_settings.HostSettings())["family"] == FAMILY


def test_the_record_follows_the_format_and_holds_nothing_identifying(checkout: Path) -> None:
    status, printed, _ = take(checkout, Stage(), Simulator(as_the_table_says(deny=(s18.SWEEPER, "read_keys_table"))))
    assert status == 1
    text = (checkout / s18.RECORD).read_text(encoding="utf-8")
    record, prose = written(checkout)
    assert record["verdict"] == "fail"
    assert s18.PROSE.strip() in prose
    for untried in s18.UNTRIED:
        assert all(f"`{role}` `{name}`" in prose for role, name in untried.cases)
    identifying = [ACCOUNT, REGION, "arn:", *ROLE_NAMES.values(), *IDS.values(), DECOY[1]]
    assert [value for value in identifying if value in text or value in printed] == []
    # A second run keeps one run and its rows.
    take(checkout, Stage(), Simulator(as_the_table_says()))
    again, kept = written(checkout)
    assert (again["verdict"], len(again["runs"]), len(again["rows"]), kept) == ("pass", 1, len(s18.CASES), prose)


def test_the_owner_s_notes_stay_when_the_spike_is_run_again(checkout: Path) -> None:
    take(checkout, Stage(), Simulator(as_the_table_says()))
    path = checkout / s18.RECORD
    note = "\nThe first run followed the verification.\n"
    path.write_bytes(path.read_bytes() + note.encode())
    status, _, _ = take(checkout, Stage(), Simulator(as_the_table_says()))
    assert status == 0
    _, prose = written(checkout)
    assert prose.endswith(note) and s18.PROSE.strip() in prose


def test_a_decision_on_a_later_page_of_iam_s_answer_is_read(checkout: Path) -> None:
    """IAM's answer comes in pages: a denial on the second counts, and an answer that stops before
    its decision records nothing."""

    def denied_document(request: dict[str, Any]) -> bool:
        return request["ActionNames"] == [s18.START_SESSION] and request["ResourceArns"][0].endswith(
            f":document/{s18.SSH_DOCUMENT}"
        )

    class Paged(Simulator):
        def __init__(self, allowed: set[str], *, second_page: bool) -> None:
            super().__init__(allowed)
            self.second_page = second_page

        def simulate_principal_policy(self, **request: Any) -> dict[str, Any]:
            if not denied_document(request):
                return super().simulate_principal_policy(**request)
            if "Marker" not in request:
                return {
                    "IsTruncated": True,
                    "EvaluationResults": [],
                    **({"Marker": "next"} if self.second_page else {}),
                }
            (resource,) = request["ResourceArns"]
            results = [
                {"EvalActionName": s18.START_SESSION, "EvalResourceName": resource, "EvalDecision": "implicitDeny"}
            ]
            return {"IsTruncated": False, "EvaluationResults": results}

    status, printed, _ = take(checkout, Stage(), Paged(as_the_table_says(), second_page=True))
    assert status == 1
    record, _ = written(checkout)
    assert record["verdict"] == "fail"
    (row,) = [
        row
        for row in record["rows"]
        if row["labels"]["case"] == "session_with_rhi_host_ssh" and row["labels"]["role"] == s18.HOSTS_API
    ]
    assert row["value"] is False
    (checkout / s18.RECORD).unlink()
    status, printed, _ = take(checkout, Stage(), Paged(as_the_table_says(), second_page=False))
    assert status == 1 and s18.NOT_SIMULATED in printed
    assert not (checkout / s18.RECORD).exists()


@pytest.mark.parametrize("specific", [True, False], ids=["resource_specific", "action_only"])
def test_the_decision_is_read_on_the_resource_whatever_iam_names_above_it(checkout: Path, specific: bool) -> None:
    """IAM may name the resource type's pattern above its decisions, with the resource's own in its
    resource-specific results, or give the action's decision alone: either reads as the resource's."""
    roles = Simulator(as_the_table_says(deny=(s18.HOSTS_API, "pass_instance_role_to_ec2")))

    class Answering(Simulator):
        def simulate_principal_policy(self, **request: Any) -> dict[str, Any]:
            answer = roles.simulate_principal_policy(**request)
            for result in answer["EvaluationResults"]:
                result["EvalResourceName"] = "arn:${Partition}:iam::${Account}:role/${RoleNameWithPath}"
                if not specific:
                    result.pop("ResourceSpecificResults", None)
            return answer

    status, _, _ = take(checkout, Stage(), Answering())
    assert status == 1
    record, _ = written(checkout)
    assert record["verdict"] == "fail"
    rows = {(row["labels"]["role"], row["labels"]["case"]): row["value"] for row in record["rows"]}
    expected = {(case.role, case.name): case.allowed for case in s18.CASES}
    assert rows == expected | {(s18.HOSTS_API, "pass_instance_role_to_ec2"): False}


def test_each_resource_is_given_its_own_context() -> None:
    """A tag goes with the resource that carries it, and only what the template gives is its own."""
    where = found()
    seat_group, host_tag = f":security-group/{IDS['seat_group']}", "ssm:resourceTag/rhi-host"
    for case in s18.CASES:
        for request in s18.requests_of(case, where):
            (resource,), keys = request["ResourceArns"], keys_of(request)
            if ":document/" in resource:
                assert host_tag not in keys, case.name
            if case.action == s18.RUN_INSTANCES:
                assert ("aws:ResourceTag/rhi-seat" in keys) is resource.endswith(seat_group), case.name
                from_template = "true" in keys.get("ec2:IsLaunchTemplateResource", [])
                # The caller gives the subnet and the group; the hosts' template, the image and the rest.
                if ":subnet/" in resource or ":security-group/" in resource:
                    assert not from_template, case.name
                elif case.role == s18.HOSTS_API and ":image/" in resource:
                    assert from_template, case.name


def test_the_build_instance_s_role_is_tried_on_each_of_the_agent_s_channels() -> None:
    where = found()
    tried = {
        case.action: [request["ResourceArns"] for request in s18.requests_of(case, where)]
        for case in s18.CASES
        if case.role == s18.BUILD_INSTANCE and case.allowed
    }
    channels = {f"ssmmessages:{verb}{kind}Channel" for verb in ("Create", "Open") for kind in ("Control", "Data")}
    assert channels <= set(tried)
    # Only the data channel has a resource type, a session: the other three are tried on all resources.
    for action in channels - {s18.CHANNEL}:
        assert tried[action] == [["*"]], action
    assert all(":session/" in arn for (arn,) in tried[s18.CHANNEL])
