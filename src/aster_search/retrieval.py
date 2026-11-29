"""Live, bounded HTTP retrieval with DNS-pinned outbound requests."""

from __future__ import annotations

import asyncio
import hashlib
import re
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from .extraction import MAX_OUTPUT_CHARS, extract_html
from .security import URLRejected, parse_http_url, url_origin, validate_target

MAX_DOWNLOAD_BYTES = 2_000_000
MAX_REDIRECTS = 5
REQUEST_DEADLINE_SECONDS = 30
USER_AGENT = "AsterFetch/0.3 (+https://github.com/yustein/aster-fetch)"


class RetrievalError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Download:
    url: str
    status_code: int
    content: bytes
    content_type: str
    encoding: str
    redirect_count: int
    headers: dict[str, str] = field(default_factory=dict)


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


async def _bounded_body(response: httpx.Response, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_bytes:
                raise RetrievalError(
                    "response_too_large", "The response exceeds the configured byte limit."
                )
        except ValueError:
            pass
    encoding = response.headers.get("content-encoding", "identity").lower().strip()
    decoder = None
    if encoding == "gzip":
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decoder = zlib.decompressobj()
    elif encoding not in {"", "identity"}:
        raise RetrievalError(
            "unsupported_encoding", "The response uses an unsupported content encoding."
        )
    body = bytearray()
    wire_bytes = 0
    try:
        # Explicit raw streaming avoids an unbounded decompression inside HTTPX.
        async for chunk in response.aiter_raw(chunk_size=8192):
            wire_bytes += len(chunk)
            if wire_bytes > max_bytes:
                raise RetrievalError(
                    "response_too_large", "The response exceeds the configured byte limit."
                )
            piece = decoder.decompress(chunk, max_bytes - len(body) + 1) if decoder else chunk
            body.extend(piece)
            if len(body) > max_bytes or (decoder is not None and decoder.unconsumed_tail):
                raise RetrievalError(
                    "response_too_large",
                    "The decompressed response exceeds the configured byte limit.",
                )
        if decoder is not None:
            if not decoder.eof or decoder.unused_data:
                raise RetrievalError(
                    "invalid_encoding",
                    "The compressed response is truncated or contains extra streams.",
                )
    except zlib.error as exc:
        raise RetrievalError(
            "invalid_encoding", "The compressed response could not be decoded."
        ) from exc
    return bytes(body)


async def request_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    trusted_origins: frozenset[str] = frozenset(),
    allow_redirects: bool = True,
    method: str = "GET",
    allowed_hosts: frozenset[str] | None = None,
) -> Download:
    """Internal request primitive. Extra headers and origins are operator inputs.

    Never expose headers or trusted_origins as an MCP tool argument. Requests are
    sent to the validated IP, with original Host and TLS SNI. Proxy environment
    variables, browser cookies and automatic redirects are deliberately disabled.
    """
    current = str(parse_http_url(url))
    if method not in {"GET", "HEAD"}:
        raise RetrievalError("method_denied", "Only GET and HEAD retrieval are supported.")
    extra_headers = headers or {}
    async with asyncio.timeout(REQUEST_DEADLINE_SECONDS):
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=5.0),
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=0),
        ) as client:
            for redirect_count in range(MAX_REDIRECTS + 1):
                if allowed_hosts is not None and parse_http_url(current).host not in allowed_hosts:
                    raise URLRejected(
                        "host_not_allowed", "The destination is outside the permitted hosts."
                    )
                target = await validate_target(current, trusted_origins=trusted_origins)
                request_headers = {
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html, application/xhtml+xml, text/plain;q=0.9",
                    "Accept-Encoding": "identity",
                    **extra_headers,
                    "Host": target.host_header,
                }
                client.cookies.clear()
                async with client.stream(
                    method,
                    target.connect_url,
                    headers=request_headers,
                    extensions={"sni_hostname": target.url.host},
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        if not allow_redirects:
                            raise RetrievalError(
                                "redirect_denied",
                                "The configured provider redirected its request; update the endpoint explicitly.",
                            )
                        location = response.headers.get("location")
                        if not location:
                            raise RetrievalError(
                                "invalid_redirect",
                                "The server returned a redirect without a destination.",
                            )
                        if redirect_count >= MAX_REDIRECTS:
                            raise RetrievalError(
                                "too_many_redirects", "The response exceeded the redirect limit."
                            )
                        next_url = str(parse_http_url(urljoin(current, location)))
                        if extra_headers and url_origin(next_url) != url_origin(current):
                            raise RetrievalError(
                                "redirect_denied",
                                "A redirect to another origin cannot receive provider headers.",
                            )
                        current = next_url
                        continue
                    body = b"" if method == "HEAD" else await _bounded_body(response, max_bytes)
                    content_type = (
                        response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
                    )
                    encoding = response.encoding or "utf-8"
                    return Download(
                        current,
                        response.status_code,
                        body,
                        content_type,
                        encoding,
                        redirect_count,
                        dict(response.headers),
                    )
    raise RetrievalError("retrieval_failed", "The request did not return a document.")


def _soft_missing(html: str, final_url: str) -> bool:
    """A conventional error-page destination or numeric heading must agree with its title."""
    sample = html[:200_000]
    title = re.search(r"<title\b[^>]*>\s*(?:error\s+)?(404|410)\b([^<]{0,100})</title>",
                      sample, re.I)
    if not title:
        return False
    code = title[1]
    label = re.sub(r"^[\s:|–—-]+", "", title[2]).strip().casefold()
    if label not in {"", "not found", "page not found", "gone", "sayfa bulunamadı",
                     "página no encontrada", "page introuvable", "seite nicht gefunden"}:
        return False
    path = parse_http_url(final_url).path.rstrip("/")
    return (bool(re.search(rf"/{code}(?:\.(?:s?html?|aspx?|php))?$", path, re.I))
            or bool(re.search(rf"<h1\b[^>]*>\s*{code}\s*</h1>", sample, re.I)))


def _blocked_html(html: str) -> bool:
    sample = html[:200_000].lower()
    title_match = re.search(r"<title[^>]*>(.*?)</title>", sample, re.DOTALL)
    title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else ""
    if title in {
        "robot check",
        "amazon sign-in",
        "access denied",
        "access restricted",
        "just a moment...",
        "attention required! | cloudflare",
    }:
        return True
    # Some origins return their automation-denial page with HTTP 200 and a
    # generic site title. Require the visible denial heading plus its distinctive
    # notice, avoiding articles which merely mention agent-access policies.
    if "unauthorized ai agent" in sample and re.search(
        r"<h[1-3][^>]*>\s*access restricted\s*</h[1-3]>", sample
    ):
        return True
    # Inspect actual controls, not words in an article about CAPTCHA systems.
    # A legitimate page can mention these strings or contain a Turnstile widget.
    if "<form" in sample:
        soup = BeautifulSoup(sample, "html.parser")
        for form in soup.find_all("form"):
            action = str(form.get("action", ""))
            if "/errors/validatecaptcha" in action:
                return True
            if str(form.get("id", "")) == "challenge-form":
                return True
            prompt = form.get_text(" ", strip=True)
            if "verify you are human" in prompt or "enter the characters you see below" in prompt:
                return True
    return False


def _envelope(url: str) -> dict:
    try:
        safe_url: str | None = str(parse_http_url(url))
    except URLRejected:
        safe_url = None
    return {
        "source_url": safe_url,
        "final_url": None,
        "retrieved_at": utc_now(),
        "provider": "native_http",
        "live": False,
        "status": "error",
        "completeness": "unknown",
        "content_trust": "untrusted_source_content",
        "warnings": [],
    }


async def fetch_document(url: str, *, allowed_hosts: frozenset[str] | None = None) -> dict:
    """Return bounded raw HTML/text for domain adapters; never executes scripts."""
    result = _envelope(url)
    try:
        download = await request_bytes(url, allowed_hosts=allowed_hosts)
        result.update(
            {
                "final_url": download.url,
                "http_status": download.status_code,
                "content_type": download.content_type,
                "redirect_count": download.redirect_count,
                "downloaded_bytes": len(download.content),
                "raw_content_hash": hashlib.sha256(download.content).hexdigest(),
                "live": True,
            }
        )
        if download.status_code in {401, 403, 407, 429, 451}:
            result.update(
                status="blocked",
                error_code="target_blocked",
                error="The target denied this request. No access-control workaround was attempted.",
            )
            return result
        if not 200 <= download.status_code < 300:
            result.update(
                error_code="http_error", error=f"The target returned HTTP {download.status_code}."
            )
            return result
        if download.content_type not in {
            "text/html",
            "application/xhtml+xml",
            "text/plain",
            "text/markdown",
        }:
            result.update(
                error_code="unsupported_content_type",
                error="Only HTML and plain text documents are supported in this release.",
            )
            return result
        try:
            html = download.content.decode(download.encoding, errors="replace")
        except LookupError:
            html = download.content.decode("utf-8", errors="replace")
        if download.content_type in {"text/html", "application/xhtml+xml"} and _blocked_html(html):
            result.update(
                status="blocked",
                error_code="target_challenge",
                error="The target returned a sign-in or automated-access challenge.",
            )
            return result
        if (
            download.content_type in {"text/html", "application/xhtml+xml"}
            and _soft_missing(html, download.url)
        ):
            result.update(
                error_code="target_not_found",
                error="The publisher returned a missing-page document with a successful HTTP status.",
            )
            return result
        result.update(status="ok", html=html)
        return result
    except URLRejected as exc:
        result.update(error_code=exc.code, error=str(exc))
    except RetrievalError as exc:
        result.update(error_code=exc.code, error=str(exc))
    except (TimeoutError, httpx.TimeoutException):
        result.update(error_code="timeout", error="Retrieval exceeded its bounded timeout.")
    except httpx.HTTPError:
        result.update(
            error_code="network_error", error="The target could not be retrieved over HTTP."
        )
    return result


async def fetch_page(url: str, output_format: str = "markdown", max_chars: int = 20_000) -> dict:
    """Retrieve a live page as Markdown/text with explicit provenance and limits."""
    if output_format not in {"markdown", "text"}:
        return {
            **_envelope(url),
            "error_code": "invalid_argument",
            "error": "output_format must be markdown or text",
        }
    if (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not 1 <= max_chars <= MAX_OUTPUT_CHARS
    ):
        return {
            **_envelope(url),
            "error_code": "invalid_argument",
            "error": "max_chars must be an integer between 1 and 100000",
        }
    result = await fetch_document(url)
    if result["status"] != "ok":
        return result
    html = result.pop("html")
    if result["content_type"] in {"text/plain", "text/markdown"}:
        text = html
        result.update(
            {
                "title": None,
                "content": text[:max_chars],
                "format": "text",
                "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "extracted_chars": len(text),
                "returned_chars": min(len(text), max_chars),
                "truncated": len(text) > max_chars,
                "completeness": "partial" if len(text) > max_chars else "unknown",
                "links": [],
                "extraction_method": "plain_text",
            }
        )
    else:
        result.update(extract_html(
            html, result["final_url"], output_format, max_chars, requested_url=url
        ))
    result["warnings"].append(
        "Live means a network request was made now; it does not establish when the publisher updated the content."
    )
    if not result.get("content", "").strip():
        result.update(
            status="error",
            error_code="empty_content",
            error="The response contained no extractable text.",
        )
    return result
