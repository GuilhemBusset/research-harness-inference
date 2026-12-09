"""The hosts stack: what the agent hosts subsystem adds to the stage (agent hosts design, sections
8.1 and 8.2). In phase H0 it holds the fixture of section 12: here its two seats
(`rhi.hosts.seats`), the hosts' instance role with its instance profile (`rhi.hosts.role`), the
two roles of the image's build with the build's log group (`rhi.hosts.image_roles`), what
spike S13 runs against, a connect role and an SSH document with its port fixed
(`rhi.hosts.connect`), the enrolment document, the one command that makes a host ready
(`rhi.hosts.enrolment`), and what the image is built from, its archive, its two Image Builder
components and its recipe, which start no build (`rhi.hosts.image`). Each later construct of the
fixture is added beside them.

**It reads the VPC, and nothing reads it.** The stack takes the network stack's VPC, by its ID
alone, and reads nothing else of another stack. It declares no output and exports nothing, so no
stack reads from it, and the stage deploys it last (`rhi.stage`).

**Parked** (the configuration's `parked`; agent hosts design, section 8.5), the seats stay: the
stack builds the same seats both ways, under the same logical IDs. Parking keeps the VPC under its
logical ID and its export, so the stack's one import holds both ways and the stage's parked order
has no entry for it. The instance role and its profile go: the profile is for the launch template,
which parking removes, and nothing uses the role while parked. The two roles of the image's build
and the build instance's profile go with them, for the same reason: parking removes the image. A
parked stage holds no instance profile (`tests/synth/test_parked.py`). The build's log group
stays, under the same logical ID: it has a fixed name, and what a build wrote there expires as it
would unparked. The connect role and the SSH document go too: no host runs in a parked stage, so
nothing would use them, and a parked stage may keep roles and not documents. The enrolment
document goes for the same reason: a parked stage has no host to enrol. Nothing of `rhi.hosts.image`
is built: a parked stage holds no archive, no component and no recipe, as it holds no image.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk

from rhi.hosts.connect import Connect
from rhi.hosts.enrolment import HostEnrolment
from rhi.hosts.image import ImageRecipe
from rhi.hosts.image_roles import ImageRoles
from rhi.hosts.role import HostRole
from rhi.hosts.seats import Seats

if TYPE_CHECKING:
    from constructs import Construct

    from rhi.config import Config
    from rhi.network.stack import NetworkStack

# The seats of the fixture (agent hosts design, section 12). The configuration has no key for it:
# the setting `seats` of section 17 belongs to phase H1.
SEATS = 2


class HostsStack(cdk.Stack):
    """Holds the seats, as `seats` (`seats.groups`), in the VPC of `network`, the hosts' instance
    role with its instance profile, as `host_role`, the roles and the log group of the image's
    build, as `image_roles`, the connect role with the SSH document, as `connect`, the enrolment
    document, as `enrolment`, and the image's recipe with its two components and its archive, as
    `image_recipe`, for the construct that creates the image. Of `config`, `parked` and `domain`
    are read, the domain for the address the enrolment document carries: parked, the seats and the
    build's log group are the same, `host_role`, `connect`, `enrolment` and `image_recipe` are None
    and `image_roles` holds no role."""

    def __init__(self, scope: Construct, construct_id: str, *, config: Config, network: NetworkStack) -> None:
        super().__init__(scope, construct_id)
        # The VPC is the network stack's: this stack imports its ID through an export, the CDK's
        # default, stated here. Network cannot drop the export while this stack imports it.
        cdk.CrossStackReferences.of(self).consume(cdk.ReferenceStrength.STRONG)
        self.config = config
        self.seats = Seats(self, "Seats", vpc=network.vpc, count=SEATS)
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
