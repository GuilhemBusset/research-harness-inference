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
added beside them. Beside the fixture, the host issuer, its function and its role, behind no route
(`rhi.hosts.issuer`), and the sweeper, its function, its role and the rule that invokes it every
minute (`rhi.hosts.sweeper`), the one role that may terminate a host and which invokes the host
issuer, and the hosts API, its function and its role, the one role that may launch a host, behind
the public HTTPS listener under `/hosts` while the configuration's `https_listener` is true
(`rhi.hosts.api`). No deployment opens launches (below), so the API refuses every one. Beside
them, the four alarms of section 7 on the sweeper's numbers and the hosts API's errors
(`rhi.hosts.alarms`), which act on the guardrails stack's alerts topic.

**The image is built in the stack's deployment.** The deployment that creates the image, or
replaces it because a file of `services/hosts/image/` or of the CLI changed, starts a build and
waits for it and its tests, an estimated 20 to 60 minutes, and fails with them (agent hosts
design, section 4.2). The stack deploys last, so nothing of the endpoint waits for an image; a
build that fails, fails the execution after the endpoint's stacks have changed. So a pull request
that changes a file of `services/hosts/image/` changes nothing else.

**It reads other stacks through their outputs, and nothing reads it.** The stack takes the network
stack's VPC, by its ID, and, for the image's builds, the ID of the first zone's private subnet; for
the hosts API, the IDs of every private subnet and the ARN of the HTTPS listener; for the host
issuer, the sweeper and the hosts API, the names of the roster and keys tables of the access stack,
and the metrics workspace's ID and address of the observability stack; for the alarms, the ARN of
the guardrails stack's alerts topic, the one topic every alarm of the stage acts on, whose
subscription the owner confirmed: a second topic would need a second. It declares no output and
exports nothing, so no stack reads from it, and the stage deploys it last (`rhi.stage`).

Every such read is weak: an `Fn::GetStackOutput` of the other stack's output, never an import of
its export (agent hosts design, section 8.2). The stack cannot deploy, parked, before the stacks it
reads from, since it reads the VPC both ways, and a later read of what parking deletes, imported,
would stop the other stack's parking; read through an output, it holds no export in use. The CDK
takes the strength per consuming stack, so the whole stack reads so. The network stack keeps the
exports of the VPC and of the subnets, which the pools stack imports.

**No deployment writes an item of the table**: an absent class record reads as `closed` and an
absent seat as free, so launches are closed until the admin opens them (`rhi_common.host_records`).

**Parked** (the configuration's `parked`; agent hosts design, section 8.5), the table and the seats
stay: the stack builds the same table and the same seats both ways, under the same logical IDs.
Parking keeps the VPC under its logical ID, so that read holds both ways. The subnet's is dropped.
The stack imports no export, so the update of a stack it reads deletes no export in use, and the
stage's parked order has no entry for this stack. The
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
a parked stage holds no launch template. The host issuer's function and its role go, as section 8.5
requires of the hosts' three functions, and its log group stays under its logical ID: it has a fixed
name. So do the sweeper's function, its role and its schedule, and so does its log group stay. So
do the hosts API's function, its role, its target group, its permission and its rule, and so does
its log group stay. The four alarms go too (section 8.5): nothing runs to watch, and the stack then
reads nothing of the guardrails stack. Parking removes the listener as well, and the network stack deploys first, so
the listener goes before the rule: the stage is parked then and nothing launches. The rule reads
the listener through an output, so that update deletes no export in use, and the stage's parked
order gains no entry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk
from constructs import Construct

from rhi.hosts.alarms import HostsAlarms
from rhi.hosts.api import HostsApi
from rhi.hosts.api import log_group as api_log_group
from rhi.hosts.connect import Connect
from rhi.hosts.enrolment import HostEnrolment
from rhi.hosts.image import Image, ImageRecipe
from rhi.hosts.image_roles import ImageRoles
from rhi.hosts.issuer import HostIssuer
from rhi.hosts.issuer import log_group as issuer_log_group
from rhi.hosts.launch_template import HostLaunchTemplate
from rhi.hosts.role import HostRole
from rhi.hosts.seats import Seats
from rhi.hosts.sweeper import Sweeper
from rhi.hosts.sweeper import log_group as sweeper_log_group
from rhi.hosts.table import HostsTable

if TYPE_CHECKING:
    from aws_cdk import aws_sns as sns

    from rhi.access.stack import AccessStack
    from rhi.config import Config
    from rhi.network.stack import NetworkStack
    from rhi.observability.stack import ObservabilityStack


class HostsStack(cdk.Stack):
    """Holds the hosts table, as `tables` (`tables.hosts`, `tables.by_name`), the configuration's
    `seats` seats, as `seats` (`seats.groups`, `seats.by_number`), in the VPC of `network`, the hosts'
    instance role with its instance profile, as `host_role`, the roles and the log group of the image's
    build, as `image_roles`, the connect role with the SSH document, as `connect`, the enrolment
    document, as `enrolment`, the image's recipe with its two components and its archive, as
    `image_recipe`, the image with where its build runs, as `image`, and the launch template of a host,
    as `launch_template`, the host issuer, as `issuer`, the sweeper, as `sweeper`, and the hosts API,
    as `api`, on the HTTPS listener of `network` when it has one, which read the tables of `access`
    and the workspace of `observability`, and the four alarms, as `alarms`, which act on
    `alerts_topic`, the guardrails stack's, None when parked. Of `config`, `parked`, `domain`, `course_end` and `hosts`
    are read, the domain for the address the enrolment document carries: parked, the table, the
    seats, the build's log group and the host issuer's, the sweeper's and the hosts API's log groups
    are the same, `host_role`, `connect`, `enrolment`, `image_recipe`, `image`, `launch_template`,
    `issuer`, `sweeper`, `api` and `alarms` are None and `image_roles` holds no role."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: Config,
        network: NetworkStack,
        access: AccessStack,
        observability: ObservabilityStack,
        alerts_topic: sns.ITopic | None,
    ) -> None:
        super().__init__(scope, construct_id)
        # Every read of another stack goes through its outputs, never its exports: this stack cannot
        # deploy, parked, before the stacks it reads, and an export it imported would stop their
        # parking (see the module's docstring). The setting is the stack's, for every construct.
        cdk.CrossStackReferences.of(self).consume(cdk.ReferenceStrength.WEAK)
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
        # The host issuer, behind no route, unless parked; its log group both ways, at one path.
        self.issuer: HostIssuer | None = None
        if config.parked:
            issuer_log_group(Construct(self, "Issuer"))
        else:
            self.issuer = HostIssuer(
                self,
                "Issuer",
                config=config,
                hosts=self.tables.hosts,
                roster=access.tables.roster,
                keys=access.tables.keys,
                workspace=observability.prometheus,
            )
        # The sweeper, its role and its schedule, unless parked; its log group both ways, at one path.
        self.sweeper: Sweeper | None = None
        if self.issuer is None:
            sweeper_log_group(Construct(self, "Sweeper"))
        else:
            self.sweeper = Sweeper(
                self,
                "Sweeper",
                hosts_settings=config.hosts,
                hosts=self.tables.hosts,
                keys=access.tables.keys,
                seats=self.seats,
                issuer=self.issuer,
                workspace=observability.prometheus,
            )
        # The hosts API, its role and its route, unless parked; its log group both ways, at one path.
        # Its rule reads the network stack's listener through that stack's output, as every read here.
        self.api: HostsApi | None = None
        if self.sweeper is None or self.issuer is None or self.launch_template is None or self.host_role is None:
            api_log_group(Construct(self, "Api"))
        else:
            self.api = HostsApi(
                self,
                "Api",
                config=config,
                vpc=network.vpc,
                hosts=self.tables.hosts,
                keys=access.tables.keys,
                seats=self.seats,
                launch_template=self.launch_template,
                host_role=self.host_role,
                issuer=self.issuer,
                sweeper=self.sweeper,
                workspace=observability.prometheus,
                listener=network.https_listener,
            )
        # The four alarms, unless parked, on the guardrails stack's topic, read through its output.
        self.alarms: HostsAlarms | None = None
        if self.api is not None and alerts_topic is not None:
            self.alarms = HostsAlarms(
                self,
                "Alarms",
                hosts_settings=config.hosts,
                api_function_name=self.api.function.function_name,
                topic_arn=alerts_topic.topic_arn,
            )
