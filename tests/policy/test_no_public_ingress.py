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
anything at deployment. A prefix list may hold anything too, and counts as sharing an address
with a VPC, as does any IPv4 range beside a VPC whose `CidrBlock` is not a literal. An IPv6 range
shares none: the VPC has no IPv6 block.
"""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from types import ModuleType

    Template = Mapping[str, Any]
    Templates = Mapping[str, Template]
    # The value each stack exports under a name, with the path of the template that exports it.
    Exports = dict[str, tuple[Any, str]]
    # A group, as `(template path, logical ID)`.
    Group = tuple[str, str]

EDGE_TAG = "rhi-edge"
EDGE_VALUE = "public-load-balancer"
SEAT_TAG = "rhi-seat"
HTTPS = 443

NOT_THE_EDGE = "a group other than the public load balancer's admits every address"
EDGE_PORT = "the public load balancer's group admits every address on another port than 443"
TWO_EDGES = f"more than one group carries the tag {EDGE_TAG}"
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
SUBSTITUTION = re.compile(r"\$\{([^!}][^}]*)\}")


class Rule(NamedTuple):
    path: str  # The template that writes the rule.
    written_in: str  # The logical ID of the resource that writes it.
    kind: str  # INGRESS or EGRESS.
    group: Group | None  # The group the rule is on, when it is resolved.
    body: Mapping[str, Any]


class Context(NamedTuple):
    """What a rule is judged against: the templates, and what they hold."""

    templates: Templates
    exports: Exports
    edges: list[Group]
    seats: list[Group]
    vpcs: list[Any]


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


def vpc_ranges(templates: Templates) -> list[Any]:
    """The range of every VPC of the templates. One not written as a literal may be any range."""
    found = []
    for template in templates.values():
        for resource in template.get("Resources", {}).values():
            if resource.get("Type") != VPC:
                continue
            block = resource.get("Properties", {}).get("CidrBlock")
            try:
                found.append(
                    ipaddress.ip_network(block, strict=False) if isinstance(block, str) else EVERY_IPV4_ADDRESS
                )
            except ValueError:
                found.append(EVERY_IPV4_ADDRESS)
    return found


def number(value: Any) -> int | None:
    if type(value) is int:
        return value
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]+", value, re.ASCII) else None


def only_https(rule: Mapping[str, Any]) -> bool:
    return (
        rule.get("IpProtocol") in ("tcp", "6")
        and number(rule.get("FromPort")) == HTTPS
        and number(rule.get("ToPort")) == HTTPS
    )


def tagged(templates: Templates, key: str, value: str | None = None) -> list[Group]:
    """Every group of the templates that carries the tag, with the value when one is given."""
    return [
        (path, logical_id)
        for path, template in templates.items()
        for logical_id, resource in template.get("Resources", {}).items()
        if resource.get("Type") == GROUP
        and isinstance(tags := resource.get("Properties", {}).get("Tags"), list)
        and any(
            isinstance(tag, dict) and tag.get("Key") == key and (value is None or tag.get("Value") == value)
            for tag in tags
        )
    ]


def group_of(value: Any, path: str, templates: Templates, exports: Exports) -> Group | None:
    """The group that a value, written in the template at `path`, names: by `Ref`, by `Fn::GetAtt`
    of `GroupId`, or through an import of either. None when it names one in any other way."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((function, argument),) = value.items()
    if function == "Fn::ImportValue" and isinstance(argument, str) and argument in exports:
        exported, exporter = exports[argument]
        return group_of(exported, exporter, templates, exports)
    if function == "Fn::GetAtt" and isinstance(argument, str):
        argument = argument.split(".", 1)
    if function == "Ref" and isinstance(argument, str):
        name = argument
    elif function == "Fn::GetAtt" and isinstance(argument, list) and argument[1:] == ["GroupId"]:
        name = argument[0]
    else:
        return None
    resource = templates[path].get("Resources", {}).get(name)
    return (path, name) if isinstance(resource, dict) and resource.get("Type") == GROUP else None


def rules(templates: Templates, exports: Exports) -> Iterator[Rule]:
    """Every rule of the templates, ingress and egress, inline and as a resource."""
    for path, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            properties = resource.get("Properties", {})
            if resource.get("Type") == GROUP:
                for kind, key in INLINE.items():
                    for body in properties.get(key, []) or []:
                        # A rule not written as one is read as naming nothing.
                        yield Rule(path, logical_id, kind, (path, logical_id), body if isinstance(body, dict) else {})
            elif resource.get("Type") in INLINE:
                group = group_of(properties.get("GroupId"), path, templates, exports)
                yield Rule(path, logical_id, resource["Type"], group, properties)


def problems(rule: Rule, group: Group, context: Context) -> Iterator[str]:
    """What is refused in one rule of a group."""
    body = rule.body
    named = [key for key in PEERS[rule.kind] if key in body]
    peers = [group_of(body[key], rule.path, context.templates, context.exports) for key in named]
    if None in peers:
        yield UNRESOLVED
    if any(peer in context.seats and peer != group for peer in peers):
        yield NAMES_A_SEAT
    if rule.kind != INGRESS:
        return
    sources = [key for key in (*RANGES, PREFIX_LIST, *PEERS[INGRESS]) if key in body]
    if group in context.seats and (sources != ["SourceSecurityGroupId"] or peers != [group]):
        yield SEAT_ADMITS_ANOTHER
    edge_on_https = group in context.edges and only_https(body)
    if is_open(body):
        if group not in context.edges:
            yield NOT_THE_EDGE
        elif not edge_on_https:
            yield EDGE_PORT
    elif covers(body, context.vpcs) and not edge_on_https:
        yield COVERS_THE_VPC


def without(value: Any, keys: tuple[str, ...]) -> Any:
    """A copy of a value without what the keys lead to; a list on the way stands for each item."""
    if not keys:
        return None
    if isinstance(value, list):
        return [without(item, keys) for item in value]
    if isinstance(value, dict) and keys[0] in value:
        return value | {keys[0]: without(value[keys[0]], keys[1:])}
    return value


def groups_named(value: Any, path: str, templates: Templates, exports: Exports) -> Iterator[Group]:
    """Every group that a value names, at any depth, a name inside the text of `Fn::Sub` included."""
    found = group_of(value, path, templates, exports)
    if found is not None:
        yield found
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "Fn::Sub":
                text = item[0] if isinstance(item, list) and item else item
                for name in SUBSTITUTION.findall(text) if isinstance(text, str) else []:
                    reference = {"Fn::GetAtt": name} if "." in name else {"Ref": name}
                    yield from groups_named(reference, path, templates, exports)
            yield from groups_named(item, path, templates, exports)
    elif isinstance(value, list):
        for item in value:
            yield from groups_named(item, path, templates, exports)


def seats_elsewhere(context: Context) -> Iterator[tuple[str, str, str]]:
    """Every resource with a property that names a seat where none may be named.

    A rule's source and destination are left to `problems`. A seat's own rules may name it in
    their other properties too, a description for one."""
    for path, template in context.templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            kind = resource.get("Type")
            properties = resource.get("Properties", {})
            own = None
            if kind == GROUP:
                own = (path, logical_id)
                for inline, key in INLINE.items():
                    for peer in PEERS[inline]:
                        properties = without(properties, (key, peer))
            elif kind in INLINE:
                own = group_of(properties.get("GroupId"), path, context.templates, context.exports)
                for peer in PEERS[kind]:
                    properties = without(properties, (peer,))
            elif kind in ENVIRONMENT:
                properties = without(properties, ENVIRONMENT[kind])
            named = set(groups_named(properties, path, context.templates, context.exports))
            if named & (set(context.seats) - {own}):
                yield path, logical_id, SEAT_ELSEWHERE


def violations(templates: Templates) -> list[tuple[str, str, str]]:
    """Everything that is refused, as `(template path, logical ID, what)`: a rule by its group,
    or by the resource that writes it when its group is not resolved."""
    exports: Exports = {
        output["Export"]["Name"]: (output.get("Value"), path)
        for path, template in templates.items()
        for output in template.get("Outputs", {}).values()
        if isinstance(output.get("Export", {}).get("Name"), str)
    }
    edges = tagged(templates, EDGE_TAG, EDGE_VALUE)
    context = Context(templates, exports, edges, tagged(templates, SEAT_TAG), vpc_ranges(templates))
    found = [(path, logical_id, TWO_EDGES) for path, logical_id in edges] if len(edges) > 1 else []
    for rule in rules(templates, exports):
        if rule.group is None:
            # The rule could be on any group, a seat included.
            found.append((rule.path, rule.written_in, UNRESOLVED))
        else:
            found.extend((*rule.group, problem) for problem in problems(rule, rule.group, context))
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


def by_hand(*extra: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    """A template written by hand: the edge group, an instance group, and the extra resources."""
    edge = {"Tags": [{"Key": EDGE_TAG, "Value": EDGE_VALUE}], "SecurityGroupIngress": []}
    resources = {"Edge": {"Type": GROUP, "Properties": edge}, "Instances": {"Type": GROUP, "Properties": {}}}
    return {BUILT: {"Resources": resources | dict(extra)}}


def test_detects_a_second_edge() -> None:
    assert found(by_hand()) == []
    other = ("Other", {"Type": GROUP, "Properties": {"Tags": [{"Key": EDGE_TAG, "Value": EDGE_VALUE}]}})
    assert found(by_hand(other)) == [("Edge", TWO_EDGES), ("Other", TWO_EDGES)]


def on_port(port: int, **source: Any) -> dict[str, Any]:
    return {"IpProtocol": "tcp", "FromPort": port, "ToPort": port} | source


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


def seated(tag_value: Any = "7") -> dict[str, dict[str, Any]]:
    """Two templates written by hand. The first holds a seat, whose one rule admits every protocol
    from itself, and another group, and exports the seat's ID in an output. The second holds
    another group of its own."""
    seat = {"Type": GROUP, "Properties": {"Tags": [{"Key": SEAT_TAG, "Value": tag_value}]}}
    itself = {"GroupId": att("Seat"), "IpProtocol": "-1", "SourceSecurityGroupId": att("Seat")}
    first = {
        "Seat": seat,
        "Itself": {"Type": INGRESS, "Properties": itself},
        "Other": {"Type": GROUP, "Properties": {}},
    }
    return {
        FIRST: {"Resources": first, "Outputs": {"SeatId": {"Value": att("Seat"), "Export": {"Name": EXPORT}}}},
        SECOND: {"Resources": {"Other": {"Type": GROUP, "Properties": {}}}},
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


@pytest.mark.parametrize("value", ["7", "", {"Ref": "Chosen"}], ids=["a number", "empty", "a parameter"])
def test_knows_a_seat_by_its_tag_whatever_its_value(value: Any) -> None:
    templates = seated(value)
    for group in ("Seat", "Other"):
        templates[FIRST]["Resources"][group]["Properties"]["SecurityGroupIngress"] = [
            on_port(22, CidrIp="192.0.2.0/24")
        ]
    assert violations(templates) == [(FIRST, "Seat", SEAT_ADMITS_ANOTHER)]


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
    assert violations(templates) == []
    of_another_group = with_rule("standalone", INGRESS, "Other", {"CidrIp": "192.0.2.0/24"} | described)
    assert violations(of_another_group) == [(FIRST, "Rule", SEAT_ELSEWHERE)]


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
