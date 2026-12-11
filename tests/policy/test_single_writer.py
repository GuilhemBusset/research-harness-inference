"""Each act with one writer has one role that may do it (system design, section 5.1; agent hosts
design, sections 5.1, 8.3 and 8.4).

**The scaler** is the only writer of a group's capacity. Section 5.1 rests on one writer: the
scaler reads a group's capacity, decides and sets it, and a second writer would undo its decisions
without its knowing. So no role of the app but the scaler function's own may set a group's
capacity, whatever else it may do. A user or a group of the app never may.

What sets a group's capacity: the actions in `CAPACITY_ACTIONS`, which change the desired, minimum
or maximum capacity, or which add or remove instances. An identity policy's `Allow` statement grants
one when an entry of its `Action` matches it (IAM's wildcards, without regard to case), or when its
`NotAction` matches none of them. An `Effect`, or an entry of `Action`, that the test cannot read
(an intrinsic, a dynamic reference) may be `Allow` and may match every action; an entry of
`NotAction` that it cannot read excludes none.

Who holds a statement: a role, user or group holds its inline policies; an `AWS::IAM::Policy` (and
the like) is held by those its `Roles`, `Users` and `Groups` name, by `Ref` (or an `Fn::Sub` of that
alone), by import or by the name a principal
of the app is given; a managed policy of the app is
held by those it names and by those that list it in their `ManagedPolicyArns`, by `Ref` in its own
template or by import from another. An AWS managed policy is read only when it is one of
`READ_AWS_MANAGED`, which grant no Auto Scaling, EC2, Systems Manager or DynamoDB action; any other
counts as granting every action on every resource, since the test cannot read it, and so does any
other attached policy the test cannot find in the app. A holder the test cannot identify counts as
well. A statement or a document under `Fn::If` is read in each of its branches.

The scaler's role is the role of the Lambda function that `src/rhi/pools/scaler.py` created
(`created_by` names it `pools_scaler`), and that module also created the role.

**The hosts.** The hosts API is the only role that may launch a host, the sweeper the only one that
may terminate one, and of the hosts' roles the host issuer is the only one that may write the keys
table. Each of the three roles is found as the scaler's is, by its module's `created_by` name in
`HOSTS_MODULES`; a module of the three that creates more than one function has no role here, since
a second function would share its rights, and is refused. Every rule holds when a role does not
exist yet, and fails closed: a role that does what only a missing role may do is a second writer.

- *Launching a host*: a statement that may call `ec2:RunInstances` on a resource that may name the
  hosts' launch template, the one named `HOSTS_LAUNCH_TEMPLATE`, unless a condition requires the
  template to carry a tag it cannot carry: a tag the template may carry in a branch of an `Fn::If`,
  or by a key the test cannot read, it may carry.
- *Terminating a host*: a statement that may call `ec2:TerminateInstances` on a resource that may
  name an instance, unless a condition requires the instance to carry a tag a host never carries
  (one but `HOST_TAG_KEYS` and AWS's own). An instance the app creates is a host when it may
  carry `HOST_TAG`: by its tags, by the hosts' launch template, by another launch template that
  tags its instances so (in a branch of an `Fn::If` too), or because the test cannot read which.
  Each statement of the sweeper that may terminate an instance, one the app creates included,
  requires `HOST_TAG`; a holder the test cannot identify may be the sweeper, or another role, and
  is held to both rules.
- *Writing the keys table*: a statement that may call one of `ITEM_WRITE_ACTIONS` on a resource
  that may name the access stack's table `Keys`, whose logical ID `stateful_logical_ids.json`
  records. The rule covers every role a module whose name starts with `hosts_` created.
- *What each role may not do*: the actions of `MAY_NOT`, on any resource and under any condition,
  but the hosts API's `ec2:CreateTags` in a launch: a condition matches `ec2:CreateAction` to
  `RunInstances` alone, and a condition, the same or another, requires the key to be present.

**How a resource is read.** Each entry of `Resource` is written out as a pattern: the partition,
the region and the account become `*`; another pseudo parameter, a template parameter or an
intrinsic the test cannot follow becomes any string; an import becomes the value its export gives,
the import's name and each export's read in its own stack (`${AWS::StackName}` is each one's, and a
name the test cannot read is any), and a read of a stack's output the value of that stack's output; a reference to a resource of
the app becomes that resource's own mark. An ARN with fields left out is read, as IAM reads it,
with `*` in each. The entry may name a target when some ARN matches both the
entry and the target's pattern (`overlaps`), and a mark of another resource of the target's type
(another launch template, another table, an instance the app creates) matches none of the target's
wildcards. So a resource names the target unless the test can read it as something else: `*`, a
pattern of every template, table or instance, a pattern of some of them, and a value the test
cannot follow all name it. A `NotResource` may name anything. A dynamic reference (`{{resolve:…}}`) is a value the test cannot
read; a read of a stack's output follows only the stack it names exactly, in the deploying
region, and the access stack is the template the assembly writes for the stack `ACCESS_STACK`.

A condition requires a tag when its key is `aws:ResourceTag/<key>` or `ec2:ResourceTag/<key>` and
its operator is `Null` with `false`, or one of `REQUIRING`: a negated operator, a form that ends in
`IfExists` or one qualified `ForAllValues` also matches a resource without the tag, and one qualified
`ForAnyValue` does not.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from functools import cached_property
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    Templates = dict[str, dict[str, Any]]
    CreatedBy = dict[tuple[str, str], str]
    Holder = tuple[str, str]

SCALER_MODULE = "pools_scaler"

CAPACITY_ACTIONS = (
    "autoscaling:SetDesiredCapacity",
    "autoscaling:UpdateAutoScalingGroup",
    "autoscaling:ExecutePolicy",
    "autoscaling:PutScalingPolicy",
    "autoscaling:PutScheduledUpdateGroupAction",
    "autoscaling:BatchPutScheduledUpdateGroupAction",
    "autoscaling:TerminateInstanceInAutoScalingGroup",
    "autoscaling:AttachInstances",
    "autoscaling:DetachInstances",
    "autoscaling:EnterStandby",
    "autoscaling:ExitStandby",
)

# AWS managed policies the app attaches that grant no Auto Scaling, EC2, Systems Manager or DynamoDB
# action, by their name.
READ_AWS_MANAGED = frozenset(
    {"service-role/AWSLambdaBasicExecutionRole", "service-role/AWSLambdaVPCAccessExecutionRole"}
)

PRINCIPALS = ("AWS::IAM::Role", "AWS::IAM::User", "AWS::IAM::Group")
POLICIES = (
    "AWS::IAM::Policy",
    "AWS::IAM::ManagedPolicy",
    "AWS::IAM::RolePolicy",
    "AWS::IAM::UserPolicy",
    "AWS::IAM::GroupPolicy",
)
UNREADABLE = ("?", "a holder the test cannot identify")
# What an AWS managed policy the test cannot read grants.
EVERYTHING = {"Effect": "Allow", "Action": "*", "Resource": "*"}

# The hosts' three single writers, by the `created_by` name of the module that creates each one's
# function and role: `src/rhi/hosts/api.py`, `sweeper.py` and `issuer.py`.
HOSTS_API = "hosts_api"
SWEEPER = "hosts_sweeper"
HOST_ISSUER = "hosts_issuer"
HOSTS_MODULES = (HOSTS_API, SWEEPER, HOST_ISSUER)
HOSTS_PREFIX = "hosts_"

# The hosts' launch template, by its fixed name (`rhi.hosts.launch_template`, written again here).
HOSTS_LAUNCH_TEMPLATE = "rhi-host"
# The tags a host carries, the only ones its launch admits; the sweeper's terminate requires the first.
HOST_TAG = "rhi-host"
HOST_TAG_KEYS = (HOST_TAG, "rhi-seat")
RUN = "ec2:RunInstances"
TERMINATE = "ec2:TerminateInstances"
CREATE_TAGS = "ec2:CreateTags"
# The actions that write an item of a table, as `tests/synth/test_tables.py` lists them, written
# again: no unprotected file decides what an invariant sees.
ITEM_WRITE_ACTIONS = (
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
    "dynamodb:PartiQLInsert",
    "dynamodb:PartiQLUpdate",
    "dynamodb:PartiQLDelete",
)
STATEFUL_LOGICAL_IDS = Path(__file__).resolve().parent / "stateful_logical_ids.json"
ACCESS_STACK = "Rhi-Access"

# Each role's "May not" column (agent hosts design, section 8.4), as actions.
MAY_NOT = {
    HOSTS_API: (
        TERMINATE,
        "ec2:StopInstances",
        "ec2:StartInstances",
        "ec2:ModifyInstanceAttribute",
        "ec2:ModifyInstanceMetadataOptions",
        CREATE_TAGS,
        "ec2:DeleteTags",
        "ec2:AuthorizeSecurityGroupIngress",
        "ec2:AuthorizeSecurityGroupEgress",
        "ec2:RevokeSecurityGroupIngress",
        "ec2:RevokeSecurityGroupEgress",
        "ec2:ModifySecurityGroupRules",
        "ec2:CreateSecurityGroup",
        "ec2:DeleteSecurityGroup",
        "ec2:ModifyNetworkInterfaceAttribute",
        "ssm:SendCommand",
    ),
    SWEEPER: (RUN, "ec2:StartInstances", "ssm:StartSession", "ssm:SendCommand"),
    HOST_ISSUER: (RUN, "ec2:StartInstances", TERMINATE, "ssm:StartSession"),
}

# The operators that match a tag key's value only when the resource carries the tag.
REQUIRING = frozenset(
    {"stringequals", "stringlike", "stringequalsignorecase", "stringlikeignorecase", "arnequals", "arnlike"}
)
RESOURCE_TAG = re.compile(r"(?:aws|ec2):resourcetag/(.+)", re.IGNORECASE)


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


DYNAMIC_REFERENCE = re.compile(r"\{\{resolve:.*?\}\}", re.DOTALL)


def allows(statement: dict[str, Any]) -> bool:
    """Whether a statement's `Effect` may be `Allow`: in some branch of an `Fn::If`, or because the
    test cannot read it (another intrinsic, or a dynamic reference)."""
    return any(
        (effect == "Allow" or bool(DYNAMIC_REFERENCE.search(effect))) if isinstance(effect, str) else effect is not None
        for effect in branches(statement.get("Effect"))
    )


def allowed(statement: Any, actions: Iterable[str]) -> list[str]:
    """Those of `actions` a statement allows. What is not written out as a statement allows all,
    an entry of `Action` the test cannot read allows all, and one of `NotAction` excludes none."""
    if not isinstance(statement, dict):
        return list(actions)
    if not allows(statement):
        return []

    def matched(action: str, patterns: list[Any]) -> bool:
        return any(fnmatch.fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)

    if "NotAction" in statement:
        excluding = [
            p for p in as_list(statement["NotAction"]) if isinstance(p, str) and not DYNAMIC_REFERENCE.search(p)
        ]
        return [action for action in actions if not matched(action, excluding)]
    patterns = as_list(statement.get("Action", []))
    if any(not isinstance(pattern, str) for pattern in patterns):
        return list(actions)
    return [action for action in actions if matched(action, [DYNAMIC_REFERENCE.sub("*", p) for p in patterns])]


def sets_capacity(statement: Any) -> bool:
    """Whether a statement allows an action that sets a group's capacity."""
    return bool(allowed(statement, CAPACITY_ACTIONS))


def required_tags(statement: Any) -> set[str]:
    """The tag keys, in lower case, that a statement's conditions require its resource to carry."""
    conditions = statement.get("Condition") if isinstance(statement, dict) else None
    required: set[str] = set()
    for operator, block in (conditions or {}).items() if isinstance(conditions, dict) else ():
        # A `ForAnyValue` operator is false when the key is absent, a `ForAllValues` one true.
        operator = operator.lower()
        if operator.startswith("foranyvalue:") and operator != "foranyvalue:null":
            operator = operator.removeprefix("foranyvalue:")
        if not isinstance(block, dict) or ":" in operator or operator.endswith("ifexists"):
            continue
        for key, value in block.items():
            tag = RESOURCE_TAG.fullmatch(key)
            values = as_list(value)
            if tag and (
                operator in REQUIRING
                or (operator == "null" and values and all(str(v).lower() == "false" for v in values))
            ):
                required.add(tag[1].lower())
    return required


def requires_another_tag(statement: Any, carried: Iterable[str] | None) -> bool:
    """Whether a statement requires a tag key that none of `carried` matches and that is not AWS's;
    when the test cannot read which tags the resource may carry (`None`), it may carry any."""
    if carried is None:
        return False
    carried = [key.lower() for key in carried]
    return any(
        not key.startswith("aws:") and not any(fnmatch.fnmatchcase(c, key) for c in carried)
        for key in required_tags(statement)
    )


def in_a_launch(statement: Any) -> bool:
    """Whether a statement allows its actions only while `RunInstances` creates the resource: a
    condition matches `ec2:CreateAction` to `RunInstances` alone, and another, or the same, requires
    the key to be present. An operator requires it when it is false without the key: a `Null` with
    `false`, or one neither negated, nor ending in `IfExists`, nor qualified `ForAllValues` (one
    qualified `ForAnyValue` is false without the key, negated or not)."""
    conditions = statement.get("Condition") if isinstance(statement, dict) else None
    if not isinstance(conditions, dict):
        return False
    # A `Like` operator matches the value given exactly when it holds no wildcard.
    exact = {"stringequals", "stringequalsignorecase", "stringlike", "stringlikeignorecase"}
    restricted = present = False
    for operator, block in conditions.items():
        values = [
            value
            for key, value in (block.items() if isinstance(block, dict) else ())
            if key.lower() == "ec2:createaction"
        ]
        if not values:
            continue
        qualifier, _, base = operator.lower().rpartition(":")
        if base == "null":
            present |= all(str(v).lower() == "false" for value in values for v in as_list(value))
            continue
        if_exists = base.endswith("ifexists")
        negated = "not" in base
        present |= not if_exists and qualifier != "forallvalues" and (qualifier == "foranyvalue" or not negated)
        if base.removesuffix("ifexists") in exact and all(
            as_list(value) and all(isinstance(v, str) and v.lower() == "runinstances" for v in as_list(value))
            for value in values
        ):
            restricted = True
    return restricted and present


def tag_keys(tags: Any) -> set[str] | None:
    """The keys a list of tags may hold, in each branch of an `Fn::If`; `None` when the test cannot
    read one (an intrinsic, a dynamic reference)."""
    keys: set[str] = set()
    for listed in branches(tags):
        if not isinstance(listed, list):
            return None
        for tag in (found for entry in listed for found in branches(entry)):
            key = tag.get("Key") if isinstance(tag, dict) else None
            if not isinstance(key, str) or DYNAMIC_REFERENCE.search(key):
                return None
            keys.add(key)
    return keys


def specified_tags(specifications: Any, kind: str) -> set[str] | None:
    """The keys that tag specifications may give a resource of a kind (`ResourceType`), in each
    branch of an `Fn::If`; `None` when the test cannot read one."""
    keys: set[str] = set()
    for listed in branches(specifications):
        if not isinstance(listed, list):
            return None
        for spec in (found for entry in listed for found in branches(entry)):
            if not isinstance(spec, dict):
                return None
            resource_type = spec.get("ResourceType")
            if isinstance(resource_type, str) and not DYNAMIC_REFERENCE.search(resource_type) and resource_type != kind:
                continue
            found = tag_keys(spec.get("Tags", []))
            if found is None:
                return None
            keys |= found
    return keys


def branches(value: Any) -> list[Any]:
    """What a value may be once CloudFormation has taken each branch of its `Fn::If`, with
    `AWS::NoValue` left out."""
    if isinstance(value, dict) and set(value) == {"Fn::If"}:
        argument = value["Fn::If"]
        if isinstance(argument, list) and len(argument) == 3:
            return [found for branch in argument[1:] for found in branches(branch)]
    if value == {"Ref": "AWS::NoValue"}:
        return []
    return [value]


def statements(document: Any) -> list[Any]:
    """A policy document's statements, in each branch of an `Fn::If`; what is not a document
    counts as a statement."""
    return [
        statement
        for document in branches(document)
        for statement in (
            [
                found
                for listed in branches(document.get("Statement", []))
                for entry in as_list(listed)
                for found in branches(entry)
            ]
            if isinstance(document, dict)
            else [document]
        )
    ]


def documents_set_capacity(documents: list[Any]) -> bool:
    return any(sets_capacity(statement) for document in documents for statement in statements(document))


def referenced(value: Any) -> str | None:
    """The logical ID a value refers to by `Ref`, or by an `Fn::Sub` of that reference alone."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Ref":
        return argument if isinstance(argument, str) else None
    if function == "Fn::Sub":
        text, variables = (argument + [{}])[:2] if isinstance(argument, list) else (argument, {})
        whole = re.fullmatch(r"\$\{([^}!.]+)\}", text) if isinstance(text, str) else None
        if whole and isinstance(variables, dict):
            return referenced(variables[whole[1]]) if whole[1] in variables else whole[1]
    return None


def resolved_name(path: str, value: Any) -> str | None:
    """A name as CloudFormation gives it in the stack of a template: a string, or a join or a
    substitution of strings and pseudo parameters, the stack's own name among them; `None` when the
    test cannot read it. An import reads an export of the same account and region, so the other
    pseudo parameters are the same on both sides and stay as written."""
    if isinstance(value, str):
        return None if DYNAMIC_REFERENCE.search(value) else value

    def pseudo(name: Any) -> str | None:
        if name == "AWS::StackName":
            return stack_name(path)
        return f"\x01{name}\x01" if name in SEGMENTS else None

    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    parts: list[str | None]
    if function == "Ref":
        return pseudo(argument)
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2:
        separator, listed = argument
        if not isinstance(separator, str) or not isinstance(listed, list):
            return None
        parts = [resolved_name(path, part) for part in listed]
        return None if None in parts else separator.join(p for p in parts if p is not None)
    if function == "Fn::Sub":
        text, variables = (argument + [{}])[:2] if isinstance(argument, list) else (argument, {})
        if not isinstance(text, str) or not isinstance(variables, dict):
            return None
        parts = [
            piece if n % 2 == 0
            else "${" + piece[1:] + "}" if piece.startswith("!")
            else resolved_name(path, variables[piece]) if piece in variables
            else pseudo(piece)
            for n, piece in enumerate(re.split(r"\$\{([^}]*)\}", text))
        ]  # fmt: skip
        return None if None in parts else "".join(p for p in parts if p is not None)
    return None


def exports(templates: Templates, path: str, name: Any) -> list[tuple[str, Any]] | None:
    """The template and value of the export of the app that an import in a template reads, each name
    resolved in its own stack; `None` when the test cannot read the name the import gives."""
    wanted = resolved_name(path, name)
    if wanted is None:
        return None
    return [
        (source, output.get("Value"))
        for source, template in templates.items()
        for output in template.get("Outputs", {}).values()
        if isinstance(output.get("Export"), dict) and resolved_name(source, output["Export"].get("Name")) == wanted
    ]


def exported(templates: Templates, path: str, name: Any) -> Holder | None:
    """The template and logical ID that an export of the app, imported in a template, refers to by
    `Ref`."""
    for source, value in exports(templates, path, name) or []:
        logical_id = referenced(value)
        if logical_id is not None:
            return source, logical_id
    return None


def holder(templates: Templates, path: str, reference: Any) -> list[Holder]:
    """The principals a policy names: by `Ref` in its own template (written out or substituted), by
    import of a `Ref` to one, or by the name a principal of the app is given."""
    found: Holder | None = None
    if (logical_id := referenced(reference)) is not None:
        found = path, logical_id
    elif isinstance(reference, dict) and "Fn::ImportValue" in reference:
        found = exported(templates, path, reference["Fn::ImportValue"])
    elif isinstance(reference, str):
        named = [
            (p, logical_id)
            for p, template in templates.items()
            for logical_id, resource in template.get("Resources", {}).items()
            if resource.get("Type") in PRINCIPALS
            and reference in [resource.get("Properties", {}).get(k) for k in ("RoleName", "UserName", "GroupName")]
        ]
        return named or [UNREADABLE]
    if found is not None and templates[found[0]].get("Resources", {}).get(found[1], {}).get("Type") in PRINCIPALS:
        return [found]
    return [UNREADABLE]


def held(templates: Templates) -> Iterator[tuple[Holder, str, Any]]:
    """Every statement a role, user or group of the app holds, with its holder and the template
    the statement is written in."""
    policies: dict[Holder, list[Any]] = {}
    for path, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            properties = resource.get("Properties", {})
            kind = resource.get("Type")
            if kind in PRINCIPALS:
                for listed in branches(properties.get("Policies", [])):
                    for policy in (found for entry in as_list(listed) for found in branches(entry)):
                        document = policy.get("PolicyDocument") if isinstance(policy, dict) else policy
                        for statement in statements(document):
                            yield (path, logical_id), path, statement
            elif kind in POLICIES:
                policies[path, logical_id] = statements(properties.get("PolicyDocument"))
                for key in ("Roles", "Users", "Groups", "RoleName", "UserName", "GroupName"):
                    for reference in as_list(properties.get(key, [])):
                        for who in holder(templates, path, reference):
                            for statement in policies[path, logical_id]:
                                yield who, path, statement

    for path, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            if resource.get("Type") not in PRINCIPALS:
                continue
            for attached in as_list(resource.get("Properties", {}).get("ManagedPolicyArns", [])):
                if (attached_id := referenced(attached)) is not None:
                    policy: Holder | None = (path, attached_id)
                elif isinstance(attached, dict) and "Fn::ImportValue" in attached:
                    policy = exported(templates, path, attached["Fn::ImportValue"])
                else:
                    policy = None
                if policy in policies:
                    for statement in policies[policy]:
                        yield (path, logical_id), policy[0], statement
                elif not aws_managed_names(attached):
                    # A policy the test cannot read: an AWS managed one, or a parameter's.
                    yield (path, logical_id), path, EVERYTHING


def writers(templates: Templates) -> Iterator[Holder]:
    """Every role, user or group of the app that may set a group's capacity."""
    return (who for who, _, statement in held(templates) if sets_capacity(statement))


def aws_managed_names(attached: Any) -> set[str]:
    """The names of `READ_AWS_MANAGED` that an attached ARN, written out, joined or substituted,
    ends with."""
    if isinstance(attached, dict) and "Fn::Join" in attached:
        attached = "".join(part for part in as_list(attached["Fn::Join"][1]) if isinstance(part, str))
    elif isinstance(attached, dict) and isinstance(attached.get("Fn::Sub"), str):
        attached = attached["Fn::Sub"]
    if not isinstance(attached, str):
        return set()
    return {name for name in READ_AWS_MANAGED if attached.endswith(f":iam::aws:policy/{name}")}


def functions(templates: Templates, created_by: CreatedBy, module: str) -> list[Holder]:
    """The Lambda functions a module created."""
    return [
        (path, logical_id)
        for path, template in templates.items()
        for logical_id, resource in template.get("Resources", {}).items()
        if resource.get("Type") == "AWS::Lambda::Function" and created_by.get((path, logical_id)) == module
    ]


def function_roles(templates: Templates, created_by: CreatedBy, module: str) -> set[Holder]:
    """The roles of the Lambda functions a module created, which it created too."""
    roles = set()
    for path, logical_id in functions(templates, created_by, module):
        role_id = arn_of(templates[path]["Resources"][logical_id].get("Properties", {}).get("Role"))
        if role_id is not None and created_by.get((path, role_id)) == module:
            roles.add((path, role_id))
    return roles


def arn_of(value: Any) -> str | None:
    """The logical ID of the resource whose `Arn` a value is, by `Fn::GetAtt` or by `Fn::Sub`
    of that alone."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Fn::GetAtt":
        parts = argument.split(".", 1) if isinstance(argument, str) else argument
        if isinstance(parts, list) and len(parts) == 2 and parts[1] == "Arn" and isinstance(parts[0], str):
            return parts[0]
    if function == "Fn::Sub":
        text, variables = (argument + [{}])[:2] if isinstance(argument, list) else (argument, {})
        whole = re.fullmatch(r"\$\{([^}!]+)\}", text) if isinstance(text, str) else None
        if whole and isinstance(variables, dict) and whole[1] in variables:
            return arn_of(variables[whole[1]])
        if whole and whole[1].endswith(".Arn"):
            return whole[1].removesuffix(".Arn")
    return None


def scaler_roles(templates: Templates, created_by: CreatedBy) -> set[Holder]:
    """The roles of the Lambda functions the scaler's module created, which it created too."""
    return function_roles(templates, created_by, SCALER_MODULE)


def second_writers(templates: Templates, created_by: CreatedBy) -> list[Holder]:
    """Whoever may set a group's capacity and is not the scaler's role."""
    allowed_roles = scaler_roles(templates, created_by)
    return sorted(set(writers(templates)) - allowed_roles)


def test_only_the_scaler_may_set_a_group_s_capacity(templates: Templates, created_by: CreatedBy) -> None:
    assert scaler_roles(templates, created_by), "the app has no scaler function"
    assert second_writers(templates, created_by) == []


# A template built in the test: the scaler's function and role, and the policies each case adds.
SCALER = "Pools.template.json"


def scaler_template(*others: tuple[str, dict[str, Any]]) -> tuple[Templates, CreatedBy]:
    statement = {"Effect": "Allow", "Action": "autoscaling:SetDesiredCapacity", "Resource": "arn:group"}
    resources = {
        "ScalerRole": {"Type": "AWS::IAM::Role", "Properties": {}},
        "ScalerPolicy": {
            "Type": "AWS::IAM::Policy",
            "Properties": {"PolicyDocument": {"Statement": [statement]}, "Roles": [{"Ref": "ScalerRole"}]},
        },
        "ScalerFunction": {
            "Type": "AWS::Lambda::Function",
            "Properties": {"Role": {"Fn::GetAtt": ["ScalerRole", "Arn"]}},
        },
        **dict(others),
    }
    created_by = {
        (SCALER, logical_id): SCALER_MODULE for logical_id in ("ScalerRole", "ScalerPolicy", "ScalerFunction")
    }
    created_by |= {(SCALER, logical_id): "pools_group" for logical_id, _ in others}
    return {SCALER: {"Resources": resources}}, created_by


def test_detects_a_second_writer() -> None:
    alone = scaler_template()
    assert second_writers(*alone) == []

    for action in ("autoscaling:SetDesiredCapacity", "AutoScaling:Set*", "autoscaling:*", "*"):
        policy = {"Statement": [{"Effect": "Allow", "Action": [action], "Resource": "*"}]}
        inline = scaler_template(
            ("Other", {"Type": "AWS::IAM::Role", "Properties": {"Policies": [{"PolicyDocument": policy}]}})
        )
        assert second_writers(*inline) == [(SCALER, "Other")], action

    attached = scaler_template(
        ("Other", {"Type": "AWS::IAM::Role", "Properties": {"ManagedPolicyArns": [{"Ref": "Writes"}]}}),
        (
            "Writes",
            {
                "Type": "AWS::IAM::ManagedPolicy",
                "Properties": {
                    "PolicyDocument": {
                        "Statement": {"Effect": "Allow", "NotAction": "s3:*", "Resource": "*"},
                    }
                },
            },
        ),
    )
    assert second_writers(*attached) == [(SCALER, "Other")]

    # Another role of the scaler's own module, which no function of it runs as, is a second writer too.
    templates, created_by = scaler_template()
    resources = templates[SCALER]["Resources"]
    resources["Spare"] = {"Type": "AWS::IAM::Role", "Properties": {}}
    resources["ScalerPolicy"]["Properties"]["Roles"].append({"Ref": "Spare"})
    created_by[SCALER, "Spare"] = SCALER_MODULE
    assert second_writers(templates, created_by) == [(SCALER, "Spare")]


def test_reading_a_group_or_suspending_its_processes_is_not_writing_its_capacity() -> None:
    actions = ["autoscaling:Describe*", "autoscaling:SuspendProcesses", "autoscaling:CreateOrUpdateTags"]
    policy = {"Statement": [{"Effect": "Allow", "Action": actions, "Resource": "*"}]}
    denied = {"Statement": [{"Effect": "Deny", "Action": "autoscaling:*", "Resource": "*"}]}
    basic = {
        "Fn::Join": [
            "",
            ["arn:", {"Ref": "AWS::Partition"}, ":iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"],
        ]
    }
    other = {"Policies": [{"PolicyDocument": policy}, {"PolicyDocument": denied}], "ManagedPolicyArns": [basic]}
    templates, created_by = scaler_template(("Other", {"Type": "AWS::IAM::Role", "Properties": other}))
    assert second_writers(templates, created_by) == []


# --- The hosts' three single writers ---------------------------------------------------------------

# A mark stands for a reference to one resource of the app: a character no ARN holds.
FIRST_MARK = 0xF0000
# A value the test cannot read: any string, colons included. A `*` written in a full ARN stays
# within its segment (IAM matches the first five segments one by one), as does a pseudo parameter
# of `SEGMENTS`.
ANY = "\x00"
SEGMENTS = frozenset({"AWS::Partition", "AWS::Region", "AWS::AccountId", "AWS::URLSuffix"})
# Beyond so many readings of one entry, the entry counts as a value the test cannot read.
MOST_READINGS = 64


@dataclass(frozen=True)
class Target:
    """What a resource may name: a pattern of its ARNs, and the resources of the app among those of
    its type that its wildcards may stand for (for a host, the instances the app creates that may
    be one)."""

    pattern: str
    kind: str
    resources: frozenset[Holder] = frozenset()


INSTANCE = Target("arn:*:ec2:*:*:instance/*", "AWS::EC2::Instance")


def keys_logical_id() -> str:
    """The logical ID of the access stack's table `Keys` (`rhi.access.tables`), as recorded."""
    recorded = json.loads(STATEFUL_LOGICAL_IDS.read_text(encoding="utf-8"))[ACCESS_STACK]
    (logical_id,) = [i for i in recorded if i.startswith("TablesKeys")]
    return logical_id


@dataclass
class App:
    templates: Templates
    created_by: CreatedBy

    @cached_property
    def marks(self) -> dict[Holder, str]:
        resources = [(p, i) for p, t in self.templates.items() for i in t.get("Resources", {})]
        return {resource: chr(FIRST_MARK + n) for n, resource in enumerate(resources)}

    @cached_property
    def statements(self) -> list[tuple[Holder, str, Any]]:
        return list(held(self.templates))

    def kind(self, resource: Holder) -> str:
        return self.templates[resource[0]]["Resources"][resource[1]].get("Type", "")

    def roles(self) -> dict[str, Holder]:
        """The role of each of the hosts' modules that created exactly one function."""
        found = {}
        for module in HOSTS_MODULES:
            roles = function_roles(self.templates, self.created_by, module)
            if len(functions(self.templates, self.created_by, module)) == 1 and len(roles) == 1:
                found[module] = roles.pop()
        return found

    def launch_templates(self) -> list[Holder]:
        """The hosts' launch templates: those named `HOSTS_LAUNCH_TEMPLATE`."""
        return [
            (path, logical_id)
            for path, template in self.templates.items()
            for logical_id, resource in template.get("Resources", {}).items()
            if resource.get("Type") == "AWS::EC2::LaunchTemplate"
            and resource.get("Properties", {}).get("LaunchTemplateName") == HOSTS_LAUNCH_TEMPLATE
        ]

    def stack(self, name: Any) -> list[str]:
        """The templates of the stack of that name, exactly: the assembly writes a stack of the stage
        `<stage>` with the ID `<id>`, named `<stage>-<id>`, to `assembly-<stage>/<stage><id><hash>`,
        and another stack to a template named after it."""
        if not isinstance(name, str):
            return []
        return [path for path in self.templates if stack_name(path) == name]

    def keys_tables(self) -> list[Holder]:
        """The access stack's table `Keys`, under the logical ID `stateful_logical_ids.json` records."""
        logical_id = keys_logical_id()
        return [
            (path, logical_id)
            for path in self.stack(ACCESS_STACK)
            if self.templates[path].get("Resources", {}).get(logical_id, {}).get("Type") == "AWS::DynamoDB::Table"
        ]

    def instances(self) -> frozenset[Holder]:
        return frozenset(r for r in self.marks if self.kind(r) == INSTANCE.kind)

    def may_be_hosts(self) -> frozenset[Holder]:
        """The instances the app creates that may carry the tag `HOST_TAG`: those that carry it, or
        whose tags the test cannot read, and those started from the hosts' launch template, from one
        whose instances carry the tag, or from one the test cannot follow."""
        return frozenset(i for i in self.instances() if self.may_carry_host_tag(i[0], self.properties(i)))

    def properties(self, resource: Holder) -> Any:
        return self.templates[resource[0]]["Resources"][resource[1]].get("Properties", {})

    def may_carry_host_tag(self, path: str, properties: Any) -> bool:
        if not isinstance(properties, dict):
            return True
        tags = tag_keys(properties.get("Tags", []))
        if tags is None or HOST_TAG in tags:
            return True
        launch = properties.get("LaunchTemplate")
        if launch is None:
            return False
        named = launch.get("LaunchTemplateId", launch.get("LaunchTemplateName")) if isinstance(launch, dict) else None
        if isinstance(named, dict) and set(named) in ({"Ref"}, {"Fn::GetAtt"}):
            argument = named.get("Ref", named.get("Fn::GetAtt"))
            logical_id = (argument.split(".", 1) if isinstance(argument, str) else as_list(argument))[0]
            used = [(path, logical_id)]
        else:
            used = [
                (p, i)
                for p, t in self.templates.items()
                for i, r in t.get("Resources", {}).items()
                if isinstance(named, str) and r.get("Properties", {}).get("LaunchTemplateName") == named
            ]
        if not used or any(u not in self.marks or self.kind(u) != "AWS::EC2::LaunchTemplate" for u in used):
            return True
        for template in used:
            if template in self.launch_templates():
                return True
            properties = self.properties(template)
            data = properties.get("LaunchTemplateData", {}) if isinstance(properties, dict) else None
            tags = specified_tags(data.get("TagSpecifications", []), "instance") if isinstance(data, dict) else None
            if tags is None or HOST_TAG in tags:
                return True
        return False

    def launch_template_tags(self) -> set[str] | None:
        """The tag keys the hosts' launch template may carry, in each branch of an `Fn::If`; `None`
        when the test cannot read them, and then it may carry any."""
        carried: set[str] = set()
        for template in self.launch_templates():
            found = specified_tags(self.properties(template).get("TagSpecifications", []), "launch-template")
            if found is None:
                return None
            carried |= found
        return carried

    # Reading a resource.

    def reference(self, path: str, logical_id: Any) -> list[str]:
        resources = self.templates[path].get("Resources", {})
        if logical_id in SEGMENTS:
            return ["*"]
        if not isinstance(logical_id, str) or logical_id not in resources:
            return [ANY]  # Another pseudo parameter, or a parameter of the template.
        if self.kind((path, logical_id)).startswith(("Custom::", "AWS::CloudFormation::")):
            return [ANY]  # What a custom resource or a nested stack gives, the test cannot read.
        return [ANY + self.marks[path, logical_id]]

    def outputs(self, name: Any, paths: Iterable[str]) -> list[tuple[str, Any]]:
        return [
            (path, output.get("Value"))
            for path, template in self.templates.items()
            if path in paths
            for output_name, output in template.get("Outputs", {}).items()
            if output_name == name
        ]

    def read(self, path: str, value: Any, depth: int = 0) -> list[str]:
        """The patterns an entry of `Resource` may be, one for each way the test reads it."""
        if depth > 8:
            return [ANY]
        if isinstance(value, str):
            return [re.sub(r"\$\{[^}]*\}", ANY, literal(value))]  # A policy variable.
        if not isinstance(value, dict) or len(value) != 1:
            return [ANY]
        ((function, argument),) = value.items()
        if function == "Ref":
            return self.reference(path, argument)
        if function == "Fn::GetAtt":
            parts = argument.split(".", 1) if isinstance(argument, str) else as_list(argument)
            return self.reference(path, parts[0])
        if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2:
            separator, parts = argument
            if isinstance(separator, str) and isinstance(parts, list):
                return self.joined([self.read(path, part, depth + 1) for part in parts], separator.lower())
        if function == "Fn::Sub":
            text, variables = (argument + [{}])[:2] if isinstance(argument, list) else (argument, {})
            if isinstance(text, str) and isinstance(variables, dict):
                return self.substituted(path, text, variables, depth)
        if function == "Fn::ImportValue":
            sources = exports(self.templates, path, argument) or []
        elif (
            function == "Fn::GetStackOutput"
            and isinstance(argument, dict)
            and "RoleArn" not in argument
            and argument.get("Region", {"Ref": "AWS::Region"}) == {"Ref": "AWS::Region"}
        ):
            # Another account's stack, given its role, is none of the app's, and a stack of another
            # region, or of a region the test cannot read, may be none of them either.
            paths = self.stack(argument.get("StackName"))
            sources = self.outputs(argument.get("OutputName"), paths)
        else:
            return [ANY]
        readings = [pattern for source, found in sources for pattern in self.read(source, found, depth + 1)]
        return readings or [ANY]

    def joined(self, parts: list[list[str]], separator: str = "") -> list[str]:
        readings = sorted({separator.join(choice) for choice in product(*parts)})
        return readings if len(readings) <= MOST_READINGS else [ANY]

    def substituted(self, path: str, text: str, variables: dict[str, Any], depth: int) -> list[str]:
        parts: list[list[str]] = []
        for n, piece in enumerate(re.split(r"\$\{([^}]*)\}", text)):
            if n % 2 == 0:
                parts.append([literal(piece)])
            elif piece.startswith("!"):
                parts.append([ANY])  # A policy variable, written out.
            elif piece in variables:
                parts.append(self.read(path, variables[piece], depth + 1))
            else:
                parts.append(self.reference(path, piece.split(".", 1)[0]))
        return self.joined(parts)

    def names(self, path: str, statement: Any, target: Target) -> bool:
        """Whether a statement's resources may name one of the target's."""
        if not isinstance(statement, dict) or "NotResource" in statement or "Resource" not in statement:
            return True
        others = {
            mark
            for resource, mark in self.marks.items()
            if self.kind(resource) == target.kind and resource not in target.resources
        }
        return any(
            overlaps(pattern, target.pattern, others) or overlaps(completed(pattern), target.pattern, others)
            for entry in as_list(statement["Resource"])
            for pattern in self.read(path, entry)
        )

    # The rules: each gives its offenders, and none when the app keeps it.

    def crowded(self) -> list[str]:
        """The hosts' modules that created more than one function."""
        return [module for module in HOSTS_MODULES if len(functions(self.templates, self.created_by, module)) > 1]

    def second_launchers(self) -> list[Holder]:
        """Whoever may launch a host and is not the hosts API's role."""
        target = Target(
            "arn:*:ec2:*:*:launch-template/*", "AWS::EC2::LaunchTemplate", frozenset(self.launch_templates())
        )
        carried = self.launch_template_tags()
        launchers = {
            who
            for who, path, statement in self.statements
            if allowed(statement, [RUN])
            and not requires_another_tag(statement, carried)
            and self.names(path, statement, target)
        }
        return sorted(launchers - {self.roles().get(HOSTS_API)})

    def terminators(self) -> list[Holder]:
        """Whoever but the sweeper's role may terminate a host, and the sweeper's role when it may
        terminate an instance without the tag `HOST_TAG`; a holder the test cannot identify may be
        either, and is held to both rules."""
        sweeper = self.roles().get(SWEEPER)
        # The sweeper's terminate requires the tag on every instance, those the app creates too.
        swept = Target(INSTANCE.pattern, INSTANCE.kind, self.instances())
        hosts = Target(INSTANCE.pattern, INSTANCE.kind, self.may_be_hosts())

        def as_sweeper(path: str, statement: Any) -> bool:
            return HOST_TAG not in required_tags(statement) and self.names(path, statement, swept)

        def as_another(path: str, statement: Any) -> bool:
            return not requires_another_tag(statement, HOST_TAG_KEYS) and self.names(path, statement, hosts)

        return sorted(
            {
                who
                for who, path, statement in self.statements
                if allowed(statement, [TERMINATE])
                and (
                    (who in (sweeper, UNREADABLE) and as_sweeper(path, statement))
                    or (who != sweeper and as_another(path, statement))
                )
            }
        )

    def keys_writers(self) -> list[Holder]:
        """Whoever a hosts' module created, or the test cannot identify, that may write an item of
        the keys table and is not the host issuer's role."""
        target = Target("arn:*:dynamodb:*:*:table/*", "AWS::DynamoDB::Table", frozenset(self.keys_tables()))
        return sorted(
            {
                who
                for who, path, statement in self.statements
                if (who == UNREADABLE or self.created_by.get(who, "").startswith(HOSTS_PREFIX))
                and allowed(statement, ITEM_WRITE_ACTIONS)
                and self.names(path, statement, target)
            }
            - {self.roles().get(HOST_ISSUER)}
        )

    def forbidden(self) -> list[tuple[str, str]]:
        """Each hosts' role's module, with each action of its `MAY_NOT` that the role, or a holder the
        test cannot identify, may call."""
        found = set()
        for module, role in self.roles().items():
            for who, _, statement in self.statements:
                if who in (role, UNREADABLE):
                    found |= {
                        (module, action)
                        for action in allowed(statement, MAY_NOT[module])
                        if not (module == HOSTS_API and action == CREATE_TAGS and in_a_launch(statement))
                    }
        return sorted(found)


def stack_name(path: str) -> str | None:
    """The name of the stack the assembly writes to a template's path (`App.stack`)."""
    stem = path.rsplit("/", 1)[-1].removesuffix(".template.json")
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    if not folder:
        return stem
    stage = folder.rsplit("/", 1)[-1].removeprefix("assembly-")
    found = re.fullmatch(re.escape(stage) + r"([A-Za-z0-9]+)[0-9A-F]{8}", stem)
    return f"{stage}-{found[1]}" if folder == f"assembly-{stage}" and found else None


def literal(text: str) -> str:
    """A string of a template as a pattern: CloudFormation gives a dynamic reference's value at
    deployment, which the test cannot read."""
    return DYNAMIC_REFERENCE.sub(ANY, text).lower()


def completed(pattern: str) -> str:
    """An ARN of an identity policy with fields left out: IAM reads each missing field as `*`."""
    colons = pattern.count(":")
    return pattern + ":*" * (5 - colons) if pattern.startswith("arn:") and colons < 5 else pattern


def overlaps(pattern: str, target: str, others: set[str]) -> bool:
    """Whether some ARN matches both a resource's pattern and a target's.

    In the pattern, `*` and `?` are IAM's wildcards, `ANY` any string, and a mark the resource it
    stands for. In a pattern of a full ARN (five colons), a wildcard written out stays within its
    segment; in a shorter one, such as `*`, it may hold a colon. In the target, `*` holds neither a
    colon (no part of a target's ARN that it stands for has one) nor one of `others`.
    """
    crossing = pattern.count(":") < 5
    seen = set()
    stack = [(0, 0)]
    while stack:
        i, j = stack.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == len(pattern) and j == len(target):
            return True
        p = pattern[i] if i < len(pattern) else None
        t = target[j] if j < len(target) else None
        if p in ("*", ANY):
            stack.append((i + 1, j))
        if t == "*":
            stack.append((i, j + 1))
        if p is None or t is None:
            continue
        # One character, taken from both.
        wildcard = p in ("*", "?", ANY)
        if wildcard and t == "*":
            fits = True
        elif wildcard:
            fits = t != ":" or crossing or p == ANY
        elif t == "*":
            fits = p != ":" and p not in others
        else:
            fits = p == t
        if fits:
            stack.append((i if p in ("*", ANY) else i + 1, j if t == "*" else j + 1))
    return False


def test_only_the_hosts_api_may_launch_a_host_and_only_the_sweeper_terminate_one(
    templates: Templates, created_by: CreatedBy
) -> None:
    app = App(templates, created_by)
    assert app.launch_templates(), f"the app has no launch template named {HOSTS_LAUNCH_TEMPLATE}"
    assert app.crowded() == []
    assert app.second_launchers() == []
    assert app.terminators() == []


def test_of_the_hosts_roles_only_the_host_issuer_may_write_the_keys_table(
    templates: Templates, created_by: CreatedBy
) -> None:
    app = App(templates, created_by)
    assert app.keys_tables(), "the app has no keys table"
    assert app.keys_writers() == []


def test_no_hosts_role_may_do_what_section_8_4_denies_it(templates: Templates, created_by: CreatedBy) -> None:
    assert App(templates, created_by).forbidden() == []


# Templates built in the test: the hosts' launch template and the three functions, each with its
# role and a policy that grants what the role is for; and the access stack's keys table, exported
# and published as an output.
HOSTS = "Hosts.template.json"
# A stage's stack's template, named as the assembly names it (`App.stack`).
ACCESS = "assembly-Rhi/RhiAccess0A1B2C3D.template.json"
KEYS_EXPORT = "Rhi-Access:KeysArn"
KEYS_OUTPUT = "KeysArn"
ROLES = {"Api": HOSTS_API, "Sweeper": SWEEPER, "Issuer": HOST_ISSUER}


def arn(service: str, resource: str) -> dict[str, Any]:
    parts = ["arn:", {"Ref": "AWS::Partition"}, f":{service}:", {"Ref": "AWS::Region"}, ":", {"Ref": "AWS::AccountId"}]
    return {"Fn::Join": ["", [*parts, f":{resource}"]]}


def grant(action: Any, resource: Any = "*", condition: dict[str, Any] | None = None, key: str = "Action") -> Any:
    return {"Effect": "Allow", key: action, "Resource": resource} | ({"Condition": condition} if condition else {})


def role(*granted: Any, managed: Any = None) -> dict[str, Any]:
    properties: dict[str, Any] = {"Policies": [{"PolicyDocument": {"Statement": list(granted)}}]}
    return {"Type": "AWS::IAM::Role", "Properties": properties | ({"ManagedPolicyArns": managed} if managed else {})}


LAUNCH = grant(RUN, [{"Fn::Join": ["", [arn("ec2", "launch-template/"), {"Ref": "LaunchTemplate"}]]}])
SWEEP = grant(TERMINATE, arn("ec2", "instance/*"), {"StringEquals": {f"aws:ResourceTag/{HOST_TAG}": "true"}})
ISSUE = grant("dynamodb:PutItem", {"Fn::ImportValue": KEYS_EXPORT})


def hosts_app(
    *others: tuple[str, str, dict[str, Any]], granted: dict[str, list[Any]] | None = None, without: str = ""
) -> App:
    """The two templates, with `granted` added to the named roles' policies, the resources of
    `others` (logical ID, module, resource) in the hosts' template, and the function `without` left out."""
    keys = keys_logical_id()
    value = {"Fn::GetAtt": [keys, "Arn"]}
    access = {
        "Resources": {keys: {"Type": "AWS::DynamoDB::Table"}, "Roster": {"Type": "AWS::DynamoDB::Table"}},
        "Outputs": {
            "Exported": {"Value": value, "Export": {"Name": KEYS_EXPORT}},
            KEYS_OUTPUT: {"Value": value},
            "RosterArn": {"Value": {"Fn::GetAtt": ["Roster", "Arn"]}},
        },
    }
    created_by = {(ACCESS, logical_id): "access_tables" for logical_id in access["Resources"]}
    resources: dict[str, Any] = {
        "LaunchTemplate": {
            "Type": "AWS::EC2::LaunchTemplate",
            "Properties": {"LaunchTemplateName": HOSTS_LAUNCH_TEMPLATE},
        }
    }
    created_by[HOSTS, "LaunchTemplate"] = "hosts_launch_template"
    for name, module in ROLES.items():
        statement = {"Api": LAUNCH, "Sweeper": SWEEP, "Issuer": ISSUE}[name]
        document = {"Statement": [statement, *(granted or {}).get(name, [])]}
        resources[f"{name}Role"] = {"Type": "AWS::IAM::Role", "Properties": {}}
        resources[f"{name}Policy"] = {
            "Type": "AWS::IAM::Policy",
            "Properties": {"PolicyDocument": document, "Roles": [{"Ref": f"{name}Role"}]},
        }
        if name != without:
            resources[f"{name}Function"] = {
                "Type": "AWS::Lambda::Function",
                "Properties": {"Role": {"Fn::GetAtt": [f"{name}Role", "Arn"]}},
            }
        created_by |= {(HOSTS, f"{name}{kind}"): module for kind in ("Role", "Policy", "Function")}
    for logical_id, module, resource in others:
        resources[logical_id] = resource
        created_by[HOSTS, logical_id] = module
    return App({ACCESS: access, HOSTS: {"Resources": resources}}, created_by)


def other(*granted: Any, module: str = "pools_group", managed: Any = None) -> tuple[str, str, dict[str, Any]]:
    return "Other", module, role(*granted, managed=managed)


def test_detects_a_second_launcher_or_terminator_of_hosts() -> None:
    alone = hosts_app()
    assert (alone.crowded(), alone.second_launchers(), alone.terminators()) == ([], [], [])
    other_role = [(HOSTS, "Other")]

    hosts_template_by_reference = [
        {"Fn::Join": ["", [arn("ec2", "launch-template/"), {"Ref": "LaunchTemplate"}]]},
        {"Fn::Sub": "arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:launch-template/${LaunchTemplate}"},
    ]
    for resource in ["*", arn("ec2", "launch-template/*"), "arn:aws:ec2:*:*:launch-template/lt-0a*", "arn:aws:ec2",
                     {"Fn::Select": [0, ["a"]]}, *hosts_template_by_reference]:  # fmt: skip
        assert hosts_app(other(grant(RUN, resource))).second_launchers() == other_role, resource
    assert hosts_app(other(grant("EC2:Run*", "*"))).second_launchers() == other_role
    assert hosts_app(other(grant("s3:*", "*", key="NotAction"))).second_launchers() == other_role
    # An `Effect` or an `Action` CloudFormation gives at deployment may be `Allow` and `RunInstances`.
    for statement in (grant(RUN) | {"Effect": {"Fn::If": ["Enabled", "Deny", "Allow"]}},
                      grant("{{resolve:ssm:/example/action:1}}"),
                      grant("{{resolve:ssm:/example/action:1}}", key="NotAction")):  # fmt: skip
        assert hosts_app(other(statement)).second_launchers() == other_role, statement

    # A managed policy of AWS that the test cannot read grants everything: it launches and terminates.
    full = hosts_app(other(managed=["arn:aws:iam::aws:policy/AmazonEC2FullAccess"]))
    assert (full.second_launchers(), full.terminators()) == (other_role, other_role)
    # So does one a parameter gives, or one that a statement of `Fn::If` hides.
    given = hosts_app(other(managed=[{"Ref": "PolicyArn"}]))
    given.templates[HOSTS]["Parameters"] = {"PolicyArn": {"Type": "String"}}
    assert given.second_launchers() == other_role
    hidden = {"Fn::If": ["Launches", grant(RUN), {"Ref": "AWS::NoValue"}]}
    assert hosts_app(other(hidden)).second_launchers() == other_role
    # A launch that requires a tag the hosts' template may carry, in a branch or by a value the test
    # cannot read, may name it.
    engine_tag = {"Key": "rhi-engine", "Value": "example"}
    for tags in ([{"Fn::If": ["Tagged", engine_tag, {"Ref": "AWS::NoValue"}]}],
                 [{"Key": "{{resolve:ssm:/example/tag:1}}", "Value": "example"}]):  # fmt: skip
        tagged = hosts_app(other(grant(RUN, "*", {"StringEquals": {"aws:ResourceTag/rhi-engine": "example"}})))
        properties = tagged.templates[HOSTS]["Resources"]["LaunchTemplate"]["Properties"]
        properties["TagSpecifications"] = [{"ResourceType": "launch-template", "Tags": tags}]
        assert tagged.second_launchers() == other_role, tags

    # A policy that names the sweeper's role by substitution holds for it: it requires the tag `HOST_TAG`.
    by_substitution = hosts_app()
    sweeper_policy = by_substitution.templates[HOSTS]["Resources"]["SweeperPolicy"]["Properties"]
    sweeper_policy["Roles"] = [{"Fn::Sub": "${SweeperRole}"}]
    sweeper_policy["PolicyDocument"]["Statement"] = [
        grant(TERMINATE, "*", {"StringEquals": {"aws:ResourceTag/rhi-promotion": "x"}})
    ]
    assert by_substitution.terminators() == [(HOSTS, "SweeperRole")]

    # A second function of the hosts API's module: the module has no role here, so its launch is a second.
    sharing = {"Type": "AWS::Lambda::Function", "Properties": {"Role": {"Fn::GetAtt": ["ApiRole", "Arn"]}}}
    second = hosts_app(("SecondFunction", HOSTS_API, sharing))
    assert (second.crowded(), second.second_launchers()) == ([HOSTS_API], [(HOSTS, "ApiRole")])
    # So is a role of the three's modules whose function does not exist (yet).
    assert hosts_app(without="Api").second_launchers() == [(HOSTS, "ApiRole")]
    assert hosts_app(without="Sweeper").terminators() == [(HOSTS, "SweeperRole")]
    # A function that names its role's ARN by substitution has that role.
    substituted = hosts_app()
    substituted.templates[HOSTS]["Resources"]["ApiFunction"]["Properties"]["Role"] = {"Fn::Sub": "${ApiRole.Arn}"}
    assert substituted.second_launchers() == []

    for terminate in [
        grant(TERMINATE),
        grant("s3:*", key="NotAction"),
        grant(TERMINATE, "arn:aws:ec2:eu-west-1:*:instance/i-0*"),
        grant(TERMINATE, arn("ec2", "instance/*"), {"StringEquals": {"aws:ResourceTag/rhi-seat": "x"}}),
        grant(TERMINATE, "*", {"StringNotEquals": {"aws:ResourceTag/rhi-promotion": "canary"}}),
        grant(TERMINATE, "*", {"StringEqualsIfExists": {"aws:ResourceTag/rhi-promotion": "canary"}}),
        grant(TERMINATE, "*", {"ForAllValues:StringEquals": {"aws:ResourceTag/rhi-promotion": "canary"}}),
    ]:
        assert hosts_app(other(terminate)).terminators() == other_role, terminate
    instance = ("Instance", "pools_group", {"Type": "AWS::EC2::Instance"})
    on_instance = grant(TERMINATE, {"Fn::Join": ["", [arn("ec2", "instance/"), {"Ref": "Instance"}]]})
    assert hosts_app(instance, other(on_instance)).terminators() == []

    # An instance the app creates that may carry the tag: by its tags, or by its launch template.
    def pool(tag: str, *, conditional: bool = False) -> tuple[str, str, dict[str, Any]]:
        spec: Any = {"ResourceType": "instance", "Tags": [{"Key": tag, "Value": "x"}]}
        spec = {"Fn::If": ["Tagged", spec, {"Ref": "AWS::NoValue"}]} if conditional else spec
        properties = {"LaunchTemplateData": {"TagSpecifications": [spec]}}
        return "Pool", "pools_group", {"Type": "AWS::EC2::LaunchTemplate", "Properties": properties}

    from_pool = {"LaunchTemplate": {"LaunchTemplateId": {"Ref": "Pool"}}}
    for properties, template in (
        ({"Tags": [{"Key": HOST_TAG, "Value": "true"}]}, pool(HOST_TAG)),
        ({"Tags": {"Ref": "Tags"}}, pool(HOST_TAG)),
        ({"Tags": [{"Key": "{{resolve:ssm:/example/tag:1}}", "Value": "true"}]}, pool(HOST_TAG)),
        ({"LaunchTemplate": {"LaunchTemplateId": {"Ref": "LaunchTemplate"}}}, pool(HOST_TAG)),
        ({"LaunchTemplate": {"LaunchTemplateName": HOSTS_LAUNCH_TEMPLATE}}, pool(HOST_TAG)),
        ({"LaunchTemplate": {"LaunchTemplateName": "example-template"}}, pool(HOST_TAG)),
        (from_pool, pool(HOST_TAG)),
        (from_pool, pool(HOST_TAG, conditional=True)),
    ):
        tagged = ("Instance", "pools_group", {"Type": "AWS::EC2::Instance", "Properties": properties})
        assert hosts_app(tagged, template, other(on_instance)).terminators() == other_role, properties
    pooled = ("Instance", "pools_group", {"Type": "AWS::EC2::Instance", "Properties": from_pool})
    assert hosts_app(pooled, pool("rhi-engine"), other(on_instance)).terminators() == []
    for untagged in (
        grant(TERMINATE),
        grant(TERMINATE, "*", {"StringEquals": {"aws:ResourceTag/rhi-seat": "x"}}),
        grant(TERMINATE, {"Fn::Join": ["", [arn("ec2", "instance/"), {"Ref": "Instance"}]]}),
    ):
        assert hosts_app(instance, granted={"Sweeper": [untagged]}).terminators() == [(HOSTS, "SweeperRole")]

    # What the promotion job and the image's execution role hold names no host.
    engine = {
        "Null": {"aws:ResourceTag/rhi-engine": "false"},
        "StringNotEquals": {"aws:ResourceTag/rhi-engine": "mock"},
    }
    pool_template = ("PoolTemplate", "pools_group", {"Type": "AWS::EC2::LaunchTemplate", "Properties": {}})
    passing = [
        other(grant(RUN, arn("ec2", "launch-template/*"), engine)),
        other(grant(RUN, [arn("ec2", "instance/*"), arn("ec2", "subnet/*")])),
        other(grant(RUN, {"Fn::Join": ["", [arn("ec2", "launch-template/"), {"Ref": "PoolTemplate"}]]})),
        other(grant(TERMINATE, arn("ec2", "instance/*"), {"StringEquals": {"aws:ResourceTag/rhi-promotion": "x"}})),
        other(grant(TERMINATE, "*", {"ForAnyValue:StringEquals": {"aws:ResourceTag/rhi-promotion": "x"}})),
        other(grant(TERMINATE, arn("ec2", "instance/*"), {"StringEquals": {"ec2:ResourceTag/CreatedBy": "x"}})),
        other(grant(TERMINATE, arn("ec2", "instance/*"), {"StringEquals": {"aws:ResourceTag/CreatedBy": "x"}})),
        other(grant(TERMINATE, arn("ec2", "volume/*"))),
    ]
    for case in passing:
        app = hosts_app(case, pool_template)
        assert (app.second_launchers(), app.terminators()) == ([], []), case


def test_detects_a_writer_of_the_keys_table_among_the_hosts_roles() -> None:
    by_import = {"Fn::ImportValue": KEYS_EXPORT}
    by_output = {"Fn::GetStackOutput": {"StackName": ACCESS_STACK, "OutputName": KEYS_OUTPUT}}
    every_table = arn("dynamodb", "table/*")
    roster = {"Fn::GetStackOutput": {"StackName": ACCESS_STACK, "OutputName": "RosterArn"}}
    assert hosts_app().keys_writers() == []

    unreadable = [
        {"Fn::ImportValue": "Rhi-Access:Unknown"},
        {"Fn::GetStackOutput": {"StackName": "Rhi-Other", "OutputName": "RosterArn"}},
        {"Fn::GetStackOutput": {"StackName": "RhiAccess", "OutputName": "RosterArn"}},
        {"Fn::GetStackOutput": {"StackName": ACCESS_STACK, "OutputName": "RosterArn", "Region": "us-west-2"}},
        "{{resolve:ssm:/example/table-arn:1}}",
    ]
    for resource in (by_import, by_output, every_table, *unreadable):
        write = grant(["dynamodb:GetItem", "dynamodb:PutItem"], resource)
        for name in ("Api", "Sweeper"):
            assert hosts_app(granted={name: [write]}).keys_writers() == [(HOSTS, f"{name}Role")], (name, resource)
        assert hosts_app(other(write, module="hosts_connect")).keys_writers() == [(HOSTS, "Other")], resource
        assert hosts_app(granted={"Issuer": [write]}).keys_writers() == []
        assert hosts_app(other(write, module="access_issuer")).keys_writers() == []
    hidden = {"Fn::If": ["Writes", {"Ref": "AWS::NoValue"}, grant("dynamodb:PutItem", by_import)]}
    assert hosts_app(granted={"Api": [hidden]}).keys_writers() == [(HOSTS, "ApiRole")]
    assert hosts_app(granted={"Api": [grant("dynamodb:PutItem", roster)]}).keys_writers() == []

    # An export's name, and an import's, is read in its own stack: `${AWS::StackName}` is each one's.
    stack_relative = {"Fn::Sub": "${AWS::StackName}-Table"}
    for keys_name, roster_name, writes in (("Hosts-Table", stack_relative, [(HOSTS, "ApiRole")]),
                                           (stack_relative, "Hosts-Table", [])):  # fmt: skip
        app = hosts_app(granted={"Api": [grant("dynamodb:PutItem", {"Fn::ImportValue": stack_relative})]})
        outputs = app.templates[ACCESS]["Outputs"]
        outputs["Exported"]["Export"]["Name"] = keys_name
        outputs["RosterArn"]["Export"] = {"Name": roster_name}
        assert app.keys_writers() == writes, keys_name

    # A table of the hosts' own template, under any logical ID, is not the access stack's.
    for table in ("HostsTable", keys_logical_id()):
        own_table = (table, "hosts_table", {"Type": "AWS::DynamoDB::Table"})
        own = grant("dynamodb:PutItem", [{"Fn::GetAtt": [table, "Arn"]}, {"Ref": table}])
        assert hosts_app(own_table, granted={"Api": [own]}).keys_writers() == []
    reads = grant("dynamodb:GetItem", by_import)
    assert hosts_app(own_table, granted={"Sweeper": [reads, own]}).keys_writers() == []


def test_detects_what_each_hosts_role_may_not_do() -> None:
    names = {module: name for name, module in ROLES.items()}
    assert hosts_app().forbidden() == []
    for module, actions in MAY_NOT.items():
        for action in actions:
            app = hosts_app(granted={names[module]: [grant(action)]})
            assert app.forbidden() == [(module, action)]
    not_action = grant(["ec2:*", "ssm:SendCommand"], key="NotAction")
    assert hosts_app(granted={"Sweeper": [not_action]}).forbidden() == [(SWEEPER, "ssm:StartSession")]

    # A policy that names the role by its name holds for it as one that names it by reference.
    by_name = hosts_app(granted={"Api": [grant("ec2:StopInstances")]})
    resources = by_name.templates[HOSTS]["Resources"]
    resources["ApiRole"]["Properties"]["RoleName"] = "ExampleApiRole"
    resources["ApiPolicy"]["Properties"]["Roles"] = ["ExampleApiRole"]
    assert by_name.forbidden() == [(HOSTS_API, "ec2:StopInstances")]
    # Whatever name another role is given.
    resources["SweeperRole"]["Properties"]["RoleName"] = {"Fn::Sub": "${AWS::StackName}-sweeper"}
    assert (by_name.forbidden(), by_name.second_launchers()) == ([(HOSTS_API, "ec2:StopInstances")], [])

    for in_launch in ({"StringEquals": {"ec2:CreateAction": "RunInstances"}},
                      {"StringLike": {"ec2:CreateAction": "RunInstances"}},
                      {"ForAnyValue:StringEquals": {"ec2:CreateAction": "RunInstances"}},
                      {"Null": {"ec2:CreateAction": "false"},
                       "StringEqualsIfExists": {"ec2:CreateAction": "RunInstances"}},
                      {"StringLike": {"ec2:CreateAction": "*"},
                       "StringEqualsIfExists": {"ec2:CreateAction": "RunInstances"}}):  # fmt: skip
        assert hosts_app(granted={"Api": [grant(CREATE_TAGS, arn("ec2", "instance/*"), in_launch)]}).forbidden() == []
    for outside in ({"StringEquals": {"ec2:CreateAction": ["RunInstances", "CreateImage"]}},
                    {"StringLike": {"ec2:CreateAction": "Run*"}},
                    {"StringEqualsIfExists": {"ec2:CreateAction": "RunInstances"}},
                    {"StringNotLike": {"ec2:CreateAction": "Create*"},
                     "StringEqualsIfExists": {"ec2:CreateAction": "RunInstances"}},
                    {"ForAllValues:StringEquals": {"ec2:CreateAction": "RunInstances"}}):  # fmt: skip
        assert hosts_app(granted={"Api": [grant(CREATE_TAGS, "*", outside)]}).forbidden() == [(HOSTS_API, CREATE_TAGS)]
