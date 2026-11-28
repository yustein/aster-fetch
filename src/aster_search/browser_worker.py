"""Private renderer worker. No arbitrary script, cookie or header input is accepted."""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import ipaddress
import json
import os
import signal
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .browser import BROWSER_LIMITS, _browser_envelope
from .retrieval import USER_AGENT, Download, RetrievalError, _blocked_html, request_bytes
from .security import URLRejected, parse_http_url


# Browser-side networking must never fall through to an Internet-capable browser
# transport. A rejecting local proxy and DNS rules are defense in depth, not OS
# isolation. Each served HTTP byte comes from the validated Python bridge.
def chromium_launch_args(proxy_url: str) -> list[str]:
    """Disable browser resolution except for the worker's own numeric listener."""
    host = ipaddress.IPv4Address(urlsplit(proxy_url).hostname or "")
    if not host.is_loopback:
        raise ValueError("Chromium requires an IPv4 loopback proxy listener.")
    return [
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-domain-reliability",
        "--disable-sync",
        "--disable-quic",
        "--no-pings",
        f"--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE {host}",
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    ]

# Fixed document guards, never caller-supplied code. Dedicated workers are also
# disabled because add_init_script does not instrument a worker's global object.
INIT_SCRIPT = """() => {
  for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel',
                      'WebTransport', 'Worker', 'SharedWorker']) {
    try { Object.defineProperty(globalThis, name, {value: undefined, writable: false, configurable: false}); }
    catch (_) {}
  }
  try { Object.defineProperty(window, 'open', {value: () => null, writable: false, configurable: false}); }
  catch (_) {}
}"""

# Serialize with traversal budgets inside the renderer instead of asking for an
# unbounded outerHTML string and truncating it after transfer. This bounds our
# output, not a hostile page's own memory consumption (which requires OS limits).
SNAPSHOT_SCRIPT = r"""(limits) => {
  const root = document.documentElement;
  if (!root) return {html: '', links: [], truncated: false, nodes: 0, height: 0};
  const out = [], links = [], open = [], seenLinks = new Set();
  const voids = new Set(['area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr']);
  const skip = new Set(['style','svg','canvas','iframe','object','embed','template']);
  let count = 0, size = 0, truncated = false;
  const escape = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  const attrEscape = s => escape(s).replace(/"/g,'&quot;');
  const emit = s => {
    const left = limits.max_dom_chars - size;
    if (s.length > left) { out.push(s.slice(0,left)); size += left; truncated = true; return false; }
    out.push(s); size += s.length; return true;
  };
  // Product extraction avoids spending the DOM budget on giant global menus.
  // Selectors are fixed here, never accepted from a caller or source page.
  let roots = [root];
  if (limits.book_fields) {
    const selected = Array.from(document.querySelectorAll(
      '#productTitle,#ebooksProductTitle,#bylineInfo,#bookDescription_feature_div,'+
      '#productDescription,#productDescription_feature_div,#detailBullets_feature_div,'+
      '#detailBulletsWrapper_feature_div,#productDetails_detailBullets_sections1,'+
      '#productDetails_techSpec_section_1,[id^="rpi-attribute-"],#tmmSwatches,'+
      '#averageCustomerReviews,#acrPopover,#acrCustomerReviewText,#reviewsMedley,'+
      '#cm_cr-review_list,#histogramTable,#histogramTable_feature_div,'+
      '#imgBlkFront,#ebooksImgBlkFront,#landingImage,#availability,'+
      '#corePriceDisplay_desktop_feature_div,#corePrice_feature_div,#ASIN,'+
      'script[type="application/ld+json"]'
    )).slice(0,200);
    if (selected.length) roots = selected.filter(node => !selected.some(other => other !== node && other.contains(node)));
  }
  const stack = roots.slice().reverse().map(node => ({node, close:false, depth:0}));
  while (stack.length && !truncated) {
    const item = stack.pop(), node = item.node;
    if (item.close) { emit('</'+node.tagName.toLowerCase()+'>'); continue; }
    if (++count > limits.max_dom_nodes || item.depth > 100) { truncated = true; break; }
    if (node.nodeType === Node.TEXT_NODE) {
      const raw = node.nodeValue || '';
      if (raw.length > limits.max_dom_chars - size) { emit(escape(raw.slice(0,limits.max_dom_chars-size))); truncated = true; }
      else emit(escape(raw));
      continue;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) continue;
    const tag = node.tagName.toLowerCase();
    if (skip.has(tag)) continue;
    if (tag === 'script') {
      if ((node.getAttribute('type') || '').toLowerCase() === 'application/ld+json') {
        const text = node.textContent || '';
        if (text.length > limits.max_dom_chars-size) { truncated = true; break; }
        emit('<script type="application/ld+json">'+text+'</script>');
      }
      continue;
    }
    let start = '<'+tag;
    for (const attr of node.attributes) {
      if (attr.name.toLowerCase().startsWith('on')) continue;
      if (attr.value.length > 8192 || start.length + attr.value.length > 16384) { truncated = true; break; }
      start += ' '+attr.name+'="'+attrEscape(attr.value)+'"';
    }
    if (truncated || !emit(start+'>')) break;
    if (tag === 'a' && links.length < limits.max_observed_links) {
      const href = node.href;
      if (/^https?:\/\//i.test(href) && !seenLinks.has(href)) {
        seenLinks.add(href); links.push({url: href.slice(0,8192), text: (node.textContent||'').slice(0,500)});
      }
    }
    if (!voids.has(tag)) {
      stack.push({node, close:true, depth:item.depth});
      // Keep the pending traversal bounded even if the page creates huge trees.
      let child = node.lastChild, queued = 0;
      const remaining = Math.max(0, limits.max_dom_nodes - count - stack.length);
      while (child && queued < remaining) {
        stack.push({node:child, close:false, depth:item.depth+1});
        child=child.previousSibling; queued++;
      }
      if (child) { truncated = true; break; }
    }
  }
  return {html:out.join(''), links, truncated, nodes:count,
          height:Math.max(document.body ? document.body.scrollHeight : 0, root.scrollHeight)};
}"""

SAFE_RESPONSE_HEADERS = {
    "content-type",
    "content-language",
    "content-security-policy",
    "content-security-policy-report-only",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "cross-origin-resource-policy",
    "cross-origin-opener-policy",
    "cross-origin-embedder-policy",
    "access-control-allow-origin",
    "access-control-allow-methods",
    "access-control-allow-headers",
    "access-control-expose-headers",
    "access-control-max-age",
    "vary",
}


def _fulfillment_headers(download: Download) -> dict[str, str]:
    headers = {
        key.lower(): value
        for key, value in download.headers.items()
        if key.lower() in SAFE_RESPONSE_HEADERS
    }
    headers.setdefault("content-type", download.content_type or "application/octet-stream")
    # Never retain cookies, hop-by-hop transport headers, content encoding (the
    # body is decoded), redirect Location, reporting endpoints or authentication.
    return headers


def _resource_identity(url: str) -> tuple[str, str, int, bytes]:
    """Match Chromium's implicit root slash without rewriting paths or queries."""
    parsed = parse_http_url(url)
    return (
        parsed.scheme,
        parsed.host,
        parsed.port or (443 if parsed.scheme == "https" else 80),
        parsed.raw_path,
    )


@dataclass
class RenderState:
    requests_attempted: int = 1  # Initial native prefetch.
    requests_observed: int = 0
    requests_blocked: int = 0
    bytes_received: int = 0
    bytes_budget_charged: int = 0
    bytes_reserved: int = 0
    limits_hit: set[str] = field(default_factory=set)
    failures: list[dict] = field(default_factory=list)
    observed_links: dict[str, dict] = field(default_factory=dict)
    initial_served: bool = False
    main_http_status: int | None = None
    main_error: tuple[str, str] | None = None
    scrolls_attempted: int = 0
    scroll_height_stable: bool = False

    def fail(self, code: str, *, main: bool = False) -> None:
        self.requests_blocked += 1
        if len(self.failures) < 40:
            # No full URLs, query strings, headers or exception messages leak
            # through network diagnostics from untrusted pages.
            self.failures.append({"code": code, "main_document": main})
        if main:
            self.main_error = (code, "The rendered document navigation was denied or failed.")

    def evidence(self) -> dict:
        return {
            "scrolls_attempted": self.scrolls_attempted,
            "scroll_height_stable": self.scroll_height_stable,
            "observed_links": list(self.observed_links.values()),
            "requests_attempted": self.requests_attempted,
            "requests_observed": self.requests_observed,
            "requests_blocked": self.requests_blocked,
            "bytes_received": self.bytes_received,
            "bytes_budget_charged": self.bytes_budget_charged,
            "limits_hit": sorted(self.limits_hit),
            "network_failures": self.failures,
        }


class NetworkBridge:
    """Injectable route handler; no Playwright continuation/fetch fallback exists."""

    def __init__(
        self, initial: Download, state: RenderState, *, allowed_hosts=None, fetcher=request_bytes
    ):
        self.initial = initial
        self.state = state
        self.allowed_hosts = allowed_hosts
        self.fetcher = fetcher
        self.semaphore = asyncio.Semaphore(BROWSER_LIMITS["max_parallel_requests"])
        self.primary_page = None

    def _main(self, request) -> bool:
        try:
            return request.is_navigation_request() and request.frame == self.primary_page.main_frame
        except Exception:
            return False

    async def route(self, route) -> None:
        request = route.request
        main = self._main(request)
        self.state.requests_observed += 1
        if self.state.requests_observed > BROWSER_LIMITS["max_requests"]:
            self.state.limits_hit.add("request_budget")
            self.state.fail("request_budget", main=main)
            await route.abort("blockedbyclient")
            return
        if request.method not in {"GET", "HEAD"}:
            self.state.fail("method_denied", main=main)
            await route.abort("blockedbyclient")
            return
        try:
            url = str(parse_http_url(request.url))
            if request.resource_type == "document" and not main:
                self.state.fail("subframe_or_popup_denied")
                await route.abort("blockedbyclient")
                return
            if (
                main
                and self.allowed_hosts is not None
                and parse_http_url(url).host not in self.allowed_hosts
            ):
                raise URLRejected("host_not_allowed", "Main navigation left the permitted hosts.")
            if request.resource_type in {"image", "media", "font"}:
                self.state.fail("non_text_resource_omitted")
                await route.abort("blockedbyclient")
                return
            if (
                main
                and not self.state.initial_served
                and _resource_identity(url) == _resource_identity(self.initial.url)
            ):
                self.state.initial_served = True
                response = self.initial
            else:
                async with self.semaphore:
                    remaining = (
                        BROWSER_LIMITS["max_total_download_bytes"]
                        - self.state.bytes_budget_charged
                        - self.state.bytes_reserved
                    )
                    allocation = min(BROWSER_LIMITS["max_resource_bytes"], remaining)
                    if allocation <= 0:
                        self.state.limits_hit.add("download_budget")
                        self.state.fail("download_budget", main=main)
                        await route.abort("blockedbyclient")
                        return
                    self.state.bytes_reserved += allocation
                    self.state.requests_attempted += 1
                    try:
                        response = await self.fetcher(
                            url,
                            method=request.method,
                            max_bytes=allocation,
                            allow_redirects=False,
                            allowed_hosts=self.allowed_hosts if main else None,
                        )
                        self.state.bytes_received += len(response.content)
                        self.state.bytes_budget_charged += len(response.content)
                    except BaseException:
                        # A failed stream may already have transferred up to its
                        # whole allocation. Charge it rather than allowing repeated
                        # oversized/error responses to evade the aggregate cap.
                        self.state.bytes_budget_charged += allocation
                        raise
                    finally:
                        self.state.bytes_reserved -= allocation
            if main:
                self.state.main_http_status = response.status_code
                if response.status_code in {401, 403, 407, 429, 451}:
                    self.state.fail("target_blocked", main=True)
                    await route.abort("blockedbyclient")
                    return
                if not 200 <= response.status_code < 300:
                    self.state.fail("http_error", main=True)
                    await route.abort("failed")
                    return
                if response.content_type in {
                    "text/html",
                    "application/xhtml+xml",
                } and _blocked_html(response.content.decode("utf-8", errors="replace")):
                    self.state.fail("target_challenge", main=True)
                    await route.abort("blockedbyclient")
                    return
            if response.status_code in {301, 302, 303, 307, 308}:
                # Defense in depth for an injected fetcher; request_bytes already
                # raises redirect_denied when allow_redirects=False.
                self.state.fail("redirect_denied", main=main)
                await route.abort("blockedbyclient")
                return
            if response.status_code >= 400:
                self.state.fail("resource_http_error", main=main)
            await route.fulfill(
                status=response.status_code,
                headers=_fulfillment_headers(response),
                body=response.content,
            )
        except (URLRejected, RetrievalError) as exc:
            self.state.fail(exc.code, main=main)
            await route.abort("blockedbyclient")
        except (TimeoutError, httpx.TimeoutException):
            self.state.fail("resource_timeout", main=main)
            await route.abort("timedout")
        except httpx.HTTPError:
            self.state.fail("resource_network_error", main=main)
            await route.abort("failed")


async def _reject_proxy(_reader, writer):
    writer.close()
    await writer.wait_closed()


def _collect_snapshot(state: RenderState, snapshot: dict, *, max_links: int = BROWSER_LIMITS["max_observed_links"]) -> None:
    if snapshot.get("truncated"):
        state.limits_hit.add("dom_budget")
    for link in snapshot.get("links", []):
        if len(state.observed_links) >= max_links:
            state.limits_hit.add("link_budget")
            break
        try:
            normalized = str(parse_http_url(link["url"]))
        except (URLRejected, KeyError, TypeError):
            continue
        state.observed_links.setdefault(
            normalized, {"url": normalized, "text": str(link.get("text", ""))[:500]}
        )


async def render_in_worker(payload: dict, *, fetcher=request_bytes) -> dict:
    """Private injectable seam for controlled offline fixtures, never an MCP input."""
    if payload.get("transport") == "native":
        from .browser_native import render_native_in_worker
        return await render_native_in_worker(payload)
    result = _browser_envelope(payload["url"])
    state = RenderState()
    allowed_hosts = (
        frozenset(payload["allowed_hosts"]) if payload.get("allowed_hosts") is not None else None
    )
    try:
        initial = await fetcher(payload["url"], allowed_hosts=allowed_hosts)
        state.bytes_received = len(initial.content)
        state.bytes_budget_charged = len(initial.content)
        state.main_http_status = initial.status_code
        result.update(
            final_url=initial.url,
            http_status=initial.status_code,
            live=True,
            content_type=initial.content_type,
            redirect_count=initial.redirect_count,
        )
        if initial.status_code in {401, 403, 407, 429, 451}:
            return {
                **result,
                "status": "blocked",
                "error_code": "target_blocked",
                "error": "The target denied the initial request; browser rendering was not attempted.",
            }
        if not 200 <= initial.status_code < 300:
            return {
                **result,
                "error_code": "http_error",
                "error": f"The target returned HTTP {initial.status_code}.",
            }
        if initial.content_type not in {
            "text/html",
            "application/xhtml+xml",
            "text/plain",
            "text/markdown",
        }:
            return {
                **result,
                "error_code": "unsupported_content_type",
                "error": "Browser rendering supports HTML and text documents only.",
            }
        if initial.content_type in {"text/html", "application/xhtml+xml"} and _blocked_html(
            initial.content.decode("utf-8", errors="replace")
        ):
            return {
                **result,
                "status": "blocked",
                "error_code": "target_challenge",
                "error": "The target returned a challenge; no browser bypass was attempted.",
            }
        try:
            from playwright.async_api import Error as PlaywrightError
            from playwright.async_api import async_playwright
        except ImportError:
            return {
                **result,
                "error_code": "browser_unavailable",
                "error": "The optional Playwright package is not installed.",
            }
        executable = os.environ.get("ASTER_SEARCH_BROWSER_EXECUTABLE")
        if executable and (
            not Path(executable).is_absolute() or not os.access(executable, os.X_OK)
        ):
            return {
                **result,
                "error_code": "browser_unavailable",
                "error": "The operator-configured browser executable is not an executable absolute path.",
            }
        proxy = await asyncio.start_server(_reject_proxy, "127.0.0.1", 0)
        port = proxy.sockets[0].getsockname()[1]
        proxy_url = f"http://127.0.0.1:{port}"
        browser = None
        try:
            async with async_playwright() as playwright:
                try:
                    browser = await playwright.chromium.launch(
                        headless=True,
                        chromium_sandbox=True,
                        executable_path=executable,
                        proxy={"server": proxy_url, "bypass": "<-loopback>"},
                        args=chromium_launch_args(proxy_url),
                        timeout=min(10_000, payload["timeout_seconds"] * 1000),
                    )
                except PlaywrightError:
                    return {
                        **result,
                        "error_code": "browser_unavailable",
                        "error": "Chromium could not start with its sandbox enabled. Use a supported non-root browser runtime; no sandbox-disabling fallback is provided.",
                    }
                context = await browser.new_context(
                    accept_downloads=False,
                    service_workers="block",
                    ignore_https_errors=False,
                    bypass_csp=False,
                    user_agent=USER_AGENT,
                    viewport={"width": 1280, "height": 900},
                )
                bridge = NetworkBridge(initial, state, allowed_hosts=allowed_hosts, fetcher=fetcher)
                await context.route("**/*", bridge.route)

                async def block_socket(web_socket):
                    state.fail("websocket_denied")
                    await web_socket.close(
                        code=1008, reason="WebSockets are disabled by the renderer policy."
                    )

                await context.route_web_socket("**/*", block_socket)
                await context.add_init_script(script=f"({INIT_SCRIPT})();")
                page = await context.new_page()
                bridge.primary_page = page

                async def close_popup(other):
                    if other != page:
                        state.fail("popup_denied")
                        await other.close()

                async def cancel_download(download):
                    state.fail("download_denied")
                    await download.cancel()

                context.on("page", close_popup)
                page.on("download", cancel_download)
                page.on("dialog", lambda dialog: dialog.dismiss())
                page.set_default_timeout(min(10_000, payload["timeout_seconds"] * 1000))
                try:
                    await page.goto(initial.url, wait_until="domcontentloaded")
                except PlaywrightError:
                    if state.main_error:
                        code, message = state.main_error
                        return {
                            **result,
                            "status": "blocked"
                            if code in {"target_blocked", "target_challenge"}
                            else "error",
                            "error_code": code,
                            "error": message,
                            "traversal": state.evidence(),
                        }
                    return {
                        **result,
                        "error_code": "browser_navigation_error",
                        "error": "The bounded browser navigation failed.",
                        "traversal": state.evidence(),
                    }
                await page.wait_for_timeout(payload["wait_ms"])
                snapshot_limits = {**BROWSER_LIMITS, "book_fields": payload.get("content_profile") == "amazon_product"}
                snapshot = await page.evaluate(SNAPSHOT_SCRIPT, snapshot_limits)
                _collect_snapshot(state, snapshot)
                stable_count = 0
                for _ in range(payload["max_scrolls"]):
                    if state.limits_hit or state.main_error:
                        break
                    previous_height = snapshot["height"]
                    previous_links = len(state.observed_links)
                    state.scrolls_attempted += 1
                    await page.evaluate(
                        "() => window.scrollTo(0, Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0))"
                    )
                    await page.wait_for_timeout(payload["wait_ms"])
                    snapshot = await page.evaluate(SNAPSHOT_SCRIPT, snapshot_limits)
                    _collect_snapshot(state, snapshot)
                    if (
                        snapshot["height"] == previous_height
                        and len(state.observed_links) == previous_links
                    ):
                        stable_count += 1
                    else:
                        stable_count = 0
                    if stable_count >= 2:
                        state.scroll_height_stable = True
                        break
                if not state.scroll_height_stable and not state.limits_hit:
                    state.limits_hit.add("scroll_budget")
                final_url = str(parse_http_url(page.url))
                if (
                    allowed_hosts is not None
                    and parse_http_url(final_url).host not in allowed_hosts
                ):
                    state.main_error = (
                        "host_not_allowed",
                        "The final page is outside the permitted hosts.",
                    )
                if state.main_error:
                    code, message = state.main_error
                    return {
                        **result,
                        "status": "blocked"
                        if code in {"target_blocked", "target_challenge"}
                        else "error",
                        "error_code": code,
                        "error": message,
                        "traversal": state.evidence(),
                    }
                html = snapshot["html"]
                if state.bytes_reserved:
                    state.limits_hit.add("pending_requests")
                if _blocked_html(html):
                    return {
                        **result,
                        "status": "blocked",
                        "error_code": "target_challenge",
                        "error": "The rendered document contains an access challenge.",
                        "traversal": state.evidence(),
                    }
                result.update(
                    status="ok",
                    html=html,
                    final_url=final_url,
                    http_status=state.main_http_status,
                    content_type="text/html",
                    content_scope=payload.get("content_profile", "document"),
                    raw_content_hash=hashlib.sha256(html.encode()).hexdigest(),
                    downloaded_bytes=state.bytes_received,
                    completeness="partial"
                    if state.limits_hit or state.requests_blocked
                    else "unknown",
                    traversal=state.evidence(),
                )
                result["warnings"].extend(
                    [
                        "Rendered with bounded waiting and scrolling. Stable height does not prove all items were discovered.",
                        "POST APIs, browser workers, WebSockets, popups, downloads, media, fonts and images are not retrieved.",
                        "Redirected subresources are blocked rather than followed by Chromium.",
                        "Only the main-frame DOM is serialized; iframe/shadow-root contents may be absent.",
                    ]
                )
                await context.close()
                await browser.close()
                browser = None
                return result
        finally:
            proxy.close()
            await proxy.wait_closed()
            # async_playwright shuts down its owned browser on early returns.
    except URLRejected as exc:
        result.update(error_code=exc.code, error=str(exc))
    except RetrievalError as exc:
        result.update(error_code=exc.code, error=str(exc))
    except (TimeoutError, httpx.TimeoutException):
        result.update(
            error_code="browser_timeout", error="Browser retrieval exceeded its bounded timeout."
        )
    except httpx.HTTPError:
        result.update(
            error_code="network_error",
            error="The public page could not be fetched by the HTTP bridge.",
        )
    except Exception:
        # Playwright diagnostics can contain user paths or page-provided text.
        # Do not serialize them to callers.
        result.update(
            error_code="browser_worker_error",
            error="The browser worker failed within the configured rendering limits.",
        )
    result["traversal"] = state.evidence()
    return result


def _enable_child_subreaper() -> bool:
    """Worker-only Linux policy; never changes the embedding MCP process."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        return libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    except (AttributeError, OSError):
        return False


async def _render_with_signals(payload: dict) -> dict:
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(render_in_worker(payload))
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        return await task
    except asyncio.CancelledError:
        return {
            "status": "error",
            "error_code": "browser_cancelled",
            "error": "Browser worker was cancelled.",
        }
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def main() -> None:
    raw = sys.stdin.buffer.readline(20_001)
    if len(raw) > 20_000:
        result = {
            "status": "error",
            "error_code": "invalid_argument",
            "error": "Worker input is too large.",
        }
    elif not _enable_child_subreaper():
        result = {
            "status": "error",
            "error_code": "browser_unavailable",
            "error": "The Linux child-subreaper lifecycle required for browser cleanup is unavailable.",
        }
    else:
        try:
            payload = json.loads(raw)
            result = asyncio.run(_render_with_signals(payload))
        except Exception:
            result = {
                "status": "error",
                "error_code": "browser_worker_error",
                "error": "Browser worker input or execution failed.",
            }
    print(json.dumps(result, ensure_ascii=True), flush=True)
    # Do not exit before the parent has captured any detached descendants.
    # EOF (parent died) also exits; production hosting still needs OS limits.
    sys.stdin.buffer.readline(16)


if __name__ == "__main__":
    main()
