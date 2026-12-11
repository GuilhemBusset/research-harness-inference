"""The web ACL of the public load balancer (system design, section 6.5): four rate limits and the
AWS IP reputation list, no rule that reads a request's body (evidence E18), no request sampling,
which would show the key headers in cleartext (evidence E26), and logs to a log group of its stack
that hold neither key header (section 6.6).

One of the four limits is the NAT gateway's address's, which every agent host leaves through (agent
hosts, section 6.5): the general rule leaves that address out, and both read it from one IP set,
which holds it as a reference to the NAT gateway's Elastic IP and is the only place of any
template that does.

The CDK is imported inside the tests, after `app_module` has started jsii (see conftest.py).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config

if TYPE_CHECKING:
    from types import ModuleType

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = config.load({"RHI_CONFIG": "example"})
REPUTATION = "AWSManagedRulesAmazonIpReputationList"
# The only managed rule group the ACL may hold: it reads the source address and nothing else.
ALLOWED_GROUPS = {REPUTATION}
KEY_HEADERS = {"authorization", "x-api-key"}  # section 6.4
# What a rate rule counts, beside the requests under a path prefix: those from an address of the
# ACL's IP set, and every other request.
FROM_THE_SET = "from the IP set"
NOT_FROM_THE_SET = "not from the IP set"


def resources(templates: dict[str, dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [r for t in templates.values() for r in t.get("Resources", {}).values() if r["Type"] == kind]


def body_inspection(acl: dict[str, Any]) -> list[str]:
    """Every part of the ACL's rules that reads a request's body, or could."""
    found: list[str] = []

    def walk(node: object, rule: str) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, rule)
        if not isinstance(node, dict):
            return
        group = node.get("ManagedRuleGroupStatement")
        if group is not None and group.get("Name") not in ALLOWED_GROUPS:
            found.append(f"{rule}: managed rule group {group.get('Name')}")
        for kind in ("RuleGroupReferenceStatement", "XssMatchStatement", "SqliMatchStatement"):
            if kind in node:
                found.append(f"{rule}: {kind}")
        field = node.get("FieldToMatch")
        if isinstance(field, dict) and {"Body", "JsonBody"} & field.keys():
            found.append(f"{rule}: a match on the body")
        for value in node.values():
            walk(value, rule)

    for rule in acl["Properties"].get("Rules", []):
        walk(rule["Statement"], rule["Name"])
    return found


def sampling_on(acl: dict[str, Any]) -> list[str]:
    """The ACL, or each of its rules, whose requests are sampled."""
    properties = acl["Properties"]
    parts = [("the ACL", properties["VisibilityConfig"])]
    parts += [(rule["Name"], rule["VisibilityConfig"]) for rule in properties.get("Rules", [])]
    return [name for name, visibility in parts if visibility["SampledRequestsEnabled"] is not False]


def unredacted(logging: dict[str, Any]) -> set[str]:
    """The key headers a logging configuration leaves in its logs."""
    redacted = logging["Properties"].get("RedactedFields", [])
    return KEY_HEADERS - {field["SingleHeader"]["Name"].lower() for field in redacted if "SingleHeader" in field}


def unprotected(acl: dict[str, Any]) -> set[str]:
    """The key headers the ACL's data protection does not replace by `REDACTED` everywhere WAF writes
    a request, a rule's match details and a rate rule's keys included."""
    protections = acl["Properties"].get("DataProtectionConfig", {}).get("DataProtections", [])
    protected: set[str] = set()
    for protection in protections:
        field = protection["Field"]
        everywhere = not protection.get("ExcludeRuleMatchDetails") and not protection.get("ExcludeRateBasedDetails")
        if field["FieldType"] == "SINGLE_HEADER" and protection["Action"] == "SUBSTITUTION" and everywhere:
            # Only the headers it names count: each key header is named, not left to a default.
            protected |= {key.lower() for key in field.get("FieldKeys", [])}
    return KEY_HEADERS - protected


def acl_of(templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    (acl,) = resources(templates, "AWS::WAFv2::WebACL")
    return acl


def network_of(templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The template that holds the ACL."""
    acl = acl_of(templates)
    (network,) = [t for t in templates.values() if acl in t["Resources"].values()]
    return network


def ip_set_of(template: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The one IP set of a template, after its logical ID."""
    ((set_id, ip_set),) = [(name, r) for name, r in template["Resources"].items() if r["Type"] == "AWS::WAFv2::IPSet"]
    return set_id, ip_set


def under(path_prefix: str) -> dict[str, Any]:
    """The statement of the requests whose path starts with the prefix, read as it is sent, with no
    transformation: `/AUTH/` is not under `/auth/`."""
    return {
        "ByteMatchStatement": {
            "FieldToMatch": {"UriPath": {}},
            "PositionalConstraint": "STARTS_WITH",
            "SearchString": path_prefix,
            "TextTransformations": [{"Priority": 0, "Type": "NONE"}],
        }
    }


def rate_rules(template: dict[str, Any]) -> dict[str, int]:
    """The limit of each rate rule of a template's ACL, in the rules' order, by what the rule
    counts: the path prefix it is scoped to, `FROM_THE_SET` or `NOT_FROM_THE_SET`, where the set is
    the template's one IP set. A rule that counts anything else is refused."""
    set_id, _ = ip_set_of(template)
    from_the_set = {"IPSetReferenceStatement": {"Arn": {"Fn::GetAtt": [set_id, "Arn"]}}}
    limits: dict[str, int] = {}
    for rule in acl_of({"": template})["Properties"]["Rules"]:
        rate = rule["Statement"].get("RateBasedStatement")
        if rate is None:
            continue
        assert (rate["AggregateKeyType"], rate["EvaluationWindowSec"]) == ("IP", 300)  # per address, 5 minutes
        assert rule["Action"] == {"Block": {}}
        scope = rate["ScopeDownStatement"]
        if scope == from_the_set:
            counted = FROM_THE_SET
        elif scope == {"NotStatement": {"Statement": from_the_set}}:
            counted = NOT_FROM_THE_SET
        else:
            counted = scope["ByteMatchStatement"]["SearchString"]
            assert scope == under(counted)
        assert counted not in limits
        limits[counted] = rate["Limit"]
    return limits


def holders_of_an_address(template: dict[str, Any]) -> list[str]:
    """Each place of a template's resources, outputs and parameters, by its path, that holds the
    address of an Elastic IP of the template: its `Ref` or its `PublicIp`, alone or in a `Fn::Sub`."""
    eips = {name for name, r in template.get("Resources", {}).items() if r["Type"] == "AWS::EC2::EIP"}
    found: list[str] = []

    def walk(node: object, path: str) -> None:
        if isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}/{index}")
        if not isinstance(node, dict):
            return
        attribute = node.get("Fn::GetAtt")
        if isinstance(attribute, str):
            attribute = attribute.split(".", 1)
        substituted = node.get("Fn::Sub")
        text = substituted[0] if isinstance(substituted, list) else substituted
        if (
            node.get("Ref") in eips
            or (isinstance(attribute, list) and attribute[0] in eips and attribute[1] == "PublicIp")
            or (isinstance(text, str) and any(f"${{{eip}{end}" in text for eip in eips for end in ("}", ".PublicIp}")))
        ):
            found.append(path)
        for key, value in node.items():
            walk(value, f"{path}/{key}")

    for section in ("Resources", "Outputs", "Parameters"):
        walk(template.get(section, {}), section)
    return found


def synthesize(app_module: ModuleType, settings: config.Config, outdir: Path) -> dict[str, dict[str, Any]]:
    """Every template of the app of this configuration, synthesized into `outdir`."""
    context = json.loads((REPO / "cdk.json").read_text(encoding="utf-8"))["context"] | {"aws:cdk:bundling-stacks": []}
    app_module.build(settings, outdir=str(outdir), context=context).synth()
    return {str(path): json.loads(path.read_text(encoding="utf-8")) for path in outdir.rglob("*.template.json")}


def built_acl(
    app_module: ModuleType, extra_rule: dict[str, Any] | None = None, *, unprotected: bool = False
) -> dict[str, Any]:
    """The template of a stack, built here, that holds the app's ACL, one more rule if given, and,
    if asked, neither its logging redaction nor its data protection."""
    del app_module  # started jsii
    import aws_cdk as cdk
    from aws_cdk import assertions
    from aws_cdk import aws_ec2 as ec2
    from aws_cdk import aws_elasticloadbalancingv2 as elbv2

    from rhi.network.waf import WebAcl

    stack = cdk.Stack(cdk.App(), "Built")
    balancer = elbv2.ApplicationLoadBalancer.from_application_load_balancer_attributes(
        stack,
        "Balancer",
        # The stack's own account and region, as tokens: no ARN is written out.
        load_balancer_arn=stack.format_arn(service="elasticloadbalancing", resource="loadbalancer", resource_name="app/b/0"),
        security_group_id="security-group",
    )
    address = ec2.CfnEIP(stack, "Address", domain="vpc").attr_public_ip
    waf = WebAcl(stack, "Waf", load_balancer=balancer, rate_limits=EXAMPLE.rate_limits, nat_address=address)
    if extra_rule is not None:
        waf.web_acl.add_property_override("Rules.5", extra_rule)  # after the five rules of the construct
    if unprotected:
        waf.logging.add_property_deletion_override("RedactedFields")
        waf.web_acl.add_property_deletion_override("DataProtectionConfig")
    return dict(assertions.Template.from_stack(stack).to_json())


def test_four_rate_rules_and_the_reputation_list_on_the_public_load_balancer(templates: dict[str, Any]) -> None:
    acl = acl_of(templates)
    network = network_of(templates)
    assert acl["Properties"]["Scope"] == "REGIONAL"
    assert acl["Properties"]["DefaultAction"] == {"Allow": {}}
    # The reputation list, then the issuer's rule and Grafana's, as before the NAT gateway's address
    # had a rule; then the general rule, which leaves that address out, and the rule that counts it.
    rules = acl["Properties"]["Rules"]
    assert [rule["Priority"] for rule in rules] == [0, 1, 2, 3, 4]
    assert rules[0]["Statement"] == {"ManagedRuleGroupStatement": {"VendorName": "AWS", "Name": REPUTATION}}
    assert rules[0]["OverrideAction"] == {"None": {}}
    assert list(rate_rules(network).items()) == [
        ("/auth/", 100),
        ("/grafana/", 300),
        (NOT_FROM_THE_SET, 2000),
        (FROM_THE_SET, 6000),
    ]
    # The rule of the NAT gateway's address, like the others: its metrics on, no request sampled.
    assert "RateBasedStatement" in rules[4]["Statement"]
    assert rules[4]["VisibilityConfig"]["CloudWatchMetricsEnabled"] is True
    assert rules[4]["VisibilityConfig"]["SampledRequestsEnabled"] is False
    # The issuer's rule and Grafana's read the path as it is sent: lowercased first, the issuer's
    # would count `/AUTH/` too.
    lowercased = json.loads(json.dumps(network))
    scope = acl_of({"": lowercased})["Properties"]["Rules"][1]["Statement"]["RateBasedStatement"]["ScopeDownStatement"]
    assert scope == under("/auth/")
    scope["ByteMatchStatement"]["TextTransformations"] = [{"Priority": 0, "Type": "LOWERCASE"}]
    with pytest.raises(AssertionError):
        rate_rules(lowercased)

    (association,) = resources(templates, "AWS::WAFv2::WebACLAssociation")
    (acl_id,) = [name for name, r in network["Resources"].items() if r is acl]
    assert association["Properties"]["WebACLArn"] == {"Fn::GetAtt": [acl_id, "Arn"]}
    balancer = network["Resources"][association["Properties"]["ResourceArn"]["Ref"]]
    assert balancer["Type"] == "AWS::ElasticLoadBalancingV2::LoadBalancer"
    assert balancer["Properties"]["Scheme"] == "internet-facing"


def test_one_ip_set_holds_the_address_of_the_nat_gateway_s_elastic_ip(templates: dict[str, Any]) -> None:
    network = network_of(templates)
    (ip_set,) = resources(templates, "AWS::WAFv2::IPSet")
    assert ip_set_of(network)[1] is ip_set  # the one of the app, in the ACL's stack
    assert (ip_set["Properties"]["Scope"], ip_set["Properties"]["IPAddressVersion"]) == ("REGIONAL", "IPV4")
    # The Elastic IP is the one whose allocation the NAT gateway names.
    (nat_gateway,) = resources(templates, "AWS::EC2::NatGateway")
    eip, attribute = nat_gateway["Properties"]["AllocationId"]["Fn::GetAtt"]
    assert (network["Resources"][eip]["Type"], attribute) == ("AWS::EC2::EIP", "AllocationId")
    (address,) = ip_set["Properties"]["Addresses"]
    assert address in [{"Fn::Join": ["", [of_the_eip, "/32"]]} for of_the_eip in ({"Ref": eip}, {"Fn::GetAtt": [eip, "PublicIp"]})]


def test_no_template_holds_the_nat_address(templates: dict[str, Any]) -> None:
    network = network_of(templates)
    set_id, _ = ip_set_of(network)
    (eip,) = [name for name, r in network["Resources"].items() if r["Type"] == "AWS::EC2::EIP"]
    holders = [path for template in templates.values() for path in holders_of_an_address(template)]
    assert len(holders) == 1
    assert holders[0].startswith(f"Resources/{set_id}/Properties/Addresses/")

    # Each way a template could hold it is seen: an output, a parameter, another resource's property.
    leaking = json.loads(json.dumps(network))
    leaking.setdefault("Outputs", {})["Address"] = {"Value": {"Fn::GetAtt": [eip, "PublicIp"]}}
    leaking.setdefault("Parameters", {})["Address"] = {"Type": "String", "Default": {"Ref": eip}}
    (acl_id,) = [name for name, r in network["Resources"].items() if r["Type"] == "AWS::WAFv2::WebACL"]
    leaking["Resources"][acl_id]["Properties"]["Description"] = {"Fn::Sub": f"from ${{{eip}.PublicIp}}"}
    leaking["Resources"][acl_id]["Properties"]["Name"] = {"Fn::GetAtt": f"{eip}.PublicIp"}
    assert sorted(set(holders_of_an_address(leaking)) - set(holders)) == [
        "Outputs/Address/Value",
        "Parameters/Address/Default",
        f"Resources/{acl_id}/Properties/Description",
        f"Resources/{acl_id}/Properties/Name",
    ]


def test_no_body_inspection(templates: dict[str, Any], app_module: ModuleType) -> None:
    assert body_inspection(acl_of(templates)) == []
    assert body_inspection(acl_of({"built": built_acl(app_module)})) == []

    common = {
        "Name": "common",
        "Priority": 5,
        "OverrideAction": {"None": {}},
        "Statement": {"ManagedRuleGroupStatement": {"VendorName": "AWS", "Name": "AWSManagedRulesCommonRuleSet"}},
        "VisibilityConfig": {"CloudWatchMetricsEnabled": True, "MetricName": "common", "SampledRequestsEnabled": False},
    }
    xss = common | {
        "Name": "xss",
        "Action": {"Block": {}},
        "Statement": {
            "XssMatchStatement": {"FieldToMatch": {"Body": {"OversizeHandling": "CONTINUE"}}, "TextTransformations": [{"Priority": 0, "Type": "NONE"}]}
        },
    }
    del xss["OverrideAction"]
    assert body_inspection(acl_of({"built": built_acl(app_module, common)})) == [
        "common: managed rule group AWSManagedRulesCommonRuleSet"
    ]
    assert body_inspection(acl_of({"built": built_acl(app_module, xss)})) == ["xss: XssMatchStatement", "xss: a match on the body"]


def test_no_request_is_sampled_and_the_logs_hold_neither_key_header(
    templates: dict[str, Any], app_module: ModuleType
) -> None:
    acl = acl_of(templates)
    assert sampling_on(acl) == []
    assert all(r["VisibilityConfig"]["CloudWatchMetricsEnabled"] for r in acl["Properties"]["Rules"])
    sampled = json.loads(json.dumps(acl))
    sampled["Properties"]["Rules"][0]["VisibilityConfig"]["SampledRequestsEnabled"] = True
    assert sampling_on(sampled) == [acl["Properties"]["Rules"][0]["Name"]]

    # Both key headers are redacted from the logs, and replaced wherever WAF writes a request,
    # whichever rule matches.
    (logging,) = resources(templates, "AWS::WAFv2::LoggingConfiguration")
    assert unredacted(logging) == set()
    assert unprotected(acl) == set()
    built = {"built": built_acl(app_module, unprotected=True)}
    (built_logging,) = resources(built, "AWS::WAFv2::LoggingConfiguration")
    assert unredacted(built_logging) == KEY_HEADERS
    assert unprotected(acl_of(built)) == KEY_HEADERS
    # An exception for a rule's match details leaves the headers there in cleartext.
    excepted = json.loads(json.dumps(acl))
    excepted["Properties"]["DataProtectionConfig"]["DataProtections"][0]["ExcludeRuleMatchDetails"] = True
    assert unprotected(excepted) == KEY_HEADERS


def test_the_acl_logs_to_a_waf_log_group_of_its_stack(templates: dict[str, Any]) -> None:
    acl = acl_of(templates)
    network = network_of(templates)
    (acl_id,) = [name for name, r in network["Resources"].items() if r is acl]
    (logging,) = resources({"network": network}, "AWS::WAFv2::LoggingConfiguration")
    assert logging["Properties"]["ResourceArn"] == {"Fn::GetAtt": [acl_id, "Arn"]}
    # The destination is the ARN of a log group of the stack, as WAF takes it: ending in its name.
    (destination,) = logging["Properties"]["LogDestinationConfigs"]
    *_, name = destination["Fn::Join"][1]
    group = network["Resources"][name["Ref"]]
    assert group["Type"] == "AWS::Logs::LogGroup"
    assert group["Properties"]["LogGroupName"].startswith("aws-waf-logs-")


def test_the_acl_takes_its_limits_from_the_configuration_with_the_listener_off(
    app_module: ModuleType, tmp_path: Path
) -> None:
    limits = config.RateLimits(per_address=5000, issuer=20, grafana=150, nat_address=7000)
    settings = dataclasses.replace(EXAMPLE, https_listener=False, rate_limits=limits)
    templates = synthesize(app_module, settings, tmp_path)
    # The public load balancer has no listener; the internal one, which routes to the pools, keeps its own.
    (public,) = [
        name
        for template in templates.values()
        for name, r in template["Resources"].items()
        if r["Type"] == "AWS::ElasticLoadBalancingV2::LoadBalancer" and r["Properties"]["Scheme"] == "internet-facing"
    ]
    listeners = resources(templates, "AWS::ElasticLoadBalancingV2::Listener")
    assert [listener for listener in listeners if listener["Properties"]["LoadBalancerArn"] == {"Ref": public}] == []
    assert rate_rules(network_of(templates)) == {
        "/auth/": 20,
        "/grafana/": 150,
        NOT_FROM_THE_SET: 5000,
        FROM_THE_SET: 7000,
    }
    assert len(resources(templates, "AWS::WAFv2::WebACLAssociation")) == 1


def test_parked_there_is_no_ip_set_and_no_elastic_ip_and_the_log_group_stays(
    templates: dict[str, Any], app_module: ModuleType, tmp_path: Path
) -> None:
    parked = synthesize(app_module, dataclasses.replace(EXAMPLE, parked=True), tmp_path)
    for kind in ("AWS::WAFv2::IPSet", "AWS::EC2::EIP", "AWS::EC2::NatGateway", "AWS::WAFv2::WebACL"):
        assert resources(parked, kind) == [], kind

    def waf_log_groups(synthesis: dict[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
        return [
            (logical_id, r)
            for template in synthesis.values()
            for logical_id, r in template["Resources"].items()
            if r["Type"] == "AWS::Logs::LogGroup" and str(r["Properties"].get("LogGroupName")).startswith("aws-waf-logs-")
        ]

    # The ACL's log group stays as it is unparked, under its logical ID.
    assert len(waf_log_groups(parked)) == 1
    assert waf_log_groups(parked) == waf_log_groups(templates)
