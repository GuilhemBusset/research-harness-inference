"""The hosts stack: what the agent hosts subsystem adds to the stage (agent hosts design, sections
8.1 and 8.2): the hosts table (`rhi.hosts.table`), on demand and stateful, the configuration's
`seats` seats (section 6.5, 48 by default; `rhi.hosts.seats`), and of the fixture of section 12 the
hosts' instance role with its instance profile (`rhi.hosts.role`), the two roles of the image's
build with the build's log group (`rhi.hosts.image_roles`), what spike S13 runs against, a connect
role and an SSH document with its port fixed (`rhi.hosts.connect`), the enrolment document, the one
command that makes a host ready (`rhi.hosts.enrolment`), and the image with what it is built from:
its archive, its two Image Builder components and its recipe, and the infrastructure configuration
its build runs in (`rhi.hosts.image`), and the launch template of a host, which names that image and
the hosts' instance profile (`rhi.hosts.launch_template`). Each later construct of the fixture is
added beside them. Nothing in the stack launches a host.

**The image is built in the stack's deployment.** The deployment that creates the image, or
replaces it because a file of `services/hosts/image/` or of the CLI changed, starts a build and
waits for it and its tests, an estimated 20 to 60 minutes, and fails with them (agent hosts
design, section 4.2). The stack deploys last, so nothing of the endpoint waits for an image; a
build that fails, fails the execution after the endpoint's stacks have changed. So a pull request
that changes a file of `services/hosts/image/` changes nothing else.

**It reads the VPC, and nothing reads it.** The stack takes the network stack's VPC, by its ID,
and, for the image's builds, the ID of the first zone's private subnet, and reads nothing else of
another stack. It declares no output and exports nothing, so no stack reads from it, and the stage
deploys it last (`rhi.stage`).

**No deployment writes an item of the table**: an absent class record reads as `closed` and an
absent seat as free, so launches are closed until the admin opens them (`rhi_common.host_records`).

**Parked** (the configuration's `parked`; agent hosts design, section 8.5), the table and the seats
stay: the stack builds the same table and the same seats both ways, under the same logical IDs.
Parking keeps the VPC under its logical ID and its export, so that import holds both ways. The
subnet's is dropped: the network stack keeps every private subnet under its logical ID and, for the
pools stack, under its export (`rhi.pools.stack`), so its update, which comes before this stack's,
deletes no export in use. The stage's parked order therefore has no entry for this stack. The
instance role and its profile go: the profile is for the launch template, which parking removes, and
nothing uses the role while parked. The two roles of the image's build and the build instance's
profile go with them, for the same reason: parking removes the image. A parked stage holds no
instance profile (`tests/synth/test_parked.py`). The build's log group stays, under the same logical
ID: it has a fixed name, and what a build wrote there expires as it would unparked. The connect role
and the SSH document go too: no host runs in a parked stage, so nothing would use them, and a parked
stage may keep roles and not documents. The enrolment document goes for the same reason: a parked
stage has no host to enrol. Nothing of `rhi.hosts.image` is built: a parked stage holds no archive,
no component and no recipe, and no infrastructure configuration, build's security group or image.
Unparking builds the image again. The launch template goes with the image and the profile it names:
a parked stage holds no launch template.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk

from rhi.hosts.connect import Connect
from rhi.hosts.enrolment import HostEnrolment
from rhi.hosts.image import Image, ImageRecipe
from rhi.hosts.image_roles import ImageRoles
from rhi.hosts.launch_template import HostLaunchTemplate
from rhi.hosts.role import HostRole
from rhi.hosts.seats import Seats
from rhi.hosts.table import HostsTable

if TYPE_CHECKING:
    from constructs import Construct

    from rhi.config import Config
    from rhi.network.stack import NetworkStack


class HostsStack(cdk.Stack):
    """Holds the hosts table, as `tables` (`tables.hosts`, `tables.by_name`), the configuration's
    `seats` seats, as `seats` (`seats.groups`, `seats.by_number`), in the VPC of `network`, the hosts'
    instance role with its instance profile, as `host_role`, the roles and the log group of the image's
    build, as `image_roles`, the connect role with the SSH document, as `connect`, the enrolment
    document, as `enrolment`, the image's recipe with its two components and its archive, as
    `image_recipe`, the image with where its build runs, as `image`, and the launch template of a host,
    as `launch_template`. Of `config`, `parked`, `domain` and `hosts.seats` are read, the domain for the
    address the enrolment document carries: parked, the table, the seats and the build's log group are
    the same, `host_role`, `connect`, `enrolment`, `image_recipe`, `image` and `launch_template` are
    None and `image_roles` holds no role."""

    def __init__(self, scope: Construct, construct_id: str, *, config: Config, network: NetworkStack) -> None:
        super().__init__(scope, construct_id)
        # The VPC is the network stack's: this stack imports its ID through an export, the CDK's
        # default, stated here. Network cannot drop the export while this stack imports it.
        cdk.CrossStackReferences.of(self).consume(cdk.ReferenceStrength.STRONG)
        self.config = config
        # The table and the seats both ways, at one path each: parking keeps them.
        self.tables = HostsTable(self, "Tables")
        self.seats = Seats(self, "Seats", vpc=network.vpc, count=config.hosts.seats)
        # Neither the role nor its profile while parked: nothing launches a host then.
        self.host_role = None if config.parked else HostRole(self, "InstanceRole")
        # The build's log group both ways, at one path; its two roles and its profile unless parked.
        self.image_roles = ImageRoles(self, "Image", parked=config.parked)
        # Neither the connect role nor the SSH document while parked: no host is there to reach.
        self.connect = None if config.parked else Connect(self, "Connect")
        # No enrolment document while parked either. Unparked, it carries the endpoint's address.
        self.enrolment = None if config.parked else HostEnrolment(self, "Enrolment", domain=config.domain)
        # Nothing the image is built from while parked: no archive is made, so no asset is published.
        self.image_recipe = None if config.parked else ImageRecipe(self, "ImageRecipe")
        # The image, whose creation is a build, in the first zone's private subnet. None while parked.
        self.image = (
            None
            if self.image_recipe is None
            else Image(self, "HostImage", vpc=network.vpc, recipe=self.image_recipe, roles=self.image_roles)
        )
        # The one launch template, after the image it names, with the hosts' profile. None while
        # parked: neither exists then.
        self.launch_template = (
            None
            if self.image is None or self.host_role is None
            else HostLaunchTemplate(self, "LaunchTemplate", image=self.image, role=self.host_role)
        )
