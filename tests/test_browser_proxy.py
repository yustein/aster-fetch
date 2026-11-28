"""Offline CONNECT proxy tests: in-memory streams, no browser or network calls."""

import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aster_search import browser, browser_proxy
from aster_search.browser_proxy import MAX_HEADER_BYTES, PinnedConnectProxy, ProxyRejected
from aster_search.browser_worker import chromium_launch_args
from aster_search.security import ValidatedTarget, parse_http_url


class MemoryWriter:
    def __init__(self, peer=("93.184.216.34", 443)):
        self.data = bytearray()
        self.closed = False
        self.eof = False
        self.peer = peer
        self.transport = SimpleNamespace(
            set_write_buffer_limits=lambda **kwargs: None, abort=self.close
        )

    def write(self, data):
        if self.closed:
            raise ConnectionError("synthetic closed transport")
        self.data.extend(data)

    async def drain(self):
        await asyncio.sleep(0)

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass

    def get_extra_info(self, name):
        return self.peer if name == "peername" else None

    def can_write_eof(self):
        return True

    def write_eof(self):
        self.eof = True


class MemoryServer:
    def __init__(self):
        self.sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 49152))]
        self.closed = False

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


@pytest.fixture
def listener(monkeypatch):
    server = MemoryServer()
    start = AsyncMock(return_value=server)
    monkeypatch.setattr(browser_proxy.asyncio, "start_server", start)
    return server, start


async def test_isolated_proxy_listener_address(listener, monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_PROXY_LOOPBACK", "127.0.0.2")
    assert browser._worker_environment()["ASTER_SEARCH_PROXY_LOOPBACK"] == "127.0.0.2"
    async with PinnedConnectProxy() as proxy:
        assert listener[1].call_args.args[1:3] == ("127.0.0.2", 0)
        assert proxy.url == "http://127.0.0.2:49152"
        resolver_flags = [arg for arg in chromium_launch_args(proxy.url) if "resolver-rules" in arg]
        assert resolver_flags == ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.2"]


@pytest.mark.parametrize("address", ["0.0.0.0", "192.0.2.8", "::1", "localhost", ""])
async def test_invalid_proxy_listener_never_binds(listener, monkeypatch, address):
    monkeypatch.setenv("ASTER_SEARCH_PROXY_LOOPBACK", address)
    with pytest.raises(ValueError, match="IPv4 loopback"):
        await PinnedConnectProxy().start()
    listener[1].assert_not_called()


@pytest.mark.parametrize("host", ["192.0.2.8", "0.0.0.0", "example.org", "[::1]"])
def test_chromium_resolver_rejects_non_loopback_ipv4_listener(host):
    with pytest.raises(ValueError):
        chromium_launch_args(f"http://{host}:49152")


def stream(data=b"", *, eof=True):
    reader = asyncio.StreamReader(limit=MAX_HEADER_BYTES)
    if data:
        reader.feed_data(data)
    if eof:
        reader.feed_eof()
    return reader


def connect_header(authority="example.com:443", *, extra=""):
    return f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n{extra}\r\n".encode()


def public_target(url="https://example.com/", addresses=("93.184.216.34",)):
    return ValidatedTarget(parse_http_url(url), addresses)


async def settle(proxy):
    tasks = tuple(proxy._tasks)
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    "proxy_request",
    [
        b"GET https://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n",
        b"POST http://127.0.0.1/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
        connect_header("example.com:80"),
        connect_header("example.com:0443"),
        connect_header("user:secret@example.com:443"),
        connect_header("example.com/path:443"),
        connect_header("example.com?query:443"),
        connect_header("example.com%2e:443"),
        connect_header("example.com.:443", extra="Host: other.example:443\r\n"),
        connect_header("example.com:443", extra="Proxy-Authorization: Basic private-token\r\n"),
        connect_header("example.com:443", extra="Authorization: Bearer private-token\r\n"),
        connect_header("example.com:443", extra="Cookie: private-token\r\n"),
        connect_header("example.com:443", extra="Content-Length: 1\r\n"),
        connect_header("example.com:443", extra="Transfer-Encoding: chunked\r\n"),
        b"CONNECT example.com:443 HTTP/1.1\r\nHost: other.example:443\r\n\r\n",
        b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
        b"CONNECT example.com:443 HTTP/1.1\r\n folded: value\r\n\r\n",
        connect_header("a" * 261 + ":443"),
        connect_header("bad..example:443"),
        b"CONNECT example.com:443 HTTP/2\r\nHost: example.com:443\r\n\r\n",
    ],
)
async def test_invalid_requests_never_resolve_or_connect(listener, proxy_request):
    resolver, connector = AsyncMock(), AsyncMock()
    writer = MemoryWriter()
    async with PinnedConnectProxy(_resolver=resolver, _connector=connector) as proxy:
        proxy._accept(stream(proxy_request), writer)
        await settle(proxy)
    resolver.assert_not_called()
    connector.assert_not_called()
    assert b"200 Connection Established" not in writer.data
    assert b"private-token" not in writer.data
    assert "private-token" not in str(proxy.evidence())
    assert writer.closed


async def test_oversized_headers_are_bounded_before_resolution(listener):
    resolver = AsyncMock()
    writer = MemoryWriter()
    async with PinnedConnectProxy(_resolver=resolver) as proxy:
        proxy._accept(stream(b"X" * (MAX_HEADER_BYTES + 100)), writer)
        await settle(proxy)
    assert b"431" in writer.data
    resolver.assert_not_called()


@pytest.mark.parametrize(
    "authority", ["127.0.0.1:443", "169.254.169.254:443", "[::1]:443", "[fec0::1]:443"]
)
async def test_private_literal_connect_is_rejected(listener, authority):
    connector = AsyncMock()
    writer = MemoryWriter()
    async with PinnedConnectProxy(_connector=connector) as proxy:
        proxy._accept(stream(connect_header(authority)), writer)
        await settle(proxy)
    connector.assert_not_called()
    assert proxy.failures["private_address"] == 1
    assert b"403" in writer.data


async def test_mixed_public_private_dns_answers_fail_closed(listener, monkeypatch):
    resolver = AsyncMock(
        return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 443)),
        ]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
    connector = AsyncMock()
    writer = MemoryWriter()
    async with PinnedConnectProxy(_connector=connector) as proxy:
        proxy._accept(stream(connect_header()), writer)
        await settle(proxy)
    connector.assert_not_called()
    resolver.assert_awaited_once()
    assert proxy.failures["private_address"] == 1


async def test_numeric_pinning_and_tls_bytes_are_unchanged(listener):
    # Opaque synthetic TLS records: the proxy neither terminates TLS nor rewrites
    # payloads. The browser performs the real certificate validation.
    request_tls, response_tls = b"\x16\x03\x01\x00\x04test", b"\x16\x03\x03\x00\x05reply"
    origin = MemoryWriter()
    resolver = AsyncMock(return_value=public_target())
    connector = AsyncMock(return_value=(stream(response_tls), origin))
    client = MemoryWriter()
    async with PinnedConnectProxy(_resolver=resolver, _connector=connector, timeout_seconds=1200) as proxy:
        assert proxy.url == "http://127.0.0.1:49152"
        proxy._accept(stream(connect_header(extra="User-Agent: Example\r\n") + request_tls), client)
        await settle(proxy)
    resolver.assert_awaited_once_with("https://example.com/")
    connector.assert_awaited_once_with("93.184.216.34", 443)
    assert origin.data == request_tls
    assert client.data == b"HTTP/1.1 200 Connection Established\r\n\r\n" + response_tls
    assert proxy.bytes_to_origin == len(request_tls)
    assert proxy.bytes_from_origin == len(response_tls)
    assert origin.closed and client.closed
    assert proxy.evidence()["http_methods_inspected"] is False
    assert listener[1].call_args.args[1:3] == ("127.0.0.1", 0)


async def test_real_connector_requires_numeric_address_and_checks_peer(monkeypatch):
    writer = MemoryWriter()
    connect = AsyncMock(return_value=(stream(), writer))
    monkeypatch.setattr(browser_proxy.asyncio, "open_connection", connect)
    await browser_proxy._open_numeric_connection("93.184.216.34", 443)
    assert connect.call_args.args == ("93.184.216.34", 443)
    assert connect.call_args.kwargs["flags"] == socket.AI_NUMERICHOST
    assert connect.call_args.kwargs["family"] == socket.AF_INET
    writer.peer = ("127.0.0.1", 443)
    with pytest.raises(ProxyRejected, match="pinned_peer_mismatch"):
        await browser_proxy._open_numeric_connection("93.184.216.34", 443)
    assert writer.closed
    with pytest.raises(ValueError):
        await browser_proxy._open_numeric_connection("example.com", 443)


async def test_optional_host_allowlist_precedes_dns(listener):
    resolver = AsyncMock()
    writer = MemoryWriter()
    async with PinnedConnectProxy(
        allowed_hosts=frozenset({"allowed.example"}), _resolver=resolver
    ) as proxy:
        proxy._accept(stream(connect_header()), writer)
        await settle(proxy)
    resolver.assert_not_called()
    assert proxy.failures["proxy_host_not_allowed"] == 1


@pytest.mark.parametrize("direction", ["upload", "download", "both"])
async def test_byte_budget_is_shared_across_directions(listener, direction):
    upload = b"u" * 80 if direction in {"upload", "both"} else b""
    download = b"d" * 80 if direction in {"download", "both"} else b""
    origin, client = MemoryWriter(), MemoryWriter()
    async with PinnedConnectProxy(
        max_bytes=100 if direction == "both" else 50,
        _resolver=AsyncMock(return_value=public_target()),
        _connector=AsyncMock(return_value=(stream(download), origin)),
    ) as proxy:
        proxy._accept(stream(connect_header() + upload), client)
        await settle(proxy)
    assert proxy.evidence()["bytes_total"] == proxy.max_bytes
    assert len(origin.data) + len(client.data.split(b"\r\n\r\n", 1)[1]) <= proxy.max_bytes
    assert "byte_budget" in proxy.limits_hit
    assert origin.closed and client.closed
    assert proxy.evidence()["active_connections"] == 0


async def test_client_half_close_preserves_late_origin_response(listener):
    origin_reader = stream(eof=False)
    origin, client = MemoryWriter(), MemoryWriter()
    async with PinnedConnectProxy(
        _resolver=AsyncMock(return_value=public_target()),
        _connector=AsyncMock(return_value=(origin_reader, origin)),
    ) as proxy:
        proxy._accept(stream(connect_header() + b"client-data"), client)
        for _ in range(50):
            if origin.eof:
                break
            await asyncio.sleep(0)
        assert origin.eof
        assert proxy._tasks
        origin_reader.feed_data(b"late-final-response")
        origin_reader.feed_eof()
        await settle(proxy)
    assert client.data.endswith(b"late-final-response")
    assert origin.closed and client.closed


async def test_admission_limits_create_no_waiting_handler_queue(listener):
    resolver = AsyncMock()
    writers = [MemoryWriter() for _ in range(4)]
    async with PinnedConnectProxy(
        max_connections=2, max_concurrent_connections=1, _resolver=resolver
    ) as proxy:
        for writer in writers:
            proxy._accept(stream(eof=False), writer)
        assert len(proxy._tasks) == 1
        assert all(writer.closed for writer in writers[1:])
        assert "concurrent_connection_budget" in proxy.limits_hit
        assert "connection_budget" in proxy.limits_hit
    resolver.assert_not_called()
    assert all(writer.closed for writer in writers)
    assert not proxy._tasks


async def test_wall_deadline_closes_stalled_streams(listener):
    writer = MemoryWriter()
    async with PinnedConnectProxy(timeout_seconds=0.05) as proxy:
        proxy._accept(stream(eof=False), writer)
        await settle(proxy)
    assert "wall_time_budget" in proxy.limits_hit
    assert writer.closed
    assert not proxy._tasks


async def test_idle_timeout_and_setup_errors_are_bounded_and_secret_free(listener):
    origin, client = MemoryWriter(), MemoryWriter()
    async with PinnedConnectProxy(
        idle_timeout_seconds=0.05,
        _resolver=AsyncMock(return_value=public_target()),
        _connector=AsyncMock(return_value=(stream(eof=False), origin)),
    ) as proxy:
        proxy._accept(stream(connect_header(), eof=False), client)
        await settle(proxy)
    assert proxy.failures["proxy_idle_timeout"] >= 1
    assert origin.closed and client.closed
    second = MemoryWriter()
    async with PinnedConnectProxy(
        _resolver=AsyncMock(side_effect=OSError("private-token secret path"))
    ) as proxy:
        proxy._accept(stream(connect_header()), second)
        await settle(proxy)
    assert "private-token" not in str(proxy.evidence())
    assert b"private-token" not in second.data
    assert second.closed


async def test_cancelling_owner_closes_proxy_and_both_tunnel_sockets(listener):
    origin, client = MemoryWriter(), MemoryWriter()
    proxy = PinnedConnectProxy(
        _resolver=AsyncMock(return_value=public_target()),
        _connector=AsyncMock(return_value=(stream(eof=False), origin)),
    )
    ready = asyncio.Event()

    async def owner():
        async with proxy:
            proxy._accept(stream(connect_header(), eof=False), client)
            for _ in range(50):
                if proxy.connections_established:
                    break
                await asyncio.sleep(0)
            ready.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(owner())
    await ready.wait()
    assert proxy.connections_established == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert origin.closed and client.closed
    assert listener[0].closed
    assert not proxy._tasks
    assert proxy.evidence()["closed"] is True


async def test_buffered_writer_is_aborted_if_graceful_close_stalls(listener):
    client, origin = MemoryWriter(), MemoryWriter()
    aborted = asyncio.Event()

    async def never_closes():
        await asyncio.Event().wait()

    origin.wait_closed = never_closes
    origin.transport.abort = aborted.set
    async with PinnedConnectProxy(
        _resolver=AsyncMock(return_value=public_target()),
        _connector=AsyncMock(return_value=(stream(b"reply"), origin)),
    ) as proxy:
        proxy._accept(stream(connect_header()), client)
        await settle(proxy)
        assert aborted.is_set()
        assert not proxy._writers
    assert not proxy._tasks


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_connections": 401},
        {"max_connections": True},
        {"max_concurrent_connections": 33},
        {"max_bytes": 80_000_001},
        {"timeout_seconds": 1201},
        {"timeout_seconds": float("nan")},
        {"idle_timeout_seconds": 0},
    ],
)
def test_operator_budgets_remain_bounded(kwargs):
    with pytest.raises(ValueError):
        PinnedConnectProxy(**kwargs)
