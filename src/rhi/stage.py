"""The stage the pipeline deploys: everything of the endpoint that a merge to `main` updates.

The pipeline stack deploys this stage as a nested assembly of the cloud assembly (system design,
section 8.2). The stage and its stacks are environment-agnostic: none is given an account or a
region, so both come from the credentials that deploy (section 10).

**Parked** (the configuration's `parked`, sections 5.6 and 11.2), every stack is given the flag
and builds no load balancer, NAT gateway, Fargate service, group or scaler: the stage
keeps its data and the pipeline. CloudFormation refuses to delete an export that a deployed stack
still imports, and the pipeline deploys a stack before the stacks that depend on it. So a stack
that imports, unparked, an export that parking deletes deploys first when parked: the gateway
stack, the observability stack and the access stack then import nothing, and each deploys before
every stack it imported from (`PARKED_ORDER`). The pools stack still imports from the network stack
and the observability stack, and keeps the exports of theirs it imported unparked
(`rhi.pools.stack`); the guardrails stack reads the pools stack through outputs, not exports.
The hosts stack reads every other stack through outputs, not exports, the guardrails stack's alerts
topic included, so it holds no export in use and has no entry in `PARKED_ORDER`: it deploys last
both ways. `tests/synth/test_parked.py` holds the rule
over both syntheses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aws_cdk as cdk

from rhi.access.stack import AccessStack
from rhi.gateway.stack import GatewayStack
from rhi.guardrails.stack import GuardrailsStack
from rhi.hosts.stack import HostsStack
from rhi.network.stack import NetworkStack
from rhi.observability.stack import ObservabilityStack
from rhi.pools.stack import PoolsStack
from rhi.retention import apply as apply_retention

if TYPE_CHECKING:
    from constructs import Construct

    from rhi.config import Config

# The name the bounded bootstrap gives the permissions boundary (`setup/bootstrap/policies.yaml`).
PERMISSIONS_BOUNDARY = "rhi-permissions-boundary"

# Parked, each stack by its ID, with the stacks it deploys before: those it imports from unparked.
PARKED_ORDER = {
    "Gateway": ("Network", "Access", "Observability", "Pools"),
    "Observability": ("Network", "Access"),
    "Access": ("Network",),
}


class EndpointStage(cdk.Stage):
    """The endpoint, as one stage of stacks. Each construct reads what it needs from `config`; a
    stack that needs the VPC takes it from `network.vpc`.

    The pipeline's reporter may read the events of every stack of the stage (`rhi.pipeline.reporter`),
    each named with the identifier CloudFormation adds to a stack's ARN: a stack added here brings
    one such grant, which the reporter's file, `tests/policy/acknowledged/pipeline_reporter.toml`,
    acknowledges by the stack's name."""

    def __init__(self, scope: Construct, construct_id: str, *, config: Config) -> None:
        # Every role of the stage, those the CDK makes for its own functions included, carries the
        # permissions boundary of the bounded bootstrap, by its fixed name, in the deploying account
        # (`setup/bootstrap/README.md`).
        boundary = cdk.PermissionsBoundary.from_name(PERMISSIONS_BOUNDARY)
        super().__init__(scope, construct_id, permissions_boundary=boundary)
        self.config = config
        # Every log group of every stack of the stage keeps 90 days, and every function, those of
        # the CDK's custom resources included, logs to a log group of its stack (section 6.6).
        apply_retention(self)
        self.network = NetworkStack(self, "Network", config=config)
        # The students' tables and the pools' tables. Their stacks are fixed with their tables'
        # logical IDs (`tests/policy/stateful_logical_ids.json`): a table that moves is replaced.
        # The key issuer beside the students' tables, behind the public listener when there is one.
        self.access = AccessStack(self, "Access", config=config, listener=self.network.https_listener)
        # The metrics workspace, which the nodes, the gateway and the scaler write to. Its logical
        # ID is recorded too. Grafana beside it, behind the public listener and the admin's sign-in
        # when there is a listener.
        self.observability = ObservabilityStack(
            self, "Observability", config=config, network=self.network, access=self.access
        )
        # The internal load balancer beside them, in the network's VPC, the groups and the scaler,
        # which writes to the workspace.
        self.pools = PoolsStack(self, "Pools", config=config, network=self.network, observability=self.observability)
        # The gateway's service, which reads of every stack above: it is deployed after them.
        self.gateway = GatewayStack(
            self,
            "Gateway",
            config=config,
            network=self.network,
            access=self.access,
            observability=self.observability,
            pools=self.pools,
        )
        # The alerts topic and what reports to it. Its alarms read the stacks above, so no stack
        # above reads it; the hosts stack, deployed after it, alone reads its topic, through an
        # output (`rhi.guardrails.stack`).
        self.guardrails = GuardrailsStack(
            self,
            "Guardrails",
            config=config,
            groups=self.pools.groups,
            load_balancer=self.network.load_balancer,
        )
        if self.guardrails.alarms_gateway is not None:
            # The gateway's error-rate alarm counts in the gateway's log group, by its fixed name.
            self.guardrails.add_dependency(self.gateway, "The gateway's log group exists before its metric filter.")
        # The agent hosts' part of the stage, in the network's VPC: its seats (`rhi.hosts.stack`).
        # It is deployed last, unparked and parked: what fails in it fails the execution after the
        # endpoint's stacks have changed (agent hosts design, sections 4.2 and 8.2).
        # Its host issuer reads the access stack's tables and the observability stack's workspace;
        # its alarms, unless parked, act on the guardrails stack's topic.
        self.hosts = HostsStack(
            self,
            "Hosts",
            config=config,
            network=self.network,
            access=self.access,
            observability=self.observability,
            alerts_topic=None if config.parked else self.guardrails.alerts.topic,  # ty: ignore[invalid-argument-type] - as in `rhi.guardrails.alerts`
        )
        for stack in self.node.children:
            if isinstance(stack, cdk.Stack) and stack is not self.hosts:
                self.hosts.add_stack_dependency(stack, "The hosts stack is the last the stage deploys.")
        if config.parked:
            for first, later in PARKED_ORDER.items():
                for stack in later:
                    self.stack(stack).add_stack_dependency(
                        self.stack(first), f"Parked, {first} drops its imports of {stack} before {stack} drops the exports."
                    )

    def stack(self, construct_id: str) -> cdk.Stack:
        """The stack of the stage by its construct ID."""
        stack = self.node.find_child(construct_id)
        assert isinstance(stack, cdk.Stack)
        return stack
