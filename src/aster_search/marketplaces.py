"""Suggest observed Amazon book listings without guessing national-store URLs.

This pure selector does not fetch, geolocate, track visitors, or redirect anyone.
Callers supply listings for the same intended book; title equality is not proof
that different ASINs are editions of that book. A user's explicit country/store
choice should be supplied in preference to any separately inferred country.

Each candidate needs an ASIN, marketplace, actual product URL, explicit observed
availability, observation time, and evidence. Flat records and nested book or
inventory ``snapshot`` records are accepted. Evidence is:

    {"kind": "product_page" | "official_api" | "published_listing_link",
     "source_url": "https://www.amazon.com/dp/B0TEST0001",
     "observed_asin": "B0TEST0001", "listing_exists": true,
     "observed_at": "2026-01-02T03:04:05Z"}

An official API or published-link source may also supply ``observed_url`` for
the actual product URL. Source and product identities must agree. A published
href proves only that a link was published: it never verifies target existence,
stock, or purchase eligibility. A hostname substitution with evidence from the
original store is rejected. HTTP 200, an ASIN-shaped string, or a derived path
alone cannot create a verified option. Verification here means caller-supplied
product/API evidence, not an independent verification performed by this module.

Only fresh, verified existing listings not explicitly unavailable are suggested.
Stale, unavailable, and linked-but-unverified choices remain visibly labelled.
Within the eligible set, country match precedes preferred format. All choices
remain available to the user; no output authorizes an automatic redirect.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .books import AMAZON_MARKETPLACES, _amazon_url, _asin, _marketplace, _product_url

MAX_LISTINGS = 2000
MAX_AGE_HOURS = 8760
MAPPING_CHECKED_AT = "2026-11-28"
MAPPING_SOURCES = (
    "https://developer-docs.amazon/sp-api/docs/store-identifiers",
    "https://developer-docs.amazon/sp-api/docs/seller-central-urls",
    "https://sell.amazon.com/global-selling",
)
# Amazon documents UK; accept both that alias and ISO-style GB. Unmapped
# countries do not silently inherit a neighbouring country's marketplace.
COUNTRY_MARKETPLACES = {
    "US": "amazon.com", "CA": "amazon.ca", "MX": "amazon.com.mx", "BR": "amazon.com.br",
    "GB": "amazon.co.uk", "IE": "amazon.ie", "DE": "amazon.de", "FR": "amazon.fr",
    "IT": "amazon.it", "ES": "amazon.es", "NL": "amazon.nl", "BE": "amazon.com.be",
    "SE": "amazon.se", "PL": "amazon.pl", "TR": "amazon.com.tr", "ZA": "amazon.co.za",
    "EG": "amazon.eg", "SA": "amazon.sa", "AE": "amazon.ae", "IN": "amazon.in",
    "SG": "amazon.sg", "AU": "amazon.com.au", "JP": "amazon.co.jp",
}
_VERIFIED_KINDS = frozenset({"product_page", "official_api"})
_ALLOWED_KINDS = _VERIFIED_KINDS | {"published_listing_link"}
_AVAILABILITY = frozenset({"in_stock", "out_of_stock", "preorder", "backorder", "unknown", "unavailable", "discontinued"})
_UNAVAILABLE = frozenset({"out_of_stock", "unavailable", "discontinued"})
_API_HOSTS = frozenset({"sellingpartnerapi-na.amazon.com", "sellingpartnerapi-eu.amazon.com", "sellingpartnerapi-fe.amazon.com"})
_NA_MARKETS = frozenset({"amazon.com", "amazon.ca", "amazon.com.mx", "amazon.com.br"})
_FE_MARKETS = frozenset({"amazon.co.jp", "amazon.sg", "amazon.com.au"})


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else None
    if not isinstance(value, str) or len(value) > 100:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(UTC) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _iso(stamp: datetime) -> str:
    return stamp.isoformat().replace("+00:00", "Z")


def _label(value: Any, limit: int = 500) -> str | None:
    if not isinstance(value, str):
        return None
    return re.sub(r"\s+", " ", value).strip()[:limit] or None


def _format(value: Any) -> str | None:
    label = _label(value, 100)
    if label is None:
        return None
    aliases = {"kindle edition": "Kindle", "kindle": "Kindle", "hardback": "Hardcover",
               "hardcover": "Hardcover", "paperback": "Paperback", "audible audiobook": "Audiobook",
               "audiobook": "Audiobook", "audio cd": "Audio CD", "mass market paperback": "Mass Market Paperback"}
    return aliases.get(label.casefold(), label)


def _safe_source(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 4096 or any(ord(char) < 32 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.port not in {None, 80 if parsed.scheme == "http" else 443}:
            return None
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    except ValueError:
        return None


def _candidate(row: Any, index: int, now: datetime, max_age: float) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(row, dict):
        return None, "candidate_must_be_an_object"
    body = row["snapshot"] if isinstance(row.get("snapshot"), dict) else row
    listing, edition, work = (_dict(body.get(key)) for key in ("listing", "edition", "work"))
    evidence = _dict(row.get("evidence")) or _dict(body.get("evidence")) or _dict(listing.get("evidence"))
    kind = evidence.get("kind")
    if not isinstance(kind, str) or kind not in _ALLOWED_KINDS:
        return None, "missing_or_unsupported_evidence_kind"
    if row.get("record_kind") in ("series_container", "other_product", "classification_conflict"):
        return None, "not_a_book_edition_listing"
    if row.get("identity_conflict") or body.get("identity_conflict") or row.get("status") in ("blocked", "error") or evidence.get("status") in ("blocked", "error"):
        return None, "conflicting_identity_or_failed_observation"
    asins = [_asin(value) for value in (row.get("asin"), body.get("asin"), edition.get("asin")) if value is not None]
    markets = [_marketplace(value) if isinstance(value, str) else None for value in (row.get("marketplace"), body.get("marketplace"), listing.get("marketplace"), evidence.get("marketplace")) if value is not None]
    if not asins or None in asins or len(set(asins)) != 1:
        return None, "missing_invalid_or_conflicting_asin"
    if not markets or None in markets or len(set(markets)) != 1:
        return None, "missing_invalid_or_conflicting_marketplace"
    asin, market = asins[0], markets[0]
    products = []
    for supplied in (row.get("canonical_url"), row.get("url"), body.get("canonical_url"), body.get("url"), listing.get("canonical_url")):
        if supplied is not None:
            product = _product_url(supplied)
            if not product or product["asin"] != asin or product["marketplace"] != market:
                return None, "product_url_identity_mismatch"
            products.append(product)
    if not products:
        return None, "missing_observed_product_url"
    for source in (row.get("source_url"), body.get("source_url"), listing.get("observed_url")):
        if source is not None:
            amazon = _amazon_url(source)
            product = _product_url(source)
            if amazon and amazon[1] != market or product and product["asin"] != asin:
                return None, "source_url_identity_mismatch"
    source_url = _safe_source(evidence.get("source_url"))
    if source_url is None:
        return None, "missing_or_invalid_evidence_source_url"
    observed_url = evidence.get("observed_url") or evidence.get("source_url")
    observed = _product_url(observed_url)
    if not observed or observed["asin"] != asin or observed["marketplace"] != market:
        return None, "evidence_url_identity_mismatch"
    source_product = _product_url(source_url)
    if source_product and (source_product["asin"] != asin or source_product["marketplace"] != market):
        return None, "evidence_source_identity_mismatch"
    if kind == "product_page" and source_product is None:
        return None, "product_page_evidence_requires_product_source"
    if kind == "official_api" and source_product is None and urlsplit(source_url).hostname not in _API_HOSTS:
        return None, "unsupported_official_api_source"
    if kind == "official_api" and source_product is None:
        region = "na" if market in _NA_MARKETS else "fe" if market in _FE_MARKETS else "eu"
        if urlsplit(source_url).hostname != f"sellingpartnerapi-{region}.amazon.com":
            return None, "official_api_region_marketplace_mismatch"
    if evidence.get("url_basis") in ("hostname_swap", "hostname_substitution", "guessed", "embedded_product_identifier"):
        return None, "derived_url_is_not_target_verification"
    if _asin(evidence.get("observed_asin")) != asin:
        return None, "missing_or_mismatched_observed_asin"
    exists = evidence.get("listing_exists")
    if kind in _VERIFIED_KINDS and not isinstance(exists, bool):
        return None, "explicit_listing_existence_evidence_required"
    availability = evidence.get("availability", listing.get("availability", body.get("availability")))
    if not isinstance(availability, str) or availability not in _AVAILABILITY:
        return None, "missing_or_invalid_availability_state"
    supplied_at = evidence.get("observed_at", row.get("observed_at", body.get("observed_at")))
    stamp = _timestamp(supplied_at)
    age = (now - stamp).total_seconds() / 3600 if stamp is not None else None
    freshness = "unknown" if age is None else "future_timestamp" if age < 0 else "fresh" if age <= max_age else "stale"
    fmt = _format(edition.get("format", body.get("format")))
    # Published hrefs retain a choice but never inherit claimed stock/existence.
    verified = kind in _VERIFIED_KINDS and freshness not in {"unknown", "future_timestamp"}
    return {
        "input_index": index, "asin": asin, "marketplace": market,
        "canonical_url": products[0]["canonical_url"], "format": fmt,
        "title": _label(work.get("title", body.get("title"))),
        "observed_at": _iso(stamp) if stamp else None,
        "freshness": freshness, "age_hours": round(age, 6) if age is not None else None,
        "verified": verified, "listing_exists": exists if verified else None,
        "availability": availability if verified else "unknown",
        "evidence": {
            "kind": kind, "source_url": source_url, "observed_url": observed["observed_url"].split("?", 1)[0],
            "observed_asin": asin, "observed_at": _iso(stamp) if stamp else None,
            "observation_time_state": freshness,
            "claimed_listing_exists": exists if isinstance(exists, bool) else None,
            "claimed_availability": availability,
            "verification_by": "caller_supplied_target_evidence" if kind in _VERIFIED_KINDS else "published_link_only",
        },
    }, None


def _option(rows: list[dict[str, Any]], preferred_market: str | None, preferred_format: str | None) -> dict[str, Any]:
    # A fresh published link cannot refresh an older fetched listing. Actual later
    # absence/unavailability evidence, however, supersedes an older positive page.
    verified = [row for row in rows if row["verified"]]
    usable_time = [row for row in rows if row["freshness"] not in {"unknown", "future_timestamp"}]
    pool = verified or usable_time or rows
    earliest = datetime.min.replace(tzinfo=UTC)
    latest_at = max(_timestamp(row["observed_at"]) or earliest for row in pool)
    latest = [row for row in pool if (_timestamp(row["observed_at"]) or earliest) == latest_at]
    chosen = sorted(latest, key=lambda row: (row["evidence"]["source_url"], row["input_index"]))[0]
    existence_values = {row["listing_exists"] for row in latest}
    availability_values = {row["availability"] for row in latest}
    format_values = {row["format"] for row in latest if row["format"] is not None}
    conflicts = []
    if len(existence_values) > 1:
        conflicts.append("conflicting_existence_evidence_at_same_time")
    if len(availability_values) > 1:
        conflicts.append("conflicting_availability_evidence_at_same_time")
    if len(format_values) > 1:
        conflicts.append("conflicting_format_evidence_at_same_time")
    exists = chosen["listing_exists"] if len(existence_values) == 1 else None
    availability = chosen["availability"] if len(availability_values) == 1 else "unknown"
    fmt = next(iter(format_values)) if len(format_values) == 1 else None
    current = chosen["verified"] and chosen["freshness"] == "fresh"
    recommendable = current and exists is True and availability not in _UNAVAILABLE and not conflicts
    existence_status = (
        "conflicting_evidence" if len(existence_values) > 1 else
        "observed_listing" if exists is True else "observed_absent" if exists is False else
        "linked_unverified_listing" if chosen["evidence"]["kind"] == "published_listing_link" else "existence_unknown"
    )
    stock_status = availability + "_observed" if current and exists is True and availability != "unknown" and not conflicts else "stock_unknown"
    label_parts = [chosen["marketplace"], fmt or "format unknown"]
    if chosen["freshness"] == "stale":
        label_parts.append("stale evidence — check listing")
    elif not chosen["verified"]:
        label_parts.append("listing not verified")
    elif exists is False:
        label_parts.append("listing absent when checked")
    elif conflicts:
        label_parts.append("conflicting evidence — check listing")
    elif availability == "unknown":
        label_parts.append("stock unknown")
    else:
        label_parts.append(availability.replace("_", " ") + " when checked")
    return {
        "option_id": f"{chosen['marketplace']}:{chosen['asin']}",
        "asin": chosen["asin"], "marketplace": chosen["marketplace"],
        "url": chosen["canonical_url"], "title": chosen["title"], "format": fmt,
        "label": " · ".join(label_parts),
        "country_match": preferred_market is not None and chosen["marketplace"] == preferred_market,
        "preferred_format_match": preferred_format is not None and fmt is not None and fmt.casefold() == preferred_format.casefold(),
        "existence_status": existence_status, "observed_availability": availability,
        "stock_status": stock_status, "observed_at": chosen["observed_at"],
        "freshness": chosen["freshness"], "age_hours": chosen["age_hours"],
        "recommendable": recommendable, "requires_refresh": not current or bool(conflicts),
        "purchase_eligibility": "unknown", "purchase_guaranteed": False,
        "conflicts": conflicts, "input_indices": sorted(row["input_index"] for row in rows),
        "source_evidence": [row["evidence"] for row in sorted(rows, key=lambda row: row["input_index"])],
    }


def recommend_bookstores(
    listings: list[dict[str, Any]], country_code: str | None = None,
    preferred_format: str | None = None, now: str | datetime | None = None,
    max_age_hours: float = 24,
) -> dict[str, Any]:
    """Return an optional suggestion and every safe supplied choice for a widget.

    No candidate is synthesized for a missing national store. Stale or unverified
    options stay visible but cannot become the automatic suggestion. Explicitly
    unavailable current listings stay visible too. Unknown stock is allowed for
    a verified existing page and is always labelled as unknown. No option is a
    guarantee of checkout, delivery, territorial rights, price, or stock.
    """
    if not isinstance(listings, list) or len(listings) > MAX_LISTINGS:
        raise ValueError(f"listings must be a list of at most {MAX_LISTINGS} supplied observations.")
    if isinstance(max_age_hours, bool) or not isinstance(max_age_hours, (int, float)) or not math.isfinite(max_age_hours) or not 0 <= max_age_hours <= MAX_AGE_HOURS:
        raise ValueError(f"max_age_hours must be a finite number between 0 and {MAX_AGE_HOURS}.")
    current = datetime.now(UTC) if now is None else _timestamp(now)
    if current is None:
        raise ValueError("now must be a timezone-aware ISO 8601 timestamp or datetime.")
    country = None
    if country_code is not None:
        if not isinstance(country_code, str) or re.fullmatch(r"[A-Za-z]{2}", country_code.strip()) is None:
            raise ValueError("country_code must be a two-letter country code or null.")
        country = country_code.strip().upper()
        country = "GB" if country == "UK" else country
    if preferred_format is not None and (not isinstance(preferred_format, str) or not preferred_format.strip() or len(preferred_format) > 100):
        raise ValueError("preferred_format must be a nonempty label of at most 100 characters or null.")
    preferred = _format(preferred_format)
    market = COUNTRY_MARKETPLACES.get(country)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    excluded = []
    for index, row in enumerate(listings):
        normalized, error = _candidate(row, index, current, float(max_age_hours))
        if normalized:
            grouped[f"{normalized['marketplace']}:{normalized['asin']}"].append(normalized)
        else:
            excluded.append({"input_index": index, "reason": error})
    options = [_option(rows, market, preferred) for rows in grouped.values()]
    options.sort(key=lambda option: (
        0 if option["recommendable"] else 1 if option["freshness"] == "fresh" and option["existence_status"] in {"observed_listing", "observed_absent"} else 2 if option["freshness"] == "stale" else 3,
        not option["country_match"], not option["preferred_format_match"],
        {"in_stock": 0, "preorder": 1, "backorder": 2, "unknown": 3}.get(option["observed_availability"], 4),
        option["marketplace"], option["format"] or "", option["asin"],
    ))
    best = next((option for option in options if option["recommendable"]), None)
    recommendation = None
    if best:
        reasons = ["fresh_verified_listing"]
        if best["country_match"]:
            reasons.append("country_store_match")
        if best["preferred_format_match"]:
            reasons.append("preferred_format_match")
        if best["observed_availability"] == "unknown":
            reasons.append("existence_observed_stock_unknown")
        recommendation = {"option_id": best["option_id"], "url": best["url"], "marketplace": best["marketplace"], "format": best["format"], "reason_codes": reasons, "purchase_guaranteed": False}
    stores = []
    for domain in dict.fromkeys(option["marketplace"] for option in options):
        local_options = [option for option in options if option["marketplace"] == domain]
        stores.append({
            "marketplace": domain, "country_match": market == domain,
            "observed_formats": sorted({option["format"] for option in local_options if option["format"]}),
            "fresh_verified_formats": sorted({option["format"] for option in local_options if option["recommendable"] and option["format"]}),
            "has_unknown_format": any(option["format"] is None for option in local_options),
            "option_ids": [option["option_id"] for option in local_options],
        })
    return {
        "status": "ok", "evaluated_at": _iso(current),
        "recommendation_status": "suggestion_available" if recommendation else "no_current_verified_option" if options else "no_usable_listing_evidence",
        "preferences": {"country_code": country, "preferred_marketplace": market, "preferred_format": preferred, "source": "caller_supplied"},
        "recommendation": recommendation, "options": options, "stores": stores, "excluded": excluded,
        "routing": {"automatic_redirect": False, "user_may_choose_any_option": True, "user_choice_overrides_geolocation": True},
        "coverage": {"input_observations": len(listings), "accepted_observations": len(listings) - len(excluded), "unique_listing_options": len(options), "fresh_recommendable_options": sum(option["recommendable"] for option in options), "local_store_observed": any(option["country_match"] for option in options), "local_store_absence_proven": False, "all_national_editions_verified": False},
        "policy": {"max_age_hours": max_age_hours, "ranking": ["fresh verified existing listing not explicitly unavailable", "country match", "preferred format", "observed stock state", "stable marketplace/format/ASIN tie-break"], "candidate_urls_generated": False, "availability_inferred_from_http_200": False, "book_equivalence": "caller_supplied_listing_set_not_independently_verified"},
        "country_mapping": {"checked_at": MAPPING_CHECKED_AT, "source_urls": list(MAPPING_SOURCES), "supported_marketplaces": sorted(set(COUNTRY_MARKETPLACES.values()) & AMAZON_MARKETPLACES)},
    }
