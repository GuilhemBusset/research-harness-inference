"""The pipeline stack: CDK Pipelines on CodePipeline V2, in superseded execution, from `main`
(system design, section 8.2).

The only thing that deploys the endpoint is this pipeline (requirement R6). It has eight steps:

- its source is this repository, on `main`, through a CodeConnections connection the stack
  creates. The connection starts pending until the owner authorizes it once (section 8.6).
- the mirror of `rhi.pipeline.mirror`, in the stage Build before the synthesis: it copies each image
  the builds pull, by its pinned digest, into the account's private mirror when the mirror lacks
  it, the only read of Docker Hub the pipeline makes for a pin. Its repositories are this stack's.
- the synth step of `rhi.pipeline.synth`: it reads the configuration from SSM into a file outside
  the source tree, checks that no private value of it is in the tree, synthesizes from that file
  and runs the tests.
- the self-update, which CDK Pipelines adds.
- the stage, `EndpointStage`, deployed with no approval and no person in the path, a change that
  widens a permission among them: the examiner and `tests/policy/` hold such a change before the
  merge, and the bounded bootstrap's boundary after it (section 8.4, control 6). Each of its stacks
  deploys in one action that creates or updates it, without a change set, which nothing would read.
- the copy of the weights of `rhi.pipeline.weights`, the first of the stage's steps, before the
  stage's deployment: each GPU pool's model, at its pinned revision, copied into the model bucket,
  so that a release finds its weights when its instances start. A copy that fails fails the
  execution before anything is deployed.
- the hold of `rhi.pipeline.hold`, after the copy of the weights and before the stage's
  deployment: it reads the session switch from the stage's pool-state table and passes once it
  reads off, so a deployment never refreshes a pool or drains the gateway during a class
  (sections 5.6 and 8.2). A session left on for longer than CodeBuild's limit for one build, 36
  hours, fails the execution.
- the verification of `rhi.pipeline.verify`, after the stage's deployment: the smoke tests against
  the deployed endpoint, with the canary's key. A failed test fails the execution. In its
  post-build phase the step writes its marks to this pipeline's artifact bucket, under
  `verification/<execution ID>/`: `not-run`, its reason when it ran no test,
  `failed-smoke-tests`, the IDs of the tests that failed, and `last-stages`, when its tests
  failed, the last lifecycle stage each instance of the pools it tested reached, which it reads
  from their heartbeat rows. The reporter reads them there. When the execution deployed a GPU
  pool's release, the step first waits for that pool's instance refresh to end, then runs the
  smoke tests on the coursework pool as well.
  While the configuration is parked, the stage has no endpoint: the step runs no test and leaves
  `parked` as its reason in `not-run`.

The asset step builds every image asset of the stage for its pool's processor architecture
(sections 4.2 and 4.3): linux/arm64 for the mock pool, linux/amd64 for the GPU pools. CodeBuild's
build hosts are x86_64, so each project that publishes an image first registers an emulator for
arm64 and selects a builder that can target either platform, all pinned (`IMAGE_BUILDER`). It
pulls nothing from Docker Hub: it logs in to the deploying account's registry with its own role,
runs the emulator and the builder from the mirror's copies, and gives the builder the mirror as its
one mirror for Docker Hub, from which BuildKit pulls the base images of the FROM lines.

Beside the pipeline, the reporter of `rhi.pipeline.reporter`: a rule on the pipeline's state and a
function that posts commit statuses to GitHub (step 7), and sends the owner, on the topic of
`rhi.pipeline.notify`, what a public status may not carry of a failure. With it come the
measurement bus and a rule on it that invokes the same function, through which a spike's or the
canary's job hands its numbers to the reporter as events (sections 8.4 and 12). It adds no step to
the pipeline.

Beside the pipeline as well, the log group of `rhi.pipeline.events`, which keeps the pipeline's state
changes for the deployments dashboard, with the rule that sends them there and the log group's
resource policy (section 7.2). It adds no function and no role.

Beside the pipeline too, the spike jobs of `rhi.pipeline.spikes`, one CodeBuild project for each
entry of its list, which the owner starts on a commit of `main` and nothing else starts (sections
8.4 and 12); the weekly GPU canary of `rhi.pipeline.canary`, a job that runs the coursework pool's
smoke tests against what is deployed and that its schedule alone starts, on Sundays at 04:00 UTC
(sections 8.2, step 6, and 14), neither of which exists while the configuration is parked; and the job of `rhi.pipeline.image_promotion`, which promotes a GPU pool's
machine image after a canary start on it passes, writes the pool's image parameter and then starts
an execution of the pipeline (section 4.3). The owner starts it by hand, and nothing else starts it.

A push to `main` is the only trigger of the pipeline, but for the promotion job, which the owner
starts. No CodeBuild project has a webhook: on a public repository
it would run a stranger's code with a role of the account (section 8.3). Every role of this stack
carries the permissions boundary of the bounded bootstrap, by its fixed name, as every role of the
stage does.

The pipeline runs its executions in superseded mode (evidence E20). A stage holds one execution at a
time, and an execution that waits in front of a stage, most often in front of the stage while
another one sits in its hold, is overtaken by a newer one that reaches the same point: the waiting
one ends `Superseded` and the newer one deploys a commit that holds it. The reporter gives the
overtaken commit the verdict of that execution (section 8.4). In queued mode every execution
waited its turn, so a change to the configuration in SSM could deploy only after every merge
queued before it, and an execution stopped by hand to let it through left its commit pending for
good: `Stopped` is a verdict, which no later execution covers.

The stack is environment-agnostic, like the stage: the account and the region come from the
credentials that deploy it (section 10).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import aws_cdk as cdk
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_codeconnections as codeconnections
from aws_cdk import aws_codepipeline as codepipeline
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import pipelines

from rhi.pipeline.canary import GpuCanary
from rhi.pipeline.events import PipelineEvents
from rhi.pipeline.hold import hold_step
from rhi.pipeline.image_promotion import ImagePromotion
from rhi.pipeline.mirror import PREFIX as MIRROR_PREFIX
from rhi.pipeline.mirror import MirrorRepositories, mirror_step
from rhi.pipeline.notify import OwnerTopic
from rhi.pipeline.reporter import Reporter
from rhi.pipeline.spikes import JOBS, SpikeJobs
from rhi.pipeline.synth import synth_step
from rhi.pipeline.verify import verify_step
from rhi.pipeline.weights import copy_weights_step
from rhi.stage import PERMISSIONS_BOUNDARY, EndpointStage

if TYPE_CHECKING:
    from collections.abc import Sequence

    from constructs import Construct, IConstruct

    from rhi.config import Config
    from rhi.pipeline.spikes import SpikeJob

# The only branch that starts the pipeline.
BRANCH = "main"
# The connection's fixed name. The owner finds it under this name to authorize it.
CONNECTION_NAME = "rhi-github"
# The name of the source's action in the pipeline.
SOURCE_ACTION = "GitHub"

# What a project that publishes an image installs, so that one run builds an image for linux/arm64
# as well as one for linux/amd64. Each is pinned, by digest or by version and checksum, and each
# release had been out a week when it was pinned (the cooling-off of sections 9 and 17).
# The two images are named as on Docker Hub, where the mirror's step reads their pins
# (`rhi.pipeline.mirror`), and pulled from the mirror's copies at the same digests.
# The emulator: QEMU's arm64 handler, registered with the host's kernel by this image.
EMULATOR_IMAGE = (
    "tonistiigi/binfmt:qemu-v10.2.3@sha256:400a4873b838d1b89194d982c45e5fb3cda4593fbfd7e08a02e76b03b21166f0"
)
# The builder: Docker's buildx plugin, for the x86_64 build host, checked against its release's checksum.
BUILDX_VERSION = "0.38.2"
BUILDX_SHA256 = "7992ec09413b80ff57ba4e081f56fc833d7bac1d5e71143c6c809e7e6065f6d6"
BUILDX_URL = (
    f"https://github.com/docker/buildx/releases/download/v{BUILDX_VERSION}/buildx-v{BUILDX_VERSION}.linux-amd64"
)
BUILDX_PLUGIN = "$HOME/.docker/cli-plugins/docker-buildx"
# The BuildKit the builder runs in a container. It builds for any platform the emulator adds, and
# loads what it builds into Docker, from where `cdk-assets` tags and pushes it.
BUILDKIT_IMAGE = "moby/buildkit:v0.34.2@sha256:c5f8862f52499773af85bc07695b2379ef08e8002352b0df2c4864c91d78dabe"
BUILDER = "rhi-assets"
# The deploying account's registry, which holds the mirror: read on the build host, from the
# account of the project's role and CodeBuild's region, so that the build specification names no
# account. Version 0.2 of a build specification runs every command in one shell, so the commands
# after this one read it.
REGISTRY = "$RHI_REGISTRY"
FINDS_THE_REGISTRY = (
    'export RHI_REGISTRY="$(aws sts get-caller-identity --query Account --output text)'
    '.dkr.ecr.$AWS_REGION.amazonaws.com"'
)
# The mirror's path in that registry, under which each image is at its path on Docker Hub.
MIRROR = f"{REGISTRY}/{MIRROR_PREFIX}"
# The configuration of the builder's BuildKit: one mirror for Docker Hub, the mirror's path, which
# BuildKit asks first for each base image, by its digest. The registry it mirrors comes from a
# variable of the build (`IMAGE_BUILDER_ENVIRONMENT`) and the host from the shell, so that no
# command CodeBuild logs names Docker Hub.
BUILDKIT_CONFIG = "/tmp/rhi-buildkitd.toml"
WRITES_THE_BUILDKIT_CONFIG = (
    f"""printf '[registry."%s"]\\n  mirrors = ["%s"]\\n' "$RHI_MIRRORED_REGISTRY" "{MIRROR}" > {BUILDKIT_CONFIG}"""
)
IMAGE_BUILDER = [
    FINDS_THE_REGISTRY,
    # Docker logs in with the project's own role, for the two pulls of the daemon below. The
    # builds' pulls carry the login `cdk-assets` makes afterwards with the bootstrap's
    # image-publishing role.
    f'aws ecr get-login-password | docker login --username AWS --password-stdin "{REGISTRY}"',
    f'docker run --privileged --rm "{MIRROR}/{EMULATOR_IMAGE}" --install arm64',
    f'curl -fsSL --create-dirs -o "{BUILDX_PLUGIN}" {BUILDX_URL}',
    f'echo "{BUILDX_SHA256}  {BUILDX_PLUGIN}" | sha256sum -c -',
    f'chmod +x "{BUILDX_PLUGIN}"',
    WRITES_THE_BUILDKIT_CONFIG,
    (
        f'docker buildx create --name {BUILDER} --driver docker-container --driver-opt "image={MIRROR}/{BUILDKIT_IMAGE}"'
        f" --driver-opt default-load=true --buildkitd-config {BUILDKIT_CONFIG} --bootstrap --use"
    ),
]
# `docker build`, as `cdk-assets` runs it, is the builder's: BuildKit, on the builder created above.
# Its progress stays quiet: BuildKit names each base image there by its Docker Hub reference,
# even one it pulls from the mirror. A build that fails still prints its error.
IMAGE_BUILDER_ENVIRONMENT = {
    "DOCKER_BUILDKIT": "1",
    "BUILDX_BUILDER": BUILDER,
    "BUILDKIT_PROGRESS": "quiet",
    "RHI_MIRRORED_REGISTRY": "docker.io",
}


class PipelineStack(cdk.Stack):
    """The pipeline, which deploys `stage` and nothing else. `stage` must not be deployed any
    other way. Beside it, a spike job for each entry of `spike_jobs`, the list of
    `rhi.pipeline.spikes` unless a test gives its own."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: Config,
        stage: cdk.Stage,
        spike_jobs: Sequence[SpikeJob] = JOBS,
    ) -> None:
        super().__init__(
            scope, construct_id, permissions_boundary=cdk.PermissionsBoundary.from_name(PERMISSIONS_BOUNDARY)
        )
        connection = codeconnections.CfnConnection(
            self, "Connection", connection_name=CONNECTION_NAME, provider_type="GitHub"
        )
        # A fixed action name: otherwise CDK Pipelines names the action, and the logical IDs below
        # it, after the repository, which the configuration gives.
        source = pipelines.CodePipelineSource.connection(
            f"{config.github_owner}/{config.github_repo}",
            BRANCH,
            connection_arn=connection.attr_connection_arn,
            action_name=SOURCE_ACTION,
        )
        synth = synth_step(self, source)
        # Before the synthesis, in the stage Build, so before the Assets stage that pulls the images:
        # the copy of each pinned image the mirror lacks. Until the Assets stage reads it, nothing does.
        self.mirror = MirrorRepositories(self, "Mirror")
        synth.add_step_dependency(mirror_step(self, source))
        underlying = codepipeline.Pipeline(
            self,
            "CodePipeline",
            pipeline_type=codepipeline.PipelineType.V2,
            # Superseded (evidence E20): a newer merge overtakes an execution that waits between
            # stages, so nothing has to be stopped by hand to let the newest commit, or a change
            # to the configuration in SSM, deploy. The overtaken commit takes the verdict of the
            # execution that overtook it, which deploys a commit that holds it.
            execution_mode=codepipeline.ExecutionMode.SUPERSEDED,
            # CDK Pipelines sets restart on update only on a pipeline it creates; one handed to it
            # keeps CodePipeline's default, not to restart. A self-update that changes the pipeline
            # (parking, unparking, a new engine image) cancels its execution; with this, the update
            # starts a new one from the head of `main`, which synthesizes from SSM again and runs
            # through, instead of waiting for someone to release a change by hand.
            restart_execution_on_update=True,
        )
        # No change set: each stack of the stage deploys in one action that creates or updates it.
        # Nothing reads a change set, there being no approval, and making one costs about a minute
        # per stack, changed or not (section 8.2, step 5).
        self.pipeline = pipelines.CodePipeline(
            self, "Pipeline", code_pipeline=underlying, synth=synth, use_change_sets=False
        )
        # After every deployment action of the stage: the smoke tests, against what was deployed. The
        # step leaves its marks in the pipeline's artifact bucket, where the reporter reads them. It
        # takes from the stage, as text, what names the stage's heartbeats table to its role: this
        # stack, another assembly, holds no reference to a resource of the stage.
        # Parked, the stage has no endpoint: the step runs no test and leaves the reason `parked`.
        verify = verify_step(
            self,
            source,
            stage=stage,
            artifacts=underlying.artifact_bucket,
            pipeline=underlying,
            parked=config.parked,
        )
        # The first of the stage's steps, before any deployment action of it: the weights of a
        # release that will be deployed, in the model bucket before an instance asks for them.
        copy_weights = copy_weights_step(self, source)
        pre: list[pipelines.Step] = [copy_weights]
        if isinstance(stage, EndpointStage):
            # After the copy and before any deployment action of the stage: the hold, which passes
            # once no session is on. It takes the pools stack's name and the pool-state table's
            # logical ID from the stage as text.
            hold = hold_step(self, source, stage)
            hold.add_step_dependency(copy_weights)
            pre.append(hold)
        self.pipeline.add_stage(stage, pre=pre, post=[verify])
        self.pipeline.build_pipeline()
        self._builds_images_for_both_platforms()

        # CDK grants the source's role the connection's old service prefix only. The source
        # action's documentation asks for both prefixes on the connection, so the new one is added.
        source_scope = underlying.node.find_child("Source").node.find_child(SOURCE_ACTION)
        source_role = source_scope.node.find_child("CodePipelineActionRole")
        assert isinstance(source_role, iam.Role)
        source_role.add_to_principal_policy(
            iam.PolicyStatement(actions=["codeconnections:UseConnection"], resources=[connection.attr_connection_arn])
        )

        # The trigger says what the source already does: a push to `main`, and nothing else.
        (source_action,) = underlying.stages[0].actions
        underlying.add_trigger(
            provider_type=codepipeline.ProviderType.CODE_STAR_SOURCE_CONNECTION,
            git_configuration=codepipeline.GitConfiguration(
                source_action=source_action,
                push_filter=[codepipeline.GitPushFilter(branches_includes=[BRANCH])],
            ),
        )
        # Before the rewrite below, which visits every function of the stack, the reporter's too.
        self.owner_topic = OwnerTopic(self, "OwnerTopic", config=config)
        self.reporter = Reporter(
            self,
            "Reporter",
            config=config,
            pipeline=underlying,
            stage=stage,
            # ty reads the CDK's generated topic as unlike its protocol: jsii passes a renamed parameter by position.
            topic=self.owner_topic.topic,  # ty: ignore[invalid-argument-type]
        )
        # The same state changes, kept in a log group that Grafana reads by its name.
        self.events = PipelineEvents(
            self, "Events", config=config, pipeline=underlying  # ty: ignore[invalid-argument-type] - as above
        )
        # Started by the owner, by hand: it writes a pool's image parameter, then starts the pipeline.
        self.image_promotion = ImagePromotion(self, "ImagePromotion", config=config, pipeline=underlying)
        # CodeBuild validates GitHub source credentials at project creation. The first deploy
        # creates a pending connection. Once the owner authorizes it, self-update adds the jobs.
        first_deploy = self.node.try_get_context("pipeline-first-deploy") == "true"
        repository = f"{config.github_owner}/{config.github_repo}"
        self.spikes = SpikeJobs(
            self,
            "Spikes",
            jobs=() if first_deploy else spike_jobs,
            connection_arn=connection.attr_connection_arn,
            repository=repository,
            stage=stage,
        )
        # Started by its weekly schedule alone; it reads the repository through the connection too.
        # Parked, it has no endpoint to test: no schedule, and no job.
        self.canary = (
            None
            if first_deploy
            else GpuCanary(
                self,
                "Canary",
                connection_arn=connection.attr_connection_arn,
                repository=repository,
                stage=stage,
                parked=config.parked,
            )
        )
        self._as_cfn_lint_reads_it(underlying)

    def _builds_images_for_both_platforms(self) -> None:
        """Gives every project of the asset step that publishes an image `IMAGE_BUILDER`, after
        what CDK Pipelines installs and before it publishes, and their shared role the pulls of
        the emulator and BuildKit from the mirror.

        CDK Pipelines gives every asset project the same build settings, and runs Docker only in
        a project that publishes an image, which it makes privileged for that: a privileged
        project of the asset step is one that publishes an image. A project that publishes files
        is left as it is.
        """
        assets = self.pipeline.node.try_find_child("Assets")
        projects = [] if assets is None else assets.node.find_all()
        # The role CDK Pipelines shares among the projects that publish images, when there is one.
        role = None if assets is None else assets.node.try_find_child("DockerRole")
        if role is not None:
            assert isinstance(role, iam.Role)
            self.mirror.grant_the_image_builder(role)
        for project in projects:
            if not isinstance(project, codebuild.CfnProject):
                continue
            if not self.resolve(project.environment).get("privilegedMode"):
                continue
            build_spec = json.loads(self.resolve(project.source)["buildSpec"])
            install = build_spec["phases"].setdefault("install", {})
            install["commands"] = [*install.get("commands", []), *IMAGE_BUILDER]
            variables = build_spec.setdefault("env", {}).setdefault("variables", {})
            variables.update(IMAGE_BUILDER_ENVIRONMENT)
            project.add_property_override("Source.BuildSpec", json.dumps(build_spec, indent=2))

    def _as_cfn_lint_reads_it(self, underlying: codepipeline.Pipeline) -> None:
        """Rewrites what CDK Pipelines writes and cfn-lint warns about, with the same meaning.

        - The pipeline and each function of the stack name their role, and depend on it as well
          (W3005): each keeps its dependency on its role's policy alone.
        - A deployment action names the bootstrap's execution role with a join of text and pseudo
          parameters (E3703): it is written as the substitution of the same text.
        """
        resources: list[tuple[cdk.CfnResource, iam.IRole | None]] = [(self._resource(underlying), underlying.role)]
        resources += [
            (self._resource(function), function.role)
            for function in self.node.find_all()
            if isinstance(function, lambda_.Function)
        ]
        for resource, role in resources:
            policy = role.node.try_find_child("DefaultPolicy") if role is not None else None
            if policy is not None:
                resource.add_override("DependsOn", [self.get_logical_id(self._resource(policy))])

        pipeline = self._resource(underlying)
        assert isinstance(pipeline, codepipeline.CfnPipeline)
        for at, stage in enumerate(self.resolve(pipeline.stages)):
            for index, action in enumerate(stage["actions"]):
                substitution = _as_substitution(action.get("configuration", {}).get("RoleArn"))
                if substitution is not None:
                    pipeline.add_property_override(f"Stages.{at}.Actions.{index}.Configuration.RoleArn", substitution)

    @staticmethod
    def _resource(construct: IConstruct) -> cdk.CfnResource:
        resource = construct.node.default_child
        assert isinstance(resource, cdk.CfnResource)
        return resource


def _as_substitution(value: Any) -> dict[str, str] | None:
    """A join of text and references with no delimiter, as the `Fn::Sub` of the same text. None
    for anything else."""
    if not isinstance(value, dict) or list(value) != ["Fn::Join"] or value["Fn::Join"][0] != "":
        return None
    text = []
    for part in value["Fn::Join"][1]:
        if isinstance(part, str):
            text.append(part.replace("${", "${!"))
        elif isinstance(part, dict) and list(part) == ["Ref"] and isinstance(part["Ref"], str):
            text.append("${" + part["Ref"] + "}")
        else:
            return None
    return {"Fn::Sub": "".join(text)}
