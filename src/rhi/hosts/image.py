"""What the hosts' image is built from: the archive of its files, the two EC2 Image Builder
components that install and test them, and the recipe (agent hosts design, section 4.2).

A host is ready fast only if nothing is installed at its boot, so everything it needs is baked into
one image, which Image Builder builds and tests as a resource of the hosts stack. This module makes
what a build reads and starts none: a component and a recipe are documents, and no instance starts
until an image names the recipe, which is for the construct that creates the image.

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

**No grant.** The module grants nothing. Who may read the archive's object is for the construct
that creates the image, with the rest of the build's grants (`rhi.hosts.image_roles`): until then
nothing reads it.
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
from aws_cdk import aws_imagebuilder as imagebuilder
from constructs import Construct

from rhi import packaging

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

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
