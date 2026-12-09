"""What the hosts' image is built from (`rhi.hosts.image`; agent hosts design, sections 4.2 and
8.5): the archive of its files, the two Image Builder components that run install.sh and test.sh
from it, and the recipe on a pinned parent, each named after what it is built from. Nothing here
starts a build or grants a read, and a parked stage holds none of it.

The app's hosts stack is read from the session's synthesis. What compares two syntheses builds a
stack that holds only the construct, from a copy of the sources the test makes. The CDK is imported
inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

    import aws_cdk as cdk

REPO = Path(__file__).resolve().parents[2]
IMAGE_FILES, CLIENT = "services/hosts/image", "client"
COMPONENT, RECIPE = "AWS::ImageBuilder::Component", "AWS::ImageBuilder::ImageRecipe"
SCRIPTS = {"build": "install.sh", "test": "test.sh"}
SHA256 = "[0-9a-f]{64}"
# What stands for the deploying partition, region and account where a template names them.
PARTITION, REGION, ACCOUNT = "sample-partition", "sample-region", "123456789012"
PSEUDO = {"AWS::Partition": PARTITION, "AWS::Region": REGION, "AWS::AccountId": ACCOUNT}


def text(value: Any) -> str:
    """A value of a template as deployment reads it, for the functions these resources use."""
    if isinstance(value, str):
        return value
    ((function, argument),) = value.items()
    if function == "Ref":
        return PSEUDO[argument]
    if function == "Fn::Sub":
        return re.sub(r"\$\{([^}]+)\}", lambda found: PSEUDO[found[1]], argument)
    assert function == "Fn::Join", function
    return argument[0].join(text(part) for part in argument[1])


@dataclasses.dataclass(frozen=True)
class Built:
    """A synthesized stack that holds the image's recipe: its template, and its asset manifest in `outdir`."""

    template: dict[str, Any]
    outdir: Path
    assets: dict[str, Any]

    def of_type(self, kind: str) -> dict[str, dict[str, Any]]:
        return {name: r["Properties"] for name, r in self.template["Resources"].items() if r["Type"] == kind}

    @property
    def archive(self) -> tuple[str, dict[str, Any]]:
        """The one tar archive among the stack's file assets: its ID and its entry in the manifest."""
        ((asset, entry),) = [(a, e) for a, e in self.assets["files"].items() if e["source"]["path"].endswith(".tar")]
        return asset, entry

    @property
    def archive_bytes(self) -> bytes:
        return (self.outdir / self.archive[1]["source"]["path"]).read_bytes()

    @property
    def address(self) -> str:
        """Where the asset step publishes the archive."""
        (destination,) = self.archive[1]["destinations"].values()
        return f"s3://{text({'Fn::Sub': destination['bucketName']})}/{destination['objectKey']}"

    def component(self, phase: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """The component whose document has the phase `phase`: its logical ID, its properties and its document."""
        documents = {name: yaml.safe_load(text(c["Data"])) for name, c in self.of_type(COMPONENT).items()}
        (name,) = [name for name, document in documents.items() if [p["name"] for p in document["phases"]] == [phase]]
        return name, self.of_type(COMPONENT)[name], documents[name]

    @property
    def recipe(self) -> dict[str, Any]:
        (recipe,) = self.of_type(RECIPE).values()
        return recipe

    @property
    def names(self) -> tuple[str, str, str]:
        """The names of the build component, of the test component and of the recipe."""
        return self.component("build")[1]["Name"], self.component("test")[1]["Name"], self.recipe["Name"]


@pytest.fixture(scope="module")
def hosts(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> Built:
    """The hosts stack of the app."""
    stage = app.node.find_child("Rhi")
    stack = stage.hosts  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    outdir = Path(stage.outdir)  # ty: ignore[missing-attribute] - as above
    assets = json.loads((outdir / f"{stack.artifact_id}.assets.json").read_text(encoding="utf-8"))
    return Built(templates[(outdir / stack.template_file).relative_to(cloud_assembly).as_posix()], outdir, assets)


def standalone(outdir: Path, repo: Path, *, stack: str = "Hosts", qualifier: str | None = None) -> Built:
    """A stack that holds only the image's recipe, built from the sources under `repo`, for a
    bootstrap of that qualifier, which the asset bucket's name holds. A caller asks for
    `app_module` first."""
    import aws_cdk as cdk

    from rhi.hosts.image import ImageRecipe

    context = {"@aws-cdk/core:bootstrapQualifier": qualifier} if qualifier else {}
    app = cdk.App(outdir=str(outdir), context=context, analytics_reporting=False)
    ImageRecipe(cdk.Stack(app, stack), "ImageRecipe", repo=repo)
    app.synth()
    template, assets = (
        json.loads((outdir / f"{stack}.{part}.json").read_text(encoding="utf-8")) for part in ("template", "assets")
    )
    return Built(template, outdir, assets)


def copy_of_the_sources(into: Path) -> Path:
    """The archive's two folders and one folder of the rest of the repository, copied under `into`
    at another time and with other modes, with a bytecode cache in each of the archive's two."""
    for source in (IMAGE_FILES, CLIENT, "src/rhi/hosts"):
        shutil.copytree(REPO / source, into / source, ignore=shutil.ignore_patterns("__pycache__"))
    for folder in (IMAGE_FILES, f"{CLIENT}/rhi_cli"):
        (into / folder / "__pycache__").mkdir()
        (into / folder / "__pycache__" / "module.pyc").write_bytes(b"bytecode")
    for path in into.rglob("*"):
        os.utime(path, (1, 1))
        path.chmod(0o700)
    return into


def sources(repo: Path) -> dict[str, Path]:
    """What the archive is to hold, by its path in the archive: the files of the image at the root
    and the folder client beside them, without what is under a bytecode cache."""
    held = {path.relative_to(repo / IMAGE_FILES).as_posix(): path for path in (repo / IMAGE_FILES).rglob("*")}
    held |= {path.relative_to(repo).as_posix(): path for path in (repo / CLIENT, *(repo / CLIENT).rglob("*"))}
    return {name: path for name, path in held.items() if "__pycache__" not in Path(name).parts}


def test_the_archive_holds_exactly_the_files_of_the_image_and_of_the_client(hosts: Built, tmp_path: Path) -> None:
    (tmp_path / "archive.tar").write_bytes(hosts.archive_bytes)
    expected = sources(REPO)
    assert {"install.sh", "test.sh", "client/pyproject.toml", "client/rhi_cli/main.py"} <= expected.keys()
    with tarfile.open(tmp_path / "archive.tar") as archive:
        members = {member.name: member for member in archive.getmembers()}
        assert sorted(members) == sorted(expected)
        assert not [name for name in members if "__pycache__" in Path(name).parts]
        for name, member in members.items():
            assert member.isdir() == expected[name].is_dir(), name
            if member.isfile():
                held = archive.extractfile(member)
                assert held is not None
                assert held.read() == expected[name].read_bytes(), name
    # Reproducible, as the pools' release archive is.
    assert list(members) == sorted(members)
    assert {(m.mtime, m.uid, m.gid, m.uname, m.gname) for m in members.values()} == {(315532800, 0, 0, "", "")}
    assert {(m.type, m.mode) for m in members.values()} == {(tarfile.DIRTYPE, 0o755), (tarfile.REGTYPE, 0o644)}


def test_a_copy_of_the_sources_gives_the_same_bytes_published_under_their_digest(
    app: cdk.App, hosts: Built, tmp_path: Path
) -> None:
    from rhi.hosts.image import build_archive

    digest = build_archive(tmp_path / "again.tar", repo=copy_of_the_sources(tmp_path / "copy"))
    assert (tmp_path / "again.tar").read_bytes() == hosts.archive_bytes
    assert digest == hashlib.sha256(hosts.archive_bytes).hexdigest()
    # Published as it is, a file and not a zipped folder, under the SHA-256 of its bytes.
    asset, entry = hosts.archive
    assert asset == digest
    assert entry["source"]["packaging"] == "file"
    assert [d["objectKey"] for d in entry["destinations"].values()] == [f"{digest}.tar"]
    recipe = app.node.find_child("Rhi").hosts.image_recipe  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    assert (recipe.sha256, recipe.object_key) == (digest, f"{digest}.tar")


# Each stand-in script says who ran it and how, then ends as the test asks.
STAND_IN = """printf '%s\\n' "$(basename "$0")" "$#" "$PWD" "${BASH_VERSION:+bash}" "$(id -u)" >>"$RHI_TEST_RECORD"
exit "$RHI_TEST_STATUS"
"""


@pytest.mark.parametrize("phase", ["build", "test"])
def test_a_component_downloads_the_archive_and_runs_its_script_from_the_unpacked_root(
    hosts: Built, tmp_path: Path, phase: str
) -> None:
    from rhi.hosts.image import REBOOT, UNPACKED, build_archive

    _, component, document = hosts.component(phase)
    assert component["Platform"] == "Linux"
    (steps,) = [p["steps"] for p in document["phases"]]
    download, run = steps
    assert (download["action"], run["action"]) == ("S3Download", "ExecuteBash")
    # One object, the archive's, from where the asset step publishes it.
    (fetched,) = download["inputs"]
    assert fetched["source"] == hosts.address
    (commands,) = run["inputs"]["commands"]

    # The commands, in a real bash, on an archive of stand-in scripts where the download leaves it.
    for name in SCRIPTS.values():
        (tmp_path / "repo" / IMAGE_FILES).mkdir(parents=True, exist_ok=True)
        (tmp_path / "repo" / IMAGE_FILES / name).write_text(STAND_IN, encoding="utf-8")
    (tmp_path / "repo" / CLIENT).mkdir()
    downloaded, unpacked, record = tmp_path / "downloaded.tar", tmp_path / "unpacked", tmp_path / "record"
    script = commands.replace(fetched["destination"], str(downloaded)).replace(UNPACKED, str(unpacked))
    assert fetched["destination"] not in script
    assert UNPACKED not in script
    # Image Builder's bash action fails its step on any status but 0 and one: it reads 194 as a
    # request to restart the instance and run the step again.
    assert REBOOT == 194
    for status in (0, 1, 7, REBOOT):
        build_archive(downloaded, repo=tmp_path / "repo")
        record.unlink(missing_ok=True)
        environment = os.environ | {"RHI_TEST_RECORD": str(record), "RHI_TEST_STATUS": str(status)}
        ran = subprocess.run(["bash", "-c", script], env=environment, cwd=tmp_path, check=False)
        # The script's failure, whatever its status, is the commands' failure, which fails the
        # step and so the image: never the status that asks for a restart.
        assert (ran.returncode == 0) == (status == 0)
        assert ran.returncode != REBOOT
        # Its own script and not the other, by bash, with no argument, from the unpacked root, as
        # the user the commands run as: Image Builder runs them as root.
        expected = [SCRIPTS[phase], "0", str(unpacked), "bash", str(os.getuid())]
        assert record.read_text(encoding="utf-8").splitlines() == expected
    # After a script that passed, the commands leave neither the archive nor what they unpacked.
    build_archive(downloaded, repo=tmp_path / "repo")
    subprocess.run(["bash", "-c", script], env=environment | {"RHI_TEST_STATUS": "0"}, cwd=tmp_path, check=True)
    assert not downloaded.exists()
    assert not unpacked.exists()


def test_the_recipe_runs_the_two_components_on_the_pinned_parent_with_a_30_gib_gp3_root(hosts: Built) -> None:
    from rhi.hosts.image import PARENT_NAME, PARENT_VERSION

    types = [r["Type"] for r in hosts.template["Resources"].values() if r["Type"].startswith("AWS::ImageBuilder::")]
    # Two components and a recipe: no image, pipeline or infrastructure configuration, so no build.
    assert sorted(types) == [COMPONENT, COMPONENT, RECIPE]
    recipe = hosts.recipe
    assert recipe["Components"] == [
        {"ComponentArn": {"Fn::GetAtt": [hosts.component(phase)[0], "Arn"]}} for phase in ("build", "test")
    ]
    # One version of Image Builder's Ubuntu 24.04 x86-64 image, in the deploying partition and region.
    assert (PARENT_NAME, PARENT_VERSION) == ("ubuntu-server-24-lts-x86", "2026.12.5")
    assert re.fullmatch(r"\d+\.\d+\.\d+", PARENT_VERSION)
    parent = f"arn:{PARTITION}:imagebuilder:{REGION}:aws:image/{PARENT_NAME}/{PARENT_VERSION}"
    assert text(recipe["ParentImage"]) == parent
    # No value comes from a parameter of Systems Manager, and none from a lookup at synthesis.
    assert set(hosts.template.get("Parameters", {})) == {"BootstrapVersion"}
    assert "resolve:" not in json.dumps(hosts.of_type(RECIPE))
    (root,) = recipe["BlockDeviceMappings"]
    assert root["DeviceName"] == "/dev/sda1"
    assert (root["Ebs"]["VolumeSize"], root["Ebs"]["VolumeType"]) == (30, "gp3")


def test_each_name_ends_in_a_sha256_of_what_it_is_built_from(app_module: ModuleType, hosts: Built) -> None:
    from rhi.hosts import image

    build, test, recipe = hosts.names
    for phase, name in (("build", build), ("test", test)):
        _, component, _ = hosts.component(phase)
        # The text the module writes is the deployed document, with a fixed text for the address.
        written = image.document(phase)
        assert hosts.address not in written
        assert text(component["Data"]) == image.document(phase, hosts.address)
        made_from = hashlib.sha256(written.encode() + b"\0" + hosts.archive_bytes).hexdigest()
        assert name == f"rhi-hosts-image-{phase}-{made_from}"
        assert component["Version"] == image.VERSION
    assert recipe == image.recipe_name([build, test])
    assert re.fullmatch(f"rhi-hosts-image-{SHA256}", recipe)
    assert hosts.recipe["Version"] == image.VERSION
    # The recipe's name follows each thing it is made from.
    others = [
        image.recipe_name([test, build]),
        image.recipe_name([build, test], parent=("ubuntu-server-22-lts-x86", image.PARENT_VERSION)),
        image.recipe_name([build, test], parent=(image.PARENT_NAME, "2027.1.1")),
        image.recipe_name([build, test], root_volume=dataclasses.replace(image.ROOT_VOLUME, gib=31)),
        image.recipe_name([build, test], root_volume=dataclasses.replace(image.ROOT_VOLUME, type="gp2")),
    ]
    assert len({recipe, *others}) == 6


def test_the_names_follow_the_archive_s_files(app_module: ModuleType, hosts: Built, tmp_path: Path) -> None:
    def built(change: str | None = None, **stack: str) -> Built:
        """The stack built from a copy of the sources, with one more line in the file `change`."""
        folder = tmp_path / f"build-{len(list(tmp_path.iterdir()))}"
        repo = copy_of_the_sources(folder / "repo")
        if change is not None:
            with (repo / change).open("a", encoding="utf-8") as file:
                file.write("# One more line.\n")
        return standalone(folder / "cdk.out", repo, **stack)

    unchanged = built()
    # A copy of the sources gives the app's names, under any name of the stack or of the bucket: no
    # text that deployment resolves is in a name.
    assert unchanged.names == hosts.names
    elsewhere = built(stack="Other", qualifier="other")
    assert elsewhere.address != unchanged.address
    assert elsewhere.names == unchanged.names
    for change in (f"{IMAGE_FILES}/versions.toml", f"{IMAGE_FILES}/test.sh", f"{CLIENT}/rhi_cli/login.py"):
        changed = built(change)
        assert all(new != old for new, old in zip(changed.names, unchanged.names, strict=True)), change
    # A file of the repository that the archive does not hold.
    assert built("src/rhi/hosts/stack.py").names == unchanged.names
    # The construct brings the three resources and nothing else: no role, no policy, no grant.
    assert sorted(r["Type"] for r in unchanged.template["Resources"].values()) == [COMPONENT, COMPONENT, RECIPE]


def test_parked_holds_nothing_of_the_image(app_module: ModuleType, tmp_path: Path) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    assert stage.hosts.image_recipe is None
    (stack,) = [s for s in app.synth().get_nested_assembly(stage.artifact_id).stacks if s.stack_name == "Rhi-Hosts"]
    assert not [r["Type"] for r in stack.template["Resources"].values() if r["Type"].startswith("AWS::ImageBuilder::")]
    # No archive either: the stack's one file asset is its template.
    assets = json.loads((Path(stage.outdir) / f"{stack.id}.assets.json").read_text(encoding="utf-8"))
    assert [entry["source"]["path"] for entry in assets["files"].values()] == [stack.template_file]
