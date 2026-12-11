"""The hosts table (agent hosts design, sections 0, 2 and 5.1): a row per running host, a record and
a seat per student who has launched one, one record for the class.

It is built from `HOSTS` in `rhi_common.tables`, which the hosts API and the admin CLI read too,
with the billing and the protections of every table of the stage. No deployment writes an item of
it: an absent class record reads as `closed` and an absent seat as free (`rhi_common.host_records`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from constructs import Construct

from rhi.access.tables import protected_table
from rhi_common.tables import HOSTS

if TYPE_CHECKING:
    from aws_cdk import aws_dynamodb as dynamodb


class HostsTable(Construct):
    """The hosts table, which the stack's later constructs take from `hosts`, or by the schema's
    name from `by_name`.

    The construct IDs are part of the table's logical ID, which `tests/policy/` records: renaming
    one replaces the table, and every running host's row with it."""

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)
        self.hosts = protected_table(self, "Hosts", HOSTS)
        self.by_name: dict[str, dynamodb.Table] = {HOSTS.name: self.hosts}
