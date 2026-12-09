"""Nothing but the public load balancer faces the internet, and a student's hosts are reached by
that student's hosts alone (system design, sections 6.5 and 8.4; agent hosts design, sections 6.5
and 8.3).

**The edge.** No security group of a task or an instance admits an address range open to every
IPv4 or every IPv6 address. The one group that may is the public load balancer's, and only on
HTTPS: TCP 443. It says it is the edge by its tag `rhi-edge` = `public-load-balancer`, and only
one group may carry it.

**A seat** is the security group a student's hosts share: a group that carries the tag `rhi-seat`,
whatever its value. Isolation between students rests on four rules, read over every template:

- a seat's only ingress is itself: a rule on a seat that admits a range, a prefix list, another
  group or another seat is refused;
- no other group names a seat, as the source of an ingress rule or the destination of an egress
  rule;
- no group admits a range that shares an address with a VPC of the templates, since a host may
  get that address. The public load balancer's rule on TCP 443 alone is excepted;
- no property of any resource, whatever its type, names a seat: in phase H1 the hosts API passes a
  seat's group in its launch call, so no template places a network interface in one. A seat may be
  named in its own rules, and as data in the value of an environment variable of a function, of a
  task definition's container or of a build project. An output is not a resource.

**How a rule is read.** In both of its forms: inline, in a group's `SecurityGroupIngress` or
`SecurityGroupEgress`, and as a resource, `AWS::EC2::SecurityGroupIngress` or
`AWS::EC2::SecurityGroupEgress`. A group is named by `Ref`, by `Fn::GetAtt` of `GroupId`, or by
`Fn::ImportValue` of an export that a template of the app declares, which is followed to that
template's group. A group named any other way (a parameter, a literal ID, a group name, an import
no template declares) may be a seat: a rule that names its own group, its source or its
destination so is refused.

**How a range is read.** A range is open when its prefix length is 0, and also when the template
does not write it as a literal: a range built from a parameter or another resource could be
anything at deployment, and one that `Fn::If` chooses is not a literal either, whatever it chooses
between. A prefix list may hold anything too, and counts as sharing an address with a VPC, as does
any IPv4 range beside a VPC whose `CidrBlock` is not a literal. An IPv6 range shares none: the VPC
has no IPv6 block.

**How a condition is read.** The test does not know how a condition holds, so it reads the tags of
a group and each rule once for each way the conditions they depend on may hold, those of another
template that an import leads to included. Within one such way a condition holds the same wherever
it is read, so two properties that read one value name one group, and a rule written as a
resource is on one group: what else it names is read as on that group. `Fn::If` is followed where
it chooses a list of tags, a tag or its key, a list of rules, a rule, the group a rule names, its
protocol and its ports, the name of an import or of an export, and the parts that `Fn::Join` joins
into one; what `AWS::NoValue` leaves there is not there. A group is a seat when it carries the tag
in any of these ways, and the edge when it carries its tag in all of them. A list of rules, a rule
or a list of tags that is written in any other way than as one is refused: it may hold anything.

**How an import is followed.** To the export that writes the same name: the same text, or the
same text around the pseudo parameters that hold one value in every stack of an environment (the
region, the account, the partition, the URL suffix), in `Fn::Sub`, with the variables it binds
itself read as what they are bound to, or in `Fn::Join`. The export must write that name however
its conditions hold: one whose name a condition chooses, or that a condition leaves out, may not
be there for the import. A rule follows no other import. A property of another resource that
imports such a name is read as naming what that export names, and any other import as naming what
any export names whose name the import's may be once deployed, since a name built from anything
else may be any text.
"""

from __future__ import annotations

import functools
import ipaddress
import re
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from types import ModuleType

    Template = Mapping[str, Any]
    Templates = Mapping[str, Template]
    # A group, or any resource, as `(template path, logical ID)`.
    Group = tuple[str, str]
    # Whether each condition holds, by `(template path, name)`: those a reading has asked about.
    Holds = Mapping[tuple[str, str], bool]
    Finding = tuple[str, str, str]

EDGE_TAG = "rhi-edge"
EDGE_VALUE = "public-load-balancer"
SEAT_TAG = "rhi-seat"
HTTPS = 443

NOT_THE_EDGE = "a group other than the public load balancer's admits every address"
EDGE_PORT = "the public load balancer's group admits every address on another port than 443"
TWO_EDGES = f"more than one group carries the tag {EDGE_TAG}"
NOT_READ = "a group writes its rules or its tags in a way the test cannot read"
UNRESOLVED = "a rule names its group, its source or its destination in a way the test cannot resolve"
SEAT_ADMITS_ANOTHER = "an ingress rule on a seat admits another source than the seat itself"
NAMES_A_SEAT = "a rule of another group names a seat"
COVERS_THE_VPC = (
    "an ingress rule admits a range that shares an address with a VPC, and is not the public load balancer's on TCP 443"
)
SEAT_ELSEWHERE = "a seat is named outside its own rules and the value of an environment variable"

GROUP = "AWS::EC2::SecurityGroup"
INGRESS = "AWS::EC2::SecurityGroupIngress"
EGRESS = "AWS::EC2::SecurityGroupEgress"
VPC = "AWS::EC2::VPC"
# Where a group writes its rules inline, by the type of the same rule as a resource.
INLINE = {INGRESS: "SecurityGroupIngress", EGRESS: "SecurityGroupEgress"}
RANGES = ("CidrIp", "CidrIpv6")
PREFIX_LIST = "SourcePrefixListId"
# How a rule names the group on its other side.
PEERS = {INGRESS: ("SourceSecurityGroupId", "SourceSecurityGroupName"), EGRESS: ("DestinationSecurityGroupId",)}
# Where a resource holds the values of its environment variables, which may carry a seat's ID as
# data, as the keys from its properties down; a list on the way stands for each of its items.
ENVIRONMENT = {
    "AWS::Lambda::Function": ("Environment", "Variables"),
    "AWS::ECS::TaskDefinition": ("ContainerDefinitions", "Environment", "Value"),
    "AWS::CodeBuild::Project": ("Environment", "EnvironmentVariables", "Value"),
}
EVERY_IPV4_ADDRESS = ipaddress.ip_network("0.0.0.0/0")
NO_VALUE = {"Ref": "AWS::NoValue"}
FUNCTION = re.compile(r"Ref$|Fn::")
# In the text of `Fn::Sub`, the name of what is substituted; `${!name}` substitutes nothing.
SUBSTITUTED = re.compile(r"\$\{([^!}][^}]*)\}")
VARIABLE = re.compile(r"\$\{([^}]*)\}")
# The pseudo parameters that hold one value in every stack an import can reach.
SAME_IN_EVERY_STACK = ("AWS::AccountId", "AWS::Partition", "AWS::Region", "AWS::URLSuffix")
# In the spelling of a name, a piece that deployment decides.
UNKNOWN = "${}"


class Export(NamedTuple):
    # Each name it may write, as `spelled`, and None if it may write none: one for each way its
    # conditions may hold.
    names: list[list[str] | None]
    value: Any
    path: str  # The template that declares it.


class Context(NamedTuple):
    """What a rule is judged against: the templates, and what they hold."""

    templates: Templates
    exports: list[Export]
    edges: list[Group]
    seats: list[Group]
    vpcs: list[Any]


class Undecided(Exception):
    """A reading asks whether a condition holds, and has not been told."""

    def __init__(self, condition: tuple[str, str]) -> None:
        super().__init__(condition)
        self.condition = condition


def each_way[T](read: Callable[[Holds], T]) -> list[T]:
    """What a reading gives, once for each way the conditions it asks about may hold, since the
    test does not know which do; what it gives twice is given once."""
    found: list[T] = []
    pending: list[Holds] = [{}]
    while pending:
        holds = pending.pop()
        try:
            given = read(holds)
        except Undecided as asked:
            pending += [{**holds, asked.condition: False}, {**holds, asked.condition: True}]
            continue
        if given not in found:
            found.append(given)
    return found


def holding(condition: str, path: str, holds: Holds) -> bool:
    """Whether a condition of the template at `path` holds."""
    if (path, condition) not in holds:
        raise Undecided((path, condition))
    return holds[path, condition]


def is_open(rule: Mapping[str, Any]) -> bool:
    """Whether the rule admits a range open to every address, or one the template does not fix."""
    for key in RANGES:
        if key not in rule:
            continue
        value = rule[key]
        if not isinstance(value, str):
            return True
        try:
            if ipaddress.ip_network(value, strict=False).prefixlen == 0:
                return True
        except ValueError:
            return True
    return False


def covers(rule: Mapping[str, Any], vpcs: list[Any]) -> bool:
    """Whether the rule admits a range that shares an address with a VPC, or a prefix list."""
    if PREFIX_LIST in rule:
        return True
    literal = rule.get("CidrIp")
    if not isinstance(literal, str):  # No IPv4 range, or one that is not a literal, which `is_open` reads.
        return False
    try:
        admitted = ipaddress.ip_network(literal, strict=False)
    except ValueError:  # `is_open` reads that one too.
        return False
    return any(admitted.overlaps(vpc) for vpc in vpcs)


def resources(templates: Templates) -> Iterator[tuple[str, str, Mapping[str, Any]]]:
    """Every resource of the templates, as `(template path, logical ID, resource)`."""
    for path, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            yield path, logical_id, resource


def vpc_ranges(templates: Templates) -> list[Any]:
    """The range of every VPC of the templates. One not written as a literal may be any range."""
    found = []
    for _, _, resource in resources(templates):
        if resource.get("Type") != VPC:
            continue
        block = properties_of(resource).get("CidrBlock")
        try:
            found.append(ipaddress.ip_network(block, strict=False) if isinstance(block, str) else EVERY_IPV4_ADDRESS)
        except ValueError:
            found.append(EVERY_IPV4_ADDRESS)
    return found


def number(value: Any) -> int | None:
    if type(value) is int:
        return value
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]+", value, re.ASCII) else None


def properties_of(resource: Mapping[str, Any]) -> Mapping[str, Any]:
    properties = resource.get("Properties")
    return properties if isinstance(properties, dict) else {}


def function_of(value: Any) -> tuple[Any, Any]:
    """The one function a value calls, with its argument; `(None, None)` for any other value."""
    return next(iter(value.items())) if isinstance(value, dict) and len(value) == 1 else (None, None)


def chosen_by(value: Any) -> tuple[str, Any, Any] | None:
    """The condition of an `Fn::If` and the two values it chooses between, when the value is one."""
    function, argument = function_of(value)
    if function == "Fn::If" and isinstance(argument, list) and len(argument) == 3 and isinstance(argument[0], str):
        return argument[0], argument[1], argument[2]
    return None


def chosen(value: Any, path: str, holds: Holds) -> Any:
    """A value of the template at `path` as the conditions leave it: what an `Fn::If` chooses,
    and what that one chooses in turn."""
    while choice := chosen_by(value):
        value = choice[1] if holding(choice[0], path, holds) else choice[2]
    return value


def only_https(rule: Mapping[str, Any], path: str, holds: Holds) -> bool:
    """Whether a rule of the template at `path` admits TCP 443 alone, as the conditions leave it."""
    protocol, first, last = (chosen(rule.get(key), path, holds) for key in ("IpProtocol", "FromPort", "ToPort"))
    return protocol in ("tcp", "6") and number(first) == HTTPS and number(last) == HTTPS


def tags_of(group: Mapping[str, Any], path: str, holds: Holds) -> list[tuple[str, Any]] | None:
    """The tags a group carries, as `(key, value)`. None when they are not written as a list of
    tags with literal keys: such a group may carry any tag."""
    tags = chosen(properties_of(group).get("Tags"), path, holds)
    if tags is None or tags == NO_VALUE:
        return []
    if not isinstance(tags, list):
        return None
    found = []
    for written in tags:
        tag = chosen(written, path, holds)
        if tag == NO_VALUE:
            continue
        key = chosen(tag.get("Key"), path, holds) if isinstance(tag, dict) else None
        if not isinstance(key, str):
            return None
        found.append((key, chosen(tag.get("Value"), path, holds)))
    return found


def tagged(templates: Templates, key: str, value: str | None = None, *, always: bool = False) -> list[Group]:
    """Every group of the templates that carries the tag, with the value when one is given: in
    some way its conditions may hold, or `always`, in each of them."""
    found = []
    for path, logical_id, resource in resources(templates):
        if resource.get("Type") != GROUP:
            continue
        carried = [
            tags is not None and any(k == key and (value is None or v == value) for k, v in tags)
            for tags in each_way(functools.partial(tags_of, resource, path))
        ]
        if all(carried) if always else any(carried):
            found.append((path, logical_id))
    return found


def variable(name: Any) -> str:
    """In the spelling of a name, what a reference to a parameter or a resource gives."""
    return "${" + name + "}" if name in SAME_IN_EVERY_STACK else UNKNOWN


def spelled(name: Any, path: str, holds: Holds) -> list[str]:
    """The name of an export, or the name an import asks for, piece by piece: a character, a
    pseudo parameter that holds one value in every stack as `${AWS::...}`, and UNKNOWN for what
    deployment decides in any other way."""
    name = chosen(name, path, holds)
    if isinstance(name, str):
        return list(name)
    function, argument = function_of(name)
    if function == "Ref":
        return [variable(argument)]
    if function == "Fn::Sub":
        text, bound = argument if isinstance(argument, list) and len(argument) == 2 else (argument, {})
        if isinstance(text, str) and isinstance(bound, dict):
            pieces: list[str] = []
            # The split alternates the text and the names of what is substituted.
            for n, piece in enumerate(VARIABLE.split(text)):
                if n % 2 == 0:
                    pieces += piece
                elif piece.startswith("!"):
                    pieces += "${" + piece[1:] + "}"
                elif piece in bound:
                    pieces += spelled(bound[piece], path, holds)
                else:
                    pieces.append(variable(piece))
            return pieces
    if function == "Fn::Join" and isinstance(argument, list) and len(argument) == 2:
        separator, parts = argument[0], chosen(argument[1], path, holds)
        if isinstance(separator, str) and isinstance(parts, list):
            return [
                piece
                for n, part in enumerate(parts)
                for piece in [*(separator if n else ""), *spelled(part, path, holds)]
            ]
    return [UNKNOWN]


def may_be(one: list[str], other: list[str]) -> bool:
    """Whether two names, as `spelled`, may be the same text once deployed."""
    # What both names start with, or end with, is the same text in both, a pseudo parameter
    # too: the rest decides. There, a piece that is not a character may be any text.
    for end in (0, -1):
        while one and other and one[end] == other[end] != UNKNOWN:
            one, other = (one[1:], other[1:]) if end == 0 else (one[:-1], other[:-1])

    @functools.cache
    def from_here(i: int, j: int) -> bool:
        if i < len(one) and len(one[i]) > 1:
            return from_here(i + 1, j) or (j < len(other) and from_here(i, j + 1))
        if j < len(other) and len(other[j]) > 1:
            return from_here(i, j + 1) or (i < len(one) and from_here(i + 1, j))
        if i == len(one) or j == len(other):
            return i == len(one) and j == len(other)
        return one[i] == other[j] and from_here(i + 1, j + 1)

    return from_here(0, 0)


def exported_as(output: Mapping[str, Any], path: str, holds: Holds) -> list[str] | None:
    """The name an output of the template at `path` exports its value under, as `spelled`; None
    when it exports none."""
    condition = output.get("Condition")
    if isinstance(condition, str) and not holding(condition, path, holds):
        return None
    export = chosen(output.get("Export"), path, holds)
    if export is None or export == NO_VALUE:
        return None
    return spelled(export.get("Name") if isinstance(export, dict) else None, path, holds)


def exports_of(templates: Templates) -> list[Export]:
    found = []
    for path, template in templates.items():
        for output in template.get("Outputs", {}).values():
            names = each_way(functools.partial(exported_as, output, path))
            if names != [None]:
                found.append(Export(names, output.get("Value"), path))
    return found


def read_by(asked: list[str], context: Context, followed: frozenset[int], *, surely: bool) -> list[tuple[int, Export]]:
    """The exports that an import of a name, as `spelled`, reads, each with its place among the
    exports, and not those already `followed` on the way to this import.

    An export that writes the same name however its conditions hold, with nothing unknown in it,
    is the one the import reads: an environment holds one export of a name. Without one, the
    import reads none `surely`, and may read every export one of whose names its own may be."""
    exports = [(n, export) for n, export in enumerate(context.exports) if n not in followed]
    same = [(n, export) for n, export in exports if export.names == [asked] and UNKNOWN not in asked]
    if same or surely:
        return same
    return [(n, export) for n, export in exports if any(name and may_be(asked, name) for name in export.names)]


def group_of(
    value: Any, path: str, context: Context, holds: Holds, followed: frozenset[int] = frozenset()
) -> Group | None:
    """The group that a value, written in the template at `path`, names: by `Ref`, by
    `Fn::GetAtt` of `GroupId`, or through an import of either. None for a value that names a
    group in any other way, or that is not there."""
    function, argument = function_of(chosen(value, path, holds))
    if function == "Fn::ImportValue":
        read = read_by(spelled(argument, path, holds), context, followed, surely=True)
        if len(read) != 1:
            return None
        ((n, export),) = read
        return group_of(export.value, export.path, context, holds, followed | {n})
    if function == "Fn::GetAtt" and isinstance(argument, str):
        argument = argument.split(".", 1)
    name = None
    if function == "Ref":
        name = argument
    elif function == "Fn::GetAtt" and isinstance(argument, list) and argument[1:] == ["GroupId"]:
        name = argument[0]
    if isinstance(name, str) and context.templates[path].get("Resources", {}).get(name, {}).get("Type") == GROUP:
        return path, name
    return None


def problems(kind: str, group: Group, body: Mapping[str, Any], path: str, context: Context, holds: Holds) -> list[str]:
    """What is refused in one rule of a group, written in the template at `path`."""
    found = []
    named_by = {key: chosen(body[key], path, holds) for key in PEERS[kind] if key in body}
    peers = [group_of(value, path, context, holds) for value in named_by.values() if value != NO_VALUE]
    if None in peers:
        found.append(UNRESOLVED)
    if any(peer in context.seats and peer != group for peer in peers):
        found.append(NAMES_A_SEAT)
    if kind != INGRESS:
        return found
    # A range or a prefix list is a source however it is written.
    sources = [key for key in (*RANGES, PREFIX_LIST) if key in body] + [
        key for key, value in named_by.items() if value != NO_VALUE
    ]
    if group in context.seats and (sources != ["SourceSecurityGroupId"] or peers != [group]):
        found.append(SEAT_ADMITS_ANOTHER)
    edge_on_https = group in context.edges and only_https(body, path, holds)
    if is_open(body):
        if group not in context.edges:
            found.append(NOT_THE_EDGE)
        elif not edge_on_https:
            found.append(EDGE_PORT)
    elif covers(body, context.vpcs) and not edge_on_https:
        found.append(COVERS_THE_VPC)
    return found


def in_the_rules_of(
    resource: Mapping[str, Any], kind: str, group: Group, context: Context, holds: Holds
) -> list[Finding]:
    """What is refused in the rules of one kind that a group writes inline."""
    path = group[0]
    listing = chosen(properties_of(resource).get(INLINE[kind]), path, holds)
    if listing is None or listing == NO_VALUE:
        return []
    if not isinstance(listing, list):  # A list of rules not written as one may hold any rule.
        return [(*group, NOT_READ)]
    found = []
    for written in listing:
        body = chosen(written, path, holds)
        if body == NO_VALUE:
            continue
        if isinstance(body, dict) and not any(map(FUNCTION.match, body)):
            found += problems(kind, group, body, path, context, holds)
        else:  # Nor is a rule that a function gives written as one.
            found.append(NOT_READ)
    return [(*group, what) for what in found]


def in_the_rule(
    resource: Mapping[str, Any], kind: str, written_in: Group, context: Context, holds: Holds
) -> list[Finding]:
    """What is refused in a rule written as a resource: on its group, or on the resource when its
    group is not resolved, since the rule could be on any group, a seat included."""
    body = properties_of(resource)
    group = group_of(body.get("GroupId"), written_in[0], context, holds)
    if group is None:
        return [(*written_in, UNRESOLVED)]
    return [(*group, what) for what in problems(kind, group, body, written_in[0], context, holds)]


def in_rules(context: Context) -> Iterator[Finding]:
    """What is refused in every rule of the templates, ingress and egress, inline and as a
    resource, each way the conditions it depends on may hold."""
    for path, logical_id, resource in resources(context.templates):
        kind = resource.get("Type")
        here = (path, logical_id)
        if kind == GROUP:
            for inline in INLINE:
                read = functools.partial(in_the_rules_of, resource, inline, here, context)
                yield from (finding for found in each_way(read) for finding in found)
        elif kind in INLINE:
            read = functools.partial(in_the_rule, resource, kind, here, context)
            yield from (finding for found in each_way(read) for finding in found)


def without(value: Any, keys: tuple[str, ...]) -> Any:
    """A copy of a value without what the keys lead to. On the way, a list stands for each of its
    items, and an `Fn::If` for each of the two values it chooses between."""
    if not keys:
        return None
    if isinstance(value, list):
        return [without(item, keys) for item in value]
    choice = chosen_by(value)
    if choice:
        return {"Fn::If": [choice[0], without(choice[1], keys), without(choice[2], keys)]}
    if isinstance(value, dict) and keys[0] in value:
        return value | {keys[0]: without(value[keys[0]], keys[1:])}
    return value


def named(
    value: Any, path: str, context: Context, holds: Holds | None = None, followed: frozenset[int] = frozenset()
) -> Iterator[Group]:
    """Every resource that a value, written in the template at `path`, names at any depth: by
    `Ref`, by `Fn::GetAtt` of any attribute, by a name in the text of `Fn::Sub` that the function
    does not bind itself, and through an import, read as every export it may read, of a value
    that names it. In whichever value a condition chooses, or, told how the conditions hold, in
    the one they choose."""
    if holds is not None:
        value = chosen(value, path, holds)
    if isinstance(value, list):
        for item in value:
            yield from named(item, path, context, holds, followed)
    if not isinstance(value, dict):
        return
    for function, argument in value.items():
        names: list[Any] = []
        if function == "Ref":
            names = [argument]
        elif function == "Fn::GetAtt" and isinstance(argument, (str, list)):
            names = argument.split(".")[:1] if isinstance(argument, str) else argument[:1]
        elif function == "Fn::Sub":
            text, bound = (argument[0], argument[-1]) if isinstance(argument, list) and argument else (argument, {})
            bound = bound if isinstance(bound, dict) else {}
            if isinstance(text, str):
                names = [name.split(".")[0] for name in SUBSTITUTED.findall(text) if name not in bound]
        elif function == "Fn::ImportValue":
            read = functools.partial(spelled, argument, path)
            for asked in each_way(read) if holds is None else [read(holds)]:
                for n, export in read_by(asked, context, followed, surely=False):
                    yield from named(export.value, export.path, context, holds, followed | {n})
        yield from ((path, name) for name in names if isinstance(name, str))
        yield from named(argument, path, context, holds, followed)


def beside_its_group(properties: Mapping[str, Any], kind: str, path: str, context: Context, holds: Holds) -> bool:
    """Whether a rule written as a resource names a seat that it is not on, anywhere but as its
    source or its destination, which are left to `problems`."""
    own = group_of(properties.get("GroupId"), path, context, holds)
    rest = {key: value for key, value in properties.items() if key not in PEERS[kind]}
    return any(group in context.seats and group != own for group in named(rest, path, context, holds))


def seats_elsewhere(context: Context) -> Iterator[Finding]:
    """Every resource with a property that names a seat where none may be named.

    A rule's source and destination are left to `problems`. A seat's own rules may name it in
    their other properties too, a description for one; nothing else of the seat may. A rule
    written as a resource is the seat's own only as far as it is on the seat: it is read once for
    each way its conditions may hold, as on the one group it is then on."""
    seats = set(context.seats)
    for path, logical_id, resource in resources(context.templates):
        kind = resource.get("Type")
        properties = properties_of(resource)
        # What is read, with the groups that may be named there.
        parts: list[tuple[Any, set[Group]]] = [(properties, set())]
        if kind == GROUP:
            inline: Any = {key: properties[key] for key in INLINE.values() if key in properties}
            rest = {key: value for key, value in properties.items() if key not in inline}
            for rule_kind, key in INLINE.items():
                for peer in PEERS[rule_kind]:
                    inline = without(inline, (key, peer))
            parts = [(rest, set()), (inline, {(path, logical_id)})]
        elif kind in ENVIRONMENT:
            parts = [(without(properties, ENVIRONMENT[kind]), set())]
        if kind in INLINE:
            refused = any(each_way(functools.partial(beside_its_group, properties, kind, path, context)))
        else:
            refused = any(seats & (set(named(part, path, context)) - own) for part, own in parts)
        if refused:
            yield path, logical_id, SEAT_ELSEWHERE


def violations(templates: Templates) -> list[Finding]:
    """Everything that is refused, as `(template path, logical ID, what)`: a rule by its group,
    or by the resource that writes it when its group is not resolved."""
    edges = tagged(templates, EDGE_TAG, EDGE_VALUE, always=True)
    context = Context(templates, exports_of(templates), edges, tagged(templates, SEAT_TAG), vpc_ranges(templates))
    found = [(path, logical_id, TWO_EDGES) for path, logical_id in edges] if len(edges) > 1 else []
    for path, logical_id, resource in resources(templates):
        if resource.get("Type") == GROUP and None in each_way(functools.partial(tags_of, resource, path)):
            # The group may be a seat.
            found.append((path, logical_id, NOT_READ))
    found.extend(in_rules(context))
    found.extend(seats_elsewhere(context))
    return list(dict.fromkeys(found))


def test_nothing_but_the_public_load_balancer_faces_the_internet(templates: dict[str, dict[str, Any]]) -> None:
    assert violations(templates) == []


BUILT = "built.template.json"


def built(
    cdk: ModuleType, *, open_rule: dict[str, Any] | None = None, form: str = "inline", edge_rule: Any = None
) -> dict[str, Any]:
    """A template, built by the CDK, with the edge group open on 443 (or on `edge_rule`) and an
    instance group, with `open_rule` on it in the given form."""
    ec2 = cdk.aws_ec2
    stack = cdk.Stack()
    https = ec2.CfnSecurityGroup.IngressProperty(ip_protocol="tcp", from_port=HTTPS, to_port=HTTPS, cidr_ip="0.0.0.0/0")
    ec2.CfnSecurityGroup(
        stack,
        "Edge",
        group_description="edge",
        security_group_ingress=[edge_rule or https],
        tags=[cdk.CfnTag(key=EDGE_TAG, value=EDGE_VALUE)],
    )
    inline = [ec2.CfnSecurityGroup.IngressProperty(**open_rule)] if open_rule and form == "inline" else None
    instances = ec2.CfnSecurityGroup(stack, "Instances", group_description="instances", security_group_ingress=inline)
    if open_rule and form == "separate":
        ec2.CfnSecurityGroupIngress(stack, "Open", group_id=instances.attr_group_id, **open_rule)
    return {BUILT: cdk.assertions.Template.from_stack(stack).to_json()}


def found(templates: dict[str, Any]) -> list[tuple[str, str]]:
    return [(logical_id, what) for _, logical_id, what in violations(templates)]


@pytest.mark.parametrize("form", ["inline", "separate"])
@pytest.mark.parametrize("cidr", [{"cidr_ip": "0.0.0.0/0"}, {"cidr_ipv6": "::/0"}], ids=["IPv4", "IPv6"])
def test_detects_an_open_rule(cdk: ModuleType, form: str, cidr: dict[str, str]) -> None:
    assert found(built(cdk)) == []
    engine = {"ip_protocol": "tcp", "from_port": 8000, "to_port": 8000} | cidr
    assert found(built(cdk, open_rule=engine, form=form)) == [("Instances", NOT_THE_EDGE)]


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param({"ip_protocol": "tcp", "from_port": 80, "to_port": 80, "cidr_ip": "0.0.0.0/0"}, id="port 80"),
        pytest.param({"ip_protocol": "tcp", "from_port": 0, "to_port": 65535, "cidr_ipv6": "::/0"}, id="every port"),
        pytest.param({"ip_protocol": "-1", "cidr_ip": "0.0.0.0/0"}, id="every protocol"),
    ],
)
def test_detects_the_edge_open_on_another_port(cdk: ModuleType, rule: dict[str, Any]) -> None:
    edge_rule = cdk.aws_ec2.CfnSecurityGroup.IngressProperty(**rule)
    assert found(built(cdk, edge_rule=edge_rule)) == [("Edge", EDGE_PORT)]


def parameters(*names: str) -> dict[str, dict[str, str]]:
    return {name: {"Type": "String"} for name in names}


def when(then: Any, otherwise: Any) -> dict[str, Any]:
    """A value that a condition of the template chooses."""
    return {"Fn::If": ["Enabled", then, otherwise]}


def by_hand(*extra: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    """A template written by hand: the edge group, an instance group, and the extra resources,
    which replace a group of the same name."""
    edge = {"Tags": [{"Key": EDGE_TAG, "Value": EDGE_VALUE}], "SecurityGroupIngress": []}
    resources = {"Edge": {"Type": GROUP, "Properties": edge}, "Instances": {"Type": GROUP, "Properties": {}}}
    return {BUILT: {"Parameters": parameters("Range", "List", "Block"), "Resources": resources | dict(extra)}}


def test_detects_a_second_edge() -> None:
    assert found(by_hand()) == []
    other = ("Other", {"Type": GROUP, "Properties": {"Tags": [{"Key": EDGE_TAG, "Value": EDGE_VALUE}]}})
    assert found(by_hand(other)) == [("Edge", TWO_EDGES), ("Other", TWO_EDGES)]


def test_knows_the_edge_only_when_it_carries_its_tag_whatever_a_condition_chooses() -> None:
    tags = [{"Key": EDGE_TAG, "Value": EDGE_VALUE}]

    def edge(tags: Any) -> tuple[str, dict[str, Any]]:
        properties = {"Tags": tags, "SecurityGroupIngress": [on_port(HTTPS, CidrIp="0.0.0.0/0")]}
        return "Edge", {"Type": GROUP, "Properties": properties}

    assert found(by_hand(edge(when(tags, [*tags, {"Key": "other", "Value": "tag"}])))) == []
    assert found(by_hand(edge(when(tags, [])))) == [("Edge", NOT_THE_EDGE)]


def on_port(port: int, **source: Any) -> dict[str, Any]:
    return {"IpProtocol": "tcp", "FromPort": port, "ToPort": port} | source


@pytest.mark.parametrize(
    ("chosen_between", "expected"),
    [
        pytest.param({"IpProtocol": when("6", "tcp")}, [], id="TCP by its name or its number"),
        pytest.param({"IpProtocol": when("tcp", "udp")}, [EDGE_PORT], id="TCP or another protocol"),
        pytest.param({"ToPort": when(HTTPS, 8443)}, [EDGE_PORT], id="443 or more ports"),
    ],
)
def test_reads_the_protocol_and_the_ports_of_a_rule_as_a_condition_may_choose_them(
    chosen_between: dict[str, Any], expected: list[str]
) -> None:
    properties = {
        "Tags": [{"Key": EDGE_TAG, "Value": EDGE_VALUE}],
        "SecurityGroupIngress": [on_port(HTTPS, CidrIp="0.0.0.0/0") | chosen_between],
    }
    assert found(by_hand(("Edge", {"Type": GROUP, "Properties": properties}))) == [("Edge", what) for what in expected]


@pytest.mark.parametrize(
    ("group", "rule", "expected"),
    [
        pytest.param("Instances", on_port(HTTPS, CidrIp="10.0.16.0/24"), [COVERS_THE_VPC], id="a private subnet"),
        pytest.param("Instances", on_port(HTTPS, CidrIp="10.0.0.0/8"), [COVERS_THE_VPC], id="a range around the VPC"),
        pytest.param("Instances", on_port(HTTPS, CidrIp={"Ref": "Range"}), [NOT_THE_EDGE], id="a range of a parameter"),
        pytest.param("Instances", on_port(HTTPS, SourcePrefixListId={"Ref": "List"}), [COVERS_THE_VPC], id="a list"),
        pytest.param("Edge", on_port(22, CidrIp="10.0.0.0/16"), [COVERS_THE_VPC], id="the edge, on port 22"),
        pytest.param("Instances", on_port(HTTPS, CidrIp="192.0.2.0/24"), [], id="a range outside the VPC"),
        pytest.param("Edge", on_port(HTTPS, CidrIp="0.0.0.0/0"), [], id="the edge, from every address on 443"),
    ],
)
def test_detects_a_range_that_covers_the_private_subnets(group: str, rule: dict[str, Any], expected: list[str]) -> None:
    vpc = ("Vpc", {"Type": VPC, "Properties": {"CidrBlock": "10.0.0.0/16"}})
    assert found(by_hand(vpc)) == []
    admitted = ("Admitted", {"Type": INGRESS, "Properties": {"GroupId": {"Ref": group}} | rule})
    assert found(by_hand(vpc, admitted)) == [(group, what) for what in expected]


@pytest.mark.parametrize(
    ("ingress", "expected"),
    [
        pytest.param(when([on_port(HTTPS, CidrIp="10.0.16.0/24")], []), [COVERS_THE_VPC], id="the list"),
        pytest.param([when(on_port(HTTPS, CidrIp="10.0.16.0/24"), NO_VALUE)], [COVERS_THE_VPC], id="a rule"),
        pytest.param(when([on_port(HTTPS, CidrIp="192.0.2.0/24")], NO_VALUE), [], id="a range outside the VPC"),
        # A range that a condition chooses is not a literal, wherever its two values are.
        pytest.param(
            [on_port(HTTPS, CidrIp=when("192.0.2.0/24", "198.51.100.0/24"))], [NOT_THE_EDGE], id="the range of a rule"
        ),
        pytest.param({"Fn::GetAtt": ["Custom", "Rules"]}, [NOT_READ], id="a list that another resource gives"),
        pytest.param([{"Fn::GetAtt": ["Custom", "Rule"]}], [NOT_READ], id="a rule that another resource gives"),
    ],
)
def test_reads_an_inline_rule_as_each_value_a_condition_may_choose(ingress: Any, expected: list[str]) -> None:
    vpc = ("Vpc", {"Type": VPC, "Properties": {"CidrBlock": "10.0.0.0/16"}})
    instances = ("Instances", {"Type": GROUP, "Properties": {"SecurityGroupIngress": ingress}})
    assert found(by_hand(vpc, instances)) == [("Instances", what) for what in expected]


def test_reads_a_vpc_whose_range_is_not_a_literal_as_any_range() -> None:
    vpc = ("Vpc", {"Type": VPC, "Properties": {"CidrBlock": {"Ref": "Block"}}})
    rule = {"GroupId": {"Ref": "Instances"}} | on_port(HTTPS, CidrIp="192.0.2.0/24")
    assert found(by_hand(vpc, ("Admitted", {"Type": INGRESS, "Properties": rule}))) == [("Instances", COVERS_THE_VPC)]


FIRST, SECOND = "first.template.json", "second.template.json"
EXPORT = "First:Seat"
IMPORTED = {"Fn::ImportValue": EXPORT}
FORMS = ["inline", "standalone", "imported"]


def att(name: str) -> dict[str, Any]:
    return {"Fn::GetAtt": [name, "GroupId"]}


def seated(tags: Any = None) -> dict[str, dict[str, Any]]:
    """Two templates written by hand. The first holds a seat, whose one rule admits every protocol
    from itself, and another group, and exports the seat's ID in an output. The second holds
    another group of its own."""
    seat = {"Type": GROUP, "Properties": {"Tags": tags or [{"Key": SEAT_TAG, "Value": "7"}]}}
    itself = {"GroupId": att("Seat"), "IpProtocol": "-1", "SourceSecurityGroupId": att("Seat")}
    first = {
        "Seat": seat,
        "Itself": {"Type": INGRESS, "Properties": itself},
        "Other": {"Type": GROUP, "Properties": {}},
    }
    declared = parameters("Chosen", "List")
    outputs = {"SeatId": {"Value": att("Seat"), "Export": {"Name": EXPORT}}}
    return {
        FIRST: {"Parameters": declared, "Resources": first, "Outputs": outputs},
        SECOND: {"Parameters": declared, "Resources": {"Other": {"Type": GROUP, "Properties": {}}}},
    }


def with_rule(
    form: str, kind: str, on: str, rule: dict[str, Any], *, seat_as: str | None = None
) -> dict[str, dict[str, Any]]:
    """The templates of `seated` with one more rule, `Rule`, on the seat or on the other group:
    inline, standalone in the first template, standalone in the second, where the seat is named
    through its import (`imported`), or standalone on a group that a parameter gives
    (`parameter`). `seat_as` is the property of the rule that names the seat."""
    templates = seated()
    path, seat = (SECOND, IMPORTED) if form == "imported" else (FIRST, att("Seat"))
    body = on_port(22) | rule | ({seat_as: seat} if seat_as else {})
    resources = templates[path]["Resources"]
    if form == "inline":
        resources[on]["Properties"][INLINE[kind]] = [body]
    else:
        group = {"Ref": "Chosen"} if form == "parameter" else seat if on == "Seat" else att("Other")
        resources["Rule"] = {"Type": kind, "Properties": {"GroupId": group} | body}
    return templates


def seat_tag(value: Any = "7") -> dict[str, Any]:
    return {"Key": SEAT_TAG, "Value": value}


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        pytest.param([seat_tag("7")], SEAT_ADMITS_ANOTHER, id="a number"),
        pytest.param([seat_tag("")], SEAT_ADMITS_ANOTHER, id="empty"),
        pytest.param([seat_tag({"Ref": "Chosen"})], SEAT_ADMITS_ANOTHER, id="a parameter"),
        pytest.param(when([seat_tag("7")], [seat_tag("8")]), SEAT_ADMITS_ANOTHER, id="either way a condition holds"),
        pytest.param([when(seat_tag(), NO_VALUE)], SEAT_ADMITS_ANOTHER, id="one way a condition holds"),
        pytest.param([{"Key": when("other", SEAT_TAG), "Value": "7"}], SEAT_ADMITS_ANOTHER, id="a key that is chosen"),
        pytest.param([{"Key": {"Ref": "Chosen"}, "Value": "7"}], NOT_READ, id="a key that a parameter gives"),
        pytest.param({"Ref": "Chosen"}, NOT_READ, id="tags that a parameter gives"),
    ],
)
def test_knows_a_seat_by_its_tag_whatever_its_value(tags: Any, expected: str) -> None:
    templates = seated(tags)
    for group in ("Seat", "Other"):
        templates[FIRST]["Resources"][group]["Properties"]["SecurityGroupIngress"] = [
            on_port(22, CidrIp="192.0.2.0/24")
        ]
    assert violations(templates) == [(FIRST, "Seat", expected)]


@pytest.mark.parametrize(
    ("kind", "rule", "expected"),
    [
        pytest.param(INGRESS, {"GroupId": "sg-1234567890abcdef0"}, [("Rule", UNRESOLVED)], id="on a literal ID"),
        pytest.param(INGRESS, {"GroupName": "default"}, [("Rule", UNRESOLVED)], id="on a group name"),
        pytest.param(
            EGRESS, {"GroupId": {"Fn::ImportValue": "Elsewhere:Group"}}, [("Rule", UNRESOLVED)], id="on an import"
        ),
        pytest.param(
            INGRESS,
            {"GroupId": att("Other"), "SourceSecurityGroupName": "default"},
            [("Other", UNRESOLVED)],
            id="from a group name",
        ),
        pytest.param(
            INGRESS,
            {"GroupId": att("Other"), "SourceSecurityGroupId": {"Ref": "Chosen"}},
            [("Other", UNRESOLVED)],
            id="from a parameter",
        ),
        pytest.param(
            EGRESS,
            {"GroupId": att("Other"), "DestinationSecurityGroupId": "sg-1234567890abcdef0"},
            [("Other", UNRESOLVED)],
            id="to a literal ID",
        ),
        pytest.param(
            INGRESS,
            {"GroupId": {"Ref": "Other"}, "SourceSecurityGroupId": {"Fn::GetAtt": "Other.GroupId"}},
            [],
            id="on a group and from it, by reference",
        ),
        pytest.param(
            INGRESS,
            {"GroupId": att("Other"), "SourceSecurityGroupId": {"Ref": "Seat"}},
            [("Other", NAMES_A_SEAT)],
            id="from a seat, by reference",
        ),
    ],
)
def test_detects_a_rule_whose_group_it_cannot_resolve(
    kind: str, rule: dict[str, Any], expected: list[tuple[str, str]]
) -> None:
    templates = seated()
    templates[FIRST]["Resources"]["Rule"] = {"Type": kind, "Properties": on_port(22) | rule}
    assert found(templates) == expected


@pytest.mark.parametrize("form", [*FORMS, "parameter"])
@pytest.mark.parametrize(
    ("source", "itself_as", "also"),
    [
        pytest.param({"CidrIp": "192.0.2.0/24"}, None, [], id="a range"),
        pytest.param({"SourcePrefixListId": {"Ref": "List"}}, None, [COVERS_THE_VPC], id="a prefix list"),
        pytest.param({"SourceSecurityGroupId": att("Other")}, None, [], id="another group"),
        pytest.param({"CidrIp": "192.0.2.0/24"}, "SourceSecurityGroupId", [], id="itself and a range"),
    ],
)
def test_detects_a_seat_that_admits_another_source(
    form: str, source: dict[str, Any], itself_as: str | None, also: list[str]
) -> None:
    assert violations(seated()) == []
    refused = violations(with_rule(form, INGRESS, "Seat", source, seat_as=itself_as))
    if form == "parameter":
        # The group may be the seat.
        assert refused == [(FIRST, "Rule", UNRESOLVED)]
    else:
        assert refused == [(FIRST, "Seat", what) for what in [SEAT_ADMITS_ANOTHER, *also]]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("kind", "peer"),
    [(INGRESS, "SourceSecurityGroupId"), (EGRESS, "DestinationSecurityGroupId")],
    ids=["ingress", "egress"],
)
def test_detects_another_group_that_names_a_seat(form: str, kind: str, peer: str) -> None:
    # The same rule passes when it names its own group.
    assert violations(with_rule(form, kind, "Other", {peer: att("Other")})) == []
    path = SECOND if form == "imported" else FIRST
    assert violations(with_rule(form, kind, "Other", {}, seat_as=peer)) == [(path, "Other", NAMES_A_SEAT)]


@pytest.mark.parametrize("through", ["directly", "an import"])
@pytest.mark.parametrize(
    ("kind", "properties", "expected"),
    [
        pytest.param(
            "AWS::EC2::LaunchTemplate",
            lambda seat: {"LaunchTemplateData": {"NetworkInterfaces": [{"DeviceIndex": 0, "Groups": [seat]}]}},
            [SEAT_ELSEWHERE],
            id="a launch template",
        ),
        pytest.param(
            "AWS::EC2::Instance", lambda seat: {"SecurityGroupIds": [seat]}, [SEAT_ELSEWHERE], id="an instance"
        ),
        pytest.param(
            "AWS::EC2::NetworkInterface", lambda seat: {"GroupSet": [seat]}, [SEAT_ELSEWHERE], id="a network interface"
        ),
        pytest.param(
            "AWS::ECS::Service",
            lambda seat: {"NetworkConfiguration": {"AwsvpcConfiguration": {"SecurityGroups": [seat]}}},
            [SEAT_ELSEWHERE],
            id="a service",
        ),
        pytest.param(
            "AWS::Lambda::Function",
            lambda seat: {"VpcConfig": {"SecurityGroupIds": [seat]}, "Environment": {"Variables": {"SEAT": seat}}},
            [SEAT_ELSEWHERE],
            id="a function",
        ),
        pytest.param(
            "AWS::CodeBuild::Project",
            lambda seat: {"VpcConfig": {"SecurityGroupIds": [seat]}},
            [SEAT_ELSEWHERE],
            id="a build project",
        ),
        pytest.param(
            "AWS::ImageBuilder::InfrastructureConfiguration",
            lambda seat: {"SecurityGroupIds": [seat]},
            [SEAT_ELSEWHERE],
            id="an Image Builder infrastructure configuration",
        ),
        pytest.param(
            "AWS::Lambda::Function",
            lambda seat: {"Environment": {"Variables": {"SEAT": seat}}},
            [],
            id="a function's environment variable",
        ),
        pytest.param(
            "AWS::ECS::TaskDefinition",
            lambda seat: {"ContainerDefinitions": [{"Environment": [{"Name": "SEAT", "Value": seat}]}]},
            [],
            id="a container's environment variable",
        ),
        pytest.param(
            "AWS::ECS::TaskDefinition",
            lambda seat: {"ContainerDefinitions": [{"Environment": when([{"Name": "SEAT", "Value": seat}], [])}]},
            [],
            id="a container's environment variable that a condition chooses",
        ),
        pytest.param(
            "AWS::CodeBuild::Project",
            lambda seat: {"Environment": {"EnvironmentVariables": [{"Name": "SEAT", "Value": seat}]}},
            [],
            id="a build project's environment variable",
        ),
    ],
)
def test_detects_a_seat_where_an_interface_is_placed(
    through: str, kind: str, properties: Any, expected: list[str]
) -> None:
    # An output of the first template carries the seat's ID.
    assert violations(seated()) == []
    path, seat = (SECOND, IMPORTED) if through == "an import" else (FIRST, att("Seat"))
    templates = seated()
    templates[path]["Resources"]["Placed"] = {"Type": kind, "Properties": properties(seat)}
    assert violations(templates) == [(path, "Placed", what) for what in expected]


def test_lets_a_seat_be_named_by_any_property_of_its_own_rules_alone() -> None:
    described = {"Description": {"Fn::Sub": "Every protocol from ${Seat.GroupId}"}}
    templates = seated()
    templates[FIRST]["Resources"]["Itself"]["Properties"] |= described
    inline = {"IpProtocol": "-1", "SourceSecurityGroupId": att("Seat")} | described
    templates[FIRST]["Resources"]["Seat"]["Properties"]["SecurityGroupIngress"] = when([inline], [])
    assert violations(templates) == []
    of_another_group = with_rule("standalone", INGRESS, "Other", {"CidrIp": "192.0.2.0/24"} | described)
    assert violations(of_another_group) == [(FIRST, "Rule", SEAT_ELSEWHERE)]
    # Not by another property of the seat itself.
    templates[FIRST]["Resources"]["Seat"]["Properties"]["GroupDescription"] = {"Ref": "Seat"}
    assert violations(templates) == [(FIRST, "Seat", SEAT_ELSEWHERE)]


def test_reads_a_rule_that_a_condition_puts_on_a_seat_as_its_own_only_when_it_is_on_it() -> None:
    either = when(att("Seat"), att("Other"))
    templates = with_rule("standalone", INGRESS, "Other", {"SourceSecurityGroupId": either})
    rule = templates[FIRST]["Resources"]["Rule"]["Properties"]
    rule |= {"GroupId": either, "IpProtocol": "-1"}
    # On the seat from the seat, or on the other group from the other group.
    assert violations(templates) == []
    rule["Description"] = when({"Fn::Sub": "From ${Seat}"}, "From the other group")
    assert violations(templates) == []
    # The other way, the rule is the other group's.
    rule["Description"] = att("Seat")
    assert violations(templates) == [(FIRST, "Rule", SEAT_ELSEWHERE)]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param({"Fn::Sub": "The group ${Seat}"}, [SEAT_ELSEWHERE], id="a substitution"),
        pytest.param(
            {"Fn::Sub": ["${Group}", {"Group": {"Ref": "Seat"}}]}, [SEAT_ELSEWHERE], id="a variable bound to it"
        ),
        pytest.param({"Fn::Sub": ["${Seat}", {"Seat": "example"}]}, [], id="a variable that only bears its name"),
        pytest.param({"Fn::Sub": "${!Seat} and ${Other}"}, [], id="a text that only bears its name"),
        pytest.param({"Fn::GetAtt": ["Seat", "VpcId"]}, [SEAT_ELSEWHERE], id="another attribute"),
        pytest.param(when("none", {"Fn::Join": ["", ["sg ", att("Seat")]]}), [SEAT_ELSEWHERE], id="a chosen value"),
    ],
)
def test_detects_a_seat_however_a_property_names_it(value: Any, expected: list[str]) -> None:
    templates = seated()
    templates[FIRST]["Resources"]["Topic"] = {"Type": "AWS::SNS::Topic", "Properties": {"DisplayName": value}}
    assert found(templates) == [("Topic", what) for what in expected]


def test_follows_an_import_to_whatever_its_export_names() -> None:
    templates = seated()
    templates[FIRST]["Outputs"]["SeatId"]["Value"] = {"Fn::Sub": "${Seat.GroupId}"}
    name = {"Fn::ImportValue": when("First:Other", EXPORT)}
    templates[SECOND]["Resources"]["Topic"] = {"Type": "AWS::SNS::Topic", "Properties": {"DisplayName": name}}
    assert violations(templates) == [(SECOND, "Topic", SEAT_ELSEWHERE)]


REGIONAL = {"Fn::Sub": "${AWS::Region}-Seat"}
PER_STACK = {"Fn::Sub": "${AWS::StackName}-Seat"}
BOUND = {"Fn::Sub": ["${Label}-${!Seat}", {"Label": "Class"}]}


@pytest.mark.parametrize(
    ("exported_as", "imported_as", "rule", "placed"),
    [
        pytest.param(REGIONAL, REGIONAL, [], [SEAT_ELSEWHERE], id="the same substitution"),
        pytest.param(
            REGIONAL, {"Fn::Join": ["-", [{"Ref": "AWS::Region"}, "Seat"]]}, [], [SEAT_ELSEWHERE], id="the same text"
        ),
        pytest.param(BOUND, "Class-${Seat}", [], [SEAT_ELSEWHERE], id="a variable bound to a literal"),
        pytest.param(
            {"Fn::Join": ["-", when(["Class", "Seat"], ["Class-Seat"])]},
            "Class-Seat",
            [],
            [SEAT_ELSEWHERE],
            id="one name, whichever parts a condition chooses",
        ),
        pytest.param(
            when("First:Other", EXPORT),
            EXPORT,
            [UNRESOLVED, SEAT_ELSEWHERE],
            [SEAT_ELSEWHERE],
            id="a name that a condition chooses",
        ),
        pytest.param(
            REGIONAL, "here-Seat", [UNRESOLVED, SEAT_ELSEWHERE], [SEAT_ELSEWHERE], id="a literal the name may be"
        ),
        pytest.param(REGIONAL, "here-Other", [UNRESOLVED], [], id="a literal the name cannot be"),
        pytest.param(
            EXPORT, {"Fn::Sub": "${Chosen}:Seat"}, [UNRESOLVED, SEAT_ELSEWHERE], [SEAT_ELSEWHERE], id="a parameter"
        ),
        pytest.param(PER_STACK, PER_STACK, [UNRESOLVED, SEAT_ELSEWHERE], [SEAT_ELSEWHERE], id="the name of each stack"),
    ],
)
def test_follows_an_import_by_the_name_its_export_writes(
    exported_as: Any, imported_as: Any, rule: list[str], placed: list[str]
) -> None:
    """A rule of the seat, on it and from it through the import, passes when the import is
    followed; an instance placed in what the import may be is refused."""
    templates = seated()
    templates[FIRST]["Outputs"]["SeatId"]["Export"]["Name"] = exported_as
    seat = {"Fn::ImportValue": imported_as}
    itself = {"GroupId": seat, "IpProtocol": "-1", "SourceSecurityGroupId": seat}
    templates[SECOND]["Resources"]["Rule"] = {"Type": INGRESS, "Properties": itself}
    templates[SECOND]["Resources"]["Placed"] = {
        "Type": "AWS::EC2::Instance",
        "Properties": {"SecurityGroupIds": [seat]},
    }
    assert found(templates) == [("Rule", what) for what in rule] + [("Placed", what) for what in placed]


def test_follows_no_import_for_a_rule_to_an_export_that_a_condition_leaves_out() -> None:
    templates = seated()
    rule = {"GroupId": IMPORTED, "IpProtocol": "-1", "SourceSecurityGroupId": IMPORTED}
    templates[SECOND]["Resources"]["Rule"] = {"Type": INGRESS, "Properties": rule}
    assert violations(templates) == []
    templates[FIRST]["Outputs"]["SeatId"]["Condition"] = "Enabled"
    assert violations(templates) == [(SECOND, "Rule", UNRESOLVED), (SECOND, "Rule", SEAT_ELSEWHERE)]


def test_reads_an_export_that_a_condition_chooses_as_one_group_wherever_a_rule_imports_it() -> None:
    templates = seated()
    resources = templates[FIRST]["Resources"]
    resources["Second"] = resources["Seat"]
    templates[FIRST]["Outputs"]["SeatId"]["Value"] = when(att("Seat"), att("Second"))
    # Whichever seat is exported, the rule is on it and from it.
    itself = {"GroupId": IMPORTED, "IpProtocol": "-1", "SourceSecurityGroupId": IMPORTED}
    templates[SECOND]["Resources"]["Rule"] = {"Type": INGRESS, "Properties": itself}
    assert violations(templates) == []
    # One way the condition holds, a rule on the first seat from the exported one is from the second.
    across = {"GroupId": att("Seat"), "IpProtocol": "-1", "SourceSecurityGroupId": IMPORTED}
    resources["Rule"] = {"Type": INGRESS, "Properties": across}
    assert violations(templates) == [(FIRST, "Seat", NAMES_A_SEAT), (FIRST, "Seat", SEAT_ADMITS_ANOTHER)]


def test_tells_the_export_of_another_group_from_a_seat_s_by_what_their_names_do_not_share() -> None:
    templates = seated()
    templates[FIRST]["Outputs"]["SeatId"]["Export"]["Name"] = REGIONAL
    other = {"Fn::Sub": "${AWS::Region}-Other-Seat"}
    templates[FIRST]["Outputs"]["OtherId"] = {"Value": att("Other"), "Export": {"Name": other}}

    def placed(name: Any) -> list[tuple[str, str]]:
        properties = {"SecurityGroupIds": [{"Fn::ImportValue": name}]}
        templates[SECOND]["Resources"]["Placed"] = {"Type": "AWS::EC2::Instance", "Properties": properties}
        return found(templates)

    assert placed(other) == []
    # Nor when no export writes the import's name as the import does.
    assert placed({"Fn::Join": ["", [{"Ref": "AWS::Region"}, "-Other", {"Ref": "Chosen"}]]}) == []
    assert placed({"Fn::Join": ["", [{"Ref": "AWS::Region"}, {"Ref": "Chosen"}]]}) == [("Placed", SEAT_ELSEWHERE)]


def test_follows_the_import_that_the_cdk_writes(cdk: ModuleType) -> None:
    ec2 = cdk.aws_ec2
    app = cdk.App()
    first, second = cdk.Stack(app, "First"), cdk.Stack(app, "Second")
    seat = ec2.CfnSecurityGroup(first, "Seat", group_description="seat", tags=[cdk.CfnTag(key=SEAT_TAG, value="7")])
    ec2.CfnSecurityGroupIngress(
        first, "Itself", group_id=seat.attr_group_id, ip_protocol="-1", source_security_group_id=seat.attr_group_id
    )
    other = ec2.CfnSecurityGroup(second, "Other", group_description="other")
    ec2.CfnSecurityGroupEgress(
        second, "Rule", group_id=other.attr_group_id, ip_protocol="-1", destination_security_group_id=seat.attr_group_id
    )
    templates = {
        FIRST: cdk.assertions.Template.from_stack(first).to_json(),
        SECOND: cdk.assertions.Template.from_stack(second).to_json(),
    }
    assert violations({FIRST: templates[FIRST]}) == []
    assert violations(templates) == [(SECOND, "Other", NAMES_A_SEAT)]
