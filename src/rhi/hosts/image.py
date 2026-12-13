"""The hosts' image: the archive of its files, the two EC2 Image Builder components that install
and test them, the recipe, where a build runs, and the image itself (agent hosts design, sections
4.2 and 8.4).

A host is ready fast only if nothing is installed at its boot, so everything it needs is baked into
one image, which Image Builder builds and tests as a resource of the hosts stack. `ImageRecipe`
makes what a build reads and starts none: a component and a recipe are documents. `Image` makes
where a build runs and the image, whose creation is a build: the deployment that creates or
replaces it waits for the build and its tests and fails with them, which only a deployment shows
(evidence E39; spike S15).

**The archive.** One tar archive, built at synthesis as the pools' release archive is
(`rhi.pools.release`): the files of `services/hosts/image/` at its root and the CLI's package
folder `client/` beside them, the layout `install.sh` reads. It holds no bytecode cache and no
library: nothing is installed at synthesis, so the tests and the pipeline build the same bytes. It
is reproducible: its entries are sorted, with one modification time, owner and group 0 and fixed
modes, so the same files give the same bytes. It is published as a file asset, which CDK uploads
unchanged to the bootstrap's bucket, under the SHA-256 of its bytes: the asset's hash is given to
the stack's synthesizer as it is, where `aws_s3_assets.Asset` would name the object by a hash of
its own making. The object's key therefore changes when the archive's bytes do, and only then.

**The components.** Each is a document this module writes, for Linux. Its one phase downloads the
archive from its object with Image Builder's S3 download action, unpacks it, and runs one script
with bash from the unpacked root, with no argument: `install.sh` in the phase `build`, on the
build instance, and `test.sh` in the phase `test`, on the instance Image Builder starts from the
new image. Image Builder runs a Linux component as root. The commands stop at the first that
fails, so a script's failure is the step's, and a step that fails fails the image. Whatever
status a script fails with, the commands end with `FAILED`: Image Builder reads one status,
`REBOOT`, as a request to restart the instance and run the step again, so a script that ended
with it would not fail the image. What the commands wrote is removed once the script has passed:
the image holds what `install.sh` installed and nothing of the build's own files. Nothing of this
project is fetched from the network.

**The recipe.** The build component, then the test component, on one version of the Ubuntu 24.04
x86-64 image that Image Builder publishes: `PARENT_NAME` at `PARENT_VERSION`, in an ARN built from
the partition and the deploying region. It is never the latest version, never an SSM parameter and
never a lookup at synthesis (evidence E39). Its root volume is `ROOT_VOLUME`, the disk every host
gets (section 17), so a launch never asks for less than the image holds.

**The names.** A component or a recipe is replaced, never updated, when its content changes, and
two cannot share a name and a version (evidence E39). So each name ends in a SHA-256 of what the
resource is built from, at the one version `VERSION`: for a component, the text of its document
and the archive's bytes; for the recipe, its components' names, its parent's name and version and
its root volume. A change to a file of the archive replaces the components, then the recipe; any
other change leaves the three as they are. Nothing that deployment resolves is hashed: the
document's text is hashed with `ADDRESS` where the object's address goes, and the bucket's name
never enters a name. Each resource carries no create-only property beyond what its name covers.

**Where a build runs.** One infrastructure configuration, of the fixed name `NAME`: the build
instance and the test instance are each one `INSTANCE_TYPE`, the hosts' `small` size (section
4.1), in the first zone's private subnet, the one subnet a configuration takes, with the build
instance's profile (`rhi.hosts.image_roles`). IMDSv2 is required, as on every instance of the
system (system design, section 4.3), and an instance that fails is terminated, so a failed build
leaves no instance. Its security group is this module's: no inbound rule, and open egress, which a
build needs for the packages' registries through the NAT gateway. It is not a seat and carries no
tag `rhi-seat`: `tests/policy/test_no_public_ingress.py` refuses a configuration that names one.

**The image.** One `AWS::ImageBuilder::Image` from the recipe and that configuration, so one image
exists, and two while a deployment builds one. The recipe is a create-only property of the image: a change
to a file of the archive replaces the recipe and so builds a new image, and any other change
leaves the image alone. With no distribution configuration, Image Builder names the AMI after the
recipe, with the time of the build appended: the hosts' AMI is the account's one whose name starts
with `NAME`.

- Its test stage is on, for `TEST_TIMEOUT_MINUTES`, the least the resource takes.
- It names the execution role of `rhi.hosts.image_roles`, so Image Builder needs no service-linked
  role, which the deployment may not create (`setup/bootstrap/policies.yaml`; evidence E39).
- Its deletion settings name the same role, so that the replaced image and its snapshot are
  removed once the new one is in place; in spike S15's runs they were not. They act only when
  CloudFormation deletes an image resource, and a build that fails its test leaves its AMI and its
  snapshot. The sweeper removes both, and what the deletion settings left (`rhi_hosts.images`).
- Its build's log goes to the build's log group, which keeps the stage's retention, where Image
  Builder would otherwise create a log group of its own with none.
- It collects no enhanced image metadata: Image Builder gathers it through Systems Manager's
  inventory on the build instance, an association neither role is given.
- It names no distribution configuration, so the image stays in the deploying account and region,
  and no workflow of its own. The module makes no lifecycle policy, no pipeline of images and no
  parameter (section 4.2).

**The grants.** The roles of `rhi.hosts.image_roles` hold what exists when they do. What names a
resource of this module is granted here, by the resource's ARN, in one policy for each role, as
`rhi.pools.release` grants the read of its own archive:

- the build instance's role reads the one object of the archive (`s3:GetObject`) and the two
  components (`imagebuilder:GetComponent`), and nothing else of either service;
- the execution role starts an instance (`ec2:RunInstances`) in that one subnet with that one
  security group, which completes the start `rhi.hosts.image_roles` grants without either.

AWS's published execution policy holds no action on a recipe, a component, an infrastructure
configuration or an image of Image Builder: its only actions of Image Builder start a pipeline of
images, which the stage does not have. So the execution role is granted nothing else here
(`tests/policy/acknowledged/hosts_image.toml` holds the inventory). The image waits for the four
policies of the two roles: a build that started before a role held its statements would fail, and
a deletion removes the image, under the execution role, before the policies.

**Parked** (section 8.5), the hosts stack builds nothing of this module: no archive, component or
recipe, and no infrastructure configuration, security group or image. Unparking builds the image
again, an estimated 20 to 60 minutes.
"""

from __future__ import annotations

import atexit
import dataclasses
import hashlib
import json
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_imagebuilder as imagebuilder
from constructs import Construct

from rhi import packaging
from rhi.network.vpc import private_subnets

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from rhi.hosts.image_roles import ImageRoles

# What the archive holds, under the repository: the files of the first at its root, and the second
# as a folder beside them.
IMAGE_FILES = "services/hosts/image"
CLIENT = "client"
# One modification time for every entry, the pools' release archive's: 1 January 1980.
ARCHIVE_TIME = 315532800
# Python's bytecode cache, which a run of the tests leaves in a package.
_CACHE = "__pycache__"

# The recipe's parent: the Ubuntu Server 24 LTS x86 image that Image Builder publishes, at one
# version. The owner read both in the account on 2026-12-09; raising the base is a pull request
# that moves the version.
PARENT_NAME = "ubuntu-server-24-lts-x86"
PARENT_VERSION = "2026.12.5"


@dataclasses.dataclass(frozen=True)
class RootVolume:
    """The root volume of an image: its device's name, its size and its type, and whether it is
    removed with its instance."""

    device: str
    gib: int
    type: str
    delete_on_termination: bool


# The root device of Ubuntu's images for EC2, 30 GiB of gp3, removed with its instance as the
# parent's is.
ROOT_VOLUME = RootVolume(device="/dev/sda1", gib=30, type="gp3", delete_on_termination=True)

# The one version of each component and of the recipe: a change is a new name, never a new version.
VERSION = "1.0.0"
# What every name starts with. Image Builder writes a name in lower case in the resource's ARN.
NAME = "rhi-hosts-image"
# A component's phase, and the script it runs. Image Builder runs the phase `build` on the build
# instance and the phase `test` on the instance started from the new image.
SCRIPTS = {"build": "install.sh", "test": "test.sh"}

# Where a component downloads the archive on the instance, and where it unpacks it.
DOWNLOADED = "/tmp/rhi-hosts-image.tar"
UNPACKED = "/tmp/rhi-hosts-image"
# The status the commands of a component end with when their script fails, whatever the script's
# own, and the one status they must never end with: Image Builder's bash action restarts the
# instance and runs its step again when its commands end with `REBOOT`, where every other status
# but 0 fails the step.
FAILED = 1
REBOOT = 194
# What stands for the address of the archive's object in the text a component's name is made from.
ADDRESS = "s3://archive"

# The type of the build instance and of the test instance: the hosts' `small` size (section 4.1).
INSTANCE_TYPE = "m7i-flex.large"
# The private subnet a build runs in, by the position of its zone among the VPC's: the first.
BUILD_ZONE = 0
# How long the test stage may take, in minutes: the least `AWS::ImageBuilder::Image` takes.
TEST_TIMEOUT_MINUTES = 60


def _members(repo: Path) -> Iterator[tuple[str, Path]]:
    """Every folder and file the archive holds, by its path in the archive."""
    files, client = repo / IMAGE_FILES, repo / CLIENT
    yield CLIENT, client
    for root, under in ((files, files), (client, repo)):
        for path in root.rglob("*"):
            if _CACHE not in path.parts:
                yield path.relative_to(under).as_posix(), path


def build_archive(into: Path, *, repo: Path = packaging.REPO) -> str:
    """Write the image's archive to the file `into`, and give the SHA-256 digest of its bytes."""
    with tarfile.open(into, "w", format=tarfile.GNU_FORMAT) as archive:
        for name, path in sorted(_members(repo)):
            entry = tarfile.TarInfo(name)
            entry.mtime = ARCHIVE_TIME
            if path.is_dir():
                entry.type, entry.mode = tarfile.DIRTYPE, 0o755
                archive.addfile(entry)
            else:
                entry.size, entry.mode = path.stat().st_size, 0o644
                with path.open("rb") as stream:
                    archive.addfile(entry, stream)
    return hashlib.sha256(into.read_bytes()).hexdigest()


def document(phase: str, source: str = ADDRESS) -> str:
    """The text of the component of `phase`, which downloads the archive from `source`.

    One multi-line command: bash reads it as one script, which `set -eu` ends at its first failure.
    The script's failure ends it with `FAILED`, never with the script's own status.
    """
    return f"""\
name: {NAME}-{phase}
description: Unpacks the archive of the hosts' image and runs {SCRIPTS[phase]} from it.
schemaVersion: 1.0
phases:
  - name: {phase}
    steps:
      - name: Download
        action: S3Download
        inputs:
          - source: {source}
            destination: {DOWNLOADED}
      - name: Run
        action: ExecuteBash
        inputs:
          commands:
            - |
              set -eu
              rm -rf {UNPACKED}
              mkdir {UNPACKED}
              tar --extract --file {DOWNLOADED} --directory {UNPACKED} --no-same-owner
              cd {UNPACKED}
              bash {SCRIPTS[phase]} || exit {FAILED}
              cd /
              rm -rf {UNPACKED} {DOWNLOADED}
"""


def component_name(phase: str, archive: bytes) -> str:
    """The name of the component of `phase` for an archive of these bytes: it ends in the SHA-256
    of the document's text, with `ADDRESS` for the object's address, and of the bytes."""
    made_from = hashlib.sha256()
    # A document holds no NUL, so the text ends where the bytes start.
    made_from.update(document(phase).encode() + b"\0")
    made_from.update(archive)
    return f"{NAME}-{phase}-{made_from.hexdigest()}"


def recipe_name(
    components: Sequence[str],
    *,
    parent: tuple[str, str] = (PARENT_NAME, PARENT_VERSION),
    root_volume: RootVolume = ROOT_VOLUME,
) -> str:
    """The recipe's name: it ends in the SHA-256 of its components' names, in their order, its
    parent's name and version and its root volume."""
    made_from = {"components": list(components), "parent": list(parent), "root_volume": dataclasses.asdict(root_volume)}
    text = json.dumps(made_from, sort_keys=True, separators=(",", ":"))
    return f"{NAME}-{hashlib.sha256(text.encode()).hexdigest()}"


class ImageRecipe(Construct):
    """The recipe of the hosts' image, as `recipe`, and what it is made of: the two components, as
    `build_component` and `test_component`, and the archive they download, by the SHA-256 digest of
    its bytes, as `sha256`, and by its object's bucket and key, as `bucket_name` and `object_key`.
    The files are read under `repo`."""

    def __init__(self, scope: Construct, construct_id: str, *, repo: Path = packaging.REPO) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)
        # Outside the repository, and removed when the process ends: CDK copies the file into the
        # cloud assembly when it is staged.
        folder = Path(tempfile.mkdtemp(prefix="rhi-hosts-image-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        archive = folder / "image.tar"
        self.sha256 = build_archive(archive, repo=repo)
        # A file, not a folder: CDK publishes it as it is. The synthesizer names the object by the
        # hash it is given and the file's extension, so its key is the digest and `.tar`. The
        # synthesizer is the one the CDK gives a stack: jsii cannot call one made in Python here.
        staged = cdk.AssetStaging(self, "Archive", source_path=str(archive), asset_hash=self.sha256)
        location = stack.synthesizer.add_file_asset(
            file_name=staged.relative_staged_path(stack),
            packaging=cdk.FileAssetPackaging.FILE,
            source_hash=self.sha256,
            display_name=f"{self.node.path}/Archive",
        )
        self.bucket_name = location.bucket_name
        self.object_key = location.object_key

        held = archive.read_bytes()
        self.build_component, self.test_component = (
            imagebuilder.CfnComponent(
                self,
                construct_id,
                name=component_name(phase, held),
                version=VERSION,
                platform="Linux",
                # The bucket's name is a reference that deployment resolves, here and nowhere else.
                data=document(phase, f"s3://{self.bucket_name}/{self.object_key}"),
            )
            for construct_id, phase in (("Build", "build"), ("Test", "test"))
        )
        components = [self.build_component, self.test_component]
        self.recipe = imagebuilder.CfnImageRecipe(
            self,
            "Recipe",
            name=recipe_name([component.name for component in components]),
            version=VERSION,
            parent_image=f"arn:{stack.partition}:imagebuilder:{stack.region}:aws:image/{PARENT_NAME}/{PARENT_VERSION}",
            components=[
                imagebuilder.CfnImageRecipe.ComponentConfigurationProperty(component_arn=component.attr_arn)
                for component in components
            ],
            block_device_mappings=[
                imagebuilder.CfnImageRecipe.InstanceBlockDeviceMappingProperty(
                    device_name=ROOT_VOLUME.device,
                    ebs=imagebuilder.CfnImageRecipe.EbsInstanceBlockDeviceSpecificationProperty(
                        volume_size=ROOT_VOLUME.gib,
                        volume_type=ROOT_VOLUME.type,
                        delete_on_termination=ROOT_VOLUME.delete_on_termination,
                    ),
                )
            ],
        )


class Image(Construct):
    """The hosts' image, as `image`, built from `recipe` under `roles`, which hold both roles: the
    infrastructure configuration its build runs in, as `infrastructure`, in the first zone's
    private subnet of `vpc`, as `subnet`, with the build's security group, as `security_group`;
    and what the two roles are granted on these, as `build_policy` and `execution_policy`."""

    def __init__(
        self, scope: Construct, construct_id: str, *, vpc: ec2.Vpc, recipe: ImageRecipe, roles: ImageRoles
    ) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)
        build_role, execution_role, profile = roles.build_role, roles.execution_role, roles.instance_profile
        if build_role is None or execution_role is None or profile is None:
            raise ValueError("the image needs the two roles of its build, which a parked stage does not hold")

        (self.subnet,) = private_subnets(vpc, [BUILD_ZONE])
        # Not a seat, so no tag `rhi-seat`. A group's description admits no apostrophe.
        self.security_group = ec2.SecurityGroup(
            self,
            "Group",
            vpc=vpc,
            description="The build and test instances of the hosts image: no inbound rule",
            allow_all_outbound=True,
        )
        self.infrastructure = imagebuilder.CfnInfrastructureConfiguration(
            self,
            "Infrastructure",
            name=NAME,
            description="Where the hosts image is built and tested.",
            instance_types=[INSTANCE_TYPE],
            subnet_id=self.subnet.subnet_id,
            security_group_ids=[self.security_group.security_group_id],
            instance_profile_name=profile.instance_profile_name,
            instance_metadata_options=imagebuilder.CfnInfrastructureConfiguration.InstanceMetadataOptionsProperty(
                http_tokens="required"
            ),
            terminate_instance_on_failure=True,
        )

        def ec2_arn(resource: str) -> str:
            return f"arn:{stack.partition}:ec2:{stack.region}:{stack.account}:{resource}"

        # ty reads the CDK's generated classes as unlike the protocols they implement where a method
        # names a parameter otherwise (`grantee` for `identity`): jsii passes it by position.
        self.build_policy = iam.Policy(
            self,
            "BuildPolicy",
            statements=[
                iam.PolicyStatement(
                    actions=["s3:GetObject"],
                    resources=[f"arn:{stack.partition}:s3:::{recipe.bucket_name}/{recipe.object_key}"],
                ),
                iam.PolicyStatement(
                    actions=["imagebuilder:GetComponent"],
                    resources=[recipe.build_component.attr_arn, recipe.test_component.attr_arn],
                ),
            ],
            roles=[build_role],  # ty: ignore[invalid-argument-type]
        )
        self.execution_policy = iam.Policy(
            self,
            "ExecutionPolicy",
            statements=[
                # What the start of `rhi.hosts.image_roles` lacks: this subnet and this group.
                iam.PolicyStatement(
                    actions=["ec2:RunInstances"],
                    resources=[
                        ec2_arn(f"subnet/{self.subnet.subnet_id}"),
                        ec2_arn(f"security-group/{self.security_group.security_group_id}"),
                    ],
                ),
            ],
            roles=[execution_role],  # ty: ignore[invalid-argument-type] - as above
        )

        self.image = imagebuilder.CfnImage(
            self,
            "Image",
            image_recipe_arn=recipe.recipe.attr_arn,
            infrastructure_configuration_arn=self.infrastructure.attr_arn,
            image_tests_configuration=imagebuilder.CfnImage.ImageTestsConfigurationProperty(
                image_tests_enabled=True, timeout_minutes=TEST_TIMEOUT_MINUTES
            ),
            execution_role=execution_role.role_arn,
            deletion_settings=imagebuilder.CfnImage.DeletionSettingsProperty(execution_role=execution_role.role_arn),
            logging_configuration=imagebuilder.CfnImage.ImageLoggingConfigurationProperty(
                log_group_name=roles.log_group.log_group_name
            ),
            enhanced_image_metadata_enabled=False,
        )
        # No build before both roles hold every statement, and no policy removed before the image.
        for policy in (roles.build_policy, roles.execution_policy, self.build_policy, self.execution_policy):
            assert policy is not None, "the roles' policies exist with the roles"
            self.image.node.add_dependency(policy)
