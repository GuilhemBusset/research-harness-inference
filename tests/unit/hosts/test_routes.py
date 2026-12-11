"""The hosts API's route table (`rhi_hosts.routes`): six entries, compared as the client sent them."""

from __future__ import annotations

import pytest

from rhi_hosts.routes import LAUNCH, LIST, READ, RM, SELF, SET, TABLE, match


@pytest.mark.parametrize(
    ("method", "path", "route", "name"),
    [
        ("POST", "/hosts", LAUNCH, None),
        ("GET", "/hosts", LIST, None),
        ("GET", "/hosts/self", SELF, None),
        ("GET", "/hosts/web-1", READ, "web-1"),
        ("POST", "/hosts/web-1/set", SET, "web-1"),
        ("POST", "/hosts/h2/rm", RM, "h2"),
    ],
)
def test_each_entry_is_found_with_its_name(method: str, path: str, route: object, name: str | None) -> None:
    assert match(method, path) == (route, name)


def test_the_table_has_six_entries_and_only_self_opens_to_a_host_key() -> None:
    assert len(TABLE) == 6
    assert [route for route in TABLE if route.host_key_opens] == [SELF]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/hosts/"),
        ("GET", "/hosts/web/"),
        ("GET", "/hosts/Web"),
        ("GET", "/Hosts"),
        ("GET", "/hosts/w%65b"),
        ("GET", "/hosts/-web"),
        ("GET", "/hosts/a_b"),
        ("PUT", "/hosts"),
        ("DELETE", "/hosts/web"),
        ("GET", "/hosts/web/set"),
        ("get", "/hosts"),
        ("POST", "/hosts/self/rm"),
        ("GET", "/hosts/self/"),
        ("POST", "/hosts/web/connect"),
        ("GET", "/hosts?all=1"),
        ("GET", None),
    ],
)
def test_anything_else_finds_nothing(method: str, path: str | None) -> None:
    assert match(method, path) is None
