import asyncio
import socket
from unittest.mock import AsyncMock

import pytest

from aster_search.security import (
    URLRejected,
    parse_http_url,
    public_address,
    url_origin,
    validate_target,
)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/file",
        "http://name:secret@example.com/",
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fec0::1]/",
        "https://localhost/",
        "https://service.local/",
        "http://10.0.0.1/",
        "http://100.64.0.1/",
        "http://[64:ff9b::7f00:1]/",
        "http://example.com:8080/",
        "https://example.com\\@127.0.0.1/",
        "https://example.com/\r\nHost:localhost",
        "http://[fe80::1%25eth0]/",
    ],
)
async def test_forbidden_destinations_do_not_connect(url):
    with pytest.raises(URLRejected):
        await validate_target(url)


async def test_mixed_public_private_dns_is_denied(monkeypatch):
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
    ]
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=answers))
    with pytest.raises(URLRejected, match="non-public"):
        await validate_target("https://example.com/")


async def test_dns_resolved_once_and_connection_pinned(monkeypatch):
    resolver = AsyncMock(
        return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        ]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
    target = await validate_target("https://example.com/a?q=1#fragment")
    assert str(target.connect_url) == "https://93.184.216.34/a?q=1"
    assert target.host_header == "example.com"
    assert target.url.host == "example.com"
    resolver.assert_awaited_once()


async def test_private_search_exception_is_exact_origin():
    approved = frozenset({"http://127.0.0.1:8888"})
    target = await validate_target("http://127.0.0.1:8888/search", trusted_origins=approved)
    assert target.trusted_origin is True
    with pytest.raises(URLRejected):
        await validate_target("http://127.0.0.1:8889/search", trusted_origins=approved)
    with pytest.raises(URLRejected):
        await validate_target("http://127.0.0.1:8888/search")


def test_origin_normalization_and_fragment_removal():
    assert url_origin("https://EXAMPLE.com.:443/path") == "https://example.com:443"
    assert str(parse_http_url("https://example.com/#private")) == "https://example.com/"


@pytest.mark.parametrize("address", ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"])
def test_real_public_addresses(address):
    assert public_address(address)


@pytest.mark.parametrize(
    "address", ["0.0.0.0", "255.255.255.255", "224.0.0.1", "::", "ff02::1", "not-an-ip"]
)
def test_special_addresses(address):
    assert not public_address(address)


def test_deprecated_ipv6_site_local_is_never_public():
    assert not public_address("fec0::1")
    assert not public_address("feff:ffff::1")
