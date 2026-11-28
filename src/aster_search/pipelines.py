"""Convert retrieval evidence into sparse, identity-checked inventory observations."""

from __future__ import annotations

from typing import Any

from .author_state import _source_identity
from .books import _asin, _marketplace, _product_url
from .inventory import MAX_OBSERVATIONS, observations_from_author_cards

_CARD_FIELDS = frozenset(
    {
        "primary_asin",
        "title",
        "format",
        "links",
        "cover",
        "text",
        "source_basis",
        "relation_basis",
        "author_identity",
        "source_url",
        "source_urls",
        "title_source",
        "first_seen_action",
        "last_seen_action",
        "observed_in_allbooks",
        "author_association",
    }
)
_LINK_FIELDS = frozenset(
    {
        "url",
        "text",
        "label",
        "canonical_url",
        "url_basis",
        "observed_hyperlink",
        "observed_product_identifier",
        "relation_basis",
    }
)


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _objects(value: Any, label: str) -> list[dict]:
    if value is None:
        return []
    if (
        not isinstance(value, list)
        or len(value) > MAX_OBSERVATIONS
        or any(not isinstance(item, dict) for item in value)
    ):
        raise ValueError(f"{label} must be a bounded list of objects.")
    return value


def _source(value: Any, expected: tuple[str, str, str] | None = None) -> tuple[str, str, str]:
    identity = _source_identity(value)
    if identity is None or (expected is not None and identity[1:] != expected[1:]):
        raise ValueError("Author source URLs must agree on the same author and marketplace.")
    return identity


def _claims(value: dict, expected: tuple[str, str, str]) -> None:
    for key in ("author_id", "amazon_author_id"):
        if value.get(key) is not None and _asin(value[key]) != expected[2]:
            raise ValueError("Author identity contradicts the source URL.")
    if value.get("marketplace") is not None and (
        not isinstance(value["marketplace"], str)
        or _marketplace(value["marketplace"]) != expected[1]
    ):
        raise ValueError("Marketplace identity contradicts the source URL.")


def _container_source(
    value: dict,
    expected: tuple[str, str, str],
    fallback: str,
) -> str:
    _claims(value, expected)
    observed = fallback
    for key in ("requested_url", "source_url", "final_url"):
        if value.get(key) is not None:
            observed = _source(value[key], expected)[0]
    return observed


def _known(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _sparse(record: dict) -> dict:
    """Parser nulls mean unavailable, not an instruction to erase an older value."""
    result = dict(record)
    for section in ("work", "edition", "listing", "ratings"):
        if section in result:
            value = result[section]
            if isinstance(value, dict):
                value = {key: item for key, item in value.items() if _known(item)}
            if _known(value):
                result[section] = value
            else:
                result.pop(section)
    if "reviews" in result and not _known(result["reviews"]):
        result.pop("reviews")
    return result


def _checked_product(value: Any, market: str, asin: str | None = None) -> dict | None:
    if value is None:
        return None
    product = _product_url(value)
    if not product or product["marketplace"] != market or (asin and product["asin"] != asin):
        raise ValueError("Product URL contradicts its ASIN or source marketplace.")
    return product


def _relation(value: Any, expected: tuple[str, str, str]) -> dict | None:
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or value.get("scope") != f"{expected[1]}:author:{expected[2]}"
        or _asin(value.get("work_id")) is None
    ):
        raise ValueError("Work relation must retain the source author's explicit scope.")
    result = dict(value)
    if value.get("source_url") is not None:
        result["source_url"] = _source(value["source_url"], expected)[0]
    return result


def _author_ids(rows: list[dict]) -> list[str]:
    result = set()
    for row in rows:
        if value := _asin(row.get("author_id")):
            result.add(value)
        for link in row.get("links", []) if isinstance(row.get("links"), list) else []:
            if isinstance(link, dict) and (value := _asin(link.get("author_id"))):
                result.add(value)
    return sorted(result)


def _embedded_author(product: dict, author_id: str) -> dict:
    match = _dict(product.get("author_match"))
    status = match.get("status") if isinstance(match.get("status"), str) else None
    byline = _objects(product.get("byline"), "Embedded byline")
    ids = _author_ids(byline)
    conflict = status in {
        "different_embedded_author_id",
        "conflicting_embedded_author_id",
    } or any(row.get("identity_conflict") is True for row in byline)
    conflict = conflict or bool(ids and author_id not in ids)
    matched = not conflict and status == "matched_embedded_author_id" and author_id in ids
    return {
        "status": "conflict" if conflict else "public_embedded_byline" if matched else "unverified",
        "author_id": author_id if matched or conflict else None,
        "basis": "public_embedded_byline",
        "observed_author_ids": ids,
        "source_match_status": match.get("status")
        if isinstance(match.get("status"), str)
        else None,
        "independently_verified": False,
    }


def _metadata_author(match: Any, author_id: str) -> dict:
    match = _dict(match)
    status = match.get("status") if isinstance(match.get("status"), str) else None
    evidence = _objects(match.get("evidence"), "Product byline evidence")
    ids = _author_ids(evidence)
    conflict = status in {
        "different_public_author_id",
        "conflicting_public_author_id",
    } or bool(ids and author_id not in ids)
    confirmed = (
        not conflict
        and match.get("confirmed") is True
        and (status == "matched_public_author_id" and author_id in ids)
    )
    return {
        "status": "conflict" if conflict else "confirmed_byline" if confirmed else "unverified",
        "author_id": author_id if confirmed or conflict else None,
        "basis": "observed_product_byline",
        "observed_author_ids": ids,
        "source_match_status": match.get("status")
        if isinstance(match.get("status"), str)
        else None,
        "independently_verified": False,
    }


def _card_records(cards: Any, source: str, at: Any, expected: tuple[str, str, str]) -> list[dict]:
    output = []
    for card in _objects(cards, "Author cards"):
        observed = _container_source(card, expected, source)
        _claims(_dict(card.get("author_identity")), expected)
        if card.get("source_urls") is not None:
            sources = card["source_urls"]
            if not isinstance(sources, list) or len(sources) > 20:
                raise ValueError("Card source_urls must be a bounded list.")
            for url in sources:
                _source(url, expected)
        safe = {key: value for key, value in card.items() if key in _CARD_FIELDS}
        safe["source_url"] = observed
        safe["source_urls"] = [
            _source(url, expected)[0] for url in card.get("source_urls") or [observed]
        ]
        safe["links"] = [
            {key: value for key, value in link.items() if key in _LINK_FIELDS}
            for link in _objects(card.get("links"), "Card links")
        ]
        rows = observations_from_author_cards([safe], observed, at)
        if _dict(card.get("author_identity")).get("status") == "conflict":
            for row in rows:
                row["author_identity"] = {
                    "status": "conflict",
                    "author_id": expected[2],
                    "basis": "supplied_card_identity_conflict",
                    "independently_verified": False,
                }
                row.pop("work_relation", None)
        output.extend(_sparse(row) for row in rows)
        if len(output) > MAX_OBSERVATIONS:
            raise ValueError("Author observations exceed the inventory budget.")
    return output


def observations_from_author_result(result: dict) -> list[dict]:
    """Preserve observed sources and conflicts; reject cross-author/market merges."""
    if not isinstance(result, dict):
        raise ValueError("An author retrieval result must be an object.")
    identity = _source(result.get("source_url") or result.get("final_url"))
    source = _container_source(result, identity, identity[0])
    _claims(_dict(result.get("author")), identity)
    at = result.get("retrieved_at") or result.get("finished_at")
    market, author_id = identity[1:]
    records = []

    def add(row: dict) -> None:
        if len(records) >= MAX_OBSERVATIONS:
            raise ValueError("Author observations exceed the inventory budget.")
        records.append(_sparse(row))

    profile = result.get("author_catalogue")
    if profile is not None and not isinstance(profile, dict):
        raise ValueError("Author catalogue evidence must be an object.")
    profile = profile or {}
    profile_source = _container_source(profile, identity, source)
    cards = result.get("author_cards") or profile.get("cards", [])
    for row in _card_records(cards, profile_source, at, identity):
        add(row)

    states = list(_objects(result.get("author_states"), "Author states"))
    if result.get("author_state") is not None:
        if not isinstance(result["author_state"], dict):
            raise ValueError("Author state must be an object.")
        states.append(result["author_state"])
    for state in states:
        state_source = _container_source(state, identity, source)
        if state.get("status") is not None and (
            not isinstance(state["status"], str) or state["status"] not in {"ok", "partial"}
        ):
            continue
        state_at = state.get("retrieved_at") or at
        products = {}
        for product in _objects(state.get("products"), "State products"):
            asin = _asin(product.get("asin"))
            if asin is None:
                raise ValueError("State products must have valid ASINs.")
            _checked_product(product.get("canonical_url"), market, asin)
            if asin in products and products[asin] != product:
                raise ValueError("State contains contradictory duplicate product records.")
            products[asin] = product
        authors = {asin: _embedded_author(product, author_id) for asin, product in products.items()}
        for row in _card_records(state.get("cards"), state_source, state_at, identity):
            asin = row["edition"]["asin"]
            if authors.get(asin, {}).get("status") == "conflict":
                row["author_identity"] = authors[asin]
                row.pop("work_relation", None)
            add(row)
        listed = state.get("listed_primary_asins", [])
        if not isinstance(listed, list) or len(listed) > MAX_OBSERVATIONS:
            raise ValueError("Listed ASINs must be a bounded list.")
        for value in dict.fromkeys(item for item in listed if isinstance(item, str)):
            asin = _asin(value)
            if asin is None:
                continue
            author = authors.get(asin, {})
            add(
                {
                    "record_kind": "unknown_product",
                    "source_url": state_source,
                    "observed_at": state_at,
                    "edition": {"asin": asin},
                    "listing": {
                        "marketplace": market,
                        "canonical_url": f"https://www.{market}/dp/{asin}",
                    },
                    "author_identity": author
                    if author.get("status") == "conflict"
                    else {
                        "status": "catalogue_attributed",
                        "author_id": author_id,
                        "basis": "public_author_state_asin_list",
                        "independently_verified": False,
                    },
                    "provenance": {
                        "source_type": "public_author_state_asin_list",
                        "canonical_url_basis": "embedded_asin",
                        "observed_hyperlink": False,
                    },
                }
            )
        for asin, product in products.items():
            byline = _objects(product.get("byline"), "Embedded byline")
            add(
                {
                    "record_kind": "book_edition",
                    "source_url": state_source,
                    "observed_at": state_at,
                    "work": {
                        "title": product.get("title"),
                        "authors": [
                            row["name"]
                            for row in byline
                            if isinstance(row.get("name"), str) and row["name"]
                        ],
                    },
                    "edition": {
                        "asin": asin,
                        "format": product.get("format"),
                        "cover_url": product.get("cover_url"),
                    },
                    "listing": {
                        "marketplace": market,
                        "canonical_url": product.get("canonical_url"),
                    },
                    "author_identity": authors[asin],
                    "provenance": {
                        "source_type": "public_embedded_state",
                        "canonical_url_basis": product.get("canonical_url_basis"),
                        "observed_hyperlink": False,
                        "author_match_status": authors[asin]["source_match_status"],
                    },
                }
            )

    for item in _objects(result.get("items"), "Catalogue items"):
        asin = _asin(item.get("asin"))
        product = _checked_product(item.get("canonical_url"), market, asin)
        if item.get("marketplace") is not None and item["marketplace"] != market:
            raise ValueError("Catalogue item belongs to a different marketplace.")
        relation = _relation(item.get("work_relation"), identity)
        supplied = item.get("catalogue_observation")
        if supplied is not None:
            if not isinstance(supplied, dict):
                raise ValueError("Catalogue observation must be an object.")
            row = dict(supplied)
            row["source_url"] = _source(row.get("source_url"), identity)[0]
            _claims(_dict(row.get("author_identity")), identity)
            row["work_relation"] = _relation(row.get("work_relation"), identity)
            _checked_product(_dict(row.get("listing")).get("canonical_url"), market, asin)
            if asin and _asin(_dict(row.get("edition")).get("asin")) != asin:
                raise ValueError("Catalogue observation contradicts its item ASIN.")
            add(row)
        metadata = item.get("metadata")
        if (
            not isinstance(metadata, dict)
            or not isinstance(metadata.get("status"), str)
            or metadata["status"] not in {"ok", "partial"}
        ):
            continue
        if product is None:
            raise ValueError("Fetched product metadata requires an observed product URL.")
        metadata_asin = _asin(_dict(metadata.get("edition")).get("asin"))
        if metadata_asin is not None and metadata_asin != product["asin"]:
            raise ValueError("Fetched metadata contradicts its product URL.")
        _checked_product(
            _dict(metadata.get("listing")).get("canonical_url"), market, product["asin"]
        )
        author = _metadata_author(item.get("author_match"), author_id)
        record = {
            key: metadata[key]
            for key in ("work", "edition", "listing", "ratings", "reviews")
            if key in metadata
        }
        record.update(
            record_kind="book_edition",
            source_url=product["canonical_url"],
            observed_at=metadata.get("observed_at") or at,
            author_identity=author,
            provenance={
                "source_type": "product_metadata_enrichment",
                "author_match_status": author["source_match_status"],
            },
        )
        if metadata.get("identity_conflict") or item.get("candidate_status") == "identity_conflict":
            record["identity_conflict"] = True
        if relation is not None and author["status"] != "conflict":
            record["work_relation"] = relation
        add(record)
    conflicting_asins = {
        _dict(row.get("edition")).get("asin")
        for row in records
        if _dict(row.get("author_identity")).get("status") == "conflict"
    }
    for row in records:
        if _dict(row.get("edition")).get("asin") in conflicting_asins and row.get("work_relation"):
            # Preserve disputed source relationships without using them to group
            # books after another observation contradicts their author identity.
            row["provenance"] = {
                **_dict(row.get("provenance")),
                "disputed_work_relation": row.pop("work_relation"),
                "relation_omitted_reason": "conflicting_author_evidence",
            }
    return records
