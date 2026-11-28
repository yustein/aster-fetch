"""Bounded author-page traversal with explicit, auditable coverage limits.

Seeing an Amazon product link does not establish authorship. This module keeps
candidate discovery, public byline attribution, metadata and caller-provided
reference coverage separate. Exhausting observed links never proves a census.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from . import books, retrieval
from .browser_limits import (
    AUTHOR_BROWSER_DEFAULT_TIMEOUT_SECONDS,
    AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS,
)

MAX_PAGES = 20
MAX_BOOKS = 1000
MAX_SCROLLS = 10
MAX_HTTP_TIMEOUT_SECONDS = 600
MAX_DIAGNOSTICS = 100
MAX_DESCRIPTION_CHARS = 4000
MAX_REVIEW_METADATA = 5
MAX_RENDERED_LINKS = 4000
AUTHOR_PATH = re.compile(r"/author/([A-Z0-9]{10})(?:/|$)", re.I)
TRACKING_QUERY_KEYS = frozenset({
    "ref", "ref_", "tag", "linkcode", "camp", "creative", "creativeasin",
    "ascsubtag", "qid", "sr", "sprefix", "dib", "dib_tag", "content-id",
    "ccs_id", "store_ref",
})
Fetcher = Callable[..., Awaitable[dict[str, Any]]]


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _page_url(value: str, market: str | None = None) -> str | None:
    checked = books._amazon_url(value)
    if not checked or (market and checked[1] != market):
        return None
    parsed = urlsplit(checked[0])
    decoded = unquote(parsed.path)
    if "\\" in decoded or any(ord(character) < 32 for character in decoded):
        return None
    if any(segment in {".", ".."} for segment in decoded.split("/")):
        return None
    path = re.sub(r"/ref=[^/]*.*$", "", parsed.path).rstrip("/") or "/"
    params = [
        (key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.casefold() not in TRACKING_QUERY_KEYS
        and not key.casefold().startswith(("utm_", "pf_rd_", "pd_rd_"))
    ]
    return urlunsplit(("https", "www." + checked[1], path, urlencode(sorted(params)), ""))


def _author_id(url: str) -> str | None:
    match = AUTHOR_PATH.search(unquote(urlsplit(url).path))
    return match.group(1).upper() if match else None


def _author_page(value: str, market: str, author_id: str) -> str | None:
    normalized = _page_url(value, market)
    if not normalized or _author_id(normalized) != author_id:
        return None
    for key, value in parse_qsl(urlsplit(normalized).query):
        if key.casefold() in {"authorid", "author_id"} and value.upper() != author_id:
            return None
    return normalized


def _public_author_match(html: str, page_url: str, market: str, author_id: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    evidence: list[dict[str, str]] = []
    for anchor in soup.select('#bylineInfo a[href], [data-feature-name="bylineInfo"] a[href]')[:50]:
        checked = books._amazon_url(anchor.get("href"), page_url)
        if not checked or checked[1] != market:
            continue
        observed_id = _author_id(checked[0])
        if observed_id is None:
            legacy = re.search(r"/e/([A-Z0-9]{10})(?:/|$)", unquote(urlsplit(checked[0]).path), re.I)
            observed_id = legacy.group(1).upper() if legacy else None
        if observed_id:
            evidence.append({"author_id": observed_id, "url": checked[0], "source": "product_byline_link"})
    ids = {item["author_id"] for item in evidence}
    if author_id in ids:
        state = "matched_public_author_id"
    elif ids:
        state = "different_public_author_id"
    else:
        state = "unverified"
    return {
        "status": state,
        "confirmed": state == "matched_public_author_id",
        "basis": "Observed product byline links, not title or body-name matching.",
        "evidence": evidence,
    }


def _format_links(html: str, page_url: str, market: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    result: dict[str, dict[str, str]] = {}
    for anchor in soup.select("#tmmSwatches a[href]")[:100]:
        product = books._product_url(anchor.get("href"), page_url)
        if product and product["marketplace"] == market:
            result.setdefault(product["asin"], {
                **product, "title": books._text(anchor, 500) or "",
                "discovery_basis": "observed_format_selector_link",
            })
    return list(result.values())


def _bounded_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Keep aggregate catalogue output bounded; the single-book tool has full text."""
    work = metadata.get("work", {})
    description = work.get("description")
    if isinstance(description, str) and len(description) > MAX_DESCRIPTION_CHARS:
        work["description"] = description[:MAX_DESCRIPTION_CHARS]
        work["description_truncated"] = True
    else:
        work["description_truncated"] = False
    raw_reviews = metadata.get("reviews", [])
    summaries = []
    for review in raw_reviews[:MAX_REVIEW_METADATA]:
        summaries.append({
            key: value for key, value in review.items()
            if key in {"review_id", "source_url", "title", "author_public_name", "rating", "date", "verified_purchase", "source"}
        })
    metadata["reviews"] = summaries
    metadata["catalogue_output_limits"] = {
        "description_max_chars": MAX_DESCRIPTION_CHARS,
        "visible_review_metadata_limit": MAX_REVIEW_METADATA,
        "visible_review_metadata_truncated": len(raw_reviews) > MAX_REVIEW_METADATA,
        "review_bodies_included": False,
        "reason": "Use the single-book metadata tool for the larger observed description and review text.",
    }
    return metadata


def _reference_coverage(expected: list[str] | None, items: list[dict[str, Any]]) -> dict[str, Any]:
    if expected is None:
        return {"supplied": False, "catalogue_complete": False}
    reference = set(expected)
    observed = {item["asin"] for item in items}
    confirmed = {item["asin"] for item in items if item["author_match"]["confirmed"]}
    matching, confirmed_matching = reference & observed, reference & confirmed
    return {
        "supplied": True, "basis": "Caller-provided ASIN baseline in the selected marketplace.",
        "expected_count": len(reference), "expected_asins": sorted(reference),
        "observed_expected_asins": sorted(matching),
        "missing_expected_asins": sorted(reference - observed),
        "unexpected_observed_asins": sorted(observed - reference),
        "author_confirmed_expected_asins": sorted(confirmed_matching),
        "observed_fraction": len(matching) / len(reference),
        "author_confirmed_fraction": len(confirmed_matching) / len(reference),
        "provided_baseline_observed": matching == reference,
        "provided_baseline_author_confirmed": confirmed_matching == reference,
        "catalogue_complete": False,
        "limitation": "Matching a supplied baseline does not prove the author's complete bibliography.",
    }


async def crawl_author_catalogue(
    url: str,
    *,
    mode: str = "http",
    max_pages: int = 5,
    max_books: int = 100,
    include_metadata: bool = False,
    max_scrolls: int = 4,
    timeout_seconds: int | None = None,
    expected_asins: list[str] | None = None,
    fetcher: Fetcher | None = None,
) -> dict[str, Any]:
    """Traverse observed same-author pagination and optionally enrich candidates.

    ``max_pages`` caps author-page requests. ``max_books`` caps unique candidates
    and, when enrichment is enabled, product-page requests. No request is retried.
    Format links are expanded only on products whose public byline matches the
    requested author ID. The optional fetcher is a trusted injection seam with
    the ``fetch_document`` / ``render_document`` keyword interface, not an MCP
    argument. Every request shares a total run deadline.
    """
    if timeout_seconds is None:
        timeout_seconds = AUTHOR_BROWSER_DEFAULT_TIMEOUT_SECONDS if mode == "browser" else 120
    timeout_ceiling = AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS if mode == "browser" else MAX_HTTP_TIMEOUT_SECONDS
    for name, value, ceiling in (
        ("max_pages", max_pages, MAX_PAGES),
        ("max_books", max_books, MAX_BOOKS),
        ("timeout_seconds", timeout_seconds, timeout_ceiling),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= ceiling:
            return {"status": "error", "error_code": "invalid_limits", "error": f"{name} must be an integer from 1 through {ceiling}."}
    if isinstance(max_scrolls, bool) or not isinstance(max_scrolls, int) or not 0 <= max_scrolls <= MAX_SCROLLS:
        return {"status": "error", "error_code": "invalid_limits", "error": f"max_scrolls must be an integer from 0 through {MAX_SCROLLS}."}
    if mode not in {"http", "browser"} or not isinstance(include_metadata, bool):
        return {"status": "error", "error_code": "invalid_mode_or_metadata_flag"}
    if expected_asins is not None:
        if not isinstance(expected_asins, list) or not 1 <= len(expected_asins) <= MAX_BOOKS:
            return {"status": "error", "error_code": "invalid_reference_baseline", "error": "expected_asins must contain 1 through 1000 ASIN strings."}
        normalized = [books._asin(item) for item in expected_asins]
        if any(item is None for item in normalized):
            return {"status": "error", "error_code": "invalid_reference_asin"}
        expected_asins = list(dict.fromkeys(normalized))
    start = _page_url(url)
    checked = books._amazon_url(start) if start else None
    author_id = _author_id(start) if start else None
    if not checked or not author_id:
        return {"status": "error", "error_code": "unsupported_author_url", "error": "Use an Amazon author URL containing /author/<10-character author ID>."}
    marketplace = checked[1]
    if not _author_page(start, marketplace, author_id):
        return {"status": "error", "error_code": "contradictory_author_identity"}
    allowed_hosts = frozenset({marketplace, "www." + marketplace, "m." + marketplace, "smile." + marketplace})
    if fetcher is None:
        if mode == "browser":
            from .browser import render_document
            fetcher = render_document
        else:
            fetcher = retrieval.fetch_document

    started_at = _now()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    pages: list[dict[str, Any]] = []
    metadata_pages: list[dict[str, Any]] = []
    candidates: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, str]] = []
    skipped_counts: Counter[str] = Counter()
    stop_reasons: list[str] = []
    queue = deque([start])
    queued = {start}
    visited: set[str] = set()
    dynamic_controls = 0
    rendered_end_observations: list[dict[str, Any]] = []
    author_cards: dict[str, dict[str, Any]] = {}
    author_profile_observations: list[dict[str, Any]] = []
    author_states: list[dict[str, Any]] = []

    def stop(reason: str) -> None:
        if reason not in stop_reasons:
            stop_reasons.append(reason)

    def skip(target: str, reason: str) -> None:
        skipped_counts[reason] += 1
        if len(skipped) < MAX_DIAGNOSTICS:
            skipped.append({"url": target[:4096], "reason": reason})

    def add_candidate(product: dict[str, Any], found_on: str, at: str | None, basis: str) -> bool:
        if product["marketplace"] != marketplace:
            skip(product["canonical_url"], "different_marketplace_product")
            return False
        asin = product["asin"]
        observation = {"source_url": found_on, "observed_at": at, "basis": basis}
        if asin in candidates:
            # A candidate may be linked from many pages, but the evidence list is bounded.
            if observation not in candidates[asin]["discovered_on"] and len(candidates[asin]["discovered_on"]) < MAX_PAGES:
                candidates[asin]["discovered_on"].append(observation)
            return False
        if len(candidates) >= max_books:
            skip(product["canonical_url"], "book_limit")
            stop("book_limit")
            return False
        candidates[asin] = {
            "asin": asin, "marketplace": marketplace,
            "canonical_url": product["canonical_url"], "observed_url": product["observed_url"],
            "title": product.get("title"), "candidate_status": "unverified_author",
            "author_match": {"status": "unverified", "confirmed": False, "evidence": []},
            "discovered_on": [observation], "metadata": None,
            "metadata_status": "pending" if include_metadata else "not_requested",
        }
        return True

    async def request(target: str, kind: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        attempt: dict[str, Any] = {"kind": kind, "requested_url": target, "attempted_at": _now(), "status": "error"}
        remaining = deadline - loop.time()
        if remaining <= 0 or (mode == "browser" and remaining < 5):
            attempt["error_code"] = "run_deadline"
            stop("time_limit")
            return None, attempt
        options: dict[str, Any] = {"allowed_hosts": allowed_hosts}
        if mode == "browser":
            options.update(max_scrolls=max_scrolls, timeout_seconds=max(5, min(35, int(remaining))))
            if kind == "catalogue":
                options.update(
                    interaction_profile="amazon_author", wait_ms=5000,
                    timeout_seconds=max(5, min(AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS, int(remaining))),
                )
            else:
                options["content_profile"] = "amazon_product"
        try:
            document = await asyncio.wait_for(fetcher(target, **options), timeout=remaining)
        except TimeoutError:
            attempt["error_code"] = "run_deadline"
            stop("time_limit")
            return None, attempt
        except Exception:
            # Never echo exceptions containing credentials, cookies or transport details.
            attempt["error_code"] = "fetcher_error"
            stop("fetch_error")
            return None, attempt
        if not isinstance(document, dict):
            attempt["error_code"] = "invalid_fetcher_response"
            stop("fetch_error")
            return None, attempt
        for field in ("final_url", "retrieved_at", "provider", "renderer", "http_status", "live", "raw_content_hash", "truncated", "error_code"):
            if field in document:
                attempt[field] = document[field]
        attempt["status"] = document.get("status", "error")
        profile = document.get("author_catalogue")
        if (kind == "catalogue" and attempt["status"] in {"ok", "blocked"}
                and isinstance(profile, dict) and isinstance(profile.get("allbooks_identifiers"), dict)
                and profile.get("marketplace") == marketplace and profile.get("author_id") == author_id
                and isinstance(profile.get("source_url"), str)
                and _author_page(profile["source_url"], marketplace, author_id)
                and (profile.get("final_url") is None or (isinstance(profile["final_url"], str)
                     and _author_page(profile["final_url"], marketplace, author_id)))
                and isinstance(document.get("final_url"), str)
                and _author_page(document["final_url"], marketplace, author_id)):
            author_profile_observations.append({
                **{key: value for key, value in profile.items() if key != "cards"},
                "retrieval_status": attempt["status"], "retrieved_at": document.get("retrieved_at"),
            })
        if document.get("status") != "ok":
            stop("blocked_page" if document.get("status") == "blocked" else "fetch_error")
            return None, attempt
        final_url = document.get("final_url")
        if kind == "catalogue":
            valid_final = _author_page(final_url, marketplace, author_id) if isinstance(final_url, str) else None
        else:
            initial_product = books._product_url(target)
            final_product = books._product_url(final_url)
            valid_final = bool(final_product and final_product["marketplace"] == marketplace and final_product["asin"] == initial_product["asin"])
        if not valid_final:
            attempt.update(status="error", error_code="unexpected_redirect_identity")
            stop("redirect_identity_mismatch")
            return None, attempt
        html = document.get("html")
        if not isinstance(html, str) or len(html) > books.MAX_HTML_CHARS:
            attempt.update(status="error", error_code="invalid_or_oversized_html")
            stop("fetch_error")
            return None, attempt
        traversal = document.get("traversal")
        if isinstance(traversal, dict):
            if kind == "catalogue" and traversal.get("catalogue_error") in (
                "catalogue_read_blocked", "catalogue_access_denied",
            ):
                attempt["catalogue_read_denied"] = True
                stop("blocked_page")
            attempt["browser_traversal"] = {
                field: traversal[field] for field in (
                    "scrolls_attempted", "scroll_height_stable", "requests_attempted",
                    "requests_blocked", "bytes_received", "limits_hit", "network_failures",
                ) if field in traversal
            }
            if traversal.get("limits_hit") or traversal.get("network_failures") or traversal.get("requests_blocked"):
                stop("browser_partial_content")
        if document.get("truncated"):
            stop("truncated_page")
        if document.get("completeness") == "partial":
            stop("source_partial_content")
        return document, attempt

    while queue:
        if len(pages) >= max_pages:
            stop("page_limit")
            break
        if deadline <= loop.time():
            stop("time_limit")
            break
        page = queue.popleft()
        if page in visited:
            continue
        visited.add(page)
        document, attempt = await request(page, "catalogue")
        pages.append(attempt)
        if document is None:
            if "time_limit" in stop_reasons or attempt["status"] == "blocked":
                break
            continue
        final_url = document["final_url"]
        visited.add(_page_url(final_url, marketplace))
        discovered = books.discover_book_links(document["html"], final_url)
        if discovered["status"] != "ok":
            attempt.update(status=discovered["status"], error_code=discovered.get("error", "catalogue_parse_error"))
            stop("blocked_page" if discovered["status"] == "blocked" else "parse_error")
            if attempt["status"] == "blocked":
                break
            continue
        attempt["candidate_links_observed"] = len(discovered["items"])
        attempt["next_links_observed"] = len(discovered["next_pages"])
        dynamic_controls += len(discovered["load_more_controls"])
        if discovered["load_more_controls"]:
            stop("dynamic_controls_unexpanded")
        if discovered["completeness"].get("link_scan_truncated"):
            stop("catalogue_link_scan_limit")
        if discovered["completeness"].get("control_scan_truncated"):
            stop("catalogue_control_scan_limit")
        profile = document.get("author_catalogue")
        embedded = document.get("author_state")
        if isinstance(embedded, dict) and embedded.get("status") == "ok":
            author_states.append(embedded)
        structured_cards = profile.get("cards", []) if isinstance(profile, dict) else []
        if structured_cards:
            from .inventory import observations_from_author_cards
            if "allbooks_identifiers" not in profile:
                author_profile_observations.append({key: value for key, value in profile.items() if key != "cards"})
            for card in structured_cards:
                if isinstance(card, dict) and books._asin(card.get("primary_asin")):
                    author_cards.setdefault(card["primary_asin"], card)
            observations = observations_from_author_cards(
                structured_cards, source_url=final_url, observed_at=document.get("retrieved_at") or _now(),
            )
            for observation in observations:
                if observation.get("record_kind") != "book_edition":
                    continue
                product = books._product_url(observation.get("listing", {}).get("canonical_url"))
                if not product:
                    continue
                product["title"] = observation.get("work", {}).get("title")
                add_candidate(product, final_url, document.get("retrieved_at"), observation.get("work_relation", {}).get("basis", "observed_author_grid"))
                if product["asin"] in candidates:
                    item = candidates[product["asin"]]
                    item.update(
                        work_relation=observation.get("work_relation"),
                        catalogue_format=observation.get("edition", {}).get("format"),
                        candidate_status="catalogue_attributed",
                        catalogue_observation=observation,
                    )
        else:
            for product in discovered["items"]:
                add_candidate(product, final_url, document.get("retrieved_at"), "observed_catalogue_product_link")
        # Virtualized catalogues may remove earlier cards from the final DOM.
        # Preserve the renderer's accumulated observed URLs as candidates, never
        # infer authorship or pagination authority from link text alone.
        browser_details = document.get("traversal")
        observed_links = browser_details.get("observed_links", []) if isinstance(browser_details, dict) else []
        if isinstance(observed_links, list) and not structured_cards:
            if len(observed_links) > MAX_RENDERED_LINKS:
                stop("rendered_link_limit")
            rendered_products = 0
            for observed in observed_links[:MAX_RENDERED_LINKS]:
                if not isinstance(observed, dict):
                    continue
                observed_product = books._product_url(observed.get("url"), final_url)
                if observed_product:
                    rendered_products += 1
                    observed_product["title"] = books._text(observed.get("text"), 1000)
                    add_candidate(observed_product, final_url, document.get("retrieved_at"), "observed_browser_product_link")
            attempt["rendered_product_links_observed"] = rendered_products
        traversal = attempt.get("browser_traversal")
        if traversal:
            rendered_end_observations.append({"url": final_url, **traversal})
        if attempt.get("catalogue_read_denied"):
            break
        for next_url in discovered["next_pages"]:
            following = _author_page(next_url, marketplace, author_id)
            if not following:
                skip(next_url, "unverified_author_pagination")
                stop("ambiguous_pagination")
                continue
            if following in visited or following in queued:
                skip(following, "duplicate_or_cycle")
                continue
            if len(pages) + len(queue) >= max_pages:
                skip(following, "page_limit")
                stop("page_limit")
                continue
            queued.add(following)
            queue.append(following)
        if len(candidates) >= max_books and queue:
            stop("book_limit")
            break

    metadata_queue = deque(candidates) if include_metadata else deque()
    metadata_queued = set(metadata_queue)
    catalogue_denied = any(page["status"] == "blocked" or page.get("catalogue_read_denied") for page in pages)
    while metadata_queue and not catalogue_denied:
        if "time_limit" in stop_reasons or deadline <= loop.time():
            stop("time_limit")
            break
        asin = metadata_queue.popleft()
        item = candidates[asin]
        document, attempt = await request(item["canonical_url"], "metadata")
        metadata_pages.append(attempt)
        if document is None:
            item["metadata_status"] = attempt["status"]
            item["metadata_error_code"] = attempt.get("error_code", "metadata_fetch_failed")
            continue
        metadata = books.extract_book_metadata(document["html"], document["final_url"])
        item["metadata_status"] = metadata["status"]
        if metadata["status"] in {"blocked", "error"}:
            item["metadata_error_code"] = metadata.get("error", "metadata_parse_failed")
            attempt["status"] = metadata["status"]
            stop("blocked_page" if metadata["status"] == "blocked" else "parse_error")
            continue
        metadata["observed_at"] = document.get("retrieved_at")
        item["metadata"] = _bounded_metadata(metadata)
        if metadata.get("work", {}).get("title"):
            item["title"] = metadata["work"]["title"]
        if metadata["status"] == "partial":
            stop("partial_metadata")
        if metadata.get("identity_conflict"):
            item["candidate_status"] = "identity_conflict"
            item["author_match"] = {"status": "unverified", "confirmed": False, "evidence": [], "reason": "Conflicting product identifiers."}
            stop("identity_conflict")
            continue
        match = _public_author_match(document["html"], document["final_url"], marketplace, author_id)
        item["author_match"] = match
        item["candidate_status"] = {
            "matched_public_author_id": "author_attributed",
            "different_public_author_id": "different_author",
            "unverified": "unverified_author",
        }[match["status"]]
        if not match["confirmed"]:
            continue
        for variant in _format_links(document["html"], document["final_url"], marketplace):
            added = add_candidate(variant, document["final_url"], document.get("retrieved_at"), "observed_format_selector_link")
            if added and variant["asin"] not in metadata_queued:
                metadata_queue.append(variant["asin"])
                metadata_queued.add(variant["asin"])

    items = list(candidates.values())
    reference = _reference_coverage(expected_asins, items)
    catalogue_successes = sum(page["status"] == "ok" for page in pages)
    if not stop_reasons:
        stop("observed_pagination_exhausted")
    incomplete_reasons = [reason for reason in stop_reasons if reason != "observed_pagination_exhausted"]
    status = ("partial" if incomplete_reasons else "ok") if catalogue_successes or items else "error"
    return {
        "status": status, "source_url": start, "marketplace": marketplace,
        "author": {"amazon_author_id": author_id, "identity_basis": "Requested author storefront URL", "identity_independently_verified": False},
        "mode": mode, "started_at": started_at, "finished_at": _now(),
        "limits": {"max_pages": max_pages, "max_books": max_books, "max_scrolls": max_scrolls, "timeout_seconds": timeout_seconds, "retries": 0},
        "items": items, "pages": pages, "metadata_pages": metadata_pages,
        "author_cards": list(author_cards.values()),
        "author_profile_observations": author_profile_observations,
        "author_states": author_states,
        "coverage": {
            "catalogue_pages_attempted": len(pages), "catalogue_pages_succeeded": catalogue_successes,
            "metadata_pages_attempted": len(metadata_pages),
            "unique_listing_candidates": len(items),
            "author_attributed_candidates": sum(item["author_match"]["confirmed"] for item in items),
            "different_author_candidates": sum(item["candidate_status"] == "different_author" for item in items),
            "unverified_author_candidates": sum(not item["author_match"]["confirmed"] and item["candidate_status"] != "different_author" for item in items),
            "unvisited_queued_pages": len(queue), "pending_metadata_candidates": len(metadata_queue),
            "observed_author_grid_work_groups": len(author_cards),
            "author_work_count": None, "catalogue_complete": False,
        },
        "reference_baseline": reference,
        "completeness": {
            "status": "partial" if items else "unknown", "catalogue_complete": False,
            "stop_reasons": stop_reasons,
            "observed_pagination_exhausted": bool(catalogue_successes) and not queue and all(page["status"] == "ok" for page in pages) and not any(reason in stop_reasons for reason in ("page_limit", "time_limit", "ambiguous_pagination", "truncated_page", "browser_partial_content", "source_partial_content", "dynamic_controls_unexpanded", "catalogue_link_scan_limit", "catalogue_control_scan_limit", "rendered_link_limit")),
            "load_more_controls_observed": dynamic_controls,
            "browser_end_observations": rendered_end_observations,
            "reason": "Observed traversal and a supplied reference baseline cannot prove an author's entire bibliography or all editions.",
        },
        "reconciliation": {"identity_key": "marketplace_and_asin", "merge_by_title": False, "cross_format_work_merges": 0, "ratings_summed": False},
        "skipped_links": skipped, "skipped_link_counts": dict(skipped_counts),
        "warnings": [
            "Generic product links may be recommendations; only matching public product bylines establish the reported author attribution.",
            "Missing, blocked or unvisited listings remain unknown and must not delete an existing catalogue entry.",
            "This result does not establish purchase eligibility, full review coverage or global book popularity.",
        ],
    }
