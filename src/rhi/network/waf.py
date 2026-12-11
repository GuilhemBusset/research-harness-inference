"""The web ACL of the public load balancer (system design, section 6.5; agent hosts, section 6.5).

Five rules, in this order: the AWS IP reputation list; a rate limit on the issuer, whose routes all
live under `/auth/` (section 6.4); one on Grafana, under `/grafana/`; a generous one on every
request, since a campus shares one address; and one on the NAT gateway's address. Each rate limit
counts the requests of one source address over 5 minutes, and its value is the configuration's
`rate_limits` (section 17).

Every agent host leaves through the NAT gateway's address and reaches the endpoint by its public
name, so a class's hosts share that address, and the general limit is sized for a campus, not for
them. The general rule leaves that address out, and the fifth rule gives it a limit of its own,
which every host shares: one host that floods the endpoint exhausts it for its classmates' hosts,
not for their laptops. The issuer's and Grafana's rules count it as any other. Both rules read the
address from one IP set of this stack, so the exclusion and the limit cannot name two addresses.
The set holds the address as a reference to the NAT gateway's Elastic IP, followed by `/32`, which
CloudFormation resolves at deployment: the deployed set is the only place the system copies it.

Two things are left out on purpose. No rule group inspects a request's body: the managed
cross-site-scripting rule blocks real coding prompts (evidence E18). And no rule samples requests:
a sample shows the request's headers, `Authorization` and `x-api-key` with the student's key in
cleartext among them, and a logging redaction does not reach samples (evidence E26). The metrics
stay on.

The ACL logs every request to a log group of its stack, whose name starts with `aws-waf-logs-`, as
WAF requires; its retention is the stage's (`rhi.retention`). A log record holds the request's
headers, so neither key header may reach it in cleartext (section 6.2, step 2). The logging
configuration redacts both, but WAF applies that redaction only to the rules that match on the
header, and no rule here does. So the ACL's data protection also substitutes both headers'
values, wherever WAF writes them, whichever rule matches, with no exception for a rule's match
details or a rate rule's keys.

The load balancer exists whether or not its HTTPS listener is on, so the ACL always does too, but
for a parked stage (sections 5.6 and 11.2): with no load balancer there is no ACL, and its log
group stays, at the ACL's path, through `log_group`. A log group of a fixed name that left the
template would stay in the account by its retention, and the ACL's return would fail on its name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk
from aws_cdk import aws_logs as logs
from aws_cdk import aws_wafv2 as wafv2
from constructs import Construct

if TYPE_CHECKING:
    from aws_cdk import aws_elasticloadbalancingv2 as elbv2

    from rhi.config import RateLimits

# A rate-based rule's window: the limits are per 5 minutes.
WINDOW_SECONDS = 300
REPUTATION_LIST = "AWSManagedRulesAmazonIpReputationList"
ISSUER_PREFIX = "/auth/"
GRAFANA_PREFIX = "/grafana/"
# The headers a student's key arrives in (section 6.2, step 2), as WAF matches a header's name.
KEY_HEADERS = ("authorization", "x-api-key")
# WAF logs only to a log group whose name starts with `aws-waf-logs-`.
LOG_GROUP_NAME = "aws-waf-logs-rhi"


def _visibility(metric_name: str) -> wafv2.CfnWebACL.VisibilityConfigProperty:
    # Metrics on, samples off: a sample would show the key headers.
    return wafv2.CfnWebACL.VisibilityConfigProperty(
        cloud_watch_metrics_enabled=True, metric_name=metric_name, sampled_requests_enabled=False
    )


def _under(path_prefix: str) -> wafv2.CfnWebACL.StatementProperty:
    # The requests whose path starts with the prefix.
    return wafv2.CfnWebACL.StatementProperty(
        byte_match_statement=wafv2.CfnWebACL.ByteMatchStatementProperty(
            field_to_match=wafv2.CfnWebACL.FieldToMatchProperty(uri_path={}),
            positional_constraint="STARTS_WITH",
            search_string=path_prefix,
            text_transformations=[wafv2.CfnWebACL.TextTransformationProperty(priority=0, type="NONE")],
        )
    )


def _from(ip_set: wafv2.CfnIPSet) -> wafv2.CfnWebACL.StatementProperty:
    # The requests whose source address is in the set.
    return wafv2.CfnWebACL.StatementProperty(
        ip_set_reference_statement=wafv2.CfnWebACL.IPSetReferenceStatementProperty(arn=ip_set.attr_arn)
    )


def _rate_rule(
    name: str, priority: int, limit: int, scope_down: wafv2.CfnWebACL.StatementProperty
) -> wafv2.CfnWebACL.RuleProperty:
    """A rule that blocks a source address above `limit` of the requests `scope_down` selects in
    the window."""
    return wafv2.CfnWebACL.RuleProperty(
        name=name,
        priority=priority,
        action=wafv2.CfnWebACL.RuleActionProperty(block={}),
        statement=wafv2.CfnWebACL.StatementProperty(
            rate_based_statement=wafv2.CfnWebACL.RateBasedStatementProperty(
                aggregate_key_type="IP",
                limit=limit,
                evaluation_window_sec=WINDOW_SECONDS,
                scope_down_statement=scope_down,
            )
        ),
        visibility_config=_visibility(f"rhi-{name}"),
    )


def _data_protection() -> wafv2.CfnWebACL.DataProtectionConfigProperty:
    # The key headers' values are replaced by `REDACTED` everywhere WAF writes a request, a rule's
    # match details and a rate rule's keys included.
    return wafv2.CfnWebACL.DataProtectionConfigProperty(
        data_protections=[
            wafv2.CfnWebACL.DataProtectProperty(
                action="SUBSTITUTION",
                field=wafv2.CfnWebACL.FieldToProtectProperty(field_type="SINGLE_HEADER", field_keys=list(KEY_HEADERS)),
                exclude_rule_match_details=False,
                exclude_rate_based_details=False,
            )
        ]
    )


def log_group(scope: Construct) -> logs.LogGroup:
    """The ACL's log group, as the child `Logs` of `scope`: the ACL's, or, parked, a construct of
    the ACL's ID that holds the log group alone, so that it keeps its logical ID."""
    return logs.LogGroup(
        scope,
        "Logs",
        log_group_name=LOG_GROUP_NAME,
        retention=logs.RetentionDays.THREE_MONTHS,  # section 6.6 (`rhi.retention`)
        removal_policy=cdk.RemovalPolicy.DESTROY,
    )


class WebAcl(Construct):
    """The web ACL, as `web_acl`, attached to `load_balancer`, and its logging configuration, as
    `logging`, to `log_group`. `nat_address` is the address of the NAT gateway's Elastic IP, as a
    reference CloudFormation resolves: the IP set, `nat_addresses`, holds it and nothing else."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        load_balancer: elbv2.IApplicationLoadBalancer,
        rate_limits: RateLimits,
        nat_address: str,
    ) -> None:
        super().__init__(scope, construct_id)
        self.nat_addresses = wafv2.CfnIPSet(
            self,
            "NatAddresses",
            scope="REGIONAL",
            ip_address_version="IPV4",
            addresses=[cdk.Fn.join("", [nat_address, "/32"])],
        )
        reputation = wafv2.CfnWebACL.RuleProperty(
            name="ip-reputation",
            priority=0,
            override_action=wafv2.CfnWebACL.OverrideActionProperty(none={}),
            statement=wafv2.CfnWebACL.StatementProperty(
                managed_rule_group_statement=wafv2.CfnWebACL.ManagedRuleGroupStatementProperty(
                    vendor_name="AWS", name=REPUTATION_LIST
                )
            ),
            visibility_config=_visibility("rhi-ip-reputation"),
        )
        self.web_acl = wafv2.CfnWebACL(
            self,
            "WebAcl",
            scope="REGIONAL",
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            visibility_config=_visibility("rhi-web-acl"),
            data_protection_config=_data_protection(),
            rules=[
                reputation,
                _rate_rule("issuer-rate", 1, rate_limits.issuer, _under(ISSUER_PREFIX)),
                _rate_rule("grafana-rate", 2, rate_limits.grafana, _under(GRAFANA_PREFIX)),
                # Every request but those from the NAT gateway's address, which the next rule counts.
                _rate_rule(
                    "per-address-rate",
                    3,
                    rate_limits.per_address,
                    wafv2.CfnWebACL.StatementProperty(
                        not_statement=wafv2.CfnWebACL.NotStatementProperty(statement=_from(self.nat_addresses))
                    ),
                ),
                _rate_rule("nat-address-rate", 4, rate_limits.nat_address, _from(self.nat_addresses)),
            ],
        )
        wafv2.CfnWebACLAssociation(
            self, "Association", resource_arn=load_balancer.load_balancer_arn, web_acl_arn=self.web_acl.attr_arn
        )
        self.log_group = log_group(self)
        stack = cdk.Stack.of(self)
        self.logging = wafv2.CfnLoggingConfiguration(
            self,
            "Logging",
            resource_arn=self.web_acl.attr_arn,
            # WAF takes the log group's ARN without the `:*` that CloudFormation's attribute ends in.
            log_destination_configs=[
                stack.format_arn(
                    service="logs",
                    resource="log-group",
                    resource_name=self.log_group.log_group_name,
                    arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                )
            ],
            redacted_fields=[
                # The schema types the header loosely, so it is written as CloudFormation reads it.
                wafv2.CfnLoggingConfiguration.FieldToMatchProperty(single_header={"Name": header})
                for header in KEY_HEADERS
            ],
        )
