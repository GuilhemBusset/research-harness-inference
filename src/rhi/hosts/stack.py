"""The hosts stack: what the agent hosts subsystem adds to the stage (agent hosts design, sections
8.1 and 8.2). In phase H0 it holds the fixture of section 12: here its two seats
(`rhi.hosts.seats`), and each later construct of the fixture is added beside them.

**It reads the VPC, and nothing reads it.** The stack takes the network stack's VPC, by its ID
alone, and reads nothing else of another stack. It declares no output and exports nothing, so no
stack reads from it, and the stage deploys it last (`rhi.stage`).

**Parked** (the configuration's `parked`; agent hosts design, section 8.5), the seats stay: the
stack builds the same seats both ways, under the same logical IDs. Parking keeps the VPC under its
logical ID and its export, so the stack's one import holds both ways and the stage's parked order
has no entry for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk

from rhi.hosts.seats import Seats

if TYPE_CHECKING:
    from constructs import Construct

    from rhi.config import Config
    from rhi.network.stack import NetworkStack

# The seats of the fixture (agent hosts design, section 12). The configuration has no key for it:
# the setting `seats` of section 17 belongs to phase H1.
SEATS = 2


class HostsStack(cdk.Stack):
    """Holds the seats, as `seats` (`seats.groups`), in the VPC of `network`. Nothing of `config`
    is read yet: parked or not, the stack is the same."""

    def __init__(self, scope: Construct, construct_id: str, *, config: Config, network: NetworkStack) -> None:
        super().__init__(scope, construct_id)
        # The VPC is the network stack's: this stack imports its ID through an export, the CDK's
        # default, stated here. Network cannot drop the export while this stack imports it.
        cdk.CrossStackReferences.of(self).consume(cdk.ReferenceStrength.STRONG)
        self.config = config
        self.seats = Seats(self, "Seats", vpc=network.vpc, count=SEATS)
