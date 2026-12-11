"""The seats: the security groups a student's hosts share (agent hosts design, sections 4.3 and
6.5).

A seat admits only itself: one inbound rule, every protocol, whose source is the group, so that the
hosts of one student reach each other and no other student's. Egress is open to every IPv4 address.
The seats are made here and not at launch, so that every inbound rule there will ever be is in the
synthesized template, where `tests/policy/test_no_public_ingress.py` reads it. The CDK writes a
rule whose source is its own group as a resource of its own, the form that test reads.

A seat carries the tag `rhi-seat`, by which the policy test knows it. The tag's value is the seat's
number, from 1, as the value of `rhi-pool` names its pool: a group's tag cannot hold the group's own
ID, which exists only once the group does.

A seat's construct ID is its number's (`Seat1`, `Seat2`), so a larger `count` adds seats and
replaces none: a group cannot be replaced while a network interface is in it.
"""

from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from constructs import Construct

# The tag that marks a seat. Its value is the seat's number.
SEAT_TAG = "rhi-seat"


class Seats(Construct):
    """`count` seats in `vpc`, numbered from 1, as `groups` in the order of their numbers, and each
    seat's group by its number, the number a seat item of the hosts table holds, as `by_number`."""

    def __init__(self, scope: Construct, construct_id: str, *, vpc: ec2.IVpc, count: int) -> None:
        super().__init__(scope, construct_id)
        self.groups: list[ec2.SecurityGroup] = []
        self.by_number: dict[int, ec2.SecurityGroup] = {}
        for number in range(1, count + 1):
            # A group's description admits no apostrophe (CloudFormation's pattern for it).
            seat = ec2.SecurityGroup(
                self,
                f"Seat{number}",
                vpc=vpc,
                description=f"Seat {number}: the hosts of one student, from each other only",
                allow_all_outbound=True,
            )
            seat.add_ingress_rule(seat, ec2.Port.all_traffic(), "The hosts of the seat, from each other")
            cdk.Tags.of(seat).add(SEAT_TAG, str(number))
            self.groups.append(seat)
            self.by_number[number] = seat
