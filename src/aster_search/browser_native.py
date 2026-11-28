"""Optional native Chromium TLS over a DNS-pinned, bounded HTTPS proxy.

The proxy is transport, not a site-unblocking service: no upstream proxies,
credential import, persistent profiles, CAPTCHA solvers or stealth settings.
HTTP methods remain a browser-routing policy; the CONNECT proxy independently
enforces public destinations and wire budgets but cannot inspect TLS contents.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path

from .author_profile import _author_identity
from .author_state import (
    MARKETPLACE_IDS,
    AllBooksIdentifiers,
    _reject_constant,
    _source_identity,
    _unique_object,
)
from .browser import BROWSER_LIMITS, _browser_envelope
from .browser_worker import (
    INIT_SCRIPT,
    SNAPSHOT_SCRIPT,
    RenderState,
    _collect_snapshot,
    chromium_launch_args,
)
from .retrieval import _blocked_html
from .security import URLRejected, parse_http_url

AUTHOR_ID = re.compile(r"/author/([A-Z0-9]{10})(?:/|$)", re.I)
ASIN = re.compile(r"^[A-Z0-9]{10}$")
AMAZON_ASSET_HOSTS = frozenset({
    "m.media-amazon.com", "images-na.ssl-images-amazon.com",
    "images-eu.ssl-images-amazon.com", "images-fe.ssl-images-amazon.com",
    "images-cn.ssl-images-amazon.com", "images.amazon.com",
})
CONFIG_SCRIPTS = r"""() => {
  const scripts = document.querySelectorAll('script');
  const texts = []; let size = 0, truncated = scripts.length > 500;
  for (let i=0; i<Math.min(scripts.length,500); i++) {
    const text = scripts[i].textContent || '';
    if (!/var\s+config\s*=/.test(text) || !/Author(?:AllBooks)?ProductGrid/.test(text)) continue;
    if (size + text.length > 8000000) { truncated = true; break; }
    texts.push(text); size += text.length;
  }
  return {texts, truncated};
}"""
AUTHOR_LIMITS = {
    **BROWSER_LIMITS,
    "max_requests": 800,
    "max_total_download_bytes": 80_000_000,
    "max_dom_chars": 3_000_000,
    "max_dom_nodes": 100_000,
    "max_observed_links": 4000,
}


def _same_author_page(requested: str, observed: str) -> bool:
    expected = _source_identity(requested)
    actual = _source_identity(observed)
    return bool(
        _author_identity(requested) and _author_identity(observed)
        and expected and actual and expected[1:] == actual[1:]
    )


def _author_search_allowed(value: object) -> bool:
    """Bound the observed author-grid search used after its initial ASIN batch."""
    required = {"includeOutOfStock", "pageSize", "page", "keywords", "isSpellCorrectionEnabled"}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - {"sort"}:
        return False
    return bool(
        value["includeOutOfStock"] is True
        and value["isSpellCorrectionEnabled"] is True
        and type(value["pageSize"]) is int and 1 <= value["pageSize"] <= 112
        and type(value["page"]) is int and 1 <= value["page"] <= 100
        and value.get("sort", "author-sidecar-rank") == "author-sidecar-rank"
        and value["keywords"] == ""
    )


def _author_filters_allowed(value: object) -> bool:
    if not isinstance(value, dict) or set(value) - {"format", "language"}:
        return False
    for selected in value.values():
        if selected is None:
            continue
        entries = selected if isinstance(selected, list) else [selected]
        if len(entries) > 40 or any(not isinstance(item, str) or len(item) > 100 for item in entries):
            return False
    return True


def author_catalogue_post_allowed(request, source_url: str) -> bool:
    """Recognize one observed Amazon catalogue read operation, never arbitrary POST.

    Body/session values are inspected in memory only and never returned as
    diagnostics. The caller must still prevent redirected POST requests.
    """
    try:
        target = parse_http_url(request.url)
        source = parse_http_url(source_url)
        from .books import _amazon_url
        source_identity = _source_identity(source_url)
        if not _amazon_url(source_url) or not _author_identity(source_url) or source_identity is None:
            return False
        author = AUTHOR_ID.search(source.path)
        body = request.post_data
        if (
            request.method != "POST" or request.resource_type not in {"xhr", "fetch"}
            or target.scheme != "https" or target.host != source.host
            or (target.port or 443) != 443 or target.path != "/juvec" or target.query
            or author is None or not isinstance(body, str) or len(body.encode()) > 65_536
        ):
            return False
        data = json.loads(body, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if not isinstance(data, dict) or set(data) - {
            "requestContext", "pageContext", "widgetType", "sectionType", "productGridType",
            "authorFilters", "isManualGrid", "content", "includeOutOfStock", "endpoint", "ASINList", "authorSearch",
        }:
            return False
        context = data.get("pageContext", {})
        request_context = data.get("requestContext", {})
        asins = data.get("ASINList")
        if not isinstance(context, dict) or not isinstance(request_context, dict):
            return False
        expected_id = author.group(1).upper()
        filters = data.get("authorFilters", {})
        if (
            not _author_filters_allowed(filters)
            or context.get("afid", expected_id) != expected_id
            or request_context.get("obfuscatedMarketplaceId", MARKETPLACE_IDS.get(source_identity[1])) != MARKETPLACE_IDS.get(source_identity[1])
        ):
            return False
        content = data.get("content")
        explicit_asins = bool(
            "authorSearch" not in data
            and content == {"includeOutOfStock": True}
            and isinstance(asins, list) and 1 <= len(asins) <= 48
            and all(isinstance(value, str) and ASIN.fullmatch(value) for value in asins)
        )
        next_author_batch = bool(
            "ASINList" not in data
            and isinstance(content, dict) and set(content) == {"includeOutOfStock", "authorSearch"}
            and content["includeOutOfStock"] is True
            and _author_search_allowed(data.get("authorSearch"))
            and _author_search_allowed(content.get("authorSearch"))
            and data["authorSearch"] == content["authorSearch"]
        )
        return bool(
            data.get("widgetType") == "ProductGrid"
            and data.get("sectionType") == "AuthorAllBooksProductGrid"
            and data.get("endpoint") == "ajax-data"
            and data.get("productGridType") == "ma"
            and data.get("isManualGrid") is True
            and data.get("includeOutOfStock") is True
            and context.get("storeType") == "AUTHOR"
            and context.get("authorId") == expected_id
            and context.get("rootPagePath") == f"/author/{expected_id}"
            and context.get("pagePath") in {
                f"/author/{expected_id}", f"/author/{expected_id}/allbooks"
            }
            and request_context.get("pageSubType") == "Author"
            and (explicit_asins or next_author_batch)
        )
    except (URLRejected, ValueError, TypeError, AttributeError):
        return False


class NativeRequestPolicy:
    """Browser-level policy layered over independent proxy destination checks."""

    def __init__(self, source_url, state, *, allowed_hosts=None, author_profile=False):
        self.source_url = source_url
        self.state = state
        self.allowed_hosts = allowed_hosts
        self.author_profile = author_profile
        self.limits = AUTHOR_LIMITS if author_profile else BROWSER_LIMITS
        self.primary_page = None
        self.allbooks = AllBooksIdentifiers(source_url) if author_profile else None
        self.catalogue_posts = 0
        self.resource_omissions = 0
        self.catalogue_error = None

    def _main(self, request):
        try:
            return request.is_navigation_request() and request.frame == self.primary_page.main_frame
        except Exception:
            return False

    def observe_response(self, response):
        if self._main(response.request):
            self.state.main_http_status = response.status

    async def route(self, route):
        request = route.request
        main = self._main(request)
        self.state.requests_observed += 1
        try:
            target = parse_http_url(request.url)
            if self.state.requests_observed > self.limits["max_requests"] * 10:
                self.state.limits_hit.add("request_budget")
                raise URLRejected("request_budget", "Request budget exhausted.")
            if target.scheme != "https" or (target.port or 443) != 443:
                raise URLRejected("https_required", "Only HTTPS requests are supported.")
            if request.resource_type == "document" and not main:
                raise URLRejected("subframe_or_popup_denied", "Subframes are omitted.")
            if main and self.allowed_hosts is not None and target.host not in self.allowed_hosts:
                raise URLRejected("host_not_allowed", "Navigation left the allowed hosts.")
            if request.resource_type in {"image", "media", "font"}:
                self.resource_omissions += 1
                await route.abort("blockedbyclient")
                return
            if self.state.requests_attempted >= self.limits["max_requests"]:
                self.state.limits_hit.add("request_budget")
                raise URLRejected("request_budget", "Request budget exhausted.")
            if request.method not in {"GET", "HEAD"}:
                if self.catalogue_error and request.method == "POST":
                    raise URLRejected("catalogue_read_previously_blocked", "Catalogue reads stopped after a denial.")
                read_source = self.source_url
                current_url = getattr(self.primary_page, "url", None)
                if current_url and _same_author_page(self.source_url, current_url):
                    read_source = current_url
                if not self.author_profile or not author_catalogue_post_allowed(request, read_source):
                    raise URLRejected("method_denied", "Request method is not permitted.")
                # Route continuation would let Chromium follow 307/308 POST
                # redirects without invoking this handler. Fetch once with no
                # redirects/retries; fulfill only that observed read response.
                self.state.requests_attempted += 1
                response = await route.fetch(max_redirects=0, max_retries=0, timeout=15_000)
                try:
                    if 300 <= response.status < 400:
                        self.catalogue_error = "catalogue_post_redirect_denied"
                        raise URLRejected("catalogue_post_redirect_denied", "Catalogue read redirected.")
                    if response.status in {401, 403, 407, 429, 451}:
                        self.catalogue_error = "catalogue_read_blocked"
                        raise URLRejected("catalogue_read_blocked", "Catalogue read was denied.")
                    if not 200 <= response.status < 300:
                        self.catalogue_error = "catalogue_read_http_error"
                        raise URLRejected("catalogue_read_http_error", "Catalogue read returned an unsuccessful HTTP response.")
                    body = await response.body()
                    if _blocked_html(body.decode("utf-8", errors="replace")):
                        self.catalogue_error = "catalogue_access_denied"
                        raise URLRejected("catalogue_access_denied", "Catalogue read returned an access-denial page.")
                    if len(body) > 5_000_000:
                        self.state.limits_hit.add("catalogue_response_budget")
                        raise URLRejected("catalogue_response_budget", "Catalogue response too large.")
                    self.catalogue_posts += 1
                    await route.fulfill(response=response, body=body)
                    if self.allbooks is not None and _same_author_page(
                        self.source_url, getattr(self.primary_page, "url", "")
                    ):
                        # A failed observation must not abort an already fulfilled request.
                        try:
                            self.allbooks.observe_response(body, request.post_data)
                        except Exception:
                            pass
                finally:
                    await response.dispose()
                return
            self.state.requests_attempted += 1
            await route.continue_()
        except URLRejected as exc:
            self.state.fail(exc.code, main=main)
            await route.abort("blockedbyclient")
        except Exception:
            self.state.fail("native_request_error", main=main)
            await route.abort("failed")


async def _generic_traversal(page, state, payload):
    limits = {**BROWSER_LIMITS, "book_fields": payload.get("content_profile") == "amazon_product"}
    await page.wait_for_timeout(payload["wait_ms"])
    snapshot = await page.evaluate(SNAPSHOT_SCRIPT, limits)
    _collect_snapshot(state, snapshot)
    stable = 0
    for _ in range(payload["max_scrolls"]):
        if state.limits_hit or state.main_error:
            break
        previous = (snapshot["height"], len(state.observed_links))
        state.scrolls_attempted += 1
        await page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
        await page.wait_for_timeout(payload["wait_ms"])
        snapshot = await page.evaluate(SNAPSHOT_SCRIPT, limits)
        _collect_snapshot(state, snapshot)
        current = (snapshot["height"], len(state.observed_links))
        stable = stable + 1 if current == previous else 0
        if stable >= 2:
            state.scroll_height_stable = True
            break
    if not state.scroll_height_stable and payload["max_scrolls"]:
        state.limits_hit.add("scroll_budget")
    return snapshot


async def render_native_in_worker(payload):
    started = asyncio.get_running_loop().time()
    result = _browser_envelope(payload["url"])
    result.update(provider="browser_native_https_proxy", renderer="playwright_chromium")
    state = RenderState(requests_attempted=0)
    profile = payload.get("interaction_profile") == "amazon_author"
    limits = AUTHOR_LIMITS if profile else BROWSER_LIMITS
    proxy = None
    policy = None
    try:
        from playwright.async_api import async_playwright

        from .browser_proxy import PinnedConnectProxy

        executable = os.environ.get("ASTER_SEARCH_BROWSER_EXECUTABLE")
        if executable and (not Path(executable).is_absolute() or not os.access(executable, os.X_OK)):
            return {**result, "error_code": "browser_unavailable", "error": "Configured executable is unavailable."}
        allowed = frozenset(payload["allowed_hosts"]) if payload.get("allowed_hosts") is not None else None
        proxy = PinnedConnectProxy(
            max_connections=400 if profile else 80,
            max_concurrent_connections=16,
            max_bytes=limits["max_total_download_bytes"],
            timeout_seconds=payload["timeout_seconds"],
            allowed_hosts=(allowed | AMAZON_ASSET_HOSTS) if allowed is not None else None,
        )
        async with proxy, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=executable, headless=True, chromium_sandbox=True,
                proxy={"server": proxy.url, "bypass": "<-loopback>"},
                args=chromium_launch_args(proxy.url),
                timeout=min(10_000, payload["timeout_seconds"] * 1000),
            )
            try:
                context = await browser.new_context(
                    accept_downloads=False, service_workers="block", ignore_https_errors=False,
                    bypass_csp=False, viewport={"width": 1280, "height": 900},
                )
                policy = NativeRequestPolicy(payload["url"], state, allowed_hosts=allowed, author_profile=profile)
                await context.route("**/*", policy.route)

                async def block_socket(socket):
                    state.fail("websocket_denied")
                    await socket.close(code=1008, reason="WebSockets are disabled.")

                await context.route_web_socket("**/*", block_socket)
                await context.add_init_script(script=f"({INIT_SCRIPT})();")
                page = await context.new_page()
                policy.primary_page = page
                page.on("response", policy.observe_response)
                page.on("dialog", lambda dialog: dialog.dismiss())

                async def close_popup(other):
                    if other != page:
                        state.fail("popup_denied")
                        await other.close()

                async def cancel_download(download):
                    state.fail("download_denied")
                    await download.cancel()

                context.on("page", close_popup)
                page.on("download", cancel_download)
                page.set_default_timeout(10_000)
                response = await page.goto(payload["url"], wait_until="domcontentloaded", timeout=min(25_000, payload["timeout_seconds"] * 1000))
                state.main_http_status = response.status if response else None
                result.update(final_url=page.url, http_status=state.main_http_status, live=True)
                if profile:
                    if not _same_author_page(payload["url"], page.url):
                        raise URLRejected("author_identity_mismatch", "Navigation changed the requested author or marketplace identity.")
                if state.main_http_status in {401, 403, 407, 429, 451}:
                    result.update(status="blocked", error_code="target_blocked", error="The target denied the browser request.")
                    return result
                if state.main_http_status is None or not 200 <= state.main_http_status < 300:
                    result.update(error_code="http_error", error="The target returned an unsuccessful HTTP response.")
                    return result
                if profile:
                    from .author_profile import expand_author_page
                    from .author_state import extract_author_state
                    scripts = await page.evaluate(CONFIG_SCRIPTS)
                    embedded = extract_author_state(scripts["texts"], page.url, allbooks=policy.allbooks)
                    embedded["script_capture_truncated"] = scripts["truncated"]
                    result["author_state"] = embedded
                    async def capture_allbooks_state():
                        # The author homepage may only embed its own featured grid.
                        identity = _author_identity(page.url)
                        if not identity or not identity[3] or not _same_author_page(payload["url"], page.url):
                            return
                        try:
                            async with asyncio.timeout(2):
                                config = await page.evaluate(CONFIG_SCRIPTS)
                                extract_author_state(config["texts"], page.url, allbooks=policy.allbooks)
                        except Exception:
                            # A detached or inaccessible document supplies no embedded evidence.
                            return

                    author_result = await expand_author_page(
                        page, max_actions=payload.get("max_actions", 40),
                        wait_ms=max(payload["wait_ms"], 5000),
                        deadline_seconds=max(1, int(payload["timeout_seconds"] - (asyncio.get_running_loop().time() - started) - 6)),
                        should_stop=lambda: policy.catalogue_error is not None,
                        on_allbooks_loaded=capture_allbooks_state,
                    )
                    author_result["allbooks_identifiers"] = policy.allbooks.compare(author_result["cards"])
                    result["author_catalogue"] = author_result
                    snapshot = await page.evaluate(SNAPSHOT_SCRIPT, limits)
                    _collect_snapshot(state, snapshot, max_links=limits["max_observed_links"])
                else:
                    snapshot = await _generic_traversal(page, state, payload)
                final = parse_http_url(page.url)
                if allowed is not None and final.host not in allowed:
                    raise URLRejected("host_not_allowed", "Final page left the allowed hosts.")
                if profile:
                    if not _same_author_page(payload["url"], str(final)):
                        raise URLRejected("author_identity_mismatch", "The final page changed the requested author or marketplace identity.")
                result["http_status"] = state.main_http_status
                if state.main_http_status in {401, 403, 407, 429, 451}:
                    result.update(status="blocked", error_code="target_blocked", error="The final navigation was denied.")
                    return result
                if state.main_http_status is None or not 200 <= state.main_http_status < 300:
                    result.update(error_code="http_error", error="The final navigation returned an unsuccessful HTTP response.")
                    return result
                html = snapshot["html"]
                if _blocked_html(html):
                    result.update(status="blocked", error_code="target_challenge", error="The page contains an access challenge.")
                    return result
                proxy_evidence = proxy.evidence()
                traversal = state.evidence()
                traversal.update(
                    proxy=proxy_evidence, catalogue_read_posts=policy.catalogue_posts,
                    omitted_nontext_resources=policy.resource_omissions,
                    catalogue_error=policy.catalogue_error,
                )
                result.update(
                    status="ok", final_url=str(final), html=html, content_type="text/html",
                    raw_content_hash=hashlib.sha256(html.encode()).hexdigest(),
                    completeness="partial" if state.limits_hit or state.requests_blocked or snapshot.get("truncated") else "unknown",
                    traversal=traversal, truncated=bool(snapshot.get("truncated")),
                    content_scope=payload.get("content_profile", "document"),
                )
                result["warnings"].extend([
                    "Native Chromium uses ephemeral session cookies and its normal TLS stack through a public-destination pinned proxy.",
                    "Native redirects remain confined to the proxy host policy; final page identity is checked separately. Browser routing cannot enforce per-hop main-page identity inside TLS.",
                    "Only GET/HEAD and the fixed Amazon author-grid read operation are permitted; no caller credentials, arbitrary POST or challenge solving.",
                    "The fixed catalogue POST uses Playwright APIRequestContext with Node TLS, the same bounded proxy and zero redirects; document GETs use Chromium TLS.",
                    "Proxy wire-byte budgets do not bound decompressed renderer memory. External OS resource controls remain required for hostile workloads.",
                    "Observed cards and a displayed count do not prove complete bibliography, all formats or purchasability.",
                ])
                return result
            finally:
                try:
                    async with asyncio.timeout(3):
                        await browser.close()
                except TimeoutError:
                    # Parent tracks this worker's descendants and verifies final cleanup.
                    pass
    except URLRejected as exc:
        result.update(error_code=exc.code, error=str(exc))
    except ImportError:
        result.update(error_code="browser_unavailable", error="Native browser dependencies are unavailable.")
    except Exception:
        result.update(error_code="native_browser_error", error="The bounded native browser operation failed.")
    finally:
        evidence = state.evidence()
        if proxy is not None:
            proxy_evidence = proxy.evidence()
            evidence.update(proxy=proxy_evidence, bytes_received=None,
                            bytes_budget_charged=proxy_evidence.get("bytes_total"),
                            byte_measurement="encrypted_tunnel_bytes_both_directions")
            if proxy_evidence.get("limits_hit") and result.get("status") == "ok":
                result["completeness"] = "partial"
        if policy is not None:
            evidence.update(catalogue_read_posts=policy.catalogue_posts,
                            omitted_nontext_resources=policy.resource_omissions,
                            catalogue_error=policy.catalogue_error,
                            catalogue_read_transport="playwright_api_request_node_tls")
        result["traversal"] = evidence
    return result
