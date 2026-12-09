"""The hosts' instance role and its instance profile (agent hosts design, section 4.3).

The role can do one thing: let the Systems Manager agent of a host register and open its channels.
That is one `ssm` action and four `ssmmessages` actions, `AGENT_ACTIONS`. Run Command reaches the
agent over the same channels, so the enrolment adds nothing to the role (evidence E43).

The role holds no AWS managed policy. The one AWS publishes for the agent would let a host read
the project's parameters, the reason the system design gives for the pools' instances (its section
4.3, evidence E23). The policy is written here instead, with the five actions and no other. AWS
grants them only on every resource, so `tests/policy/acknowledged/hosts_role.toml` lists each with
its reason.

A student has `sudo` on a host and can read the role's credentials, so the five actions are the
whole role: a host has no access to S3, to ECR, to logs, to metrics, to any table or to any
parameter. No other construct grants this role anything.

The role is tagged `rhi-instance-role` with the value `hosts`, by which
`tests/policy/test_instance_role.py` knows it: that test holds the role so tagged to exactly the
five actions, and refuses an app that holds no such role, or more than one.

The instance profile is for the hosts' launch template, which names it.
"""

from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from constructs import Construct

# What the Systems Manager agent needs of a host, and nothing else (section 4.3).
AGENT_ACTIONS = (
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
)

# The tag that marks an instance role the policy test binds by its kind, and the hosts' value.
INSTANCE_ROLE_TAG = "rhi-instance-role"
HOSTS_ROLE = "hosts"


class HostRole(Construct):
    """The instance role of every host, as `role`, its one policy, as `agent_policy`, and its
    instance profile, as `instance_profile`."""

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)

        # ty reads the CDK's generated classes as unlike the protocols they implement where a method
        # names a parameter otherwise (`grantee` for `identity`): jsii passes it by position.
        ec2_service = iam.ServicePrincipal("ec2.amazonaws.com")
        self.role = iam.Role(
            self,
            "Role",
            assumed_by=ec2_service,  # ty: ignore[invalid-argument-type]
            description="The agent hosts: the channels of the Systems Manager agent, and nothing else.",
        )
        cdk.Tags.of(self.role).add(INSTANCE_ROLE_TAG, HOSTS_ROLE)

        self.agent_policy = iam.Policy(
            self,
            "AgentPolicy",
            statements=[iam.PolicyStatement(actions=list(AGENT_ACTIONS), resources=["*"])],
            roles=[self.role],  # ty: ignore[invalid-argument-type] - as above
        )

        self.instance_profile = iam.InstanceProfile(
            self,
            "Profile",
            role=self.role,  # ty: ignore[invalid-argument-type] - as above
        )
