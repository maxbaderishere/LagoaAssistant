"""The address the sign-in limits count by."""

import pytest
from fastapi import Request

from app.modules.limits.dependencies import get_client_address


def address_of(host: str | None) -> str:
    client = None if host is None else (host, 50000)
    return get_client_address(Request({"type": "http", "client": client}))


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        pytest.param("203.0.113.7", "203.0.113.7", id="ipv4"),
        pytest.param("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64", id="ipv6"),
        pytest.param("::1", "::/64", id="ipv6-loopback"),
        pytest.param("fe80::1%eth0", "fe80::/64", id="ipv6-with-a-zone"),
        pytest.param("::ffff:203.0.113.7", "203.0.113.7", id="ipv4-mapped"),
        pytest.param("testclient", "testclient", id="not-an-ip"),
        pytest.param("x" * 500, "x" * 64, id="long-garbage"),
        pytest.param(None, "unknown", id="no-client"),
    ],
)
def test_address_by_kind(host: str | None, expected: str) -> None:
    assert address_of(host) == expected


def test_one_ipv6_network_is_one_address() -> None:
    assert address_of("2001:db8:1:2::1") == address_of("2001:DB8:1:2:ffff:ffff:ffff:ffff")


def test_ipv6_networks_are_told_apart() -> None:
    assert address_of("2001:db8:1:2::1") != address_of("2001:db8:1:3::1")


def test_ipv4_mapped_addresses_are_told_apart() -> None:
    assert address_of("::ffff:203.0.113.7") != address_of("::ffff:203.0.113.8")
