"""Synthetic book-store choices exercise evidence, freshness and user preferences."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from aster_search.books import AMAZON_MARKETPLACES
from aster_search.marketplaces import COUNTRY_MARKETPLACES, recommend_bookstores

NOW = "2026-01-03T12:00:00Z"
RECENT = "2026-01-03T11:00:00Z"
OLD = "2026-01-01T11:00:00Z"
A, B, C = "B0TEST0001", "B0TEST0002", "B0TEST0003"


def offer(asin=A, market="amazon.com", fmt="Paperback", at=RECENT, stock="in_stock", kind="product_page"):
    url = f"https://www.{market}/dp/{asin}"
    return {
        "asin": asin, "marketplace": market, "canonical_url": url,
        "format": fmt, "availability": stock, "observed_at": at,
        "evidence": {"kind": kind, "source_url": url, "observed_asin": asin, "listing_exists": True},
    }


def option(result, market="amazon.com", asin=A):
    return next(row for row in result["options"] if row["marketplace"] == market and row["asin"] == asin)


def test_country_store_precedes_format_and_every_format_remains_a_choice():
    rows = [offer(A, "amazon.com", "Kindle"), offer(B, "amazon.com.tr", "Paperback"), offer(C, "amazon.com.tr", "Hardcover")]
    result = recommend_bookstores(rows, country_code="TR", preferred_format="Kindle Edition", now=NOW)
    assert result["recommendation"]["marketplace"] == "amazon.com.tr"
    assert len(result["options"]) == 3
    turkish = next(store for store in result["stores"] if store["marketplace"] == "amazon.com.tr")
    assert turkish["observed_formats"] == ["Hardcover", "Paperback"]
    assert option(result, "amazon.com", A)["preferred_format_match"] is True
    assert result["routing"] == {"automatic_redirect": False, "user_may_choose_any_option": True, "user_choice_overrides_geolocation": True}


def test_format_preference_orders_options_within_a_matching_country():
    result = recommend_bookstores([offer(A, "amazon.com.tr", "Paperback"), offer(B, "amazon.com.tr", "Kindle Edition")], "tr", "kindle", now=NOW)
    assert result["recommendation"]["option_id"] == f"amazon.com.tr:{B}"
    assert result["recommendation"]["format"] == "Kindle"
    assert result["preferences"]["country_code"] == "TR"


def test_fresh_verified_fallback_precedes_stale_local_store_without_deleting_it():
    result = recommend_bookstores([offer(A, "amazon.com.tr", at=OLD), offer(B, "amazon.com")], "TR", now=NOW)
    assert result["recommendation"]["marketplace"] == "amazon.com"
    local = option(result, "amazon.com.tr")
    assert local["freshness"] == "stale"
    assert local["requires_refresh"] is True
    assert local["recommendable"] is False
    assert local["observed_availability"] == "in_stock"
    assert local["stock_status"] == "stock_unknown"
    assert "stale" in local["label"]


def test_all_stale_options_remain_visible_without_a_current_recommendation():
    result = recommend_bookstores([offer(at=OLD)], "US", now=NOW)
    assert result["recommendation"] is None
    assert result["recommendation_status"] == "no_current_verified_option"
    assert len(result["options"]) == 1


def test_verified_existing_listing_with_unknown_stock_is_an_honest_option():
    result = recommend_bookstores([offer(stock="unknown")], "US", now=NOW)
    choice = option(result)
    assert result["recommendation"] is not None
    assert choice["existence_status"] == "observed_listing"
    assert choice["stock_status"] == "stock_unknown"
    assert "stock unknown" in choice["label"]
    assert choice["purchase_guaranteed"] is False
    assert choice["purchase_eligibility"] == "unknown"


@pytest.mark.parametrize("stock", ["out_of_stock", "unavailable", "discontinued"])
def test_explicitly_unavailable_local_listing_does_not_hide_current_alternative(stock):
    result = recommend_bookstores([offer(A, "amazon.com.tr", stock=stock), offer(B)], "TR", now=NOW)
    assert result["recommendation"]["marketplace"] == "amazon.com"
    assert len(result["options"]) == 2
    assert option(result, "amazon.com.tr")["observed_availability"] == stock
    assert option(result, "amazon.com.tr")["recommendable"] is False


def test_missing_local_store_and_unmapped_country_never_generate_a_new_url():
    row = offer()
    for country in ("TR", "CH", "ZZ", None):
        result = recommend_bookstores([row], country, now=NOW)
        assert [choice["url"] for choice in result["options"]] == [row["canonical_url"]]
        assert result["coverage"]["local_store_absence_proven"] is False
        assert result["coverage"]["all_national_editions_verified"] is False
    assert recommend_bookstores([row], "CH", now=NOW)["preferences"]["preferred_marketplace"] is None


def test_official_mapping_is_allowlisted_and_accepts_uk_and_gb():
    assert set(COUNTRY_MARKETPLACES.values()) <= AMAZON_MARKETPLACES
    assert COUNTRY_MARKETPLACES["TR"] == "amazon.com.tr"
    assert COUNTRY_MARKETPLACES["JP"] == "amazon.co.jp"
    assert COUNTRY_MARKETPLACES["IE"] == "amazon.ie"
    for country in ("UK", "GB", " gb "):
        result = recommend_bookstores([offer(market="amazon.co.uk")], country, now=NOW)
        assert result["preferences"]["country_code"] == "GB"
        assert result["recommendation"]["marketplace"] == "amazon.co.uk"


def test_hostname_swapped_url_with_original_country_evidence_is_rejected():
    guessed = offer()
    guessed["marketplace"] = "amazon.com.tr"
    guessed["canonical_url"] = f"https://www.amazon.com.tr/dp/{A}"
    result = recommend_bookstores([guessed], "TR", now=NOW)
    assert result["options"] == []
    assert result["recommendation"] is None
    assert result["excluded"] == [{"input_index": 0, "reason": "evidence_url_identity_mismatch"}]


@pytest.mark.parametrize("url", [f"https://amazon.com.evil.example/dp/{A}", f"https://user:secret@www.amazon.com/dp/{A}", f"file:///dp/{A}", f"https://www.amazon.com:444/dp/{A}"])
def test_unsafe_or_lookalike_product_urls_are_excluded(url):
    row = offer()
    row["canonical_url"] = url
    result = recommend_bookstores([row], now=NOW)
    assert not result["options"]


def test_same_asin_in_two_verified_stores_remains_two_listing_choices():
    result = recommend_bookstores([offer(), offer(market="amazon.com.tr")], "TR", now=NOW)
    assert len(result["options"]) == 2
    assert result["recommendation"]["marketplace"] == "amazon.com.tr"


@pytest.mark.parametrize("missing", ["observed_asin", "listing_exists", "kind", "source_url"])
def test_http_200_and_valid_url_are_not_enough_to_verify_a_listing(missing):
    row = offer()
    row["evidence"].pop(missing)
    row["http_status"] = 200
    result = recommend_bookstores([row], now=NOW)
    assert result["recommendation"] is None
    assert result["options"] == []
    assert len(result["excluded"]) == 1


def test_published_link_never_proves_stock_or_target_existence():
    row = offer(kind="published_listing_link")
    row["evidence"]["source_url"] = "https://example.org/published-book-page"
    row["evidence"]["observed_url"] = row["canonical_url"]
    result = recommend_bookstores([row], "US", now=NOW)
    choice = option(result)
    assert result["recommendation"] is None
    assert choice["existence_status"] == "linked_unverified_listing"
    assert choice["stock_status"] == "stock_unknown"
    assert choice["observed_availability"] == "unknown"
    assert choice["source_evidence"][0]["claimed_availability"] == "in_stock"
    assert choice["source_evidence"][0]["claimed_listing_exists"] is True


def test_newly_republished_href_cannot_refresh_stale_product_evidence():
    product = offer(at=OLD)
    published = offer(at=RECENT, kind="published_listing_link")
    result = recommend_bookstores([product, published], now=NOW)
    assert len(result["options"]) == 1
    assert option(result)["freshness"] == "stale"
    assert option(result)["observed_at"] == OLD
    assert len(option(result)["source_evidence"]) == 2
    assert result["recommendation"] is None


@pytest.mark.parametrize("stamp", [None, "2026-01-03T11:00:00", "invalid", "2027-01-01T00:00:00Z"])
def test_missing_naive_invalid_or_future_time_never_creates_a_fresh_suggestion(stamp):
    result = recommend_bookstores([offer(at=stamp)], now=NOW)
    assert result["recommendation"] is None
    assert option(result)["requires_refresh"] is True
    assert option(result)["stock_status"] == "stock_unknown"
    assert option(result)["existence_status"] == "existence_unknown"


def test_newer_absence_or_unavailability_supersedes_older_positive_evidence():
    older = offer(at="2026-01-03T10:00:00Z")
    newer = offer(at=RECENT, stock="unknown")
    newer["evidence"]["listing_exists"] = False
    result = recommend_bookstores([older, newer], now=NOW)
    assert option(result)["existence_status"] == "observed_absent"
    assert result["recommendation"] is None
    newer["evidence"]["listing_exists"] = True
    newer["availability"] = "out_of_stock"
    result = recommend_bookstores([older, newer], now=NOW)
    assert option(result)["observed_availability"] == "out_of_stock"
    assert result["recommendation"] is None


def test_subsecond_source_times_choose_actual_latest_evidence():
    older = offer(at="2026-01-03T11:00:00Z")
    newer = offer(at="2026-01-03T11:00:00.500000Z", stock="out_of_stock")
    result = recommend_bookstores([older, newer], now=NOW)
    assert option(result)["observed_availability"] == "out_of_stock"
    assert result["recommendation"] is None


def test_same_time_conflicting_evidence_is_visible_and_not_recommended():
    result = recommend_bookstores([offer(), offer(stock="out_of_stock")], now=NOW)
    assert result["recommendation"] is None
    assert option(result)["stock_status"] == "stock_unknown"
    assert "conflicting_availability_evidence_at_same_time" in option(result)["conflicts"]


def test_official_api_requires_matching_observed_url_and_an_official_source():
    row = offer(kind="official_api")
    row["evidence"].update(source_url=f"https://sellingpartnerapi-na.amazon.com/catalog/2022-04-01/items/{A}", observed_url=row["canonical_url"])
    assert recommend_bookstores([row], now=NOW)["recommendation"] is not None
    row["evidence"]["source_url"] = f"https://sellingpartnerapi-eu.amazon.com/catalog/2022-04-01/items/{A}"
    assert recommend_bookstores([row], now=NOW)["excluded"][0]["reason"] == "official_api_region_marketplace_mismatch"
    row["evidence"]["source_url"] = f"https://evil.example/catalog/items/{A}"
    result = recommend_bookstores([row], now=NOW)
    assert result["options"] == []
    assert result["excluded"][0]["reason"] == "unsupported_official_api_source"


def test_nested_metadata_and_inventory_snapshots_preserve_actual_field_evidence_time():
    flat = offer()
    metadata = {
        "observed_at": OLD, "source_url": flat["canonical_url"],
        "edition": {"asin": A, "format": "Paperback"},
        "listing": {"marketplace": "amazon.com", "canonical_url": flat["canonical_url"], "availability": "unknown"},
        "work": {"title": "Synthetic book"}, "evidence": {**flat["evidence"], "observed_at": RECENT},
    }
    assert recommend_bookstores([metadata], now=NOW)["recommendation"] is not None
    wrapped = {"asin": A, "marketplace": "amazon.com", "snapshot": {key: metadata[key] for key in ("work", "edition", "listing")},
               "record_kind": "book_edition", "latest_observed_at": RECENT,
               "evidence": {**flat["evidence"], "observed_at": OLD}}
    result = recommend_bookstores([wrapped], now=NOW)
    assert option(result)["observed_at"] == OLD
    assert option(result)["freshness"] == "stale"
    assert result["recommendation"] is None


def test_explicit_contradictory_record_identity_and_series_container_are_excluded():
    contradicted = offer()
    contradicted["edition"] = {"asin": B}
    series = offer(B)
    series["record_kind"] = "series_container"
    result = recommend_bookstores([contradicted, series], now=NOW)
    assert result["options"] == []
    assert len(result["excluded"]) == 2


def test_no_availability_state_requires_caller_to_supply_explicit_unknown():
    row = offer()
    row.pop("availability")
    assert recommend_bookstores([row], now=NOW)["options"] == []
    row["availability"] = "unknown"
    assert recommend_bookstores([row], now=NOW)["recommendation"] is not None


def test_query_tokens_do_not_leak_into_widget_links_and_input_is_not_mutated():
    row = offer()
    row["canonical_url"] += "?session=fixture-secret#fragment"
    row["evidence"]["source_url"] += "?session=fixture-secret#fragment"
    original = deepcopy(row)
    result = recommend_bookstores([row], now=NOW)
    assert row == original
    assert "fixture-secret" not in json.dumps(result)
    assert option(result)["url"] == f"https://www.amazon.com/dp/{A}"


@pytest.mark.parametrize("kwargs", [
    {"country_code": "Turkey"}, {"country_code": 90}, {"preferred_format": ""},
    {"max_age_hours": -1}, {"max_age_hours": float("nan")}, {"max_age_hours": True},
    {"now": "2026-01-03T12:00:00"}, {"now": 12345},
])
def test_invalid_selector_arguments_fail_explicitly(kwargs):
    with pytest.raises(ValueError):
        recommend_bookstores([], **kwargs)


def test_datetime_clock_and_exact_freshness_boundary_are_supported():
    result = recommend_bookstores([offer(at="2026-01-02T12:00:00Z")], now=datetime(2026, 1, 3, 12, tzinfo=UTC), max_age_hours=24)
    assert option(result)["freshness"] == "fresh"
    result = recommend_bookstores([offer(at="2026-01-02T11:59:59Z")], now=NOW, max_age_hours=24)
    assert option(result)["freshness"] == "stale"
