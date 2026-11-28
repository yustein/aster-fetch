"""Short-lived, DNS-pinned HTTPS CONNECT proxy for one renderer worker.

TLS stays end-to-end between Chromium and the public origin. This proxy does not
decrypt traffic, inspect SNI, verify origin certificates, enforce HTTP methods or
inspect cookies/redirects. Chromium must retain certificate verification, use a
fresh context, disable direct/loopback proxy bypass and QUIC, and apply its own
request policy. The proxy's boundary is the destination socket, not HTTP content.

Only CONNECT to port 443 is supported. Plain HTTP and proxy authentication are
refused. The byte budget measures opaque tunnel bytes in both directions; TLS
decompression, browser memory and kernel socket buffers need separate controls.
This is a worker-private component, not an authenticated multiuser proxy service.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import math
import os
import re
import socket
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .browser_limits import AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS
from .security import URLRejected, ValidatedTarget, parse_http_url, public_address, validate_target

MAX_HEADER_BYTES = 16_384
MAX_AUTHORITY_CHARS = 260
STREAM_CHUNK_BYTES = 16_384
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie"}


class ProxyRejected(ValueError):
    """Fixed, non-sensitive diagnostic; no untrusted input in messages."""

    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _authority_host(authority: str) -> str:
    if (
        not authority
        or len(authority) > MAX_AUTHORITY_CHARS
        or not authority.isascii()
        or any(char in authority for char in "/?#@%\\")
        or any(ord(char) <= 32 or ord(char) == 127 for char in authority)
    ):
        raise ProxyRejected("invalid_connect_authority")
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0 or authority[end + 1 :] != ":443":
            raise ProxyRejected("https_port_required")
        host = authority[1:end]
        try:
            if ipaddress.ip_address(host).version != 6:
                raise ValueError
        except ValueError as exc:
            raise ProxyRejected("invalid_connect_authority") from exc
    else:
        if authority.count(":") != 1:
            raise ProxyRejected("invalid_connect_authority")
        host, port = authority.rsplit(":", 1)
        if port != "443":
            raise ProxyRejected("https_port_required")
        name = host.rstrip(".")
        if (
            not name
            or len(name) > 253
            or host.endswith("..")
            or not all(_DNS_LABEL.fullmatch(label) for label in name.split("."))
        ):
            raise ProxyRejected("invalid_connect_authority")
    try:
        return parse_http_url(f"https://{authority}").host.lower()
    except URLRejected as exc:
        raise ProxyRejected("invalid_connect_authority") from exc


def _parse_connect(header: bytes) -> str:
    if len(header) > MAX_HEADER_BYTES:
        raise ProxyRejected("proxy_header_limit", 431)
    try:
        lines = header.decode("ascii").split("\r\n")
    except UnicodeDecodeError as exc:
        raise ProxyRejected("invalid_proxy_request") from exc
    if len(lines) < 3 or lines[-2:] != ["", ""]:
        raise ProxyRejected("invalid_proxy_request")
    request = lines[0].split(" ")
    if len(request) != 3 or request[2] not in {"HTTP/1.0", "HTTP/1.1"}:
        raise ProxyRejected("invalid_proxy_request")
    if request[0] != "CONNECT":
        raise ProxyRejected("https_connect_only", 405)
    host = _authority_host(request[1])
    host_header = None
    for line in lines[1:-2]:
        if not line or line[0].isspace() or ":" not in line:
            raise ProxyRejected("invalid_proxy_request")
        key, value = line.split(":", 1)
        if not _HEADER_NAME.fullmatch(key) or any(
            (ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value
        ):
            raise ProxyRejected("invalid_proxy_request")
        key = key.lower()
        if key in _CREDENTIAL_HEADERS:
            raise ProxyRejected("proxy_credentials_denied", 403)
        if key in {"content-length", "transfer-encoding"}:
            raise ProxyRejected("connect_body_denied")
        if key == "host":
            if host_header is not None:
                raise ProxyRejected("invalid_proxy_request")
            host_header = _authority_host(value.strip(" \t"))
    if (request[2] == "HTTP/1.1" and host_header is None) or (
        host_header is not None and host_header != host
    ):
        raise ProxyRejected("connect_host_mismatch")
    return host


async def _open_numeric_connection(
    address: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Never hand a hostname to the TCP connector or repeat the DNS decision."""
    numeric = ipaddress.ip_address(address)
    if port != 443 or not public_address(address) or "%" in address:
        raise ProxyRejected("private_address", 403)
    reader, writer = await asyncio.open_connection(
        str(numeric),
        port,
        family=socket.AF_INET6 if numeric.version == 6 else socket.AF_INET,
        flags=socket.AI_NUMERICHOST,
        limit=STREAM_CHUNK_BYTES,
    )
    peer = writer.get_extra_info("peername")
    try:
        matches = peer is not None and ipaddress.ip_address(peer[0]) == numeric
    except (ValueError, TypeError):
        matches = False
    if not matches:
        writer.transport.abort()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), 0.5)
        raise ProxyRejected("pinned_peer_mismatch", 502)
    return reader, writer


@dataclass
class _Activity:
    last_io: float


class PinnedConnectProxy:
    """One ephemeral loopback listener, owned and closed by a renderer worker.

    ``allowed_hosts`` limits CONNECT authorities for *all* subresources too. It
    does not inspect encrypted HTTP authorities or SNI. Resolver/connector seams
    are private, Python-only fixture support; never expose them through MCP.
    """

    def __init__(
        self,
        *,
        max_connections: int = 80,
        max_concurrent_connections: int = 8,
        max_bytes: int = 12_000_000,
        timeout_seconds: float = 60,
        connect_timeout_seconds: float = 5,
        idle_timeout_seconds: float = 10,
        handshake_timeout_seconds: float = 5,
        allowed_hosts: frozenset[str] | None = None,
        _resolver: Callable[[str], Awaitable[ValidatedTarget]] | None = None,
        _connector: Callable[
            [str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
        ]
        | None = None,
    ) -> None:
        for value, maximum in (
            (max_connections, 400),
            (max_concurrent_connections, 32),
            (max_bytes, 80_000_000),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError("Proxy count and byte limits are outside supported bounds.")
        for value, maximum in (
            (timeout_seconds, AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS),
            (connect_timeout_seconds, 15),
            (idle_timeout_seconds, 30),
            (handshake_timeout_seconds, 10),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0.05 <= value <= maximum
            ):
                raise ValueError("Proxy time limits are outside supported bounds.")
        self.max_connections = max_connections
        self.max_concurrent_connections = max_concurrent_connections
        self.max_bytes = max_bytes
        self.timeout_seconds = float(timeout_seconds)
        self.connect_timeout_seconds = float(connect_timeout_seconds)
        self.idle_timeout_seconds = float(idle_timeout_seconds)
        self.handshake_timeout_seconds = float(handshake_timeout_seconds)
        self.allowed_hosts = (
            frozenset(
                _authority_host(f"[{host}]:443" if ":" in host else f"{host}:443")
                for host in allowed_hosts
            )
            if allowed_hosts is not None
            else None
        )
        self._resolver = _resolver or validate_target
        self._connector = _connector or _open_numeric_connection
        self._server: asyncio.AbstractServer | None = None
        self._deadline_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._closed = False
        self._stopped = False
        self._url: str | None = None
        self.connections_attempted = 0
        self.connections_established = 0
        self.peak_connections = 0
        self.bytes_to_origin = 0
        self.bytes_from_origin = 0
        self.failures: Counter[str] = Counter()
        self.limits_hit: set[str] = set()

    @property
    def url(self) -> str:
        if self._url is None:
            raise RuntimeError("Start the proxy before reading its URL.")
        return self._url

    async def __aenter__(self) -> PinnedConnectProxy:
        await self.start()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.close()

    async def start(self) -> None:
        if self._server is not None or self._closed:
            raise RuntimeError("Each proxy instance can be started only once.")
        try:
            bind_host = ipaddress.IPv4Address(os.environ.get("ASTER_SEARCH_PROXY_LOOPBACK", "127.0.0.1"))
        except ValueError as exc:
            raise ValueError("Proxy listener requires an IPv4 loopback address.") from exc
        if not bind_host.is_loopback:
            raise ValueError("Proxy listener requires an IPv4 loopback address.")
        self._server = await asyncio.start_server(
            self._accept,
            str(bind_host),
            0,
            family=socket.AF_INET,
            limit=MAX_HEADER_BYTES,
            backlog=self.max_concurrent_connections,
        )
        port = self._server.sockets[0].getsockname()[1]
        self._url = f"http://{bind_host}:{port}"
        self._deadline_handle = asyncio.get_running_loop().call_later(
            self.timeout_seconds, self._stop, "wall_time_budget"
        )

    def _track_writer(self, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        writer.transport.set_write_buffer_limits(high=STREAM_CHUNK_BYTES, low=4096)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Synchronous admission means excessive connections never queue handler
        # tasks or unbounded pending DNS work behind a semaphore.
        if self._closed or self._stopped:
            writer.close()
            return
        self.connections_attempted += 1
        if self.connections_attempted > self.max_connections:
            self.limits_hit.add("connection_budget")
            self.failures["connection_budget"] += 1
            writer.close()
            if self._server is not None:
                self._server.close()
            return
        if len(self._tasks) >= self.max_concurrent_connections:
            self.limits_hit.add("concurrent_connection_budget")
            self.failures["concurrent_connection_budget"] += 1
            writer.close()
            return
        self._track_writer(writer)
        task = asyncio.create_task(self._serve_client(reader, writer))
        self._tasks.add(task)
        self.peak_connections = max(self.peak_connections, len(self._tasks))
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            # Consume failures without logging upstream data or secrets.
            task.exception()

    def _stop(self, reason: str) -> None:
        if reason not in self.limits_hit:
            self.failures[reason] += 1
        self.limits_hit.add(reason)
        self._stopped = True
        if self._server is not None:
            self._server.close()
        for writer in tuple(self._writers):
            writer.transport.abort()
        current = asyncio.current_task()
        for task in tuple(self._tasks):
            if task is not current:
                task.cancel()

    async def _reject(self, writer: asyncio.StreamWriter, status: int) -> None:
        # No request headers, authority or exception details are reflected.
        reasons = {
            400: "Bad Request",
            403: "Forbidden",
            405: "Method Not Allowed",
            431: "Request Header Fields Too Large",
            502: "Bad Gateway",
            504: "Gateway Timeout",
        }
        reason = reasons.get(status, "Bad Request")
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode()
        )
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.drain(), 0.25)

    async def _serve_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        origin_writer = None
        established = False
        try:
            try:
                header = await asyncio.wait_for(
                    client_reader.readuntil(b"\r\n\r\n"), self.handshake_timeout_seconds
                )
            except (asyncio.LimitOverrunError, asyncio.IncompleteReadError) as exc:
                raise ProxyRejected("invalid_or_oversized_proxy_header", 431) from exc
            host = _parse_connect(header)
            if self.allowed_hosts is not None and host not in self.allowed_hosts:
                raise ProxyRejected("proxy_host_not_allowed", 403)
            host_part = f"[{host}]" if ":" in host else host
            async with asyncio.timeout(self.connect_timeout_seconds):
                target = await self._resolver(f"https://{host_part}/")
                if (
                    target.trusted_origin
                    or target.url.host != host
                    or target.url.scheme != "https"
                    or target.url.port not in {None, 443}
                    or not target.addresses
                    or not all(public_address(address) for address in target.addresses)
                ):
                    raise ProxyRejected("private_address", 403)
                # Validation checked *every* answer. Connect with a numeric
                # address only; never repeat name resolution after validation.
                origin_reader, origin_writer = await self._connector(target.addresses[0], 443)
            self._track_writer(origin_writer)
            self.connections_established += 1
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await asyncio.wait_for(client_writer.drain(), self.handshake_timeout_seconds)
            established = True
            activity = _Activity(asyncio.get_running_loop().time())
            # Both directions may half-close independently. A final server reply
            # can still reach a client that has finished sending its request.
            async with asyncio.TaskGroup() as group:
                group.create_task(
                    self._relay(client_reader, origin_writer, activity, to_origin=True)
                )
                group.create_task(
                    self._relay(origin_reader, client_writer, activity, to_origin=False)
                )
        except asyncio.CancelledError:
            raise
        except URLRejected as exc:
            self.failures[exc.code] += 1
            if not established:
                await self._reject(client_writer, 403)
        except ProxyRejected as exc:
            self.failures[exc.code] += 1
            if not established:
                await self._reject(client_writer, exc.status)
        except TimeoutError:
            self.failures["proxy_setup_timeout"] += 1
            if not established:
                await self._reject(client_writer, 504)
        except Exception:
            # TaskGroup failures and connection errors are deliberately generic.
            self.failures["proxy_transport_error"] += 1
            if not established:
                with contextlib.suppress(OSError):
                    await self._reject(client_writer, 502)
        finally:
            writers = [writer for writer in (client_writer, origin_writer) if writer is not None]
            for writer in writers:
                writer.close()
            try:
                # close() can wait for buffered writes internally. Keep sockets
                # tracked until a short flush completes, then abort any remainder.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        asyncio.gather(
                            *(writer.wait_closed() for writer in writers), return_exceptions=True
                        ),
                        0.25,
                    )
            finally:
                # This also runs on a second cancellation during cleanup.
                for writer in writers:
                    writer.transport.abort()
                    self._writers.discard(writer)

    async def _relay(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        activity: _Activity,
        *,
        to_origin: bool,
    ) -> None:
        loop = asyncio.get_running_loop()
        while not self._closed and not self._stopped:
            remaining = self.max_bytes - self.bytes_to_origin - self.bytes_from_origin
            if remaining <= 0:
                self._stop("byte_budget")
                return
            idle_left = self.idle_timeout_seconds - (loop.time() - activity.last_io)
            if idle_left <= 0:
                self.failures["proxy_idle_timeout"] += 1
                raise TimeoutError
            try:
                data = await asyncio.wait_for(
                    reader.read(min(STREAM_CHUNK_BYTES, remaining)), idle_left
                )
            except TimeoutError:
                # Active traffic in the other direction resets this same clock.
                if loop.time() - activity.last_io < self.idle_timeout_seconds:
                    continue
                self.failures["proxy_idle_timeout"] += 1
                raise
            if not data:
                if writer.can_write_eof():
                    writer.write_eof()
                return
            activity.last_io = loop.time()
            # No await between claiming the shared budget and writing. Other
            # tunnels cannot overrun the aggregate cap after their reads finish.
            allowed = min(len(data), self.max_bytes - self.bytes_to_origin - self.bytes_from_origin)
            if allowed:
                if to_origin:
                    self.bytes_to_origin += allowed
                else:
                    self.bytes_from_origin += allowed
                writer.write(data[:allowed])
                await asyncio.wait_for(writer.drain(), self.idle_timeout_seconds)
            if (
                allowed < len(data)
                or self.bytes_to_origin + self.bytes_from_origin >= self.max_bytes
            ):
                self._stop("byte_budget")
                return

    async def close(self) -> None:
        self._closed = True
        if self._deadline_handle is not None:
            self._deadline_handle.cancel()
        if self._server is not None:
            self._server.close()
        # Abort before awaiting: cancellation cannot leave active tunnel sockets.
        for writer in tuple(self._writers):
            writer.transport.abort()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)
        if self._server is not None:
            await self._server.wait_closed()

    def evidence(self) -> dict:
        return {
            "transport": "dns_pinned_https_connect",
            "https_only": True,
            "dns_pinning": True,
            "tls_interception": False,
            "http_methods_inspected": False,
            "sni_inspected": False,
            "byte_measurement": "encrypted_tunnel_bytes_both_directions",
            "connections_attempted": self.connections_attempted,
            "connections_established": self.connections_established,
            "active_connections": len(self._tasks),
            "peak_connections": self.peak_connections,
            "bytes_to_origin": self.bytes_to_origin,
            "bytes_from_origin": self.bytes_from_origin,
            "bytes_total": self.bytes_to_origin + self.bytes_from_origin,
            "limits": {
                "max_connections": self.max_connections,
                "max_concurrent_connections": self.max_concurrent_connections,
                "max_bytes": self.max_bytes,
                "timeout_seconds": self.timeout_seconds,
            },
            "limits_hit": sorted(self.limits_hit),
            "failures": [
                {"code": key, "count": value} for key, value in sorted(self.failures.items())
            ],
            "closed": self._closed,
            "limitations": [
                "Opaque TLS: Chromium must verify certificates and enforce HTTP request policy.",
                "Byte limits cover encrypted relayed data, not decompressed page or browser memory.",
                "This loopback proxy is not OS-enforced egress isolation or a multiuser service.",
            ],
        }
