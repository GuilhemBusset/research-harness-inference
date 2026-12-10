"""The launch template of a host (agent hosts design, sections 2, 4.3 and 17).

Every host is a plain EC2 instance from this one template and the one image of `rhi.hosts.image`.
The template has the fixed name `LAUNCH_TEMPLATE_NAME`, by which a launcher finds it: one stage is
deployed to an account and region.

**What it holds**, and nothing else:

- the image, read from the image resource itself, with no parameter in between (section 4.2). So
  the template changes only once a new image exists and has passed its test, and a build that
  fails leaves it on the previous image. A host keeps the image it started from: a new version of
  the template replaces no host;
- IMDSv2 required, with a hop limit of 1;
- one network interface, of device index 0, which sets no public address. The hosts' subnets give
  none, and the template says so as well;
- the hosts' instance profile (`rhi.hosts.role`);
- the image's root device mapped to `ROOT_VOLUME` of `rhi.hosts.image`, the volume the image's
  recipe gives it, encrypted with the account's EBS key and deleted on termination. The template
  therefore never asks for less than the image holds;
- the instance-initiated shutdown behaviour `terminate`: a host that powers itself off is gone.

**What it does not hold.** The launcher gives, at each launch, the instance type of the size, the
seat's security group, the attempt's subnet and the tags `rhi-host` and `rhi-seat` (section 5.1,
step 3). So the template names no security group, no subnet, no instance type and no key pair, and
holds no tag specification: the launcher's two tags are the only ones an instance gets, and
`tests/policy/test_no_public_ingress.py` refuses a launch template that names a seat. User data is
empty: a host learns the one thing it must be told from the enrolment command (section 4.3).

The launcher gives the subnet and the seat's group in a network interface of device index 0, which
EC2 merges with the template's by its own rules: only a launch from the deployed template shows
that. This module grants no role a launch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from aws_cdk import aws_ec2 as ec2
from constructs import Construct

from rhi.hosts.image import ROOT_VOLUME

if TYPE_CHECKING:
    from rhi.hosts.image import Image
    from rhi.hosts.role import HostRole

# The template's name, fixed: a launcher finds the template by it.
LAUNCH_TEMPLATE_NAME = "rhi-host"
# How far a response of the instance metadata service travels: the instance itself, no further.
METADATA_HOP_LIMIT = 1


class HostLaunchTemplate(Construct):
    """The hosts' launch template, as `launch_template`: the image of `image`, the instance profile
    of `role`, and what section 4.3 says of every host."""

    def __init__(self, scope: Construct, construct_id: str, *, image: Image, role: HostRole) -> None:
        super().__init__(scope, construct_id)
        data = ec2.CfnLaunchTemplate.LaunchTemplateDataProperty(
            # The reference makes the deployment build the image, and test it, before the template.
            image_id=image.image.attr_image_id,
            metadata_options=ec2.CfnLaunchTemplate.MetadataOptionsProperty(
                http_tokens="required", http_put_response_hop_limit=METADATA_HOP_LIMIT
            ),
            # No subnet and no group: the launcher gives both.
            network_interfaces=[
                ec2.CfnLaunchTemplate.NetworkInterfaceProperty(device_index=0, associate_public_ip_address=False)
            ],
            iam_instance_profile=ec2.CfnLaunchTemplate.IamInstanceProfileProperty(
                arn=role.instance_profile.instance_profile_arn
            ),
            block_device_mappings=[
                ec2.CfnLaunchTemplate.BlockDeviceMappingProperty(
                    device_name=ROOT_VOLUME.device,
                    ebs=ec2.CfnLaunchTemplate.EbsProperty(
                        volume_size=ROOT_VOLUME.gib,
                        volume_type=ROOT_VOLUME.type,
                        encrypted=True,
                        delete_on_termination=ROOT_VOLUME.delete_on_termination,
                    ),
                )
            ],
            instance_initiated_shutdown_behavior="terminate",
        )
        self.launch_template = ec2.CfnLaunchTemplate(
            self, "LaunchTemplate", launch_template_name=LAUNCH_TEMPLATE_NAME, launch_template_data=data
        )
