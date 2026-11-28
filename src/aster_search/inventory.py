"""Reconcile supplied catalogue observations without fetching or guessing identities.

The durable unit is an immutable, JSON-serializable source observation. Projections
group listings by marketplace and ASIN; a work group exists only when a source
explicitly supplies a ``work_relation`` (or an asserted ``work_id``). Titles,
ISBNs, adjacency, and shared ratings never create work relationships here.

``observations_from_author_cards`` adapts observed Amazon author-grid cards. Its
author attribution is a storefront claim, not independent product-byline proof.
Explicit series links remain series containers, not editions of the card's book.

An input record usually contains ``record_kind``, ``source_url``, ``observed_at``,
``work``, ``edition``, ``listing``, ``ratings``, ``reviews``, ``author_identity``,
and ``work_relation``. Unknown fields are preserved in the original observation.
The projection selects the latest explicitly supplied field, including null;
absent fields do not erase earlier fields. Ratings and visible reviews each come
from one observation, never a sum or a mixture of several snapshots. A field's
own provenance identifies carried-forward evidence. Recency does not verify
truth, availability, authorship, completeness, or an ISBN assignment.

JSON checkpoints preserve originals and projections, with an integrity checksum
and atomic, revision-guarded replacement. This is corruption/race detection, not
an authentication or tamper-proof signature. Filesystem APIs are for trusted
local callers/CLI paths; they must not be exposed as arbitrary-path MCP tools.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .books import _amazon_url, _asin, _count, _marketplace, _product_url, _rating, validate_isbn

SCHEMA_VERSION = 1
MAX_OBSERVATIONS = 50_000
MAX_CHECKPOINT_BYTES = 128 * 1024 * 1024
MAX_CARDS = 10_000
MAX_CARD_LINKS = 200
_KINDS = frozenset({"book_edition", "series_container", "unknown_product", "other_product"})
_AUTHOR_PATH = re.compile(r"/author/([A-Z0-9]{10})(?:/|$)", re.I)
_RELATION_BASES = frozenset({
    "observed_author_grid", "observed_format_selector", "publisher_record",
    "verified_edition_relation", "caller_asserted", "public_author_state", "embedded_media_matrix",
})
_MISSING_FIELDS = (
    "work.title", "work.authors", "work.description", "work.language",
    "edition.format", "edition.publication_date", "edition.cover_url",
    "listing.canonical_url", "ratings.average", "ratings.rating_count", "ratings.review_count",
)


class CheckpointConflict(ValueError):
    """A checkpoint changed, exists unexpectedly, or another writer owns its lock."""


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Inventory data must be finite JSON values with string object keys.") from exc


def _clone(value: Any) -> Any:
    # Round-tripping prevents callers from mutating an inventory through input aliases.
    def validate(candidate: Any, depth: int = 0) -> None:
        if depth > 64:
            raise ValueError("Inventory JSON nesting exceeds the supported depth.")
        if isinstance(candidate, dict):
            if any(not isinstance(key, str) for key in candidate):
                raise ValueError("Inventory JSON object keys must be strings.")
            for child in candidate.values():
                validate(child, depth + 1)
        elif isinstance(candidate, list):
            for child in candidate:
                validate(child, depth + 1)
        elif candidate is not None and not isinstance(candidate, (str, int, float, bool)):
            raise ValueError("Inventory values must use JSON types.")

    validate(value)
    encoded = _json(value)
    if len(encoded.encode("utf-8")) > MAX_CHECKPOINT_BYTES:
        raise ValueError("Inventory data exceeds the checkpoint size limit; no data was truncated.")
    return json.loads(encoded)


def _hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _label(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(UTC) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _order(observation: dict[str, Any]) -> tuple[bool, str, str]:
    stamp = _stamp(observation["observed_at"])
    return stamp is not None, stamp.isoformat() if stamp else "", observation["observation_id"]


def _card_format(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    value = re.sub(r"\s+", " ", text).strip()
    names = {
        "kindle": "Kindle", "kindle edition": "Kindle", "paperback": "Paperback",
        "hardcover": "Hardcover", "hardback": "Hardcover", "audible audiobook": "Audiobook",
        "audiobook": "Audiobook", "audio cd": "Audio CD", "mass market paperback": "Mass Market Paperback",
        "spiral-bound": "Spiral-bound", "board book": "Board book",
    }
    return names.get(value.casefold())


def _series_link(link: dict[str, Any], observed_url: str) -> bool:
    parsed = urlsplit(observed_url)
    refs = [value for key, values in parse_qs(parsed.query).items() if key in {"ref", "ref_"} for value in values]
    if any("ast_author_bsi" in value for value in refs) or "/ref=ast_author_bsi" in parsed.path:
        return True
    return any(
        isinstance(link.get(key), str)
        and re.fullmatch(r"\s*Book\s+\d+\s+of\s+\d+(?::[^\n]*)?\s*", link[key], re.I)
        for key in ("text", "label")
    )


def observations_from_author_cards(
    cards: list[dict[str, Any]], source_url: str, observed_at: str | None,
) -> list[dict[str, Any]]:
    """Adapt captured author-grid cards, preserving each full card as source data.

    A card is ``{primary_asin, title, links:[{url,text,label}], text, cover}``.
    The ASIN attribute is identity evidence even if its anchor was not captured.
    Explicit embedded-state product identifiers can also supply canonical URLs,
    labelled as derived rather than observed hyperlinks or published source URLs.
    Unknown/non-format product links do not inherit the card's work relationship.
    Foreign-market links are retained in the raw card but create no local listing.
    """
    checked = _amazon_url(source_url)
    author = _AUTHOR_PATH.search(urlsplit(checked[0]).path) if checked else None
    if not checked or not author:
        raise ValueError("source_url must be an Amazon author storefront URL.")
    if observed_at is not None and _stamp(observed_at) is None:
        raise ValueError("observed_at must be timezone-aware ISO 8601 or null.")
    if not isinstance(cards, list) or len(cards) > MAX_CARDS:
        raise ValueError(f"cards must be a list of at most {MAX_CARDS} captured cards.")
    source_url, market = checked
    author_id = author.group(1).upper()
    scope = f"{market}:author:{author_id}"
    output: list[dict[str, Any]] = []
    for card in _clone(cards):
        if not isinstance(card, dict):
            raise ValueError("Every captured card must be an object.")
        links = card.get("links", [])
        if not isinstance(links, list) or len(links) > MAX_CARD_LINKS:
            raise ValueError(f"Card links must be a list of at most {MAX_CARD_LINKS} links.")
        primary = _asin(card.get("primary_asin"))
        card_basis = card.get("relation_basis", "observed_author_grid")
        if not isinstance(card_basis, str) or card_basis not in _RELATION_BASES:
            raise ValueError("Card relation_basis must be a supported explicit relation basis.")
        products: dict[str, dict[str, Any]] = {}
        for link in links:
            if not isinstance(link, dict):
                raise ValueError("Every captured link must be an object.")
            product = _product_url(link.get("url"), source_url)
            if not product or product["marketplace"] != market:
                continue
            row = products.setdefault(product["asin"], {"product": product, "formats": [], "links": [], "series": False})
            row["links"].append(link)
            row["series"] = row["series"] or _series_link(link, product["observed_url"])
            fmt = _card_format(link.get("text")) or _card_format(link.get("label"))
            if fmt and fmt not in row["formats"]:
                row["formats"].append(fmt)
        if primary and primary not in products:
            products[primary] = {"product": None, "formats": [], "links": [], "series": False}
        primary_format = _card_format(card.get("format"))
        if primary and primary_format and primary_format not in products[primary]["formats"]:
            products[primary]["formats"].append(primary_format)
        for asin, data in products.items():
            # Prefer an actual published URL/href over a path generated from an ID.
            preferred = max(data["links"], key=lambda link: (
                link.get("url_basis") != "embedded_product_identifier", link.get("observed_hyperlink", True) is True,
            )) if data["links"] else None
            product = _product_url(preferred["url"], source_url) if preferred else None
            url_basis = preferred.get("url_basis", "observed_hyperlink") if preferred else None
            published_url = product["observed_url"] if product and url_basis != "embedded_product_identifier" else None
            observed_hyperlink = any(link.get("observed_hyperlink", True) is True for link in data["links"])
            kind = "series_container" if data["series"] else (
                "book_edition" if asin == primary or data["formats"] else "unknown_product"
            )
            related = kind == "book_edition" and primary is not None
            fmt = data["formats"][0] if len(data["formats"]) == 1 else None
            relation_basis = "embedded_media_matrix" if any(link.get("relation_basis") == "embedded_media_matrix" for link in data["links"]) else card_basis
            record: dict[str, Any] = {
                "record_kind": kind,
                "source_url": source_url,
                "observed_at": observed_at,
                "work": {"title": card.get("title") if kind == "book_edition" else None},
                "edition": {"asin": asin, "format": fmt},
                "listing": {
                    "marketplace": market, "canonical_url": product["canonical_url"] if product else None,
                    "canonical_url_basis": url_basis, "observed_url": published_url,
                    "observed_hyperlink": observed_hyperlink,
                },
                "work_relation": {"work_id": primary, "scope": scope, "basis": relation_basis, "source_url": source_url} if related else None,
                "author_identity": {
                    "status": "catalogue_attributed" if kind == "book_edition" else "unverified",
                    "author_id": author_id if kind == "book_edition" else None,
                    "basis": card_basis if kind == "book_edition" else "captured_card_link",
                    "independently_verified": False,
                },
                "provenance": {
                    "source_type": card.get("source_basis", "supplied_author_grid_card"), "source_url": source_url,
                    "observed_at": observed_at, "primary_asin": primary,
                    "product_link_evidence": data["links"],
                    "observed_hyperlinks": [link for link in data["links"] if link.get("observed_hyperlink", True) is True],
                    "observed_format_labels": data["formats"],
                    "cover_scope": "primary_card_only", "raw_card": card,
                },
            }
            if asin == primary and kind == "book_edition" and "cover" in card:
                record["edition"]["cover_url"] = card["cover"]
            output.append(record)
            if len(output) > MAX_OBSERVATIONS:
                raise ValueError("Captured cards exceed the observation limit; no data was truncated.")
    return output


def _identity(record: dict[str, Any], issues: list[str]) -> dict[str, str] | None:
    edition, listing = _dict(record.get("edition")), _dict(record.get("listing"))
    asin_values = [value for value in (record.get("asin"), edition.get("asin")) if value is not None]
    asins = {_asin(value) for value in asin_values}
    market_values = [value for value in (record.get("marketplace"), listing.get("marketplace")) if value is not None]
    markets = {_marketplace(value) if isinstance(value, str) else None for value in market_values}
    canonical = None
    for key, supplied in (("listing.canonical_url", listing.get("canonical_url")), ("canonical_url", record.get("canonical_url"))):
        if supplied is None:
            continue
        product = _product_url(supplied)
        if not product:
            issues.append(f"invalid_{key}")
            return None
        asins.add(product["asin"])
        markets.add(product["marketplace"])
        canonical = product["canonical_url"]
    source = _amazon_url(record.get("source_url"))
    if source:
        markets.add(source[1])
        product = _product_url(source[0])
        if product:
            asins.add(product["asin"])
            canonical = canonical or product["canonical_url"]
    if None in asins or None in markets or len(asins) != 1 or len(markets) != 1:
        issues.append("missing_invalid_or_conflicting_listing_identity")
        return None
    if record.get("identity_conflict") or record.get("status") in ("blocked", "error"):
        issues.append("source_identity_conflict_or_failed_observation")
        return None
    asin, market = next(iter(asins)), next(iter(markets))
    return {"asin": asin, "marketplace": market, "listing_key": f"{market}:{asin}", "canonical_url": canonical}


def _relation(record: dict[str, Any], issues: list[str]) -> dict[str, Any] | None:
    raw = record.get("work_relation")
    if raw is None:
        work_id = record.get("work_id") or _dict(record.get("work")).get("work_id")
        if work_id is None:
            return None
        raw = {"work_id": work_id, "basis": "caller_asserted", "scope": "caller", "source_url": record.get("source_url")}
    if not isinstance(raw, dict) or not _label(raw.get("work_id")) or not isinstance(raw.get("basis"), str) or raw["basis"] not in _RELATION_BASES:
        issues.append("invalid_or_unqualified_work_relation")
        return None
    scope = _label(raw.get("scope")) or "caller"
    work_id = raw["work_id"].strip()
    if len(scope) > 512 or len(work_id) > 512:
        issues.append("oversized_work_relation")
        return None
    result = dict(raw)
    result.update(work_id=work_id, scope=scope, work_key=_json([scope, work_id]))
    return result


def _author(record: dict[str, Any], issues: list[str]) -> dict[str, Any]:
    raw = dict(_dict(record.get("author_identity")))
    status = raw.get("status", "unverified")
    allowed = {"confirmed_byline", "public_embedded_byline", "catalogue_attributed", "unverified", "conflict"}
    if not isinstance(status, str) or status not in allowed:
        issues.append("unrecognized_author_identity_status")
        status = "unverified"
    author_id = _asin(raw.get("author_id"))
    if status in {"confirmed_byline", "public_embedded_byline", "catalogue_attributed"} and author_id is None:
        issues.append("author_identity_missing_valid_author_id")
        status = "unverified"
    if status == "confirmed_byline" and raw.get("basis") != "observed_product_byline":
        issues.append("author_confirmation_requires_product_byline_basis")
        status = "unverified"
    if status == "public_embedded_byline" and raw.get("basis") not in ("public_embedded_byline", "observed_public_embedded_byline"):
        issues.append("embedded_author_attribution_requires_embedded_byline_basis")
        status = "unverified"
    raw.update(status=status, author_id=author_id, independent_verification_by_inventory=False)
    return raw


def _data(record: dict[str, Any], identity: dict[str, str], issues: list[str]) -> dict[str, Any]:
    data = {key: dict(record[key]) for key in ("work", "edition", "listing") if isinstance(record.get(key), dict)}
    data.setdefault("edition", {})["asin"] = identity["asin"]
    data.setdefault("listing", {})["marketplace"] = identity["marketplace"]
    if identity["canonical_url"] is not None:
        data["listing"]["canonical_url"] = identity["canonical_url"]
    if "title" in record and "title" not in data.get("work", {}):
        data.setdefault("work", {})["title"] = record["title"]
    for field, kind in (("isbn_10", "ISBN-10"), ("isbn_13", "ISBN-13")):
        if field not in data["edition"] or data["edition"][field] is None:
            continue
        result = validate_isbn(data["edition"][field])
        if not result["valid"] or result["kind"] != kind:
            issues.append(f"invalid_edition.{field}")
            data["edition"][field] = None
        else:
            data["edition"][field] = result["normalized"]
    isbn10, isbn13 = data["edition"].get("isbn_10"), data["edition"].get("isbn_13")
    if isbn10 and isbn13 and validate_isbn(isbn10)["isbn_13"] != isbn13:
        issues.append("conflicting_isbn_10_and_isbn_13")
        data["edition"].update(isbn_10=None, isbn_13=None)
    if "ratings" in record:
        ratings = dict(_dict(record["ratings"]))
        for field, parser in (("average", _rating), ("rating_count", _count), ("review_count", _count)):
            if field not in ratings or ratings[field] is None:
                continue
            parsed = parser(ratings[field])
            if parsed is None:
                issues.append(f"invalid_ratings.{field}")
            ratings[field] = parsed
        if isinstance(ratings.get("bestRating"), bool) or isinstance(ratings.get("worstRating"), bool) or ratings.get("bestRating", 5) not in (5, "5", "5.0") or ratings.get("worstRating", 1) not in (0, 1, "0", "1"):
            issues.append("unsupported_rating_scale")
            ratings["average"] = None
        data["ratings"] = ratings if record["ratings"] is not None else None
    if "reviews" in record:
        if record["reviews"] is not None and not isinstance(record["reviews"], list):
            issues.append("invalid_reviews_list")
            data["reviews"] = None
        else:
            data["reviews"] = record["reviews"]
    return data


def _observation(record: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    identity = _identity(record, issues)
    kind = record.get("record_kind", "unknown_product")
    if not isinstance(kind, str) or kind not in _KINDS:
        kind = "unknown_product"
        issues.append("unrecognized_record_kind")
    at = record.get("observed_at", _dict(record.get("provenance")).get("observed_at"))
    if at is not None and _stamp(at) is None:
        issues.append("invalid_or_timezone_missing_observed_at")
    relation = _relation(record, issues)
    author = _author(record, issues)
    data = _data(record, identity, issues) if identity else None
    return {
        "observation_id": _hash(record), "record": record,
        "accepted": identity is not None, "identity": identity,
        "record_kind": kind, "source_url": record.get("source_url"), "observed_at": at,
        "work_relation": relation, "author_identity": author, "data": data, "issues": issues,
    }


def _flatten(data: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for section in ("work", "edition", "listing"):
        for field, value in data.get(section, {}).items():
            fields[f"{section}.{field}"] = value
    for section in ("ratings", "reviews"):
        if section in data:
            fields[section] = data[section]
    return fields


def _get(data: dict[str, Any], dotted: str) -> Any:
    section, field = dotted.split(".", 1)
    return _dict(data.get(section)).get(field)


def _listing_projection(rows: list[dict[str, Any]]) -> dict[str, Any]:
    rows = sorted(rows, key=_order)
    identity = rows[0]["identity"]
    fields: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    alternatives: dict[str, dict[str, Any]] = defaultdict(dict)
    for row in rows:
        for field, value in _flatten(row["data"]).items():
            fields[field] = value
            provenance[field] = {key: row[key] for key in ("observation_id", "source_url", "observed_at")}
            if value is not None:
                entry = alternatives[field].setdefault(_json(value), {"value": value, "observation_ids": []})
                entry["observation_ids"].append(row["observation_id"])
    snapshot: dict[str, Any] = {"work": {}, "edition": {}, "listing": {}, "ratings": None, "reviews": None}
    for field, value in fields.items():
        if field in {"ratings", "reviews"}:
            snapshot[field] = value
        else:
            section, leaf = field.split(".", 1)
            snapshot[section][leaf] = value
    kinds = {row["record_kind"] for row in rows} - {"unknown_product"}
    kind = next(iter(kinds)) if len(kinds) == 1 else "classification_conflict" if kinds else "unknown_product"
    authors = [row["author_identity"] for row in rows]
    author_ids = sorted({author["author_id"] for author in authors if author.get("author_id")})
    statuses = {author["status"] for author in authors}
    status = "conflict" if len(author_ids) > 1 or "conflict" in statuses else (
        "confirmed_byline" if "confirmed_byline" in statuses else "public_embedded_byline" if "public_embedded_byline" in statuses else "catalogue_attributed" if "catalogue_attributed" in statuses else "unverified"
    )
    relations = []
    for row in rows:
        if row["work_relation"] and row["record_kind"] == "book_edition":
            relations.append({**row["work_relation"], "observation_id": row["observation_id"]})
    work_keys = sorted({relation["work_key"] for relation in relations})
    missing = [field for field in _MISSING_FIELDS if _get(snapshot, field) in (None, "", [])]
    if not snapshot["edition"].get("isbn_10") and not snapshot["edition"].get("isbn_13"):
        missing.append("edition.isbn_if_assigned")
    return {
        **{key: identity[key] for key in ("listing_key", "asin", "marketplace")},
        "record_kind": kind, "snapshot": snapshot,
        "observation_ids": [row["observation_id"] for row in rows],
        "source_urls": sorted({row["source_url"] for row in rows if isinstance(row["source_url"], str)}),
        "latest_observed_at": rows[-1]["observed_at"] if _stamp(rows[-1]["observed_at"]) else None,
        "author_identity": {"status": status, "author_ids": author_ids, "independent_verification_by_inventory": False},
        "work_keys": work_keys, "work_relations": relations,
        "work_relation_conflict": len(work_keys) > 1,
        "field_provenance": provenance,
        "conflicts": [{"field": field, "values": list(values.values())} for field, values in sorted(alternatives.items()) if len(values) > 1],
        "missing_metadata": missing,
        "issues": sorted({issue for row in rows for issue in row["issues"]}),
    }


def _work_projections(listings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for listing in listings:
        # Conflicting relationships are retained on the listing, not used to join groups.
        if listing["record_kind"] != "book_edition" or listing["work_relation_conflict"]:
            continue
        for relation in listing["work_relations"]:
            if listing["author_identity"]["status"] == "conflict" and re.search(r"(?:^|:)author:[A-Z0-9]{10}$", relation["scope"], re.I):
                # A retained old card remains evidence, but cannot keep a now
                # contradictory listing inside this author's projected works.
                continue
            group = groups.setdefault(relation["work_key"], {
                "work_key": relation["work_key"], "work_id": relation["work_id"], "scope": relation["scope"],
                "relation_bases": set(), "listing_keys": set(), "asin_identifiers": set(),
                "marketplaces": set(), "title_variants": set(), "formats": set(),
                "observation_ids": set(), "author_confirmed_listing_keys": set(), "author_embedded_byline_listing_keys": set(),
            })
            group["relation_bases"].add(relation["basis"])
            group["listing_keys"].add(listing["listing_key"])
            group["asin_identifiers"].add(listing["asin"])
            group["marketplaces"].add(listing["marketplace"])
            group["observation_ids"].add(relation["observation_id"])
            for field, target in (("work.title", "title_variants"), ("edition.format", "formats")):
                value = _get(listing["snapshot"], field)
                if isinstance(value, str) and value:
                    group[target].add(value)
            if listing["author_identity"]["status"] == "confirmed_byline":
                group["author_confirmed_listing_keys"].add(listing["listing_key"])
            if listing["author_identity"]["status"] == "public_embedded_byline":
                group["author_embedded_byline_listing_keys"].add(listing["listing_key"])
    return [{key: sorted(value) if isinstance(value, set) else value for key, value in group.items()} for _, group in sorted(groups.items())]


def _coverage(baseline: dict[str, Any] | None, listings: list[dict[str, Any]], works: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "catalogue_complete_verified": False, "all_formats_verified": False,
        "reason": "A supplied baseline or displayed count can measure observed coverage, but cannot verify the entire bibliography, all formats, or current availability.",
        "provided_baseline": None,
    }
    if baseline is None:
        return result
    if not isinstance(baseline, dict):
        raise ValueError("baseline must be an object or null.")
    market = baseline.get("marketplace")
    if market is not None:
        market = _marketplace(market) if isinstance(market, str) else None
        if market is None:
            raise ValueError("baseline.marketplace must be a supported Amazon marketplace.")
    expected = baseline.get("expected_asins")
    if expected is not None and (not isinstance(expected, list) or any(_asin(value) is None for value in expected) or market is None):
        raise ValueError("baseline.expected_asins requires valid ASINs and an explicit marketplace.")
    expected = sorted({_asin(value) for value in expected}) if expected is not None else None
    expected_work_ids = baseline.get("expected_work_ids")
    scope = _label(baseline.get("work_scope"))
    if expected_work_ids is not None and (not isinstance(expected_work_ids, list) or any(not _label(value) for value in expected_work_ids) or scope is None):
        raise ValueError("baseline.expected_work_ids requires nonempty strings and an explicit work_scope.")
    expected_work_ids = sorted({value.strip() for value in expected_work_ids}) if expected_work_ids is not None else None
    displayed = baseline.get("displayed_title_count")
    if displayed is not None and (isinstance(displayed, bool) or not isinstance(displayed, int) or not 0 <= displayed <= 2**53 - 1):
        raise ValueError("baseline.displayed_title_count must be a nonnegative integer.")
    books = [row for row in listings if row["record_kind"] == "book_edition" and row["marketplace"] == market]
    observed = {row["asin"] for row in books}
    nonbooks = {row["asin"] for row in listings if row["record_kind"] != "book_edition" and row["marketplace"] == market}
    confirmed = {row["asin"] for row in books if row["author_identity"]["status"] == "confirmed_byline"}
    comparable_works = [row for row in works if (scope is None or row["scope"] == scope) and (market is None or market in row["marketplaces"])]
    observed_work_ids = {row["work_id"] for row in comparable_works}
    matched = sorted(set(expected) & observed) if expected is not None else None
    matched_works = sorted(set(expected_work_ids) & observed_work_ids) if expected_work_ids is not None else None
    count_comparable = scope is not None and market is not None
    result["provided_baseline"] = {
        "source": baseline, "marketplace": market, "work_scope": scope,
        "expected_asins": expected, "observed_expected_book_asins": matched,
        "missing_expected_book_asins": sorted(set(expected) - observed) if expected is not None else None,
        "expected_asins_seen_only_as_nonbook_or_unknown": sorted(set(expected) & nonbooks - observed) if expected is not None else None,
        "author_confirmed_expected_asins": sorted(set(expected) & confirmed) if expected is not None else None,
        "unexpected_book_asins": sorted(observed - set(expected)) if expected is not None else None,
        "observed_asin_fraction": len(matched) / len(expected) if expected else None,
        "expected_work_ids": expected_work_ids, "observed_expected_work_ids": matched_works,
        "missing_expected_work_ids": sorted(set(expected_work_ids) - observed_work_ids) if expected_work_ids is not None else None,
        "observed_work_fraction": len(matched_works) / len(expected_work_ids) if expected_work_ids else None,
        "displayed_title_count": displayed,
        "observed_work_groups_in_scope": len(comparable_works) if count_comparable else None,
        "displayed_count_difference": displayed - len(comparable_works) if displayed is not None and count_comparable else None,
        "displayed_count_matched": displayed == len(comparable_works) if displayed is not None and count_comparable else None,
        "count_match_proves_membership": False,
    }
    return result


def _validate_inventory(inventory: Any) -> None:
    if not isinstance(inventory, dict) or inventory.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported or missing inventory schema_version.")
    payload = {key: value for key, value in inventory.items() if key != "revision"}
    if inventory.get("revision") != _hash(payload):
        raise ValueError("Inventory integrity checksum does not match its contents.")
    observations = inventory.get("observations")
    if not isinstance(observations, list) or len(observations) > MAX_OBSERVATIONS:
        raise ValueError("Invalid inventory observations.")
    for row in observations:
        if not isinstance(row, dict) or not isinstance(row.get("record"), dict) or row.get("observation_id") != _hash(row["record"]):
            raise ValueError("Inventory observation integrity does not match its contents.")


def reconcile_inventory(
    records: list[dict[str, Any]], *, previous: dict[str, Any] | None = None,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge observations and rebuild a deterministic evidence-aware inventory.

    Exact duplicate records are idempotent. Changed fields, timestamps, and source
    locations are new observations. Missing entries in a later run are never
    silently deleted. Explicit identity contradictions are retained as rejected
    observations, outside listing/work counts. The optional reference baseline
    supports ``marketplace``, ``expected_asins``, ``expected_work_ids``,
    ``work_scope``, and ``displayed_title_count`` plus arbitrary provenance fields.
    """
    if not isinstance(records, list) or len(records) > MAX_OBSERVATIONS or any(not isinstance(row, dict) for row in records):
        raise ValueError(f"records must be a list of at most {MAX_OBSERVATIONS} objects.")
    if previous is not None:
        _validate_inventory(previous)
    originals = _clone({row["observation_id"]: row["record"] for row in previous["observations"]}) if previous else {}
    for record in _clone(records):
        originals[_hash(record)] = record
    if len(originals) > MAX_OBSERVATIONS:
        raise ValueError("Merged inventory exceeds the observation limit; no data was truncated.")
    prior_baseline = _dict(previous.get("coverage")).get("provided_baseline") if previous else None
    if baseline is None and prior_baseline:
        baseline = prior_baseline["source"]
    baseline = _clone(baseline)
    observations = [_observation(record) for _, record in sorted(originals.items())]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in observations:
        if row["accepted"]:
            grouped[row["identity"]["listing_key"]].append(row)
    listings = [_listing_projection(rows) for _, rows in sorted(grouped.items())]
    works = _work_projections(listings)
    grouped_listing_keys = {key for work in works for key in work["listing_keys"]}
    books = [row for row in listings if row["record_kind"] == "book_edition"]
    coverage = _coverage(baseline, listings, works)
    unchanged = previous is not None and set(originals) == {row["observation_id"] for row in previous["observations"]} and coverage == previous["coverage"]
    now = _now()
    result = {
        "schema_version": SCHEMA_VERSION,
        "created_at": previous["created_at"] if previous else now,
        "updated_at": previous["updated_at"] if unchanged else now,
        "observations": observations, "listings": listings, "works": works,
        "counts": {
            "source_observations": len(observations),
            "accepted_observations": sum(row["accepted"] for row in observations),
            "rejected_observations": sum(not row["accepted"] for row in observations),
            "unique_marketplace_listings": len(listings),
            "unique_asin_identifiers": len({row["asin"] for row in listings}),
            "book_edition_listings": len(books),
            "unique_book_asin_identifiers": len({row["asin"] for row in books}),
            "series_container_listings": sum(row["record_kind"] == "series_container" for row in listings),
            "unknown_product_listings": sum(row["record_kind"] == "unknown_product" for row in listings),
            "other_product_listings": sum(row["record_kind"] == "other_product" for row in listings),
            "classification_conflict_listings": sum(row["record_kind"] == "classification_conflict" for row in listings),
            "observed_asserted_work_groups": len(works),
            "book_listings_without_work_group": sum(row["listing_key"] not in grouped_listing_keys for row in books),
            "conflicting_work_relation_listings": sum(row["work_relation_conflict"] for row in listings),
            "author_byline_confirmed_book_listings": sum(row["author_identity"]["status"] == "confirmed_byline" for row in books),
            "author_public_embedded_byline_book_listings": sum(row["author_identity"]["status"] == "public_embedded_byline" for row in books),
            "author_identity_conflict_book_listings": sum(row["author_identity"]["status"] == "conflict" for row in books),
            "author_catalogue_attributed_book_listings": sum(row["author_identity"]["status"] == "catalogue_attributed" for row in books),
            "book_listings_with_missing_metadata": sum(bool(row["missing_metadata"]) for row in books),
        },
        "coverage": coverage,
        "reconciliation": {
            "listing_identity": "marketplace_and_asin", "work_grouping": "explicit_source_relationships_only",
            "merge_by_title": False, "ratings_summed": False, "ratings_snapshot_mixed": False,
            "null_policy": "Latest explicitly provided null remains unknown; absent fields preserve earlier evidence with its own provenance.",
            "recency_policy": "Timezone-aware source timestamps, then observation hash for deterministic ties; undated evidence cannot displace dated evidence.",
            "conflicts": "Distinct observed non-null values are retained; differences may represent revisions or changes over time, not necessarily errors.",
        },
    }
    result["revision"] = _hash(result)
    _clone(result)  # Enforce the durable size bound before returning an unwritable object.
    return result


def load_checkpoint(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read and validate a local JSON checkpoint, without following remote URLs."""
    with Path(path).open("rb") as handle:
        raw = handle.read(MAX_CHECKPOINT_BYTES + 1)
    if len(raw) > MAX_CHECKPOINT_BYTES:
        raise ValueError("Checkpoint exceeds the supported size limit.")
    try:
        result = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"Invalid JSON constant {value}")))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Checkpoint is not valid JSON.") from exc
    _validate_inventory(result)
    return result


def _atomic_write(path: Path, data: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def save_checkpoint(
    inventory: dict[str, Any], path: str | os.PathLike[str], *, expected_revision: str | None = None,
) -> str:
    """Create a checkpoint, or update one only when its revision matches.

    With no expected revision, a different existing checkpoint is never replaced.
    Saving an identical checkpoint is idempotent. A lock is never removed merely
    because it looks old; interrupted writers require deliberate lock recovery.
    """
    _validate_inventory(inventory)
    raw = (_json(inventory) + "\n").encode("utf-8")
    if len(raw) > MAX_CHECKPOINT_BYTES:
        raise ValueError("Checkpoint exceeds the supported size limit.")
    target = Path(path).expanduser().absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_name(target.name + ".lock")
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise CheckpointConflict("Another writer owns the checkpoint lock; no data was replaced.") from exc
    try:
        os.close(descriptor)
        if target.is_symlink():
            raise ValueError("Checkpoint destination must not be a symbolic link.")
        current = load_checkpoint(target) if target.exists() else None
        if current and current["revision"] == inventory["revision"]:
            return str(target)
        if (current and current["revision"] != expected_revision) or (current is None and expected_revision is not None):
            raise CheckpointConflict("Checkpoint revision changed or an unexpected file exists; reload and reconcile before saving.")
        _atomic_write(target, raw)
        return str(target)
    finally:
        lock.unlink()


def _cell(value: Any) -> str:
    if value is None:
        return ""
    value = _json(value) if isinstance(value, (dict, list)) else str(value)
    # Spreadsheet programs can evaluate cells even in quoted CSV. JSON remains exact.
    if value.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def _csv_bytes(headers: list[str], rows: list[dict[str, Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows({key: _cell(row.get(key)) for key in headers} for row in rows)
    return stream.getvalue().encode("utf-8")


def export_inventory(
    inventory: dict[str, Any], directory: str | os.PathLike[str], *, prefix: str = "catalogue",
) -> dict[str, str]:
    """Export full JSON plus listing, work, and original-observation CSV snapshots.

    Blank CSV cells mean unknown/null, not zero. Reviews are only the explicitly
    supplied visible subset; no full review corpus is implied. Formula-leading
    strings are escaped in CSV while original JSON remains unchanged. The manifest
    is written last with file hashes/revision so a consumer can detect an interrupted
    multi-file export. A subsequent export to the same prefix replaces its files.
    """
    _validate_inventory(inventory)
    if not isinstance(prefix, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", prefix) is None:
        raise ValueError("Export prefix must be 1–80 letters, digits, underscores, or hyphens, starting with a letter or digit.")
    destination = Path(directory).expanduser().absolute()
    destination.mkdir(parents=True, exist_ok=True)
    listing_rows = []
    for listing in inventory["listings"]:
        snapshot = listing["snapshot"]
        row = {key: listing[key] for key in ("listing_key", "asin", "marketplace", "record_kind", "work_keys", "latest_observed_at", "source_urls", "observation_ids", "missing_metadata", "field_provenance", "conflicts")}
        row["work_ids"] = sorted({relation["work_id"] for relation in listing["work_relations"]})
        row["author_identity_status"] = listing["author_identity"]["status"]
        row["author_ids"] = listing["author_identity"]["author_ids"]
        for field in (
            "work.title", "work.subtitle", "work.authors", "work.description", "work.language",
            "edition.format", "edition.isbn_10", "edition.isbn_13", "edition.publication_date", "edition.publisher", "edition.page_count", "edition.cover_url",
            "listing.canonical_url", "listing.availability", "listing.price", "listing.currency",
            "ratings.average", "ratings.rating_count", "ratings.review_count", "ratings.scope", "ratings.shared_group_id", "ratings.star_distribution",
        ):
            row[field] = _get(snapshot, field)
        reviews = snapshot["reviews"]
        row["visible_reviews_count"] = len(reviews) if isinstance(reviews, list) else None
        row["review_source_urls"] = [review.get("source_url") for review in reviews if isinstance(review, dict) and review.get("source_url")] if isinstance(reviews, list) else None
        row["visible_reviews_json"] = reviews
        row["snapshot_json"] = snapshot
        listing_rows.append(row)
    listing_headers = list(listing_rows[0]) if listing_rows else [
        "listing_key", "asin", "marketplace", "record_kind", "work_ids", "work.title", "edition.format",
        "edition.isbn_10", "edition.isbn_13", "work.description", "ratings.average", "ratings.rating_count", "ratings.review_count",
    ]
    observation_rows = [{
        **{key: row[key] for key in ("observation_id", "accepted", "source_url", "observed_at", "issues")},
        "listing_key": row["identity"]["listing_key"] if row["identity"] else None,
        "record_json": row["record"],
    } for row in inventory["observations"]]
    work_headers = ["work_key", "work_id", "scope", "relation_bases", "listing_keys", "asin_identifiers", "marketplaces", "title_variants", "formats", "observation_ids", "author_confirmed_listing_keys", "author_embedded_byline_listing_keys"]
    files = {
        "json": (f"{prefix}.json", (_json(inventory) + "\n").encode("utf-8")),
        "listings_csv": (f"{prefix}_listings.csv", _csv_bytes(listing_headers, listing_rows)),
        "works_csv": (f"{prefix}_works.csv", _csv_bytes(work_headers, inventory["works"])),
        "observations_csv": (f"{prefix}_observations.csv", _csv_bytes(["observation_id", "accepted", "listing_key", "source_url", "observed_at", "issues", "record_json"], observation_rows)),
    }
    manifest = {
        "schema_version": SCHEMA_VERSION, "inventory_revision": inventory["revision"],
        "exported_at": _now(), "catalogue_complete_verified": False,
        "csv_null_value": "empty cell", "csv_formula_strings_escaped": True,
        "files": {key: {"name": name, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)} for key, (name, raw) in files.items()},
    }
    paths = {}
    for key, (name, raw) in files.items():
        target = destination / name
        _atomic_write(target, raw)
        paths[key] = str(target)
    manifest_path = destination / f"{prefix}_manifest.json"
    _atomic_write(manifest_path, (_json(manifest) + "\n").encode("utf-8"))
    paths["manifest"] = str(manifest_path)
    return paths
