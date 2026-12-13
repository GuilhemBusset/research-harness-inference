"""The pipeline's own steps, triggers and roles (system design, section 8.4, control 2).

A merge to `main` is deployment rights in the account, and the pipeline is what uses them. A
change to what the pipeline runs therefore shows up as a change to this protected file.

**The reviewed list**, `REVIEWED`, holds the pipeline's stages in order, each with its actions in
the order they run. An action is listed by its name and its type. Two kinds of action are not
listed, because every stack and every asset a later change adds to the stage brings its own:

- an asset-publishing action: a CodeBuild action whose project does nothing but publish assets
  with `cdk-assets`, after installing, to build an image for linux/arm64 as well as linux/amd64,
  an arm64 emulator and a multi-platform builder, each pinned by its digest or by its version and
  checksum, the two images from the mirror in the deploying account's registry after a login to
  it, and the builder configured with that mirror as its one mirror for Docker Hub
  (`INSTALLS_THE_IMAGE_BUILDER`). It is left out in the asset stage, and so is that stage
  while it holds nothing else: CDK Pipelines creates it with the first asset;
- a stack's deployment action: a CloudFormation action that prepares or executes a change set, or
  creates and updates a stack.

Rules hold those two, and every action:

- an asset-publishing action is in the asset stage, and every action of that stage is a CodeBuild
  action. One that does more than publish assets is a step like any other, held by the list;
- no stage of a pipeline holds a manual approval, an action of the category `Approval`, whatever
  it follows or precedes: a deployment has no person in its path, a change that widens a
  permission among them, which the examiner and these rules hold before the merge and the bounded
  bootstrap's boundary after it (section 8.4, control 6). CDK Pipelines' approval on widened
  permissions (`ConfirmPermissionsBroadening`) and its `ManualApprovalStep` each make one. A
  CloudFormation action that deletes a stack is a step, held by the list;
- the pipeline starts on a push to `main` and on nothing else: its source is the connection's, on
  that branch; a trigger filters pushes to that branch, and never pull requests or tags; and no
  EventBridge rule or schedule of any template targets a pipeline: not one of the pipeline's
  template by its reference, not one of another template by an import of the pipeline's
  export, and none by a CodePipeline ARN (section 8.2). The promotion job starts an execution
  through the API, after the owner started the job by hand, which none of these is;
- no CodeBuild project has a webhook: on a public repository it would run a stranger's code with
  a role of the account (section 8.3);
- every role of every template carries the permissions boundary of the bounded bootstrap, by its
  fixed name, in the deploying account (`setup/bootstrap/README.md`);
- the role of the synth step, the project of a CodeBuild action of the stage `Build`, may read the
  parameters under /rhi/config/ and no other parameter or secret (section 8.2, step 2): every
  statement it is allowed whose actions reach a read of a parameter or a secret, or assume another
  role, which could read them in its place, names only parameters under that path, in the
  deploying account. A statement written as `NotAction` or `NotResource`, and a managed policy the
  template does not hold, are taken as reaching everything;
- the role of a function that an EventBridge rule of a pipeline's template invokes, the reporter
  (section 8.2, step 7), may read the reporter's one secret, `rhi/reporter/github-app`; read and
  list the executions of the template's own pipeline, and of no other pipeline; the events of the
  stacks that pipeline deploys, by the names its CloudFormation actions give them, and of no other
  stack; the objects of the pipeline's artifact bucket, where each execution's synthesized
  templates are, and the marks of its verification under `verification/`; list that bucket, under
  the condition that the listed prefix is under `verification/` (`LISTS_THE_MARKS`), alone, so it
  is shown the marks' keys and no other; publish to the owner's topic, the one topic of the
  template that the function's `RHI_REPORTER_TOPIC` names, and to no other; and write to the
  function's own log group. Nothing else: every action it is allowed is one of `REPORTER_READS`,
  each on resources of its kind only, and a wildcard action, `NotAction`, `NotResource` and a
  managed policy the template does not hold are taken as reaching more;
- the role of the verification, the project of a CodeBuild action named `Verify` (section 8.2,
  step 6), may read the canary's one secret, `rhi/canary-key`; query the workspace of the stage
  the action is in: the workspaces of the deploying account and region, under the condition that
  names the tag `rhi-stage` and a value that a workspace of a stack that stage deploys carries,
  and no workspace of any other template; read the release parameters, `/rhi/pools/<pool>/release`,
  that the stacks that stage deploys hold, each by its name; read by pool, with `dynamodb:Query`
  and no other action, the items of the stage's heartbeats table and of no other table: the table
  of a stack that stage deploys whose name the action is given in `RHI_VERIFY_HEARTBEATS_TABLE`,
  as an output of that stack, named as CloudFormation names a table that has no name of its own,
  the stack's name, a hyphen, the table's logical ID, a hyphen and a wildcard for the suffix it
  generates, in the deploying account and region (section 8.4); for the sessions it books, on the
  mock pool and on the coursework pool, read the one stack resource that names the stage's
  pool-state table, `cloudformation:DescribeStackResource` on a stack that the stage deploys and
  whose template holds the pool-state table, and read and write, with `dynamodb:GetItem` and
  `dynamodb:PutItem` and no other action, the items of that table whose partition key is the mock
  pool's name, `mock`, or the coursework pool's, `coursework`: the table is named as the hold's role
  names it, and the statement's condition is `ForAllValues:StringEquals` on `dynamodb:LeadingKeys`
  with those names, one or both and no other, alone, so the role reaches no third pool's items,
  not every item, and no other table; write objects under
  `verification/` of the pipeline's artifact bucket; and, for the decision whether the execution
  verifies on the coursework pool, which compares each release parameter with an earlier version
  of itself, list the executions of the pipeline the action is in, by its ARN, and of no other
  pipeline. Beside those it holds what CDK Pipelines gives every project: a read of the artifact
  bucket, and its own log group and report groups. Nothing else: every action it is allowed is one
  of `VERIFICATION_MAY`, each on resources of its kind only, read as the reporter's are, so no
  action of Auto Scaling, the describing of groups and of instance refreshes included, no action
  of SSM but `ssm:GetParameter` and no other action of CodePipeline, on any resource;
- the role of the hold, the project of a CodeBuild action named `Hold` (sections 5.6 and 8.2; agent
  hosts design, sections 8.2 and 8.3), which passes once the session switch reads off and, on a
  deployment that parks, once the hosts table holds no host row, may read the one stack resource
  that names the stage's pool-state table or its hosts table, `cloudformation:DescribeStackResource`
  on a stack that the stage the action is in deploys and whose template holds the pool-state table
  or the hosts table, by its name, `stack/<name>/*`; read the pool-state table's items,
  `dynamodb:GetItem` on the pool-state table of such a stack and of no other stack; and read the
  hosts table whole, `dynamodb:Scan` on the hosts table of such a stack and of no other stack. Each
  table is named as CloudFormation names a table that has no name of its own, the stack's name, a
  hyphen, the table's logical ID, a hyphen and a wildcard for the suffix it generates, in the
  deploying account and region. Beside those it holds what CDK Pipelines gives every project: a
  read of the artifact bucket, and its own log group and report groups. Nothing else: every action
  it is allowed is one of `HOLD_MAY`, each on resources of its kind only, read as the reporter's
  are, so no write of either table, no scan of the pool-state table and no read of an item of the
  hosts table;
- no role of any template but the reporter's may read the reporter's secret (section 8.4): the
  App's key is the only GitHub credential in the account. A statement reaches the secret when one
  of its actions matches a read of a secret (`SECRET_READS`) and one of its resources may name the
  secret, in any partition, region and account and whatever six characters Secrets Manager adds
  to its name, a wildcard and a value of the template read as matching anything; `NotAction` and
  `NotResource` reach everything. A managed policy the template does not hold is taken as
  reaching it too;
- no role may both put events on the measurement bus, `rhi-measurements`, and read that secret: a
  job sends the reporter its numbers because it must not hold the credential (section 12). A
  statement reaches the bus when one of its actions matches `events:PutEvents` and one of its
  resources may name the bus, in any partition, region and account, read as above;
- no role of any template may write to the model bucket but the role of the step that copies the
  weights, the project of a pipeline's CodeBuild action named `CopyWeights` (section 4.4): the
  copy job verifies each file against its manifest before it writes it, so the bucket holds
  verified files only for as long as it has that one writer. A statement writes to the bucket
  when one of its actions matches the putting or the deleting of an object (`OBJECT_WRITES`) and
  one of its resources may name an object of a bucket whose name starts as the model bucket's,
  `rhi-models-`, in any partition, read as above. One value of the template is read for what it
  is: a reference to a bucket of the role's own template stands for that bucket's name, and a
  bucket with no name of its own, which CloudFormation names, is not the model bucket;
- the promotion job, the CodeBuild project named `rhi-promote-image` in a pipeline's template
  (section 4.3), is started by the owner by hand and by nothing else: it has no webhook, no action
  of any pipeline runs it, and no EventBridge rule or schedule of any template targets it, by a
  reference in its own template, by an import of what that template exports of it, or by its
  name in a CodeBuild ARN;
- no role of any template but the promotion job's may write a pool's image parameter: a statement
  writes one when one of its actions matches `ssm:PutParameter` and one of its resources may name
  a parameter under /rhi/images/, in any partition, region and account, read as above. The job
  writes it only after a canary start on the image passed, so no other path changes the driver
  under a pinned engine. A role's statements are read across the app for this rule, as for the
  next;
- no role of any template but the promotion job's may start an instance: a statement starts one
  when one of its actions matches `ec2:RunInstances` or `ec2:StartInstances` and one of its
  resources may name an instance, read as above. Auto Scaling starts a pool's instances with its
  own service-linked role, which no template holds, at the size the scaler alone sets
  (section 5.1). For these two rules a role's statements are read across the app: its own, those of
  the app's managed policies it names, and those of every policy of any template
  (`AWS::IAM::Policy`, `AWS::IAM::ManagedPolicy`, `AWS::IAM::RolePolicy`) that names the role, by
  a reference, by an import or by the name the role is given; a name that deployment chooses may
  be any role's, and an action or a resource that is not written out, which deployment chooses
  (a parameter of the template, a condition, a dynamic reference), may be the write or the start,
  and the parameter or the instance. One other role is
  admitted, the execution role of the hosts' image, only for a build (agent hosts design,
  sections 4.2 and 8.4): a role that the service imagebuilder.amazonaws.com alone may assume,
  whatever its tags, each of whose statements that may start an instance, on any resource, names
  no launch template, and names a security group only by a reference to a group of the app's
  templates that carries no tag `rhi-seat`. So it starts nothing from the hosts' launch template
  and nothing in a seat. Here a resource built from a reference to a resource of the app, or
  from an import of one, is read as that resource, in the template that writes the statement: a
  group's ID alone, or the ARN of a security group written around it by `Fn::Join` or `Fn::Sub`.
  A resource the test cannot read, one that deployment chooses, `*`, a pattern of every group or
  of every launch template, `NotAction`, `NotResource` and a managed policy no template holds,
  any of AWS's own included, count as naming every one; a group whose tags are not written out,
  or whose tag's key deployment chooses, is a seat's, and a key written out is read as EC2 reads
  it, case and all; and a role that Image Builder shares with another principal is a role like
  any other. The hosts API's role is admitted too, only under the conditions of its launch (agent
  hosts design, sections 8.3 and 8.4). It is known as the single-writer test knows it: the role
  of the one Lambda function that the module `created_by` names `hosts_api` created, which that
  module created too; a role of any other module stays refused. Each statement it holds across
  the app that may name `ec2:RunInstances`, `ec2:CreateTags` or `iam:PassRole`, an action matched
  as above, holds no `NotAction` and no `NotResource`, whether or not the role may launch. A launch
  statement names only these: the hosts' template, `rhi-host`, by a reference to it; `instance/*`;
  `volume/*` and `network-interface/*`; a subnet by the reference to, the import of or the read of
  the output of a subnet of the app tagged `aws-cdk:subnet-name` `Private`, an export's name read
  around its stack's name; `security-group/*`; and `image/*`. The template and a subnet are named
  by an ARN in the deploying partition, region and account, each a pseudo parameter. Each kind but
  the template requires `ec2:LaunchTemplate` equal to that template's ARN, by `StringEquals`,
  `ArnEquals` or `ArnLike` on that ARN around a reference to it; across its statements the role
  names one launch template and passes one role. The instances
  also require `ec2:InstanceType` equal to the four types of the configuration's hosts settings,
  `aws:RequestTag/rhi-host` and `aws:RequestTag/rhi-seat` present (`Null` false), and
  `aws:TagKeys` within those two (`ForAllValues:StringEquals`). The security groups also require
  `aws:ResourceTag/rhi-seat` present, and the image requires `ec2:IsLaunchTemplateResource` true.
  A statement that names two kinds requires both kinds' conditions. A condition is required when
  its operator does not end in `IfExists`. `ec2:CreateTags` is on `instance/*` alone, under
  `ec2:CreateAction` equal to `RunInstances` and the tag keys within the two. `iam:PassRole` names
  the role of the app tagged `rhi-instance-role` `hosts` alone, by a reference, under
  `iam:PassedToService` equal to `ec2.amazonaws.com`. Anything else is refused with
  `HOSTS_API_LAUNCHES_MORE`: `*`, another kind, a value the test cannot read, and a managed
  policy no template holds, AWS's own included, the one that only writes a function's logs too,
  whose statements the test cannot read. A statement that may
  start a stopped instance, `ec2:StartInstances`, is refused as for any role. The rule reads what
  a role is granted, not that EC2 enforces a condition as written;
- the hosts API's role, known as above, connects only under the conditions of the trust boundary
  (agent hosts design, sections 6.2, 8.3 and 8.4), so that in the wrong hands it opens sessions to
  port 22 of a host only. Each statement it holds across the app that may name
  `ec2-instance-connect:SendSSHPublicKey`, `ssm:StartSession` or `ssmmessages:OpenDataChannel`, an
  action matched as above, holds no `NotAction` and no `NotResource`, names one of the three alone,
  and holds only these, each resource an ARN in the deploying partition, region and account, each
  a pseudo parameter: the key push on `instance/*` of EC2, under `Null` false on
  `aws:ResourceTag/rhi-host` or `ec2:ResourceTag/rhi-host` and `ec2:osuser` equal to `ubuntu` by
  `StringEquals`, alone; the session start either on `instance/*` of EC2 under `Null` false on
  `ssm:resourceTag/rhi-host`, as the connect role writes it, or on the stack's document
  `rhi-host-ssh` of Systems Manager by its name, alone, never on both in one statement, since IAM
  reads a condition on each resource of a call and a document carries no host's tag; and the data
  channel on `session/*` of Systems Manager under `StringEquals` on
  `ssm:resourceTag/aws:ssmmessages:session-id` equal to `${aws:userid}`, alone. A condition is
  required when its operator does not end in `IfExists`. The role holds no statement that may name
  `ssm:ResumeSession` or `ssm:TerminateSession`, which the design does not grant. Anything else is
  refused with `HOSTS_API_CONNECTS_MORE`: `*`, another kind or name, AWS's `AWS-StartSSHSession`,
  `SSM-SessionManagerRunShell`, another document and `document/*` among them, a value the test
  cannot read, and a managed policy no template holds, whose statements the test cannot read. The
  rule reads the hosts API's role alone, not the connect role or any other, and what it is granted,
  not that the services enforce a condition as written;
- a spike job, a CodeBuild project whose build specification runs a script under `spikes/`
  (sections 8.4 and 12), is started by the owner and by nothing else, as the promotion job is: it
  has no webhook, no action of any pipeline runs it, and no EventBridge rule or schedule of any
  template targets it, by a reference in its own template, by an import of what that template
  exports of it, or by its name in a CodeBuild ARN;
- a spike job's role may do what `SPIKES_MAY` lists, each action on resources of its kind only,
  and nothing else: read the parameters under /rhi/config/ by path; read the records of the stage's
  pool-state table, an unnamed table of a stack a pipeline deploys whose logical ID is the pool
  tables' `PoolState`, by the name CloudFormation gives it; write, with `dynamodb:PutItem` and no
  other action, the items of that table whose partition key is the mock pool's name, `mock`, for
  the session a job books on that pool (section 12): the statement's condition is
  `OF_THE_MOCK_POOL`, alone, in the form the verification's role has for its two pools, so the role
  writes no other pool's items, the coursework pool's among them, not every item, and no other
  table; read the spikes' one secret, `rhi/spike-keys`; query the workspace of a stage a pipeline deploys, by the condition on its tag
  alone, as the verification's role does; put events on the measurement bus; use the connection of
  its own template; write to the log group its project names and use the key its project is
  encrypted with; send the contract check (section 4.1), `ssm:SendCommand` on the document
  `rhi-engine-contract` of the deploying account and region and on its instances, a statement
  that names an instance only under the condition `ON_A_POOL`, alone, whose values are the tags
  `rhi-pool` the launch templates of a stack a pipeline deploys give their instances; and read the
  invocations, `ssm:ListCommandInvocations`, which AWS grants only on every resource. So no action
  of Auto Scaling, EC2 or IAM, and no other secret. A wildcard
  action, `NotAction`, `NotResource` and a managed policy the template does not hold are taken as
  reaching more;
- the weekly GPU canary, the CodeBuild project named `rhi-gpu-canary` (sections 8.2, step 6, and
  14), is started by its schedule, and its schedule starts it and nothing else. The schedule is
  the EventBridge rule or schedule named `rhi-gpu-canary`, known by that name and not by its
  target: a template that holds the canary's project holds exactly one, and each has one target,
  the canary's project of its own template, by a reference to its ARN. The role it gives that
  target may start a build of that project, `codebuild:StartBuild` on its ARN, and nothing else:
  a wildcard action or resource, `NotAction`, `NotResource` and a managed policy the template does
  not hold are taken as reaching more;
- the canary's job tests what is deployed and starts no deployment: its project's role may not
  start an execution of any pipeline, `codepipeline:StartPipelineExecution` on any CodePipeline
  ARN, read as above. A role its template does not hold is taken as one that may;
- the canary's job role may do what `CANARY_MAY` lists, each action on resources of its kind only,
  and nothing else: read the canary's one secret, `rhi/canary-key`; query the workspace of a stage
  a pipeline deploys, by the condition on its tag alone, as the verification's role does; read the
  release parameters, `/rhi/pools/<pool>/release`, that the stacks hold which the pipelines of its
  own template deploy, each by its name; read by pool, with `dynamodb:Query`, the heartbeats table
  a verification of those pipelines is told of, as the verification's role names it; for the
  session it books on the coursework pool, read the one stack resource that names the pool-state
  table, `cloudformation:DescribeStackResource` on a stack those pipelines deploy and whose
  template holds the pool-state table, and read and write, with `dynamodb:GetItem` and
  `dynamodb:PutItem` and no other action, the items of that table, named as the hold's role names
  it; put events on the measurement bus; use the connection of its own template; and write to the
  log group its project names. Every statement that reads or writes items of either table carries
  the condition `OF_THE_COURSEWORK_POOL`, alone: `ForAllValues:StringEquals` on
  `dynamodb:LeadingKeys` with the coursework pool's name, `coursework`, as its only value, so the
  role reaches no other pool's items, the mock pool's among them, not every item, and no other
  table. So no action of CodePipeline, Auto Scaling, EC2 or IAM, and no other secret. A wildcard
  action, `NotAction`, `NotResource`, a role its template does not hold and a managed policy the
  template does not hold are taken as reaching more.

The list is that of the app's pipeline, `src/rhi/pipeline/stack.py`. The checks are shown on
pipelines built here with CDK Pipelines, against `BUILT`, the list of the pipeline `built` makes.
"""

from __future__ import annotations

import copy
import fnmatch
import functools
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from types import ModuleType

    Templates = Mapping[str, Mapping[str, Any]]
    # A stage and its listed actions, each as `(name, type)`.
    Reviewed = list[tuple[str, list[tuple[str, str]]]]
    # What a test does to the pipeline's stack and to the pipeline, given the CDK library.
    Change = Callable[[ModuleType, Any, Any], None]
    # What a statement of a reporter's role names, given the same.
    Names = Callable[[ModuleType, Any, Any], str]
    # What a test does to the templates of a hosts API and to the module that created each resource.
    HostsChange = Callable[[dict[str, dict[str, Any]], dict[tuple[str, str], str]], None]

# The reviewed list: the pipeline of `src/rhi/pipeline/stack.py`.
REVIEWED: Reviewed = [
    ("Source", [("GitHub", "Source/AWS/CodeStarSourceConnection")]),
    # Before the synthesis, which depends on it: the copy of the pinned images into the mirror.
    ("Build", [("Mirror", "Build/AWS/CodeBuild"), ("Synth", "Build/AWS/CodeBuild")]),
    ("UpdatePipeline", [("SelfMutate", "Build/AWS/CodeBuild")]),
    (
        "Rhi",
        [
            # Before the stage's deployment actions, which the list leaves out: the copy of the
            # weights, then the hold, which passes once no session is on.
            ("CopyWeights", "Build/AWS/CodeBuild"),
            ("Hold", "Build/AWS/CodeBuild"),
            # After them.
            ("Verify", "Build/AWS/CodeBuild"),
        ],
    ),
]

# The types of action the rules name, as `Category/Owner/Provider`.
CODEBUILD = "Build/AWS/CodeBuild"
CLOUDFORMATION = "Deploy/AWS/CloudFormation"
CONNECTION = "Source/AWS/CodeStarSourceConnection"

# The name CDK Pipelines gives the stage that publishes assets.
ASSET_STAGE = "Assets"
# What a project that only publishes assets runs, as CDK Pipelines writes it.
PUBLISHES_ASSETS = re.compile(r'cdk-assets --path "[\w./-]+" --verbose publish "[\w:.-]+"')
INSTALLS_THE_PUBLISHER = re.compile(r"npm install -g cdk-assets@[\w.-]+")
# What a project that publishes images may also run, as `src/rhi/pipeline/stack.py` writes it: the
# login to the deploying account's registry, whose host it reads on the build host, an arm64
# emulator and a builder for either platform, each image from the mirror in that registry by its
# digest, the builder's configuration with that mirror as its one mirror, and the builder's
# download by its version, checked against its checksum (sections 4.2 and 8.2, step 4).
DIGEST = r"(:[\w.-]+)?@sha256:[0-9a-f]{64}"
BUILDX = r"\$HOME/\.docker/cli-plugins/docker-buildx"
MIRROR = r"\$RHI_REGISTRY/rhi-mirror"
BUILDKIT_CONFIG = r"/tmp/rhi-buildkitd\.toml"
# The builder's configuration: its one mirror, the mirror's path, for the registry the variable
# `MIRRORED_REGISTRY` names, which the build specification sets to Docker Hub's (`mirrors_docker_hub`).
MIRRORED_REGISTRY = "RHI_MIRRORED_REGISTRY"
CONFIGURES_THE_BUILDKIT = re.compile(
    rf"""printf '\[registry\."%s"\]\\n  mirrors = \["%s"\]\\n' "\${MIRRORED_REGISTRY}" """
    rf'"{MIRROR}" > {BUILDKIT_CONFIG}'
)
# The registry's host, read from the caller's account and CodeBuild's region: every other command
# that reads it runs after this one (`finds_the_registry_first`).
REGISTRY_VARIABLE = "RHI_REGISTRY"
FINDS_THE_REGISTRY = re.compile(
    r'export RHI_REGISTRY="\$\(aws sts get-caller-identity --query Account --output text\)'
    r'\.dkr\.ecr\.\$AWS_REGION\.amazonaws\.com"'
)
INSTALLS_THE_IMAGE_BUILDER = [
    FINDS_THE_REGISTRY,
    re.compile(r'aws ecr get-login-password \| docker login --username AWS --password-stdin "\$RHI_REGISTRY"'),
    re.compile(rf'docker run --privileged --rm "{MIRROR}/tonistiigi/binfmt{DIGEST}" --install arm64'),
    re.compile(
        rf'curl -fsSL --create-dirs -o "{BUILDX}" '
        r"https://github\.com/docker/buildx/releases/download/v(\d+\.\d+\.\d+)/buildx-v\1\.linux-amd64"
    ),
    re.compile(rf'echo "[0-9a-f]{{64}}  {BUILDX}" \| sha256sum -c -'),
    re.compile(rf'chmod \+x "{BUILDX}"'),
    CONFIGURES_THE_BUILDKIT,
    re.compile(
        r"docker buildx create --name [\w-]+ --driver docker-container"
        rf' --driver-opt "image={MIRROR}/moby/buildkit{DIGEST}"'
        rf" --driver-opt default-load=true --buildkitd-config {BUILDKIT_CONFIG} --bootstrap --use"
    ),
]
# The modes of a CloudFormation action that only deploy a stack: the others delete one, or replace
# one that failed.
DEPLOYS = ("CHANGE_SET_REPLACE", "CHANGE_SET_EXECUTE", "CREATE_UPDATE")

BRANCH = "main"
# The boundary, as `Fn::Sub` would write its ARN: the fixed name, in the account that deploys.
BOUNDARY = "rhi-permissions-boundary"
BOUNDARY_ARN = re.compile(r"arn:(aws[a-z-]*|\$\{AWS::Partition\}):iam::\$\{AWS::AccountId\}:policy/" + BOUNDARY)

# What the synth role may read: the configuration's parameters, by path or by name, in the deploying
# account, as `Fn::Sub` would write their ARNs.
SYNTH_STAGE = "Build"
CONFIGURATION = re.compile(
    r"arn:(aws[a-z-]*|\$\{AWS::Partition\}):ssm:(\$\{AWS::Region\}|[a-z0-9-]+|\*):\$\{AWS::AccountId\}:"
    r"parameter/rhi/config(/[\w./*-]*)?"
)
# The actions that read a parameter or a secret, or assume a role that could read them.
READS = (
    "ssm:GetParameter",
    "ssm:GetParameters",
    "ssm:GetParametersByPath",
    "ssm:GetParameterHistory",
    "secretsmanager:GetSecretValue",
    "secretsmanager:BatchGetSecretValue",
    "sts:AssumeRole",
)

# The reporter's one secret, which the owner creates (section 8.6, step 3), and the actions its role
# may be allowed, each with the kind of resource it may be allowed on.
REPORTER_SECRET = "rhi/reporter/github-app"
REPORTER_READS = {
    "secretsmanager:GetSecretValue": "secret",
    "codepipeline:GetPipelineExecution": "pipeline",
    "codepipeline:GetPipelineState": "pipeline",
    "codepipeline:ListActionExecutions": "pipeline",
    "codepipeline:ListPipelineExecutions": "pipeline",
    "cloudformation:DescribeStackEvents": "stacks",
    "s3:GetObject": "artifacts",
    "s3:ListBucket": "marks",
    "sns:Publish": "topic",
    "logs:CreateLogStream": "logs",
    "logs:PutLogEvents": "logs",
}
# The kind of resource a listing is allowed on, the artifact bucket itself, and the one condition
# such a statement carries: the listed prefix is under the verification's.
MARKS = "marks"
LISTS_THE_MARKS = {"StringLike": {"s3:prefix": "verification/*"}}
# The verification: the name of its action, the canary's secret, the prefix it writes under, the tag
# its stage's workspace is named by, the name of a pool's release parameter, the variable that names
# its stage's heartbeats table to it, as an output of a deployed stack, and the actions its role
# may be allowed, each with the kind of resource it may be allowed on. The last three groups are
# what CDK Pipelines gives every project of the pipeline.
VERIFY_ACTION = "Verify"
CANARY_SECRET = "rhi/canary-key"
VERIFICATION_PREFIX = "verification"
STAGE_TAG = "rhi-stage"
RELEASE_PARAMETER = re.compile(r"/rhi/pools/[a-z0-9-]+/release")
HEARTBEATS_TABLE = "RHI_VERIFY_HEARTBEATS_TABLE"
STACK_OUTPUT = re.compile(r"#\{(\w+)\.(\w+)\}")
# The pools the verification books, and the one condition under which its role may read and write
# items of the pool-state table: every partition key of the request is one of those pools' names.
MOCK_POOL = "mock"
COURSEWORK_POOL = "coursework"
BOOKED_POOLS = [MOCK_POOL, COURSEWORK_POOL]
OF_THE_BOOKED_POOLS = {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": BOOKED_POOLS}}
# The one condition under which a spike job's role may write items of that table: the same
# operator on the same key, with the mock pool's name alone.
OF_THE_MOCK_POOL = {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [MOCK_POOL]}}
VERIFICATION_MAY = {
    "secretsmanager:GetSecretValue": "secret",
    "aps:QueryMetrics": "workspaces",
    "ssm:GetParameter": "parameters",
    "dynamodb:Query": "heartbeats",
    "cloudformation:DescribeStackResource": "pools stack",
    "dynamodb:GetItem": "pool-state",
    "dynamodb:PutItem": "pool-state",
    "s3:PutObject": "verification",
    "codepipeline:ListPipelineExecutions": "own pipeline",
    "s3:GetBucket*": "artifacts",
    "s3:GetObject*": "artifacts",
    "s3:List*": "artifacts",
    "logs:CreateLogGroup": "logs",
    "logs:CreateLogStream": "logs",
    "logs:PutLogEvents": "logs",
    "codebuild:BatchPutCodeCoverages": "reports",
    "codebuild:BatchPutTestCases": "reports",
    "codebuild:CreateReport": "reports",
    "codebuild:CreateReportGroup": "reports",
    "codebuild:UpdateReport": "reports",
}
# The hold: the name of its action, and the actions its role may be allowed, each with the kind of
# resource it may be allowed on. The last three groups are what CDK Pipelines gives every project.
HOLD_ACTION = "Hold"
HOLD_MAY = {
    "cloudformation:DescribeStackResource": "stage stacks",
    "dynamodb:GetItem": "pool-state",
    "dynamodb:Scan": "hosts table",
    "s3:GetBucket*": "artifacts",
    "s3:GetObject*": "artifacts",
    "s3:List*": "artifacts",
    "logs:CreateLogGroup": "logs",
    "logs:CreateLogStream": "logs",
    "logs:PutLogEvents": "logs",
    "codebuild:BatchPutCodeCoverages": "reports",
    "codebuild:BatchPutTestCases": "reports",
    "codebuild:CreateReport": "reports",
    "codebuild:CreateReportGroup": "reports",
    "codebuild:UpdateReport": "reports",
}
# What reads a secret, and every ARN of the reporter's secret and of the measurement bus, as patterns
# that a resource of a statement must overlap to reach them (`overlaps`): any partition, region and
# account, and the six characters Secrets Manager chooses and adds to a secret's name. `FIELD` stands
# for one field of an ARN, any run of characters without a colon.
FIELD = "\x00"
SECRET_READS = ("secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue")
SECRET_ARN = f"arn:{FIELD}:secretsmanager:{FIELD}:{FIELD}:secret:{REPORTER_SECRET}-??????"
MEASUREMENT_BUS = "rhi-measurements"
# The AWS managed policy CDK gives the functions it adds itself:
# it allows creating a log group and writing logs, and nothing else.
WRITES_LOGS_ONLY = re.compile(
    r"arn:(aws[a-z-]*|\$\{AWS::Partition\}):iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
)
PUTS_EVENTS = ("events:PutEvents",)
BUS_ARN = f"arn:{FIELD}:events:{FIELD}:{FIELD}:event-bus/{MEASUREMENT_BUS}"
# The step that copies the weights, by its action's name; what the model bucket's name starts with,
# before the account and the region (`src/rhi/pools/model_store.py`); what writes to a bucket, the
# putting of an object, which an upload in parts is too, and the deleting of one; and every ARN of
# an object of the model bucket, as a pattern.
COPY_ACTION = "CopyWeights"
MODEL_BUCKET = "rhi-models"
OBJECT_WRITES = ("s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion")
MODEL_OBJECT_ARN = f"arn:{FIELD}:s3:::{MODEL_BUCKET}-*"
# A reference to a resource of the template, as `arn_text` writes one: by itself, which is a
# bucket's name, or by its ARN.
REFERENCE = re.compile(r"\$\{(\w+)(\.Arn)?\}")
# What stands for the name of a bucket that has none of its own: no name matches it.
UNNAMED = "\x01"
PARTITION = r"arn:(aws[a-z-]*|\$\{AWS::Partition\})"
HERE = r"\$\{AWS::Region\}:\$\{AWS::AccountId\}"
# The pseudo parameters that fill one field of an ARN.
PSEUDO_FIELD = re.compile(r"\$\{AWS::(Partition|Region|AccountId|URLSuffix)\}")

UNLISTED = "the pipeline has it and the reviewed list does not"
MISSING = "the reviewed list has it and the pipeline does not"
ANOTHER_ORDER = "the pipeline's stages and actions are not in the order of the reviewed list"
ASSETS_ELSEWHERE = "an asset-publishing action outside the asset stage"
NOT_CODEBUILD = "an action of the asset stage that is not a CodeBuild action"
MANUAL_APPROVAL = "a manual approval action"
ANOTHER_TRIGGER = "a trigger other than a push to `main`"
WEBHOOK = "a CodeBuild project with a webhook"
NO_BOUNDARY = "a role without the permissions boundary of the bounded bootstrap"
READS_MORE = "a synth role that may read more than the parameters under /rhi/config/"
REPORTS_MORE = (
    "a reporter's role that may do more than read its secret, its pipeline's records, templates and"
    " verification marks, and publish to its own topic"
)
VERIFIES_MORE = (
    "a verification's role that may do more than read the canary's secret, query its stage's workspace,"
    " read its stage's release parameters, query its stage's heartbeats table, read its stage's pools stack's"
    " resources, read and write the mock pool's items of its pool-state table, write under verification/,"
    " and list its own pipeline's executions"
)
HOLDS_MORE = (
    "a hold's role that may do more than read the stage's pools and hosts stacks' resources, the session switch of"
    " its pool-state table and the whole of its hosts table"
)
SECRET_ELSEWHERE = "a role other than the reporter function's that may read the reporter's secret"
MEASURES_AND_READS = "a role that may put events on the measurement bus and read the reporter's secret"
WRITES_WEIGHTS = "a role other than the copy step's that may write to the model bucket"
# The variable that names the reporter's topic to its function.
REPORTER_TOPIC = "RHI_REPORTER_TOPIC"
# The promotion job, by its project's name; what writes a parameter, and every ARN of a pool's image
# parameter; what starts an instance, and every ARN of an instance.
PROMOTION_PROJECT = "rhi-promote-image"
PARAMETER_WRITES = ("ssm:PutParameter",)
IMAGE_PARAMETER_ARN = f"arn:{FIELD}:ssm:{FIELD}:{FIELD}:parameter/rhi/images/*"
INSTANCE_STARTS = ("ec2:RunInstances", "ec2:StartInstances")
INSTANCE_ARN = f"arn:{FIELD}:ec2:{FIELD}:{FIELD}:instance/*"
PROMOTION_STARTED = "a promotion job that something other than the owner may start"
WRITES_IMAGES = "a role other than the promotion job's that may write an image parameter"
STARTS_INSTANCES = (
    "a role that may start an instance and is neither the promotion job's nor an image's execution role that"
    " starts one only for a build"
)
# The image's execution role: the one service that may assume it, every ARN of a launch template
# and of a security group, the tag of a seat's group, and what stands for the ID of a security
# group of the app in a resource read for the admission, which no ARN holds.
IMAGE_BUILDER_SERVICE = "imagebuilder.amazonaws.com"
LAUNCH_TEMPLATE_ARN = f"arn:{FIELD}:ec2:{FIELD}:{FIELD}:launch-template/*"
SECURITY_GROUP_ARN = f"arn:{FIELD}:ec2:{FIELD}:{FIELD}:security-group/*"
SEAT_TAG = "rhi-seat"
GROUP = "\x02"
# A resource that names one group of the app and nothing else: its ID alone, or the ARN of a
# security group around it, each field of the ARN written out or a pseudo parameter.
ONE_GROUP = re.compile(rf"(arn:[^:*?]+:ec2:[^:*?]*:[^:*?]*:security-group/)?{GROUP}")
# The hosts API (agent hosts design, sections 8.3 and 8.4): the `created_by` name of the module that
# creates its function and its role, the hosts' launch template by its fixed name, the two tags a
# host's launch carries and admits, the tag of the hosts' instance role, the tag of the app's private
# subnets (`rhi.network.vpc`), the one service the role is passed to, and what stands for a
# reference to a resource of the app in a resource read for the admission, which no ARN holds.
HOSTS_API = "hosts_api"
HOSTS_TEMPLATE = "rhi-host"
HOST_TAG_KEYS = ("rhi-host", "rhi-seat")
HOSTS_INSTANCE_ROLE = {"Key": "rhi-instance-role", "Value": "hosts"}
PRIVATE_SUBNET = {"Key": "aws-cdk:subnet-name", "Value": "Private"}
EC2_SERVICE = "ec2.amazonaws.com"
LAUNCHES, TAGS, PASSES = ("ec2:RunInstances",), ("ec2:CreateTags",), ("iam:PassRole",)
REFERENCE_MARK = "\x03"
# What stands for each pseudo parameter of an ARN's field, the deploying partition, region and
# account, in a resource read for the admission, which no ARN holds.
DEPLOYING = {"AWS::Partition": "\x04", "AWS::Region": "\x05", "AWS::AccountId": "\x06"}
READ_MARKS = (FIELD, REFERENCE_MARK, *DEPLOYING.values())
# An ARN of EC2, each field written out or a pseudo parameter, as `(kind, name)`; and the ARN of
# a resource of EC2 that is exactly in the deploying partition, region and account.
EC2_RESOURCE = re.compile(r"arn:[^:*?\x03]+:ec2:[^:*?\x03]*:[^:*?\x03]*:([a-z-]+)/(.*)", re.DOTALL)
IN_THE_DEPLOYING = "arn:{}:ec2:{}:{}:".format(*DEPLOYING.values())
# The ARN of a role of the deploying account around its name, at the path `/`.
ROLE_RESOURCE = "arn:{}:iam::{}:role/".format(DEPLOYING["AWS::Partition"], DEPLOYING["AWS::AccountId"]) + REFERENCE_MARK
# The kinds a statement of the hosts API's launch may name, by pattern, and each kind's conditions
# beyond the launch from the hosts' template, which every kind but the template itself requires.
LAUNCHED_BY_PATTERN = ("instance", "volume", "network-interface", "security-group", "image")
LAUNCH_REQUIRES = {
    "launch-template": (),
    "instance": ("template", "types", "request tags", "tag keys"),
    "volume": ("template",),
    "network-interface": ("template",),
    "subnet": ("template",),
    "security-group": ("template", "seat"),
    "image": ("template", "image of the template"),
}
HOSTS_API_LAUNCHES_MORE = (
    "the hosts API's role, which may launch, tag or pass a role outside the conditions of its launch"
)
# The hosts API's connection (agent hosts design, sections 6.2 and 8.4): the three actions it is
# admitted, each with the resources each of its statements may name, as text read for the hosts
# API in the deploying partition, region and account; the tag of a host, the one user a key is
# pushed for, the stack's SSH document, the tag of a session's owner and its one value; and the
# two actions on sessions that the design does not grant.
KEY_PUSH, SESSION_START, DATA_CHANNEL = (
    "ec2-instance-connect:SendSSHPublicKey",
    "ssm:StartSession",
    "ssmmessages:OpenDataChannel",
)
IN_THE_DEPLOYING_SSM = "arn:{}:ssm:{}:{}:".format(*DEPLOYING.values())
HOST_INSTANCES = IN_THE_DEPLOYING + "instance/*"
HOSTS_DOCUMENT = IN_THE_DEPLOYING_SSM + "document/rhi-host-ssh"
OWN_SESSIONS = IN_THE_DEPLOYING_SSM + "session/*"
HOST_USER = "ubuntu"
SESSION_OWNER_KEY = "ssm:resourceTag/aws:ssmmessages:session-id"
CALLER = "${aws:userid}"
SESSION_CUTS = ("ssm:ResumeSession", "ssm:TerminateSession")
HOSTS_API_CONNECTS_MORE = (
    "the hosts API's role, which may push a key, start a session or open a data channel outside the"
    " conditions of the trust boundary"
)
# The policies that give a role its statements, each with the property that names the role, and
# what begins a value that CloudFormation reads from the account when it deploys.
ROLE_POLICIES = {"AWS::IAM::Policy": "Roles", "AWS::IAM::ManagedPolicy": "Roles", "AWS::IAM::RolePolicy": "RoleName"}
DYNAMIC = "{{resolve:"
# A spike job: a command of its project's build specification runs a script under `spikes/`. The
# spikes' one secret, the construct ID of the pool-state table, which its logical ID begins with
# after its parents' (`src/rhi/pools/tables.py`), and the actions a spike job's role may be allowed,
# each with the kind of resource it may be allowed on. `MOCK_POOL_ITEMS` is the pool-state table
# again, for the one write: only under the condition `OF_THE_MOCK_POOL`. `CONTRACT_CHECK` is the
# document `rhi-engine-contract` and the instances, which a statement names only under the
# condition on the tag `rhi-pool` (`ON_A_POOL`).
RUNS_A_SPIKE = re.compile(r"(^|\s)spikes/[\w./-]+")
SPIKE_SECRET = "rhi/spike-keys"
POOL_STATE = "PoolState"
# The construct ID of the hosts table, which its logical ID begins with after its parents'
# (`src/rhi/hosts/table.py`).
HOSTS_TABLE = "Hosts"
MOCK_POOL_ITEMS = "mock pool's items"
CONTRACT_CHECK = "contract check"
CONTRACT_DOCUMENT = "rhi-engine-contract"
POOL_TAG = "rhi-pool"
ON_A_POOL = "StringEquals"
SPIKES_MAY = {
    "ssm:GetParametersByPath": "configuration",
    "dynamodb:GetItem": "pool-state",
    "dynamodb:Query": "pool-state",
    "dynamodb:PutItem": MOCK_POOL_ITEMS,
    "secretsmanager:GetSecretValue": "secret",
    "aps:QueryMetrics": "workspaces",
    "events:PutEvents": "bus",
    "codeconnections:GetConnection": "connection",
    "codeconnections:GetConnectionToken": "connection",
    "logs:CreateLogStream": "logs",
    "logs:PutLogEvents": "logs",
    "kms:Decrypt": "key",
    "kms:DescribeKey": "key",
    "kms:Encrypt": "key",
    "kms:GenerateDataKey": "key",
    "ssm:SendCommand": CONTRACT_CHECK,
    "ssm:ListCommandInvocations": "every resource",
}
SPIKE_STARTED = "a spike job that something other than the owner may start"
# The weekly GPU canary: its project's and its schedule's one name, what starts its build, and
# what starts a pipeline's execution, on every ARN of a pipeline.
CANARY = "rhi-gpu-canary"
STARTS_THE_CANARY = "codebuild:StartBuild"
PIPELINE_STARTS = ("codepipeline:StartPipelineExecution",)
PIPELINE_ARN = f"arn:{FIELD}:codepipeline:{FIELD}:{FIELD}:*"
CANARY_STARTS_MORE = "a canary's schedule that starts anything but the canary's job"
CANARY_UNSCHEDULED = "a canary's job without its one schedule"
CANARY_STARTS_PIPELINES = "a canary's job whose role may start a pipeline's execution"
# What the canary's job role may be allowed, each action with the kind of resource it may be
# allowed on, and the one condition under which it may read or write items of the heartbeats table
# and of the pool-state table: every partition key of the request is the coursework pool's name.
OF_THE_COURSEWORK_POOL = {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [COURSEWORK_POOL]}}
CANARY_MAY = {
    "secretsmanager:GetSecretValue": "secret",
    "aps:QueryMetrics": "workspaces",
    "ssm:GetParameter": "parameters",
    "dynamodb:Query": "heartbeats",
    "cloudformation:DescribeStackResource": "pools stack",
    "dynamodb:GetItem": "pool-state",
    "dynamodb:PutItem": "pool-state",
    "events:PutEvents": "bus",
    "codeconnections:GetConnection": "connection",
    "codeconnections:GetConnectionToken": "connection",
    "logs:CreateLogStream": "logs",
    "logs:PutLogEvents": "logs",
}
# The kinds whose statements must carry `OF_THE_COURSEWORK_POOL`.
CANARY_BY_POOL = ("heartbeats", "pool-state")
CANARY_MORE = (
    "a canary's job whose role may do more than read the canary's secret and the release parameters, query its"
    " stage's workspace and the coursework pool's heartbeat rows, find the pool-state table and read and write"
    " the coursework pool's items of it, send a measurement, read the repository and write its logs"
)
SPIKES_MORE = (
    "a spike job's role that may do more than read the configuration, the pool-state records and the spikes'"
    " secret, write the mock pool's items of the pool-state table, query its stage's workspace, send a"
    " measurement, read the repository, write its logs, and send the contract check to the instances of"
    " a pool by their tag and read its invocations"
)


def resources(templates: Templates, kind: str) -> list[tuple[str, str, dict[str, Any], Mapping[str, Any]]]:
    """Every resource of one type, as `(template path, logical ID, properties, template)`."""
    return [
        (path, logical_id, resource.get("Properties", {}), template)
        for path, template in sorted(templates.items())
        for logical_id, resource in template.get("Resources", {}).items()
        if resource.get("Type") == kind
    ]


def type_of(action: Mapping[str, Any]) -> str:
    kind = action["ActionTypeId"]
    return f"{kind['Category']}/{kind['Owner']}/{kind['Provider']}"


def stages_of(pipeline: Mapping[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The stages of a pipeline, each with its actions in the order they run."""
    return [
        (stage["Name"], sorted(stage["Actions"], key=lambda action: action.get("RunOrder", 1)))
        for stage in pipeline["Stages"]
    ]


def project_of(action: Mapping[str, Any], template: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The properties of the project a CodeBuild action runs, when the project is one of the same
    template, named by a `Ref`."""
    project = action.get("Configuration", {}).get("ProjectName")
    if type_of(action) != CODEBUILD or not isinstance(project, dict) or list(project) != ["Ref"]:
        return None
    resource = template.get("Resources", {}).get(project["Ref"], {})
    if resource.get("Type") != "AWS::CodeBuild::Project":
        return None
    return resource.get("Properties", {})


def build_spec_of(action: Mapping[str, Any], template: Mapping[str, Any]) -> Any:
    """The build specification of the project a CodeBuild action runs (`project_of`)."""
    project = project_of(action, template)
    return None if project is None else project.get("Source", {}).get("BuildSpec")


def commands_of(build_spec: Any) -> list[str] | None:
    """The commands of a build specification written as text, in every phase. None when it is not
    such a build specification."""
    try:
        phases = json.loads(build_spec)["phases"]
        commands = [
            command for phase in phases.values() for key in ("commands", "finally") for command in phase.get(key, [])
        ]
    except (TypeError, ValueError, KeyError, AttributeError):  # Not such a build specification.
        return None
    return commands if all(isinstance(command, str) for command in commands) else None


def publishes_assets(action: Mapping[str, Any], template: Mapping[str, Any]) -> bool:
    """Whether an action is a CodeBuild action whose project does nothing but publish assets:
    every command of its build specification installs `cdk-assets`, publishes with it, or
    installs the pinned emulator and builder an image is built with."""
    commands = commands_of(build_spec_of(action, template))
    if commands is None:
        return False
    publishing = [command for command in commands if PUBLISHES_ASSETS.fullmatch(command)]
    installs = [INSTALLS_THE_PUBLISHER, *INSTALLS_THE_IMAGE_BUILDER]
    configures = any(CONFIGURES_THE_BUILDKIT.fullmatch(command) for command in commands)
    return (
        bool(publishing)
        and all(
            any(install.fullmatch(command) for install in installs) for command in commands if command not in publishing
        )
        and (not configures or mirrors_docker_hub(action, template))
        and finds_the_registry_first(build_spec_of(action, template))
    )


def finds_the_registry_first(build_spec: Any) -> bool:
    """Whether every command that reads the registry's host (`REGISTRY_VARIABLE`) runs after the
    command that finds it (`FINDS_THE_REGISTRY`), so that none reads a value set before: each is
    among the install phase's commands, which CodeBuild runs in their order before any other
    phase, after the first that finds it."""
    phases = json.loads(build_spec)["phases"]
    commands = commands_of(build_spec) or []
    reading = [command for command in commands if REGISTRY_VARIABLE in command and not FINDS_THE_REGISTRY.fullmatch(command)]
    if not reading:
        return True
    install = phases.get("install", {}).get("commands", [])
    found = next((at for at, command in enumerate(install) if FINDS_THE_REGISTRY.fullmatch(command)), None)
    after = [] if found is None else [command for command in install[found + 1 :] if REGISTRY_VARIABLE in command]
    return sorted(reading) == sorted(command for command in after if not FINDS_THE_REGISTRY.fullmatch(command))


def mirrors_docker_hub(action: Mapping[str, Any], template: Mapping[str, Any]) -> bool:
    """Whether the registry the builder's configuration mirrors (`CONFIGURES_THE_BUILDKIT`) is
    Docker Hub's: the build specification's variables set `MIRRORED_REGISTRY` to `docker.io`, and
    nothing else that CodeBuild reads a variable from names it, neither another source of the build
    specification, nor the project's variables, nor the action's, which take precedence."""
    project = project_of(action, template) or {}
    try:
        environment = json.loads(build_spec_of(action, template))["env"]
        variables = environment["variables"]
    except (TypeError, ValueError, KeyError):  # No variables: the configuration names no registry.
        return False
    elsewhere = [
        {key: value for key, value in environment.items() if key != "variables"},
        project.get("Environment", {}).get("EnvironmentVariables", []),
        action.get("Configuration", {}).get("EnvironmentVariables", ""),
    ]
    return variables.get(MIRRORED_REGISTRY) == "docker.io" and MIRRORED_REGISTRY not in json.dumps(elsewhere)


def deploys_a_stack(action: Mapping[str, Any]) -> bool:
    return type_of(action) == CLOUDFORMATION and action.get("Configuration", {}).get("ActionMode") in DEPLOYS


def steps(templates: Templates) -> Reviewed:
    """What the reviewed list holds of the synthesized pipeline: its stages in order, each with
    its actions other than asset-publishing and stack-deployment actions, in the order they run.
    A second pipeline would follow the first, and so be unlisted."""
    found = []
    for _, _, pipeline, template in resources(templates, "AWS::CodePipeline::Pipeline"):
        for stage, actions in stages_of(pipeline):
            listed = [
                (action["Name"], type_of(action))
                for action in actions
                if not deploys_a_stack(action) and not (stage == ASSET_STAGE and publishes_assets(action, template))
            ]
            if listed or stage != ASSET_STAGE:
                found.append((stage, listed))
    return found


def lines(reviewed: Reviewed) -> list[str]:
    """A list as one line for each stage and each action, for a difference to name."""
    return [
        line
        for stage, actions in reviewed
        for line in [f"stage {stage}", *(f"{stage}/{name}: {kind}" for name, kind in actions)]
    ]


def differences(templates: Templates, reviewed: Reviewed) -> list[tuple[str, str]]:
    """How the synthesized pipeline differs from a reviewed list, as `(what, the line)`; empty
    when it is that list."""
    found, expected = lines(steps(templates)), lines(reviewed)
    different = [(UNLISTED, line) for line in found if line not in expected]
    different += [(MISSING, line) for line in expected if line not in found]
    if not different and found != expected:
        different.append((ANOTHER_ORDER, ", ".join(found)))
    return different


def is_a_push_to_main(trigger: Mapping[str, Any]) -> bool:
    """Whether a trigger of a pipeline filters pushes to `main` and nothing else."""
    git = trigger.get("GitConfiguration", {})
    return "PullRequest" not in git and all(
        "Tags" not in push and push.get("Branches", {}).get("Includes") == [BRANCH] for push in git.get("Push", [])
    )


def names(value: Any, logical_id: str) -> bool:
    """Whether a value of a template refers to a resource of that template."""
    if isinstance(value, dict):
        return any(names(part, logical_id) for part in value.values())
    if isinstance(value, list):
        return any(names(part, logical_id) for part in value)
    return isinstance(value, str) and (value == logical_id or "${" + logical_id in value)


def imports(value: Any, exports: list[Any]) -> bool:
    """Whether a value of a template imports one of the exports, by its name."""
    if isinstance(value, dict):
        return any(value.get("Fn::ImportValue") == name for name in exports) or any(
            imports(part, exports) for part in value.values()
        )
    return isinstance(value, list) and any(imports(part, exports) for part in value)


def mentions_a_pipeline(value: Any) -> bool:
    """Whether a value of a template holds text of a CodePipeline ARN."""
    if isinstance(value, dict):
        return any(mentions_a_pipeline(part) for part in value.values())
    if isinstance(value, list):
        return any(mentions_a_pipeline(part) for part in value)
    return isinstance(value, str) and ":codepipeline:" in value


def written(value: Any) -> str | None:
    """A value of a template as `Fn::Sub` would write it, with pseudo parameters as `${AWS::...}`.
    None when it is built from anything but text and pseudo parameters."""
    if isinstance(value, str):
        return None if "$" in value else value
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Ref" and isinstance(argument, str) and argument.startswith("AWS::"):
        return "${" + argument + "}"
    if function == "Fn::Sub" and isinstance(argument, str):
        return argument
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2 and isinstance(argument[1], list):
        parts = [written(part) for part in argument[1]]
        if isinstance(argument[0], str) and all(isinstance(part, str) for part in parts):
            return argument[0].join(part for part in parts if part is not None)
    return None


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def synth_roles(template: Mapping[str, Any]) -> set[str]:
    """The logical IDs of the roles of the projects that the CodeBuild actions of the stage `Build`
    run, in the pipelines of a template."""
    found = set()
    for _, _, pipeline, _ in resources({"": template}, "AWS::CodePipeline::Pipeline"):
        for stage, actions in stages_of(pipeline):
            for action in actions:
                project = action.get("Configuration", {}).get("ProjectName")
                if stage != SYNTH_STAGE or type_of(action) != CODEBUILD or not isinstance(project, dict):
                    continue
                role = template["Resources"].get(project.get("Ref"), {}).get("Properties", {}).get("ServiceRole")
                if isinstance(role, dict) and "Fn::GetAtt" in role:
                    found.add(role["Fn::GetAtt"][0])
    return found


def statements_of(
    template: Mapping[str, Any], role: str, *, known: re.Pattern[str] | None = None
) -> list[Mapping[str, Any]] | None:
    """Every statement a role of the template is allowed: those of the policies attached to it and
    of its own. None when it holds a managed policy the template does not, other than those whose
    ARN `known` matches, whose statements the caller knows."""
    properties = template["Resources"][role].get("Properties", {})
    held = {logical_id for _, logical_id, _, _ in resources({"": template}, "AWS::IAM::ManagedPolicy")}
    documents = [policy["PolicyDocument"] for policy in properties.get("Policies", [])]
    for arn in properties.get("ManagedPolicyArns", []):
        if known is not None and known.fullmatch(written(arn) or ""):
            continue
        if not (isinstance(arn, dict) and arn.get("Ref") in held):
            return None
    for kind in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
        for _, logical_id, policy, _ in resources({"": template}, kind):
            attached = {"Ref": role} in policy.get("Roles", []) or {"Ref": logical_id} in properties.get(
                "ManagedPolicyArns", []
            )
            if attached:
                documents.append(policy["PolicyDocument"])
    return [
        statement
        for document in documents
        for statement in as_list(document.get("Statement", []))
        if statement.get("Effect") == "Allow"
    ]


def reads_more(statement: Mapping[str, Any]) -> bool:
    """Whether an allowed statement reaches a read of a parameter or a secret, or a role, beyond
    the parameters under /rhi/config/."""
    if "NotAction" in statement or "NotResource" in statement:
        return True
    reaches = any(
        fnmatch.fnmatchcase(read.lower(), action.lower())
        for action in as_list(statement.get("Action", []))
        for read in READS
    )
    if not reaches:
        return False
    named = [written(resource) for resource in as_list(statement.get("Resource", []))]
    return not named or not all(arn is not None and CONFIGURATION.fullmatch(arn) for arn in named)


def arn_text(value: Any) -> str | None:
    """A resource of a statement as `Fn::Sub` would write it: a reference as `${Name}`, an
    attribute as `${Name.Attribute}`. None when it is built any other way."""
    if isinstance(value, str):
        return None if "$" in value else value
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Ref" and isinstance(argument, str):
        return "${" + argument + "}"
    if function == "Fn::GetAtt" and isinstance(argument, list) and all(isinstance(part, str) for part in argument):
        return "${" + ".".join(argument) + "}"
    if function == "Fn::Sub" and isinstance(argument, str):
        return argument
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2 and isinstance(argument[1], list):
        parts = [arn_text(part) for part in argument[1]]
        if isinstance(argument[0], str) and all(isinstance(part, str) for part in parts):
            return argument[0].join(part for part in parts if part is not None)
    return None


def overlaps(one: str, other: str) -> bool:
    """Whether some text matches both patterns, where `*` stands for any run of characters, `FIELD`
    for any run without a colon and `?` for any one character, as IAM reads a resource."""
    runs = {"*", FIELD}

    def absorbs(run: str, char: str) -> bool:
        return run == "*" or char != ":"

    @functools.cache
    def rest(i: int, j: int) -> bool:
        if i == len(one) or j == len(other):
            return set(one[i:] + other[j:]) <= runs
        a, b = one[i], other[j]
        if a in runs:
            return rest(i + 1, j) or ((b in runs or absorbs(a, b)) and rest(i, j + 1))
        if b in runs:
            return rest(i, j + 1) or (absorbs(b, a) and rest(i + 1, j))
        return (a == b or "?" in (a, b)) and rest(i + 1, j + 1)

    return rest(0, 0)


def reaches(statement: Mapping[str, Any], actions: tuple[str, ...], arn: str) -> bool:
    """Whether an allowed statement reaches one of `actions` on a resource of an ARN the pattern
    `arn` matches. A value of the template in a resource, a reference or a pseudo parameter,
    matches anything there, and a resource that cannot be read as text matches everything."""
    if "NotAction" in statement or "NotResource" in statement:
        return True
    if not any(
        isinstance(action, str) and fnmatch.fnmatchcase(wanted.lower(), action.lower())
        for action in as_list(statement.get("Action", []))
        for wanted in actions
    ):
        return False
    for resource in as_list(statement.get("Resource", [])):
        text = arn_text(resource)
        if text is None or overlaps(arn, re.sub(r"\$\{[^}]*\}", "*", PSEUDO_FIELD.sub(FIELD, text))):
            return True
    return False


def may(template: Mapping[str, Any], role: str, actions: tuple[str, ...], arn: str) -> bool:
    """Whether a role of the template may do one of `actions` on `arn`: a managed policy the
    template does not hold, but the one that only writes a function's logs, is taken as allowing it."""
    statements = statements_of(template, role, known=WRITES_LOGS_ONLY)
    return statements is None or any(reaches(statement, actions, arn) for statement in statements)


def copy_roles(template: Mapping[str, Any]) -> set[str]:
    """The logical IDs of the roles of the projects that the CodeBuild actions named `CopyWeights`
    run, in the pipelines of a template."""
    held = template.get("Resources", {})
    found = set()
    for _, _, pipeline, _ in resources({"": template}, "AWS::CodePipeline::Pipeline"):
        for _, actions in stages_of(pipeline):
            for action in actions:
                project = action.get("Configuration", {}).get("ProjectName")
                if action["Name"] != COPY_ACTION or type_of(action) != CODEBUILD or not isinstance(project, dict):
                    continue
                role = held.get(project.get("Ref"), {}).get("Properties", {}).get("ServiceRole")
                if isinstance(role, dict) and "Fn::GetAtt" in role:
                    found.add(role["Fn::GetAtt"][0])
    return found


def with_its_buckets_named(text: str, template: Mapping[str, Any]) -> str:
    """A resource of a statement, as `arn_text` writes it, with each reference to a bucket of the
    template replaced by that bucket's name, or by its ARN for a reference to its ARN. A bucket
    with no name of its own takes `UNNAMED`, and a name that cannot be read as text a wildcard."""
    held = template.get("Resources", {})

    def named(reference: re.Match[str]) -> str:
        bucket = held.get(reference[1], {})
        if bucket.get("Type") != "AWS::S3::Bucket":
            return reference[0]
        name = UNNAMED
        if "BucketName" in bucket.get("Properties", {}):
            name = arn_text(bucket["Properties"]["BucketName"]) or "*"
        return f"arn:{FIELD}:s3:::{name}" if reference[2] else name

    return REFERENCE.sub(named, text)


def writes_weights(template: Mapping[str, Any], role: str) -> bool:
    """Whether a role of the template may put or delete an object of the model bucket: one of its
    allowed statements matches a write of an object on a resource that may name one of a bucket
    whose name starts as the model bucket's. Read as `may` reads a role, but for a reference to a
    bucket of the template, which stands for that bucket and no other."""
    statements = statements_of(template, role, known=WRITES_LOGS_ONLY)
    if statements is None:
        return True
    for statement in statements:
        if "NotAction" in statement or "NotResource" in statement:
            return True
        if not any(
            isinstance(action, str) and fnmatch.fnmatchcase(write.lower(), action.lower())
            for action in as_list(statement.get("Action", []))
            for write in OBJECT_WRITES
        ):
            continue
        for resource in as_list(statement.get("Resource", [])):
            text = arn_text(resource)
            if text is None:
                return True
            text = PSEUDO_FIELD.sub(FIELD, with_its_buckets_named(text, template))
            if overlaps(MODEL_OBJECT_ARN, re.sub(r"\$\{[^}]*\}", "*", text)):
                return True
    return False


def reporter_roles(template: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """The functions of a template that its EventBridge rules invoke, as `(function, its role)`,
    the role None when the template does not hold it. A function two rules invoke is named once."""
    functions = {
        logical_id: properties for _, logical_id, properties, _ in resources({"": template}, "AWS::Lambda::Function")
    }
    found = []
    for _, _, rule, _ in resources({"": template}, "AWS::Events::Rule"):
        for target in as_list(rule.get("Targets", [])):
            arn = target.get("Arn") if isinstance(target, dict) else None
            function = arn["Fn::GetAtt"][0] if isinstance(arn, dict) and "Fn::GetAtt" in arn else None
            if function not in functions:
                continue
            role = functions[function].get("Role")
            held = isinstance(role, dict) and "Fn::GetAtt" in role and role["Fn::GetAtt"][0] in template["Resources"]
            if (function, role["Fn::GetAtt"][0] if held else None) not in found:
                found.append((function, role["Fn::GetAtt"][0] if held else None))
    return found


def reporter_resources(template: Mapping[str, Any], function: str) -> dict[str, list[re.Pattern[str]]]:
    """For each kind of resource of `REPORTER_READS`, what the reporter's role may name, as
    `arn_text` writes it: the secret, the template's own pipelines, the stacks they deploy, their
    artifact buckets' objects, those buckets themselves for a listing of the marks, the topic of
    the template that the function's `REPORTER_TOPIC` names, and the function's own log group."""
    pipelines = resources({"": template}, "AWS::CodePipeline::Pipeline")
    stacks = {
        action.get("Configuration", {}).get("StackName")
        for _, _, pipeline, _ in pipelines
        for _, actions in stages_of(pipeline)
        for action in actions
        if type_of(action) == CLOUDFORMATION
    }
    stores = [
        store.get("Location")
        for _, _, pipeline, _ in pipelines
        for store in [pipeline.get("ArtifactStore", {})]
        + [entry.get("ArtifactStore", {}) for entry in pipeline.get("ArtifactStores", [])]
    ]
    properties = template["Resources"][function].get("Properties", {})
    log_group = properties.get("LoggingConfig", {}).get("LogGroup")
    own_logs = log_group.get("Ref") if isinstance(log_group, dict) else None
    named_topic = properties.get("Environment", {}).get("Variables", {}).get(REPORTER_TOPIC)
    topics = {logical_id for _, logical_id, _, _ in resources({"": template}, "AWS::SNS::Topic")}
    own_topic = named_topic.get("Ref") if isinstance(named_topic, dict) else None
    return {
        "secret": [re.compile(rf"{PARTITION}:secretsmanager:{HERE}:secret:{re.escape(REPORTER_SECRET)}-\?{{6}}")],
        "pipeline": [
            re.compile(rf"{PARTITION}:codepipeline:{HERE}:\$\{{{re.escape(pipeline_id)}\}}")
            for _, pipeline_id, _, _ in pipelines
        ],
        "stacks": [
            re.compile(rf"{PARTITION}:cloudformation:{HERE}:stack/{re.escape(name)}/\*")
            for name in sorted(name for name in stacks if isinstance(name, str))
        ],
        "artifacts": [
            re.compile(rf"\$\{{{re.escape(store['Ref'])}\.Arn\}}/\S*")
            for store in stores
            if isinstance(store, dict) and isinstance(store.get("Ref"), str)
        ],
        MARKS: [
            re.compile(rf"\$\{{{re.escape(store['Ref'])}\.Arn\}}")
            for store in stores
            if isinstance(store, dict) and isinstance(store.get("Ref"), str)
        ],
        "topic": [re.compile(rf"\$\{{{re.escape(own_topic)}\}}")] if own_topic in topics else [],
        "logs": [re.compile(rf"\$\{{{re.escape(own_logs)}\.Arn\}}")] if isinstance(own_logs, str) else [],
    }


def reports_more(
    statement: Mapping[str, Any],
    allowed: Mapping[str, list[re.Pattern[str]]],
    may: Mapping[str, str] = REPORTER_READS,
) -> bool:
    """Whether an allowed statement of the reporter's role reaches an action it is not given, or
    a resource beyond those of the action's kind, or lists a bucket under any condition but
    `LISTS_THE_MARKS`. `may` is the role's actions, each with its kind: the reporter's, or another
    role's held the same way."""
    if "NotAction" in statement or "NotResource" in statement:
        return True
    reads = {action.lower(): kind for action, kind in may.items()}
    named = [arn_text(resource) for resource in as_list(statement.get("Resource", []))]
    for action in as_list(statement.get("Action", [])):
        kind = reads.get(action.lower()) if isinstance(action, str) else None
        if kind is None or not named:
            return True
        if kind == MARKS and statement.get("Condition") != LISTS_THE_MARKS:
            return True
        if not all(arn is not None and any(shape.fullmatch(arn) for shape in allowed[kind]) for arn in named):
            return True
    return False


def verifications(template: Mapping[str, Any]) -> list[tuple[list[dict[str, Any]], Mapping[str, Any], str, str | None]]:
    """The CodeBuild actions named `Verify` of the pipelines of a template, each as `(the actions
    of its stage, its pipeline, what names it, its project's role)`: named by its project when the
    template holds it, by its stage and name otherwise, and the role None when the template does
    not hold it."""
    held = template.get("Resources", {})
    found: list[tuple[list[dict[str, Any]], Mapping[str, Any], str, str | None]] = []
    for _, _, pipeline, _ in resources({"": template}, "AWS::CodePipeline::Pipeline"):
        for stage, actions in stages_of(pipeline):
            for action in actions:
                if action["Name"] != VERIFY_ACTION or type_of(action) != CODEBUILD:
                    continue
                named = action.get("Configuration", {}).get("ProjectName")
                project = named.get("Ref") if isinstance(named, dict) else None
                if not isinstance(project, str) or held.get(project, {}).get("Type") != "AWS::CodeBuild::Project":
                    found.append((actions, pipeline, f"{stage}/{action['Name']}", None))
                    continue
                role = held[project].get("Properties", {}).get("ServiceRole")
                role_id = role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
                held_role = role_id if isinstance(role_id, str) and role_id in held else None
                found.append((actions, pipeline, project, held_role))
    return found


def deployed_by(actions: list[dict[str, Any]], templates: Templates) -> list[Mapping[str, Any]]:
    """The templates of the stacks a stage's CloudFormation actions deploy, among `templates`: an
    action names its template by its path in the synth step's output."""
    paths = {
        str(action.get("Configuration", {}).get("TemplatePath", "")).partition("::")[2]
        for action in actions
        if type_of(action) == CLOUDFORMATION
    }
    return [template for path, template in sorted(templates.items()) if path in paths]


def workspace_tags(template: Mapping[str, Any]) -> set[str]:
    """The values of the tag `rhi-stage` on the workspaces of a template."""
    return {
        tag.get("Value")
        for _, _, workspace, _ in resources({"": template}, "AWS::APS::Workspace")
        for tag in as_list(workspace.get("Tags", []))
        if isinstance(tag, dict) and tag.get("Key") == STAGE_TAG and isinstance(tag.get("Value"), str)
    }


def heartbeat_tables(templates: Templates, actions: list[dict[str, Any]]) -> list[str]:
    """The heartbeats tables that the verifications of a stage are told of, each as the pattern of
    the name CloudFormation gives it: the stack's name, a hyphen, the table's logical ID, a hyphen
    and a wildcard for the generated suffix. A table is one when an action named `Verify` of the
    stage is given, in `HEARTBEATS_TABLE`, an output of a stack that the stage deploys, and that
    output is a reference to a DynamoDB table of the stack's template that has no name of its own."""
    found = []
    deployments = [action for action in actions if type_of(action) == CLOUDFORMATION]
    for action in actions:
        if action["Name"] != VERIFY_ACTION or type_of(action) != CODEBUILD:
            continue
        variables = action.get("Configuration", {}).get("EnvironmentVariables")
        for variable in json.loads(variables) if isinstance(variables, str) else []:
            output = STACK_OUTPUT.fullmatch(str(variable.get("value")))
            if variable.get("name") != HEARTBEATS_TABLE or output is None:
                continue
            # The action that executes a stack's change set carries the namespace of its outputs, and
            # the one that prepares the change set names the stack's template.
            for stack in sorted(
                {d["Configuration"]["StackName"] for d in deployments if d.get("Namespace") == output[1]}, key=str
            ):
                of_the_stack = [d for d in deployments if d["Configuration"]["StackName"] == stack]
                for template in deployed_by(of_the_stack, templates):
                    value = template.get("Outputs", {}).get(output[2], {}).get("Value")
                    table = value.get("Ref") if isinstance(value, dict) and list(value) == ["Ref"] else None
                    held = template.get("Resources", {}).get(table, {}) if isinstance(table, str) else {}
                    unnamed = "TableName" not in held.get("Properties", {})
                    if isinstance(stack, str) and held.get("Type") == "AWS::DynamoDB::Table" and unnamed:
                        found.append(f"{stack}-{table}-*")
    return found


def verification_resources(
    templates: Templates,
    actions: list[dict[str, Any]],
    pipeline: Mapping[str, Any],
    project: str,
) -> tuple[dict[str, list[re.Pattern[str]]], set[str]]:
    """For each kind of resource of `VERIFICATION_MAY`, what the role of the verification of a
    stage may name, as `arn_text` writes it: the canary's secret, every workspace of the deploying
    account and region, the release parameters the stage's stacks hold, the heartbeats table the
    stage's verification is told of (`heartbeat_tables`), the stacks of the stage that hold its
    pool-state table and that table (`stage_pool_state`), the objects under
    `verification/` of the pipeline's artifact bucket, the pipeline the stage is in, that bucket
    and its objects, and the project's own log group and report groups. With them, the values of
    the tag `rhi-stage` that name the stage's workspace: those a workspace of a stack the stage
    deploys carries, and no workspace of any other template."""
    deployed = deployed_by(actions, templates)
    parameters = sorted(
        {
            parameter["Name"]
            for template in deployed
            for _, _, parameter, _ in resources({"": template}, "AWS::SSM::Parameter")
            if isinstance(parameter.get("Name"), str) and RELEASE_PARAMETER.fullmatch(parameter["Name"])
        }
    )
    stores = [
        re.escape(store["Ref"])
        for store in [pipeline.get("ArtifactStore", {}).get("Location")]
        + [entry.get("ArtifactStore", {}).get("Location") for entry in pipeline.get("ArtifactStores", [])]
        if isinstance(store, dict) and isinstance(store.get("Ref"), str)
    ]
    own = rf"\$\{{{re.escape(project)}\}}"
    pipeline_ids = [
        logical_id for _, logical_id, held, _ in resources(templates, "AWS::CodePipeline::Pipeline") if held is pipeline
    ]
    elsewhere = [template for template in templates.values() if not any(template is one for one in deployed)]
    tags = set().union(*map(workspace_tags, deployed)) - set().union(*map(workspace_tags, elsewhere))
    tables = stage_pool_state(templates, actions)
    allowed = {
        "secret": [re.compile(rf"{PARTITION}:secretsmanager:{HERE}:secret:{re.escape(CANARY_SECRET)}-\?{{6}}")],
        "workspaces": [re.compile(rf"{PARTITION}:aps:{HERE}:workspace/\*")],
        "parameters": [re.compile(rf"{PARTITION}:ssm:{HERE}:parameter{re.escape(name)}") for name in parameters],
        "heartbeats": [
            re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(name)}")
            for name in heartbeat_tables(templates, actions)
        ],
        "pools stack": [
            re.compile(rf"{PARTITION}:cloudformation:{HERE}:stack/{re.escape(stack)}/\*")
            for stack in sorted({stack for stack, _ in tables})
        ],
        "pool-state": [
            re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(f'{stack}-{logical_id}')}-\*")
            for stack, logical_id in tables
        ],
        "verification": [re.compile(rf"\$\{{{store}\.Arn\}}/{VERIFICATION_PREFIX}/\*") for store in stores],
        "own pipeline": [
            re.compile(rf"{PARTITION}:codepipeline:{HERE}:\$\{{{re.escape(pipeline_id)}\}}")
            for pipeline_id in pipeline_ids
        ],
        "artifacts": [re.compile(rf"\$\{{{store}\.Arn\}}(/\*)?") for store in stores],
        "logs": [re.compile(rf"{PARTITION}:logs:{HERE}:log-group:/aws/codebuild/{own}(:\*)?")],
        "reports": [re.compile(rf"{PARTITION}:codebuild:{HERE}:report-group/{own}-\*")],
    }
    return allowed, tags


def verifies_more(statement: Mapping[str, Any], allowed: Mapping[str, list[re.Pattern[str]]], tags: set[str]) -> bool:
    """Whether an allowed statement of a verification's role reaches an action it is not given, a
    resource beyond those of the action's kind, where it reads or writes items of the pool-state
    table, any item but those of the pools the verification books: its condition must be the one
    `of_the_booked_pools` admits, alone, or, where it queries workspaces, any workspace but its
    stage's: its condition must be the one that admits a workspace by the stage's tag, alone."""
    if reports_more(statement, allowed, VERIFICATION_MAY):
        return True
    named = {action.lower() for action in as_list(statement.get("Action", [])) if isinstance(action, str)}
    items = {action.lower() for action, kind in VERIFICATION_MAY.items() if kind == "pool-state"}
    queries = {action.lower() for action, kind in VERIFICATION_MAY.items() if kind == "workspaces"}
    condition = statement.get("Condition")
    if named & items and not of_the_booked_pools(condition):
        return True
    if not named & queries:
        return False
    if not isinstance(condition, dict) or list(condition) != ["StringEquals"]:
        return True
    tagged = condition["StringEquals"]
    if not isinstance(tagged, dict) or list(tagged) != [f"aws:ResourceTag/{STAGE_TAG}"]:
        return True
    (value,) = tagged.values()
    return not (isinstance(value, str) and value in tags)


def of_the_booked_pools(condition: Any) -> bool:
    """Whether a statement's condition admits items by the names of `BOOKED_POOLS` and nothing
    else: the one operator of `OF_THE_BOOKED_POOLS` on its one key, with one of those names or both
    as its only values, and no other name."""
    if not isinstance(condition, dict) or list(condition) != list(OF_THE_BOOKED_POOLS):
        return False
    (keys,) = condition.values()
    if not isinstance(keys, dict) or list(keys) != ["dynamodb:LeadingKeys"]:
        return False
    pools = as_list(keys["dynamodb:LeadingKeys"])
    return bool(pools) and all(isinstance(pool, str) and pool in BOOKED_POOLS for pool in pools)


def of_the_mock_pool(condition: Any) -> bool:
    """Whether a statement's condition is `OF_THE_MOCK_POOL` and nothing else: that one operator on
    that one key, with the mock pool's name as its only value."""
    if not isinstance(condition, dict) or list(condition) != list(OF_THE_MOCK_POOL):
        return False
    (keys,) = condition.values()
    return (
        isinstance(keys, dict)
        and list(keys) == ["dynamodb:LeadingKeys"]
        and as_list(keys["dynamodb:LeadingKeys"]) == [MOCK_POOL]
    )


def of_the_coursework_pool(condition: Any) -> bool:
    """Whether a statement's condition is `OF_THE_COURSEWORK_POOL` and nothing else: that one
    operator on that one key, with the coursework pool's name as its only value."""
    if not isinstance(condition, dict) or list(condition) != list(OF_THE_COURSEWORK_POOL):
        return False
    (keys,) = condition.values()
    return (
        isinstance(keys, dict)
        and list(keys) == ["dynamodb:LeadingKeys"]
        and as_list(keys["dynamodb:LeadingKeys"]) == [COURSEWORK_POOL]
    )


def holds(template: Mapping[str, Any]) -> list[tuple[list[dict[str, Any]], Mapping[str, Any], str, str | None]]:
    """The CodeBuild actions named `Hold` of the pipelines of a template, each as `verifications`
    gives the actions named `Verify`."""
    held = template.get("Resources", {})
    found: list[tuple[list[dict[str, Any]], Mapping[str, Any], str, str | None]] = []
    for _, _, pipeline, _ in resources({"": template}, "AWS::CodePipeline::Pipeline"):
        for stage, actions in stages_of(pipeline):
            for action in actions:
                if action["Name"] != HOLD_ACTION or type_of(action) != CODEBUILD:
                    continue
                named = action.get("Configuration", {}).get("ProjectName")
                project = named.get("Ref") if isinstance(named, dict) else None
                if not isinstance(project, str) or held.get(project, {}).get("Type") != "AWS::CodeBuild::Project":
                    found.append((actions, pipeline, f"{stage}/{action['Name']}", None))
                    continue
                role = held[project].get("Properties", {}).get("ServiceRole")
                role_id = role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
                held_role = role_id if isinstance(role_id, str) and role_id in held else None
                found.append((actions, pipeline, project, held_role))
    return found


def stage_pool_state(templates: Templates, actions: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The pool-state tables of the stacks a stage's CloudFormation actions deploy, each as `(the
    stack's name, the table's logical ID)`: a table with no name of its own whose logical ID begins
    with the pool tables' construct ID, after its parents'."""
    found = []
    deployments = [action for action in actions if type_of(action) == CLOUDFORMATION]
    for stack in sorted({str(action["Configuration"].get("StackName")) for action in deployments}):
        of_the_stack = [action for action in deployments if action["Configuration"].get("StackName") == stack]
        for template in deployed_by(of_the_stack, templates):
            for _, logical_id, table, _ in resources({"": template}, "AWS::DynamoDB::Table"):
                if "TableName" not in table and re.fullmatch(rf"\w*{POOL_STATE}[0-9A-F]{{8}}", logical_id):
                    found.append((stack, logical_id))
    return sorted(set(found))


def stage_hosts_table(templates: Templates, actions: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The hosts tables of the stacks a stage's CloudFormation actions deploy, each as `(the stack's
    name, the table's logical ID)`: a table with no name of its own whose logical ID begins with the
    hosts table's construct ID, after its parents'."""
    found = []
    deployments = [action for action in actions if type_of(action) == CLOUDFORMATION]
    for stack in sorted({str(action["Configuration"].get("StackName")) for action in deployments}):
        of_the_stack = [action for action in deployments if action["Configuration"].get("StackName") == stack]
        for template in deployed_by(of_the_stack, templates):
            for _, logical_id, table, _ in resources({"": template}, "AWS::DynamoDB::Table"):
                if "TableName" not in table and re.fullmatch(rf"\w*{HOSTS_TABLE}[0-9A-F]{{8}}", logical_id):
                    found.append((stack, logical_id))
    return sorted(set(found))


def hold_resources(
    templates: Templates, actions: list[dict[str, Any]], pipeline: Mapping[str, Any], project: str
) -> dict[str, list[re.Pattern[str]]]:
    """For each kind of resource of `HOLD_MAY`, what the role of the hold of a stage may name, as
    `arn_text` writes it: the stacks of the stage that hold its pool-state table or its hosts table,
    each of those tables, the pipeline's artifact bucket and its objects, and the project's own log
    group and report groups."""
    tables, hosts = stage_pool_state(templates, actions), stage_hosts_table(templates, actions)
    stores = [
        re.escape(store["Ref"])
        for store in [pipeline.get("ArtifactStore", {}).get("Location")]
        + [entry.get("ArtifactStore", {}).get("Location") for entry in pipeline.get("ArtifactStores", [])]
        if isinstance(store, dict) and isinstance(store.get("Ref"), str)
    ]
    own = rf"\$\{{{re.escape(project)}\}}"
    return {
        "stage stacks": [
            re.compile(rf"{PARTITION}:cloudformation:{HERE}:stack/{re.escape(stack)}/\*")
            for stack in sorted({stack for stack, _ in [*tables, *hosts]})
        ],
        "pool-state": [
            re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(f'{stack}-{logical_id}')}-\*")
            for stack, logical_id in tables
        ],
        "hosts table": [
            re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(f'{stack}-{logical_id}')}-\*")
            for stack, logical_id in hosts
        ],
        "artifacts": [re.compile(rf"\$\{{{store}\.Arn\}}(/\*)?") for store in stores],
        "logs": [re.compile(rf"{PARTITION}:logs:{HERE}:log-group:/aws/codebuild/{own}(:\*)?")],
        "reports": [re.compile(rf"{PARTITION}:codebuild:{HERE}:report-group/{own}-\*")],
    }


def promotions(template: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """The CodeBuild projects named `PROMOTION_PROJECT` of a template that holds a pipeline, each as
    `(its logical ID, its role)`, the role None when the template does not hold it."""
    if not resources({"": template}, "AWS::CodePipeline::Pipeline"):
        return []
    held = template.get("Resources", {})
    found: list[tuple[str, str | None]] = []
    for _, logical_id, project, _ in resources({"": template}, "AWS::CodeBuild::Project"):
        if project.get("Name") != PROMOTION_PROJECT:
            continue
        role = project.get("ServiceRole")
        role_id = role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
        found.append((logical_id, role_id if isinstance(role_id, str) and role_id in held else None))
    return found


def names_the_job(value: Any) -> bool:
    """Whether a value of a template holds text of the promotion project's ARN, or its name alone."""
    if isinstance(value, dict):
        return any(names_the_job(part) for part in value.values())
    if isinstance(value, list):
        return any(names_the_job(part) for part in value)
    return isinstance(value, str) and (value == PROMOTION_PROJECT or f"project/{PROMOTION_PROJECT}" in value)


def exported(templates: Templates) -> dict[str, tuple[Any, str]]:
    """The value each template exports under a name, with the path of the template that exports it."""
    return {
        output["Export"]["Name"]: (output.get("Value"), path)
        for path, template in templates.items()
        for output in template.get("Outputs", {}).values()
        if isinstance(output, dict) and isinstance(output.get("Export", {}).get("Name"), str)
    }


def referred_to(value: Any, path: str, templates: Templates) -> tuple[str, str] | None:
    """The resource of the app that a value of the template at `path` names by `Ref`, there or
    through an import, as `(template path, logical ID)`."""
    if isinstance(value, dict) and len(value) == 1:
        ((function, argument),) = value.items()
        if function == "Ref" and isinstance(argument, str) and argument in templates[path].get("Resources", {}):
            return path, argument
        if function == "Fn::ImportValue" and isinstance(argument, str) and argument in (exports := exported(templates)):
            return referred_to(*exports[argument], templates)
    return None


def may_name_the_role(name: Any, where: str, templates: Templates, role: tuple[str, str]) -> bool:
    """Whether what a policy of the template at `where` gives as a role's name may name the role:
    by a reference to it, there or through an import, or by the name the role is given. A name
    that is not written out, which deployment chooses, may be any role's, and so may a name
    written out against a role whose own is not."""
    found = referred_to(name, where, templates)
    if found is not None:
        return found == role
    if not isinstance(name, str) or DYNAMIC in name:
        return True
    properties = templates[role[0]]["Resources"][role[1]].get("Properties", {})
    if "RoleName" not in properties:
        # CloudFormation makes the name up when the role is created: no text written before names it.
        return False
    given = properties["RoleName"]
    return not isinstance(given, str) or DYNAMIC in given or given.lower() == name.lower()


def held_by(
    templates: Templates, path: str, role: str, *, known: re.Pattern[str] | None = WRITES_LOGS_ONLY
) -> list[tuple[Mapping[str, Any], str]] | None:
    """Every statement a role holds that does not deny, across the app, each with the path of the
    template that writes it, where its references are read: those of the role's own policies, of
    the managed policies of the app that the role names, and of every policy of any template, of
    one of `ROLE_POLICIES`, that may name the role. None when one cannot be read: a managed policy
    that no template of the app holds, other than those whose ARN `known` matches, whose
    statements the caller knows, or a document or a statement that is not written out."""
    properties = templates[path]["Resources"][role].get("Properties", {})
    inline, managed = properties.get("Policies", []), properties.get("ManagedPolicyArns", [])
    if not isinstance(inline, list) or not isinstance(managed, list):
        return None
    documents = [(policy.get("PolicyDocument") if isinstance(policy, dict) else None, path) for policy in inline]
    for arn in managed:
        if known is not None and known.fullmatch(written(arn) or ""):
            continue
        found = referred_to(arn, path, templates)
        policy = templates[found[0]]["Resources"][found[1]] if found is not None else {}
        if found is None or policy.get("Type") != "AWS::IAM::ManagedPolicy":
            return None
        documents.append((policy.get("Properties", {}).get("PolicyDocument"), found[0]))
    for kind, key in ROLE_POLICIES.items():
        for where, _, policy, _ in resources(templates, kind):
            named = as_list(policy[key]) if key in policy else []
            if any(may_name_the_role(name, where, templates, (path, role)) for name in named):
                documents.append((policy.get("PolicyDocument"), where))
    statements = []
    for document, where in documents:
        if not isinstance(document, dict) or not isinstance(document.get("Statement"), (dict, list)):
            return None
        for statement in as_list(document["Statement"]):
            if not isinstance(statement, dict):
                return None
            if statement.get("Effect") != "Deny":
                statements.append((statement, where))
    return statements


def may_name(statement: Mapping[str, Any], actions: tuple[str, ...]) -> bool:
    """Whether a statement names an action that may be one of `actions`, read as IAM reads it.
    `NotAction` may name one, and so may an action that is not written out, which deployment
    chooses: a parameter of the template, a condition, a dynamic reference."""
    if "Action" not in statement:
        return True
    return any(
        not isinstance(action, str) or DYNAMIC in action or fnmatch.fnmatchcase(wanted.lower(), action.lower())
        for action in as_list(statement["Action"])
        for wanted in actions
    )


def may_reach(statement: Mapping[str, Any], actions: tuple[str, ...], arn: str) -> bool:
    """Whether a statement that does not deny may reach one of `actions` on a resource of an ARN
    the pattern `arn` matches: it names an action that may be one of them, as `may_name` reads
    it, and a resource that may be such a one, read as `reaches` reads one. `NotResource` may
    name one, and so may a resource that deployment chooses."""
    if not may_name(statement, actions):
        return False
    if "Resource" not in statement:
        return True
    for resource in as_list(statement["Resource"]):
        text = arn_text(resource)
        if text is None or DYNAMIC in text:
            return True
        if overlaps(arn, re.sub(r"\$\{[^}]*\}", "*", PSEUDO_FIELD.sub(FIELD, text))):
            return True
    return False


def names_a_start(statement: Mapping[str, Any]) -> bool:
    """Whether a statement names an action that may start an instance."""
    return may_name(statement, INSTANCE_STARTS)


def may_start_an_instance(statement: Mapping[str, Any]) -> bool:
    """Whether a statement that does not deny may start an instance."""
    return may_reach(statement, INSTANCE_STARTS, INSTANCE_ARN)


def writes_an_image_parameter(templates: Templates, path: str, role: str) -> bool:
    """Whether a role may write a pool's image parameter: by a statement it holds anywhere in the
    app, an action or a resource that is not written out being one that may, or by a policy the
    test cannot read."""
    held = held_by(templates, path, role)
    return held is None or any(may_reach(statement, PARAMETER_WRITES, IMAGE_PARAMETER_ARN) for statement, _ in held)


def starts_an_instance(templates: Templates, path: str, role: str) -> bool:
    """Whether a role may start an instance: by a statement it holds anywhere in the app, or by a
    policy the test cannot read."""
    held = held_by(templates, path, role)
    return (
        held is None
        or may(templates[path], role, INSTANCE_STARTS, INSTANCE_ARN)
        or any(may_start_an_instance(statement) for statement, _ in held)
    )


def named_in_a_start(
    value: Any, path: str, templates: Templates, groups: list[tuple[str, str]], depth: int = 0
) -> str | None:
    """A resource of a statement of the template at `path`, as a pattern `overlaps` reads, for the
    admission of an image's execution role. A pseudo parameter of an ARN's field is `FIELD`. A
    reference to a security group of the app, or to its ID, in the template, through an import or
    through a read of another stack's output as `resource_of_the_app` reads one, is `GROUP`, and
    the group is added to `groups` as `(template path, logical ID)`. Any other value of a template,
    which deployment chooses, is `*`. None when the resource cannot be read: a function other than
    these, an import of what no template of the app exports, a read of an output that no one stack
    of the app gives in the deploying region, or text that IAM or CloudFormation fills in, a policy
    variable or a dynamic reference, or outputs that read one another more deeply than
    `resource_of_the_app` follows them."""
    if isinstance(value, str):
        return None if "$" in value or GROUP in value else value
    if depth > 8 or not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()

    def referred(name: str, attribute: str | None) -> str:
        if name.startswith("AWS::"):
            return FIELD if PSEUDO_FIELD.fullmatch("${" + name + "}") else "*"
        resource = templates[path].get("Resources", {}).get(name, {})
        if resource.get("Type") == "AWS::EC2::SecurityGroup" and attribute in (None, "GroupId"):
            groups.append((path, name))
            return GROUP
        return "*"

    if function == "Ref" and isinstance(argument, str):
        return referred(argument, None)
    if function == "Fn::GetAtt" and isinstance(argument, list) and len(argument) == 2:
        return referred(*argument) if all(isinstance(part, str) for part in argument) else None
    if function == "Fn::ImportValue" and isinstance(argument, str) and argument in (exports := exported(templates)):
        value, exporter = exports[argument]
        return named_in_a_start(value, exporter, templates, groups, depth)
    if (
        function == "Fn::GetStackOutput"
        and isinstance(argument, dict)
        and isinstance(argument.get("StackName"), str)
        and isinstance(argument.get("OutputName"), str)
        and "RoleArn" not in argument
        and argument.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}
    ):
        # An output of one stack of the app, read as `resource_of_the_app` reads it.
        outputs = [
            (where, template["Outputs"][argument["OutputName"]])
            for where, template in templates.items()
            if stack_name(where) == argument["StackName"] and argument["OutputName"] in template.get("Outputs", {})
        ]
        if len(outputs) == 1 and isinstance(outputs[0][1], dict):
            return named_in_a_start(outputs[0][1].get("Value"), outputs[0][0], templates, groups, depth + 1)
        return None
    if function == "Fn::Sub":
        # The text alone, or the text and the values it gives its own names.
        written_as = [argument, {}] if isinstance(argument, str) else argument
        if not (isinstance(written_as, list) and len(written_as) == 2):
            return None
        text, own = written_as
        if not isinstance(text, str) or not isinstance(own, dict):
            return None
        pieces = re.split(r"\$\{([^}]*)\}", text)
        # Text and names in turn: `${!Name}` is the text `${Name}`, which no ARN holds.
        if any("$" in piece or GROUP in piece for piece in pieces[::2]):
            return None
        read = pieces[0]
        for name, piece in zip(pieces[1::2], pieces[2::2], strict=True):
            if name.startswith("!"):
                return None
            if name in own:
                named = named_in_a_start(own[name], path, templates, groups, depth)
            else:
                named = referred(name.partition(".")[0], name.partition(".")[2] or None)
            if named is None:
                return None
            read += named + piece
        return read
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2 and isinstance(argument[1], list):
        parts = [named_in_a_start(part, path, templates, groups, depth) for part in argument[1]]
        if isinstance(argument[0], str) and "$" not in argument[0] and all(isinstance(part, str) for part in parts):
            return argument[0].join(part for part in parts if part is not None)
    return None


def is_a_seat(templates: Templates, group: tuple[str, str]) -> bool:
    """Whether a security group of the app carries the tag of a seat, or may: tags that are not
    written out, or a key that deployment chooses."""
    tags = templates[group[0]]["Resources"][group[1]].get("Properties", {}).get("Tags", [])
    return not isinstance(tags, list) or any(
        not isinstance(tag, dict)
        or not isinstance(tag.get("Key"), str)
        or DYNAMIC in tag["Key"]
        # EC2 reads the key of a tag case and all: another spelling is another tag.
        or tag["Key"] == SEAT_TAG
        for tag in tags
    )


def image_builder_alone(role: Mapping[str, Any]) -> bool:
    """Whether the service imagebuilder.amazonaws.com may assume a role, by its properties, and no
    other principal may: every statement of its trust allows that one service and names nothing
    else."""
    trust = role.get("AssumeRolePolicyDocument", {})
    statements = as_list(trust.get("Statement", [])) if isinstance(trust, dict) else []
    return bool(statements) and all(
        isinstance(statement, dict)
        and statement.get("Effect") == "Allow"
        and isinstance(statement.get("Principal"), dict)
        and list(statement["Principal"]) == ["Service"]
        and as_list(statement["Principal"]["Service"]) == [IMAGE_BUILDER_SERVICE]
        for statement in statements
    )


def starts_only_for_a_build(templates: Templates, path: str, role: str) -> bool:
    """Whether a role is an image's execution role whose every start of an instance is for a build:
    Image Builder alone may assume it, and each statement it holds across the app that may start
    an instance names no launch template, and names a security group only by a reference to a
    group of the app that is no seat, read in the template that writes the statement. Every
    managed policy that no template of the app holds counts as naming every one: none is known."""
    if not image_builder_alone(templates[path]["Resources"][role].get("Properties", {})):
        return False
    held = held_by(templates, path, role, known=None)
    if held is None:
        return False
    for statement, where in held:
        if "NotAction" in statement or "NotResource" in statement or "Resource" not in statement:
            return False
        if not names_a_start(statement):
            continue
        for resource in as_list(statement["Resource"]):
            groups: list[tuple[str, str]] = []
            text = named_in_a_start(resource, where, templates, groups)
            if text is None or DYNAMIC in text or overlaps(LAUNCH_TEMPLATE_ARN, text):
                return False
            if not groups and not overlaps(SECURITY_GROUP_ARN, text):
                continue
            if ONE_GROUP.fullmatch(text) is None or any(is_a_seat(templates, group) for group in groups):
                return False
    return True


def role_of_the_function(value: Any) -> str | None:
    """The logical ID of the role whose ARN a Lambda function's `Role` is, read as the single-writer
    test reads it: by `Fn::GetAtt`, or by an `Fn::Sub` of that alone, through a value the `Fn::Sub`
    gives its own name included."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Fn::GetAtt":
        parts = argument.split(".", 1) if isinstance(argument, str) else argument
        if isinstance(parts, list) and len(parts) == 2 and parts[1] == "Arn" and isinstance(parts[0], str):
            return parts[0]
    if function == "Fn::Sub":
        text, own = (argument + [{}])[:2] if isinstance(argument, list) else (argument, {})
        whole = re.fullmatch(r"\$\{([^}!]+)\}", text) if isinstance(text, str) else None
        if whole and isinstance(own, dict) and whole[1] in own:
            return role_of_the_function(own[whole[1]])
        if whole and whole[1].endswith(".Arn"):
            return whole[1].removesuffix(".Arn")
    return None


def hosts_api_roles(templates: Templates, created_by: Mapping[tuple[str, str], str]) -> set[tuple[str, str]]:
    """The hosts API's role, as `(template path, logical ID)`, known as the single-writer test knows
    it: the role of the Lambda function that the module `HOSTS_API` created, which that module
    created too. Empty while the module has no function, or has more than one, which would share
    its rights."""
    functions = [
        (path, logical_id, properties)
        for path, logical_id, properties, _ in resources(templates, "AWS::Lambda::Function")
        if created_by.get((path, logical_id)) == HOSTS_API
    ]
    if len(functions) != 1:
        return set()
    ((path, _, properties),) = functions
    role = role_of_the_function(properties.get("Role"))
    held = templates[path].get("Resources", {})
    if role is None or held.get(role, {}).get("Type") != "AWS::IAM::Role" or created_by.get((path, role)) != HOSTS_API:
        return set()
    return {(path, role)}


def stack_name(path: str) -> str | None:
    """The name of the stack the assembly writes to a template's path: a stage's stack's template
    is named after the stage, the stack's own name and eight hexadecimal digits."""
    stem = path.rsplit("/", 1)[-1].removesuffix(".template.json")
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    if not folder:
        return stem
    stage = folder.rsplit("/", 1)[-1].removeprefix("assembly-")
    found = re.fullmatch(re.escape(stage) + r"([A-Za-z0-9]+)[0-9A-F]{8}", stem)
    return f"{stage}-{found[1]}" if folder == f"assembly-{stage}" and found else None


def export_name(value: Any, path: str) -> str | None:
    """The name of an export, or of an import, written in the template at `path`, as text: written
    out, or around the name of that template's stack (`AWS::StackName`) by `Ref`, `Fn::Sub` or
    `Fn::Join`. None for anything else, which deployment chooses."""
    if isinstance(value, str):
        return None if DYNAMIC in value else value
    stack = stack_name(path)
    if stack is None or not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Ref" and argument == "AWS::StackName":
        return stack
    if function == "Fn::Sub" and isinstance(argument, str) and DYNAMIC not in argument:
        pieces = re.split(r"\$\{([^}]*)\}", argument)
        if all(name == "AWS::StackName" for name in pieces[1::2]) and not any("$" in p for p in pieces[::2]):
            return stack.join(pieces[::2])
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2:
        separator, parts = argument[0], argument[1]
        if isinstance(separator, str) and isinstance(parts, list):
            read = [export_name(part, path) for part in parts]
            return separator.join(part for part in read if part is not None) if None not in read else None
    return None


def exports_of_the_app(templates: Templates) -> dict[str, tuple[Any, str]]:
    """The value each template exports under a name, as `export_name` reads it, with the path of
    the template that exports it. A name that two exports give, or that cannot be read, is none."""
    found: dict[str, list[tuple[Any, str]]] = {}
    for path, template in templates.items():
        for output in template.get("Outputs", {}).values():
            export = output.get("Export") if isinstance(output, dict) else None
            name = export_name(export.get("Name"), path) if isinstance(export, dict) else None
            if name is not None:
                found.setdefault(name, []).append((output.get("Value"), path))
    return {name: given[0] for name, given in found.items() if len(given) == 1}


def resource_of_the_app(
    value: Any, path: str, templates: Templates, depth: int = 0
) -> tuple[str, str, str | None] | None:
    """The resource of the app that a value of the template at `path` names, as `(template path,
    logical ID, attribute)`, the attribute None for a `Ref`: by a reference in that template, by an
    import of what another exports, or by a read of another stack's output, in the deploying account
    and region. None for anything else."""
    if depth > 8 or not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    held = templates[path].get("Resources", {})
    if function == "Ref" and isinstance(argument, str) and argument in held:
        return path, argument, None
    if function == "Fn::GetAtt":
        parts = argument.split(".", 1) if isinstance(argument, str) else argument
        if isinstance(parts, list) and len(parts) == 2 and all(isinstance(part, str) for part in parts):
            return (path, parts[0], parts[1]) if parts[0] in held else None
    if function == "Fn::ImportValue":
        name, exports = export_name(argument, path), exports_of_the_app(templates)
        if name in exports:
            exported_value, exporter = exports[name]
            return resource_of_the_app(exported_value, exporter, templates, depth + 1)
    if (
        function == "Fn::GetStackOutput"
        and isinstance(argument, dict)
        and isinstance(argument.get("StackName"), str)
        and isinstance(argument.get("OutputName"), str)
        and "RoleArn" not in argument
        and argument.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}
    ):
        outputs = [
            (where, template["Outputs"][argument["OutputName"]])
            for where, template in templates.items()
            if stack_name(where) == argument["StackName"] and argument["OutputName"] in template.get("Outputs", {})
        ]
        if len(outputs) == 1 and isinstance(outputs[0][1], dict):
            return resource_of_the_app(outputs[0][1].get("Value"), outputs[0][0], templates, depth + 1)
    return None


def read_for_the_hosts_api(
    value: Any, path: str, templates: Templates, found: list[tuple[str, str, str | None]]
) -> str | None:
    """A value of a statement or of a condition of the template at `path`, as text, for the admission
    of the hosts API's role. The deploying partition, region and account are their marks of
    `DEPLOYING`; a resource of the app, as `resource_of_the_app` reads one, is `REFERENCE_MARK`, and
    is added to `found`. None when the value cannot be read: another function or pseudo parameter, a
    parameter of the template, an import of what no template exports, a policy variable or a dynamic
    reference."""
    if isinstance(value, str):
        unreadable = "$" in value or DYNAMIC in value or any(mark in value for mark in READ_MARKS)
        return None if unreadable else value
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()

    def referred(reference: dict[str, Any]) -> str | None:
        name = reference.get("Ref")
        if isinstance(name, str) and name.startswith("AWS::"):
            return DEPLOYING.get(name)
        resource = resource_of_the_app(reference, path, templates)
        if resource is None:
            return None
        found.append(resource)
        return REFERENCE_MARK

    if function in ("Ref", "Fn::GetAtt", "Fn::ImportValue", "Fn::GetStackOutput"):
        return referred(value)
    if function == "Fn::Sub":
        # The text alone, or the text and the values it gives its own names.
        written_as = [argument, {}] if isinstance(argument, str) else argument
        if not (isinstance(written_as, list) and len(written_as) == 2):
            return None
        text, own = written_as
        if not isinstance(text, str) or not isinstance(own, dict):
            return None
        pieces = re.split(r"\$\{([^}]*)\}", text)
        if any("$" in piece or DYNAMIC in piece or any(mark in piece for mark in READ_MARKS) for piece in pieces[::2]):
            return None
        read = pieces[0]
        for name, piece in zip(pieces[1::2], pieces[2::2], strict=True):
            if name in own:
                named = read_for_the_hosts_api(own[name], path, templates, found)
            elif "." in name:
                named = referred({"Fn::GetAtt": name.split(".", 1)})
            else:
                named = None if name.startswith("!") else referred({"Ref": name})
            if named is None:
                return None
            read += named + piece
        return read
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2 and isinstance(argument[1], list):
        separator, parts = argument[0], [read_for_the_hosts_api(part, path, templates, found) for part in argument[1]]
        if isinstance(separator, str) and "$" not in separator and all(isinstance(part, str) for part in parts):
            return separator.join(part for part in parts if part is not None)
    return None


def carries(properties: Any, tag: Mapping[str, str]) -> bool:
    tags = properties.get("Tags", []) if isinstance(properties, dict) else None
    return isinstance(tags, list) and dict(tag) in tags


def launched_kind(value: Any, path: str, templates: Templates) -> tuple[str, tuple[str, str] | None] | None:
    """The kind of what a resource of a statement of the hosts API's launch names, one of
    `LAUNCH_REQUIRES`, with the resource of the app it names, `(template path, logical ID)`: the
    hosts' template, by a reference to it, and no other; a private subnet of the app, by a reference
    to it, an import or a read of an output, each in the deploying partition, region and account;
    and, with None, the pattern of instances, volumes, network interfaces, security groups and
    images. None for anything else."""
    found: list[tuple[str, str, str | None]] = []
    text = read_for_the_hosts_api(value, path, templates, found)
    named = EC2_RESOURCE.fullmatch(text) if text is not None else None
    if text is None or named is None:
        return None
    kind, name = named.groups()
    if name == "*":
        return (kind, None) if kind in LAUNCHED_BY_PATTERN and not found else None
    if not text.startswith(IN_THE_DEPLOYING) or name != REFERENCE_MARK or len(found) != 1:
        return None
    ((where, logical_id, attribute),) = found
    resource = templates[where]["Resources"][logical_id]
    properties = resource.get("Properties", {})
    if kind == "launch-template" and resource.get("Type") == "AWS::EC2::LaunchTemplate":
        hosts = isinstance(properties, dict) and properties.get("LaunchTemplateName") == HOSTS_TEMPLATE
        return (kind, (where, logical_id)) if hosts and attribute in (None, "LaunchTemplateId") else None
    if kind == "subnet" and resource.get("Type") == "AWS::EC2::Subnet":
        private = carries(properties, PRIVATE_SUBNET) and attribute in (None, "SubnetId")
        return (kind, (where, logical_id)) if private else None
    return None


def the_hosts_instance_role(value: Any, path: str, templates: Templates) -> tuple[str, str] | None:
    """The hosts' instance role, `(template path, logical ID)`, when a resource names it and nothing
    else: a role of the app that carries the tag `HOSTS_INSTANCE_ROLE`, by a reference to its ARN, or
    by its ARN around its name, in the deploying partition and account, at the role's path. None for
    anything else, another account's role of that name included."""
    found: list[tuple[str, str, str | None]] = []
    text = read_for_the_hosts_api(value, path, templates, found)
    if text is None or len(found) != 1:
        return None
    ((where, logical_id, attribute),) = found
    role = templates[where]["Resources"][logical_id]
    properties = role.get("Properties", {})
    at_the_root = isinstance(properties, dict) and properties.get("Path", "/") == "/"
    by_arn = text == REFERENCE_MARK and attribute == "Arn"
    by_name = text == ROLE_RESOURCE and attribute is None and at_the_root
    tagged = carries(properties, HOSTS_INSTANCE_ROLE)
    return (where, logical_id) if (by_arn or by_name) and role.get("Type") == "AWS::IAM::Role" and tagged else None


def required_conditions(statement: Mapping[str, Any]) -> dict[tuple[str, str], list[list[Any]]] | None:
    """The conditions a statement requires, by `(operator, key)` in lower case, each with the values
    of each block that gives it: those whose operator does not end in `IfExists`, which a request
    without the key passes. None when they are not written out."""
    condition = statement.get("Condition", {})
    if not isinstance(condition, dict):
        return None
    required: dict[tuple[str, str], list[list[Any]]] = {}
    for operator, block in condition.items():
        if not isinstance(block, dict):
            return None
        if operator.lower().endswith("ifexists"):
            continue
        for key, value in block.items():
            required.setdefault((operator.lower(), key.lower()), []).append(as_list(value))
    return required


def requires(
    conditions: Mapping[tuple[str, str], list[list[Any]]],
    operators: tuple[str, ...],
    key: str,
    holds: Callable[[Any], bool],
) -> bool:
    """Whether a block of one of `operators` on `key` gives values each of which `holds`."""
    return any(
        values and all(holds(value) for value in values)
        for operator in operators
        for values in conditions.get((operator, key.lower()), [])
    )


def is_false(value: Any) -> bool:
    return value is False or (isinstance(value, str) and value.lower() == "false")


def is_true(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.lower() == "true")


@functools.cache
def host_instance_types() -> frozenset[str]:
    """The instance types of the four sizes of hosts, in the configuration's hosts settings, for the
    example configuration the app is synthesized from."""
    from rhi import config

    return frozenset(config.load({"RHI_CONFIG": "example"}).hosts.instance_types())


def are_the_hosts_types(values: list[Any]) -> bool:
    """Whether values are the four instance types of the hosts, each written out once."""
    literal = all(isinstance(value, str) for value in values)
    return literal and len(values) == len(host_instance_types()) and set(values) == host_instance_types()


def launch_conditions_hold(
    conditions: Mapping[tuple[str, str], list[list[Any]]],
    wanted: set[str],
    path: str,
    templates: Templates,
    seen: set[tuple[str, str, str]],
) -> bool:
    """Whether the conditions of a statement of the hosts API's launch hold each of `wanted`. The
    template a condition names is added to `seen` as `("launch-template", template path, logical ID)`."""

    def from_the_template(value: Any) -> bool:
        named = launched_kind(value, path, templates)
        if named is None or named[0] != "launch-template" or named[1] is None:
            return False
        seen.add((named[0], *named[1]))
        return True

    def within_the_two(value: Any) -> bool:
        return value in HOST_TAG_KEYS

    checks: dict[str, Callable[[], bool]] = {
        "template": lambda: requires(
            conditions, ("stringequals", "arnequals", "arnlike"), "ec2:LaunchTemplate", from_the_template
        ),
        "types": lambda: any(
            are_the_hosts_types(values) for values in conditions.get(("stringequals", "ec2:instancetype"), [])
        ),
        "request tags": lambda: all(
            requires(conditions, ("null",), f"aws:RequestTag/{key}", is_false) for key in HOST_TAG_KEYS
        ),
        "tag keys": lambda: requires(conditions, ("forallvalues:stringequals",), "aws:TagKeys", within_the_two),
        "seat": lambda: requires(conditions, ("null",), f"aws:ResourceTag/{SEAT_TAG}", is_false),
        "image of the template": lambda: requires(conditions, ("bool",), "ec2:IsLaunchTemplateResource", is_true),
    }
    return all(checks[name]() for name in wanted)


def holds_the_launch_conditions(
    statement: Mapping[str, Any], path: str, templates: Templates, seen: set[tuple[str, str, str]]
) -> bool:
    """Whether a statement of the hosts API's role, written in the template at `path`, holds the
    conditions of its launch for each of `ec2:RunInstances`, `ec2:CreateTags` and `iam:PassRole`
    that it may name, as `may_name` reads an action. The launch templates and the roles it names are
    added to `seen`, each as `(kind, template path, logical ID)`."""
    named = [actions for actions in (LAUNCHES, TAGS, PASSES) if may_name(statement, actions)]
    if not named:
        return True
    if "NotAction" in statement or "NotResource" in statement or "Resource" not in statement:
        return False
    conditions = required_conditions(statement)
    if conditions is None:
        return False
    resources_named = as_list(statement["Resource"])
    for actions in named:
        if actions == LAUNCHES:
            kinds = [launched_kind(resource, path, templates) for resource in resources_named]
            if None in kinds:
                return False
            seen.update((kind, *of) for kind, of in filter(None, kinds) if kind == "launch-template" and of)
            wanted = {condition for kind, _ in filter(None, kinds) for condition in LAUNCH_REQUIRES[kind]}
            if not launch_conditions_hold(conditions, wanted, path, templates, seen):
                return False
        elif actions == TAGS:
            in_a_launch = requires(
                conditions, ("stringequals",), "ec2:CreateAction", lambda value: value == "RunInstances"
            )
            instances = all(
                (launched_kind(resource, path, templates) or ("",))[0] == "instance" for resource in resources_named
            )
            if not (
                instances and in_a_launch and launch_conditions_hold(conditions, {"tag keys"}, path, templates, seen)
            ):
                return False
        else:
            to_ec2 = requires(conditions, ("stringequals",), "iam:PassedToService", lambda value: value == EC2_SERVICE)
            passed = [the_hosts_instance_role(resource, path, templates) for resource in resources_named]
            if not to_ec2 or None in passed:
                return False
            seen.update(("role", *role) for role in filter(None, passed))
    return True


def hosts_api_breaches(templates: Templates, path: str, role: str) -> list[str]:
    """Why the rules refuse the hosts API's role: a statement it holds across the app that may start
    a stopped instance, which only a launch is admitted for; one that does not hold the conditions
    of its launch; and more than one launch template or role named across its statements. Every
    managed policy that no template of the app holds is refused, AWS's own included: the test
    cannot read it."""
    held = held_by(templates, path, role, known=None)
    if held is None:
        return [HOSTS_API_LAUNCHES_MORE]
    found = []
    if any(may_reach(statement, ("ec2:StartInstances",), INSTANCE_ARN) for statement, _ in held):
        found.append(STARTS_INSTANCES)
    seen: set[tuple[str, str, str]] = set()
    holds = all(holds_the_launch_conditions(statement, where, templates, seen) for statement, where in held)
    one_each = all(len({each for each in seen if each[0] == kind}) <= 1 for kind in ("launch-template", "role"))
    if not (holds and one_each):
        found.append(HOSTS_API_LAUNCHES_MORE)
    return found


def connects_only_as_admitted(statement: Mapping[str, Any], path: str, templates: Templates) -> bool:
    """Whether a statement of the hosts API's role, written in the template at `path`, names no
    action on sessions the design does not grant and, when it may name one of the key push, the
    session start and the data channel, as `may_name` reads an action, names it alone on the
    resources and under the conditions of the trust boundary."""
    if may_name(statement, SESSION_CUTS):
        return False
    named = [action for action in (KEY_PUSH, SESSION_START, DATA_CHANNEL) if may_name(statement, (action,))]
    if not named:
        return True
    if "NotAction" in statement or "NotResource" in statement or "Resource" not in statement or len(named) != 1:
        return False
    (action,) = named
    actions = as_list(statement["Action"])
    if not all(isinstance(each, str) and each.lower() == action.lower() for each in actions):
        return False
    conditions = required_conditions(statement)
    if conditions is None:
        return False
    read: list[str | None] = []
    for resource in as_list(statement["Resource"]):
        found: list[tuple[str, str, str | None]] = []
        text = read_for_the_hosts_api(resource, path, templates, found)
        read.append(None if found else text)
    if not read or None in read:
        return False
    named_resources = set(read)
    if action == KEY_PUSH:
        tagged = any(
            requires(conditions, ("null",), f"{prefix}:ResourceTag/rhi-host", is_false) for prefix in ("aws", "ec2")
        )
        for_ubuntu = requires(conditions, ("stringequals",), "ec2:osuser", lambda value: value == HOST_USER)
        return named_resources == {HOST_INSTANCES} and tagged and for_ubuntu
    if action == SESSION_START:
        if named_resources == {HOSTS_DOCUMENT}:
            return True
        tagged = requires(conditions, ("null",), "ssm:resourceTag/rhi-host", is_false)
        return named_resources == {HOST_INSTANCES} and tagged
    own = requires(conditions, ("stringequals",), SESSION_OWNER_KEY, lambda value: value == CALLER)
    return named_resources == {OWN_SESSIONS} and own


def hosts_connect_breaches(
    templates: Templates, created_by: Mapping[tuple[str, str], str] | None = None
) -> list[tuple[str, str, str]]:
    """The hosts API's role, by `created_by`, when a statement it holds across the app connects
    outside the conditions of the trust boundary, as `connects_only_as_admitted` reads one. Every
    managed policy that no template of the app holds is refused, AWS's own included: the test
    cannot read it. No other role is read."""
    if created_by is None:
        return []
    found = []
    for path, role in sorted(hosts_api_roles(templates, created_by)):
        held = held_by(templates, path, role, known=None)
        if held is None or not all(connects_only_as_admitted(s, where, templates) for s, where in held):
            found.append((path, role, HOSTS_API_CONNECTS_MORE))
    return found


def promotion_breaches(
    templates: Templates, created_by: Mapping[tuple[str, str], str] | None = None
) -> list[tuple[str, str, str]]:
    """What the rules on the promotion job refuse: something that starts it, and another role that
    may write an image parameter or start an instance, but an image's execution role that starts
    one only for a build, and the hosts API's role, by `created_by`, that launches only under the
    conditions of its launch."""
    hosts_api = hosts_api_roles(templates, created_by) if created_by is not None else set()
    found = []
    jobs = [(path, project) for path, template in sorted(templates.items()) for project, _ in promotions(template)]
    exports = [
        output["Export"]["Name"]
        for path, project in jobs
        for output in templates[path].get("Outputs", {}).values()
        if "Name" in output.get("Export", {}) and names(output.get("Value"), project)
    ]
    for path, project in jobs:
        properties = templates[path]["Resources"][project].get("Properties", {})
        if properties.get("Triggers", {"Webhook": False}) != {"Webhook": False}:
            found.append((path, project, PROMOTION_STARTED))
    # A pipeline's action that runs it, and a rule's or a schedule's target.
    for path, pipeline_id, pipeline, _ in resources(templates, "AWS::CodePipeline::Pipeline"):
        own = [project for job_path, project in jobs if job_path == path]
        for stage, actions in stages_of(pipeline):
            for action in actions:
                configuration = action.get("Configuration", {})
                if (
                    any(names(configuration, project) for project in own)
                    or imports(configuration, exports)
                    or names_the_job(configuration)
                ):
                    found.append((path, f"{stage}/{action['Name']}", PROMOTION_STARTED))
    for kind, key in (("AWS::Events::Rule", "Targets"), ("AWS::Scheduler::Schedule", "Target")):
        for path, logical_id, properties, _ in resources(templates, kind):
            targets = properties.get(key)
            own = [project for job_path, project in jobs if job_path == path]
            if any(names(targets, project) for project in own) or imports(targets, exports) or names_the_job(targets):
                found.append((path, logical_id, PROMOTION_STARTED))
    # The image parameters, and the start of an instance, by the job's role alone.
    for path, template in sorted(templates.items()):
        promoters = {role for _, role in promotions(template)}
        for _, role, _, _ in resources({"": template}, "AWS::IAM::Role"):
            # The hosts API's role is read for its tags and the role it passes too, whether or not
            # it may launch, and whether or not a promotion job holds it as well.
            hosts = (path, role) in hosts_api
            if hosts:
                found += [(path, role, reason) for reason in hosts_api_breaches(templates, path, role)]
            if role in promoters:
                continue
            if writes_an_image_parameter(templates, path, role):
                found.append((path, role, WRITES_IMAGES))
            if (
                not hosts
                and starts_an_instance(templates, path, role)
                and not starts_only_for_a_build(templates, path, role)
            ):
                found.append((path, role, STARTS_INSTANCES))
    return found


def spike_jobs(template: Mapping[str, Any]) -> list[tuple[str, str | None, str | None]]:
    """The spike jobs of a template, each as `(its logical ID, its name, its role)`: the CodeBuild
    projects one of whose build commands runs a script under `spikes/`. The name and the role are
    None when the template does not write the one or hold the other."""
    held = template.get("Resources", {})
    found: list[tuple[str, str | None, str | None]] = []
    for _, logical_id, project, _ in resources({"": template}, "AWS::CodeBuild::Project"):
        spec = project.get("Source", {}).get("BuildSpec")
        if not any(RUNS_A_SPIKE.search(command) for command in commands_of(spec) or []):
            continue
        role = project.get("ServiceRole")
        role_id = role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
        name = project.get("Name") if isinstance(project.get("Name"), str) else None
        found.append((logical_id, name, role_id if isinstance(role_id, str) and role_id in held else None))
    return found


def names_a_project(value: Any, name: str) -> bool:
    """Whether a value of a template holds a CodeBuild project's name anywhere in its text, as a
    whole name: alone, in the project's ARN, or inside text such as the JSON input of a schedule's
    universal target (`{"projectName": "<name>"}`)."""
    if isinstance(value, dict):
        return any(names_a_project(part, name) for part in value.values())
    if isinstance(value, list):
        return any(names_a_project(part, name) for part in value)
    return isinstance(value, str) and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", value) is not None


def pool_state_tables(templates: Templates) -> list[str]:
    """The pool-state tables of the stacks the pipelines of `templates` deploy, each as the pattern
    of the name CloudFormation gives it: the stack's name, a hyphen, the table's logical ID, a
    hyphen and a wildcard for the generated suffix. A table is one when it has no name of its own
    and its logical ID begins with the pool tables' construct ID, after its parents'."""
    found = []
    for _, _, pipeline, _ in resources(templates, "AWS::CodePipeline::Pipeline"):
        for _, actions in stages_of(pipeline):
            deployments = [action for action in actions if type_of(action) == CLOUDFORMATION]
            for stack in sorted({str(action["Configuration"].get("StackName")) for action in deployments}):
                of_the_stack = [action for action in deployments if action["Configuration"].get("StackName") == stack]
                for template in deployed_by(of_the_stack, templates):
                    for _, logical_id, table, _ in resources({"": template}, "AWS::DynamoDB::Table"):
                        if "TableName" not in table and re.fullmatch(rf"\w*{POOL_STATE}[0-9A-F]{{8}}", logical_id):
                            found.append(f"{stack}-{logical_id}-*")
    return sorted(set(found))


def stage_tags(templates: Templates) -> set[str]:
    """The values of the tag `rhi-stage` on the workspaces of the stacks the pipelines of
    `templates` deploy, and of no other template."""
    deployed = [
        template
        for _, _, pipeline, _ in resources(templates, "AWS::CodePipeline::Pipeline")
        for _, actions in stages_of(pipeline)
        for template in deployed_by(actions, templates)
    ]
    elsewhere = [template for template in templates.values() if not any(template is one for one in deployed)]
    return set().union(*map(workspace_tags, deployed)) - set().union(*map(workspace_tags, elsewhere))


def pool_tags(templates: Templates) -> set[str]:
    """The values of the tag `rhi-pool` the launch templates of the stacks the pipelines of
    `templates` deploy give the instances they launch."""
    deployed = [
        template
        for _, _, pipeline, _ in resources(templates, "AWS::CodePipeline::Pipeline")
        for _, actions in stages_of(pipeline)
        for template in deployed_by(actions, templates)
    ]
    return {
        tag.get("Value")
        for template in deployed
        for _, _, launch_template, _ in resources({"": template}, "AWS::EC2::LaunchTemplate")
        for specification in as_list(launch_template.get("LaunchTemplateData", {}).get("TagSpecifications", []))
        if isinstance(specification, dict) and specification.get("ResourceType") == "instance"
        for tag in as_list(specification.get("Tags", []))
        if isinstance(tag, dict) and tag.get("Key") == POOL_TAG and isinstance(tag.get("Value"), str)
    }


def on_a_pool(condition: Any, pools: set[str]) -> bool:
    """Whether a statement's condition admits only instances whose tag `rhi-pool` is one of
    `pools`: `ON_A_POOL` on the key `ssm:resourceTag/rhi-pool` alone, with one value or more, each
    one of them."""
    if not isinstance(condition, dict) or list(condition) != [ON_A_POOL]:
        return False
    (keys,) = condition.values()
    if not isinstance(keys, dict) or list(keys) != [f"ssm:resourceTag/{POOL_TAG}"]:
        return False
    values = as_list(keys[f"ssm:resourceTag/{POOL_TAG}"])
    return bool(values) and all(isinstance(value, str) and value in pools for value in values)


def spike_resources(
    templates: Templates, template: Mapping[str, Any], project: str
) -> dict[str, list[re.Pattern[str]]]:
    """For each kind of resource of `SPIKES_MAY`, what the role of the spike job `project` of
    `template` may name, as `arn_text` writes it."""
    properties = template["Resources"][project].get("Properties", {})
    group = properties.get("LogsConfig", {}).get("CloudWatchLogs", {}).get("GroupName")
    key = properties.get("EncryptionKey")
    own_logs = group.get("Ref") if isinstance(group, dict) else None
    own_key = key["Fn::GetAtt"][0] if isinstance(key, dict) and "Fn::GetAtt" in key else None
    connections = [logical_id for _, logical_id, _, _ in resources({"": template}, "AWS::CodeConnections::Connection")]
    pool_state = [
        re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(name)}") for name in pool_state_tables(templates)
    ]
    return {
        "configuration": [CONFIGURATION],
        "pool-state": pool_state,
        MOCK_POOL_ITEMS: pool_state,
        "secret": [re.compile(rf"{PARTITION}:secretsmanager:{HERE}:secret:{re.escape(SPIKE_SECRET)}-\?{{6}}")],
        "workspaces": [re.compile(rf"{PARTITION}:aps:{HERE}:workspace/\*")],
        "bus": [re.compile(rf"{PARTITION}:events:{HERE}:event-bus/{MEASUREMENT_BUS}")],
        "connection": [re.compile(rf"\$\{{{re.escape(found)}\.ConnectionArn\}}") for found in connections],
        "logs": [re.compile(rf"\$\{{{re.escape(own_logs)}\.Arn\}}")] if isinstance(own_logs, str) else [],
        "key": [re.compile(rf"\$\{{{re.escape(own_key)}\.Arn\}}")] if isinstance(own_key, str) else [],
        CONTRACT_CHECK: [
            re.compile(rf"{PARTITION}:ssm:{HERE}:document/{re.escape(CONTRACT_DOCUMENT)}"),
            re.compile(rf"{PARTITION}:ec2:{HERE}:instance/\*"),
        ],
        "every resource": [re.compile(r"\*")],
    }


def spikes_more(
    statement: Mapping[str, Any], allowed: Mapping[str, list[re.Pattern[str]]], tags: set[str], pools: set[str]
) -> bool:
    """Whether an allowed statement of a spike job's role reaches an action it is not given, a
    resource beyond those of the action's kind, where it writes items of the pool-state table, any
    item but the mock pool's: its condition must be `OF_THE_MOCK_POOL`, alone; where it sends the
    contract check to instances, any instance but a pool's of `pools`: its condition must be
    `on_a_pool`'s; or, where it queries workspaces, any workspace but its stage's: its condition
    must be the one that admits a workspace by the stage's tag, alone."""
    if reports_more(statement, allowed, SPIKES_MAY):
        return True
    named = {action.lower() for action in as_list(statement.get("Action", []))}
    writes = {action.lower() for action, kind in SPIKES_MAY.items() if kind == MOCK_POOL_ITEMS}
    if named & writes and not of_the_mock_pool(statement.get("Condition")):
        return True
    sends = {action.lower() for action, kind in SPIKES_MAY.items() if kind == CONTRACT_CHECK}
    instances = [arn for arn in map(arn_text, as_list(statement.get("Resource", []))) if arn and ":ec2:" in arn]
    if named & sends and instances and not on_a_pool(statement.get("Condition"), pools):
        return True
    queries = {action.lower() for action, kind in SPIKES_MAY.items() if kind == "workspaces"}
    if not named & queries:
        return False
    return statement.get("Condition") not in [{"StringEquals": {f"aws:ResourceTag/{STAGE_TAG}": tag}} for tag in tags]


def spike_breaches(templates: Templates) -> list[tuple[str, str, str]]:
    """What the rules on the spike jobs refuse: something that starts one, and a role that may do
    more than a spike job does."""
    found = []
    jobs = [(path, *job) for path, template in sorted(templates.items()) for job in spike_jobs(template)]
    exports = [
        output["Export"]["Name"]
        for path, project, _, _ in jobs
        for output in templates[path].get("Outputs", {}).values()
        if "Name" in output.get("Export", {}) and names(output.get("Value"), project)
    ]

    def starts_one(value: Any, path: str) -> bool:
        own = [project for job_path, project, _, _ in jobs if job_path == path]
        return (
            any(names(value, project) for project in own)
            or imports(value, exports)
            or any(names_a_project(value, name) for _, _, name, _ in jobs if name is not None)
        )

    for path, project, _, _ in jobs:
        properties = templates[path]["Resources"][project].get("Properties", {})
        if properties.get("Triggers", {"Webhook": False}) != {"Webhook": False}:
            found.append((path, project, SPIKE_STARTED))
    for path, _, pipeline, _ in resources(templates, "AWS::CodePipeline::Pipeline"):
        for stage, actions in stages_of(pipeline):
            for action in actions:
                if starts_one(action.get("Configuration", {}), path):
                    found.append((path, f"{stage}/{action['Name']}", SPIKE_STARTED))
    for kind, key in (("AWS::Events::Rule", "Targets"), ("AWS::Scheduler::Schedule", "Target")):
        for path, logical_id, properties, _ in resources(templates, kind):
            if starts_one(properties.get(key), path):
                found.append((path, logical_id, SPIKE_STARTED))
    tags, pools = stage_tags(templates), pool_tags(templates)
    for path, project, _, role in jobs:
        template = templates[path]
        allowed = spike_resources(templates, template, project)
        statements = statements_of(template, role) if role is not None else None
        if statements is None or any(spikes_more(statement, allowed, tags, pools) for statement in statements):
            found.append((path, role or project, SPIKES_MORE))
    return found


def canaries(template: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """The canary's projects of a template, those named `CANARY`, each as `(its logical ID, its
    role)`, the role None when the template does not hold it."""
    held = template.get("Resources", {})
    found: list[tuple[str, str | None]] = []
    for _, logical_id, project, _ in resources({"": template}, "AWS::CodeBuild::Project"):
        if project.get("Name") != CANARY:
            continue
        role = project.get("ServiceRole")
        role_id = role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
        found.append((logical_id, role_id if isinstance(role_id, str) and role_id in held else None))
    return found


def canary_schedules(template: Mapping[str, Any]) -> list[tuple[str, list[Any]]]:
    """The canary's schedules of a template, the rules and schedules named `CANARY` whatever they
    target, each as `(its logical ID, its targets)`."""
    found = []
    for kind, key in (("AWS::Events::Rule", "Targets"), ("AWS::Scheduler::Schedule", "Target")):
        for _, logical_id, properties, _ in resources({"": template}, kind):
            if properties.get("Name") == CANARY:
                found.append((logical_id, as_list(properties.get(key, []))))
    return found


def starts_more_than(template: Mapping[str, Any], role: Any, project: str) -> bool:
    """Whether the role a target names, by a reference to its ARN, may do more than start a build
    of the project `project` of the template. A role named any other way, or the template does not
    hold, is taken as one that may."""
    if role is None:
        return False
    role_id = role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
    if not isinstance(role_id, str) or role_id not in template.get("Resources", {}):
        return True
    statements = statements_of(template, role_id)
    if statements is None:
        return True
    for statement in statements:
        if "NotAction" in statement or "NotResource" in statement:
            return True
        if any(action != STARTS_THE_CANARY for action in as_list(statement.get("Action", []))):
            return True
        if any(arn_text(resource) != f"${{{project}.Arn}}" for resource in as_list(statement.get("Resource", []))):
            return True
    return False


def canary_resources(
    templates: Templates, template: Mapping[str, Any], project: str
) -> dict[str, list[re.Pattern[str]]]:
    """For each kind of resource of `CANARY_MAY`, what the role of the canary's job `project` of
    `template` may name, as `arn_text` writes it: the canary's secret, every workspace of the
    deploying account and region, the release parameters held by the stacks that the pipelines of
    the template deploy, the heartbeats table a verification of those pipelines is told of
    (`heartbeat_tables`), the stacks they deploy that hold a pool-state table and that table
    (`stage_pool_state`), the measurement bus, the connection of the template and the log group
    the project names."""
    properties = template["Resources"][project].get("Properties", {})
    group = properties.get("LogsConfig", {}).get("CloudWatchLogs", {}).get("GroupName")
    own_logs = group.get("Ref") if isinstance(group, dict) else None
    connections = [logical_id for _, logical_id, _, _ in resources({"": template}, "AWS::CodeConnections::Connection")]
    stages = [
        actions
        for _, _, pipeline, _ in resources({"": template}, "AWS::CodePipeline::Pipeline")
        for _, actions in stages_of(pipeline)
    ]
    parameters = sorted(
        {
            parameter["Name"]
            for actions in stages
            for deployed in deployed_by(actions, templates)
            for _, _, parameter, _ in resources({"": deployed}, "AWS::SSM::Parameter")
            if isinstance(parameter.get("Name"), str) and RELEASE_PARAMETER.fullmatch(parameter["Name"])
        }
    )
    heartbeats = sorted({name for actions in stages for name in heartbeat_tables(templates, actions)})
    tables = sorted({table for actions in stages for table in stage_pool_state(templates, actions)})
    return {
        "secret": [re.compile(rf"{PARTITION}:secretsmanager:{HERE}:secret:{re.escape(CANARY_SECRET)}-\?{{6}}")],
        "workspaces": [re.compile(rf"{PARTITION}:aps:{HERE}:workspace/\*")],
        "parameters": [re.compile(rf"{PARTITION}:ssm:{HERE}:parameter{re.escape(name)}") for name in parameters],
        "heartbeats": [re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(name)}") for name in heartbeats],
        "pools stack": [
            re.compile(rf"{PARTITION}:cloudformation:{HERE}:stack/{re.escape(stack)}/\*")
            for stack in sorted({stack for stack, _ in tables})
        ],
        "pool-state": [
            re.compile(rf"{PARTITION}:dynamodb:{HERE}:table/{re.escape(f'{stack}-{logical_id}')}-\*")
            for stack, logical_id in tables
        ],
        "bus": [re.compile(rf"{PARTITION}:events:{HERE}:event-bus/{MEASUREMENT_BUS}")],
        "connection": [re.compile(rf"\$\{{{re.escape(found)}\.ConnectionArn\}}") for found in connections],
        "logs": [re.compile(rf"\$\{{{re.escape(own_logs)}\.Arn\}}")] if isinstance(own_logs, str) else [],
    }


def canary_does_more(
    statement: Mapping[str, Any], allowed: Mapping[str, list[re.Pattern[str]]], tags: set[str]
) -> bool:
    """Whether an allowed statement of the canary's job role reaches an action it is not given, a
    resource beyond those of the action's kind, where it reads or writes items of the heartbeats
    table or of the pool-state table, any item but the coursework pool's: its condition must be
    `OF_THE_COURSEWORK_POOL`, alone, or, where it queries workspaces, any workspace but its stage's:
    its condition must be the one that admits a workspace by the stage's tag, alone."""
    if reports_more(statement, allowed, CANARY_MAY):
        return True
    named = {action.lower() for action in as_list(statement.get("Action", []))}
    condition = statement.get("Condition")
    by_pool = {action.lower() for action, kind in CANARY_MAY.items() if kind in CANARY_BY_POOL}
    if named & by_pool and not of_the_coursework_pool(condition):
        return True
    queries = {action.lower() for action, kind in CANARY_MAY.items() if kind == "workspaces"}
    if not named & queries:
        return False
    return condition not in [{"StringEquals": {f"aws:ResourceTag/{STAGE_TAG}": tag}} for tag in tags]


def canary_breaches(templates: Templates) -> list[tuple[str, str, str]]:
    """What the rules on the canary refuse: a schedule that starts anything but the canary's job, a
    job without its one schedule, a job whose role may start a pipeline's execution, and a job
    whose role may do more than the canary does."""
    found = []
    tags = stage_tags(templates)
    for path, template in sorted(templates.items()):
        projects = canaries(template)
        schedules = canary_schedules(template)
        for project, role in projects:
            if len(schedules) != 1:
                found.append((path, project, CANARY_UNSCHEDULED))
            if role is None or may(template, role, PIPELINE_STARTS, PIPELINE_ARN):
                found.append((path, role or project, CANARY_STARTS_PIPELINES))
            allowed = canary_resources(templates, template, project)
            statements = statements_of(template, role) if role is not None else None
            if statements is None or any(canary_does_more(statement, allowed, tags) for statement in statements):
                found.append((path, role or project, CANARY_MORE))
        for schedule, targets in schedules:
            starts_the_canary = len(projects) == 1 and len(targets) == 1
            if starts_the_canary:
                ((project, _),) = projects
                (target,) = targets
                starts_the_canary = (
                    isinstance(target, dict)
                    and target.get("Arn") == {"Fn::GetAtt": [project, "Arn"]}
                    and not starts_more_than(template, target.get("RoleArn"), project)
                )
            if not starts_the_canary:
                found.append((path, schedule, CANARY_STARTS_MORE))
    return found


def breaches(
    templates: Templates, created_by: Mapping[tuple[str, str], str] | None = None
) -> list[tuple[str, str, str]]:
    """Everything of the templates that a rule refuses, as `(template path, what it is named,
    what is refused)`: an action by its stage and name, a resource by its logical ID. `created_by`
    names the module that created each resource, by which the hosts API's role is known."""
    found = []
    for path, pipeline_id, pipeline, template in resources(templates, "AWS::CodePipeline::Pipeline"):
        for stage, actions in stages_of(pipeline):
            for action in actions:
                name = f"{stage}/{action['Name']}"
                if stage != ASSET_STAGE and publishes_assets(action, template):
                    found.append((path, name, ASSETS_ELSEWHERE))
                if stage == ASSET_STAGE and type_of(action) != CODEBUILD:
                    found.append((path, name, NOT_CODEBUILD))
                if action["ActionTypeId"]["Category"] == "Approval":
                    found.append((path, name, MANUAL_APPROVAL))
                on_main = type_of(action) == CONNECTION and action.get("Configuration", {}).get("BranchName") == BRANCH
                if action["ActionTypeId"]["Category"] == "Source" and not on_main:
                    found.append((path, name, ANOTHER_TRIGGER))
        if not all(is_a_push_to_main(trigger) for trigger in pipeline.get("Triggers", [])):
            found.append((path, pipeline_id, ANOTHER_TRIGGER))
    # What starts a pipeline from outside it, in any template: the targets of a rule, the target of
    # a schedule. A target names the pipeline of its own template by a reference, the pipeline of
    # another by importing what that template exports of it, and any pipeline by its ARN.
    pipelines = resources(templates, "AWS::CodePipeline::Pipeline")
    exports = [
        output["Export"]["Name"]
        for _, pipeline_id, _, template in pipelines
        for output in template.get("Outputs", {}).values()
        if "Name" in output.get("Export", {}) and names(output.get("Value"), pipeline_id)
    ]
    for kind, key in (("AWS::Events::Rule", "Targets"), ("AWS::Scheduler::Schedule", "Target")):
        for path, logical_id, properties, _ in resources(templates, kind):
            targets = properties.get(key)
            own = [pipeline_id for pipeline_path, pipeline_id, _, _ in pipelines if pipeline_path == path]
            if (
                any(names(targets, pipeline_id) for pipeline_id in own)
                or imports(targets, exports)
                or mentions_a_pipeline(targets)
            ):
                found.append((path, logical_id, ANOTHER_TRIGGER))
    for path, logical_id, properties, _ in resources(templates, "AWS::CodeBuild::Project"):
        # Only a project that says it has no webhook, and nothing more, has none.
        if properties.get("Triggers", {"Webhook": False}) != {"Webhook": False}:
            found.append((path, logical_id, WEBHOOK))
    for path, logical_id, properties, _ in resources(templates, "AWS::IAM::Role"):
        boundary = written(properties.get("PermissionsBoundary"))
        if boundary is None or BOUNDARY_ARN.fullmatch(boundary) is None:
            found.append((path, logical_id, NO_BOUNDARY))
    for path, template in sorted(templates.items()):
        for role in sorted(synth_roles(template)):
            statements = statements_of(template, role)
            if statements is None or any(reads_more(statement) for statement in statements):
                found.append((path, role, READS_MORE))
    for path, template in sorted(templates.items()):
        if not resources({"": template}, "AWS::CodePipeline::Pipeline"):
            continue
        for function, role in reporter_roles(template):
            allowed = reporter_resources(template, function)
            statements = statements_of(template, role) if role is not None else None
            if statements is None or any(reports_more(statement, allowed) for statement in statements):
                found.append((path, role or function, REPORTS_MORE))
    for path, template in sorted(templates.items()):
        for actions, pipeline, named, role in verifications(template):
            allowed, tags = verification_resources(templates, actions, pipeline, named)
            statements = statements_of(template, role) if role is not None else None
            if statements is None or any(verifies_more(statement, allowed, tags) for statement in statements):
                found.append((path, role or named, VERIFIES_MORE))
    for path, template in sorted(templates.items()):
        for actions, pipeline, named, role in holds(template):
            allowed = hold_resources(templates, actions, pipeline, named)
            statements = statements_of(template, role) if role is not None else None
            if statements is None or any(reports_more(statement, allowed, HOLD_MAY) for statement in statements):
                found.append((path, role or named, HOLDS_MORE))
    # The reporter's secret, read by its function's role and by no other; never by a role that may
    # also put events on the measurement bus.
    for path, template in sorted(templates.items()):
        reporters = (
            {role for _, role in reporter_roles(template)}
            if resources({"": template}, "AWS::CodePipeline::Pipeline")
            else set()
        )
        for _, role, _, _ in resources({"": template}, "AWS::IAM::Role"):
            if not may(template, role, SECRET_READS, SECRET_ARN):
                continue
            if role not in reporters:
                found.append((path, role, SECRET_ELSEWHERE))
            if may(template, role, PUTS_EVENTS, BUS_ARN):
                found.append((path, role, MEASURES_AND_READS))
    # The model bucket, written by the role of the step that copies the weights and by no other.
    for path, template in sorted(templates.items()):
        copies = copy_roles(template)
        for _, role, _, _ in resources({"": template}, "AWS::IAM::Role"):
            if role not in copies and writes_weights(template, role):
                found.append((path, role, WRITES_WEIGHTS))
    found += promotion_breaches(templates, created_by)
    found += hosts_connect_breaches(templates, created_by)
    found += spike_breaches(templates)
    found += canary_breaches(templates)
    return found


def test_the_pipeline_is_the_reviewed_list(templates: dict[str, dict[str, Any]]) -> None:
    assert differences(templates, REVIEWED) == []


def test_the_pipeline_keeps_the_rules(
    templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]
) -> None:
    assert breaches(templates, created_by) == []


# The reviewed list of the pipeline `built` makes, written by hand as `REVIEWED` is.
BUILT: Reviewed = [
    ("Source", [("owner_repo", CONNECTION)]),
    ("Build", [("Synth", CODEBUILD)]),
    ("UpdatePipeline", [("SelfMutate", CODEBUILD)]),
    ("Rhi", []),
]
# A command as an asset-publishing project runs it.
PUBLISH = 'cdk-assets --path "assembly-Pipeline-Rhi/Other.assets.json" --verbose publish "0123abcd:current_account"'


def built(
    cdk: ModuleType,
    folder: Path,
    *,
    connection: bool = True,
    branch: str = BRANCH,
    boundary: str = BOUNDARY,
    approval: str | None = None,
    step: tuple[str, list[str]] | None = None,
    stack_with_an_asset: str | None = None,
    verification: bool = False,
    hold: bool = False,
    change: Change | None = None,
) -> dict[str, dict[str, Any]]:
    """The templates of an app, built in the test, whose pipeline CDK Pipelines makes as the
    design describes it (section 8.2): a source on a connection, a synth step, the self-update,
    and one stage with one stack, deployed with no approval. Every role carries the boundary.

    A test changes one thing:

    - the source: a CodeCommit repository in place of the connection, or another branch;
    - the boundary's name;
    - an approval before the stage's deployment: `broadening`, CDK Pipelines' approval on widened
      permissions, or `manual`, its manual approval step;
    - one more step before the stage's deployment, by its name and its commands;
    - one more stack in the stage, with a file asset and a role under the boundary of the name
      given or, when the name is empty, under none;
    - a verification: a CodeBuild step named `Verify` after the stage's deployment, and in the
      stage's stack what it reads, a workspace tagged with the stage's name, the release
      parameter of the pool `mock`, the table `Heartbeats`, whose name the stack declares as
      an output that the step is given, and a pool-state table, `PoolState`. Its role holds what
      CDK Pipelines gives it, until `change`;
    - a hold: a CodeBuild step named `Hold` before the stage's deployment, in the stage's stack a
      pool-state table, `PoolState`, and in a second stack of the stage, `Hosts`, a hosts table,
      `Hosts`. Its role holds what CDK Pipelines gives it, until `change`;
    - anything `change` does to the pipeline's stack and to the pipeline once it is built.
    """
    pipelines, iam = cdk.pipelines, cdk.aws_iam
    folder.mkdir(parents=True, exist_ok=True)
    context = json.loads((Path(__file__).resolve().parents[2] / "cdk.json").read_text(encoding="utf-8"))["context"]
    app = cdk.App(outdir=str(folder / "cdk.out"), context=context, analytics_reporting=False)

    def bounded(scope: Any, name: str) -> None:
        policy = iam.ManagedPolicy.from_managed_policy_name(scope, "Boundary", name)
        iam.PermissionsBoundary.of(scope).apply(policy)

    stack = cdk.Stack(app, "Pipeline")
    bounded(stack, boundary)
    if connection:
        arn = cdk.aws_codeconnections.CfnConnection(stack, "Connection", connection_name="github").attr_connection_arn
        source = pipelines.CodePipelineSource.connection("owner/repo", branch, connection_arn=arn)
    else:
        # No rule starts the pipeline from this repository: only the source's kind is another.
        repository = cdk.aws_codecommit.Repository.from_repository_name(stack, "Repository", "repo")
        unwatched = cdk.aws_codepipeline_actions.CodeCommitTrigger.NONE
        source = pipelines.CodePipelineSource.code_commit(repository, branch, trigger=unwatched)
    synth = pipelines.ShellStep("Synth", input=source, commands=["true"])
    pipeline = pipelines.CodePipeline(stack, "Pipeline", synth=synth)

    stage = cdk.Stage(stack, "Rhi")
    endpoint = cdk.Stack(stage, "Endpoint")
    bounded(endpoint, boundary)
    iam.Role(endpoint, "Role", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
    told: dict[str, Any] = {}
    if verification:
        cdk.aws_aps.CfnWorkspace(endpoint, "Workspace", tags=[cdk.CfnTag(key=STAGE_TAG, value="Rhi")])
        cdk.aws_ssm.StringParameter(endpoint, "Release", parameter_name="/rhi/pools/mock/release", string_value="{}")
        dynamodb = cdk.aws_dynamodb
        table = dynamodb.CfnTable(
            endpoint,
            "Heartbeats",
            key_schema=[dynamodb.CfnTable.KeySchemaProperty(attribute_name="pool", key_type="HASH")],
            attribute_definitions=[
                dynamodb.CfnTable.AttributeDefinitionProperty(attribute_name="pool", attribute_type="S")
            ],
            billing_mode="PAY_PER_REQUEST",
        )
        told = {HEARTBEATS_TABLE: cdk.CfnOutput(endpoint, "HeartbeatsTable", value=table.ref)}
    if hold or verification:
        pool = cdk.aws_dynamodb.Attribute(name="pool", type=cdk.aws_dynamodb.AttributeType.STRING)
        cdk.aws_dynamodb.Table(endpoint, POOL_STATE, partition_key=pool)
    if hold:
        hosts = cdk.Stack(stage, "Hosts")
        bounded(hosts, boundary)
        partition = cdk.aws_dynamodb.Attribute(name="partition", type=cdk.aws_dynamodb.AttributeType.STRING)
        cdk.aws_dynamodb.Table(hosts, HOSTS_TABLE, partition_key=partition)
    if stack_with_an_asset is not None:
        other = cdk.Stack(stage, "Other")
        (folder / "asset.txt").write_text("An asset.\n", encoding="utf-8")
        asset = cdk.aws_s3_assets.Asset(other, "Asset", path=str(folder / "asset.txt"))
        assumed_by = iam.ServicePrincipal("lambda.amazonaws.com")
        iam.Role(other, "Role", assumed_by=assumed_by, description=asset.s3_object_key)
        if stack_with_an_asset:
            bounded(other, stack_with_an_asset)

    gate = {
        None: [],
        "broadening": [pipelines.ConfirmPermissionsBroadening("Check", stage=stage)],
        "manual": [pipelines.ManualApprovalStep("Approve")],
    }[approval]
    more = [pipelines.ShellStep(step[0], commands=step[1])] if step is not None else []
    verify = (
        [pipelines.CodeBuildStep(VERIFY_ACTION, commands=["true"], env_from_cfn_outputs=told)] if verification else []
    )
    held = [pipelines.CodeBuildStep(HOLD_ACTION, commands=["true"])] if hold else []
    pipeline.add_stage(stage, pre=gate + more + held, post=verify)
    pipeline.build_pipeline()
    if change is not None:
        change(cdk, stack, pipeline.pipeline)

    outdir = Path(app.synth().directory)
    return {
        path.relative_to(outdir).as_posix(): json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(outdir.rglob("*.template.json"))
    }


def refused(templates: Templates, created_by: Mapping[tuple[str, str], str] | None = None) -> set[str]:
    """What the rules refuse in the templates, without where, `created_by` taken on to `breaches`."""
    return {what for _, _, what in breaches(templates, created_by)}


def test_detects_an_unlisted_action(cdk: ModuleType, tmp_path: Path) -> None:
    assert differences(built(cdk, tmp_path / "reviewed"), BUILT) == []

    one_more = built(cdk, tmp_path / "one more", step=("Extra", ["true"]))
    assert differences(one_more, BUILT) == [(UNLISTED, f"Rhi/Extra: {CODEBUILD}")]
    assert breaches(one_more) == []


def test_detects_a_missing_and_a_moved_action(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path / "reviewed")
    longer: Reviewed = [*BUILT, ("Verify", [("Smoke", CODEBUILD)])]
    assert differences(templates, longer) == [(MISSING, "stage Verify"), (MISSING, f"Verify/Smoke: {CODEBUILD}")]
    assert [what for what, _ in differences(templates, [BUILT[1], BUILT[0], *BUILT[2:]])] == [ANOTHER_ORDER]

    # The order is the one the actions run in, not the one the template declares them in: this
    # step comes before the deployment, the verification after it, whichever the template writes
    # first.
    both = built(cdk, tmp_path / "both", step=("Extra", ["true"]), verification=True)
    (pipeline,) = [properties for _, _, properties, _ in resources(both, "AWS::CodePipeline::Pipeline")]
    (rhi,) = [stage for stage in pipeline["Stages"] if stage["Name"] == "Rhi"]
    rhi["Actions"].reverse()
    extra, verify = ("Extra", CODEBUILD), (VERIFY_ACTION, CODEBUILD)
    assert differences(both, [*BUILT[:3], ("Rhi", [extra, verify])]) == []
    assert [what for what, _ in differences(both, [*BUILT[:3], ("Rhi", [verify, extra])])] == [ANOTHER_ORDER]


def test_a_new_stack_or_asset_needs_no_list_change(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path / "bounded", stack_with_an_asset=BOUNDARY)
    # The pipeline gained the asset stage with one action, and the new stack's two.
    (pipeline,) = [properties for _, _, properties, _ in resources(templates, "AWS::CodePipeline::Pipeline")]
    actions = {stage: [action["Name"] for action in actions] for stage, actions in stages_of(pipeline)}
    assert len(actions[ASSET_STAGE]) == 1
    assert {"Other.Prepare", "Other.Deploy"} < set(actions["Rhi"])
    assert differences(templates, BUILT) == []
    assert breaches(templates) == []

    unbounded = built(cdk, tmp_path / "unbounded", stack_with_an_asset="")
    assert differences(unbounded, BUILT) == []
    ((path, logical_id, what),) = breaches(unbounded)
    assert what == NO_BOUNDARY
    assert "Other" in path
    assert unbounded[path]["Resources"][logical_id]["Type"] == "AWS::IAM::Role"


def more_than_publishing(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
    codebuild = cdk.aws_codebuild
    spec = codebuild.BuildSpec.from_object({"version": "0.2", "phases": {"build": {"commands": [PUBLISH, "true"]}}})
    project = codebuild.PipelineProject(stack, "Extra", build_spec=spec)
    synthesized = cdk.aws_codepipeline.Artifact("Synth_Output")
    action = cdk.aws_codepipeline_actions.CodeBuildAction(action_name="Extra", project=project, input=synthesized)
    pipeline.stage(ASSET_STAGE).add_action(action)


# The emulator and the builder as a project that publishes images installs them, pinned, from the
# mirror in the deploying account's registry.
PINNED = "@sha256:" + "0" * 64
PLUGIN = "$HOME/.docker/cli-plugins/docker-buildx"
IMAGE_BUILDER = [
    (
        'export RHI_REGISTRY="$(aws sts get-caller-identity --query Account --output text)'
        '.dkr.ecr.$AWS_REGION.amazonaws.com"'
    ),
    'aws ecr get-login-password | docker login --username AWS --password-stdin "$RHI_REGISTRY"',
    f'docker run --privileged --rm "$RHI_REGISTRY/rhi-mirror/tonistiigi/binfmt:qemu-v10.2.3{PINNED}" --install arm64',
    (
        f'curl -fsSL --create-dirs -o "{PLUGIN}" '
        "https://github.com/docker/buildx/releases/download/v0.38.2/buildx-v0.38.2.linux-amd64"
    ),
    f'echo "{"0" * 64}  {PLUGIN}" | sha256sum -c -',
    f'chmod +x "{PLUGIN}"',
    (
        """printf '[registry."%s"]\\n  mirrors = ["%s"]\\n' "$RHI_MIRRORED_REGISTRY" "$RHI_REGISTRY/rhi-mirror\""""
        " > /tmp/rhi-buildkitd.toml"
    ),
    (
        "docker buildx create --name rhi-assets --driver docker-container"
        f' --driver-opt "image=$RHI_REGISTRY/rhi-mirror/moby/buildkit{PINNED}"'
        " --driver-opt default-load=true --buildkitd-config /tmp/rhi-buildkitd.toml --bootstrap --use"
    ),
]
# Where the commands that each case below changes are in that list.
RUNS_THE_EMULATOR, DOWNLOADS_THE_BUILDER, CONFIGURES_THE_BUILDER, CREATES_THE_BUILDER = 2, 3, 6, 7


def the_image_builder_with(at: int, command: str) -> list[str]:
    """`IMAGE_BUILDER` with its command at `at` replaced by `command` and every other kept, in its
    place: a case changes one command, so the one it changes is what lists it."""
    return [command if index == at else other for index, other in enumerate(IMAGE_BUILDER)]


# The variables of its build specification, as `src/rhi/pipeline/stack.py` writes them: the
# registry the builder's configuration mirrors is Docker Hub's.
IMAGE_BUILDER_VARIABLES = {"RHI_MIRRORED_REGISTRY": "docker.io"}


def a_publisher_that_installs(
    installs: list[str],
    variables: dict[str, str] = IMAGE_BUILDER_VARIABLES,
    project_variables: dict[str, str] | None = None,
) -> Change:
    """Adds to the asset stage a project that installs the publisher and `installs`, then publishes,
    with `variables` in its build specification and `project_variables` in its own environment."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        codebuild = cdk.aws_codebuild
        phases = {
            "install": {"commands": ["npm install -g cdk-assets@latest", *installs]},
            "build": {"commands": [PUBLISH]},
        }
        spec = codebuild.BuildSpec.from_object({"version": "0.2", "env": {"variables": variables}, "phases": phases})
        environment = {
            name: codebuild.BuildEnvironmentVariable(value=value) for name, value in (project_variables or {}).items()
        }
        project = codebuild.PipelineProject(stack, "Image", build_spec=spec, environment_variables=environment)
        synthesized = cdk.aws_codepipeline.Artifact("Synth_Output")
        action = cdk.aws_codepipeline_actions.CodeBuildAction(action_name="Image", project=project, input=synthesized)
        pipeline.stage(ASSET_STAGE).add_action(action)

    return change


def test_a_publisher_that_installs_the_pinned_image_builder_is_left_out(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path, stack_with_an_asset=BOUNDARY, change=a_publisher_that_installs(IMAGE_BUILDER))
    assert differences(templates, BUILT) == []
    assert breaches(templates) == []


def a_deletion(cdk: ModuleType, _stack: Any, pipeline: Any) -> None:
    delete = cdk.aws_codepipeline_actions.CloudFormationDeleteStackAction
    action = delete(action_name="Delete", stack_name="Rhi-Other", admin_permissions=False, run_order=9)
    pipeline.stage("Rhi").add_action(action)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(
            more_than_publishing,
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Extra: {CODEBUILD}"],
            id="a project of the asset stage that does more than publish assets",
        ),
        pytest.param(
            a_publisher_that_installs(
                the_image_builder_with(
                    RUNS_THE_EMULATOR, IMAGE_BUILDER[RUNS_THE_EMULATOR].replace(f":qemu-v10.2.3{PINNED}", ":latest")
                )
            ),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that installs an emulator without its digest",
        ),
        pytest.param(
            a_publisher_that_installs(
                the_image_builder_with(
                    DOWNLOADS_THE_BUILDER, IMAGE_BUILDER[DOWNLOADS_THE_BUILDER].replace("download/v0.38.2", "latest/download")
                )
            ),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that downloads the builder without its version",
        ),
        pytest.param(
            a_publisher_that_installs(
                the_image_builder_with(
                    RUNS_THE_EMULATOR, f"docker run --privileged --rm tonistiigi/binfmt:qemu-v10.2.3{PINNED} --install arm64"
                )
            ),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that runs the emulator from Docker Hub by its digest",
        ),
        pytest.param(
            a_publisher_that_installs(
                the_image_builder_with(
                    CREATES_THE_BUILDER, IMAGE_BUILDER[CREATES_THE_BUILDER].replace("$RHI_REGISTRY/rhi-mirror/", "")
                )
            ),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that creates its builder from Docker Hub by its digest",
        ),
        pytest.param(
            a_publisher_that_installs(
                the_image_builder_with(
                    CONFIGURES_THE_BUILDER, IMAGE_BUILDER[CONFIGURES_THE_BUILDER].replace('"$RHI_REGISTRY', '"example.com')
                )
            ),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that configures a mirror outside the deploying account's registry",
        ),
        pytest.param(
            a_publisher_that_installs(
                [IMAGE_BUILDER[CONFIGURES_THE_BUILDER], *IMAGE_BUILDER[:CONFIGURES_THE_BUILDER], IMAGE_BUILDER[CREATES_THE_BUILDER]],
                variables={**IMAGE_BUILDER_VARIABLES, "RHI_REGISTRY": "example.com"},
            ),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that configures the mirror before it finds the deploying account's registry",
        ),
        pytest.param(
            a_publisher_that_installs(IMAGE_BUILDER, variables={"RHI_MIRRORED_REGISTRY": "example.com"}),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that configures the mirror for a registry other than Docker Hub",
        ),
        pytest.param(
            a_publisher_that_installs(IMAGE_BUILDER, variables={}),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage that configures the mirror for no registry",
        ),
        pytest.param(
            a_publisher_that_installs(IMAGE_BUILDER, project_variables={"RHI_MIRRORED_REGISTRY": "example.com"}),
            [f"stage {ASSET_STAGE}", f"{ASSET_STAGE}/Image: {CODEBUILD}"],
            id="a project of the asset stage whose own variables change the registry the mirror is for",
        ),
        pytest.param(a_deletion, [f"Rhi/Delete: {CLOUDFORMATION}"], id="a CloudFormation action that deletes a stack"),
    ],
)
def test_only_publishing_and_deploying_are_left_out(
    cdk: ModuleType, tmp_path: Path, change: Change, expected: list[str]
) -> None:
    templates = built(cdk, tmp_path, stack_with_an_asset=BOUNDARY, change=change)
    assert differences(templates, BUILT) == [(UNLISTED, line) for line in expected]


def with_a_trigger(*, push: dict[str, Any], pull_request: dict[str, Any] | None = None) -> Change:
    """Gives the pipeline one trigger, with one filter on pushes and, when asked, one on opened
    pull requests."""

    def change(cdk: ModuleType, _stack: Any, pipeline: Any) -> None:
        codepipeline = cdk.aws_codepipeline
        opened = [codepipeline.GitPullRequestEvent.OPEN]
        git = codepipeline.GitConfiguration(
            source_action=pipeline.stages[0].actions[0],
            push_filter=[codepipeline.GitPushFilter(**push)],
            pull_request_filter=pull_request and [codepipeline.GitPullRequestFilter(events=opened, **pull_request)],
        )
        pipeline.add_trigger(provider_type=codepipeline.ProviderType.CODE_STAR_SOURCE_CONNECTION, git_configuration=git)

    return change


def a_rule_every_night(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
    events = cdk.aws_events
    nightly = events.Schedule.rate(cdk.Duration.days(1))
    events.Rule(stack, "Nightly", schedule=nightly, targets=[cdk.aws_events_targets.CodePipeline(pipeline)])


def a_schedule_every_night(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
    scheduler = cdk.aws_scheduler
    nightly = scheduler.ScheduleExpression.rate(cdk.Duration.days(1))
    target = cdk.aws_scheduler_targets.CodePipelineStartPipelineExecution(pipeline)
    scheduler.Schedule(stack, "Nightly", schedule=nightly, target=target)


def in_another_stack(starts: Change) -> Change:
    """Makes the same change in a stack of its own, beside the pipeline's and under the boundary,
    that reaches the pipeline across the stacks."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        other = cdk.Stack(stack.node.scope, "Nightly")
        boundary = cdk.aws_iam.ManagedPolicy.from_managed_policy_name(other, "Boundary", BOUNDARY)
        cdk.aws_iam.PermissionsBoundary.of(other).apply(boundary)
        starts(cdk, other, pipeline)

    return change


def a_project_with_a_webhook(cdk: ModuleType, stack: Any, _pipeline: Any) -> None:
    codebuild = cdk.aws_codebuild
    opened = codebuild.FilterGroup.in_event_of(codebuild.EventAction.PULL_REQUEST_CREATED)
    source = codebuild.Source.git_hub(owner="owner", repo="repo", webhook=True, webhook_filters=[opened])
    codebuild.Project(stack, "OnAPullRequest", source=source, build_spec=codebuild.BuildSpec.from_object({}))


def a_synth_role_that_reads(action: str, service: str, resource: str, name: str) -> Change:
    """Allows the synth step's role one more action, on one resource of the deploying account."""

    def change(cdk: ModuleType, stack: Any, _pipeline: Any) -> None:
        (project,) = [
            node
            for node in stack.node.find_all()
            if isinstance(node, cdk.aws_codebuild.Project) and "/Build/Synth/" in node.node.path
        ]
        colon = cdk.ArnFormat.COLON_RESOURCE_NAME if service == "secretsmanager" else cdk.ArnFormat.SLASH_RESOURCE_NAME
        arn = stack.format_arn(service=service, resource=resource, resource_name=name, arn_format=colon)
        project.role.add_to_principal_policy(cdk.aws_iam.PolicyStatement(actions=[action], resources=[arn]))

    return change


def an_approval_in(stage: str) -> Change:
    """Adds a manual approval action, CodePipeline's own, to a stage of the pipeline."""

    def change(cdk: ModuleType, _stack: Any, pipeline: Any) -> None:
        pipeline.stage(stage).add_action(cdk.aws_codepipeline_actions.ManualApprovalAction(action_name="Extra"))

    return change


def a_deletion_in_the_asset_stage(cdk: ModuleType, _stack: Any, pipeline: Any) -> None:
    delete = cdk.aws_codepipeline_actions.CloudFormationDeleteStackAction
    action = delete(action_name="Delete", stack_name="Rhi-Other", admin_permissions=False)
    pipeline.stage(ASSET_STAGE).add_action(action)


ON_MAIN = {"branches_includes": [BRANCH]}


def test_keeps_a_trigger_on_a_push_to_main(cdk: ModuleType, tmp_path: Path) -> None:
    assert breaches(built(cdk, tmp_path, change=with_a_trigger(push=ON_MAIN))) == []


def test_keeps_a_synth_role_that_reads_the_configuration(cdk: ModuleType, tmp_path: Path) -> None:
    reads = a_synth_role_that_reads("ssm:GetParametersByPath", "ssm", "parameter", "rhi/config/*")
    assert breaches(built(cdk, tmp_path, change=reads)) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        pytest.param(
            {"change": with_a_trigger(push=ON_MAIN, pull_request=ON_MAIN)},
            ANOTHER_TRIGGER,
            id="a trigger on a pull request",
        ),
        pytest.param({"change": a_project_with_a_webhook}, WEBHOOK, id="a CodeBuild project with a webhook"),
        pytest.param(
            {"step": ("Publish", [PUBLISH])}, ASSETS_ELSEWHERE, id="an asset-publishing action outside the asset stage"
        ),
        pytest.param(
            {"approval": "broadening"}, MANUAL_APPROVAL, id="a pipeline with the approval on widened permissions"
        ),
        # The clauses of the rules that the four above leave out.
        pytest.param({"approval": "manual"}, MANUAL_APPROVAL, id="a pipeline with a manual approval step"),
        pytest.param({"change": an_approval_in("Build")}, MANUAL_APPROVAL, id="a manual approval in another stage"),
        pytest.param({"connection": False}, ANOTHER_TRIGGER, id="a source that is not the connection's"),
        pytest.param({"branch": "develop"}, ANOTHER_TRIGGER, id="a source on another branch"),
        pytest.param(
            {"change": with_a_trigger(push={"branches_includes": [BRANCH, "develop"]})},
            ANOTHER_TRIGGER,
            id="a trigger on a push to another branch",
        ),
        pytest.param(
            {"change": with_a_trigger(push=ON_MAIN | {"tags_includes": ["v*"]})},
            ANOTHER_TRIGGER,
            id="a trigger on a tag",
        ),
        pytest.param({"change": a_rule_every_night}, ANOTHER_TRIGGER, id="a rule that starts the pipeline"),
        pytest.param({"change": a_schedule_every_night}, ANOTHER_TRIGGER, id="a schedule that starts the pipeline"),
        pytest.param(
            {"change": in_another_stack(a_rule_every_night)},
            ANOTHER_TRIGGER,
            id="a rule of another stack that starts the pipeline",
        ),
        pytest.param(
            {"change": in_another_stack(a_schedule_every_night)},
            ANOTHER_TRIGGER,
            id="a schedule of another stack that starts the pipeline",
        ),
        pytest.param(
            {"stack_with_an_asset": BOUNDARY, "change": a_deletion_in_the_asset_stage},
            NOT_CODEBUILD,
            id="an action of the asset stage that is not a CodeBuild action",
        ),
        pytest.param({"boundary": "another-boundary"}, NO_BOUNDARY, id="a boundary of another name"),
        pytest.param(
            {"change": a_synth_role_that_reads("ssm:GetParameter", "ssm", "parameter", "rhi/other")},
            READS_MORE,
            id="a synth role that reads another parameter",
        ),
        pytest.param(
            {"change": a_synth_role_that_reads("secretsmanager:GetSecretValue", "secretsmanager", "secret", "rhi-*")},
            READS_MORE,
            id="a synth role that reads a secret",
        ),
    ],
)
def test_each_rule_refuses_its_breach(cdk: ModuleType, tmp_path: Path, changes: dict[str, Any], expected: str) -> None:
    assert refused(built(cdk, tmp_path / "kept")) == set()
    assert refused(built(cdk, tmp_path / "breached", **changes)) == {expected}


def test_the_reporter_s_role_is_the_one_held(templates: dict[str, dict[str, Any]]) -> None:
    # The rule above holds a role only once it finds it: the app's reporter is found.
    found = [
        role
        for template in templates.values()
        if resources({"": template}, "AWS::CodePipeline::Pipeline")
        for _, role in reporter_roles(template)
    ]
    assert len(found) == 1 and found[0] is not None
    # And so is the bucket whose marks it may list, the pipeline's artifact bucket: the role holds
    # that listing, under its condition.
    ((template, function, role),) = [
        (template, function, role)
        for template in templates.values()
        if resources({"": template}, "AWS::CodePipeline::Pipeline")
        for function, role in reporter_roles(template)
    ]
    (bucket,) = reporter_resources(template, function)[MARKS]
    assert role is not None
    listings = [s for s in statements_of(template, role) or [] if "s3:ListBucket" in as_list(s.get("Action"))]
    assert [(bucket.fullmatch(arn_text(s["Resource"]) or "") is not None, s["Condition"]) for s in listings] == [
        (True, LISTS_THE_MARKS)
    ]


def the_secret(name: str) -> Names:
    def arn(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        colon = cdk.ArnFormat.COLON_RESOURCE_NAME
        return stack.format_arn(service="secretsmanager", resource="secret", resource_name=name, arn_format=colon)

    return arn


def the_stack(name: str) -> Names:
    def arn(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        return stack.format_arn(service="cloudformation", resource="stack", resource_name=f"{name}/*")

    return arn


def the_pipeline(_cdk: ModuleType, _stack: Any, pipeline: Any) -> str:
    return pipeline.pipeline_arn


def the_artifacts(_cdk: ModuleType, _stack: Any, pipeline: Any) -> str:
    return pipeline.artifact_bucket.arn_for_objects("*")


def another_pipeline(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return stack.format_arn(service="codepipeline", resource="Another")


def the_bucket(_cdk: ModuleType, _stack: Any, pipeline: Any) -> str:
    """The pipeline's artifact bucket itself, which a listing names."""
    return pipeline.artifact_bucket.bucket_arn


def another_bucket(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return cdk.aws_s3.Bucket(stack, "Another").arn_for_objects("*")


def another_bucket_itself(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return cdk.aws_s3.Bucket(stack, "Another").bucket_arn


def every_resource(_cdk: ModuleType, _stack: Any, _pipeline: Any) -> str:
    return "*"


def the_topic(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    """The reporter's own topic, the one its function names, which `a_reporter` creates first."""
    return stack.node.find_child("ReporterTopic").topic_arn


def another_topic(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return cdk.aws_sns.Topic(stack, "AnotherTopic").topic_arn


# The narrow role: each action of `REPORTER_READS` on what it reads, under its condition when it
# has one. The stage of `built` deploys the stack `Rhi-Endpoint`.
NARROW: list[tuple[list[str], Names, dict[str, Any] | None]] = [
    (["secretsmanager:GetSecretValue"], the_secret(f"{REPORTER_SECRET}-??????"), None),
    (
        [
            "codepipeline:GetPipelineExecution",
            "codepipeline:GetPipelineState",
            "codepipeline:ListActionExecutions",
            "codepipeline:ListPipelineExecutions",
        ],
        the_pipeline,
        None,
    ),
    (["cloudformation:DescribeStackEvents"], the_stack("Rhi-Endpoint"), None),
    (["s3:GetObject"], the_artifacts, None),
    (["s3:ListBucket"], the_bucket, LISTS_THE_MARKS),
    (["sns:Publish"], the_topic, None),
]


def a_reporter(
    more: tuple[str, Names] | None = None, *, managed: bool = False, condition: dict[str, Any] | None = None
) -> Change:
    """A rule on the pipeline's state that invokes a function, told its own topic, whose role
    holds the narrow statements, writes its own log group and, when asked, one more statement,
    under `condition` when one is given, or the AWS managed policy for a function's logs."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        iam, lambda_ = cdk.aws_iam, cdk.aws_lambda
        topic = cdk.aws_sns.Topic(stack, "ReporterTopic")
        logs = cdk.aws_logs.LogGroup(stack, "ReporterLogs")
        role = iam.Role(stack, "ReporterRole", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        statements = [(["logs:CreateLogStream", "logs:PutLogEvents"], logs.log_group_arn, None)]
        statements += [(actions, arn(cdk, stack, pipeline), held) for actions, arn, held in NARROW]
        if more is not None:
            statements.append(([more[0]], more[1](cdk, stack, pipeline), condition))
        for actions, resource, held in statements:
            role.add_to_policy(iam.PolicyStatement(actions=actions, resources=[resource], conditions=held))
        if managed:
            role.add_managed_policy(
                iam.ManagedPolicy.from_aws_managed_policy_name("service-role/AWSLambdaBasicExecutionRole")
            )
        function = lambda_.Function(
            stack,
            "Reporter",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.handler",
            code=lambda_.Code.from_inline("def handler(event, context):\n    pass\n"),
            role=role,
            log_group=logs,
            environment={REPORTER_TOPIC: topic.topic_arn},
        )
        pattern = cdk.aws_events.EventPattern(source=["aws.codepipeline"], resources=[pipeline.pipeline_arn])
        targets = [cdk.aws_events_targets.LambdaFunction(function)]
        cdk.aws_events.Rule(stack, "OnTheState", event_pattern=pattern, targets=targets)

    return change


def test_keeps_a_reporter_with_the_narrow_role(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path, change=a_reporter())
    assert [role for template in templates.values() for _, role in reporter_roles(template)] != []
    assert breaches(templates) == []


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            a_reporter(("secretsmanager:GetSecretValue", the_secret("rhi/other-??????"))), id="another secret"
        ),
        pytest.param(a_reporter(("secretsmanager:*", the_secret(f"{REPORTER_SECRET}-??????"))), id="a wildcard action"),
        pytest.param(a_reporter(("s3:GetObject", another_bucket)), id="another bucket"),
        pytest.param(
            a_reporter(("codepipeline:ListPipelineExecutions", another_pipeline)),
            id="another pipeline's executions",
        ),
        pytest.param(a_reporter(("cloudformation:DescribeStackEvents", every_resource)), id="every resource"),
        pytest.param(
            a_reporter(("cloudformation:DescribeStackEvents", the_stack("Unrelated"))),
            id="a stack the pipeline does not deploy",
        ),
        pytest.param(a_reporter(("codepipeline:StartPipelineExecution", the_pipeline)), id="another action"),
        pytest.param(a_reporter(managed=True), id="a managed policy the template does not hold"),
        pytest.param(a_reporter(("sns:Publish", another_topic)), id="publishing to another topic"),
        pytest.param(a_reporter(("sns:Publish", every_resource)), id="publishing to every topic"),
        pytest.param(a_reporter(("sns:*", the_topic)), id="every action on its own topic"),
        pytest.param(a_reporter(("s3:ListBucket", the_bucket)), id="a listing of the whole artifact bucket"),
        pytest.param(
            a_reporter(("s3:ListBucket", the_bucket), condition={"StringLike": {"s3:prefix": "*"}}),
            id="a listing under another prefix",
        ),
        pytest.param(
            a_reporter(("s3:ListBucket", another_bucket_itself), condition=LISTS_THE_MARKS),
            id="a listing of another bucket",
        ),
        pytest.param(a_reporter(("s3:PutObject", the_artifacts)), id="a write to the artifact bucket"),
    ],
)
def test_refuses_a_reporter_that_may_do_more(cdk: ModuleType, tmp_path: Path, change: Change) -> None:
    assert refused(built(cdk, tmp_path / "kept", change=a_reporter())) == set()
    assert refused(built(cdk, tmp_path / "breached", change=change)) == {REPORTS_MORE}


def test_the_verification_s_role_is_the_one_held(templates: dict[str, dict[str, Any]]) -> None:
    # The rule holds a role only once it finds it: the app's verification is found, with its role,
    # and so are the workspace and the release parameters of the stage it verifies.
    (found,) = [found for template in templates.values() for found in verifications(template)]
    actions, pipeline, project, role = found
    assert role is not None
    allowed, tags = verification_resources(templates, actions, pipeline, project)
    assert tags == {"Rhi"} and allowed["parameters"] and allowed["verification"]
    # And so is the heartbeats table it is told of, the one table its role may query: the pools
    # stack's, by the logical ID recorded for it, and no other action of DynamoDB.
    recorded = json.loads((Path(__file__).resolve().parent / "stateful_logical_ids.json").read_text(encoding="utf-8"))
    (table,) = heartbeat_tables(templates, actions)
    assert table in {f"{stack}-{logical_id}-*" for stack, ids in recorded.items() for logical_id in ids}
    (template,) = [template for template in templates.values() if role in template["Resources"]]
    on_tables = [
        statement
        for statement in statements_of(template, role) or []
        if any(str(action).lower().startswith("dynamodb:") for action in as_list(statement.get("Action")))
    ]
    (heartbeats,) = allowed["heartbeats"]
    (query,) = [statement for statement in on_tables if statement["Action"] == "dynamodb:Query"]
    assert heartbeats.fullmatch(arn_text(query["Resource"]) or "")
    # And so is the stage's pool-state table, by the logical ID recorded for it: its role reads
    # that one stack's resources, and reads and writes that one table's items under the condition
    # that names the partition keys of the two pools it books, the mock pool's and the coursework
    # pool's, and nothing else of CloudFormation or DynamoDB.
    ((stack, logical_id),) = stage_pool_state(templates, actions)
    assert logical_id in recorded[stack]
    ((stacks,), (pool_state,)) = allowed["pools stack"], allowed["pool-state"]
    (items,) = [statement for statement in on_tables if statement is not query]
    assert sorted(items["Action"]) == ["dynamodb:GetItem", "dynamodb:PutItem"]
    assert pool_state.fullmatch(arn_text(items["Resource"]) or "") and items["Condition"] == OF_THE_BOOKED_POOLS
    (describe,) = [
        statement
        for statement in statements_of(template, role) or []
        if any(str(action).lower().startswith("cloudformation:") for action in as_list(statement.get("Action")))
    ]
    assert describe["Action"] == "cloudformation:DescribeStackResource"
    assert stacks.fullmatch(arn_text(describe["Resource"]) or "")
    # And, for the decision on the coursework pool, the listing of the executions of the pipeline
    # it is in and nothing else of CodePipeline, one action of SSM, and nothing of Auto Scaling.
    (own,) = allowed["own pipeline"]

    def of(service: str) -> list[tuple[Any, str]]:
        return [
            (s["Action"], arn_text(s["Resource"]) or "")
            for s in statements_of(template, role) or []
            if any(str(action).lower().startswith(f"{service}:") for action in as_list(s.get("Action")))
        ]

    assert of("autoscaling") == []
    assert {action for held, _ in of("ssm") for action in as_list(held)} == {"ssm:GetParameter"}
    ((action, resource),) = of("codepipeline")
    assert action == "codepipeline:ListPipelineExecutions" and own.fullmatch(resource)


def the_workspaces(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return stack.format_arn(service="aps", resource="workspace", resource_name="*")


def the_parameter(name: str) -> Names:
    def arn(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        return stack.format_arn(service="ssm", resource="parameter", resource_name=name)

    return arn


def the_table(name: str) -> Names:
    def arn(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        return stack.format_arn(service="dynamodb", resource="table", resource_name=name)

    return arn


def under(prefix: str, bucket: Names | None = None) -> Names:
    """The objects under a prefix of the pipeline's artifact bucket, or of the bucket `bucket` makes."""

    def arn(cdk: ModuleType, stack: Any, pipeline: Any) -> str:
        if bucket is None:
            return pipeline.artifact_bucket.arn_for_objects(f"{prefix}/*")
        return bucket(cdk, stack, pipeline).removesuffix("*") + f"{prefix}/*"

    return arn


def tagged(stage: str) -> dict[str, Any]:
    """The condition that admits a workspace by the name of its stage."""
    return {"StringEquals": {f"aws:ResourceTag/{STAGE_TAG}": stage}}


def the_pool_state(suffix: str = "-*") -> Names:
    """The pool-state table of the stage of `built`, by the name CloudFormation gives it, with
    `suffix` after its logical ID."""

    def arn(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        endpoint = stack.node.find_child("Rhi").node.find_child("Endpoint")
        table = endpoint.node.find_child(POOL_STATE).node.default_child
        name = f"Rhi-Endpoint-{endpoint.resolve(table.logical_id)}{suffix}"
        return stack.format_arn(service="dynamodb", resource="table", resource_name=name)

    return arn


def of_pool(*pools: str, operator: str = "ForAllValues:StringEquals") -> dict[str, Any]:
    """The condition that admits an item of a table by its partition key, the name of one of `pools`."""
    return {operator: {"dynamodb:LeadingKeys": list(pools)}}


# One more statement of a verification's role: its action, what it names and its condition.
More = tuple[str, "Names", "dict[str, Any] | None"]
# The heartbeats table of the stage of `built`, as CloudFormation names it: the stage deploys the
# stack `Rhi-Endpoint`, which holds the table under the logical ID `Heartbeats`.
HEARTBEATS = "Rhi-Endpoint-Heartbeats-*"
# The narrow role: what the verification of the stage of `built` reads and writes. Of the
# pool-state table, the items of the pools it books: one statement names one of them, one both.
VERIFIES: list[More] = [
    ("secretsmanager:GetSecretValue", the_secret(f"{CANARY_SECRET}-??????"), None),
    ("aps:QueryMetrics", the_workspaces, tagged("Rhi")),
    ("ssm:GetParameter", the_parameter("rhi/pools/mock/release"), None),
    ("dynamodb:Query", the_table(HEARTBEATS), None),
    ("cloudformation:DescribeStackResource", the_stack("Rhi-Endpoint"), None),
    ("dynamodb:GetItem", the_pool_state(), of_pool(MOCK_POOL)),
    ("dynamodb:PutItem", the_pool_state(), of_pool(MOCK_POOL, COURSEWORK_POOL)),
    ("s3:PutObject", under(VERIFICATION_PREFIX), None),
    ("codepipeline:ListPipelineExecutions", the_pipeline, None),
]


def a_verification(more: More | None = None, *, managed: bool = False, elsewhere: bool = False) -> Change:
    """Gives the role of the verification of `built` the narrow statements and, when asked, one
    more statement, an AWS managed policy, or, in a stack the pipeline does not deploy, a second
    workspace that carries the stage's tag."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        iam = cdk.aws_iam
        (project,) = [
            node
            for node in stack.node.find_all()
            if isinstance(node, cdk.aws_codebuild.Project) and f"/Rhi/{VERIFY_ACTION}" in node.node.path
        ]
        for action, arn, condition in [*VERIFIES, *([more] if more is not None else [])]:
            statement = iam.PolicyStatement(
                actions=[action], resources=[arn(cdk, stack, pipeline)], conditions=condition
            )
            project.role.add_to_principal_policy(statement)
        if managed:
            # The one managed policy the rules on the reporter's secret know: only this rule refuses it.
            project.role.add_managed_policy(
                iam.ManagedPolicy.from_aws_managed_policy_name("service-role/AWSLambdaBasicExecutionRole")
            )
        if elsewhere:
            other = cdk.Stack(stack.node.scope, "Elsewhere")
            cdk.aws_aps.CfnWorkspace(other, "Workspace", tags=[cdk.CfnTag(key=STAGE_TAG, value="Rhi")])

    return change


def test_keeps_a_verification_with_the_narrow_role(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path, verification=True, change=a_verification())
    ((_, _, _, role),) = [found for template in templates.values() for found in verifications(template)]
    assert role is not None
    assert breaches(templates) == []


# A verification that may write to every resource: the model bucket's objects are among them, and
# only the copy step's role may write those, so this one is refused under that rule as well.
ON_EVERY_RESOURCE = a_verification(("s3:PutObject", every_resource, None))


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            a_verification(("secretsmanager:GetSecretValue", the_secret("rhi/other-??????"), None)),
            id="another secret",
        ),
        pytest.param(
            a_verification(("secretsmanager:*", the_secret(f"{CANARY_SECRET}-??????"), None)),
            id="every action on the canary's secret",
        ),
        pytest.param(a_verification(("aps:QueryMetrics", the_workspaces, None)), id="every workspace"),
        pytest.param(
            a_verification(("aps:QueryMetrics", the_workspaces, tagged("Other"))),
            id="the workspace of another stage",
        ),
        pytest.param(
            a_verification(("aps:QueryMetrics", the_workspaces, {"StringLike": tagged("Rhi")["StringEquals"]})),
            id="workspaces under another condition",
        ),
        pytest.param(
            a_verification(elsewhere=True), id="a second workspace of the stage's tag, in a stack it does not deploy"
        ),
        pytest.param(a_verification(("aps:RemoteWrite", the_workspaces, tagged("Rhi"))), id="a write to the workspace"),
        pytest.param(
            a_verification(("ssm:GetParameter", the_parameter("rhi/pools/*/release"), None)),
            id="every pool's release parameter",
        ),
        pytest.param(
            a_verification(("ssm:GetParameter", the_parameter("rhi/pools/other/release"), None)),
            id="the release parameter of a pool the stage does not deploy",
        ),
        pytest.param(
            a_verification(("ssm:GetParameter", the_parameter("rhi/config/domain"), None)), id="another parameter"
        ),
        pytest.param(
            a_verification(("dynamodb:Query", the_table("Rhi-Endpoint-Other-*"), None)),
            id="another table of the stage",
        ),
        pytest.param(
            a_verification(("dynamodb:Query", the_table("Rhi-Endpoint-Heartbeats*"), None)),
            id="every table whose logical ID starts as the heartbeats table's",
        ),
        pytest.param(a_verification(("dynamodb:Query", the_table("*"), None)), id="every table"),
        pytest.param(
            a_verification(("dynamodb:Scan", the_table(HEARTBEATS), None)), id="a scan of the heartbeats table"
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_table(HEARTBEATS), None)), id="a write to the heartbeats table"
        ),
        pytest.param(
            a_verification(("dynamodb:Query", the_table(f"{HEARTBEATS}/index/*"), None)),
            id="the indexes of the heartbeats table",
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_pool_state(), of_pool("other-1"))),
            id="a write of a third pool's items",
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_pool_state(), None)), id="a write that names no partition key"
        ),
        pytest.param(
            a_verification(("dynamodb:GetItem", the_pool_state(), of_pool("other-1"))),
            id="a read of a third pool's items",
        ),
        pytest.param(
            a_verification(("dynamodb:GetItem", the_pool_state(), None)), id="a read that names no partition key"
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_pool_state(), of_pool(MOCK_POOL, COURSEWORK_POOL, "other-1"))),
            id="a write of the items of the two pools and of a third",
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_pool_state(), of_pool())),
            id="a write whose condition names no pool",
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_pool_state(), of_pool("*"))),
            id="a write whose partition key is a wildcard",
        ),
        pytest.param(
            a_verification(
                ("dynamodb:PutItem", the_pool_state(), of_pool(MOCK_POOL, operator="ForAllValues:StringLike"))
            ),
            id="a write of the mock pool's items under another operator",
        ),
        pytest.param(
            a_verification(
                ("dynamodb:PutItem", the_pool_state(), {"StringEquals": {"aws:RequestedRegion": "eu-west-1"}})
            ),
            id="a write under a condition on another key",
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_table("Rhi-Endpoint-Other-*"), of_pool(MOCK_POOL))),
            id="a write of the mock pool's items of another table",
        ),
        pytest.param(
            a_verification(("dynamodb:GetItem", the_table(HEARTBEATS), of_pool(MOCK_POOL))),
            id="a read of the mock pool's items of the heartbeats table",
        ),
        pytest.param(
            a_verification(("dynamodb:PutItem", the_pool_state("*"), of_pool(MOCK_POOL))),
            id="a write to every table whose name starts as the pool-state table's",
        ),
        pytest.param(
            a_verification(("dynamodb:DeleteItem", the_pool_state(), of_pool(MOCK_POOL))),
            id="another action on the mock pool's items",
        ),
        pytest.param(
            a_verification(("dynamodb:Query", the_pool_state(), of_pool(MOCK_POOL))),
            id="a query of the pool-state table",
        ),
        pytest.param(
            a_verification(("cloudformation:DescribeStackResource", the_stack("Rhi-Other"), None)),
            id="the resources of another stack",
        ),
        pytest.param(
            a_verification(("cloudformation:DescribeStackResource", every_resource, None)),
            id="the resources of every stack",
        ),
        pytest.param(
            a_verification(("cloudformation:DescribeStacks", the_stack("Rhi-Endpoint"), None)),
            id="another action on the pools stack",
        ),
        pytest.param(a_verification(("s3:PutObject", the_artifacts, None)), id="a write outside verification/"),
        pytest.param(
            a_verification(("s3:PutObject", under(VERIFICATION_PREFIX, another_bucket), None)),
            id="a write under verification/ of another bucket",
        ),
        pytest.param(
            a_verification(("s3:DeleteObject", under(VERIFICATION_PREFIX), None)),
            id="another action under verification/",
        ),
        pytest.param(ON_EVERY_RESOURCE, id="every resource"),
        pytest.param(
            a_verification(("autoscaling:DescribeInstanceRefreshes", every_resource, None)),
            id="the describing of instance refreshes",
        ),
        pytest.param(
            a_verification(("autoscaling:DescribeAutoScalingGroups", every_resource, None)),
            id="the describing of groups",
        ),
        pytest.param(
            a_verification(("ssm:GetParameterHistory", the_parameter("rhi/pools/mock/release"), None)),
            id="the history of a release parameter",
        ),
        pytest.param(
            a_verification(("autoscaling:UpdateAutoScalingGroup", every_resource, None)),
            id="a change of a group",
        ),
        pytest.param(
            a_verification(("autoscaling:StartInstanceRefresh", every_resource, None)),
            id="the start of a refresh",
        ),
        pytest.param(
            a_verification(("codepipeline:ListPipelineExecutions", another_pipeline, None)),
            id="the executions of another pipeline",
        ),
        pytest.param(
            a_verification(("codepipeline:ListPipelineExecutions", every_resource, None)),
            id="the executions of every pipeline",
        ),
        pytest.param(
            a_verification(("codepipeline:StartPipelineExecution", the_pipeline, None)),
            id="another action on the pipeline",
        ),
        pytest.param(a_verification(managed=True), id="a managed policy the template does not hold"),
    ],
)
def test_refuses_a_verification_that_may_do_more(cdk: ModuleType, tmp_path: Path, change: Change) -> None:
    assert refused(built(cdk, tmp_path / "kept", verification=True, change=a_verification())) == set()
    also = {WRITES_WEIGHTS} if change is ON_EVERY_RESOURCE else set()
    assert refused(built(cdk, tmp_path / "breached", verification=True, change=change)) == {VERIFIES_MORE} | also


def test_refuses_a_verification_that_writes_to_every_resource(cdk: ModuleType, tmp_path: Path) -> None:
    # Every resource holds the model bucket's objects too, which only the copy step's role may write.
    change = a_verification(("s3:PutObject", every_resource, None))
    assert refused(built(cdk, tmp_path, verification=True, change=change)) == {VERIFIES_MORE, WRITES_WEIGHTS}


def test_the_hold_s_role_is_the_one_held(templates: dict[str, dict[str, Any]]) -> None:
    # The rule holds a role only once it finds it: the app's hold is found, with its role, and so are
    # the stage's pool-state table and its hosts table, each by the logical ID recorded for it.
    (found,) = [found for template in templates.values() for found in holds(template)]
    actions, pipeline, project, role = found
    assert role is not None
    recorded = json.loads((Path(__file__).resolve().parent / "stateful_logical_ids.json").read_text(encoding="utf-8"))
    ((stack, logical_id),) = stage_pool_state(templates, actions)
    assert logical_id in recorded[stack]
    ((hosts, hosts_id),) = stage_hosts_table(templates, actions)
    assert hosts_id in recorded[hosts]
    # Its role reads those two stacks' resources, the one table's items and the other table whole,
    # and nothing else of CloudFormation or DynamoDB.
    allowed = hold_resources(templates, actions, pipeline, project)
    (template,) = [template for template in templates.values() if role in template["Resources"]]

    def of(service: str) -> list[tuple[Any, str]]:
        """Each action of the service the role is allowed, with each resource it is allowed on."""
        return [
            (action, arn_text(resource) or "")
            for s in statements_of(template, role) or []
            for action in as_list(s.get("Action"))
            if str(action).lower().startswith(f"{service}:")
            for resource in as_list(s.get("Resource"))
        ]

    stacks, (tables,), (scanned,) = allowed["stage stacks"], allowed["pool-state"], allowed["hosts table"]
    assert len(stacks) == 2
    described = of("cloudformation")
    assert [action for action, _ in described] == ["cloudformation:DescribeStackResource"] * 2
    assert sorted(next(i for i, shape in enumerate(stacks) if shape.fullmatch(r)) for _, r in described) == [0, 1]
    read = of("dynamodb")
    assert sorted(action for action, _ in read) == ["dynamodb:GetItem", "dynamodb:Scan"]
    assert tables.fullmatch(dict(read)["dynamodb:GetItem"]) and scanned.fullmatch(dict(read)["dynamodb:Scan"])


def the_hosts_table(suffix: str = "-*") -> Names:
    """The hosts table of the stage of `built`, by the name CloudFormation gives it, with `suffix`
    after its logical ID."""

    def arn(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        hosts = stack.node.find_child("Rhi").node.find_child("Hosts")
        table = hosts.node.find_child(HOSTS_TABLE).node.default_child
        name = f"Rhi-Hosts-{hosts.resolve(table.logical_id)}{suffix}"
        return stack.format_arn(service="dynamodb", resource="table", resource_name=name)

    return arn


# The narrow role: what the hold of the stage of `built` reads.
HOLDS: list[tuple[str, Names]] = [
    ("cloudformation:DescribeStackResource", the_stack("Rhi-Endpoint")),
    ("dynamodb:GetItem", the_pool_state()),
    ("cloudformation:DescribeStackResource", the_stack("Rhi-Hosts")),
    ("dynamodb:Scan", the_hosts_table()),
]


def a_hold(more: tuple[str, Names] | None = None) -> Change:
    """Gives the role of the hold of `built` the narrow statements and, when asked, one more."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        (project,) = [
            node
            for node in stack.node.find_all()
            if isinstance(node, cdk.aws_codebuild.Project) and f"/Rhi/{HOLD_ACTION}" in node.node.path
        ]
        for action, arn in [*HOLDS, *([more] if more is not None else [])]:
            project.role.add_to_principal_policy(
                cdk.aws_iam.PolicyStatement(actions=[action], resources=[arn(cdk, stack, pipeline)])
            )

    return change


def test_keeps_a_hold_with_the_narrow_role(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path, hold=True, change=a_hold())
    ((_, _, _, role),) = [found for template in templates.values() for found in holds(template)]
    assert role is not None
    assert breaches(templates) == []


@pytest.mark.parametrize(
    "more",
    [
        pytest.param(("cloudformation:DescribeStackResource", the_stack("Rhi-Other")), id="another stack"),
        pytest.param(("cloudformation:DescribeStackResource", every_resource), id="every stack"),
        pytest.param(("cloudformation:DescribeStacks", the_stack("Rhi-Endpoint")), id="another action on the stack"),
        pytest.param(("dynamodb:GetItem", the_table("Rhi-Endpoint-Other-*")), id="another table"),
        pytest.param(("dynamodb:GetItem", the_pool_state("*")), id="every table whose name starts as the table's"),
        pytest.param(("dynamodb:PutItem", the_pool_state()), id="a write to the table"),
        pytest.param(("dynamodb:Scan", the_pool_state()), id="a scan of the table"),
        pytest.param(("dynamodb:Scan", the_table("Rhi-Endpoint-Other-*")), id="a scan of another table"),
        pytest.param(
            ("dynamodb:Scan", the_hosts_table("*")), id="a scan of every table whose name starts as the hosts table's"
        ),
        pytest.param(("dynamodb:PutItem", the_hosts_table()), id="a write to the hosts table"),
        pytest.param(("dynamodb:DeleteItem", the_hosts_table()), id="a deletion from the hosts table"),
        pytest.param(("dynamodb:GetItem", the_hosts_table()), id="an item of the hosts table"),
        pytest.param(
            ("cloudformation:DescribeStacks", the_stack("Rhi-Hosts")), id="another action on the hosts stack"
        ),
        pytest.param(("secretsmanager:GetSecretValue", the_secret(f"{CANARY_SECRET}-??????")), id="a secret"),
    ],
)
def test_refuses_a_hold_that_may_do_more(cdk: ModuleType, tmp_path: Path, more: tuple[str, Names]) -> None:
    assert refused(built(cdk, tmp_path / "kept", hold=True, change=a_hold())) == set()
    assert refused(built(cdk, tmp_path / "breached", hold=True, change=a_hold(more))) == {HOLDS_MORE}


def a_role(
    *, measures: bool = False, reads: Names | None = None, action: str = "secretsmanager:GetSecretValue"
) -> Change:
    """A job's role in the pipeline's stack, given the grant of `rhi.pipeline.reporter` when it
    measures, and allowed `action` on what `reads` names when asked."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        from rhi.pipeline import reporter

        role = cdk.aws_iam.Role(stack, "Job", assumed_by=cdk.aws_iam.ServicePrincipal("codebuild.amazonaws.com"))
        if measures:
            reporter.measuring_job(role, {})
        if reads is not None:
            statement = cdk.aws_iam.PolicyStatement(actions=[action], resources=[reads(cdk, stack, pipeline)])
            role.add_to_policy(statement)

    return change


def test_keeps_a_job_given_the_measurement_grant(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path, change=a_role(measures=True))
    _, role, _, template = next(found for found in resources(templates, "AWS::IAM::Role") if found[1].startswith("Job"))
    statements = statements_of(template, role)
    assert statements is not None and any(reaches(s, PUTS_EVENTS, BUS_ARN) for s in statements)
    assert not may(template, role, SECRET_READS, SECRET_ARN)
    assert breaches(templates) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(a_role(reads=the_secret(f"{REPORTER_SECRET}-??????")), {SECRET_ELSEWHERE}, id="by its name"),
        pytest.param(a_role(reads=the_secret(f"{REPORTER_SECRET}-GhIjKl")), {SECRET_ELSEWHERE}, id="by its full name"),
        pytest.param(a_role(reads=every_resource), {SECRET_ELSEWHERE}, id="on every resource"),
        pytest.param(
            a_role(reads=the_secret("rhi/*"), action="secretsmanager:*"), {SECRET_ELSEWHERE}, id="by wildcards"
        ),
        pytest.param(
            a_role(measures=True, reads=the_secret(f"{REPORTER_SECRET}-??????")),
            {SECRET_ELSEWHERE, MEASURES_AND_READS},
            id="by a job given the measurement grant",
        ),
        pytest.param(
            a_role(measures=True, reads=the_secret(f"{REPORTER_SECRET}-GhIjKl")),
            {SECRET_ELSEWHERE, MEASURES_AND_READS},
            id="by its full name, by a job given the measurement grant",
        ),
    ],
)
def test_refuses_another_role_that_reads_the_reporter_s_secret(
    cdk: ModuleType, tmp_path: Path, change: Change, expected: set[str]
) -> None:
    assert refused(built(cdk, tmp_path / "kept", change=a_role(reads=the_secret("rhi/other-??????")))) == set()
    assert refused(built(cdk, tmp_path / "breached", change=change)) == expected


def test_refuses_a_reporter_that_also_puts_measurements(cdk: ModuleType, tmp_path: Path) -> None:
    def the_bus(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        return stack.format_arn(service="events", resource="event-bus", resource_name=MEASUREMENT_BUS)

    templates = built(cdk, tmp_path, change=a_reporter(("events:PutEvents", the_bus)))
    assert refused(templates) == {REPORTS_MORE, MEASURES_AND_READS}


def the_models(objects: str | None = "*") -> Names:
    """The objects of the model bucket of the deploying account and region that a pattern names,
    the bucket by its fixed name; or, with no pattern, the bucket itself."""

    def arn(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
        bucket = f"{MODEL_BUCKET}-{stack.account}-{stack.region}"
        resource = bucket if objects is None else f"{bucket}/{objects}"
        return stack.format_arn(service="s3", region="", account="", resource=resource)

    return arn


def a_bucket_named_as_the_models(cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    """The objects of a bucket of the template that carries the model bucket's name, by a reference
    to the bucket, as a grant of the stack that creates the model bucket would name them."""
    bucket = cdk.aws_s3.Bucket(stack, "Models", bucket_name=f"{MODEL_BUCKET}-{stack.account}-{stack.region}")
    return bucket.arn_for_objects("*")


# The step that copies the weights, as `built` adds a step, and what its role holds of the model bucket.
COPY: tuple[str, list[str]] = (COPY_ACTION, ["true"])
COPIES: list[tuple[list[str], Names]] = [
    (["s3:ListBucket"], the_models(None)),
    (["s3:PutObject", "s3:DeleteObject"], the_models()),
]


def a_copy(then: Change | None = None) -> Change:
    """Gives the role of the step `CopyWeights` of `built` what it holds of the model bucket, then
    makes the change `then`, when there is one."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        (project,) = [
            node
            for node in stack.node.find_all()
            if isinstance(node, cdk.aws_codebuild.Project) and f"/Rhi/{COPY_ACTION}" in node.node.path
        ]
        for actions, arn in COPIES:
            statement = cdk.aws_iam.PolicyStatement(actions=actions, resources=[arn(cdk, stack, pipeline)])
            project.role.add_to_principal_policy(statement)
        if then is not None:
            then(cdk, stack, pipeline)

    return change


def test_the_copy_step_s_role_is_the_one_held(templates: dict[str, dict[str, Any]]) -> None:
    # The rule leaves out a role only once it finds it: the app's copy step is found, with a role
    # that the rule reads as writing to the model bucket.
    ((template, role),) = [(template, role) for template in templates.values() for role in copy_roles(template)]
    assert writes_weights(template, role)
    # And the bucket the rule guards is the app's: the one bucket of the stage whose name starts as
    # the rule's, which a reference to it in its own template is read as naming.
    ((held, bucket),) = [
        (held, logical_id)
        for _, logical_id, properties, held in resources(templates, "AWS::S3::Bucket")
        if (arn_text(properties.get("BucketName")) or "").startswith(f"{MODEL_BUCKET}-")
    ]
    objects = PSEUDO_FIELD.sub(FIELD, with_its_buckets_named(f"${{{bucket}.Arn}}/*", held))
    assert overlaps(MODEL_OBJECT_ARN, objects)


def test_keeps_the_copy_step_as_the_model_bucket_s_one_writer(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path / "copies", step=COPY, change=a_copy())
    ((template, role),) = [(template, role) for template in templates.values() for role in copy_roles(template)]
    assert writes_weights(template, role)
    assert breaches(templates) == []

    # Another role may read the bucket's objects, as a GPU pool's instances do, and write to
    # another bucket, one of its own template that CloudFormation names.
    reads = a_role(reads=the_models(), action="s3:GetObject")
    assert breaches(built(cdk, tmp_path / "reads", step=COPY, change=a_copy(reads))) == []
    elsewhere = a_role(reads=another_bucket, action="s3:PutObject")
    assert breaches(built(cdk, tmp_path / "elsewhere", step=COPY, change=a_copy(elsewhere))) == []


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(a_role(reads=the_models(), action="s3:PutObject"), id="by the bucket's name"),
        pytest.param(
            a_role(reads=the_models("coursework/*"), action="s3:DeleteObject"), id="a deletion under one pool's prefix"
        ),
        pytest.param(a_role(reads=every_resource, action="s3:PutObject"), id="on every resource"),
        pytest.param(a_role(reads=the_models(), action="s3:*"), id="by a wildcard action"),
        pytest.param(
            a_role(reads=a_bucket_named_as_the_models, action="s3:PutObject"),
            id="by a reference to a bucket of the model bucket's name",
        ),
    ],
)
def test_refuses_another_role_that_writes_to_the_model_bucket(cdk: ModuleType, tmp_path: Path, change: Change) -> None:
    assert refused(built(cdk, tmp_path / "breached", step=COPY, change=a_copy(change))) == {WRITES_WEIGHTS}
    # With no copy step, the bucket has no writer at all: the same role is refused.
    assert refused(built(cdk, tmp_path / "alone", change=change)) == {WRITES_WEIGHTS}


def test_the_promotion_job_s_role_is_the_one_held(templates: dict[str, dict[str, Any]]) -> None:
    # The rules leave out a role only once they find it: the app's promotion job is found, in the
    # pipeline's template, with a role the rules read as writing an image parameter and starting an
    # instance.
    ((template, role),) = [(template, role) for template in templates.values() for _, role in promotions(template)]
    assert role is not None
    assert may(template, role, PARAMETER_WRITES, IMAGE_PARAMETER_ARN)
    assert may(template, role, INSTANCE_STARTS, INSTANCE_ARN)


def the_launch_templates(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return stack.format_arn(service="ec2", resource="launch-template", resource_name="*")


def the_instances(_cdk: ModuleType, stack: Any, _pipeline: Any) -> str:
    return stack.format_arn(service="ec2", resource="instance", resource_name="*")


# What the promotion job's role holds of the image parameters and of a start, in `a_promotion`.
PROMOTES: list[tuple[list[str], Names]] = [
    (["ssm:PutParameter"], the_parameter("rhi/images/*")),
    (["ec2:RunInstances"], the_launch_templates),
    (["ec2:RunInstances"], the_instances),
]


def a_promotion(then: Change | None = None) -> Change:
    """Adds to the pipeline's stack the promotion job, a project of its name whose role writes the
    image parameters and starts an instance, then makes the change `then`, when there is one."""

    def change(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
        iam, codebuild = cdk.aws_iam, cdk.aws_codebuild
        role = iam.Role(stack, "PromotionRole", assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"))
        for actions, arn in PROMOTES:
            role.add_to_policy(iam.PolicyStatement(actions=actions, resources=[arn(cdk, stack, pipeline)]))
        spec = codebuild.BuildSpec.from_object({"version": "0.2", "phases": {"build": {"commands": ["true"]}}})
        codebuild.Project(stack, "Promotion", project_name=PROMOTION_PROJECT, role=role, build_spec=spec)
        if then is not None:
            then(cdk, stack, pipeline)

    return change


def the_job(stack: Any) -> Any:
    return stack.node.find_child("Promotion")


def a_rule_that_promotes(cdk: ModuleType, stack: Any, _pipeline: Any) -> None:
    nightly = cdk.aws_events.Schedule.rate(cdk.Duration.days(1))
    target = cdk.aws_events_targets.CodeBuildProject(the_job(stack))
    cdk.aws_events.Rule(stack, "NightlyPromotion", schedule=nightly, targets=[target])


def a_schedule_that_promotes(cdk: ModuleType, stack: Any, _pipeline: Any) -> None:
    nightly = cdk.aws_scheduler.ScheduleExpression.rate(cdk.Duration.days(1))
    target = cdk.aws_scheduler_targets.CodeBuildStartBuild(the_job(stack))
    cdk.aws_scheduler.Schedule(stack, "NightlyPromotion", schedule=nightly, target=target)


def a_rule_of_another_stack_that_promotes(cdk: ModuleType, stack: Any, _pipeline: Any) -> None:
    other = cdk.Stack(stack.node.scope, "Nightly")
    boundary = cdk.aws_iam.ManagedPolicy.from_managed_policy_name(other, "Boundary", BOUNDARY)
    cdk.aws_iam.PermissionsBoundary.of(other).apply(boundary)
    nightly = cdk.aws_events.Schedule.rate(cdk.Duration.days(1))
    target = cdk.aws_events_targets.CodeBuildProject(the_job(stack))
    cdk.aws_events.Rule(other, "NightlyPromotion", schedule=nightly, targets=[target])


def an_action_that_promotes(cdk: ModuleType, stack: Any, pipeline: Any) -> None:
    synthesized = cdk.aws_codepipeline.Artifact("Synth_Output")
    action = cdk.aws_codepipeline_actions.CodeBuildAction(
        action_name="Promote", project=the_job(stack), input=synthesized, run_order=9
    )
    pipeline.stage("Rhi").add_action(action)


def a_webhook_on_the_job(_cdk: ModuleType, stack: Any, _pipeline: Any) -> None:
    the_job(stack).node.default_child.add_property_override("Triggers", {"Webhook": True})


def test_keeps_the_promotion_job_as_the_one_writer_of_the_images(cdk: ModuleType, tmp_path: Path) -> None:
    templates = built(cdk, tmp_path / "promotes", change=a_promotion())
    assert [role for template in templates.values() for _, role in promotions(template)] != [None]
    assert breaches(templates) == []

    # Another role may read the image parameters, and stop or terminate an instance.
    reads = a_role(reads=the_parameter("rhi/images/*"), action="ssm:GetParameter")
    assert breaches(built(cdk, tmp_path / "reads", change=a_promotion(reads))) == []
    stops = a_role(reads=the_instances, action="ec2:TerminateInstances")
    assert breaches(built(cdk, tmp_path / "stops", change=a_promotion(stops))) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(
            a_role(reads=the_parameter("rhi/images/coursework"), action="ssm:PutParameter"),
            {WRITES_IMAGES},
            id="another role that writes a pool's image parameter",
        ),
        pytest.param(
            a_role(reads=the_parameter("rhi/*"), action="ssm:*"),
            {WRITES_IMAGES},
            id="another role that writes every parameter by wildcards",
        ),
        pytest.param(
            a_role(reads=every_resource, action="ec2:RunInstances"),
            {STARTS_INSTANCES},
            id="another role that starts an instance",
        ),
        pytest.param(
            a_role(reads=the_instances, action="ec2:StartInstances"),
            {STARTS_INSTANCES},
            id="another role that starts a stopped instance",
        ),
        pytest.param(a_rule_that_promotes, {PROMOTION_STARTED}, id="a rule that starts the promotion job"),
        pytest.param(a_schedule_that_promotes, {PROMOTION_STARTED}, id="a schedule that starts the promotion job"),
        pytest.param(
            a_rule_of_another_stack_that_promotes,
            {PROMOTION_STARTED},
            id="a rule of another stack that starts the promotion job",
        ),
        pytest.param(
            an_action_that_promotes, {PROMOTION_STARTED}, id="a pipeline's action that runs the promotion job"
        ),
        pytest.param(a_webhook_on_the_job, {PROMOTION_STARTED, WEBHOOK}, id="a webhook on the promotion job"),
    ],
)
def test_refuses_another_writer_of_the_images_and_a_trigger_of_the_job(
    cdk: ModuleType, tmp_path: Path, change: Change, expected: set[str]
) -> None:
    assert refused(built(cdk, tmp_path / "kept", change=a_promotion())) == set()
    assert refused(built(cdk, tmp_path / "breached", change=a_promotion(change))) == expected


def test_the_image_execution_role_is_the_one_admitted(templates: dict[str, dict[str, Any]]) -> None:
    # The rules admit a role only once they find it: the app holds one role that Image Builder
    # alone may assume, which the rules read as starting an instance, and only for a build.
    ((path, role),) = [
        (path, role) for path, role, properties, _ in resources(templates, "AWS::IAM::Role") if image_builder_alone(properties)
    ]
    assert may(templates[path], role, INSTANCE_STARTS, INSTANCE_ARN)
    assert starts_an_instance(templates, path, role)
    assert starts_only_for_a_build(templates, path, role)


def of_ec2(resource: str) -> dict[str, str]:
    """The ARN of a resource of EC2 in the deploying account and region."""
    return {"Fn::Sub": "arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:" + resource}


def a_group_s_arn(group: Any) -> dict[str, Any]:
    """The ARN of a security group, written around its ID as the CDK writes it."""
    parts = ["arn:", {"Ref": "AWS::Partition"}, ":ec2:", {"Ref": "AWS::Region"}, ":", {"Ref": "AWS::AccountId"}]
    return {"Fn::Join": ["", [*parts, ":security-group/", group]]}


def a_build(
    *named: Any, action: Any = "ec2:RunInstances", service: Any = IMAGE_BUILDER_SERVICE, **more: Any
) -> dict[str, dict[str, Any]]:
    """The templates of two stacks. The first holds a role that `service` may assume, allowed
    `action` on instances by pattern and on `named`, with `more` among the role's properties, a
    seat's group, `Seat`, and a group that is no seat, `Build`. The second exports the ID of a
    seat's group as `Other:Seat`, and of a group that is no seat as `Other:Build`."""
    trust = {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": service}}
    statement = {"Effect": "Allow", "Action": action, "Resource": [of_ec2("instance/*"), *named]}
    seat = {"Type": "AWS::EC2::SecurityGroup", "Properties": {"Tags": [{"Key": SEAT_TAG, "Value": "1"}]}}
    build = {"Type": "AWS::EC2::SecurityGroup", "Properties": {"Tags": [{"Key": "Name", "Value": "build"}]}}
    held = {
        "Role": {"Type": "AWS::IAM::Role", "Properties": {"AssumeRolePolicyDocument": {"Statement": [trust]}} | more},
        "Policy": {
            "Type": "AWS::IAM::Policy",
            "Properties": {"Roles": [{"Ref": "Role"}], "PolicyDocument": {"Statement": [statement]}},
        },
        "Seat": seat,
        "Build": build,
    }
    outputs = {
        name: {"Value": {"Fn::GetAtt": [name, "GroupId"]}, "Export": {"Name": f"Other:{name}"}}
        for name in ("Seat", "Build")
    }
    return {
        "build.template.json": {"Parameters": {"Chosen": {"Type": "String"}}, "Resources": held},
        "other.template.json": {"Resources": {"Seat": seat, "Build": build}, "Outputs": outputs},
    }


BY_PATTERN = [
    of_ec2("volume/*"),
    of_ec2("network-interface/*"),
    {"Fn::Sub": "arn:${AWS::Partition}:ec2:${AWS::Region}::image/*"},
]
BUILD_ID = {"Fn::GetAtt": ["Build", "GroupId"]}
SEAT_ID = {"Fn::GetAtt": ["Seat", "GroupId"]}
A_GROUP_BY_ITS_OWN_NAME = "arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:security-group/${Id}"


@pytest.mark.parametrize(
    ("given", "admitted"),
    [
        pytest.param(
            a_build(*BY_PATTERN, BUILD_ID), True, id="instances, volumes, interfaces and images, and a group by its ID"
        ),
        pytest.param(a_build(*BY_PATTERN, a_group_s_arn(BUILD_ID)), True, id="a group by the ARN around its ID"),
        pytest.param(a_build(of_ec2("security-group/${Build.GroupId}")), True, id="a group by a substitution of its ID"),
        pytest.param(
            a_build(a_group_s_arn({"Fn::ImportValue": "Other:Build"}), of_ec2("subnet/${Chosen}")),
            True,
            id="a group of another stack by an import, and a subnet",
        ),
        pytest.param(
            a_build({"Fn::Sub": [A_GROUP_BY_ITS_OWN_NAME, {"Id": BUILD_ID}]}),
            True,
            id="a group by a substitution that names its ID",
        ),
        pytest.param(
            a_build({"Fn::Sub": [A_GROUP_BY_ITS_OWN_NAME, {"Id": SEAT_ID}]}),
            False,
            id="a seat's group by a substitution that names its ID",
        ),
        pytest.param(
            a_build({"Fn::Sub": [A_GROUP_BY_ITS_OWN_NAME, {"Id": {"Ref": "Chosen"}}]}),
            False,
            id="a group chosen at deployment by a substitution",
        ),
        pytest.param(a_build(action="ec2:StartInstances"), True, id="the start of a stopped instance of its own"),
        pytest.param(a_build("*"), False, id="every resource"),
        pytest.param(a_build(of_ec2("launch-template/*")), False, id="every launch template"),
        pytest.param(a_build(of_ec2("launch-template/one")), False, id="one launch template"),
        pytest.param(a_build(of_ec2("security-group/*")), False, id="every security group"),
        pytest.param(a_build(of_ec2("security-group/one")), False, id="a group by an ID written out"),
        pytest.param(a_build(SEAT_ID), False, id="a seat's group by its ID"),
        pytest.param(a_build(a_group_s_arn(SEAT_ID)), False, id="a seat's group by the ARN around its ID"),
        pytest.param(
            a_build(a_group_s_arn({"Fn::ImportValue": "Other:Seat"})), False, id="a seat's group by an import"
        ),
        pytest.param(a_build(of_ec2("security-group/${Build.GroupId}*")), False, id="a pattern after a group's ID"),
        pytest.param(a_build(a_group_s_arn({"Ref": "Chosen"})), False, id="a group chosen at deployment"),
        pytest.param(a_build({"Fn::ImportValue": "Elsewhere"}), False, id="an import of no stack of the app"),
        pytest.param(a_build({"Fn::Select": [0, [BUILD_ID]]}), False, id="a resource the test cannot read"),
        pytest.param(
            a_build("{{resolve:ssm:/example/build-resource}}"), False, id="a resource read from the account"
        ),
        pytest.param(
            a_build(of_ec2("security-group/{{resolve:ssm:/example/group}}")), False, id="a group read from the account"
        ),
        pytest.param(
            a_build(a_group_s_arn(BUILD_ID), action={"Ref": "Chosen"}), True, id="an action chosen at deployment"
        ),
        pytest.param(
            a_build(of_ec2("launch-template/*"), action={"Ref": "Chosen"}),
            False,
            id="an action chosen at deployment on every launch template",
        ),
        pytest.param(
            a_build(action={"Ref": "Chosen"}, service="codebuild.amazonaws.com"),
            False,
            id="another service's role with an action chosen at deployment",
        ),
        pytest.param(a_build(of_ec2("launch-template/*"), action="ec2:Run*"), False, id="a wildcard action"),
        pytest.param(
            a_build(ManagedPolicyArns=["arn:aws:iam::aws:policy/EC2ImageBuilderExecutionPolicy"]),
            False,
            id="a managed policy the template does not hold",
        ),
        pytest.param(
            a_build(BUILD_ID, ManagedPolicyArns=["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"]),
            False,
            id="the managed policy that writes a function's logs, which no template holds",
        ),
        pytest.param(
            a_build(BUILD_ID, service=[IMAGE_BUILDER_SERVICE, "ec2.amazonaws.com"]),
            False,
            id="a role Image Builder and another service may assume",
        ),
        pytest.param(a_build(BUILD_ID, service="codebuild.amazonaws.com"), False, id="another service's role"),
    ],
)
def test_admits_the_image_execution_role_only_for_a_build(given: dict[str, dict[str, Any]], admitted: bool) -> None:
    # A role that is refused for its start may be refused for more: a policy that is not read may
    # write an image parameter too.
    assert (("build.template.json", "Role", STARTS_INSTANCES) in promotion_breaches(given)) is not admitted
    assert not admitted or promotion_breaches(given) == []


@pytest.mark.parametrize(
    ("changed", "admitted"),
    [
        pytest.param({}, True, id="an output of a stack of the app in the deploying region"),
        pytest.param({"StackName": "elsewhere"}, False, id="an output of a stack the app does not hold"),
        pytest.param({"Region": "eu-west-1"}, False, id="an output of another region"),
        pytest.param({"RoleArn": "arn:aws:iam::123456789012:role/reader"}, False, id="an output read with a role"),
        pytest.param({"OutputName": "Loop"}, False, id="an output that reads itself"),
    ],
)
def test_reads_the_build_subnet_through_an_output_of_a_stack_of_the_app(changed: dict[str, Any], admitted: bool) -> None:
    # The image's execution role names its build subnet as the hosts stack reads the network
    # stack's: by the ARN around an output of that stack, which holds a reference to the subnet.
    output = {"StackName": "other", "Region": {"Ref": "AWS::Region"}, "OutputName": "Subnet"} | changed
    parts = ["arn:", {"Ref": "AWS::Partition"}, ":ec2:", {"Ref": "AWS::Region"}, ":", {"Ref": "AWS::AccountId"}]
    subnet = {"Fn::Join": ["", [*parts, ":subnet/", {"Fn::GetStackOutput": output}]]}
    given = a_build(a_group_s_arn(BUILD_ID), subnet)
    given["other.template.json"]["Resources"]["Subnet"] = {"Type": "AWS::EC2::Subnet", "Properties": {}}
    given["other.template.json"]["Outputs"]["Subnet"] = {"Value": {"Ref": "Subnet"}}
    given["other.template.json"]["Outputs"]["Loop"] = {"Value": {"Fn::GetStackOutput": output}}
    read = named_in_a_start(subnet, "build.template.json", given, [])
    assert read == (f"arn:{FIELD}:ec2:{FIELD}:{FIELD}:subnet/*" if admitted else None)
    assert (promotion_breaches(given) == []) is admitted


def test_an_action_chosen_at_deployment_on_a_group_s_id_alone_may_write_an_image_parameter() -> None:
    # The start is a build's. The action may be the write of a parameter too, and a group's ID
    # alone, which is no ARN of EC2, is read as any resource for the rule on the image parameters.
    given = a_build(BUILD_ID, action={"Ref": "Chosen"})
    assert promotion_breaches(given) == [("build.template.json", "Role", WRITES_IMAGES)]


def a_group_tagged(key: Any) -> dict[str, dict[str, Any]]:
    """A build whose role names by reference a group whose one tag has `key`."""
    given = a_build(a_group_s_arn(BUILD_ID))
    given["build.template.json"]["Resources"]["Build"]["Properties"]["Tags"] = [{"Key": key, "Value": "1"}]
    return given


@pytest.mark.parametrize(
    ("key", "admitted"),
    [
        pytest.param("Name", True, id="another tag"),
        pytest.param(SEAT_TAG.upper(), True, id="another tag, which EC2 tells from a seat's by its case"),
        pytest.param(SEAT_TAG, False, id="the tag of a seat"),
        pytest.param({"Ref": "Chosen"}, False, id="a key chosen at deployment"),
        pytest.param("{{resolve:ssm:/example/key}}", False, id="a key read from the account"),
    ],
)
def test_a_group_whose_tags_may_be_a_seat_s_is_a_seat(key: Any, admitted: bool) -> None:
    assert (promotion_breaches(a_group_tagged(key)) == []) is admitted


def attached_as(form: str, group: Any) -> dict[str, dict[str, Any]]:
    """A build whose role is given its start on `group` by a policy attached in one of the forms."""
    given = a_build(a_group_s_arn(group))
    home, other = given["build.template.json"], given["other.template.json"]
    policy = home["Resources"]["Policy"]
    properties = policy["Properties"]
    if form == "a role policy":
        policy["Type"] = "AWS::IAM::RolePolicy"
        (properties["RoleName"],) = properties.pop("Roles")
    elif form == "the role's name, imported by another stack":
        home["Outputs"] = {"RoleName": {"Value": {"Ref": "Role"}, "Export": {"Name": "Build:Role"}}}
        properties["Roles"] = [{"Fn::ImportValue": "Build:Role"}]
        other["Resources"]["Policy"] = home["Resources"].pop("Policy")
    elif form == "the role's name, written out in another stack":
        home["Resources"]["Role"]["Properties"]["RoleName"] = "BuildRole"
        properties["Roles"] = ["BuildRole"]
        other["Resources"]["Policy"] = home["Resources"].pop("Policy")
    elif form == "a name chosen at deployment":
        other["Parameters"] = {"Named": {"Type": "String"}}
        properties["Roles"] = [{"Ref": "Named"}]
        other["Resources"]["Policy"] = home["Resources"].pop("Policy")
    else:
        assert form == "a managed policy of another stack, which the role names"
        policy["Type"] = "AWS::IAM::ManagedPolicy"
        del properties["Roles"]
        other["Resources"]["Policy"] = home["Resources"].pop("Policy")
        other["Outputs"]["Policy"] = {"Value": {"Ref": "Policy"}, "Export": {"Name": "Other:Policy"}}
        home["Resources"]["Role"]["Properties"]["ManagedPolicyArns"] = [{"Fn::ImportValue": "Other:Policy"}]
    return given


FORMS = [
    "a role policy",
    "the role's name, imported by another stack",
    "the role's name, written out in another stack",
    "a name chosen at deployment",
    "a managed policy of another stack, which the role names",
]


@pytest.mark.parametrize("form", FORMS)
def test_reads_a_write_of_an_image_parameter_in_every_policy_that_names_the_role_across_the_app(form: str) -> None:
    given = attached_as(form, BUILD_ID)
    policy = next(held["Policy"] for held in (t["Resources"] for t in given.values()) if "Policy" in held)
    image = "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter/rhi/images/mock"
    policy["Properties"]["PolicyDocument"]["Statement"][0] |= {
        "Action": "ssm:PutParameter",
        "Resource": {"Fn::Sub": image},
    }
    assert promotion_breaches(given) == [("build.template.json", "Role", WRITES_IMAGES)], form


def an_image_parameter_write(form: str, **statement: Any) -> dict[str, dict[str, Any]]:
    """A build whose role holds, by a policy attached in `form`, a statement on the mock pool's
    image parameter, with `statement` in place of what it names."""
    given = attached_as(form, BUILD_ID)
    home, other = given["build.template.json"], given["other.template.json"]
    for template in (home, other):
        # A parameter of each template that only a write of a parameter may fill.
        template.setdefault("Parameters", {})["Operation"] = {"Type": "String", "AllowedValues": ["ssm:PutParameter"]}
    policy = next(held["Policy"] for held in (home["Resources"], other["Resources"]) if "Policy" in held)
    image = {"Fn::Sub": "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter/rhi/images/mock"}
    written_out = {"Effect": "Allow", "Action": "ssm:PutParameter", "Resource": image}
    policy["Properties"]["PolicyDocument"]["Statement"] = [
        {key: value for key, value in (written_out | statement).items() if value is not None}
    ]
    return given


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "statement",
    [
        pytest.param({"Action": {"Ref": "Operation"}}, id="an action chosen at deployment"),
        pytest.param({"Action": ["ssm:GetParameter", {"Ref": "Operation"}]}, id="one action of several chosen so"),
        pytest.param({"Action": {"Fn::If": ["Writes", "ssm:PutParameter", "ssm:GetParameter"]}}, id="a condition"),
        pytest.param({"Action": "{{resolve:ssm:/example/operation}}"}, id="an action read from the account"),
        pytest.param({"Action": "ssm:Put*"}, id="a wildcard action"),
        pytest.param({"Action": None, "NotAction": "iam:*"}, id="every action but some"),
        pytest.param({"Resource": {"Ref": "Operation"}}, id="a resource chosen at deployment"),
        pytest.param({"Resource": "{{resolve:ssm:/example/parameter}}"}, id="a resource read from the account"),
        pytest.param({"Resource": None, "NotResource": "arn:aws:s3:::example"}, id="every resource but some"),
    ],
)
def test_a_write_of_an_image_parameter_that_is_not_written_out_is_one(form: str, statement: dict[str, Any]) -> None:
    # What deployment chooses may be the write: only the promotion job may hold it. The role may
    # be refused for its start too, where the statement may be one.
    given = an_image_parameter_write(form, **statement)
    assert ("build.template.json", "Role", WRITES_IMAGES) in promotion_breaches(given)


@pytest.mark.parametrize("form", FORMS)
def test_a_read_of_an_image_parameter_is_no_write(form: str) -> None:
    assert promotion_breaches(an_image_parameter_write(form, Action=["ssm:GetParameter", "ssm:GetParameters"])) == []


@pytest.mark.parametrize("form", FORMS)
def test_reads_a_start_in_every_policy_that_names_the_role_across_the_app(form: str) -> None:
    # The same grant in each form: a seat's group is refused and a build's admitted, read in the
    # template that writes the policy, and another service's role is refused either way. The rule
    # on the image parameters reads the same statements, and finds no write in them.
    refused_for_its_start = ("build.template.json", "Role", STARTS_INSTANCES)
    assert refused_for_its_start in promotion_breaches(attached_as(form, SEAT_ID)), form
    assert promotion_breaches(attached_as(form, BUILD_ID)) == [], form
    codebuild = attached_as(form, BUILD_ID)
    trust = codebuild["build.template.json"]["Resources"]["Role"]["Properties"]["AssumeRolePolicyDocument"]
    trust["Statement"][0]["Principal"] = {"Service": "codebuild.amazonaws.com"}
    assert refused_for_its_start in promotion_breaches(codebuild), form


def test_a_policy_that_names_another_role_gives_this_one_nothing() -> None:
    given = a_build(a_group_s_arn(SEAT_ID), service="codebuild.amazonaws.com")
    home = given["build.template.json"]["Resources"]
    home["Other"] = {"Type": "AWS::IAM::Role", "Properties": {"AssumeRolePolicyDocument": {"Statement": []}}}
    home["Policy"]["Properties"]["Roles"] = [{"Ref": "Other"}, "a-role-of-another-name"]
    assert promotion_breaches(given) == [("build.template.json", "Other", STARTS_INSTANCES)]


def test_refuses_an_image_execution_role_that_starts_with_notaction_or_notresource() -> None:
    for key, value in (("NotAction", "iam:*"), ("NotResource", of_ec2("launch-template/*"))):
        given = a_build(BUILD_ID)
        statement = given["build.template.json"]["Resources"]["Policy"]["Properties"]["PolicyDocument"]["Statement"][0]
        del statement[key.removeprefix("Not")]
        statement[key] = value
        assert ("build.template.json", "Role", STARTS_INSTANCES) in promotion_breaches(given), key


# A hosts API built in the test: the network stack's subnets, two private and one public, and the
# hosts' stack, whose API function's role holds the statements of section 8.4, each by its `Sid`.
NETWORK = "assembly-Rhi/RhiNetwork0A1B2C3D.template.json"
HOSTS = "assembly-Rhi/RhiHosts0A1B2C3D.template.json"
API = (HOSTS, "ApiRole")


def of_ec2_around(kind: str, value: Any) -> dict[str, Any]:
    """The ARN of a resource of EC2 written around its ID, as the CDK writes it."""
    parts = ["arn:", {"Ref": "AWS::Partition"}, ":ec2:", {"Ref": "AWS::Region"}, ":", {"Ref": "AWS::AccountId"}]
    return {"Fn::Join": ["", [*parts, f":{kind}/", value]]}


THE_TEMPLATE = of_ec2("launch-template/${LaunchTemplate}")
FROM_THE_TEMPLATE = {"ArnEquals": {"ec2:LaunchTemplate": THE_TEMPLATE}}
TWO_KEYS = {"ForAllValues:StringEquals": {"aws:TagKeys": list(HOST_TAG_KEYS)}}
FIRST_PRIVATE = of_ec2_around("subnet", {"Fn::ImportValue": "Rhi-Network:FirstPrivate"})
SECOND_PRIVATE = of_ec2_around("subnet", {"Fn::GetStackOutput": {"StackName": "Rhi-Network", "OutputName": "Second"}})
PUBLIC = of_ec2_around("subnet", {"Fn::ImportValue": "Rhi-Network:Public"})
IN_A_SEAT = {"Null": {"aws:ResourceTag/rhi-seat": "false"}}
IN_A_LAUNCH = {"StringEquals": {"ec2:CreateAction": "RunInstances"}}
IMAGES = {"Fn::Sub": "arn:${AWS::Partition}:ec2:${AWS::Region}::image/*"}
ROLE_ARN = {"Fn::GetAtt": ["InstanceRole", "Arn"]}
BUILD_ROLE = {"Type": "AWS::IAM::Role", "Properties": {"Tags": [{"Key": "rhi-instance-role", "Value": "image-build"}]}}


def a_hosts_api() -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], str]]:
    """The two templates, and the module that created each resource of the hosts' stack."""
    subnets = {
        name: {"Type": "AWS::EC2::Subnet", "Properties": {"Tags": [{"Key": "aws-cdk:subnet-name", "Value": group}]}}
        for name, group in (("FirstPrivate", "Private"), ("SecondPrivate", "Private"), ("Public", "Public"))
    }
    outputs = {name: {"Value": {"Ref": name}, "Export": {"Name": f"Rhi-Network:{name}"}} for name in subnets}
    outputs["Second"] = {"Value": {"Ref": "SecondPrivate"}}
    instances = {
        "ArnLike": {"ec2:LaunchTemplate": THE_TEMPLATE},
        "StringEquals": {"ec2:InstanceType": sorted(host_instance_types())},
        "Null": {f"aws:RequestTag/{key}": "false" for key in HOST_TAG_KEYS},
    }
    statements = [
        ("Template", "ec2:RunInstances", [of_ec2_around("launch-template", {"Ref": "LaunchTemplate"})], {}),
        ("Instances", "ec2:RunInstances", of_ec2("instance/*"), instances | TWO_KEYS),
        (
            "Others",
            "ec2:RunInstances",
            [of_ec2("volume/*"), of_ec2("network-interface/*"), FIRST_PRIVATE, SECOND_PRIVATE],
            FROM_THE_TEMPLATE,
        ),
        ("Groups", "ec2:RunInstances", of_ec2("security-group/*"), FROM_THE_TEMPLATE | IN_A_SEAT),
        ("Image", "ec2:RunInstances", IMAGES, FROM_THE_TEMPLATE | {"Bool": {"ec2:IsLaunchTemplateResource": "true"}}),
        ("Tags", "ec2:CreateTags", of_ec2("instance/*"), IN_A_LAUNCH | TWO_KEYS),
        ("Role", "iam:PassRole", ROLE_ARN, {"StringEquals": {"iam:PassedToService": EC2_SERVICE}}),
    ]
    document = {
        "Statement": [
            {"Sid": sid, "Effect": "Allow", "Action": action, "Resource": resource, "Condition": condition}
            for sid, action, resource, condition in statements
        ]
    }
    hosts = {
        "LaunchTemplate": {"Type": "AWS::EC2::LaunchTemplate", "Properties": {"LaunchTemplateName": HOSTS_TEMPLATE}},
        "OtherTemplate": {"Type": "AWS::EC2::LaunchTemplate", "Properties": {"LaunchTemplateName": "example"}},
        "InstanceRole": {"Type": "AWS::IAM::Role", "Properties": {"Tags": [HOSTS_INSTANCE_ROLE]}},
        "BuildRole": BUILD_ROLE,
        "ApiRole": {"Type": "AWS::IAM::Role", "Properties": {}},
        "ApiPolicy": {
            "Type": "AWS::IAM::Policy",
            "Properties": {"Roles": [{"Ref": "ApiRole"}], "PolicyDocument": document},
        },
        "ApiFunction": {"Type": "AWS::Lambda::Function", "Properties": {"Role": {"Fn::GetAtt": ["ApiRole", "Arn"]}}},
    }
    created_by = {(HOSTS, logical_id): "hosts_launch_template" for logical_id in hosts}
    created_by |= {(HOSTS, logical_id): HOSTS_API for logical_id in ("ApiRole", "ApiPolicy", "ApiFunction")}
    # Each case changes its own copy, in which no two statements share a value, as in a template.
    templates = {NETWORK: {"Resources": subnets, "Outputs": outputs}, HOSTS: {"Resources": hosts}}
    return json.loads(json.dumps(templates)), created_by


def the_statement(templates: dict[str, dict[str, Any]], sid: str) -> dict[str, Any]:
    statements = templates[HOSTS]["Resources"]["ApiPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    return next(statement for statement in statements if statement["Sid"] == sid)


def setting(sid: str, **fields: Any) -> HostsChange:
    """Gives the statement `sid` the fields, and takes out those given as None."""

    def change(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
        statement = the_statement(templates, sid)
        for key, value in fields.items():
            if value is None:
                del statement[key]
            else:
                statement[key] = value

    return change


def naming(sid: str, *more: Any) -> HostsChange:
    """Adds `more` to the resources of the statement `sid`."""

    def change(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
        statement = the_statement(templates, sid)
        statement["Resource"] = [*as_list(statement["Resource"]), *more]

    return change


def conditioned(sid: str, operator: str, key: str, value: Any = None) -> HostsChange:
    """Gives the statement `sid` the condition `operator` on `key` with `value`, or takes it out."""

    def change(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
        condition = the_statement(templates, sid)["Condition"]
        block = condition.setdefault(operator, {})
        if value is None:
            del block[key]
        else:
            block[key] = value
        if not block:
            del condition[operator]

    return change


def both(*changes: HostsChange) -> HostsChange:
    def change(templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]) -> None:
        for each in changes:
            each(templates, created_by)

    return change


def managed(arn: str) -> HostsChange:
    def change(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
        templates[HOSTS]["Resources"]["ApiRole"]["Properties"]["ManagedPolicyArns"] = [arn]

    return change


def created_by_module(module: str, *logical_ids: str) -> HostsChange:
    def change(_templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]) -> None:
        created_by |= {(HOSTS, logical_id): module for logical_id in logical_ids}

    return change


def a_second_function(templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]) -> None:
    resources = templates[HOSTS]["Resources"]
    resources["SecondFunction"] = resources["ApiFunction"]
    created_by[HOSTS, "SecondFunction"] = HOSTS_API


def a_start(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    statement = {"Sid": "Start", "Effect": "Allow", "Action": "ec2:StartInstances", "Resource": of_ec2("instance/*")}
    templates[HOSTS]["Resources"]["ApiPolicy"]["Properties"]["PolicyDocument"]["Statement"].append(
        statement | {"Condition": copy.deepcopy(FROM_THE_TEMPLATE)}
    )


def only(sid: str) -> HostsChange:
    """Leaves the hosts API's policy the statement `sid` alone."""

    def change(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
        document = templates[HOSTS]["Resources"]["ApiPolicy"]["Properties"]["PolicyDocument"]
        document["Statement"] = [the_statement(templates, sid)]

    return change


def in_two_regions(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    block = the_statement(templates, "Instances")["Condition"]["ArnLike"]
    text = block["ec2:LaunchTemplate"]["Fn::Sub"]
    block["ec2:LaunchTemplate"] = [{"Fn::Sub": text.replace("${AWS::Region}", r)} for r in ("us-west-1", "us-west-2")]


def a_second_hosts_role(templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]) -> None:
    resources = templates[HOSTS]["Resources"]
    resources["BuildRole"]["Properties"]["Tags"] = [HOSTS_INSTANCE_ROLE]
    naming("Role", {"Fn::GetAtt": ["BuildRole", "Arn"]})(templates, created_by)


def role_by_its_own_value(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    function = templates[HOSTS]["Resources"]["ApiFunction"]["Properties"]
    function["Role"] = {"Fn::Sub": ["${BoundRole}", {"BoundRole": function["Role"]}]}


def exported_around_its_stack(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    templates[NETWORK]["Outputs"]["FirstPrivate"]["Export"]["Name"] = {"Fn::Sub": "${AWS::StackName}:FirstPrivate"}


def a_type_by_a_parameter(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    templates[HOSTS]["Parameters"] = {"InstanceType": {"Type": "String"}}
    the_statement(templates, "Instances")["Condition"]["StringEquals"]["ec2:InstanceType"][0] = {"Ref": "InstanceType"}


def an_output_by_a_parameter(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    templates[HOSTS]["Parameters"] = {"OutputName": {"Type": "String"}}
    subnet = the_statement(templates, "Others")["Resource"][-1]["Fn::Join"][1][-1]
    subnet["Fn::GetStackOutput"]["OutputName"] = {"Ref": "OutputName"}


def the_role_by_name(*accounts: str) -> HostsChange:
    """Names the hosts' instance role by its ARN around its name, in each of `accounts`."""
    return setting(
        "Role", Resource=[{"Fn::Sub": f"arn:${{AWS::Partition}}:iam::{a}:role/${{InstanceRole}}"} for a in accounts]
    )


def also_the_promotion_job_s(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
    """Gives the hosts API's role to a promotion job too, which no pipeline starts."""
    resources = templates[HOSTS]["Resources"]
    resources["Pipeline"] = {"Type": "AWS::CodePipeline::Pipeline", "Properties": {"Stages": []}}
    resources["Promotion"] = {
        "Type": "AWS::CodeBuild::Project",
        "Properties": {"Name": PROMOTION_PROJECT, "ServiceRole": resources["ApiFunction"]["Properties"]["Role"]},
    }


TEMPLATE_CONDITION = ("ArnLike", "ec2:LaunchTemplate")
LAUNCHES_MORE = {HOSTS_API_LAUNCHES_MORE}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(None, set(), id="the statements of section 8.4"),
        pytest.param(role_by_its_own_value, set(), id="the function's role by a value its Fn::Sub names"),
        pytest.param(exported_around_its_stack, set(), id="a private subnet exported around its stack's name"),
        pytest.param(
            managed("arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"),
            LAUNCHES_MORE,
            id="the managed policy that writes a function's logs, which the test cannot read",
        ),
        pytest.param(
            both(
                naming("Instances", of_ec2("security-group/*")),
                conditioned("Instances", "Null", "aws:ResourceTag/rhi-seat", "false"),
            ),
            set(),
            id="two kinds in one statement, under both kinds' conditions",
        ),
        pytest.param(setting("Template", Resource="*"), LAUNCHES_MORE, id="the template named by *"),
        pytest.param(setting("Template", Resource=of_ec2("launch-template/*")), LAUNCHES_MORE, id="every template"),
        pytest.param(
            naming("Template", of_ec2_around("launch-template", {"Ref": "OtherTemplate"})),
            LAUNCHES_MORE,
            id="a second template beside it",
        ),
        pytest.param(
            conditioned("Others", "ArnEquals", "ec2:LaunchTemplate"),
            LAUNCHES_MORE,
            id="the template's condition dropped",
        ),
        pytest.param(
            conditioned("Instances", *TEMPLATE_CONDITION, of_ec2("launch-template/*")),
            LAUNCHES_MORE,
            id="the template's condition widened to every template",
        ),
        pytest.param(in_two_regions, LAUNCHES_MORE, id="the template's condition in two regions"),
        pytest.param(a_type_by_a_parameter, LAUNCHES_MORE, id="an instance type by a parameter"),
        pytest.param(an_output_by_a_parameter, LAUNCHES_MORE, id="a subnet's output by a parameter"),
        pytest.param(
            both(
                conditioned("Instances", "StringEquals", "ec2:InstanceType"),
                conditioned("Instances", "StringLike", "ec2:InstanceType", ["m7i-flex.*"]),
            ),
            LAUNCHES_MORE,
            id="the instance types by a wildcard",
        ),
        pytest.param(
            conditioned("Instances", "StringEquals", "ec2:InstanceType", [*host_instance_types(), "m7i-flex.8xlarge"]),
            LAUNCHES_MORE,
            id="a fifth instance type",
        ),
        pytest.param(
            conditioned("Instances", "Null", "aws:RequestTag/rhi-seat"), LAUNCHES_MORE, id="a request tag not required"
        ),
        pytest.param(
            conditioned("Instances", *TWO_KEYS, "aws:TagKeys", [*HOST_TAG_KEYS, "rhi-pool"]),
            LAUNCHES_MORE,
            id="a third tag key",
        ),
        pytest.param(naming("Others", PUBLIC), LAUNCHES_MORE, id="a subnet that is not private"),
        pytest.param(naming("Others", of_ec2("subnet/*")), LAUNCHES_MORE, id="every subnet"),
        pytest.param(
            conditioned("Groups", "Null", "aws:ResourceTag/rhi-seat"),
            LAUNCHES_MORE,
            id="the groups without a seat's tag",
        ),
        pytest.param(
            conditioned("Image", "Bool", "ec2:IsLaunchTemplateResource"),
            LAUNCHES_MORE,
            id="an image that is not the template's",
        ),
        pytest.param(
            both(
                conditioned("Image", "Bool", "ec2:IsLaunchTemplateResource"),
                conditioned("Image", "BoolIfExists", "ec2:IsLaunchTemplateResource", "true"),
            ),
            LAUNCHES_MORE,
            id="the template's image if it exists",
        ),
        pytest.param(naming("Others", of_ec2("key-pair/*")), LAUNCHES_MORE, id="a key pair"),
        pytest.param(
            naming("Others", {"Fn::Sub": "arn:${AWS::Partition}:ec2:${AWS::Region}::snapshot/*"}),
            LAUNCHES_MORE,
            id="a snapshot",
        ),
        pytest.param(
            naming("Groups", of_ec2("instance/*")), LAUNCHES_MORE, id="two kinds without the conditions of both"
        ),
        pytest.param(
            setting("Instances", Action=None, NotAction="ec2:TerminateInstances"),
            {STARTS_INSTANCES, HOSTS_API_LAUNCHES_MORE},
            id="a NotAction",
        ),
        pytest.param(
            setting("Instances", Resource=None, NotResource=of_ec2("key-pair/*")), LAUNCHES_MORE, id="a NotResource"
        ),
        pytest.param(
            conditioned("Tags", "StringEquals", "ec2:CreateAction"), LAUNCHES_MORE, id="tagging outside a launch"
        ),
        pytest.param(naming("Tags", of_ec2("volume/*")), LAUNCHES_MORE, id="tagging volumes"),
        pytest.param(
            both(only("Tags"), conditioned("Tags", "StringEquals", "ec2:CreateAction")),
            LAUNCHES_MORE,
            id="tagging outside a launch, by a role that does not launch",
        ),
        pytest.param(a_second_hosts_role, LAUNCHES_MORE, id="a second role of the hosts' tag passed"),
        pytest.param(naming("Role", {"Fn::GetAtt": ["BuildRole", "Arn"]}), LAUNCHES_MORE, id="a second role passed"),
        pytest.param(
            conditioned("Role", "StringEquals", "iam:PassedToService"), LAUNCHES_MORE, id="a role passed to any service"
        ),
        pytest.param(the_role_by_name("${AWS::AccountId}"), set(), id="the role by its name, in the deploying account"),
        pytest.param(the_role_by_name("111122223333"), LAUNCHES_MORE, id="a role of that name in another account"),
        pytest.param(
            the_role_by_name("123456789012", "111122223333"), LAUNCHES_MORE, id="roles of that name in two accounts"
        ),
        pytest.param(also_the_promotion_job_s, set(), id="the role a promotion job holds too"),
        pytest.param(
            both(also_the_promotion_job_s, setting("Tags", Condition={})),
            LAUNCHES_MORE,
            id="tagging outside a launch, by the role a promotion job holds too",
        ),
        pytest.param(
            managed("arn:aws:iam::aws:policy/AmazonEC2FullAccess"),
            {HOSTS_API_LAUNCHES_MORE, WRITES_IMAGES},
            id="a managed policy no template holds, which may write an image parameter too",
        ),
        pytest.param(a_start, {STARTS_INSTANCES}, id="the start of a stopped instance"),
        pytest.param(
            created_by_module("hosts_sweeper", "ApiRole", "ApiPolicy", "ApiFunction"),
            {STARTS_INSTANCES},
            id="the same statements, held by another module's function's role",
        ),
        pytest.param(
            created_by_module("hosts_sweeper", "ApiFunction"),
            {STARTS_INSTANCES},
            id="the hosts API's role, given to another module's function",
        ),
        pytest.param(a_second_function, {STARTS_INSTANCES}, id="a second function of the hosts API"),
    ],
)
def test_admits_the_hosts_api_only_under_the_launch_conditions(change: HostsChange | None, expected: set[str]) -> None:
    templates, created_by = a_hosts_api()
    if change is not None:
        change(templates, created_by)
    assert set(promotion_breaches(templates, created_by)) == {(*API, reason) for reason in expected}


def of_ssm(resource: str, account: str = "${AWS::AccountId}") -> dict[str, str]:
    """The ARN of a resource of Systems Manager in the deploying region, of the deploying account
    unless another is given."""
    return {"Fn::Sub": f"arn:${{AWS::Partition}}:ssm:${{AWS::Region}}:{account}:{resource}"}


OF_A_HOST = ("Null", "aws:ResourceTag/rhi-host")
FOR_UBUNTU = ("StringEquals", "ec2:osuser")
OF_A_HOST_S_SESSION = ("Null", "ssm:resourceTag/rhi-host")
OF_THE_CALLER = ("StringEquals", SESSION_OWNER_KEY)
# The hosts API's connection as section 8.4 grants it, one statement each.
HOSTS_API_CONNECTION = [
    (
        "Push",
        KEY_PUSH,
        of_ec2("instance/*"),
        {OF_A_HOST[0]: {OF_A_HOST[1]: "false"}, FOR_UBUNTU[0]: {FOR_UBUNTU[1]: "ubuntu"}},
    ),
    ("Hosts", SESSION_START, of_ec2("instance/*"), {OF_A_HOST_S_SESSION[0]: {OF_A_HOST_S_SESSION[1]: "false"}}),
    ("Document", SESSION_START, of_ssm("document/rhi-host-ssh"), {}),
    ("Channel", DATA_CHANNEL, of_ssm("session/*"), {OF_THE_CALLER[0]: {OF_THE_CALLER[1]: CALLER}}),
]


def granting(sid: str, action: Any, resource: Any, condition: dict[str, Any], where: str = "ApiPolicy") -> HostsChange:
    """Adds a statement to the policy `where` of the hosts' stack."""

    def change(templates: dict[str, dict[str, Any]], _created_by: dict[tuple[str, str], str]) -> None:
        statement = {"Sid": sid, "Effect": "Allow", "Action": action, "Resource": resource, "Condition": condition}
        templates[HOSTS]["Resources"][where]["Properties"]["PolicyDocument"]["Statement"].append(statement)

    return change


def a_module_s_role(
    module: str, *statements: tuple[str, Any, Any, dict[str, Any]], function: bool = True
) -> HostsChange:
    """Adds a role of `module`, its policy holding `statements` and, unless told not to, a function
    that holds the role."""
    prefix = module.title().replace("_", "")

    def change(templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]) -> None:
        resources = templates[HOSTS]["Resources"]
        role = f"{prefix}Role"
        resources[role] = {"Type": "AWS::IAM::Role", "Properties": {}}
        resources[f"{prefix}Policy"] = {
            "Type": "AWS::IAM::Policy",
            "Properties": {"Roles": [{"Ref": role}], "PolicyDocument": {"Statement": []}},
        }
        if function:
            resources[f"{prefix}Function"] = {
                "Type": "AWS::Lambda::Function",
                "Properties": {"Role": {"Fn::GetAtt": [role, "Arn"]}},
            }
        created_by.update({(HOSTS, f"{prefix}{kind}"): module for kind in ("Role", "Policy", "Function")})
        for statement in statements:
            granting(*statement, where=f"{prefix}Policy")(templates, created_by)

    return change


def the_connection(templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]) -> None:
    for statement in HOSTS_API_CONNECTION:
        granting(*copy.deepcopy(statement))(templates, created_by)


# The connect role of `rhi.hosts.connect`, AWS's SSH document beside the stack's among its statements.
THE_CONNECT_ROLE = a_module_s_role(
    "hosts_connect",
    HOSTS_API_CONNECTION[1],
    ("Documents", SESSION_START, [of_ssm("document/AWS-StartSSHSession", ""), of_ssm("document/rhi-host-ssh")], {}),
    HOSTS_API_CONNECTION[3],
    function=False,
)
EVERY_SESSION = ("Every", "ssm:*", "*", {})


@pytest.mark.parametrize(
    ("change", "connects_more"),
    [
        pytest.param(None, False, id="the grants of section 8.4"),
        pytest.param(
            both(conditioned("Push", *OF_A_HOST), conditioned("Push", "Null", "ec2:ResourceTag/rhi-host", "false")),
            False,
            id="the key push under the host's tag read by EC2",
        ),
        pytest.param(
            setting("Push", Resource=of_ec2_around("instance", "*")), False, id="instances as the CDK writes them"
        ),
        # Wider than one action alone, on its resources.
        pytest.param(setting("Push", Resource="*"), True, id="the key push on every resource"),
        pytest.param(setting("Channel", Resource="*"), True, id="the data channel on every resource"),
        pytest.param(setting("Hosts", Action=None, NotAction="ssm:SendCommand"), True, id="a NotAction"),
        pytest.param(
            setting("Channel", Resource=None, NotResource=of_ssm("session/other-*")), True, id="a NotResource"
        ),
        pytest.param(setting("Hosts", Action=[SESSION_START, DATA_CHANNEL]), True, id="two of the three actions"),
        pytest.param(
            setting("Channel", Action=[DATA_CHANNEL, "ssmmessages:CreateDataChannel"]),
            True,
            id="the data channel with another action",
        ),
        pytest.param(setting("Hosts", Action="ssm:*"), True, id="the session start by ssm:*"),
        pytest.param(setting("Document", Action="*"), True, id="the session start by *"),
        pytest.param(setting("Push", Resource=of_ec2("volume/*")), True, id="the key push on another kind"),
        pytest.param(setting("Channel", Resource=of_ssm("session/other-*")), True, id="sessions of another name"),
        pytest.param(
            setting("Channel", Resource=of_ssm("session/*", "111122223333")), True, id="sessions of another account"
        ),
        pytest.param(
            setting("Document", Resource={"Fn::Sub": "arn:aws:ssm:us-east-1:${AWS::AccountId}:document/rhi-host-ssh"}),
            True,
            id="the document in a region written out",
        ),
        pytest.param(setting("Document", Resource={"Ref": "DocumentArn"}), True, id="a document the test cannot read"),
        pytest.param(conditioned("Push", *FOR_UBUNTU, {"Ref": "OsUser"}), True, id="a user the test cannot read"),
        pytest.param(
            managed("arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"),
            True,
            id="a managed policy whose statements the test cannot read",
        ),
        # The key push.
        pytest.param(conditioned("Push", *FOR_UBUNTU), True, id="the key push without the condition on ec2:osuser"),
        pytest.param(conditioned("Push", *FOR_UBUNTU, "root"), True, id="the key push for root"),
        pytest.param(conditioned("Push", *FOR_UBUNTU, ["ubuntu", "root"]), True, id="the key push for ubuntu and root"),
        pytest.param(conditioned("Push", *OF_A_HOST), True, id="the key push without the host's tag required"),
        pytest.param(conditioned("Push", *OF_A_HOST, "true"), True, id="the key push to instances without the tag"),
        # The session start.
        pytest.param(
            setting("Document", Resource=of_ssm("document/AWS-StartSSHSession", "")),
            True,
            id="the session start with AWS-StartSSHSession",
        ),
        pytest.param(
            setting("Document", Resource=of_ssm("document/SSM-SessionManagerRunShell")),
            True,
            id="the session start with SSM-SessionManagerRunShell",
        ),
        pytest.param(setting("Document", Resource=of_ssm("document/*")), True, id="the session start on document/*"),
        pytest.param(naming("Document", of_ssm("document/other")), True, id="the session start with a second document"),
        pytest.param(
            conditioned("Hosts", *OF_A_HOST_S_SESSION), True, id="the session start on instances without the tag"
        ),
        pytest.param(
            naming("Hosts", of_ssm("document/rhi-host-ssh")), True, id="the session start on instances and the document"
        ),
        # The data channel, and the actions on sessions the design does not grant.
        pytest.param(conditioned("Channel", *OF_THE_CALLER), True, id="the data channel without its condition"),
        pytest.param(
            both(
                conditioned("Channel", *OF_THE_CALLER), conditioned("Channel", "StringLike", OF_THE_CALLER[1], CALLER)
            ),
            True,
            id="the data channel under StringLike",
        ),
        pytest.param(
            both(
                conditioned("Channel", *OF_THE_CALLER),
                conditioned("Channel", "StringEqualsIfExists", OF_THE_CALLER[1], CALLER),
            ),
            True,
            id="the data channel under an IfExists operator",
        ),
        pytest.param(
            conditioned("Channel", *OF_THE_CALLER, [CALLER, "*"]), True, id="the data channel for a second value"
        ),
        pytest.param(
            granting(
                "Resume", "ssm:ResumeSession", of_ssm("session/*"), {OF_THE_CALLER[0]: {OF_THE_CALLER[1]: CALLER}}
            ),
            True,
            id="a grant of ssm:ResumeSession",
        ),
        pytest.param(
            granting(
                "End", "ssm:TerminateSession", of_ssm("session/*"), {OF_THE_CALLER[0]: {OF_THE_CALLER[1]: CALLER}}
            ),
            True,
            id="a grant of ssm:TerminateSession",
        ),
        # The hosts API's role alone.
        pytest.param(THE_CONNECT_ROLE, False, id="the connect role with AWS-StartSSHSession"),
        pytest.param(
            a_module_s_role("hosts_connect", EVERY_SESSION, function=False), False, id="the connect role with ssm:*"
        ),
        pytest.param(a_module_s_role("hosts_sweeper", EVERY_SESSION), False, id="another module's function's role"),
        pytest.param(
            both(
                setting("Hosts", Resource="*"),
                created_by_module("hosts_sweeper", "ApiRole", "ApiPolicy", "ApiFunction"),
            ),
            False,
            id="the same statements, held by another module's function's role",
        ),
    ],
)
def test_admits_the_hosts_api_s_connect_only_under_the_trust_boundary(
    change: HostsChange | None, connects_more: bool
) -> None:
    templates, created_by = a_hosts_api()
    the_connection(templates, created_by)
    if change is not None:
        change(templates, created_by)
    assert (HOSTS_API_CONNECTS_MORE in refused(templates, created_by)) is connects_more


def test_the_connect_grants_are_on_the_hosts_api_s_role_and_leave_its_launch_admitted() -> None:
    templates, created_by = a_hosts_api()
    the_connection(templates, created_by)
    assert hosts_connect_breaches(templates, created_by) == []
    assert promotion_breaches(templates, created_by) == []
    setting("Push", Resource="*")(templates, created_by)
    assert hosts_connect_breaches(templates, created_by) == [(*API, HOSTS_API_CONNECTS_MORE)]


# Two spike jobs, as their issues add them to the list of `src/rhi/pipeline/spikes.py`.
TWO_SPIKES = (("first_spike", "first_spike.py"), ("second_spike", "second_spike.py"))


def spike_app(
    cdk: ModuleType,
    read_app: Callable[[Any, Path], tuple[Templates, dict[tuple[str, str], str]]],
    outdir: Path,
    settings: Any,
    jobs: list[Any] | None = None,
) -> tuple[Templates, dict[tuple[str, str], str]]:
    """The templates of the app of `app.py` for the configuration `settings`, with the spike jobs
    of `jobs` in place of the app's list unless it is None, synthesized under cdk-nag, and the
    module that created each resource, as conftest's `read` gives them."""
    import importlib.util

    from rhi.pipeline.stack import PipelineStack
    from rhi.stage import EndpointStage

    repo = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("app", repo / "app.py")
    assert spec is not None and spec.loader is not None
    app_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app_module)
    context = json.loads((repo / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app = cdk.App(outdir=str(outdir), context=context, analytics_reporting=False)
    stage = EndpointStage(app, "Rhi", config=settings)
    app_module.add_nag(app)
    given = {} if jobs is None else {"spike_jobs": jobs}
    PipelineStack(app, "RhiPipeline", config=settings, stage=stage, **given)
    return read_app(app, repo / "src" / "rhi")


@pytest.fixture(scope="module")
def two_spikes(
    cdk: ModuleType,
    read_app: Callable[[Any, Path], tuple[Templates, dict[tuple[str, str], str]]],
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Templates, dict[tuple[str, str], str]]:
    """The templates of the app of `app.py`, from the example configuration, with the two spike
    jobs of `TWO_SPIKES` in place of the app's list, synthesized under cdk-nag, and the module
    that created each resource."""
    from rhi import config
    from rhi.pipeline.spikes import SpikeJob

    example = config.load({"RHI_CONFIG": "example"})
    jobs = [SpikeJob(name, script) for name, script in TWO_SPIKES]
    return spike_app(cdk, read_app, tmp_path_factory.mktemp("spikes"), example, jobs)


def found_spikes(templates: Templates) -> list[tuple[str, str, str | None, str | None]]:
    return [(path, *job) for path, template in sorted(templates.items()) for job in spike_jobs(template)]


def test_the_spike_jobs_are_those_of_the_list(templates: dict[str, dict[str, Any]]) -> None:
    from rhi.pipeline.spikes import JOBS

    # The rules hold every job of the app's list: each is found, by its name, with its role.
    found = found_spikes(templates)
    assert sorted(name for _, _, name, _ in found if name is not None) == sorted(job.project_name for job in JOBS)
    assert all(role is not None for _, _, _, role in found)


def test_two_spike_jobs_keep_the_rules(two_spikes: tuple[Templates, dict[tuple[str, str], str]]) -> None:
    spikes, created_by = two_spikes
    found = found_spikes(spikes)
    assert sorted(str(name) for _, _, name, _ in found) == [f"rhi-spike-{name}" for name, _ in TWO_SPIKES]
    ((path, role),) = {(path, role) for path, _, _, role in found}
    assert role is not None
    # The rules found what the role may read: the stage's pool-state table and its workspace's tag.
    assert pool_state_tables(spikes) and stage_tags(spikes) == {"Rhi"}
    assert all(spike_resources(spikes, spikes[path], project)["logs"] for _, project, _, _ in found)
    # And the pools whose instances it may send the contract check to, by the tag they launch with.
    assert pool_tags(spikes) == {"coursework", "mock"}
    assert breaches(spikes, created_by) == []


@pytest.mark.parametrize("stage", ["parked", "no pool"])
def test_a_stage_that_launches_no_instance_keeps_the_rules(
    stage: str,
    cdk: ModuleType,
    read_app: Callable[[Any, Path], tuple[Templates, dict[tuple[str, str], str]]],
    tmp_path: Path,
) -> None:
    # Parked, the stage keeps its pools in the configuration and holds no launch template; with no
    # pool, there is none to name. Either way the role names no instance, and keeps the rules.
    import tomllib

    from rhi import config

    raw = tomllib.loads((Path(__file__).resolve().parents[2] / "config.example.toml").read_text(encoding="utf-8"))
    if stage == "parked":
        raw["parked"] = True
    else:
        raw["pools"] = {}
        raw.pop("default_pool", None)
    built, _ = spike_app(cdk, read_app, tmp_path, config.parse(raw, "example"))
    assert pool_tags(built) == set()
    assert spike_breaches(built) == []


def the_spike_role(templates: Templates) -> tuple[Mapping[str, Any], dict[str, Any]]:
    """The template of the spike jobs and the policy document of their role."""
    ((path, role),) = {(path, role) for path, _, _, role in found_spikes(templates)}
    template = templates[path]
    (policy,) = [p for _, _, p, _ in resources({"": template}, "AWS::IAM::Policy") if {"Ref": role} in p["Roles"]]
    return template, policy["PolicyDocument"]


def a_statement(action: str, resource: str, condition: dict[str, Any] | None = None) -> Callable[[Templates], None]:
    """Allows the spike jobs' role one more action, on one resource of the deploying account."""

    def change(templates: Templates) -> None:
        _, document = the_spike_role(templates)
        statement = {"Effect": "Allow", "Action": action, "Resource": {"Fn::Sub": resource}}
        document["Statement"].append(statement | ({"Condition": condition} if condition is not None else {}))

    return change


def an_unconditioned_query(templates: Templates) -> None:
    _, document = the_spike_role(templates)
    for statement in document["Statement"]:
        statement.pop("Condition", None)


def a_managed_policy(templates: Templates) -> None:
    ((path, role),) = {(path, role) for path, _, _, role in found_spikes(templates)}
    assert role is not None
    arn = "arn:${AWS::Partition}:iam::aws:policy/ReadOnlyAccess"
    templates[path]["Resources"][role]["Properties"]["ManagedPolicyArns"] = [{"Fn::Sub": arn}]


def a_webhook(templates: Templates) -> None:
    path, project, _, _ = found_spikes(templates)[0]
    templates[path]["Resources"][project]["Properties"]["Triggers"] = {"Webhook": True}


def a_target(kind: str, *, elsewhere: bool = False) -> Callable[[Templates], None]:
    """A rule or a schedule, every night, whose target is the first spike job: by a reference in the
    job's own template, or, `elsewhere`, by the job's ARN in a template of the stage."""

    def change(templates: Templates) -> None:
        path, project, name, _ = found_spikes(templates)[0]
        arn: Any = {"Fn::GetAtt": [project, "Arn"]}
        if elsewhere:
            path = next(other for other in sorted(templates) if other != path)
            arn = {"Fn::Sub": f"arn:${{AWS::Partition}}:codebuild:${{AWS::Region}}:${{AWS::AccountId}}:project/{name}"}
        if kind == "AWS::Events::Rule":
            properties = {"ScheduleExpression": "rate(1 day)", "Targets": [{"Arn": arn, "Id": "Spike"}]}
        else:
            properties = {
                "ScheduleExpression": "rate(1 day)",
                "FlexibleTimeWindow": {"Mode": "OFF"},
                "Target": {"Arn": arn},
            }
        templates[path]["Resources"]["Nightly"] = {"Type": kind, "Properties": properties}

    return change


def a_universal_target(templates: Templates) -> None:
    """A schedule, every night, whose universal target calls CodeBuild's StartBuild with the first
    spike job's name in its JSON input."""
    _, _, name, _ = found_spikes(templates)[0]
    path = min(templates)
    target = {
        "Arn": "arn:aws:scheduler:::aws-sdk:codebuild:startBuild",
        "RoleArn": {"Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/Nightly"},
        "Input": json.dumps({"projectName": name}),
    }
    properties = {"ScheduleExpression": "rate(1 day)", "FlexibleTimeWindow": {"Mode": "OFF"}, "Target": target}
    templates[path]["Resources"]["Nightly"] = {"Type": "AWS::Scheduler::Schedule", "Properties": properties}


def an_action(templates: Templates) -> None:
    """A CodeBuild action of the pipeline, after the stage's deployment, that runs the first job."""
    path, project, _, _ = found_spikes(templates)[0]
    ((_, _, pipeline, _),) = resources({path: templates[path]}, "AWS::CodePipeline::Pipeline")
    kind = {"Category": "Build", "Owner": "AWS", "Provider": "CodeBuild", "Version": "1"}
    action = {"Name": "Spike", "ActionTypeId": kind, "Configuration": {"ProjectName": {"Ref": project}}, "RunOrder": 99}
    pipeline["Stages"][-1]["Actions"].append(action)


HERE_ARN = "arn:${AWS::Partition}:{}:${AWS::Region}:${AWS::AccountId}:{}"


def here(service: str, resource: str) -> str:
    return HERE_ARN.replace("{}", service, 1).replace("{}", resource, 1)


def on_pools(*pools: str) -> dict[str, Any]:
    """The condition on the tag `rhi-pool` that admits the instances of `pools`."""
    return {ON_A_POOL: {f"ssm:resourceTag/{POOL_TAG}": list(pools)}}


# The stage's pool-state table, as the spike jobs' role names it.
POOL_STATE_TABLE = here("dynamodb", "table/Rhi-Pools-TablesPoolState68A872F7-*")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(a_webhook, {SPIKE_STARTED, WEBHOOK}, id="a webhook"),
        pytest.param(a_target("AWS::Events::Rule"), {SPIKE_STARTED}, id="a rule"),
        pytest.param(a_target("AWS::Scheduler::Schedule"), {SPIKE_STARTED}, id="a schedule"),
        pytest.param(a_universal_target, {SPIKE_STARTED}, id="a schedule's universal target"),
        pytest.param(a_target("AWS::Events::Rule", elsewhere=True), {SPIKE_STARTED}, id="a rule of another stack"),
        pytest.param(an_action, {SPIKE_STARTED}, id="a pipeline's action"),
        pytest.param(
            a_statement("autoscaling:SetDesiredCapacity", "*"), {SPIKES_MORE}, id="setting a group's capacity"
        ),
        pytest.param(
            a_statement("ec2:StartInstances", here("ec2", "instance/*")),
            {SPIKES_MORE, STARTS_INSTANCES},
            id="starting an instance",
        ),
        pytest.param(
            a_statement("ec2:StopInstances", here("ec2", "instance/*")), {SPIKES_MORE}, id="stopping an instance"
        ),
        pytest.param(a_statement("iam:PassRole", "*"), {SPIKES_MORE}, id="an action of IAM"),
        pytest.param(
            a_statement("secretsmanager:GetSecretValue", here("secretsmanager", f"secret:{CANARY_SECRET}-??????")),
            {SPIKES_MORE},
            id="reading another secret",
        ),
        pytest.param(
            a_statement("secretsmanager:*", here("secretsmanager", f"secret:{SPIKE_SECRET}-??????")),
            {SPIKES_MORE},
            id="every action on the spikes' secret",
        ),
        pytest.param(
            a_statement("dynamodb:PutItem", POOL_STATE_TABLE, of_pool("coursework")),
            {SPIKES_MORE},
            id="writing the coursework pool's items",
        ),
        pytest.param(
            a_statement("dynamodb:PutItem", POOL_STATE_TABLE), {SPIKES_MORE}, id="a write that names no partition key"
        ),
        pytest.param(
            a_statement("dynamodb:PutItem", POOL_STATE_TABLE, of_pool(MOCK_POOL, "coursework")),
            {SPIKES_MORE},
            id="writing the mock pool's items and another's",
        ),
        pytest.param(
            a_statement("dynamodb:DeleteItem", POOL_STATE_TABLE, of_pool(MOCK_POOL)),
            {SPIKES_MORE},
            id="deleting the mock pool's items",
        ),
        pytest.param(
            a_statement("dynamodb:PutItem", here("dynamodb", "table/*"), of_pool(MOCK_POOL)),
            {SPIKES_MORE},
            id="writing the mock pool's items of every table",
        ),
        pytest.param(
            a_statement("dynamodb:Query", here("dynamodb", "table/*")), {SPIKES_MORE}, id="reading every table"
        ),
        pytest.param(an_unconditioned_query, {SPIKES_MORE}, id="every workspace"),
        pytest.param(
            a_statement("ssm:GetParametersByPath", here("ssm", "parameter/rhi/*")), {SPIKES_MORE}, id="other parameters"
        ),
        pytest.param(
            a_statement("ssm:SendCommand", here("ec2", "instance/*")),
            {SPIKES_MORE},
            id="sending the contract check to every instance",
        ),
        pytest.param(
            a_statement("ssm:SendCommand", here("ec2", "instance/*"), on_pools("coursework", "another")),
            {SPIKES_MORE},
            id="sending it to an instance of no pool",
        ),
        pytest.param(
            a_statement("ssm:SendCommand", here("ssm", "document/AWS-RunShellScript")),
            {SPIKES_MORE},
            id="sending another document",
        ),
        pytest.param(
            a_statement("ssm:SendCommand", "*", on_pools("coursework")), {SPIKES_MORE}, id="sending on every resource"
        ),
        pytest.param(a_statement("ssm:GetCommandInvocation", "*"), {SPIKES_MORE}, id="another action of Run Command"),
        pytest.param(a_statement("ec2:DescribeInstances", "*"), {SPIKES_MORE}, id="describing the instances"),
    ],
)
def test_each_rule_on_the_spike_jobs_refuses_its_breach(
    two_spikes: tuple[Templates, dict[tuple[str, str], str]], change: Callable[[Templates], None], expected: set[str]
) -> None:
    spikes, created_by = two_spikes
    changed = json.loads(json.dumps(spikes))
    change(changed)
    assert refused(changed, created_by) == expected


def test_a_spike_role_with_a_managed_policy_may_do_more(
    two_spikes: tuple[Templates, dict[tuple[str, str], str]],
) -> None:
    spikes, created_by = two_spikes
    changed = json.loads(json.dumps(spikes))
    a_managed_policy(changed)
    assert SPIKES_MORE in refused(changed, created_by)


def the_canary(templates: Templates) -> tuple[Mapping[str, Any], str, str | None, str, dict[str, Any]]:
    """The template of the canary, its project, its project's role, its schedule and the schedule's
    one target."""
    (template,) = [template for template in templates.values() if canaries(template)]
    ((project, role),) = canaries(template)
    ((schedule, (target,)),) = canary_schedules(template)
    return template, project, role, schedule, target


def test_the_canary_is_held_by_its_rules(templates: dict[str, dict[str, Any]]) -> None:
    # The rules find the app's canary, its role and its one schedule, which starts it alone.
    template, project, role, _, target = the_canary(templates)
    assert role is not None
    assert target["Arn"] == {"Fn::GetAtt": [project, "Arn"]}
    assert not starts_more_than(template, target["RoleArn"], project)
    # Its role sends measurement events, and starts no pipeline's execution.
    assert may(template, role, PUTS_EVENTS, BUS_ARN)
    assert not may(template, role, PIPELINE_STARTS, PIPELINE_ARN)
    # The rules know what each kind of resource is in the app, and the role is allowed every action
    # of the list, the three grants of its session among them: the list admits no more than the
    # job has.
    assert all(canary_resources(templates, template, project).values())
    statements = statements_of(template, role)
    assert statements is not None
    assert {action for statement in statements for action in as_list(statement["Action"])} == set(CANARY_MAY)
    by_pool = [s for s in statements if set(as_list(s["Action"])) & {"dynamodb:GetItem", "dynamodb:PutItem"}]
    assert [s["Condition"] for s in by_pool] == [OF_THE_COURSEWORK_POOL]
    assert canary_breaches(templates) == []


def a_second_target(templates: Templates) -> None:
    template, _, _, schedule, _ = the_canary(templates)
    other = {"Fn::Sub": "arn:${AWS::Partition}:codebuild:${AWS::Region}:${AWS::AccountId}:project/another-job"}
    template["Resources"][schedule]["Properties"]["Targets"].append({"Arn": other, "Id": "Another"})


def another_job(templates: Templates) -> None:
    """The schedule's one target, replaced by another job: the schedule still has its name."""
    _, _, _, _, target = the_canary(templates)
    target["Arn"] = {"Fn::Sub": "arn:${AWS::Partition}:codebuild:${AWS::Region}:${AWS::AccountId}:project/another-job"}


def the_pipeline_as_target(templates: Templates) -> None:
    template, _, _, _, target = the_canary(templates)
    ((_, pipeline, _, _),) = resources({"": template}, "AWS::CodePipeline::Pipeline")
    target["Arn"] = {
        "Fn::Sub": "arn:${AWS::Partition}:codepipeline:${AWS::Region}:${AWS::AccountId}:${" + pipeline + "}"
    }


def a_renamed_schedule(templates: Templates) -> None:
    template, _, _, schedule, _ = the_canary(templates)
    template["Resources"][schedule]["Properties"]["Name"] = "rhi-nightly"


def a_second_schedule(templates: Templates) -> None:
    template, _, _, schedule, _ = the_canary(templates)
    template["Resources"]["Nightly"] = json.loads(json.dumps(template["Resources"][schedule]))


def a_schedule_statement(action: str, resource: Any) -> Callable[[Templates], None]:
    """Allows the schedule's role one more action on one resource."""

    def change(templates: Templates) -> None:
        template, _, _, _, target = the_canary(templates)
        role = target["RoleArn"]["Fn::GetAtt"][0]
        (policy,) = [p for _, _, p, _ in resources({"": template}, "AWS::IAM::Policy") if {"Ref": role} in p["Roles"]]
        statement = {"Effect": "Allow", "Action": action, "Resource": resource}
        policy["PolicyDocument"]["Statement"].append(statement)

    return change


def the_job_s_statements(templates: Templates) -> list[dict[str, Any]]:
    """The statements of the one policy of the canary's job role, to change in place."""
    template, _, role, _, _ = the_canary(templates)
    (policy,) = [p for _, _, p, _ in resources({"": template}, "AWS::IAM::Policy") if {"Ref": role} in p["Roles"]]
    return policy["PolicyDocument"]["Statement"]


def a_job_statement(action: str, resource: Any) -> Callable[[Templates], None]:
    """Allows the canary's job role one more action on one resource."""

    def change(templates: Templates) -> None:
        the_job_s_statements(templates).append({"Effect": "Allow", "Action": action, "Resource": resource})

    return change


def on_what_it_names(
    like: str, action: str, condition: dict[str, Any] | None = None, resource: Any = None
) -> Callable[[Templates], None]:
    """Allows the canary's job role one more action, under `condition` when one is given, on what
    its own statement that allows `like` names, or on `resource` when one is given."""

    def change(templates: Templates) -> None:
        statements = the_job_s_statements(templates)
        (own,) = [statement for statement in statements if like in as_list(statement["Action"])]
        statement = {"Effect": "Allow", "Action": action, "Resource": resource or own["Resource"]}
        statements.append(statement | ({"Condition": condition} if condition is not None else {}))

    return change


def no_condition_on(action: str) -> Callable[[Templates], None]:
    """Takes the condition off the statement of the canary's job role that allows `action`."""

    def change(templates: Templates) -> None:
        (own,) = [statement for statement in the_job_s_statements(templates) if action in as_list(statement["Action"])]
        del own["Condition"]

    return change


def a_managed_job_policy(templates: Templates) -> None:
    template, _, role, _, _ = the_canary(templates)
    arn = {"Fn::Sub": "arn:${AWS::Partition}:iam::aws:policy/AWSCodePipeline_FullAccess"}
    template["Resources"][role]["Properties"]["ManagedPolicyArns"] = [arn]


EVERY_PROJECT = {"Fn::Sub": here("codebuild", "project/*")}
EVERY_PIPELINE = {"Fn::Sub": here("codepipeline", "*")}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(a_second_target, {CANARY_STARTS_MORE}, id="a second target"),
        pytest.param(another_job, {CANARY_STARTS_MORE}, id="another job in place of the canary"),
        pytest.param(the_pipeline_as_target, {CANARY_STARTS_MORE, ANOTHER_TRIGGER}, id="the pipeline as target"),
        pytest.param(a_renamed_schedule, {CANARY_UNSCHEDULED}, id="a schedule under another name"),
        pytest.param(a_second_schedule, {CANARY_UNSCHEDULED}, id="two schedules"),
        pytest.param(
            a_schedule_statement("codebuild:StartBuild", EVERY_PROJECT), {CANARY_STARTS_MORE}, id="every project"
        ),
        pytest.param(
            a_schedule_statement("codepipeline:StartPipelineExecution", EVERY_PIPELINE),
            {CANARY_STARTS_MORE},
            id="a schedule's role that starts a pipeline",
        ),
        pytest.param(
            a_job_statement("codepipeline:StartPipelineExecution", EVERY_PIPELINE),
            {CANARY_STARTS_PIPELINES, CANARY_MORE},
            id="a job's role that starts a pipeline",
        ),
        pytest.param(
            a_job_statement("codepipeline:*", "*"),
            {CANARY_STARTS_PIPELINES, CANARY_MORE},
            id="every action of CodePipeline",
        ),
        # The session's grants: the coursework pool's items of the pool-state table, and no other's.
        pytest.param(
            on_what_it_names("dynamodb:PutItem", "dynamodb:PutItem", of_pool(MOCK_POOL)),
            {CANARY_MORE},
            id="writing another pool's items",
        ),
        pytest.param(
            on_what_it_names("dynamodb:PutItem", "dynamodb:PutItem", of_pool(COURSEWORK_POOL, MOCK_POOL)),
            {CANARY_MORE},
            id="writing the coursework pool's items and another's",
        ),
        pytest.param(
            on_what_it_names("dynamodb:PutItem", "dynamodb:PutItem"),
            {CANARY_MORE},
            id="a write that names no partition key",
        ),
        pytest.param(no_condition_on("dynamodb:PutItem"), {CANARY_MORE}, id="the session's grant with no condition"),
        pytest.param(
            on_what_it_names(
                "dynamodb:PutItem", "dynamodb:PutItem", of_pool(COURSEWORK_POOL, operator="ForAnyValue:StringEquals")
            ),
            {CANARY_MORE},
            id="a write where any key, not every key, is the coursework pool's",
        ),
        pytest.param(
            on_what_it_names("dynamodb:PutItem", "dynamodb:GetItem", of_pool(MOCK_POOL)),
            {CANARY_MORE},
            id="reading another pool's items",
        ),
        pytest.param(
            on_what_it_names("dynamodb:PutItem", "dynamodb:DeleteItem", of_pool(COURSEWORK_POOL)),
            {CANARY_MORE},
            id="deleting the coursework pool's items",
        ),
        pytest.param(
            on_what_it_names(
                "dynamodb:PutItem",
                "dynamodb:PutItem",
                of_pool(COURSEWORK_POOL),
                {"Fn::Sub": here("dynamodb", "table/*")},
            ),
            {CANARY_MORE},
            id="writing the coursework pool's items of every table",
        ),
        pytest.param(
            on_what_it_names("dynamodb:Query", "dynamodb:Query", of_pool(MOCK_POOL)),
            {CANARY_MORE},
            id="another pool's heartbeat rows",
        ),
        pytest.param(
            a_job_statement("cloudformation:DescribeStackResource", {"Fn::Sub": here("cloudformation", "stack/*")}),
            {CANARY_MORE},
            id="describing the resources of every stack",
        ),
        pytest.param(
            on_what_it_names("cloudformation:DescribeStackResource", "cloudformation:DescribeStacks"),
            {CANARY_MORE},
            id="another action on the pools stack",
        ),
        # The grants the role had: each is held too, the workspace's tag among them.
        pytest.param(no_condition_on("aps:QueryMetrics"), {CANARY_MORE}, id="every workspace"),
        pytest.param(
            on_what_it_names("aps:QueryMetrics", "aps:QueryMetrics", tagged("another-stage")),
            {CANARY_MORE},
            id="another stage's workspace",
        ),
        pytest.param(
            a_job_statement(
                "secretsmanager:GetSecretValue", {"Fn::Sub": here("secretsmanager", f"secret:{SPIKE_SECRET}-??????")}
            ),
            {CANARY_MORE},
            id="another secret",
        ),
        pytest.param(
            a_job_statement("autoscaling:SetDesiredCapacity", "*"), {CANARY_MORE}, id="an action of Auto Scaling"
        ),
    ],
)
def test_each_rule_on_the_canary_refuses_its_breach(
    templates: dict[str, dict[str, Any]],
    created_by: dict[tuple[str, str], str],
    change: Callable[[Templates], None],
    expected: set[str],
) -> None:
    changed = json.loads(json.dumps(templates))
    change(changed)
    assert refused(changed, created_by) == expected


def test_a_canary_role_with_a_managed_policy_may_start_a_pipeline(
    templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str]
) -> None:
    changed = json.loads(json.dumps(templates))
    a_managed_job_policy(changed)
    assert {CANARY_STARTS_PIPELINES, CANARY_MORE} <= refused(changed, created_by)
