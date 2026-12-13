"""Spike S18: do the deployed roles allow what section 8.4 says and deny what lies near it (agent
hosts design, sections 8.3, 8.4, 10 and 12).

A template shows what a role is granted, not that a service enforces a condition as written. This
spike asks IAM's policy simulator, `SimulatePrincipalPolicy`, about each of the hosts stack's five
roles, case by case, with the context of each case given by hand. **Pass:** every allowed case is
allowed and every denied case denied. The simulator evaluates the policies and calls no service, so
the cases that rest on what a service itself supplies are listed as untried, each with what proves
it instead (`UNTRIED`).

**How it runs.** The owner runs it from a checkout, with their own credentials, against the stage
the pipeline deployed, once phase H1 is deployed:

    uv run --locked python spikes/s18_roles.py

The credentials and the region come from the AWS SDK's default chain, as for S12 to S16
(`hosts_fixture.default_session`). It does not start while a file under `spikes/` holds an
uncommitted change (`hosts_record.require_committed`). It launches nothing, assumes no role and
calls no API of EC2, Systems Manager or Lambda: it reads three stacks of the stage from
CloudFormation and calls IAM's simulator, and nothing else.

**What it finds.** A role of the stage has a name that CloudFormation made, so each is found by the
construct path the synthesized template records for its resource (`aws:cdk:path`), in the template
the deployed stack holds, and named by the physical ID the stack lists for that resource: the five
roles of `ROLES`, in the hosts stack `HOSTS_STACK`, and what the cases name besides (`RESOURCES`):
the launch template, the hosts' instance role, a seat's security group and the image's, the hosts
table, a private and a public subnet of the network stack, and the keys table of the access stack.
The family of the hosts' instance types is read from the hosts API's settings in the same template.
The account and the partition are those of the hosts stack's own ID, the region the session's.
What it reads stays in memory: it prints and records none of it.

**The refusals.** Before any simulation, with one fixed sentence each: no credentials or no region;
a stack that cannot be read; a parked stage, whose hosts stack has no launch template (`PARKED`);
a role not found (`NO_ROLE`); another resource the cases name not found (`NO_RESOURCE`). A
simulation that IAM does not answer stops the run, and nothing is recorded (`NOT_SIMULATED`).

**The cases** are `CASES`: one or more for each row of section 8.4's "May" and "May not" for the
five roles, each an action, the resources of its request, written with the account and the region
the run reads, the context IAM is given, and whether it must be allowed. A case is simulated against
its role alone, one call for each of its resources, and is allowed only when IAM allows every one.

**The record.** `docs/measurements/s18.md`, written with `hosts_record.record_run`: the run `RUN`,
with one row `allowed`, true or false, for each case, labelled with its role, its action and its
name, each from the module's fixed lists. The run passes when every case is as the table says, and
fails otherwise. The prose after the front matter is the list of untried cases (`PROSE`).

**What is printed** (section 10): each case's role, action and name with what IAM decided, the
verdict, and fixed sentences. No ARN, account, role name, region or text of AWS's.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

import hosts_fixture
import hosts_record
from hosts_fixture import CALL_ERRORS, say
from hosts_record import Row, Spike

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path

NAME = "s18_roles"
RUN = "roles"
RECORD = hosts_record.FOLDER / "s18.md"

# The stage's stacks, by the names the stage gives them (`rhi.stage`): the app's stage `Rhi`.
HOSTS_STACK = "Rhi-Hosts"
NETWORK_STACK = "Rhi-Network"
ACCESS_STACK = "Rhi-Access"
PATH_KEY = "aws:cdk:path"

# The five roles, by the construct path of their resource.
HOSTS_API = "hosts_api"
SWEEPER = "sweeper"
HOST_ISSUER = "host_issuer"
IMAGE_EXECUTION = "image_execution"
BUILD_INSTANCE = "build_instance"
ROLES = {
    HOSTS_API: "Rhi/Hosts/Api/Role/Resource",
    SWEEPER: "Rhi/Hosts/Sweeper/Role/Resource",
    HOST_ISSUER: "Rhi/Hosts/Issuer/Role/Resource",
    IMAGE_EXECUTION: "Rhi/Hosts/Image/ExecutionRole/Resource",
    BUILD_INSTANCE: "Rhi/Hosts/Image/BuildRole/Resource",
}
# The launch template: a hosts stack without it is parked (section 8.5).
LAUNCH_TEMPLATE_PATH = "Rhi/Hosts/LaunchTemplate/LaunchTemplate"
# The hosts API's function, whose environment holds the hosts' settings, as `SETTINGS_VARIABLE`.
API_FUNCTION_PATH = "Rhi/Hosts/Api/Function/Resource"
SETTINGS_VARIABLE = "RHI_HOSTS_SETTINGS"
# What else the cases name, by the stack and the construct path of its resource.
RESOURCES = {
    "launch_template": (HOSTS_STACK, LAUNCH_TEMPLATE_PATH),
    "instance_role": (HOSTS_STACK, "Rhi/Hosts/InstanceRole/Role/Resource"),
    "seat_group": (HOSTS_STACK, "Rhi/Hosts/Seats/Seat1/Resource"),
    "image_group": (HOSTS_STACK, "Rhi/Hosts/HostImage/Group/Resource"),
    "hosts_table": (HOSTS_STACK, "Rhi/Hosts/Tables/Hosts/Resource"),
    "private_subnet": (NETWORK_STACK, "Rhi/Network/Network/Vpc/PrivateSubnet1/Subnet"),
    "public_subnet": (NETWORK_STACK, "Rhi/Network/Network/Vpc/PublicSubnet1/Subnet"),
    "keys_table": (ACCESS_STACK, "Rhi/Access/Tables/Keys/Resource"),
}
# The suffix of each size's instance type after the family, small to xlarge
# (`rhi_common.host_settings`, which a spike does not import: the test holds the copy equal).
SUFFIXES = {"small": "large", "medium": "xlarge", "large": "2xlarge", "xlarge": "4xlarge"}
OTHER_SUFFIX = "8xlarge"

# Names the stage fixes: the tags, the documents, the user a key is pushed for, the services.
HOST_TAG = "rhi-host"
SEAT_TAG = "rhi-seat"
SSH_DOCUMENT = "rhi-host-ssh"
ENROL_DOCUMENT = "rhi-host-enrol"
BUILD_TAG = "CreatedBy"
BUILD_TAG_VALUE = "EC2 Image Builder"
SESSION_OWNER_TAG = "aws:ssmmessages:session-id"
# The user IDs a session's tag is compared with. The simulator takes `${aws:userid}` from the context
# given, and IAM compares texts: these stand for the caller's own ID and another caller's.
OWN_USER_ID = "S18ROLEID:rhi-s18"
OTHER_USER_ID = "S18OTHERID:rhi-s18"
# Values the cases give that the stage does not hold: another template and a third tag key.
OTHER_TEMPLATE = "lt-0abcdef1234567890"
THIRD_TAG = "rhi-pool"

# The resources of the requests. `{name}` is filled with what the run read (`Found.values`).
EC2 = "arn:{partition}:ec2:{region}:{account}"
SSM = "arn:{partition}:ssm:{region}:{account}"
INSTANCE = f"{EC2}:instance/*"
TEMPLATE = f"{EC2}:launch-template/{{launch_template}}"
LAUNCH = (
    TEMPLATE,
    INSTANCE,
    f"{EC2}:volume/*",
    f"{EC2}:network-interface/*",
    f"{EC2}:subnet/{{private_subnet}}",
    f"{EC2}:security-group/{{seat_group}}",
    "arn:{partition}:ec2:{region}::image/*",
)
BUILD_LAUNCH = (
    INSTANCE,
    f"{EC2}:volume/*",
    f"{EC2}:network-interface/*",
    f"{EC2}:subnet/{{private_subnet}}",
    f"{EC2}:security-group/{{image_group}}",
    "arn:{partition}:ec2:{region}::image/*",
)
SESSION = f"{SSM}:session/rhi-s18"
HOSTS_TABLE = "arn:{partition}:dynamodb:{region}:{account}:table/{hosts_table}"
KEYS_TABLE = "arn:{partition}:dynamodb:{region}:{account}:table/{keys_table}"
SSH_SESSION = (INSTANCE, f"{SSM}:document/{SSH_DOCUMENT}")
ENROLMENT = (f"{SSM}:document/{ENROL_DOCUMENT}", INSTANCE)

VERIFICATION = "the verification (E14-08)"
S13 = "S13"
S17 = "S17"
PROOFS = (VERIFICATION, S13, S17)

PARKED = "The hosts stack is parked: it has no launch template and no roles to try. Nothing is simulated."
NO_ROLE = "A role of the hosts stack was not found by its construct path: nothing is simulated."
NO_RESOURCE = "A resource the cases name was not found by its construct path: nothing is simulated."
UNREAD = "The stage's stacks could not be read with these credentials in this region: nothing is simulated."
NOT_SIMULATED = "IAM did not answer a simulation: nothing is recorded."
NO_ARGUMENT = "s18_roles takes no argument: run it with none, or with --help."


class Stop(Exception):
    """What stops the run before any simulation: the sentence it prints, and the class name of the
    SDK's error behind it, if one was."""

    def __init__(self, sentence: str, error: BaseException | None = None) -> None:
        super().__init__(sentence)
        self.sentence = sentence
        self.error = None if error is None else type(error).__name__


@dataclass(frozen=True)
class Key:
    """One context entry IAM is given, by hand: its name, its values and their type."""

    name: str
    values: tuple[str, ...]
    type: str = "string"


def key(name: str, *values: str, kind: str = "string") -> Key:
    return Key(name, values, kind)


@dataclass(frozen=True)
class Case:
    """One case of the table: a role, an action, a name, the resources of its request, the context
    given by hand, and whether IAM must allow it."""

    role: str
    action: str
    name: str
    resources: tuple[str, ...]
    context: tuple[Key, ...]
    allowed: bool


@dataclass(frozen=True)
class Untried:
    """What the simulator takes from the script for some cases, by role and name, and what shows it
    instead, one of `PROOFS`."""

    rests_on: str
    cases: tuple[tuple[str, str], ...]
    proved_by: str


@dataclass(frozen=True)
class Found:
    """What the run read of the stage, which no output shows: its representation shows nothing."""

    partition: str = field(repr=False)
    account: str = field(repr=False)
    region: str = field(repr=False)
    roles: Mapping[str, str] = field(repr=False)
    ids: Mapping[str, str] = field(repr=False)
    family: str = field(repr=False)

    def values(self) -> dict[str, str]:
        """What a case's resources and context are filled with."""
        values = {"partition": self.partition, "account": self.account, "region": self.region, **self.ids}
        values |= {size: f"{self.family}.{suffix}" for size, suffix in SUFFIXES.items()}
        # A type of the family that is none of the four.
        values |= {"other_type": f"{self.family}.{OTHER_SUFFIX}", "build_role": self.roles[BUILD_INSTANCE]}
        return values


# The context of a launch from the hosts' template, of a size: what EC2 gives a launch the hosts API makes.
def launch_context(size: str = "small", *, tag_keys: tuple[str, ...] = (HOST_TAG, SEAT_TAG)) -> tuple[Key, ...]:
    return (
        key("ec2:LaunchTemplate", TEMPLATE),
        key("ec2:InstanceType", f"{{{size}}}"),
        *(key(f"aws:RequestTag/{tag}", "1") for tag in tag_keys),
        key("aws:TagKeys", *tag_keys, kind="stringList"),
        key(f"aws:ResourceTag/{SEAT_TAG}", "1"),
        key("ec2:IsLaunchTemplateResource", "true", kind="boolean"),
    )


LAUNCH_CONTEXT = launch_context()
TAGGED = key(f"aws:ResourceTag/{HOST_TAG}", "1")
SSM_TAGGED = key(f"ssm:resourceTag/{HOST_TAG}", "1")
OWN_SESSION = (key("aws:userid", OWN_USER_ID), key(f"ssm:resourceTag/{SESSION_OWNER_TAG}", OWN_USER_ID))
OTHER_SESSION = (key("aws:userid", OWN_USER_ID), key(f"ssm:resourceTag/{SESSION_OWNER_TAG}", OTHER_USER_ID))
TAGS_IN_LAUNCH = (
    key("ec2:CreateAction", "RunInstances"),
    *(key(f"aws:RequestTag/{tag}", "1") for tag in (HOST_TAG, SEAT_TAG)),
    key("aws:TagKeys", HOST_TAG, SEAT_TAG, kind="stringList"),
)
BUILD_REQUEST = (key(f"aws:RequestTag/{BUILD_TAG}", BUILD_TAG_VALUE),)
BUILD_INSTANCE_TAG = (key(f"aws:ResourceTag/{BUILD_TAG}", BUILD_TAG_VALUE),)
NO_CONTEXT: tuple[Key, ...] = ()

RUN_INSTANCES = "ec2:RunInstances"
CREATE_TAGS = "ec2:CreateTags"
TERMINATE = "ec2:TerminateInstances"
SEND_COMMAND = "ssm:SendCommand"
START_SESSION = "ssm:StartSession"
PASS_ROLE = "iam:PassRole"
KEY_PUSH = "ec2-instance-connect:SendSSHPublicKey"
CHANNEL = "ssmmessages:OpenDataChannel"
TO_EC2 = key("iam:PassedToService", "ec2.amazonaws.com")
PUT_ITEM = "dynamodb:PutItem"
GET_ITEM = "dynamodb:GetItem"


def _cases() -> tuple[Case, ...]:
    api, sweeper, issuer, image, build = HOSTS_API, SWEEPER, HOST_ISSUER, IMAGE_EXECUTION, BUILD_INSTANCE
    other_template = (f"{EC2}:launch-template/{OTHER_TEMPLATE}", *LAUNCH[1:])
    other_subnet = tuple(f"{EC2}:subnet/{{public_subnet}}" if "subnet/" in arn else arn for arn in LAUNCH)
    ungrouped = tuple(f"{EC2}:security-group/{{image_group}}" if "security-group/" in arn else arn for arn in LAUNCH)
    without_seat_tag = tuple(entry for entry in LAUNCH_CONTEXT if entry.name != f"aws:ResourceTag/{SEAT_TAG}")
    other_template_context = (
        key("ec2:LaunchTemplate", f"{EC2}:launch-template/{OTHER_TEMPLATE}"),
        *LAUNCH_CONTEXT[1:],
    )
    shell = (INSTANCE, f"{SSM}:document/SSM-SessionManagerRunShell")
    aws_ssh = (INSTANCE, "arn:{partition}:ssm:{region}::document/AWS-StartSSHSession")
    run_shell = ("arn:{partition}:ssm:{region}::document/AWS-RunShellScript", INSTANCE)
    seat_launch = tuple(
        f"{EC2}:security-group/{{seat_group}}" if "security-group/" in arn else arn for arn in BUILD_LAUNCH
    )
    third_key = launch_context(tag_keys=(HOST_TAG, SEAT_TAG, THIRD_TAG))
    seat_group = (f"{EC2}:security-group/{{seat_group}}",)
    to_lambda = key("iam:PassedToService", "lambda.amazonaws.com")
    build_template = (TEMPLATE, *BUILD_LAUNCH)
    return (
        # The hosts API: a launch from the template, of each of the four types, and what lies near it.
        *(Case(api, RUN_INSTANCES, f"launch_{size}", LAUNCH, launch_context(size), True) for size in SUFFIXES),
        Case(api, RUN_INSTANCES, "launch_other_type", LAUNCH, launch_context("other_type"), False),
        Case(api, RUN_INSTANCES, "launch_other_template", other_template, other_template_context, False),
        Case(api, RUN_INSTANCES, "launch_third_tag_key", LAUNCH, third_key, False),
        Case(api, RUN_INSTANCES, "launch_without_seat_tag_key", LAUNCH, launch_context(tag_keys=(HOST_TAG,)), False),
        Case(api, RUN_INSTANCES, "launch_other_subnet", other_subnet, LAUNCH_CONTEXT, False),
        Case(api, RUN_INSTANCES, "launch_group_without_seat_tag", ungrouped, without_seat_tag, False),
        Case(api, CREATE_TAGS, "tags_in_launch", (INSTANCE,), TAGS_IN_LAUNCH, True),
        Case(api, CREATE_TAGS, "tags_outside_launch", (INSTANCE,), TAGS_IN_LAUNCH[1:], False),
        Case(api, "ec2:DeleteTags", "delete_host_tag", (INSTANCE,), (TAGGED,), False),
        Case(api, PASS_ROLE, "pass_instance_role_to_ec2", ("{instance_role}",), (TO_EC2,), True),
        Case(api, PASS_ROLE, "pass_other_role", ("{build_role}",), (TO_EC2,), False),
        Case(api, PASS_ROLE, "pass_to_other_service", ("{instance_role}",), (to_lambda,), False),
        Case(api, KEY_PUSH, "key_for_ubuntu", (INSTANCE,), (TAGGED, key("ec2:osuser", "ubuntu")), True),
        Case(api, KEY_PUSH, "key_for_root", (INSTANCE,), (TAGGED, key("ec2:osuser", "root")), False),
        Case(api, KEY_PUSH, "key_to_untagged_instance", (INSTANCE,), (key("ec2:osuser", "ubuntu"),), False),
        Case(api, START_SESSION, "session_with_rhi_host_ssh", SSH_SESSION, (SSM_TAGGED,), True),
        Case(api, START_SESSION, "session_with_aws_start_ssh_session", aws_ssh, (SSM_TAGGED,), False),
        Case(api, START_SESSION, "session_with_shell", shell, (SSM_TAGGED,), False),
        Case(api, START_SESSION, "session_on_untagged_instance", SSH_SESSION, NO_CONTEXT, False),
        Case(api, CHANNEL, "channel_of_own_session", (SESSION,), OWN_SESSION, True),
        Case(api, CHANNEL, "channel_of_another_session", (SESSION,), OTHER_SESSION, False),
        Case(api, "ssm:ResumeSession", "resume_own_session", (SESSION,), OWN_SESSION, False),
        Case(api, "ssm:TerminateSession", "terminate_own_session", (SESSION,), OWN_SESSION, False),
        Case(api, SEND_COMMAND, "send_enrolment", ENROLMENT, (SSM_TAGGED,), False),
        Case(api, TERMINATE, "terminate_host", (INSTANCE,), (TAGGED,), False),
        Case(api, "ec2:StopInstances", "stop_host", (INSTANCE,), (TAGGED,), False),
        Case(api, "ec2:StartInstances", "start_host", (INSTANCE,), (TAGGED,), False),
        Case(api, "ec2:ModifyInstanceAttribute", "modify_host", (INSTANCE,), (TAGGED,), False),
        Case(api, "ec2:AuthorizeSecurityGroupIngress", "open_seat_group", seat_group, NO_CONTEXT, False),
        Case(api, PUT_ITEM, "write_hosts_table", (HOSTS_TABLE,), NO_CONTEXT, True),
        Case(api, GET_ITEM, "read_keys_table", (KEYS_TABLE,), NO_CONTEXT, True),
        Case(api, PUT_ITEM, "write_keys_table", (KEYS_TABLE,), NO_CONTEXT, False),
        # The sweeper.
        Case(sweeper, TERMINATE, "terminate_tagged_instance", (INSTANCE,), (TAGGED,), True),
        Case(sweeper, TERMINATE, "terminate_untagged_instance", (INSTANCE,), NO_CONTEXT, False),
        Case(sweeper, RUN_INSTANCES, "launch_small", LAUNCH, LAUNCH_CONTEXT, False),
        Case(sweeper, START_SESSION, "session_with_rhi_host_ssh", SSH_SESSION, (SSM_TAGGED,), False),
        Case(sweeper, SEND_COMMAND, "send_enrolment", ENROLMENT, (SSM_TAGGED,), False),
        Case(sweeper, PUT_ITEM, "write_hosts_table", (HOSTS_TABLE,), NO_CONTEXT, True),
        Case(sweeper, GET_ITEM, "read_keys_table", (KEYS_TABLE,), NO_CONTEXT, True),
        Case(sweeper, PUT_ITEM, "write_keys_table", (KEYS_TABLE,), NO_CONTEXT, False),
        # The host issuer.
        Case(issuer, SEND_COMMAND, "send_enrolment", ENROLMENT, (SSM_TAGGED,), True),
        Case(issuer, SEND_COMMAND, "send_other_document", run_shell, (SSM_TAGGED,), False),
        Case(issuer, SEND_COMMAND, "send_to_untagged_instance", ENROLMENT, NO_CONTEXT, False),
        Case(issuer, RUN_INSTANCES, "launch_small", LAUNCH, LAUNCH_CONTEXT, False),
        Case(issuer, TERMINATE, "terminate_host", (INSTANCE,), (TAGGED,), False),
        Case(issuer, START_SESSION, "session_with_rhi_host_ssh", SSH_SESSION, (SSM_TAGGED,), False),
        Case(issuer, PUT_ITEM, "write_keys_table", (KEYS_TABLE,), NO_CONTEXT, True),
        # The image's execution role: a build's instance, run and ended, and the hosts' launch near it.
        Case(image, RUN_INSTANCES, "run_build_instance", BUILD_LAUNCH, BUILD_REQUEST, True),
        Case(image, TERMINATE, "end_build_instance", (INSTANCE,), BUILD_INSTANCE_TAG, True),
        Case(image, RUN_INSTANCES, "launch_from_hosts_template", build_template, BUILD_REQUEST + LAUNCH_CONTEXT, False),
        Case(image, RUN_INSTANCES, "launch_into_seat_group", seat_launch, BUILD_REQUEST, False),
        Case(image, TERMINATE, "end_host", (INSTANCE,), (TAGGED,), False),
        # The build instance's role: the agent's channels, and nothing of the tables or the seats.
        Case(build, "ssm:UpdateInstanceInformation", "agent_registers", (INSTANCE,), NO_CONTEXT, True),
        Case(build, "ssmmessages:CreateControlChannel", "agent_control_channel", (INSTANCE,), NO_CONTEXT, True),
        Case(build, CHANNEL, "agent_data_channel", (SESSION,), NO_CONTEXT, True),
        Case(build, GET_ITEM, "read_hosts_table", (HOSTS_TABLE,), NO_CONTEXT, False),
        Case(build, PUT_ITEM, "write_hosts_table", (HOSTS_TABLE,), NO_CONTEXT, False),
        Case(build, GET_ITEM, "read_keys_table", (KEYS_TABLE,), NO_CONTEXT, False),
        Case(build, PUT_ITEM, "write_keys_table", (KEYS_TABLE,), NO_CONTEXT, False),
        Case(build, "ec2:DescribeSecurityGroups", "describe_seats", ("*",), NO_CONTEXT, False),
    )


CASES = _cases()

LAUNCHES = tuple((HOSTS_API, case.name) for case in CASES if case.role == HOSTS_API and case.action == RUN_INSTANCES)
# What the simulator takes from the script that, on a real call, a service supplies: untried here.
UNTRIED = (
    Untried(
        "EC2 giving a launch from the hosts' template its template, its instance type and its request's tags,"
        " and the image as the template's own, as these cases give them",
        LAUNCHES,
        VERIFICATION,
    ),
    Untried(
        "EC2 reading the seat's tag from the security group a launch names",
        ((HOSTS_API, "launch_small"), (HOSTS_API, "launch_group_without_seat_tag")),
        VERIFICATION,
    ),
    Untried(
        "EC2 marking the tags of a launch with the action that creates them",
        ((HOSTS_API, "tags_in_launch"), (HOSTS_API, "tags_outside_launch")),
        VERIFICATION,
    ),
    Untried(
        "Instance Connect giving the user and the instance's tags of a pushed key",
        ((HOSTS_API, "key_for_ubuntu"), (HOSTS_API, "key_for_root"), (HOSTS_API, "key_to_untagged_instance")),
        VERIFICATION,
    ),
    Untried(
        "Session Manager reading the instance's tag and the document of a session as it starts",
        (
            (HOSTS_API, "session_with_rhi_host_ssh"),
            (HOSTS_API, "session_with_aws_start_ssh_session"),
            (HOSTS_API, "session_with_shell"),
            (HOSTS_API, "session_on_untagged_instance"),
        ),
        S13,
    ),
    Untried(
        "Session Manager tagging a session with its starter's user ID, and whether a service that checks"
        " the channel's signature needs this grant or is satisfied by it",
        ((HOSTS_API, "channel_of_own_session"), (HOSTS_API, "channel_of_another_session")),
        S13,
    ),
    Untried(
        "Run Command reading the instance's tag when the enrolment is sent",
        ((HOST_ISSUER, "send_enrolment"), (HOST_ISSUER, "send_to_untagged_instance")),
        VERIFICATION,
    ),
    Untried(
        "EC2 reading the instance's tag when the sweeper ends it",
        ((SWEEPER, "terminate_tagged_instance"), (SWEEPER, "terminate_untagged_instance")),
        S17,
    ),
    Untried(
        "Image Builder tagging its build's instances, and the build instance's agent opening its channels",
        (
            (IMAGE_EXECUTION, "run_build_instance"),
            (IMAGE_EXECUTION, "end_build_instance"),
            (BUILD_INSTANCE, "agent_registers"),
            (BUILD_INSTANCE, "agent_control_channel"),
            (BUILD_INSTANCE, "agent_data_channel"),
        ),
        VERIFICATION,
    ),
)


def _prose() -> str:
    lines = [
        "",
        (
            "IAM's policy simulator evaluated each role's policies with the context each case gives by hand,"
            " and called no service. These cases rest on what a service supplies, which the simulator took"
            " from the script: they are untried here, each with what proves it instead."
        ),
        "",
    ]
    for untried in UNTRIED:
        named = ", ".join(f"`{role}` `{name}`" for role, name in untried.cases)
        lines.append(f"- {untried.rests_on} ({named}): {untried.proved_by}.")
    return "\n".join([*lines, ""])


PROSE = _prose()

SPIKE = Spike(
    "S18",
    "Every allowed case is allowed and every denied case denied",
    enumerations={
        "role": tuple(ROLES),
        "action": tuple(dict.fromkeys(case.action for case in CASES)),
        "case": tuple(dict.fromkeys(case.name for case in CASES)),
    },
)


# The stage, read.


def pages(method: Callable[..., Any], key_name: str, **arguments: Any) -> Iterator[dict[str, Any]]:
    """What every page of a listing call holds under `key_name`."""
    token = None
    while True:
        answer = method(**arguments, **({"NextToken": token} if token else {}))
        yield from answer.get(key_name, [])
        token = answer.get("NextToken")
        if not token:
            return


def read_stack(cloudformation: Any, name: str) -> tuple[str, dict[str, Any], dict[str, str]]:
    """A deployed stack's ID, its template, and the physical ID of each of its resources by the
    construct path the template records for it."""
    (stack,) = cloudformation.describe_stacks(StackName=name)["Stacks"]
    body = cloudformation.get_template(StackName=name, TemplateStage="Original")["TemplateBody"]
    template = json.loads(body) if isinstance(body, str) else dict(body)
    paths = {
        logical: resource.get("Metadata", {}).get(PATH_KEY)
        for logical, resource in template.get("Resources", {}).items()
    }
    physical = {
        paths[summary["LogicalResourceId"]]: summary["PhysicalResourceId"]
        for summary in pages(cloudformation.list_stack_resources, "StackResourceSummaries", StackName=name)
        if paths.get(summary["LogicalResourceId"]) and summary.get("PhysicalResourceId")
    }
    return stack["StackId"], template, physical


def _read(cloudformation: Any, name: str) -> tuple[str, dict[str, Any], dict[str, str]]:
    try:
        return read_stack(cloudformation, name)
    except CALL_ERRORS as error:
        raise Stop(UNREAD, error) from None


def family_of(template: Mapping[str, Any]) -> str | None:
    """The family of the hosts' instance types, from the hosts API's settings in the template."""
    for resource in template.get("Resources", {}).values():
        if resource.get("Metadata", {}).get(PATH_KEY) != API_FUNCTION_PATH:
            continue
        try:
            settings = json.loads(resource["Properties"]["Environment"]["Variables"][SETTINGS_VARIABLE])
        except (KeyError, TypeError, ValueError):
            return None
        family = settings.get("family") if isinstance(settings, dict) else None
        return family if isinstance(family, str) and family else None
    return None


def find(cloudformation: Any, region: str) -> Found:
    """The five roles and what the cases name, or `Stop` with the sentence of what is missing."""
    stack_id, template, hosts = _read(cloudformation, HOSTS_STACK)
    held = {resource.get("Metadata", {}).get(PATH_KEY) for resource in template.get("Resources", {}).values()}
    if LAUNCH_TEMPLATE_PATH not in held:
        raise Stop(PARKED)
    if any(path not in hosts for path in ROLES.values()):
        raise Stop(NO_ROLE)
    parts = stack_id.split(":")
    if len(parts) < 6 or not parts[1] or not parts[4]:
        raise Stop(UNREAD)
    partition, account = parts[1], parts[4]
    physical = {HOSTS_STACK: hosts}
    for name in (NETWORK_STACK, ACCESS_STACK):
        physical[name] = _read(cloudformation, name)[2]
    if any(path not in physical[stack] for stack, path in RESOURCES.values()):
        raise Stop(NO_RESOURCE)
    family = family_of(template)
    if family is None:
        raise Stop(NO_RESOURCE)

    def role_arn(name: str) -> str:
        return f"arn:{partition}:iam::{account}:role/{name}"

    ids = {label: physical[stack][path] for label, (stack, path) in RESOURCES.items()}
    ids["instance_role"] = role_arn(ids["instance_role"])
    roles = {role: role_arn(hosts[path]) for role, path in ROLES.items()}
    return Found(partition, account, region, roles, ids, family)


# The simulation.


def requests_of(case: Case, found: Found) -> list[dict[str, Any]]:
    """The simulator's requests of a case, one for each of its resources: its role alone, its action,
    the resource and the context given by hand."""
    values = found.values()
    entries = [
        {
            "ContextKeyName": entry.name,
            "ContextKeyValues": [value.format_map(values) for value in entry.values],
            "ContextKeyType": entry.type,
        }
        for entry in case.context
    ]
    return [
        {
            "PolicySourceArn": found.roles[case.role],
            "ActionNames": [case.action],
            "ResourceArns": [resource.format_map(values)],
            "ContextEntries": entries,
        }
        for resource in case.resources
    ]


def simulate(iam: Any, case: Case, found: Found) -> bool:
    """Whether IAM allows the case: every one of its resources allowed."""
    decisions = [
        result.get("EvalDecision")
        for request in requests_of(case, found)
        for result in iam.simulate_principal_policy(**request).get("EvaluationResults", [])
    ]
    return bool(decisions) and all(decision == "allowed" for decision in decisions)


def rows_of(outcomes: Sequence[tuple[Case, bool]]) -> list[Row]:
    """One row `allowed` for each case, labelled with its role, its action and its name."""
    return [
        Row("allowed", allowed, labels={"role": case.role, "action": case.action, "case": case.name})
        for case, allowed in outcomes
    ]


def verdict_of(outcomes: Sequence[tuple[Case, bool]]) -> str:
    """`pass` when every case of the table was simulated and is as the table says."""
    every = len(outcomes) == len(CASES) and all(allowed == case.allowed for case, allowed in outcomes)
    return "pass" if every else "fail"


class Parser(argparse.ArgumentParser):
    """The command's arguments, of which there are none but `--help`: what it is given and does
    not take is refused with a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{NO_ARGUMENT}\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    checkout: Path = hosts_record.REPO,
    session: Any = None,
    out: Callable[[str], object] = say,
) -> int:
    """Simulate every case and record the run: 0 when it passed, 1 when it failed or IAM did not
    answer, 2 when the script did not start or the record refused the run."""
    Parser(
        prog=NAME,
        description=(
            "Spike S18: find the hosts stack's five roles, ask IAM's policy simulator about each case"
            " of the table with your own AWS credentials, and record the run in docs/measurements/s18.md."
        ),
    ).parse_args(sys.argv[1:] if argv is None else argv)
    try:
        hosts_record.require_committed(checkout)
    except hosts_record.Refused as refusal:
        out(f"not started: {refusal}")
        return 2

    out(f"{SPIKE.id}, run {RUN}")
    try:
        session = hosts_fixture.default_session() if session is None else session
        region = session.region_name
        if session.get_credentials() is None or not region:
            raise Stop(hosts_fixture.Refusal.NO_CREDENTIALS.value)
        cloudformation, iam = session.client("cloudformation"), session.client("iam")
    except Stop as stop:
        out(f"not started: {stop.sentence}")
        return 2
    except CALL_ERRORS as error:
        out(f"not started: {hosts_fixture.Refusal.NO_CREDENTIALS.value} ({type(error).__name__})")
        return 2
    try:
        found = find(cloudformation, region)
    except Stop as stop:
        out(f"not started: {stop.sentence}" + (f" ({stop.error})" if stop.error else ""))
        return 2

    outcomes: list[tuple[Case, bool]] = []
    try:
        for case in CASES:
            allowed = simulate(iam, case, found)
            outcomes.append((case, allowed))
            mark = "" if allowed == case.allowed else " (not as the table says)"
            out(f"{case.role} {case.action} {case.name}: {'allowed' if allowed else 'denied'}{mark}")
    except CALL_ERRORS as error:
        out(f"{NOT_SIMULATED} ({type(error).__name__})")
        return 1

    verdict = verdict_of(outcomes)
    out(f"verdict: {verdict}")
    try:
        hosts_record.record_run(SPIKE, RUN, verdict, rows_of(outcomes), checkout=checkout, prose=PROSE)
    except hosts_record.Refused as refusal:
        out(f"not recorded: {refusal}")
        return 2
    except CALL_ERRORS as error:
        # The words of an error of the file system name a path: only its class is printed.
        out(f"not recorded ({type(error).__name__})")
        return 2
    out(f"recorded in {RECORD.as_posix()}")
    return 0 if verdict == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
