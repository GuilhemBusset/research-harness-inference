"""The hosts' image (`rhi.hosts.image`; agent hosts design, sections 4.2, 8.4 and 8.5): the archive
of its files, the two Image Builder components that run install.sh and test.sh from it, and the
recipe on a pinned parent, each named after what it is built from; where a build runs, one small
instance in the first zone's private subnet, in a group of its own that is no seat; the one image,
tested, under the execution role; and what the two roles of the build are granted on these, each
by reference. A parked stage holds none of it.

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
import tomllib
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
ACKNOWLEDGED = REPO / "tests" / "policy" / "acknowledged" / "hosts_image.toml"
IMAGE_BUILDER = "AWS::ImageBuilder::"
COMPONENT, RECIPE = f"{IMAGE_BUILDER}Component", f"{IMAGE_BUILDER}ImageRecipe"
INFRASTRUCTURE, IMAGE = f"{IMAGE_BUILDER}InfrastructureConfiguration", f"{IMAGE_BUILDER}Image"
GROUP, RULE, SUBNET = "AWS::EC2::SecurityGroup", "AWS::EC2::SecurityGroupIngress", "AWS::EC2::Subnet"
ROLE, POLICY, PROFILE = "AWS::IAM::Role", "AWS::IAM::Policy", "AWS::IAM::InstanceProfile"
SEAT_TAG = "rhi-seat"
# The first zone of the VPC, as the network stack's template writes it (`rhi.network.stack.zones`).
FIRST_ZONE = {"Fn::Select": [0, {"Fn::GetAZs": ""}]}
SCRIPTS = {"build": "install.sh", "test": "test.sh"}
SHA256 = "[0-9a-f]{64}"
# What stands for the deploying partition, region and account where a template names them.
PARTITION, REGION, ACCOUNT = "sample-partition", "sample-region", "123456789012"
PSEUDO = {"AWS::Partition": PARTITION, "AWS::Region": REGION, "AWS::AccountId": ACCOUNT}


def text(value: Any) -> str:
    """A value of a template as deployment reads it, for the functions these resources use. What
    only a deployment knows is written between angle brackets: a resource of the stack as its
    logical ID, with the attribute read of it, and a read of another stack's output as the stack's
    name and the output's."""
    if isinstance(value, str):
        return value
    ((function, argument),) = value.items()
    if function == "Ref":
        return PSEUDO.get(argument, f"<{argument}>")
    if function == "Fn::GetAtt":
        return f"<{'.'.join(argument)}>"
    if function == "Fn::GetStackOutput":
        return f"<{argument['StackName']}.{argument['OutputName']}>"
    if function == "Fn::Sub":
        return re.sub(r"\$\{([^}]+)\}", lambda found: PSEUDO[found[1]], argument)
    assert function == "Fn::Join", function
    return argument[0].join(text(part) for part in argument[1])


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


@dataclasses.dataclass(frozen=True)
class Built:
    """A synthesized stack that holds the image's recipe: its template, and its asset manifest in `outdir`."""

    template: dict[str, Any]
    outdir: Path
    assets: dict[str, Any]

    def of_type(self, kind: str) -> dict[str, dict[str, Any]]:
        return {name: r["Properties"] for name, r in self.template["Resources"].items() if r["Type"] == kind}

    def one(self, kind: str) -> tuple[str, dict[str, Any]]:
        """The stack's one resource of a type: its logical ID and its properties."""
        ((name, properties),) = self.of_type(kind).items()
        return name, properties

    def role(self, holds: str) -> str:
        """The stack's one role whose properties hold a text, by its logical ID: the build instance's
        role by the value of its tag, the execution role by the service that may assume it."""
        (name,) = [name for name, properties in self.of_type(ROLE).items() if holds in json.dumps(properties)]
        return name

    def policies(self, role: str, own: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The statements of the two policies that name a role, and name no other: those of the
        policy `rhi.hosts.image_roles` gives it, which alone allows the action `own`, and those of
        the image's grant. The role holds no other policy, inline or managed."""
        assert not {"ManagedPolicyArns", "Policies"} & self.of_type(ROLE)[role].keys()
        naming = [p for p in self.of_type(POLICY).values() if {"Ref": role} in p["Roles"]]
        assert [p["Roles"] for p in naming] == [[{"Ref": role}]] * 2
        ((first,), (grant,)) = (
            [p["PolicyDocument"]["Statement"] for p in naming if (own in json.dumps(p)) == held] for held in (True, False)
        )
        return first, grant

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


@pytest.fixture(scope="module")
def network(app: cdk.App, cloud_assembly: Path, templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The template of the app's network stack, whose VPC the hosts stack reads."""
    stage = app.node.find_child("Rhi")
    file = stage.network.template_file  # ty: ignore[missing-attribute] - the app's stage, typed as a construct
    return templates[(Path(stage.outdir) / file).relative_to(cloud_assembly).as_posix()]  # ty: ignore[missing-attribute] - as above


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


def test_a_build_runs_on_one_small_instance_in_the_first_zone_s_private_subnet_in_a_group_that_is_no_seat(
    hosts: Built, network: dict[str, Any]
) -> None:
    _, configuration = hosts.one(INFRASTRUCTURE)
    assert configuration["InstanceTypes"] == ["m7i-flex.large"]
    # One subnet, the network stack's private subnet of the first zone, read through its output.
    private = {
        name: subnet
        for name, subnet in network["Resources"].items()
        if subnet["Type"] == SUBNET and {"Key": "aws-cdk:subnet-name", "Value": "Private"} in subnet["Properties"]["Tags"]
    }
    (first,) = [name for name, subnet in private.items() if subnet["Properties"]["AvailabilityZone"] == FIRST_ZONE]
    assert len(private) >= 3
    outputs = [name for name, o in network["Outputs"].items() if o["Value"] == {"Ref": first}]
    read = configuration["SubnetId"]["Fn::GetStackOutput"]
    assert read["StackName"] == "Rhi-Network"
    assert read.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}
    assert read["OutputName"] in outputs
    # The build instance's profile: the one profile of the role tagged as the build instance's.
    build_role = [{"Ref": hosts.role('"image-build"')}]
    (profile,) = [name for name, held in hosts.of_type(PROFILE).items() if held["Roles"] == build_role]
    assert configuration["InstanceProfileName"] == {"Ref": profile}
    assert configuration["InstanceMetadataOptions"]["HttpTokens"] == "required"
    assert configuration["TerminateInstanceOnFailure"] is True
    # One group, of this stack: no inbound rule, as a property or as a resource, in or out of the
    # template's own rules, open egress, and no tag of a seat.
    (named,) = configuration["SecurityGroupIds"]
    (group, attribute) = named["Fn::GetAtt"]
    assert attribute == "GroupId"
    properties = hosts.of_type(GROUP)[group]
    assert "SecurityGroupIngress" not in properties
    assert group not in json.dumps(hosts.of_type(RULE))
    assert not [tag for tag in properties.get("Tags", []) if tag["Key"] == SEAT_TAG]
    (egress,) = properties["SecurityGroupEgress"]
    assert {k: v for k, v in egress.items() if k != "Description"} == {"CidrIp": "0.0.0.0/0", "IpProtocol": "-1"}
    # Every other group of the stack is a seat.
    others = [g for name, g in hosts.of_type(GROUP).items() if name != group]
    assert all(any(tag["Key"] == SEAT_TAG for tag in g["Tags"]) for g in others)


def test_one_image_is_built_from_the_recipe_and_tested_under_the_execution_role(hosts: Built) -> None:
    held = [r["Type"] for r in hosts.template["Resources"].values()]
    # Two components, a recipe, where a build runs and one image: no pipeline of images, no
    # lifecycle policy, no distribution configuration and no workflow.
    assert sorted(kind for kind in held if kind.startswith(IMAGE_BUILDER)) == sorted(
        [COMPONENT, COMPONENT, RECIPE, INFRASTRUCTURE, IMAGE]
    )
    # And no parameter of Systems Manager, as a resource or as a value read at deployment.
    assert "AWS::SSM::Parameter" not in held
    assert "resolve:ssm" not in json.dumps(hosts.template)
    (recipe,) = hosts.of_type(RECIPE)
    infrastructure, _ = hosts.one(INFRASTRUCTURE)
    execution_role = {"Fn::GetAtt": [hosts.role("imagebuilder.amazonaws.com"), "Arn"]}
    (log_group,) = [
        name for name, group in hosts.of_type("AWS::Logs::LogGroup").items() if group["LogGroupName"] == "/rhi/hosts/image"
    ]
    name, image = hosts.one(IMAGE)
    # These and no other property: no distribution configuration, no workflow, no scanning.
    assert image == {
        "ImageRecipeArn": {"Fn::GetAtt": [recipe, "Arn"]},
        "InfrastructureConfigurationArn": {"Fn::GetAtt": [infrastructure, "Arn"]},
        "ImageTestsConfiguration": {"ImageTestsEnabled": True, "TimeoutMinutes": 60},
        "ExecutionRole": execution_role,
        "DeletionSettings": {"ExecutionRole": execution_role},
        "LoggingConfiguration": {"LogGroupName": {"Ref": log_group}},
        "EnhancedImageMetadataEnabled": False,
    }
    # No build starts before both roles hold their statements: the image waits for every policy
    # that names one of them.
    policies = {
        name
        for name, policy in hosts.of_type(POLICY).items()
        if any({"Ref": hosts.role(of)} in policy["Roles"] for of in ('"image-build"', "imagebuilder.amazonaws.com"))
    }
    assert len(policies) == 4
    assert policies <= set(hosts.template["Resources"][name]["DependsOn"])


def test_the_build_instance_role_is_granted_the_archive_s_object_and_the_two_components_by_reference(
    hosts: Built,
) -> None:
    _, grant = hosts.policies(hosts.role('"image-build"'), own="ssm:UpdateInstanceInformation")
    assert all(statement.keys() == {"Effect", "Action", "Resource"} for statement in grant)
    assert [(statement["Effect"], statement["Action"]) for statement in grant] == [
        ("Allow", "s3:GetObject"),
        ("Allow", "imagebuilder:GetComponent"),
    ]
    reads_the_archive, reads_the_components = grant
    # The one object the components download, and no other of the bucket.
    assert text(reads_the_archive["Resource"]) == f"arn:{PARTITION}:s3:::{hosts.address.removeprefix('s3://')}"
    assert reads_the_components["Resource"] == [
        {"Fn::GetAtt": [hosts.component(phase)[0], "Arn"]} for phase in ("build", "test")
    ]


def test_the_execution_role_is_granted_the_start_in_the_build_s_subnet_and_group_and_nothing_else(
    hosts: Built,
) -> None:
    first, grant = hosts.policies(hosts.role("imagebuilder.amazonaws.com"), own="iam:PassRole")
    _, configuration = hosts.one(INFRASTRUCTURE)
    (group,) = configuration["SecurityGroupIds"]
    here = f"arn:{PARTITION}:ec2:{REGION}:{ACCOUNT}:"
    # One statement, under no condition: the subnet and the group the infrastructure configuration
    # names, each by its ARN around the same reference.
    (start,) = grant
    assert start.keys() == {"Effect", "Action", "Resource"}
    assert (start["Effect"], start["Action"]) == ("Allow", "ec2:RunInstances")
    assert sorted(text(resource) for resource in start["Resource"]) == sorted(
        [f"{here}subnet/{text(configuration['SubnetId'])}", f"{here}security-group/{text(group)}"]
    )
    # AWS's published execution policy holds no action of Image Builder on a recipe, a component,
    # an infrastructure configuration or an image, so the image's grant holds none. The role's own
    # policy holds one, the deletion of Image Builder's image of a replaced recipe, which the
    # lifecycle execution of the deletion settings makes (`rhi.hosts.image_roles`).
    def of_image_builder(statements: list[dict[str, Any]]) -> set[str]:
        actions = {action for statement in statements for action in as_list(statement["Action"])}
        return {action for action in actions if action.startswith("imagebuilder:")}

    assert of_image_builder(first) == {"imagebuilder:DeleteImage"}
    assert not of_image_builder(grant)


def test_no_grant_names_a_resource_by_pattern_so_the_module_s_file_acknowledges_nothing(hosts: Built) -> None:
    grants = [
        statement
        for role, own in (('"image-build"', "ssm:UpdateInstanceInformation"), ("imagebuilder.amazonaws.com", "iam:PassRole"))
        for statement in hosts.policies(hosts.role(role), own=own)[1]
    ]
    assert len(grants) == 3
    for statement in grants:
        assert "*" not in "".join(as_list(statement["Action"]))
        assert not [resource for resource in as_list(statement["Resource"]) if "*" in text(resource)]
    # The file holds the inventory of the grants as comments, and no table.
    assert tomllib.loads(ACKNOWLEDGED.read_text(encoding="utf-8")) == {}


def test_parked_holds_nothing_of_the_image(app_module: ModuleType, tmp_path: Path) -> None:
    import aws_cdk as cdk

    from rhi.stage import EndpointStage

    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(tmp_path), context=context, analytics_reporting=False)
    parked = dataclasses.replace(config.load({"RHI_CONFIG": "example"}), parked=True)
    stage = EndpointStage(app, "Rhi", config=parked)
    assert (stage.hosts.image_recipe, stage.hosts.image) == (None, None)
    (stack,) = [s for s in app.synth().get_nested_assembly(stage.artifact_id).stacks if s.stack_name == "Rhi-Hosts"]
    held = list(stack.template["Resources"].values())
    assert not [r["Type"] for r in held if r["Type"].startswith(IMAGE_BUILDER)]
    # No security group but the seats: the build's group goes with the image.
    groups = [r["Properties"] for r in held if r["Type"] == GROUP]
    numbers = sorted(int(tag["Value"]) for group in groups for tag in group["Tags"] if tag["Key"] == SEAT_TAG)
    assert numbers == list(range(1, parked.hosts.seats + 1))
    assert len(groups) == parked.hosts.seats
    # No archive either: the stack's one file asset is its template.
    assets = json.loads((Path(stage.outdir) / f"{stack.id}.assets.json").read_text(encoding="utf-8"))
    assert [entry["source"]["path"] for entry in assets["files"].values()] == [stack.template_file]
