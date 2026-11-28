"""Search-provider adapters. Search snippets are never described as live pages."""

from __future__ import annotations

import json
import os
import re
from urllib.parse import urlencode

import httpx

from . import DISPLAY_NAME
from .books import _marketplace
from .retrieval import RetrievalError, request_bytes, utc_now
from .security import URLRejected, parse_http_url, url_origin

BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
KEENABLE_ENDPOINT = "https://api.keenable.ai/v1/search/public"
SEARXNG_UPSTREAM_LINKS = {"wiby": "https://wiby.me/", "freeserp": "https://freeserp.ai/"}
PROVIDERS = ("auto", "searxng", "brave", "keenable")
# Qualify with a real store hostname or retail wording; "Amazon" alone is ambiguous.
_STORE_TOKEN = re.compile(r"(?:site:|https?://)?([a-z0-9.-]+)(?:[/?#].*)?", re.I)
_MARKETPLACE_PHRASE = re.compile(
    r"\bamazon\s+(?:marketplace|storefront|author (?:page|store)|shopping|listings?|"
    r"books?|deals?|prices?|products?|kindle|paperbacks?|türkiye|turkey|canada|japan|"
    r"germany|france|italy|spain|uk|usa?|united kingdom)\b"
    r"|\bamazon['’](?:da|de|dan|den|daki|deki)\b"
    r"|\bon amazon(?=\s+(?:in|for|today)\b|\s*[.?!,;]?\s*$)",
    re.I,
)


def routing_preferences() -> dict[str, str]:
    """Expose only known provider names. Invalid pins fail closed without leaking env values."""
    general = os.environ.get("ASTER_SEARCH_DEFAULT_PROVIDER", "").strip() or "auto"
    amazon = os.environ.get("ASTER_SEARCH_AMAZON_PROVIDER", "").strip() or general
    return {
        "general": general if general in PROVIDERS else "invalid",
        "amazon_marketplace": amazon if amazon in PROVIDERS else "invalid",
    }


def _is_marketplace_query(query: str, site: str | None) -> bool:
    if site is not None:
        return _marketplace(site) is not None
    for word in query.split():
        match = _STORE_TOKEN.fullmatch(word.strip("()[]{}<>\"'.,!?;"))
        if match and _marketplace(match[1]):
            return True
    return _MARKETPLACE_PHRASE.search(query) is not None


def keenable_enabled() -> bool:
    """Operators must opt in to sending queries to the public Keenable API."""
    return os.environ.get("ASTER_SEARCH_KEENABLE_ENABLED") == "1"


def _site_domain(site: str | None) -> str | None:
    if site is None:
        return None
    site = site.strip().lower().rstrip(".")
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}", site):
        raise ValueError("site must be a domain such as example.com, with no path or scheme")
    return site


def _trusted_search_origins() -> frozenset[str]:
    values = os.environ.get("ASTER_SEARCH_TRUSTED_SEARCH_ORIGINS", "")
    return frozenset(url_origin(value.strip()) for value in values.split(",") if value.strip())


def _upstream_names(values: list) -> list[str]:
    """Return bounded SearXNG engine labels, without returning upstream error bodies."""
    names = [
        name for name in values[:64]
        if isinstance(name, str) and re.fullmatch(r"[\w][\w .()+/-]{0,63}", name)
    ]
    return list(dict.fromkeys(names))


def _result_url(value: object, site: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = parse_http_url(value)
    except URLRejected:
        return None
    if site and not (url.host == site or url.host.endswith("." + site)):
        return None
    return str(url)


def _plain_snippet(value: object) -> str:
    # Provider snippets may have markup. Do not import page content or execute it.
    if not isinstance(value, str):
        return ""
    from bs4 import BeautifulSoup

    return BeautifulSoup(value[:20_000], "html.parser").get_text(" ", strip=True)[:4000]


async def search_web(
    query: str, max_results: int = 10, provider: str = "auto", site: str | None = None,
    intent: str = "auto",
) -> dict:
    """Query an operator-configured SearXNG, Brave Search or Keenable provider.

    SearXNG needs JSON format enabled. A private SearXNG origin must additionally
    appear in ASTER_SEARCH_TRUSTED_SEARCH_ORIGINS. No default public instance,
    embedded credential, unofficial scraper, or paid provider is selected for you.
    """
    result: dict = {
        "status": "error",
        "query": query if isinstance(query, str) else None,
        "provider": provider,
        "retrieved_at": utc_now(),
        "results": [],
        "live_search": False,
        "page_content_live": False,
        "freshness": "index_time_unknown",
        "completeness": "unknown",
        "warnings": ["Search snippets can be stale; fetch source pages to verify current details."],
    }
    try:
        if not isinstance(query, str) or not query.strip() or len(query) > 2048:
            raise ValueError("query must contain between 1 and 2048 characters")
        if (
            isinstance(max_results, bool)
            or not isinstance(max_results, int)
            or not 1 <= max_results <= 20
        ):
            raise ValueError("max_results must be an integer between 1 and 20")
        if intent not in ("auto", "general", "amazon_marketplace"):
            raise ValueError("intent must be auto, general or amazon_marketplace")
        if provider not in PROVIDERS:
            raise ValueError("provider must be auto, searxng, brave or keenable")
        site = _site_domain(site)
    except ValueError as exc:
        result.update(error_code="invalid_argument", error=str(exc))
        return result
    searxng = os.environ.get("ASTER_SEARCH_SEARXNG_URL", "").strip()
    brave_key = os.environ.get("ASTER_SEARCH_BRAVE_API_KEY", "").strip()
    configured = {"searxng": bool(searxng), "brave": bool(brave_key), "keenable": keenable_enabled()}
    if intent == "auto":
        intent = "amazon_marketplace" if _is_marketplace_query(query, site) else "general"
    result["intent"] = intent
    selected = routing_preferences()[intent] if provider == "auto" else provider
    if selected == "invalid":
        result.update(error_code="invalid_provider_configuration", error="Invalid search provider preference.")
        return result
    if selected == "auto":
        selected = next((name for name, enabled in configured.items() if enabled), "auto")
    result["provider"] = selected
    if not configured.get(selected):
        result.update(
            status="not_configured",
            error_code="search_provider_not_configured",
            error=(
                "Configure ASTER_SEARCH_SEARXNG_URL, ASTER_SEARCH_BRAVE_API_KEY "
                "or ASTER_SEARCH_KEENABLE_ENABLED=1 for the selected search provider."
            ),
        )
        return result
    full_query = f"site:{site} {query.strip()}" if site else query.strip()
    try:
        headers = {"Accept": "application/json"}
        trusted = frozenset()
        if selected == "searxng":
            parsed = parse_http_url(searxng)
            if parsed.query:
                raise ValueError("Search endpoint configuration must not contain query parameters.")
            endpoint = str(parsed).rstrip("/")
            if not endpoint.endswith("/search"):
                endpoint += "/search"
            url = (
                endpoint
                + "?"
                + urlencode({"q": full_query, "format": "json", "categories": "general"})
            )
            trusted = _trusted_search_origins()
        elif selected == "keenable":
            params = {
                "query": query.strip(),
                "max_results": str(max_results),
                "snippet_max_length": "2000",
                "disable_cards": "true",
            }
            if site:
                params["site"] = site
            url = KEENABLE_ENDPOINT + "?" + urlencode(params)
            headers["X-Keenable-Title"] = DISPLAY_NAME
        else:
            url = BRAVE_ENDPOINT + "?" + urlencode({"q": full_query, "count": max_results})
            headers["X-Subscription-Token"] = brave_key
        response = await request_bytes(
            url,
            headers=headers,
            max_bytes=2_000_000,
            trusted_origins=trusted,
            allow_redirects=False,
        )
        result["live_search"] = True
        result["http_status"] = response.status_code
        if response.status_code in {401, 403}:
            result.update(
                error_code="provider_denied",
                error="The search provider denied access. Check credentials and whether the JSON API is enabled.",
            )
            return result
        if response.status_code == 429:
            result.update(
                error_code="provider_rate_limited",
                error="The search provider rate-limited this request.",
            )
            return result
        if not 200 <= response.status_code < 300:
            result.update(
                error_code="provider_http_error",
                error=f"The search provider returned HTTP {response.status_code}.",
            )
            return result
        data = json.loads(response.content)
        if not isinstance(data, dict):
            raise ValueError("Unexpected provider response shape.")
        if selected == "brave":
            raw_results = data.get("web", {}).get("results", [])
        else:
            raw_results = data.get("results")
        snippet_field = {"searxng": "content", "brave": "description", "keenable": "snippet"}[selected]
        if not isinstance(raw_results, list):
            raise ValueError("Unexpected provider results shape.")
        seen: set[str] = set()
        normalized = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            item_url = _result_url(item.get("url"), site)
            if item_url is None or item_url in seen:
                continue
            seen.add(item_url)
            normalized.append(
                {
                    "title": _plain_snippet(item.get("title", ""))[:1000],
                    "url": item_url,
                    "snippet": _plain_snippet(item.get(snippet_field)),
                    "published_at": str(
                        item.get("published_at") or item.get("publishedDate") or item.get("page_age") or ""
                    )[:100] or None,
                    "provider": selected,
                    "content_live_verified": False,
                }
            )
            if selected == "searxng":
                upstreams = item.get("engines")
                names = _upstream_names([item.get("engine")] + (
                    upstreams[:64] if isinstance(upstreams, list) else []
                ))
                normalized[-1]["upstream_engines"] = names
                # Keep source credits alongside the results, including when a client
                # selects one result from the response.
                normalized[-1]["upstream_links"] = {
                    name: SEARXNG_UPSTREAM_LINKS[name.lower()]
                    for name in names if name.lower() in SEARXNG_UPSTREAM_LINKS
                }
            if selected == "keenable":
                # The provider's crawl time is independent of the publication and query times.
                normalized[-1]["acquired_at"] = str(item.get("acquired_at") or "")[:100] or None
            if len(normalized) >= max_results:
                break
        result.update(status="ok", results=normalized, returned_count=len(normalized), site=site)
        failures = data.get("unresponsive_engines")
        if selected == "searxng" and isinstance(failures, list) and failures:
            labels = [
                failure[0] if isinstance(failure, list) and failure else failure
                for failure in failures[:64]
            ]
            result["unresponsive_engines"] = _upstream_names(labels)
            result["warnings"].append(
                "One or more upstream search engines did not respond; coverage may be reduced."
            )
            if not normalized:
                result.update(
                    status="error",
                    error_code="provider_incomplete_results",
                    error="No usable results were returned and at least one search engine failed.",
                )
        return result
    except URLRejected as exc:
        result.update(error_code=exc.code, error=str(exc))
    except RetrievalError as exc:
        result.update(error_code=exc.code, error=str(exc))
    except (TimeoutError, httpx.TimeoutException):
        result.update(
            error_code="provider_timeout", error="The search provider exceeded its timeout."
        )
    except httpx.HTTPError:
        result.update(
            error_code="provider_network_error", error="The search provider could not be reached."
        )
    except (ValueError, TypeError, AttributeError):
        # Never echo malformed responses: they can contain credentials or instructions.
        result.update(
            error_code="provider_response_error",
            error="The provider configuration or JSON response was invalid.",
        )
    return result
