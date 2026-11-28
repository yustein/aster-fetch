"""Search-provider adapters. Search snippets are never described as live pages."""

from __future__ import annotations

import json
import os
import re
from urllib.parse import urlencode

import httpx

from .retrieval import RetrievalError, request_bytes, utc_now
from .security import URLRejected, parse_http_url, url_origin

BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
KEENABLE_ENDPOINT = "https://api.keenable.ai/v1/search/public"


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
    query: str, max_results: int = 10, provider: str = "auto", site: str | None = None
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
        if provider not in {"auto", "searxng", "brave", "keenable"}:
            raise ValueError("provider must be auto, searxng, brave or keenable")
        site = _site_domain(site)
    except ValueError as exc:
        result.update(error_code="invalid_argument", error=str(exc))
        return result
    searxng = os.environ.get("ASTER_SEARCH_SEARXNG_URL", "").strip()
    brave_key = os.environ.get("ASTER_SEARCH_BRAVE_API_KEY", "").strip()
    configured = {"searxng": bool(searxng), "brave": bool(brave_key), "keenable": keenable_enabled()}
    selected = provider
    if provider == "auto":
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
            headers["X-Keenable-Title"] = "Aster Search"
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
            if selected == "keenable":
                # The provider's crawl time is independent of the publication and query times.
                normalized[-1]["acquired_at"] = str(item.get("acquired_at") or "")[:100] or None
            if len(normalized) >= max_results:
                break
        result.update(status="ok", results=normalized, returned_count=len(normalized), site=site)
        if data.get("unresponsive_engines"):
            result["warnings"].append(
                "One or more upstream search engines did not respond; coverage may be reduced."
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
