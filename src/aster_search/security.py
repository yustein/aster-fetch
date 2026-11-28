"""URL validation and DNS pinning for outbound public-web requests.

Trust exceptions are operator-only exact origins for a configured search service.
They never apply to fetch_page or to arbitrary redirect destinations.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

MAX_URL_LENGTH = 8192


class URLRejected(ValueError):
    """A URL failed the outbound access policy; messages contain no input secrets."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def parse_http_url(url: str) -> httpx.URL:
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise URLRejected(
            "invalid_url", "Supply a non-empty HTTP(S) URL of at most 8192 characters."
        )
    if any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise URLRejected(
            "invalid_url", "URL contains disallowed whitespace or control characters."
        )
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
            raise URLRejected("invalid_scheme", "Only absolute HTTP and HTTPS URLs are supported.")
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise URLRejected("url_credentials", "Credentials in URLs are not allowed.")
        if "%" in parts.netloc:
            raise URLRejected(
                "invalid_host", "Encoded hostnames and IPv6 scope identifiers are not allowed."
            )
        parsed = httpx.URL(url).copy_with(fragment=None)
        if not parsed.host or not parsed.is_absolute_url:
            raise URLRejected("invalid_host", "URL must contain a hostname.")
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise URLRejected("invalid_port", "URL port is out of range.")
        # Trailing dots must not circumvent host comparisons or TLS verification.
        if parsed.host.endswith("."):
            parsed = parsed.copy_with(host=parsed.host.rstrip("."))
        return parsed
    except URLRejected:
        raise
    except (ValueError, httpx.InvalidURL) as exc:
        raise URLRejected("invalid_url", "The supplied URL could not be parsed.") from exc


def url_origin(url: str | httpx.URL) -> str:
    parsed = parse_http_url(str(url))
    host = parsed.host
    host_part = f"[{host}]" if ":" in host else host
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme}://{host_part}:{port}"


def public_address(address: str) -> bool:
    """Exclude special-purpose routes, including IPv4 embedded in IPv6."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # Python classifies deprecated fec0::/10 site-local space as global.
        # It still belongs to the local network and must not be reached here.
        if ip.is_site_local:
            return False
        if ip.ipv4_mapped is not None:
            return public_address(str(ip.ipv4_mapped))
        # Translation/tunnel prefixes can route to embedded private destinations.
        if ip.sixtofour is not None or ip.teredo is not None:
            return False
        if ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network(
            "64:ff9b:1::/48"
        ):
            return False
    return True


@dataclass(frozen=True)
class ValidatedTarget:
    url: httpx.URL
    addresses: tuple[str, ...]
    trusted_origin: bool = False

    @property
    def connect_url(self) -> httpx.URL:
        return self.url.copy_with(host=self.addresses[0])

    @property
    def host_header(self) -> str:
        # raw_authority is correctly bracketed for IPv6 and keeps a nondefault port.
        return self.url.netloc.decode("ascii")


async def validate_target(
    url: str, *, trusted_origins: frozenset[str] = frozenset()
) -> ValidatedTarget:
    """Resolve once, validate every answer, then return the addresses to pin.

    The caller must connect to connect_url, set Host to host_header, and use
    extensions={"sni_hostname": target.url.host}. Validating before making an
    ordinary hostname request is insufficient because DNS can change afterward.
    """
    parsed = parse_http_url(url)
    origin = url_origin(parsed)
    trusted = origin in trusted_origins
    host = parsed.host.lower()
    if not trusted:
        if host == "localhost" or host.endswith(
            (".localhost", ".local", ".internal", ".home", ".lan")
        ):
            raise URLRejected("private_address", "Local network names are not allowed.")
        if (parsed.port or (443 if parsed.scheme == "https" else 80)) not in {80, 443}:
            raise URLRejected(
                "unsupported_port", "Public web retrieval supports ports 80 and 443 only."
            )
    try:
        ipaddress.ip_address(host)
        addresses = (host,)
    except ValueError:
        try:
            answers = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(
                    host,
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                ),
                timeout=5,
            )
        except (socket.gaierror, TimeoutError, OSError) as exc:
            raise URLRejected(
                "dns_error", "The hostname could not be resolved within the DNS timeout."
            ) from exc
        addresses = tuple(dict.fromkeys(answer[4][0] for answer in answers))
    if not addresses:
        raise URLRejected("dns_error", "The hostname returned no usable addresses.")
    if not trusted and not all(public_address(address) for address in addresses):
        raise URLRejected(
            "private_address", "The destination resolves to a non-public network address."
        )
    # Prefer IPv4 where both stacks are present; the connection never repeats DNS.
    addresses = tuple(sorted(addresses, key=lambda address: ":" in address))
    return ValidatedTarget(parsed, addresses, trusted)
