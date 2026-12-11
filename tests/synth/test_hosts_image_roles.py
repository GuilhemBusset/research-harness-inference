"""The two roles of the hosts' image build and the build's log group (agent hosts design, sections
4.2 and 8.4): the execution role, trusted by Image Builder alone, that may pass the build
instance's role alone and whose own policy starts an instance with no launch template, subnet or
security group; the build instance's role, trusted by EC2 alone, with its channels, the tooling
and its log; one profile; the log group of a fixed name, which a parked stage keeps without the
roles (section 8.5).

Each role is named by two policies: the one `rhi.hosts.image_roles` gives it, read here, and the
grant of the image's construct on its own resources, the build's subnet and security group among
them, which `test_hosts_image.py` reads.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
ACKNOWLEDGED = REPO / "tests" / "policy" / "acknowledged" / "hosts_image_roles.toml"
TAG = {"Key": "rhi-instance-role", "Value": "image-build"}
AGENT_ACTIONS = {
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
}
LOG_ACTIONS = {"logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"}
LOG_GROUP_NAME = "/rhi/hosts/image"
ROLE = "AWS::IAM::Role"
POLICY = "AWS::IAM::Policy"
# The resources that attach a policy to a role, each with its property that names the role.
ATTACHED = {POLICY: "Roles", "AWS::IAM::ManagedPolicy": "Roles", "AWS::IAM::RolePolicy": "RoleName"}
PROFILE = "AWS::IAM::InstanceProfile"
LOG_GROUP = "AWS::Logs::LogGroup"
# In the deploying account and region, and in the deploying region: an image and a snapshot have
# an ARN with no account.
OWNED = "arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:"
OF_THE_REGION = "arn:${AWS::Partition}:ec2:${AWS::Region}::"
TAGGED_IN_THE_REQUEST = {"StringEquals": {"aws:RequestTag/CreatedBy": "EC2 Image Builder"}}
CARRIES_THE_TAG = {"StringEquals": {"aws:ResourceTag/CreatedBy": "EC2 Image Builder"}}
IN_THIS_REGION = {"StringEquals": {"aws:RequestedRegion": {"Ref": "AWS::Region"}}}


def of_type(template: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {name: r.get("Properties", {}) for name, r in template.get("Resources", {}).items() if r["Type"] == kind}


def trusted_by(properties: dict[str, Any]) -> Any:
    """The one principal of a role's trust, which allows it to assume the role and nothing else."""
    (trust,) = properties["AssumeRolePolicyDocument"]["Statement"]
    assert {key: value for key, value in trust.items() if key != "Principal"} == {
        "Effect": "Allow",
        "Action": "sts:AssumeRole",
    }
    return trust["Principal"]


def text(value: Any) -> str:
    """A resource of a statement as `Fn::Sub` would write it."""
    if isinstance(value, str):
        return value
    ((function, argument),) = value.items()
    if function == "Fn::Join":
        return argument[0].join(text(part) for part in argument[1])
    return "${" + (argument if function == "Ref" else ".".join(argument)) + "}"


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stage = app.node.find_child("Rhi")
    stack = stage.hosts  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / stack.template_file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


@pytest.fixture(scope="module")
def build_role(hosts: dict[str, Any]) -> str:
    """The build instance's role, the stack's one role that carries its tag, by its logical ID."""
    (name,) = [name for name, properties in of_type(hosts, ROLE).items() if TAG in properties.get("Tags", [])]
    return name


@pytest.fixture(scope="module")
def execution_role(hosts: dict[str, Any]) -> str:
    """The execution role, the one role of the stage that Image Builder may assume, by its logical ID."""
    (name,) = [
        n for n, p in of_type(hosts, ROLE).items() if "imagebuilder" in json.dumps(p["AssumeRolePolicyDocument"])
    ]
    return name


@pytest.fixture(scope="module")
def log_group(hosts: dict[str, Any]) -> str:
    (name,) = [name for name, p in of_type(hosts, LOG_GROUP).items() if p.get("LogGroupName") == LOG_GROUP_NAME]
    return name


# What tells the policy `rhi.hosts.image_roles` gives a role from the grant of the image's
# construct: the image's is a child of that construct, whose ID starts its logical ID.
IMAGE_S_GRANT = "HostImage"


def statements_of(hosts: dict[str, Any], role: str) -> list[dict[str, Any]]:
    """The statements of the policy `rhi.hosts.image_roles` gives a role, which holds no policy of
    its own: the one policy that names it beside the grant of the image's construct."""
    properties = of_type(hosts, ROLE)[role]
    assert "ManagedPolicyArns" not in properties
    assert "Policies" not in properties
    naming = {name: p for name, p in of_type(hosts, POLICY).items() if {"Ref": role} in p["Roles"]}
    assert len(naming) == 2
    (policy,) = [p for name, p in naming.items() if not name.startswith(IMAGE_S_GRANT)]
    assert policy["Roles"] == [{"Ref": role}]
    return policy["PolicyDocument"]["Statement"]


def held_by(hosts: dict[str, Any], role: str) -> list[dict[str, Any]]:
    """The statements of every policy a role holds, whichever resource attaches it: the role has
    no policy in its own properties, inline or by ARN."""
    properties = of_type(hosts, ROLE)[role]
    assert "ManagedPolicyArns" not in properties
    assert "Policies" not in properties
    return [
        statement
        for kind, naming in ATTACHED.items()
        for policy in of_type(hosts, kind).values()
        if role in json.dumps(policy.get(naming))
        for statement in as_list(policy["PolicyDocument"]["Statement"])
    ]


def allows(written: str, action: str) -> bool:
    """Whether an action as a statement writes it allows an action, as IAM reads it: in any case,
    `*` for any characters and `?` for one."""
    pattern = re.escape(written).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(pattern, action, re.IGNORECASE) is not None


def named_by(statements: list[dict[str, Any]], action: str) -> set[tuple[frozenset[str], str]]:
    """What the statements that allow an action name, each with its condition, written as JSON."""
    return {
        (
            frozenset(text(resource) for resource in as_list(statement["Resource"])),
            condition(statement.get("Condition")),
        )
        for statement in statements
        if any(allows(written, action) for written in as_list(statement["Action"]))
    }


def condition(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def on(*resources: str, under: Any = None) -> tuple[frozenset[str], str]:
    return frozenset(resources), condition(under)


def test_the_build_instance_role_holds_its_channels_the_tooling_and_its_log_and_nothing_else(
    hosts: dict[str, Any], build_role: str, log_group: str
) -> None:
    properties = of_type(hosts, ROLE)[build_role]
    assert trusted_by(properties) == {"Service": "ec2.amazonaws.com"}
    statements = statements_of(hosts, build_role)
    # Three statements, and no action beside theirs: the session shares the template, so it is read
    # and not changed.
    assert len(statements) == 3
    assert all(
        statement["Effect"] == "Allow" and set(statement) <= {"Effect", "Action", "Resource"}
        for statement in statements
    )
    for action in AGENT_ACTIONS:
        assert named_by(statements, action) == {on("*")}, action
    assert named_by(statements, "s3:GetObject") == {on("arn:${AWS::Partition}:s3:::ec2imagebuilder*")}
    for action in LOG_ACTIONS:
        assert named_by(statements, action) == {on("${" + log_group + ".Arn}")}, action
    allowed = {action for statement in statements for action in as_list(statement["Action"])}
    assert allowed == AGENT_ACTIONS | LOG_ACTIONS | {"s3:GetObject"}


def test_one_instance_profile_names_the_build_instance_role(hosts: dict[str, Any], build_role: str) -> None:
    (profile,) = [p for p in of_type(hosts, PROFILE).values() if {"Ref": build_role} in p["Roles"]]
    assert profile["Roles"] == [{"Ref": build_role}]


def test_the_execution_role_is_image_builder_s_alone_and_passes_the_build_instance_role_alone_to_ec2(
    hosts: dict[str, Any], execution_role: str, build_role: str
) -> None:
    assert trusted_by(of_type(hosts, ROLE)[execution_role]) == {"Service": "imagebuilder.amazonaws.com"}
    statements = statements_of(hosts, execution_role)
    (passes,) = [statement for statement in statements if "iam:" in json.dumps(statement["Action"])]
    assert passes == {
        "Effect": "Allow",
        "Action": "iam:PassRole",
        "Resource": {"Fn::GetAtt": [build_role, "Arn"]},
        "Condition": {"StringEquals": {"iam:PassedToService": "ec2.amazonaws.com"}},
    }


def test_the_start_of_an_instance_names_no_launch_template_subnet_or_security_group(
    hosts: dict[str, Any], execution_role: str
) -> None:
    # The role's own policy: the subnet and the group are the grant of the image's construct.
    statements = statements_of(hosts, execution_role)
    # What a start reads and creates, by pattern: the instance and its volumes only in a call that
    # tags them as Image Builder's.
    assert named_by(statements, "ec2:RunInstances") == {
        on(OF_THE_REGION + "image/*", OF_THE_REGION + "snapshot/*", OWNED + "network-interface/*"),
        on(OWNED + "instance/*", OWNED + "volume/*", under=TAGGED_IN_THE_REQUEST),
    }
    # And no statement of the role names one, for any action.
    named = {text(resource) for statement in statements for resource in as_list(statement["Resource"])}
    assert not [name for name in named if any(kind in name for kind in ("launch-template", "subnet", "security-group"))]


def test_what_a_build_creates_is_named_by_pattern_here_and_acted_on_by_its_tag(
    hosts: dict[str, Any], execution_role: str, log_group: str
) -> None:
    statements = statements_of(hosts, execution_role)
    instances = on(OWNED + "instance/*", under=CARRIES_THE_TAG)
    images = OF_THE_REGION + "image/*"
    for action in ("ec2:StartInstances", "ec2:StopInstances", "ec2:TerminateInstances"):
        assert named_by(statements, action) == {instances}, action
    assert named_by(statements, "ec2:CreateImage") == {
        on(images, OF_THE_REGION + "snapshot/*", under=TAGGED_IN_THE_REQUEST),
        instances,
    }
    # The image a new one replaces, and its snapshots: the deletion settings remove both.
    assert named_by(statements, "ec2:DeregisterImage") == {on(images, under=CARRIES_THE_TAG)}
    assert named_by(statements, "ec2:DeleteSnapshot") == {on(OF_THE_REGION + "snapshot/*", under=CARRIES_THE_TAG)}
    # Run Command in two statements: AWS's document by its ARN, and the instances by their tag.
    assert named_by(statements, "ssm:SendCommand") == {
        on("arn:${AWS::Partition}:ssm:${AWS::Region}::document/AWS-RunShellScript"),
        instances,
    }
    assert named_by(statements, "logs:PutLogEvents") == {on("${" + log_group + ".Arn}")}
    # Every resource the role names is `*`, the log group or the role by reference, or an ARN of
    # the deploying region, with the deploying account where an ARN of its kind holds one.
    for statement in statements:
        for resource in as_list(statement["Resource"]):
            name = text(resource)
            assert name == "*" or name.endswith(".Arn}") or "${AWS::Region}" in name, name
            assert ":*:" not in name, name


# AWS's policy for Image Builder's lifecycle execution, version 1, beyond the deletion of an AMI,
# its snapshots and Image Builder's image of it: the lifecycle's rules and their undoing, the
# removal of a tag, the images of ECR, and the reading of every resource's tags.
LEFT_OUT_OF_THE_LIFECYCLE_POLICY = {
    "ec2:EnableImage",
    "ec2:EnableImageDeprecation",
    "ec2:DisableImageDeprecation",
    "ec2:DeleteTags",
    "ecr:BatchGetImage",
    "ecr:BatchDeleteImage",
    "tag:GetResources",
}
DELETE_IMAGE = "imagebuilder:DeleteImage"
# Image Builder's images of every recipe of the hosts' image, in the deploying account and region.
HOSTS_IMAGES = "arn:${AWS::Partition}:imagebuilder:${AWS::Region}:${AWS::AccountId}:image/rhi-hosts-image-*"


def given(hosts: dict[str, Any], role: str) -> list[dict[str, Any]]:
    """The statements the template gives a role: its inline policies, the managed policies its own
    properties name, and every policy that names the role. A managed policy the template does not
    hold cannot be read, so it is refused."""
    named = json.dumps(role)
    properties = of_type(hosts, ROLE)[role]
    inline = [policy["PolicyDocument"] for policy in properties.get("Policies", [])]
    managed = of_type(hosts, "AWS::IAM::ManagedPolicy")
    arns = as_list(properties.get("ManagedPolicyArns", []))
    assert all(in_template(arn, managed) for arn in arns), (role, arns)
    of_the_role = [managed[arn["Ref"]]["PolicyDocument"] for arn in arns]
    attached = [
        policy["PolicyDocument"]
        for kind, naming in ATTACHED.items()
        for policy in of_type(hosts, kind).values()
        if named in json.dumps(policy.get(naming))
    ]
    return [statement for document in inline + of_the_role + attached for statement in as_list(document["Statement"])]


def in_template(arn: Any, managed: dict[str, dict[str, Any]]) -> bool:
    """Whether a role's managed policy ARN is a reference to a managed policy of the template."""
    return isinstance(arn, dict) and arn.keys() == {"Ref"} and arn["Ref"] in managed


def deletes_an_image(statement: dict[str, Any]) -> bool:
    return statement["Effect"] == "Allow" and any(
        allows(written, DELETE_IMAGE) for written in as_list(statement.get("Action", "*"))
    )


def test_image_builder_s_image_is_deleted_for_the_hosts_recipes_alone(
    hosts: dict[str, Any], execution_role: str
) -> None:
    held = held_by(hosts, execution_role)
    # One statement of its own: the deletion alone, allowed on the hosts' images, under no condition.
    deletes = [s for s in held if any(allows(w, DELETE_IMAGE) for w in as_list(s.get("Action", "*")))]
    assert len(deletes) == 1, deletes
    (statement,) = deletes
    assert statement.keys() == {"Effect", "Action", "Resource"}
    assert statement["Effect"] == "Allow"
    assert as_list(statement["Action"]) == [DELETE_IMAGE]
    assert [text(resource) for resource in as_list(statement["Resource"])] == [HOSTS_IMAGES]
    # No other action of Image Builder, however it is written.
    of_image_builder = [
        written
        for s in held
        for written in as_list(s.get("Action", "*"))
        if allows(written.split(":")[0], "imagebuilder")
    ]
    assert of_image_builder == [DELETE_IMAGE]
    # And no other role of the hosts' template deletes an image of Image Builder.
    others = [role for role in of_type(hosts, ROLE) if role != execution_role]
    assert not [role for role in others if any(deletes_an_image(s) for s in given(hosts, role))]


@pytest.mark.parametrize(
    "widening",
    [
        "every image",
        "a condition",
        "a deny",
        "beside another action",
        "another action",
        "another role",
        "another role by its managed policies",
    ],
)
def test_a_wider_deletion_of_image_builder_s_image_is_refused(
    hosts: dict[str, Any], execution_role: str, build_role: str, widening: str
) -> None:
    widened = copy.deepcopy(hosts)
    (statement,) = [s for s in held_by(widened, execution_role) if s["Action"] == DELETE_IMAGE]
    one_more = {"Effect": "Allow", "Action": DELETE_IMAGE, "Resource": "*"}
    grantee = execution_role
    if widening == "every image":
        statement["Resource"] = "*"
    elif widening == "a condition":
        statement["Condition"] = CARRIES_THE_TAG
    elif widening == "a deny":
        statement["Effect"] = "Deny"
    elif widening == "beside another action":
        statement["Action"] = [DELETE_IMAGE, "ec2:DescribeImages"]
    elif widening == "another action":
        one_more["Action"] = "imagebuilder:Get*"
    else:
        grantee = build_role
    properties = {"Roles": [{"Ref": grantee}], "PolicyDocument": {"Statement": [one_more]}}
    if widening in ("another action", "another role"):
        widened["Resources"]["OneMoreGrant"] = {"Type": POLICY, "Properties": properties}
    if widening == "another role by its managed policies":
        # A managed policy that names no role, which the build role names among its own.
        managed = {"PolicyDocument": {"Statement": [one_more]}}
        widened["Resources"]["OneMoreGrant"] = {"Type": "AWS::IAM::ManagedPolicy", "Properties": managed}
        role = widened["Resources"][build_role]["Properties"]
        role.setdefault("ManagedPolicyArns", []).append({"Ref": "OneMoreGrant"})
    with pytest.raises(AssertionError):
        test_image_builder_s_image_is_deleted_for_the_hosts_recipes_alone(widened, execution_role)


def test_an_image_s_deletion_acts_only_on_what_carries_image_builder_s_tag(
    hosts: dict[str, Any], execution_role: str
) -> None:
    # What the role holds: its own policy, the grant of the image's construct, and any other
    # policy the template would attach to it.
    held = held_by(hosts, execution_role)
    # Each statement allows the actions it lists on the resources it lists.
    assert all(s["Effect"] == "Allow" and not {"NotAction", "NotResource"} & set(s) for s in held)
    # The deletion of the image resource: its image, and the image's snapshots.
    tagged_images = on(OF_THE_REGION + "image/*", under=CARRIES_THE_TAG)
    of_an_image = {"ec2:DeregisterImage", "ec2:DescribeImageAttribute", "ec2:DisableImage"}
    for action in of_an_image:
        assert named_by(held, action) == {tagged_images}, action
    assert named_by(held, "ec2:DeleteSnapshot") == {on(OF_THE_REGION + "snapshot/*", under=CARRIES_THE_TAG)}
    # Beside them a tagged image is given its tags (the synthesized policy merges the statements
    # of one resource and one condition), and nothing else is done to it.
    written = {action for statement in held for action in as_list(statement["Action"])}
    assert {action for action in written if tagged_images in named_by(held, action)} == of_an_image | {"ec2:CreateTags"}
    assert not [action for action in sorted(LEFT_OUT_OF_THE_LIFECYCLE_POLICY) if named_by(held, action)]


@pytest.mark.parametrize("kind", ATTACHED)
@pytest.mark.parametrize("written", ["tag:GetResources", "tag:getresources", "tag:GetResource?", "tag:*"])
def test_a_grant_to_the_execution_role_is_read_however_it_is_attached_and_however_its_action_is_written(
    hosts: dict[str, Any], execution_role: str, kind: str, written: str
) -> None:
    # The hosts' template with one more policy on the role, which no file of the repository holds.
    named = {"Ref": execution_role}
    attachment = {ATTACHED[kind]: named if ATTACHED[kind] == "RoleName" else [named]}
    document = {"Statement": [{"Effect": "Allow", "Action": written, "Resource": "*"}]}
    grant = {"Type": kind, "Properties": attachment | {"PolicyDocument": document}}
    widened = hosts | {"Resources": hosts["Resources"] | {"OneMoreGrant": grant}}
    assert not named_by(held_by(hosts, execution_role), "tag:GetResources")
    assert named_by(held_by(widened, execution_role), "tag:GetResources") == {on("*")}
    with pytest.raises(AssertionError):
        test_an_image_s_deletion_acts_only_on_what_carries_image_builder_s_tag(widened, execution_role)


def test_a_tag_is_written_when_its_resource_is_created_or_on_what_a_build_created(
    hosts: dict[str, Any], execution_role: str
) -> None:
    images, snapshots = OF_THE_REGION + "image/*", OF_THE_REGION + "snapshot/*"
    created_by = "EC2 Image Builder"
    assert named_by(statements_of(hosts, execution_role), "ec2:CreateTags") == {
        on(
            OWNED + "instance/*",
            OWNED + "volume/*",
            OWNED + "network-interface/*",
            images,
            snapshots,
            under={
                "StringEquals": {
                    "aws:RequestTag/CreatedBy": created_by,
                    "ec2:CreateAction": ["CreateImage", "RunInstances"],
                }
            },
        ),
        # Afterwards, no image and no snapshot but one that carries Image Builder's tag.
        on(images, under=CARRIES_THE_TAG),
        on(
            snapshots,
            under={"StringEquals": {"aws:RequestTag/CreatedBy": created_by, "aws:ResourceTag/CreatedBy": created_by}},
        ),
    }


def test_what_the_execution_role_holds_on_every_resource_holds_in_the_deploying_region_alone(
    hosts: dict[str, Any], execution_role: str
) -> None:
    on_every_resource = [s for s in statements_of(hosts, execution_role) if "*" in as_list(s["Resource"])]
    assert {action.split(":")[0] for s in on_every_resource for action in as_list(s["Action"])} == {"ec2", "ssm"}
    assert all(s["Effect"] == "Allow" and s.get("Condition") == IN_THIS_REGION for s in on_every_resource)


def test_the_modules_file_lists_exactly_the_actions_the_two_roles_hold_on_every_resource(
    hosts: dict[str, Any], execution_role: str, build_role: str
) -> None:
    on_every_resource = {
        action
        for role in (execution_role, build_role)
        for statement in statements_of(hosts, role)
        if "*" in as_list(statement["Resource"])
        for action in as_list(statement["Action"])
    }
    tables = tomllib.loads(ACKNOWLEDGED.read_text(encoding="utf-8"))
    assert set(tables["wildcard_actions"]) == on_every_resource
    assert AGENT_ACTIONS < on_every_resource
    assert not [action for action in on_every_resource if "*" in action]


def test_the_build_s_log_group_has_its_fixed_name_and_the_stage_s_retention(
    hosts: dict[str, Any], log_group: str
) -> None:
    assert of_type(hosts, LOG_GROUP)[log_group] == {"LogGroupName": LOG_GROUP_NAME, "RetentionInDays": 90}


def test_parked_keeps_the_log_group_under_its_logical_id_and_neither_role_nor_the_profile(
    app_module: ModuleType, tmp_path: Path, hosts: dict[str, Any], log_group: str
) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    roles = stage.hosts.image_roles
    assert (roles.execution_role, roles.build_role, roles.instance_profile) == (None, None, None)
    stacks = {stack.stack_name: stack.template for stack in app.synth().get_nested_assembly(stage.artifact_id).stacks}
    built = stacks["Rhi-Hosts"]
    # The build's log group as unparked, under its logical ID; any other is too (the host issuer's).
    assert of_type(built, LOG_GROUP)[log_group] == of_type(hosts, LOG_GROUP)[log_group]
    assert {name: of_type(hosts, LOG_GROUP).get(name) for name in of_type(built, LOG_GROUP)} == of_type(built, LOG_GROUP)
    assert of_type(built, ROLE) == {}
    assert of_type(built, POLICY) == {}
    for name, template in stacks.items():
        assert of_type(template, PROFILE) == {}, name
        assert "imagebuilder" not in json.dumps(of_type(template, ROLE)), name
