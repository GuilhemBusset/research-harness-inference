"""The construct paths spike S18 finds the deployed stage's resources by (`spikes/s18_roles.py`)
are those of the app: each names, in the stack the spike reads it from, a resource of the kind
the spike takes it for. A deployed template records each resource's path as `aws:cdk:path`.

The CDK is imported inside the test, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import s18_roles as s18

if TYPE_CHECKING:
    import aws_cdk as cdk

ROLE = "AWS::IAM::Role"
KINDS = {
    "launch_template": "AWS::EC2::LaunchTemplate",
    "instance_role": ROLE,
    "seat_group": "AWS::EC2::SecurityGroup",
    "image_group": "AWS::EC2::SecurityGroup",
    "hosts_table": "AWS::DynamoDB::Table",
    "private_subnet": "AWS::EC2::Subnet",
    "public_subnet": "AWS::EC2::Subnet",
    "keys_table": "AWS::DynamoDB::Table",
}


def test_the_spike_s_construct_paths_name_the_app_s_resources(app: cdk.App) -> None:
    import aws_cdk as cdk

    def at(path: str) -> tuple[str, str]:
        """The CloudFormation type of the resource at a construct path, and its stack's name."""
        node = app
        for part in path.split("/"):
            node = node.node.find_child(part)
        assert isinstance(node, cdk.CfnResource), path
        return node.cfn_resource_type, cdk.Stack.of(node).stack_name

    for path in s18.ROLES.values():
        assert at(path) == (ROLE, s18.HOSTS_STACK)
    for label, (stack, path) in s18.RESOURCES.items():
        assert at(path) == (KINDS[label], stack), label
    assert at(s18.API_FUNCTION_PATH) == ("AWS::Lambda::Function", s18.HOSTS_STACK)
