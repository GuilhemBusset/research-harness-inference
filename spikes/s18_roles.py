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
the run reads, the context IAM is given, the request's and each resource's own (a tag goes with
the resource that carries it, and only the resources the launch template gives are its own), and
whether it must be allowed. A case is simulated against its role alone, one request for each of its
resources, every page of IAM's answer read, and is allowed only when IAM allows every one.

**The record.** `docs/measurements/s18.md`, written with `hosts_record.record_run`: the run `RUN`,
with one row `allowed`, true or false, for each case, labelled with its role, its action and its
name, each from the module's fixed lists. The run passes when every case is as the table says, and
fails otherwise. The list of untried cases (`PROSE`) is the script's part of the prose after the
front matter: a run writes it again, and what the owner wrote around it stays.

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
VOLUME = f"{EC2}:volume/*"
INTERFACE = f"{EC2}:network-interface/*"
PRIVATE_SUBNET = f"{EC2}:subnet/{{private_subnet}}"
PUBLIC_SUBNET = f"{EC2}:subnet/{{public_subnet}}"
SEAT_GROUP = f"{EC2}:security-group/{{seat_group}}"
IMAGE_GROUP = f"{EC2}:security-group/{{image_group}}"
IMAGE = "arn:{partition}:ec2:{region}::image/*"
SESSION = f"{SSM}:session/rhi-s18"
HOSTS_TABLE = "arn:{partition}:dynamodb:{region}:{account}:table/{hosts_table}"
KEYS_TABLE = "arn:{partition}:dynamodb:{region}:{account}:table/{keys_table}"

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
class Target:
    """One resource of a case's request, and the context that is the resource's own: its tags, or
    whether it comes from the launch template. IAM is given it only with this resource."""

    arn: str
    context: tuple[Key, ...] = ()


def at(arn: str, *context: Key) -> Target:
    return Target(arn, context)


@dataclass(frozen=True)
class Case:
    """One case of the table: a role, an action, a name, the resources of its request, each with its
    own context, the context of the request given by hand, and whether IAM must allow it."""

    role: str
    action: str
    name: str
    resources: tuple[Target, ...]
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


# The context of the cases, by hand. What is the request's goes with every resource of a case;
# what is a resource's own (its tags, whether the template names it) goes with that resource alone.
HOST_TAGGED = key(f"aws:ResourceTag/{HOST_TAG}", "1")
SSM_HOST_TAGGED = key(f"ssm:resourceTag/{HOST_TAG}", "1")
SEAT_TAGGED = key(f"aws:ResourceTag/{SEAT_TAG}", "1")
FROM_TEMPLATE = key("ec2:IsLaunchTemplateResource", "true", kind="boolean")
NOT_FROM_TEMPLATE = key("ec2:IsLaunchTemplateResource", "false", kind="boolean")
NO_CONTEXT: tuple[Key, ...] = ()


def launch(
    size: str = "small", *, subnet: str = PRIVATE_SUBNET, group: Target | None = None, template: str = TEMPLATE
) -> tuple[Target, ...]:
    """The resources of a launch from a template, of a size, as the hosts API makes it: the template
    gives the image, the volume and the interface, the call the subnet and the seat's group."""
    return (
        at(template),
        at(INSTANCE, key("ec2:InstanceType", f"{{{size}}}"), NOT_FROM_TEMPLATE),
        at(VOLUME, FROM_TEMPLATE),
        at(INTERFACE, FROM_TEMPLATE),
        at(subnet, NOT_FROM_TEMPLATE),
        group or at(SEAT_GROUP, SEAT_TAGGED, NOT_FROM_TEMPLATE),
        at(IMAGE, FROM_TEMPLATE),
    )


def tagged_with(*tag_keys: str, template: str = TEMPLATE) -> tuple[Key, ...]:
    """The context of a launch's request: the template it names, and the tags of its request."""
    return (
        key("ec2:LaunchTemplate", template),
        *(key(f"aws:RequestTag/{tag}", "1") for tag in tag_keys),
        key("aws:TagKeys", *tag_keys, kind="stringList"),
    )


LAUNCH = launch()
LAUNCH_CONTEXT = tagged_with(HOST_TAG, SEAT_TAG)
TAGS_IN_LAUNCH = (key("ec2:CreateAction", "RunInstances"), *LAUNCH_CONTEXT[1:])
OWN_USER = key("aws:userid", OWN_USER_ID)
OWN_SESSION = at(SESSION, key(f"ssm:resourceTag/{SESSION_OWNER_TAG}", OWN_USER_ID))
OTHER_SESSION = at(SESSION, key(f"ssm:resourceTag/{SESSION_OWNER_TAG}", OTHER_USER_ID))
TAGGED_INSTANCE = at(INSTANCE, HOST_TAGGED)
SSM_TAGGED_INSTANCE = at(INSTANCE, SSM_HOST_TAGGED)
SSH_SESSION = (SSM_TAGGED_INSTANCE, at(f"{SSM}:document/{SSH_DOCUMENT}"))
ENROLMENT = (at(f"{SSM}:document/{ENROL_DOCUMENT}"), SSM_TAGGED_INSTANCE)
BUILD_REQUEST = (key(f"aws:RequestTag/{BUILD_TAG}", BUILD_TAG_VALUE),)
BUILD_INSTANCE_TAG = key(f"aws:ResourceTag/{BUILD_TAG}", BUILD_TAG_VALUE)


def build_launch(group: Target | None = None) -> tuple[Target, ...]:
    """The resources of a build's instance as Image Builder starts it: no template, the build's
    subnet and, unless another is given, the build's group."""
    return (at(INSTANCE), at(VOLUME), at(INTERFACE), at(PRIVATE_SUBNET), group or at(IMAGE_GROUP), at(IMAGE))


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
# The agent's channels, the four operations of Session Manager's messages (`rhi.pools.role`).
AGENT_CHANNELS = {
    "ssmmessages:CreateControlChannel": "agent_creates_control_channel",
    "ssmmessages:CreateDataChannel": "agent_creates_data_channel",
    "ssmmessages:OpenControlChannel": "agent_opens_control_channel",
    "ssmmessages:OpenDataChannel": "agent_opens_data_channel",
}


def _cases() -> tuple[Case, ...]:
    api, sweeper, issuer, image, build = HOSTS_API, SWEEPER, HOST_ISSUER, IMAGE_EXECUTION, BUILD_INSTANCE
    other_template = f"{EC2}:launch-template/{OTHER_TEMPLATE}"
    shell = (SSM_TAGGED_INSTANCE, at(f"{SSM}:document/SSM-SessionManagerRunShell"))
    aws_ssh = (SSM_TAGGED_INSTANCE, at("arn:{partition}:ssm:{region}::document/AWS-StartSSHSession"))
    run_shell = (at("arn:{partition}:ssm:{region}::document/AWS-RunShellScript"), SSM_TAGGED_INSTANCE)
    seat_group = (at(SEAT_GROUP, SEAT_TAGGED),)
    to_lambda = key("iam:PassedToService", "lambda.amazonaws.com")
    hosts_template = (at(TEMPLATE), *build_launch()[:-1], at(IMAGE, FROM_TEMPLATE))
    keys_table, hosts_table = (at(KEYS_TABLE),), (at(HOSTS_TABLE),)
    instance, ubuntu = (at(INSTANCE),), key("ec2:osuser", "ubuntu")
    return (
        # The hosts API: a launch from the template, of each of the four types, and what lies near it.
        *(Case(api, RUN_INSTANCES, f"launch_{size}", launch(size), LAUNCH_CONTEXT, True) for size in SUFFIXES),
        Case(api, RUN_INSTANCES, "launch_other_type", launch("other_type"), LAUNCH_CONTEXT, False),
        Case(
            api,
            RUN_INSTANCES,
            "launch_other_template",
            launch(template=other_template),
            tagged_with(HOST_TAG, SEAT_TAG, template=other_template),
            False,
        ),
        Case(api, RUN_INSTANCES, "launch_third_tag_key", LAUNCH, tagged_with(HOST_TAG, SEAT_TAG, THIRD_TAG), False),
        Case(api, RUN_INSTANCES, "launch_without_seat_tag_key", LAUNCH, tagged_with(HOST_TAG), False),
        Case(api, RUN_INSTANCES, "launch_other_subnet", launch(subnet=PUBLIC_SUBNET), LAUNCH_CONTEXT, False),
        Case(
            api,
            RUN_INSTANCES,
            "launch_group_without_seat_tag",
            launch(group=at(IMAGE_GROUP, NOT_FROM_TEMPLATE)),
            LAUNCH_CONTEXT,
            False,
        ),
        Case(api, CREATE_TAGS, "tags_in_launch", instance, TAGS_IN_LAUNCH, True),
        Case(api, CREATE_TAGS, "tags_outside_launch", instance, TAGS_IN_LAUNCH[1:], False),
        Case(api, "ec2:DeleteTags", "delete_host_tag", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        Case(api, PASS_ROLE, "pass_instance_role_to_ec2", (at("{instance_role}"),), (TO_EC2,), True),
        Case(api, PASS_ROLE, "pass_other_role", (at("{build_role}"),), (TO_EC2,), False),
        Case(api, PASS_ROLE, "pass_to_other_service", (at("{instance_role}"),), (to_lambda,), False),
        Case(api, KEY_PUSH, "key_for_ubuntu", (TAGGED_INSTANCE,), (ubuntu,), True),
        Case(api, KEY_PUSH, "key_for_root", (TAGGED_INSTANCE,), (key("ec2:osuser", "root"),), False),
        Case(api, KEY_PUSH, "key_to_untagged_instance", instance, (ubuntu,), False),
        Case(api, START_SESSION, "session_with_rhi_host_ssh", SSH_SESSION, NO_CONTEXT, True),
        Case(api, START_SESSION, "session_with_aws_start_ssh_session", aws_ssh, NO_CONTEXT, False),
        Case(api, START_SESSION, "session_with_shell", shell, NO_CONTEXT, False),
        Case(api, START_SESSION, "session_on_untagged_instance", (at(INSTANCE), SSH_SESSION[1]), NO_CONTEXT, False),
        Case(api, CHANNEL, "channel_of_own_session", (OWN_SESSION,), (OWN_USER,), True),
        Case(api, CHANNEL, "channel_of_another_session", (OTHER_SESSION,), (OWN_USER,), False),
        Case(api, "ssm:ResumeSession", "resume_own_session", (OWN_SESSION,), (OWN_USER,), False),
        Case(api, "ssm:TerminateSession", "terminate_own_session", (OWN_SESSION,), (OWN_USER,), False),
        Case(api, SEND_COMMAND, "send_enrolment", ENROLMENT, NO_CONTEXT, False),
        Case(api, TERMINATE, "terminate_host", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        Case(api, "ec2:StopInstances", "stop_host", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        Case(api, "ec2:StartInstances", "start_host", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        Case(api, "ec2:ModifyInstanceAttribute", "modify_host", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        Case(api, "ec2:AuthorizeSecurityGroupIngress", "open_seat_group", seat_group, NO_CONTEXT, False),
        Case(api, PUT_ITEM, "write_hosts_table", hosts_table, NO_CONTEXT, True),
        Case(api, GET_ITEM, "read_keys_table", keys_table, NO_CONTEXT, True),
        Case(api, PUT_ITEM, "write_keys_table", keys_table, NO_CONTEXT, False),
        # The sweeper.
        Case(sweeper, TERMINATE, "terminate_tagged_instance", (TAGGED_INSTANCE,), NO_CONTEXT, True),
        Case(sweeper, TERMINATE, "terminate_untagged_instance", instance, NO_CONTEXT, False),
        Case(sweeper, RUN_INSTANCES, "launch_small", LAUNCH, LAUNCH_CONTEXT, False),
        Case(sweeper, START_SESSION, "session_with_rhi_host_ssh", SSH_SESSION, NO_CONTEXT, False),
        Case(sweeper, SEND_COMMAND, "send_enrolment", ENROLMENT, NO_CONTEXT, False),
        Case(sweeper, PUT_ITEM, "write_hosts_table", hosts_table, NO_CONTEXT, True),
        Case(sweeper, GET_ITEM, "read_keys_table", keys_table, NO_CONTEXT, True),
        Case(sweeper, PUT_ITEM, "write_keys_table", keys_table, NO_CONTEXT, False),
        # The host issuer.
        Case(issuer, SEND_COMMAND, "send_enrolment", ENROLMENT, NO_CONTEXT, True),
        Case(issuer, SEND_COMMAND, "send_other_document", run_shell, NO_CONTEXT, False),
        Case(issuer, SEND_COMMAND, "send_to_untagged_instance", (ENROLMENT[0], at(INSTANCE)), NO_CONTEXT, False),
        Case(issuer, RUN_INSTANCES, "launch_small", LAUNCH, LAUNCH_CONTEXT, False),
        Case(issuer, TERMINATE, "terminate_host", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        Case(issuer, START_SESSION, "session_with_rhi_host_ssh", SSH_SESSION, NO_CONTEXT, False),
        Case(issuer, PUT_ITEM, "write_keys_table", keys_table, NO_CONTEXT, True),
        # The image's execution role: a build's instance, run and ended, and the hosts' launch near it.
        Case(image, RUN_INSTANCES, "run_build_instance", build_launch(), BUILD_REQUEST, True),
        Case(image, TERMINATE, "end_build_instance", (at(INSTANCE, BUILD_INSTANCE_TAG),), NO_CONTEXT, True),
        Case(
            image,
            RUN_INSTANCES,
            "launch_from_hosts_template",
            hosts_template,
            (*BUILD_REQUEST, key("ec2:LaunchTemplate", TEMPLATE)),
            False,
        ),
        Case(image, RUN_INSTANCES, "launch_into_seat_group", build_launch(seat_group[0]), BUILD_REQUEST, False),
        Case(image, TERMINATE, "end_host", (TAGGED_INSTANCE,), NO_CONTEXT, False),
        # The build instance's role: the agent's channels, and nothing of the tables or the seats.
        Case(build, "ssm:UpdateInstanceInformation", "agent_registers", instance, NO_CONTEXT, True),
        # Only the data channel has a resource type: the other three are granted, and tried, on all.
        *(
            Case(build, action, name, (at(SESSION),) if action == CHANNEL else (at("*"),), NO_CONTEXT, True)
            for action, name in AGENT_CHANNELS.items()
        ),
        Case(build, GET_ITEM, "read_hosts_table", hosts_table, NO_CONTEXT, False),
        Case(build, PUT_ITEM, "write_hosts_table", hosts_table, NO_CONTEXT, False),
        Case(build, GET_ITEM, "read_keys_table", keys_table, NO_CONTEXT, False),
        Case(build, PUT_ITEM, "write_keys_table", keys_table, NO_CONTEXT, False),
        Case(build, "ec2:DescribeSecurityGroups", "describe_seats", (at("*"),), NO_CONTEXT, False),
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
            *((BUILD_INSTANCE, name) for name in AGENT_CHANNELS.values()),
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


def _entries(keys: Sequence[Key], values: Mapping[str, str]) -> list[dict[str, Any]]:
    return [
        {
            "ContextKeyName": entry.name,
            "ContextKeyValues": [value.format_map(values) for value in entry.values],
            "ContextKeyType": entry.type,
        }
        for entry in keys
    ]


def requests_of(case: Case, found: Found) -> list[dict[str, Any]]:
    """The simulator's requests of a case, one for each of its resources: its role alone, its action,
    the resource, and the context given by hand, the request's and the resource's own."""
    values = found.values()
    return [
        {
            "PolicySourceArn": found.roles[case.role],
            "ActionNames": [case.action],
            "ResourceArns": [target.arn.format_map(values)],
            "ContextEntries": _entries((*case.context, *target.context), values),
        }
        for target in case.resources
    ]


class Unanswered(Exception):
    """IAM's answer to a request is not whole: no decision for its resource, or a page that names
    no next one."""


def _decision(result: Mapping[str, Any], resource: str) -> str:
    """IAM's decision on the resource in one result: the resource's own when the result lists it
    among its resource-specific results, else the action's, which a request of one resource
    makes the resource's (IAM may name the resource type's pattern rather than the resource)."""
    own = [
        str(specific.get("EvalResourceDecision"))
        for specific in result.get("ResourceSpecificResults") or []
        if specific.get("EvalResourceName") == resource
    ]
    return own[0] if len(own) == 1 else str(result.get("EvalDecision"))


def decision_of(iam: Any, request: Mapping[str, Any]) -> list[str]:
    """IAM's decisions on a request's resource, from every page of its answer."""
    (action,), (resource,) = request["ActionNames"], request["ResourceArns"]
    decisions: list[str] = []
    marker: str | None = None
    while True:
        answer = iam.simulate_principal_policy(**request, **({"Marker": marker} if marker else {}))
        decisions += [
            _decision(result, resource)
            for result in answer.get("EvaluationResults", [])
            if result.get("EvalActionName") == action
        ]
        if not answer.get("IsTruncated"):
            break
        marker = answer.get("Marker")
        if not marker:
            raise Unanswered
    if not decisions:
        raise Unanswered
    return decisions


def simulate(iam: Any, case: Case, found: Found) -> bool:
    """Whether IAM allows the case: every one of its resources allowed, on the whole of its answers."""
    decisions = [decision for request in requests_of(case, found) for decision in decision_of(iam, request)]
    return all(decision == "allowed" for decision in decisions)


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
    except (*CALL_ERRORS, Unanswered) as error:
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
