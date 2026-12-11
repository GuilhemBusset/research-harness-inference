"""The two roles of the hosts' image build, and the build's log group (agent hosts design,
sections 4.2 and 8.4).

EC2 Image Builder builds and tests the hosts' image inside a deployment. Two roles carry a build:

- **the image's execution role**, which Image Builder assumes to run one build: it starts and ends
  the build and test instances, creates the image and deletes the one it replaces. Image Builder
  creates a service-linked role at an account's first image unless the image names an execution
  role, and the deployment may not create one (`setup/bootstrap/policies.yaml`; evidence E39);
- **the build instance's role**, which a build or test instance holds through its instance
  profile: the channels of the Systems Manager agent, over which Image Builder's commands reach
  it (evidence E43), the read of Image Builder's own tooling, and the build's log.

Neither holds an AWS managed policy. AWS's guide attaches two to a build instance's role, and
`tests/policy/test_instance_role.py` admits none on a role EC2 may assume: the second would let an
instance read the project's parameters (evidence E39). Both roles are written out here from the
policies AWS publishes, `EC2ImageBuilderExecutionPolicy` and `EC2InstanceProfileForImageBuilder`,
reduced to what one build of an AMI needs in the deploying account and region: no distribution to
another region or account, no container, no workflow of the image's own, no image scanning, no
enhanced image metadata, no Fast Launch, no license configuration, no notification, and Linux
alone. `tests/policy/acknowledged/hosts_image_roles.toml` holds the inventory of each role's
statements, what was left out of AWS's policies and why, and the reason of each action a role
holds on every resource.

Each statement names every resource it can name. What a build creates has no ID before it runs,
so instances, volumes and network interfaces are named by pattern in the deploying account and
region, and images and snapshots in the deploying region, whose ARNs hold no account. The
conditions are AWS's: Image Builder tags what it creates `CreatedBy`, and acts on what carries
that tag. The role differs from AWS's execution policy in three places, so that it reaches a
build, the whole of one and nothing else:

- an action that can name no resource, a description of EC2's or the reading of a command's
  result, holds only for a request made in the deploying region (`aws:RequestedRegion`);
- a tag is written in the call that creates its resource, or on an image or a snapshot that
  carries Image Builder's tag already, which this role's creation of an image requires of both;
- deleting the image resource runs Image Builder's lifecycle execution under this role, which
  the image's deletion settings name, and the execution policy holds no statement for it. The
  statements of that deletion follow `EC2ImageBuilderLifecycleExecutionPolicy`, version 1: on an
  image that carries Image Builder's tag, the reading of its attributes, with which a deletion
  starts (spike S15), its disabling and its deregistration, and on a snapshot that carries the
  tag, `ec2:DeleteSnapshot`. The execution then deletes Image Builder's own image of the replaced
  recipe, under this role too, as the deployment after issue #1115 showed. For it the role holds
  `imagebuilder:DeleteImage` on the images of Image Builder whose name starts with the hosts'
  recipe name, `NAME` of `rhi.hosts.image` and a hyphen, in the deploying account and region
  alone: the images of every recipe of the hosts' image, the replaced one's included, and no
  other. It cannot name the new image by reference, which waits for this policy, and the
  replaced one is a recipe the new template no longer holds; nor can it hold under a tag, which
  Image Builder's image resource is not known to carry. `tag:GetResources`, the rest of that
  policy's statement on every resource, is left out: it can name no resource, so it would read
  the tags of everything in the region, and Image Builder needs it to find what a lifecycle
  policy selects by tag, which the stage does not have, the deletion settings giving the
  execution its one image. The lifecycle's other rules, its tag and its actions of ECR are left
  out too.

**What is granted with the image.** Each grant is made by the construct that creates its resource,
once both exist (`rhi.pools.role`). The execution role's start of an instance names no subnet and
no security group here: `rhi.hosts.image`, which creates the image's infrastructure configuration,
grants its subnet and its security group, each by its ARN, and, to the build instance's role, the
read of the components and of the archive they download. The image waits for the policies of both
modules, which this one gives as `build_policy` and `execution_policy`. No statement names a
launch template, and none may: the execution role starts no instance from the hosts' template,
and none in a seat (`tests/policy/test_pipeline.py`).

**The build's log group** is created here with the fixed name `LOG_GROUP_NAME`, so that both
roles write to it and to no other, and the image names it: without one Image Builder writes to a
log group of its own, which no template holds and nothing expires (`rhi.retention`). Parked
(agent hosts design, section 8.5), the log group stays under its logical ID, and neither role nor
the profile exists: nothing builds an image in a parked stage.

The build instance's role is tagged `rhi-instance-role` with the value `image-build`, by which
`tests/policy/test_instance_role.py` knows it: that test holds the role so tagged to no action of
DynamoDB and no action of EC2, and refuses an app that holds no such role, or more than one.
"""

from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from constructs import Construct

from rhi.hosts.image import NAME
from rhi.hosts.role import INSTANCE_ROLE_TAG
from rhi.pools.role import SESSION_ACTIONS

# The value of the tag `rhi-instance-role` on the build instance's role.
IMAGE_BUILD_ROLE = "image-build"

# The build's log group, by its fixed name, and its retention (section 6.6; `rhi.retention`).
LOG_GROUP_NAME = "/rhi/hosts/image"
LOG_RETENTION = logs.RetentionDays.THREE_MONTHS
# The log actions of both of AWS's policies.
LOG_ACTIONS = ("logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents")

# Where Image Builder keeps its own tooling, as `EC2InstanceProfileForImageBuilder` names it: the
# objects of the buckets whose names start so.
TOOLING_OBJECTS = "ec2imagebuilder*"
TOOLING_READ_ACTION = "s3:GetObject"

# The tag Image Builder gives what it creates, and reads on what it acts on.
CREATED_BY = "CreatedBy"
IMAGE_BUILDER = "EC2 Image Builder"
# The document of Systems Manager through which Image Builder runs a build's steps on Linux.
RUN_SHELL_SCRIPT = "AWS-RunShellScript"

STATE_ACTIONS = ("ec2:StartInstances", "ec2:StopInstances", "ec2:TerminateInstances")
# What EC2 grants only on every resource: a build finds its base image, its instance type and its
# subnet, and waits on its instances, its image and its snapshots. Here and for the reading of a
# command, only by a request made in the deploying region.
DESCRIBE_ACTIONS = (
    "ec2:DescribeImages",
    "ec2:DescribeInstances",
    "ec2:DescribeInstanceStatus",
    "ec2:DescribeInstanceTypes",
    "ec2:DescribeInstanceTypeOfferings",
    "ec2:DescribeSnapshots",
    "ec2:DescribeSubnets",
    "ec2:DescribeTags",
)
# What the deletion of an image does to it, of `EC2ImageBuilderLifecycleExecutionPolicy`, version 1:
# no rule of a lifecycle policy, which the stage does not have.
IMAGE_DELETION_ACTIONS = ("ec2:DescribeImageAttribute", "ec2:DisableImage", "ec2:DeregisterImage")
# Image Builder's images of every recipe of the hosts' image, whose names `recipe_name` of
# `rhi.hosts.image` starts with `NAME` and a hyphen: the image's name in its ARN is its recipe's.
HOSTS_IMAGES = f"image/{NAME}-*"
# What Systems Manager grants only on every resource: whether an instance's agent has registered,
# and the result of a command.
COMMAND_READ_ACTIONS = ("ssm:DescribeInstanceInformation", "ssm:GetCommandInvocation", "ssm:ListCommandInvocations")


def build_statements(stack: cdk.Stack, log_group: logs.LogGroup) -> list[iam.PolicyStatement]:
    """What a build or test instance is allowed: the whole of the build instance's role."""
    return [
        # The agent's channels, on every resource as every instance role of the project holds them
        # (`rhi.pools.role`): an instance has no ID before it starts, and the four actions of the
        # channels can name no resource.
        iam.PolicyStatement(actions=list(SESSION_ACTIONS), resources=["*"]),
        iam.PolicyStatement(actions=[TOOLING_READ_ACTION], resources=[f"arn:{stack.partition}:s3:::{TOOLING_OBJECTS}"]),
        iam.PolicyStatement(actions=list(LOG_ACTIONS), resources=[log_group.log_group_arn]),
    ]


def execution_statements(stack: cdk.Stack, build_role: iam.Role, log_group: logs.LogGroup) -> list[iam.PolicyStatement]:
    """What Image Builder is allowed for one build, in the account and region of `stack`: the
    whole of the execution role, until the image's own construct grants its subnet and its
    security group."""

    def ec2(resource: str, *, account: str = stack.account) -> str:
        return f"arn:{stack.partition}:ec2:{stack.region}:{account}:{resource}"

    instances = ec2("instance/*")
    volumes = ec2("volume/*")
    interfaces = ec2("network-interface/*")
    # The ARN of an image and of a snapshot holds no account.
    images = ec2("image/*", account="")
    snapshots = ec2("snapshot/*", account="")
    tagged_in_the_request = {"StringEquals": {f"aws:RequestTag/{CREATED_BY}": IMAGE_BUILDER}}
    carries_the_tag = {"StringEquals": {f"aws:ResourceTag/{CREATED_BY}": IMAGE_BUILDER}}
    in_this_region = {"StringEquals": {"aws:RequestedRegion": stack.region}}
    return [
        # The start of a build or test instance: what the call reads and creates beside the
        # instance. No launch template, no subnet and no security group.
        iam.PolicyStatement(actions=["ec2:RunInstances"], resources=[images, snapshots, interfaces]),
        # The instance and its volumes, only in a call that tags them as Image Builder's.
        iam.PolicyStatement(
            actions=["ec2:RunInstances"], resources=[instances, volumes], conditions=tagged_in_the_request
        ),
        # The build instance's role and no other, to EC2 and to no other service.
        iam.PolicyStatement(
            actions=["iam:PassRole"],
            resources=[build_role.role_arn],
            conditions={"StringEquals": {"iam:PassedToService": "ec2.amazonaws.com"}},
        ),
        iam.PolicyStatement(actions=list(STATE_ACTIONS), resources=[instances], conditions=carries_the_tag),
        iam.PolicyStatement(actions=["ec2:DescribeInstanceAttribute"], resources=[instances]),
        iam.PolicyStatement(actions=list(DESCRIBE_ACTIONS), resources=["*"], conditions=in_this_region),
        # The image and its snapshots, tagged as Image Builder's, from an instance that is.
        iam.PolicyStatement(
            actions=["ec2:CreateImage"], resources=[images, snapshots], conditions=tagged_in_the_request
        ),
        iam.PolicyStatement(actions=["ec2:CreateImage"], resources=[instances], conditions=carries_the_tag),
        # The image a new one replaces and its snapshots, which the deletion settings remove in a
        # lifecycle execution of Image Builder: it reads the image's attributes first.
        iam.PolicyStatement(actions=list(IMAGE_DELETION_ACTIONS), resources=[images], conditions=carries_the_tag),
        iam.PolicyStatement(actions=["ec2:DeleteSnapshot"], resources=[snapshots], conditions=carries_the_tag),
        # And Image Builder's own image of the replaced recipe, which the same execution deletes:
        # the hosts' images of the deploying account and region, by their name, under no condition.
        iam.PolicyStatement(
            actions=["imagebuilder:DeleteImage"],
            resources=[f"arn:{stack.partition}:imagebuilder:{stack.region}:{stack.account}:{HOSTS_IMAGES}"],
        ),
        # Tags: in a start or in the creation of an image, Image Builder's own tag among them.
        iam.PolicyStatement(
            actions=["ec2:CreateTags"],
            resources=[instances, volumes, interfaces, images, snapshots],
            conditions={
                "StringEquals": {
                    f"aws:RequestTag/{CREATED_BY}": IMAGE_BUILDER,
                    "ec2:CreateAction": ["CreateImage", "RunInstances"],
                }
            },
        ),
        # Afterwards, only on what a build created: the tags the image resource gives its image,
        # and Image Builder's own on the snapshots.
        iam.PolicyStatement(actions=["ec2:CreateTags"], resources=[images], conditions=carries_the_tag),
        iam.PolicyStatement(
            actions=["ec2:CreateTags"],
            resources=[snapshots],
            conditions={
                "StringEquals": {
                    f"aws:RequestTag/{CREATED_BY}": IMAGE_BUILDER,
                    f"aws:ResourceTag/{CREATED_BY}": IMAGE_BUILDER,
                }
            },
        ),
        # Run Command, in two statements (evidence E43): AWS's document, whose ARN holds no
        # account, and the instances that carry Image Builder's tag.
        iam.PolicyStatement(
            actions=["ssm:SendCommand"],
            resources=[f"arn:{stack.partition}:ssm:{stack.region}::document/{RUN_SHELL_SCRIPT}"],
        ),
        iam.PolicyStatement(actions=["ssm:SendCommand"], resources=[instances], conditions=carries_the_tag),
        iam.PolicyStatement(actions=list(COMMAND_READ_ACTIONS), resources=["*"], conditions=in_this_region),
        iam.PolicyStatement(actions=list(LOG_ACTIONS), resources=[log_group.log_group_arn]),
    ]


class ImageRoles(Construct):
    """The build's log group, as `log_group`, and, unless `parked`, the image's execution role, as
    `execution_role`, with its policy, as `execution_policy`, the build instance's role, as
    `build_role`, with its policy, as `build_policy`, and its instance profile, as
    `instance_profile`. Parked, the five are None and the log group is the same."""

    def __init__(self, scope: Construct, construct_id: str, *, parked: bool = False) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)

        self.log_group = logs.LogGroup(
            self,
            "Logs",
            log_group_name=LOG_GROUP_NAME,
            retention=LOG_RETENTION,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        self.build_role: iam.Role | None = None
        self.build_policy: iam.Policy | None = None
        self.instance_profile: iam.InstanceProfile | None = None
        self.execution_role: iam.Role | None = None
        self.execution_policy: iam.Policy | None = None
        if parked:
            return

        # ty reads the CDK's generated classes as unlike the protocols they implement where a method
        # names a parameter otherwise (`grantee` for `identity`): jsii passes it by position.
        ec2_service = iam.ServicePrincipal("ec2.amazonaws.com")
        self.build_role = iam.Role(
            self,
            "BuildRole",
            assumed_by=ec2_service,  # ty: ignore[invalid-argument-type]
            description="The build and test instances of the hosts' image.",
        )
        cdk.Tags.of(self.build_role).add(INSTANCE_ROLE_TAG, IMAGE_BUILD_ROLE)
        self.build_policy = iam.Policy(
            self,
            "BuildPolicy",
            statements=build_statements(stack, self.log_group),
            roles=[self.build_role],  # ty: ignore[invalid-argument-type] - as above
        )
        self.instance_profile = iam.InstanceProfile(
            self,
            "BuildProfile",
            role=self.build_role,  # ty: ignore[invalid-argument-type] - as above
        )

        image_builder = iam.ServicePrincipal("imagebuilder.amazonaws.com")
        self.execution_role = iam.Role(
            self,
            "ExecutionRole",
            assumed_by=image_builder,  # ty: ignore[invalid-argument-type] - as above
            description="EC2 Image Builder, for one build of the hosts' image.",
        )
        self.execution_policy = iam.Policy(
            self,
            "ExecutionPolicy",
            statements=execution_statements(stack, self.build_role, self.log_group),
            roles=[self.execution_role],  # ty: ignore[invalid-argument-type] - as above
        )
