"""An instance role reads no parameter and no secret other than its own pool's (system design,
section 4.3; evidence E23).

An instance role is a role EC2 may assume. Its pool is the value of its tag `rhi-pool`. The AWS
managed policy for Session Manager would let every instance read every SSM parameter, the
configuration's included. So an instance role carries no AWS managed policy, whose statements
this test cannot read, and the statements it does carry are held to these rules:

- a statement that may read a parameter names only parameters under `/rhi/pools/<own pool>/`;
- no such statement names a parameter of the configuration, `/rhi/config/`: this is reported on
  its own, because it is the reason for the rule;
- a statement that may read a secret's value names only its own pool's secrets: a secret of the
  app tagged `rhi-pool` with the pool's name or named under `/rhi/pools/<own pool>/`, or the ARN
  of a secret named so.

The statements are those of the role's inline policies and of every policy that names the role
(`AWS::IAM::Policy`, `AWS::IAM::ManagedPolicy`, `AWS::IAM::RolePolicy`), by reference or by its
name, in any template of the app. A role's name is read as IAM reads it, without regard to case,
and a name that deployment chooses may be any role's. An action is read as IAM reads it, wildcards
included, and
`NotAction` may be any action. A resource the test cannot resolve, `NotResource`, and a policy it
cannot read count against the role: the rules fail closed.

**The hosts' role allows exactly its five actions** (agent hosts design, sections 4.3 and 8.3). A
student has `sudo` on a host and can read its role's credentials, so that role may let the Systems
Manager agent register and open its channels, and nothing else. The hosts' role is the role tagged
`rhi-instance-role` with the value `hosts`: IAM reads the key of a role's tag without regard to case,
and so does this test, and it reads the value as it is written. Its statements, read as above, are
held to these rules:

- a statement that allows names only the five actions, each by its name: a wildcard, `NotAction`
  and an action that is not written out may each be another action;
- each of the five is allowed by a statement on every resource, `*` written out, and under no
  condition: a grant on a resource of its own or under a condition is not shown to reach the agent;
- no statement that denies may name one of the five: a denial is read on any resource and under any
  condition, and its wildcard, its `NotAction` that leaves the action out and its action that is
  not written out may each deny it;
- the app holds one such role, and no more: without the tag a role is not bound, so an app with no
  role so tagged is refused. A role whose tags are not written out, or one of whose tags has a key
  or a value that deployment chooses, may carry the tag: it is counted among several, and bound,
  and it is not the one role the app must hold, whose tag is written out.

**The build instance's role calls no action of DynamoDB and none of EC2** (agent hosts design,
sections 8.3 and 8.4). A build or test instance of the hosts' image runs what the recipe installs,
and its role may do nothing of the hosts table or of the keys, which are DynamoDB tables, nor of
the seats, which are EC2 security groups. AWS's instance profile policies for a build are not
attached, as no AWS managed policy is, so the role holds what its module writes out. The build
instance's role is the role tagged `rhi-instance-role` with the value `image-build`. Beside the
rules for every instance role, its statements, read as above, are held to these:

- no statement that allows names an action that may be one of DynamoDB or of EC2, read as IAM reads
  it, wildcards included, on any resource and under any condition: `NotAction` and an action that
  is not written out may each be one;
- the app holds one such role, and no more, as for the hosts' role, and its tag is read the same.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from functools import cache
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import ModuleType

    Template = Mapping[str, Any]
    Templates = Mapping[str, Template]
    # The value each stack exports under a name, with the path of the template that exports it.
    Exports = dict[str, tuple[Any, str]]

POOL_TAG = "rhi-pool"
# The tag that marks an instance role bound by its kind, and the value of the hosts' role.
ROLE_TAG = "rhi-instance-role"
HOSTS = "hosts"
# What the Systems Manager agent needs of a host: the whole of the hosts' role.
HOSTS_ACTIONS = (
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
)
EC2 = re.compile(r"ec2\.(amazonaws\.com|\$\{AWS::URLSuffix\})")

PARAMETER_READS = ("ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "ssm:GetParameterHistory")
SECRET_READS = ("secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue")
# The parameters of the configuration (`rhi.config.SSM_PREFIX`), in every partition, region and
# account, and the paths above them: `ssm:GetParametersByPath` on a path reads every level below it.
CONFIGURATION_PARAMETERS = tuple(
    "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter" + name
    for name in ("/rhi/config/*", "/rhi/config", "/rhi", "/", "")
)
# The AWS managed policies that give Session Manager what it needs, and more.
SESSION_MANAGER_POLICIES = (
    "AmazonSSMManagedInstanceCore",
    "AmazonEC2RoleforSSM",
    "AmazonSSMManagedEC2InstanceDefaultPolicy",
)
AWS_MANAGED = re.compile(r"arn:[^:]+:iam::aws:policy/(.+/)?(?P<name>[^/]+)")
# The policies of a template that give a role its statements.
ROLE_POLICIES = ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy", "AWS::IAM::RolePolicy")

OTHER_PARAMETER = "may read a parameter other than its own pool's"
CONFIGURATION = "may read the configuration's parameters"
OTHER_SECRET = "may read a secret other than its own pool's"
SESSION_MANAGER_POLICY = "carries the AWS managed Session Manager policy"
OTHER_MANAGED_POLICY = "carries an AWS managed policy, whose statements the test cannot read"
NOT_READ = "holds a policy the test cannot read"
OTHER_ACTION = "is the hosts' role, and allows an action other than its five"
NO_HOSTS_ROLE = "no role is tagged as the hosts' role"
SEVERAL_HOSTS_ROLES = "is one of several roles tagged as the hosts' role"
# The value of the build instance's role, and the services it may call no action of.
IMAGE_BUILD = "image-build"
BUILD_CALLS_NONE_OF = ("dynamodb", "ec2")
BUILD_ACTION = "is the build instance's role, and may call an action of DynamoDB or of EC2"
NO_BUILD_ROLE = "no role is tagged as the build instance's role"
SEVERAL_BUILD_ROLES = "is one of several roles tagged as the build instance's role"


def lacks(action: str) -> str:
    return f"is the hosts' role, and does not allow {action}"


SUBSTITUTION = re.compile(r"\$\{[^}]*\}")
# What begins a value that CloudFormation reads from the account when it deploys.
DYNAMIC = "{{resolve:"


class Finding(NamedTuple):
    template: str
    role: str
    problem: str


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def target(value: Any, path: str, templates: Templates, exports: Exports) -> tuple[str, str] | None:
    """The resource that `Ref` names, through an import, as `(template path, logical ID)`."""
    if isinstance(value, dict) and len(value) == 1:
        ((function, argument),) = value.items()
        if function == "Ref" and isinstance(argument, str) and argument in templates[path].get("Resources", {}):
            return path, argument
        if function == "Fn::ImportValue" and isinstance(argument, str) and argument in exports:
            exported, exporter = exports[argument]
            return target(exported, exporter, templates, exports)
    return None


def written(value: Any, path: str, templates: Templates, exports: Exports) -> str | None:
    """A value as text, with pseudo parameters as `${AWS::...}` and a parameter of the app by its
    name. None when it is built from anything else, which deployment may choose."""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Ref" and isinstance(argument, str) and argument.startswith("AWS::"):
        return "${" + argument + "}"
    if function == "Fn::Sub" and isinstance(argument, str):
        return argument if all(s.startswith("${AWS::") for s in SUBSTITUTION.findall(argument)) else None
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2 and isinstance(argument[1], list):
        parts = [written(part, path, templates, exports) for part in argument[1]]
        if isinstance(argument[0], str) and all(part is not None for part in parts):
            return argument[0].join(part for part in parts if part is not None)
        return None
    if function == "Fn::ImportValue" and isinstance(argument, str) and argument in exports:
        exported, exporter = exports[argument]
        return written(exported, exporter, templates, exports)
    found = target(value, path, templates, exports)
    if found is not None:
        resource = templates[found[0]]["Resources"][found[1]]
        name = resource.get("Properties", {}).get("Name")
        # The `Ref` of a parameter is its name.
        if resource.get("Type") == "AWS::SSM::Parameter" and isinstance(name, str):
            return name
    return None


# What a pattern is read as: a character, `*` (any text), `?` (one character), or a field, one
# value with no `:` in it, which a pseudo parameter is.
ANY, ONE, FIELD = "*", "?", "${}"


def tokens(pattern: str) -> list[str]:
    pieces = SUBSTITUTION.split(pattern)
    return [token for n, piece in enumerate(pieces) for token in ([FIELD] if n else []) + list(piece)]


def overlaps(pattern: str, other: str) -> bool:
    """Whether two resource patterns of IAM, with pseudo parameters, may name the same text."""
    first, second = tokens(pattern), tokens(other)

    def accepts(token: str, char: str) -> bool:
        return token in (ANY, ONE) or (token == FIELD and char != ":") or token == char

    @cache
    def from_(i: int, j: int) -> bool:
        a = first[i] if i < len(first) else None
        b = second[j] if j < len(second) else None
        if a is None and b is None:
            return True
        # A run that stands for no text.
        if (a in (ANY, FIELD) and from_(i + 1, j)) or (b in (ANY, FIELD) and from_(i, j + 1)):
            return True
        if a is None or b is None or (a in (ANY, FIELD) and b in (ANY, FIELD)):
            # Two runs read together: one of them may as well stand for no text, above.
            return False
        # One character both take, and what is left of each.
        if len(a) == 1 and a not in (ANY, ONE):
            shared = accepts(b, a)
        elif len(b) == 1 and b not in (ANY, ONE):
            shared = accepts(a, b)
        else:
            shared = True
        return shared and from_(i if a in (ANY, FIELD) else i + 1, j if b in (ANY, FIELD) else j + 1)

    return from_(0, 0)


def under(pool: str, service: str, kind: str) -> re.Pattern[str]:
    """An ARN of the service whose name is under the pool's prefix, written out up to it. `kind`
    is what an ARN of the service writes before a name that starts with `/`."""
    return re.compile(rf"arn:[^:*?]+:{service}:[^:]*:[^:]*:{re.escape(kind)}/rhi/pools/{re.escape(pool)}/.+")


def without_substitutions(text: str) -> str:
    return SUBSTITUTION.sub("x", text)


def resources(statement: Mapping[str, Any]) -> list[Any]:
    """The resources a statement names; `NotResource` is none that can be resolved."""
    if "Resource" not in statement:
        return [None]
    named = []
    for resource in as_list(statement["Resource"]):
        if isinstance(resource, dict) and list(resource) == ["Fn::If"] and len(resource["Fn::If"]) == 3:
            named.extend(as_list(resource["Fn::If"][1]) + as_list(resource["Fn::If"][2]))
        else:
            named.append(resource)
    return named


def may(statement: Mapping[str, Any], reads: tuple[str, ...]) -> bool:
    """Whether a statement that allows may call one of the reads."""
    if "Action" not in statement:
        return True
    return any(
        not isinstance(action, str) or fnmatchcase(read.lower(), action.lower())
        for action in as_list(statement["Action"])
        for read in reads
    )


def own_secret(resource: Any, pool: str | None, path: str, templates: Templates, exports: Exports) -> bool:
    if pool is None:
        return False
    found = target(resource, path, templates, exports)
    if found is not None:
        secret = templates[found[0]]["Resources"][found[1]]
        properties = secret.get("Properties", {})
        name = properties.get("Name")
        tags = {tag.get("Key"): tag.get("Value") for tag in properties.get("Tags", []) if isinstance(tag, dict)}
        return secret.get("Type") == "AWS::SecretsManager::Secret" and (
            tags.get(POOL_TAG) == pool or (isinstance(name, str) and name.startswith(f"/rhi/pools/{pool}/"))
        )
    text = written(resource, path, templates, exports)
    return (
        text is not None and under(pool, "secretsmanager", "secret:").fullmatch(without_substitutions(text)) is not None
    )


def problems(statement: Any, pool: str | None, path: str, templates: Templates, exports: Exports) -> list[str]:
    """What one statement of an instance role of `pool` allows that it may not."""
    if not isinstance(statement, dict) or "Effect" not in statement:
        return [NOT_READ]
    if statement["Effect"] == "Deny":
        return []
    found = []
    if may(statement, PARAMETER_READS):
        texts = [written(resource, path, templates, exports) for resource in resources(statement)]
        if pool is None or any(
            text is None or under(pool, "ssm", "parameter").fullmatch(without_substitutions(text)) is None
            for text in texts
        ):
            found.append(OTHER_PARAMETER)
        if any(text is None or any(overlaps(text, name) for name in CONFIGURATION_PARAMETERS) for text in texts):
            found.append(CONFIGURATION)
    if may(statement, SECRET_READS) and not all(
        own_secret(resource, pool, path, templates, exports) for resource in resources(statement)
    ):
        found.append(OTHER_SECRET)
    return found


def is_an_instance_role(resource: Mapping[str, Any]) -> bool:
    if resource.get("Type") != "AWS::IAM::Role":
        return False
    trust = resource.get("Properties", {}).get("AssumeRolePolicyDocument", {})
    return any(
        isinstance(statement, dict)
        and isinstance(statement.get("Principal"), dict)
        and any(
            (text := written(service, "", {"": {}}, {})) is not None and EC2.fullmatch(text)
            for service in as_list(statement["Principal"].get("Service", []))
        )
        for statement in as_list(trust.get("Statement", []))
    )


def instance_roles(templates: Templates) -> list[tuple[str, str]]:
    """Every instance role of the templates, as `(template path, logical ID)`."""
    return [
        (path, logical_id)
        for path, template in templates.items()
        for logical_id, resource in template.get("Resources", {}).items()
        if is_an_instance_role(resource)
    ]


def names(name: Any, path: str, role: tuple[str, str], templates: Templates, exports: Exports) -> bool:
    """Whether an entry of a policy's `Roles`, read in the template at `path`, may name the role:
    by reference, or by the physical name the role is given, which IAM reads without regard to
    case. A name chosen at deployment or read from the account, or one set against a role name the
    test cannot read, may be any role's."""
    found = target(name, path, templates, exports)
    if found is not None:
        return found == role
    text = written(name, path, templates, exports)
    if text is None or DYNAMIC in text:
        return True
    properties = templates[role[0]]["Resources"][role[1]].get("Properties", {})
    if "RoleName" not in properties:
        # CloudFormation makes the name up when the role is created: no text written before may name it.
        return False
    role_name = written(properties["RoleName"], role[0], templates, exports)
    return role_name is None or DYNAMIC in role_name or overlaps(text.lower(), role_name.lower())


def exports_of(templates: Templates) -> Exports:
    return {
        output["Export"]["Name"]: (output.get("Value"), path)
        for path, template in templates.items()
        for output in template.get("Outputs", {}).values()
        if isinstance(output.get("Export", {}).get("Name"), str)
    }


def tags_of(properties: Mapping[str, Any]) -> dict[Any, Any]:
    """The tags whose key is written out: a key that deployment chooses names no pool."""
    tags = properties.get("Tags", [])
    return {
        tag["Key"]: tag.get("Value")
        for tag in (tags if isinstance(tags, list) else [])
        if isinstance(tag, dict) and isinstance(tag.get("Key"), str)
    }


def held(role: tuple[str, str], templates: Templates, exports: Exports) -> tuple[list[tuple[Any, str]], list[str]]:
    """What a role holds: each policy document, with the template it is read in, and what is wrong
    with each managed policy whose statements the test cannot read. The documents are those of the
    role's inline policies and of every policy that names the role or that the role names."""
    path, logical_id = role
    properties = templates[path]["Resources"][logical_id].get("Properties", {})
    documents = [
        (policy.get("PolicyDocument") if isinstance(policy, dict) else None, path)
        for policy in as_list(properties.get("Policies", []))
    ]
    not_read = []
    for arn in as_list(properties.get("ManagedPolicyArns", [])):
        policy = target(arn, path, templates, exports)
        text = written(arn, path, templates, exports)
        managed = AWS_MANAGED.fullmatch(without_substitutions(text)) if text is not None else None
        if policy is not None and templates[policy[0]]["Resources"][policy[1]].get("Type") == "AWS::IAM::ManagedPolicy":
            continue  # Read below, as a policy that names the role.
        if managed is not None and managed["name"] in SESSION_MANAGER_POLICIES:
            not_read.append(SESSION_MANAGER_POLICY)
        elif managed is not None:
            not_read.append(OTHER_MANAGED_POLICY)
        else:
            not_read.append(NOT_READ)
    for other, template in templates.items():
        for policy_id, resource in template.get("Resources", {}).items():
            if resource.get("Type") not in ROLE_POLICIES:
                continue
            policy_properties = resource.get("Properties", {})
            # The roles of a policy, and the one role of a role policy.
            given = as_list(policy_properties.get("Roles", [])) + (
                [policy_properties["RoleName"]] if "RoleName" in policy_properties else []
            )
            named = any(names(name, other, role, templates, exports) for name in given)
            attached = [
                target(arn, path, templates, exports) for arn in as_list(properties.get("ManagedPolicyArns", []))
            ]
            if named or (other, policy_id) in attached:
                documents.append((policy_properties.get("PolicyDocument"), other))
    return documents, not_read


def statements_of(document: Any) -> list[Any]:
    """The statements of a policy document; one that cannot be read, when the document cannot."""
    return as_list(document.get("Statement")) if isinstance(document, dict) else [None]


def violations(templates: Templates) -> list[Finding]:
    """Every rule an instance role of the templates breaks."""
    exports = exports_of(templates)
    found = []
    for role in instance_roles(templates):
        path, logical_id = role
        pool = tags_of(templates[path]["Resources"][logical_id].get("Properties", {})).get(POOL_TAG)
        documents, not_read = held(role, templates, exports)
        found.extend(Finding(path, logical_id, problem) for problem in not_read)
        found.extend(
            Finding(path, logical_id, problem)
            for document, where in documents
            for statement in statements_of(document)
            for problem in problems(statement, pool if isinstance(pool, str) else None, where, templates, exports)
        )
    return list(dict.fromkeys(found))


def allows(statement: Mapping[str, Any], action: str) -> bool:
    """Whether a statement that allows is shown to allow the action, read as IAM reads it, on every
    resource and under no condition. `NotResource`, a resource that is not `*` written out and any
    condition may each leave the agent's call out."""
    if "Condition" in statement or "*" not in as_list(statement.get("Resource", [])):
        return False
    if "Action" in statement:
        return any(
            isinstance(named, str) and fnmatchcase(action.lower(), named.lower())
            for named in as_list(statement["Action"])
        )
    return all(
        isinstance(named, str) and not fnmatchcase(action.lower(), named.lower())
        for named in as_list(statement.get("NotAction", [None]))
    )


def denies(statement: Mapping[str, Any], action: str) -> bool:
    """Whether a statement that denies may deny the action, on any resource and under any condition."""
    if "Action" in statement:
        return any(
            not isinstance(named, str) or fnmatchcase(action.lower(), named.lower())
            for named in as_list(statement["Action"])
        )
    return not any(
        isinstance(named, str) and fnmatchcase(action.lower(), named.lower())
        for named in as_list(statement.get("NotAction", []))
    )


def chosen_later(value: Any) -> bool:
    """Whether deployment chooses a tag's key or value: one that is not written out, or that
    CloudFormation reads from the account."""
    return not isinstance(value, str) or DYNAMIC in value


def is_the_key(key: str) -> bool:
    """Whether a key written out is `rhi-instance-role`, as IAM reads the key of a role's tag:
    without regard to case."""
    return key.lower() == ROLE_TAG.lower()


def may_be_tagged(properties: Mapping[str, Any], kind: str) -> bool:
    """Whether a role carries the tag `rhi-instance-role` with the value `kind`, or may."""
    tags = properties.get("Tags", [])
    return not isinstance(tags, list) or any(
        not isinstance(tag, dict)
        or (
            (chosen_later(tag.get("Key")) or is_the_key(tag["Key"]))
            and (chosen_later(tag.get("Value")) or tag["Value"] == kind)
        )
        for tag in tags
    )


def is_tagged(properties: Mapping[str, Any], kind: str) -> bool:
    """Whether a role is shown to carry the tag `rhi-instance-role` with the value `kind`: its
    key and its value are written out."""
    tags = properties.get("Tags", [])
    return isinstance(tags, list) and any(
        isinstance(tag, dict)
        and not chosen_later(tag.get("Key"))
        and is_the_key(tag["Key"])
        and tag.get("Value") == kind
        for tag in tags
    )


def roles_tagged(templates: Templates, kind: str) -> list[tuple[str, str]]:
    """Every role that is or may be tagged `rhi-instance-role` with the value `kind`, as
    `(template path, logical ID)`."""
    return [
        (path, logical_id)
        for path, template in templates.items()
        for logical_id, resource in template.get("Resources", {}).items()
        if resource.get("Type") == "AWS::IAM::Role" and may_be_tagged(resource.get("Properties", {}), kind)
    ]


def none_shown(templates: Templates, roles: list[tuple[str, str]], kind: str) -> bool:
    """Whether none of the roles is shown to carry the tag with the value `kind`: a role that only
    may carry it does not show the app holds the role the rule binds."""
    return not any(
        is_tagged(templates[path]["Resources"][logical_id].get("Properties", {}), kind) for path, logical_id in roles
    )


def hosts_violations(templates: Templates) -> list[Finding]:
    """Every way the templates do not hold one hosts' role that allows exactly its five actions."""
    exports = exports_of(templates)
    roles = roles_tagged(templates, HOSTS)
    five = {action.lower() for action in HOSTS_ACTIONS}
    found = [Finding("", "", NO_HOSTS_ROLE)] if none_shown(templates, roles, HOSTS) else []
    for role in roles:
        documents, wrong = held(role, templates, exports)
        if len(roles) > 1:
            wrong.append(SEVERAL_HOSTS_ROLES)
        allowing, denying = [], []
        for document, _ in documents:
            for statement in statements_of(document):
                if not isinstance(statement, dict) or "Effect" not in statement:
                    wrong.append(NOT_READ)
                else:
                    (denying if statement["Effect"] == "Deny" else allowing).append(statement)
        if any(
            not isinstance(named, str) or named.lower() not in five
            for statement in allowing
            for named in as_list(statement.get("Action", [None]))
        ):
            wrong.append(OTHER_ACTION)
        # A denial overrides: an action a statement may deny is not allowed, whatever allows it.
        wrong.extend(
            lacks(action)
            for action in HOSTS_ACTIONS
            if not any(allows(statement, action) for statement in allowing)
            or any(denies(statement, action) for statement in denying)
        )
        found.extend(Finding(*role, problem) for problem in wrong)
    return list(dict.fromkeys(found))


def may_be_of(action: Any, service: str) -> bool:
    """Whether an action a statement names may be one of the service, read as IAM reads it: one
    that is not written out, or that CloudFormation reads from the account, may be."""
    return not isinstance(action, str) or DYNAMIC in action or overlaps(action.lower(), f"{service}:*")


def build_violations(templates: Templates) -> list[Finding]:
    """Every way the templates do not hold one build instance's role that calls no action of
    DynamoDB and none of EC2."""
    exports = exports_of(templates)
    roles = roles_tagged(templates, IMAGE_BUILD)
    found = [Finding("", "", NO_BUILD_ROLE)] if none_shown(templates, roles, IMAGE_BUILD) else []
    for role in roles:
        documents, wrong = held(role, templates, exports)
        if len(roles) > 1:
            wrong.append(SEVERAL_BUILD_ROLES)
        for document, _ in documents:
            for statement in statements_of(document):
                if not isinstance(statement, dict) or "Effect" not in statement:
                    wrong.append(NOT_READ)
                elif statement["Effect"] != "Deny" and any(
                    may_be_of(action, service)
                    for action in as_list(statement.get("Action", [None]))
                    for service in BUILD_CALLS_NONE_OF
                ):
                    wrong.append(BUILD_ACTION)
        found.extend(Finding(*role, problem) for problem in wrong)
    return list(dict.fromkeys(found))


def test_the_apps_instance_roles_read_only_their_own_pools(templates: Templates) -> None:
    assert instance_roles(templates), "the app has no instance role"
    assert violations(templates) == []


def test_the_hosts_role_allows_exactly_its_five_actions(templates: Templates) -> None:
    assert hosts_violations(templates) == []


def test_the_build_instance_role_calls_no_action_of_dynamodb_or_ec2(templates: Templates) -> None:
    assert build_violations(templates) == []
    # The role the rule binds is one the rules for every instance role read too.
    assert set(roles_tagged(templates, IMAGE_BUILD)) <= set(instance_roles(templates))


def built(cdk: ModuleType, build: Any) -> Templates:
    """The template of a stack, built in the test, that holds the mock pool's instance role, which
    `build(stack, role)` gives what it reads."""
    stack = cdk.Stack()
    role = cdk.aws_iam.Role(stack, "Role", assumed_by=cdk.aws_iam.ServicePrincipal("ec2.amazonaws.com"))
    cdk.Tags.of(role).add(POOL_TAG, "mock")
    build(stack, role)
    return {"built.template.json": cdk.assertions.Template.from_stack(stack).to_json()}


def problems_of(templates: Templates) -> list[str]:
    return [finding.problem for finding in violations(templates)]


def test_detects_the_managed_policy(cdk: ModuleType) -> None:
    iam = cdk.aws_iam
    managed = iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")
    assert problems_of(built(cdk, lambda _, role: role.add_managed_policy(managed))) == [SESSION_MANAGER_POLICY]
    # A policy written in the stack, with the five actions of the session, is read instead.
    session = iam.PolicyStatement(
        actions=["ssm:UpdateInstanceInformation", "ssmmessages:OpenDataChannel"], resources=["*"]
    )
    assert (
        problems_of(built(cdk, lambda stack, role: iam.Policy(stack, "Session", statements=[session], roles=[role])))
        == []
    )
    another = iam.ManagedPolicy.from_aws_managed_policy_name("CloudWatchAgentServerPolicy")
    assert problems_of(built(cdk, lambda _, role: role.add_managed_policy(another))) == [OTHER_MANAGED_POLICY]


def test_detects_another_pools_secret(cdk: ModuleType) -> None:
    def reads(own: bool) -> Any:
        def build(stack: Any, role: Any) -> None:
            mine = cdk.aws_secretsmanager.Secret(stack, "Mine", secret_name="/rhi/pools/mock/key")
            theirs = cdk.aws_secretsmanager.Secret(stack, "Theirs")
            cdk.Tags.of(theirs).add(POOL_TAG, "other")
            (mine if own else theirs).grant_read(role)

        return build

    assert problems_of(built(cdk, reads(own=True))) == []
    assert problems_of(built(cdk, reads(own=False))) == [OTHER_SECRET]


# The ARN of a parameter, and of a secret, by name.
def parameter(name: str) -> dict[str, str]:
    return {"Fn::Sub": "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter" + name}


def secret(name: str) -> dict[str, str]:
    return {"Fn::Sub": "arn:${AWS::Partition}:secretsmanager:${AWS::Region}:${AWS::AccountId}:secret:" + name}


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        pytest.param(
            {"Action": "ssm:GetParameter", "Resource": parameter("/rhi/pools/mock/release")}, [], id="its own"
        ),
        pytest.param(
            {"Action": "ssm:GetParameter", "Resource": {"Fn::Join": ["", [parameter(""), {"Ref": "Release"}]]}},
            [],
            id="its own, by reference",
        ),
        pytest.param(
            {"Action": "ssm:GetParameters", "Resource": parameter("/rhi/pools/other/release")},
            [OTHER_PARAMETER],
            id="another pool's",
        ),
        pytest.param(
            {"Action": "ssm:GetParameter", "Resource": parameter("/rhi/pools/mock*")},
            [OTHER_PARAMETER],
            id="a prefix of its pool's name",
        ),
        pytest.param(
            {"Action": "ssm:GetParametersByPath", "Resource": parameter("/rhi/config/domain")},
            [OTHER_PARAMETER, CONFIGURATION],
            id="the configuration's",
        ),
        pytest.param(
            {"Action": "ssm:GetParametersByPath", "Resource": parameter("/rhi")},
            [OTHER_PARAMETER, CONFIGURATION],
            id="a path above the configuration's",
        ),
        pytest.param({"Action": "ssm:Get*", "Resource": "*"}, [OTHER_PARAMETER, CONFIGURATION], id="every parameter"),
        pytest.param(
            {"NotAction": "iam:*", "Resource": parameter("/rhi/*")},
            [OTHER_PARAMETER, CONFIGURATION, OTHER_SECRET],
            id="every action but some",
        ),
        pytest.param(
            {"Action": "ssm:GetParameter", "Resource": {"Ref": "Chosen"}},
            [OTHER_PARAMETER, CONFIGURATION],
            id="a parameter chosen at deployment",
        ),
        pytest.param(
            {"Action": "secretsmanager:GetSecretValue", "Resource": secret("/rhi/pools/mock/key-AbCdEf")},
            [],
            id="its own secret, by ARN",
        ),
        pytest.param(
            {"Action": "secretsmanager:*", "Resource": secret("/rhi/pools/other/key-AbCdEf")},
            [OTHER_SECRET],
            id="another pool's secret, by ARN",
        ),
        pytest.param({"Action": "ssm:PutParameter", "Resource": "*"}, [], id="no read"),
    ],
)
def test_detects_a_read_of_another_pools_parameter_or_secret(statement: dict[str, Any], expected: list[str]) -> None:
    role = {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "AssumeRolePolicyDocument": {
                "Statement": [
                    {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}
                ]
            },
            "Tags": [{"Key": POOL_TAG, "Value": "mock"}],
            "Policies": [{"PolicyName": "Built", "PolicyDocument": {"Statement": [{"Effect": "Allow"} | statement]}}],
        },
    }
    release = {"Type": "AWS::SSM::Parameter", "Properties": {"Name": "/rhi/pools/mock/release", "Type": "String"}}
    template = {"Parameters": {"Chosen": {"Type": "String"}}, "Resources": {"Role": role, "Release": release}}
    assert problems_of({"built.template.json": template}) == expected


@pytest.mark.parametrize("kind", ["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"])
@pytest.mark.parametrize(
    ("named", "expected"),
    [
        pytest.param("mock-instance", [OTHER_PARAMETER, CONFIGURATION], id="its name"),
        pytest.param({"Ref": "Chosen"}, [OTHER_PARAMETER, CONFIGURATION], id="a name chosen at deployment"),
        pytest.param("another-role", [], id="another role's name"),
    ],
)
def test_reads_a_policy_that_names_the_role_by_its_name(kind: str, named: Any, expected: list[str]) -> None:
    role = {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "RoleName": "mock-instance",
            "AssumeRolePolicyDocument": {
                "Statement": [
                    {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}
                ]
            },
            "Tags": [{"Key": POOL_TAG, "Value": "mock"}],
        },
    }
    read = {"Effect": "Allow", "Action": "ssm:GetParameter", "Resource": parameter("/rhi/config/domain")}
    policy = {"Type": kind, "Properties": {"Roles": [named], "PolicyDocument": {"Statement": [read]}}}
    template = {"Parameters": {"Chosen": {"Type": "String"}}, "Resources": {"Role": role, "Policy": policy}}
    assert problems_of({"built.template.json": template}) == expected


def hosts_template(*roles: list[dict[str, Any]], tag: str = HOSTS) -> Templates:
    """A template with one instance role for each list of statements, each role tagged
    `rhi-instance-role` with `tag` and holding its statements in a policy that names it."""
    trust = {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}
    resources: dict[str, Any] = {}
    for number, statements in enumerate(roles):
        resources[f"Role{number}"] = {
            "Type": "AWS::IAM::Role",
            "Properties": {
                "AssumeRolePolicyDocument": {"Statement": [trust]},
                "Tags": [{"Key": ROLE_TAG, "Value": tag}],
            },
        }
        resources[f"Policy{number}"] = {
            "Type": "AWS::IAM::Policy",
            "Properties": {"Roles": [{"Ref": f"Role{number}"}], "PolicyDocument": {"Statement": statements}},
        }
    return {"built.template.json": {"Resources": resources}}


def tagged_only(statements: list[dict[str, Any]], key: Any, value: Any) -> Templates:
    """One role with the statements, its one tag `key` and `value`."""
    given = hosts_template(statements)
    given["built.template.json"]["Resources"]["Role0"]["Properties"]["Tags"] = [{"Key": key, "Value": value}]
    return given


def allow(*actions: str) -> dict[str, Any]:
    return {"Effect": "Allow", "Action": list(actions), "Resource": "*"}


def deny(**named: Any) -> dict[str, Any]:
    return {"Effect": "Deny", "Resource": "*"} | named


def five(*also: str, without: str = "") -> dict[str, Any]:
    """A statement that allows the five actions, `without` one of them, and `also` others."""
    return allow(*(action for action in HOSTS_ACTIONS if action != without), *also)


CHANNEL = "ssmmessages:OpenDataChannel"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        pytest.param(hosts_template([five()]), [], id="exactly its five"),
        pytest.param(hosts_template([five("ssm:GetParameter")]), [OTHER_ACTION], id="also ssm:GetParameter"),
        pytest.param(hosts_template([five(), allow("s3:GetObject")]), [OTHER_ACTION], id="also s3:GetObject"),
        pytest.param(
            hosts_template([five("ssm:*", without="ssm:UpdateInstanceInformation")]),
            [OTHER_ACTION],
            id="ssm:* in place of ssm:UpdateInstanceInformation",
        ),
        pytest.param(
            hosts_template([five(without="ssmmessages:OpenDataChannel")]),
            [lacks("ssmmessages:OpenDataChannel")],
            id="without ssmmessages:OpenDataChannel",
        ),
        pytest.param(
            hosts_template([{"Effect": "Allow", "NotAction": "iam:*", "Resource": "*"}]),
            [OTHER_ACTION],
            id="NotAction",
        ),
        pytest.param(
            hosts_template([five(without=CHANNEL), allow(CHANNEL) | {"Resource": "arn:aws:s3:::example.com"}]),
            [lacks(CHANNEL)],
            id="ssmmessages:OpenDataChannel on one bucket only",
        ),
        pytest.param(
            hosts_template([five(without=CHANNEL), allow(CHANNEL) | {"Resource": {"Ref": "Chosen"}}]),
            [lacks(CHANNEL)],
            id="ssmmessages:OpenDataChannel on a resource chosen at deployment",
        ),
        pytest.param(
            hosts_template([five(without=CHANNEL), {"Effect": "Allow", "Action": CHANNEL, "NotResource": "*"}]),
            [lacks(CHANNEL)],
            id="ssmmessages:OpenDataChannel on NotResource",
        ),
        pytest.param(
            hosts_template(
                [five(without=CHANNEL), allow(CHANNEL) | {"Condition": {"Bool": {"aws:SecureTransport": "true"}}}]
            ),
            [lacks(CHANNEL)],
            id="ssmmessages:OpenDataChannel under a condition",
        ),
        pytest.param(
            hosts_template([five(), allow(CHANNEL) | {"Resource": "arn:aws:s3:::example.com"}]),
            [],
            id="one of the five on a resource also",
        ),
        pytest.param(
            hosts_template([five(), deny(Action="ssmmessages:OpenDataChannel")]),
            [lacks("ssmmessages:OpenDataChannel")],
            id="ssmmessages:OpenDataChannel denied",
        ),
        pytest.param(
            hosts_template([five(), deny(Action=["ssmmessages:Open*"])]),
            [lacks("ssmmessages:OpenControlChannel"), lacks("ssmmessages:OpenDataChannel")],
            id="a wildcard denied",
        ),
        pytest.param(
            hosts_template([five(), deny(NotAction="ssmmessages:*")]),
            [lacks("ssm:UpdateInstanceInformation")],
            id="every action but some denied",
        ),
        pytest.param(hosts_template([five(), deny(Action="s3:*")]), [], id="another action denied"),
        # A role marked under the same key with another value is not the hosts' role.
        pytest.param(hosts_template([five()], tag="build"), [NO_HOSTS_ROLE], id="no hosts' role"),
        pytest.param(
            hosts_template([five()], [five()]), [SEVERAL_HOSTS_ROLES, SEVERAL_HOSTS_ROLES], id="two hosts' roles"
        ),
        # A role that only may carry the tag does not show the app holds the hosts' role.
        pytest.param(
            tagged_only([five()], ROLE_TAG, {"Ref": "Kind"}), [NO_HOSTS_ROLE], id="only a value deployment chooses"
        ),
    ],
)
def test_detects_each_breach_of_the_hosts_role(given: Templates, expected: list[str]) -> None:
    assert [finding.problem for finding in hosts_violations(given)] == expected


TABLE = "arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:table/Hosts"
# What the build instance's role holds: the agent's channels, Image Builder's tooling and its log.
A_BUILD = [
    five(),
    allow("s3:GetObject") | {"Resource": "arn:aws:s3:::ec2imagebuilder*"},
    allow("logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents") | {"Resource": {"Ref": "Chosen"}},
]


def build_template(*also: dict[str, Any]) -> Templates:
    return hosts_template([*A_BUILD, *also], tag=IMAGE_BUILD)


def as_a_role_policy(given: Templates) -> Templates:
    """The same templates, the first role's policy written as a role policy."""
    policy = given["built.template.json"]["Resources"]["Policy0"]
    policy["Type"] = "AWS::IAM::RolePolicy"
    (policy["Properties"]["RoleName"],) = policy["Properties"].pop("Roles")
    return given


def with_a_second_tag(key: Any, value: Any) -> Templates:
    """Two roles, the first the build instance's and the second tagged with `key` and `value`."""
    given = hosts_template(A_BUILD, A_BUILD, tag=IMAGE_BUILD)
    given["built.template.json"]["Resources"]["Role1"]["Properties"]["Tags"] = [{"Key": key, "Value": value}]
    return given


def named_by(name: Any) -> Templates:
    """The build instance's role, named `BuildRole` and allowed an action of EC2 by a role policy
    that gives `name` as its role's."""
    given = as_a_role_policy(build_template(allow("ec2:DescribeImages")))
    held = given["built.template.json"]["Resources"]
    held["Role0"]["Properties"]["RoleName"] = "BuildRole"
    held["Policy0"]["Properties"]["RoleName"] = name
    return given


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        pytest.param(build_template(), [], id="its channels, the tooling and its log"),
        pytest.param(
            build_template(allow("dynamodb:GetItem") | {"Resource": {"Fn::Sub": TABLE}}),
            [BUILD_ACTION],
            id="dynamodb:GetItem on a table",
        ),
        pytest.param(
            build_template(allow("ec2:AuthorizeSecurityGroupIngress")),
            [BUILD_ACTION],
            id="ec2:AuthorizeSecurityGroupIngress",
        ),
        pytest.param(build_template(allow("dynamodb:*")), [BUILD_ACTION], id="dynamodb:* on every resource"),
        pytest.param(
            build_template(allow("ec2:DescribeInstances") | {"Condition": {"Bool": {"aws:SecureTransport": "true"}}}),
            [BUILD_ACTION],
            id="an action of EC2 under a condition",
        ),
        pytest.param(build_template(allow("e*:Describe*")), [BUILD_ACTION], id="a wildcard that may be of EC2"),
        pytest.param(
            build_template({"Effect": "Allow", "NotAction": "iam:*", "Resource": "*"}), [BUILD_ACTION], id="NotAction"
        ),
        pytest.param(
            as_a_role_policy(build_template(allow("dynamodb:GetItem"))),
            [BUILD_ACTION],
            id="dynamodb:GetItem in a role policy",
        ),
        pytest.param(as_a_role_policy(build_template()), [], id="what it holds, in a role policy"),
        pytest.param(
            build_template(allow("{{resolve:ssm:/example/action}}")),
            [BUILD_ACTION],
            id="an action read from the account",
        ),
        pytest.param(build_template(deny(Action="dynamodb:*")), [], id="an action of DynamoDB denied"),
        pytest.param(build_template(allow("ecr:GetAuthorizationToken")), [], id="an action of another service"),
        # A role marked under the same key with another value is not the build instance's role.
        pytest.param(hosts_template(A_BUILD), [NO_BUILD_ROLE], id="no build instance's role"),
        pytest.param(
            hosts_template(A_BUILD, A_BUILD, tag=IMAGE_BUILD),
            [SEVERAL_BUILD_ROLES, SEVERAL_BUILD_ROLES],
            id="two build instance's roles",
        ),
        pytest.param(
            with_a_second_tag(ROLE_TAG, {"Ref": "Kind"}),
            [SEVERAL_BUILD_ROLES, SEVERAL_BUILD_ROLES],
            id="a second role whose value deployment chooses",
        ),
        pytest.param(
            with_a_second_tag({"Ref": "Key"}, IMAGE_BUILD),
            [SEVERAL_BUILD_ROLES, SEVERAL_BUILD_ROLES],
            id="a second role whose key deployment chooses",
        ),
        pytest.param(
            with_a_second_tag(ROLE_TAG.upper(), IMAGE_BUILD),
            [SEVERAL_BUILD_ROLES, SEVERAL_BUILD_ROLES],
            id="a second role whose key is written in another case",
        ),
        pytest.param(with_a_second_tag(ROLE_TAG, HOSTS), [], id="a second role of another kind"),
        pytest.param(with_a_second_tag("Name", IMAGE_BUILD), [], id="a second role with the value under another key"),
        pytest.param(
            with_a_second_tag(ROLE_TAG, IMAGE_BUILD.upper()), [], id="a second role with the value in another case"
        ),
        # A role that only may carry the tag is bound, and does not show the app holds its role.
        pytest.param(
            tagged_only(A_BUILD, ROLE_TAG, {"Ref": "Kind"}), [NO_BUILD_ROLE], id="only a value deployment chooses"
        ),
        pytest.param(
            tagged_only(A_BUILD, "{{resolve:ssm:/example/key}}", IMAGE_BUILD),
            [NO_BUILD_ROLE],
            id="only a key read from the account",
        ),
        pytest.param(
            tagged_only([*A_BUILD, allow("ec2:DescribeImages")], ROLE_TAG, {"Ref": "Kind"}),
            [NO_BUILD_ROLE, BUILD_ACTION],
            id="only a value deployment chooses, and an action of EC2",
        ),
        pytest.param(tagged_only(A_BUILD, ROLE_TAG.upper(), IMAGE_BUILD), [], id="its key written in another case"),
        # A role policy names its role as IAM reads a name.
        pytest.param(named_by("BuildRole"), [BUILD_ACTION], id="a role policy that names it by its name"),
        pytest.param(named_by("buildrole"), [BUILD_ACTION], id="a role policy that names it in another case"),
        pytest.param(
            named_by("{{resolve:ssm:/example/role-name}}"),
            [BUILD_ACTION],
            id="a role policy whose role's name is read from the account",
        ),
        pytest.param(named_by("another-role"), [], id="a role policy of another role"),
    ],
)
def test_detects_each_breach_of_the_build_instance_role(given: Templates, expected: list[str]) -> None:
    assert [finding.problem for finding in build_violations(given)] == expected
