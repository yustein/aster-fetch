"""Synthetic catalogue evidence, reconciliation, and durable export scenarios."""

import csv
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from aster_search import inventory
from aster_search.inventory import (
    CheckpointConflict,
    export_inventory,
    load_checkpoint,
    observations_from_author_cards,
    reconcile_inventory,
    save_checkpoint,
)

AUTHOR_ID = "B0AUTH0001"
AUTHOR = f"https://www.amazon.com/stores/Example/author/{AUTHOR_ID}/allbooks"
SCOPE = f"amazon.com:author:{AUTHOR_ID}"
AT = "2026-01-02T03:04:05Z"
A, B, C, D = "B0TEST0001", "B0TEST0002", "B0TEST0003", "B0TEST0004"


def link(asin, text="Synthetic title", market="amazon.com", **kwargs):
    return {"url": f"https://www.{market}/dp/{asin}", "text": text, **kwargs}


def record(asin=A, *, market="amazon.com", work_id=None, at=AT, kind="book_edition"):
    row = {
        "record_kind": kind,
        "source_url": f"https://www.{market}/dp/{asin}", "observed_at": at,
        "work": {"title": "Same synthetic title"},
        "edition": {"asin": asin},
        "listing": {"marketplace": market, "canonical_url": f"https://www.{market}/dp/{asin}"},
    }
    if work_id:
        row["work_relation"] = {"work_id": work_id, "scope": "synthetic-publisher", "basis": "publisher_record", "source_url": "https://example.org/catalogue"}
    return row


def listing(result, asin=A, market="amazon.com"):
    return next(row for row in result["listings"] if row["asin"] == asin and row["marketplace"] == market)


def test_author_cards_keep_formats_together_and_series_recommendations_separate():
    cards = [{
        "primary_asin": A, "title": "Synthetic title", "cover": "https://example.org/primary.jpg",
        "text": "Kindle Paperback Hardcover Book 1 of 3",
        "links": [link(A, "Kindle"), link(B, "Paperback"), link(C, "Hardcover"),
                  {"url": f"https://www.amazon.com/dp/{D}?ref_=ast_author_bsi", "text": "Synthetic series"},
                  link("B0TEST0005", "Other product"), link("B0TEST0006", "Paperback", market="amazon.de"),
                  {"url": "https://amazon.com.evil.example/dp/B0TEST0007", "text": "Hardcover"}],
    }]
    observations = observations_from_author_cards(cards, AUTHOR, AT)
    result = reconcile_inventory(observations)
    assert result["counts"]["book_edition_listings"] == 3
    assert result["counts"]["series_container_listings"] == 1
    assert result["counts"]["unknown_product_listings"] == 1
    assert result["counts"]["observed_asserted_work_groups"] == 1
    assert result["works"][0]["asin_identifiers"] == [A, B, C]
    assert result["works"][0]["work_id"] == A
    assert result["works"][0]["scope"] == SCOPE
    assert result["works"][0]["formats"] == ["Hardcover", "Kindle", "Paperback"]
    assert result["counts"]["author_byline_confirmed_book_listings"] == 0
    assert result["counts"]["author_catalogue_attributed_book_listings"] == 3
    assert listing(result, D)["work_keys"] == []
    assert listing(result, B)["snapshot"]["edition"].get("cover_url") is None
    assert listing(result)["snapshot"]["edition"]["cover_url"] == cards[0]["cover"]
    assert all(row["record"]["provenance"]["raw_card"] == cards[0] for row in result["observations"])
    assert result["coverage"]["catalogue_complete_verified"] is False


def test_series_control_label_does_not_misclassify_book_title_with_book_number():
    cards = [{"primary_asin": A, "title": "Synthetic Story: Book 1 of 3",
              "links": [link(A, "Synthetic Story: Book 1 of 3"), link(B, "Book 1 of 3")]}]
    result = reconcile_inventory(observations_from_author_cards(cards, AUTHOR, AT))
    assert listing(result)["record_kind"] == "book_edition"
    assert listing(result, B)["record_kind"] == "series_container"


def test_primary_asin_attribute_does_not_invent_an_observed_product_url_or_format():
    result = reconcile_inventory(observations_from_author_cards(
        [{"primary_asin": A, "title": "Attribute-only capture", "links": [], "text": "Kindle Paperback"}], AUTHOR, AT,
    ))
    snapshot = listing(result)["snapshot"]
    assert snapshot["edition"]["asin"] == A
    assert snapshot["edition"]["format"] is None
    assert snapshot["listing"]["canonical_url"] is None
    assert "listing.canonical_url" in listing(result)["missing_metadata"]


def test_embedded_state_url_bases_formats_and_relations_stay_explicit():
    cards = [{
        "primary_asin": A, "title": "Synthetic embedded-state book", "format": "Kindle Edition",
        "source_basis": "public_embedded_state", "relation_basis": "public_author_state",
        "links": [
            {**link(A), "url_basis": "embedded_detail_page_link", "observed_hyperlink": False},
            {**link(B, "Paperback"), "url_basis": "embedded_product_identifier", "observed_hyperlink": False,
             "relation_basis": "embedded_media_matrix", "observed_product_identifier": f"/marketplaces/EXAMPLE/products/{B}"},
        ],
    }]
    records = observations_from_author_cards(cards, AUTHOR, AT)
    result = reconcile_inventory(records)
    primary, alternative = listing(result), listing(result, B)
    assert primary["snapshot"]["edition"]["format"] == "Kindle"
    assert primary["snapshot"]["listing"]["observed_url"] == link(A)["url"]
    assert primary["snapshot"]["listing"]["canonical_url_basis"] == "embedded_detail_page_link"
    assert primary["snapshot"]["listing"]["observed_hyperlink"] is False
    assert alternative["snapshot"]["listing"]["canonical_url"] == link(B)["url"]
    assert alternative["snapshot"]["listing"]["observed_url"] is None
    assert alternative["snapshot"]["listing"]["canonical_url_basis"] == "embedded_product_identifier"
    assert alternative["snapshot"]["listing"]["observed_hyperlink"] is False
    assert result["works"][0]["relation_bases"] == ["embedded_media_matrix", "public_author_state"]
    assert all(row["provenance"]["observed_hyperlinks"] == [] for row in records)
    assert all(row["author_identity"]["status"] == "catalogue_attributed" for row in records)
    assert next(row for row in records if row["edition"]["asin"] == B)["provenance"]["product_link_evidence"][0]["observed_product_identifier"].endswith(B)


def test_public_embedded_byline_is_preserved_without_independent_product_confirmation():
    row = record(work_id="one")
    row["author_identity"] = {"status": "public_embedded_byline", "author_id": AUTHOR_ID, "basis": "public_embedded_byline"}
    result = reconcile_inventory([row])
    assert listing(result)["author_identity"]["status"] == "public_embedded_byline"
    assert result["counts"]["author_public_embedded_byline_book_listings"] == 1
    assert result["counts"]["author_byline_confirmed_book_listings"] == 0
    assert result["works"][0]["author_confirmed_listing_keys"] == []
    assert result["works"][0]["author_embedded_byline_listing_keys"] == [f"amazon.com:{A}"]


@pytest.mark.parametrize("url", ["https://amazon.com.evil.example/author/B0AUTH0001", "https://www.amazon.com/s?k=books", "file:///author/B0AUTH0001"])
def test_card_adapter_requires_actual_author_storefront_source(url):
    with pytest.raises(ValueError, match="author storefront"):
        observations_from_author_cards([], url, AT)


def test_repeated_captures_are_idempotent_but_new_source_observations_are_retained():
    row = record(work_id="work-a")
    first = reconcile_inventory([row, deepcopy(row)])
    assert first["counts"]["source_observations"] == 1
    second = reconcile_inventory([row], previous=first)
    assert second == first
    changed = deepcopy(row)
    changed["observed_at"] = "2026-01-03T03:04:05Z"
    third = reconcile_inventory([changed], previous=second)
    assert third["counts"]["source_observations"] == 2
    assert third["counts"]["book_edition_listings"] == 1
    assert third["counts"]["observed_asserted_work_groups"] == 1


def test_identical_titles_and_isbns_do_not_create_work_relationships():
    rows = [record(A), record(B)]
    for row in rows:
        row["edition"]["isbn_13"] = "9780306406157"
    result = reconcile_inventory(rows)
    assert result["counts"]["book_edition_listings"] == 2
    assert result["counts"]["observed_asserted_work_groups"] == 0
    assert result["counts"]["book_listings_without_work_group"] == 2
    explicit = reconcile_inventory([record(A, work_id="work-a"), record(B, work_id="work-b")])
    assert len(explicit["works"]) == 2


def test_marketplace_listings_unique_asins_and_work_groups_are_distinct_counts():
    rows = [record(A, market="amazon.com"), record(A, market="amazon.de")]
    for row in rows:
        row["work_relation"] = {"work_id": A, "scope": row["listing"]["marketplace"], "basis": "observed_author_grid"}
    result = reconcile_inventory(rows)
    assert result["counts"]["unique_asin_identifiers"] == 1
    assert result["counts"]["book_edition_listings"] == 2
    assert result["counts"]["observed_asserted_work_groups"] == 2
    assert all(row["snapshot"]["listing"].get("availability") is None for row in result["listings"])


def test_259_work_baseline_with_three_observed_formats_preserves_work_vs_edition_counts():
    cards = []
    for index in range(259):
        asins = [f"B0{index * 3 + offset:08d}" for offset in range(3)]
        cards.append({"primary_asin": asins[0], "title": f"Synthetic volume {index}",
                      "links": [link(asin, fmt) for asin, fmt in zip(asins, ["Kindle", "Paperback", "Hardcover"], strict=True)]})
    result = reconcile_inventory(observations_from_author_cards(cards, AUTHOR, AT), baseline={
        "marketplace": "amazon.com", "work_scope": SCOPE, "displayed_title_count": 259,
        "expected_work_ids": [card["primary_asin"] for card in cards], "source_url": AUTHOR, "observed_at": AT,
    })
    assert result["counts"]["observed_asserted_work_groups"] == 259
    assert result["counts"]["book_edition_listings"] == 777
    assert result["counts"]["unique_book_asin_identifiers"] == 777
    assert result["coverage"]["provided_baseline"]["observed_work_fraction"] == 1
    assert result["coverage"]["provided_baseline"]["displayed_count_matched"] is True
    assert result["coverage"]["catalogue_complete_verified"] is False
    assert result["coverage"]["all_formats_verified"] is False


def test_identity_conflicts_are_retained_but_excluded_from_catalogue_counts():
    mismatched_asin = record(A)
    mismatched_asin["listing"]["canonical_url"] = link(B)["url"]
    mismatched_market = record(B)
    mismatched_market["marketplace"] = "amazon.de"
    spoofed_domain = record(C)
    spoofed_domain["listing"]["canonical_url"] = f"https://amazon.com.evil.example/dp/{C}"
    result = reconcile_inventory([mismatched_asin, mismatched_market, spoofed_domain, record(D)])
    assert result["counts"]["source_observations"] == 4
    assert result["counts"]["rejected_observations"] == 3
    assert [row["asin"] for row in result["listings"]] == [D]
    assert all(row["record"] for row in result["observations"])


def test_latest_explicit_null_is_unknown_and_absent_field_keeps_its_own_provenance():
    original = record()
    original["work"]["description"] = "Older observed description"
    original["ratings"] = {"average": 4.5, "rating_count": 25, "review_count": 10, "scope": "unknown", "shared_group_id": "shared-a"}
    later = record(at="2026-02-01T00:00:00Z")
    later["ratings"] = {"rating_count": 27, "scope": "unknown", "shared_group_id": "shared-a"}
    result = reconcile_inventory([original, later])
    item = listing(result)
    assert item["snapshot"]["work"]["description"] == original["work"]["description"]
    assert item["field_provenance"]["work.description"]["observed_at"] == AT
    assert item["snapshot"]["ratings"] == later["ratings"]
    assert "ratings.average" in item["missing_metadata"]
    newest = record(at="2026-03-01T00:00:00Z")
    newest["work"]["description"] = None
    newest["ratings"] = None
    updated = reconcile_inventory([newest], previous=result)
    assert listing(updated)["snapshot"]["work"]["description"] is None
    assert listing(updated)["snapshot"]["ratings"] is None
    assert len(updated["observations"]) == 3


def test_rating_counts_are_never_summed_across_formats_or_shared_groups():
    rows = [record(A, work_id="work-a"), record(B, work_id="work-a")]
    for row in rows:
        row["ratings"] = {"average": 4.5, "rating_count": 25, "shared_group_id": "shared-a", "scope": "all_formats"}
    result = reconcile_inventory(rows)
    assert all(row["snapshot"]["ratings"]["rating_count"] == 25 for row in result["listings"])
    assert "ratings" not in result["works"][0]
    assert result["reconciliation"]["ratings_summed"] is False


def test_original_fields_visible_review_subset_and_nulls_survive_projection():
    row = record()
    row["custom_source_data"] = {"unrecognized_field": ["retain", {"nested": None}]}
    row["reviews"] = [{"source_url": "https://www.amazon.com/review/SYNTHETIC", "text": "Synthetic fixture review", "rating": 5}]
    row["ratings"] = {"review_count": 100, "rating_count": 500, "average": 4.2}
    original = deepcopy(row)
    result = reconcile_inventory([row])
    row["custom_source_data"]["unrecognized_field"].append("caller mutation")
    assert result["observations"][0]["record"] == original
    assert len(listing(result)["snapshot"]["reviews"]) == 1
    assert listing(result)["snapshot"]["ratings"]["review_count"] == 100
    next_result = reconcile_inventory([], previous=result)
    result["observations"][0]["record"]["custom_source_data"]["unrecognized_field"].append("previous mutation")
    assert next_result["observations"][0]["record"] == original


def test_979_isbn_has_no_invented_isbn10_and_invalid_metadata_remains_in_original():
    row = record()
    row["edition"]["isbn_13"] = "979-10-90636-07-1"
    row["ratings"] = {"average": -1, "rating_count": "-12", "review_count": 0}
    result = reconcile_inventory([row])
    snapshot = listing(result)["snapshot"]
    assert snapshot["edition"]["isbn_13"] == "9791090636071"
    assert snapshot["edition"].get("isbn_10") is None
    assert snapshot["ratings"] == {"average": None, "rating_count": None, "review_count": 0}
    assert result["observations"][0]["record"]["ratings"]["rating_count"] == "-12"
    assert "invalid_ratings.rating_count" in listing(result)["issues"]


def test_contradictory_isbn_pair_and_non_five_rating_scale_are_not_silently_accepted():
    row = record()
    row["edition"].update(isbn_10="0306406152", isbn_13="9791090636071")
    row["ratings"] = {"average": 4.5, "bestRating": 10, "worstRating": 1, "rating_count": 10}
    result = reconcile_inventory([row])
    assert listing(result)["snapshot"]["edition"]["isbn_10"] is None
    assert listing(result)["snapshot"]["edition"]["isbn_13"] is None
    assert listing(result)["snapshot"]["ratings"]["average"] is None
    assert "conflicting_isbn_10_and_isbn_13" in listing(result)["issues"]


def test_conflicting_work_relationship_does_not_bridge_otherwise_distinct_works():
    result = reconcile_inventory([
        record(A, work_id="one"), record(A, work_id="two"),
        record(B, work_id="one"), record(C, work_id="two"),
    ])
    assert listing(result)["work_relation_conflict"] is True
    assert result["counts"]["conflicting_work_relation_listings"] == 1
    assert {tuple(work["asin_identifiers"]) for work in result["works"]} == {(B,), (C,)}


def test_conflicting_series_vs_book_classification_is_excluded_from_book_counts():
    result = reconcile_inventory([record(A, work_id="one"), record(A, kind="series_container")])
    assert listing(result)["record_kind"] == "classification_conflict"
    assert result["counts"]["book_edition_listings"] == 0
    assert result["counts"]["classification_conflict_listings"] == 1
    assert result["works"] == []


def test_author_catalogue_attribution_is_not_promoted_without_product_byline_basis():
    row = record()
    row["author_identity"] = {"status": "confirmed_byline", "author_id": AUTHOR_ID, "basis": "name_in_description"}
    result = reconcile_inventory([row])
    assert listing(result)["author_identity"]["status"] == "unverified"
    row["author_identity"]["basis"] = "observed_product_byline"
    confirmed = reconcile_inventory([row])
    assert confirmed["counts"]["author_byline_confirmed_book_listings"] == 1
    conflicting = deepcopy(row)
    conflicting["author_identity"]["author_id"] = "B0AUTH0002"
    combined = reconcile_inventory([conflicting], previous=confirmed)
    assert listing(combined)["author_identity"]["status"] == "conflict"
    assert combined["counts"]["author_byline_confirmed_book_listings"] == 0


def test_later_author_conflict_excludes_author_work_projection_but_keeps_source_and_publisher_group():
    cards = [{"primary_asin": A, "title": "Synthetic title", "links": [link(A, "Kindle")]}]
    first = reconcile_inventory(observations_from_author_cards(cards, AUTHOR, AT))
    contradictory = record(A, at="2026-02-01T00:00:00Z")
    contradictory["author_identity"] = {"status": "conflict", "author_id": AUTHOR_ID, "basis": "observed_product_byline"}
    publisher = record(B, work_id="publisher-work")
    publisher["author_identity"] = deepcopy(contradictory["author_identity"])
    result = reconcile_inventory([contradictory, publisher], previous=first)
    assert len(result["observations"]) == 3
    assert listing(result)["work_relations"][0]["scope"] == SCOPE
    assert result["works"] and len(result["works"]) == 1
    assert result["works"][0]["scope"] == "synthetic-publisher"
    assert result["works"][0]["asin_identifiers"] == [B]
    assert result["counts"]["book_listings_without_work_group"] == 1
    assert result["counts"]["author_identity_conflict_book_listings"] == 2


def test_undated_and_naive_timestamps_cannot_displace_dated_metadata():
    dated = record()
    dated["work"]["title"] = "Dated title"
    undated = record(at=None)
    undated["work"]["title"] = "Undated title"
    naive = record(at="2027-01-01T00:00:00")
    naive["work"]["title"] = "Naive future title"
    result = reconcile_inventory([undated, dated, naive])
    assert listing(result)["snapshot"]["work"]["title"] == "Dated title"
    assert len(listing(result)["conflicts"]) == 1
    assert listing(result)["latest_observed_at"] == AT
    assert "invalid_or_timezone_missing_observed_at" in listing(result)["issues"]


def test_baseline_series_asins_do_not_count_as_expected_books_and_count_match_is_not_membership():
    cards = [{"primary_asin": A, "title": "Synthetic", "links": [link(A, "Kindle"), link(B, "Book 1 of 3")]}]
    result = reconcile_inventory(observations_from_author_cards(cards, AUTHOR, AT), baseline={
        "marketplace": "amazon.com", "expected_asins": [A, B, C],
        "work_scope": SCOPE, "expected_work_ids": [D], "displayed_title_count": 1,
    })
    coverage = result["coverage"]["provided_baseline"]
    assert coverage["observed_expected_book_asins"] == [A]
    assert coverage["missing_expected_book_asins"] == [B, C]
    assert coverage["expected_asins_seen_only_as_nonbook_or_unknown"] == [B]
    assert coverage["observed_asin_fraction"] == 1 / 3
    assert coverage["author_confirmed_expected_asins"] == []
    assert coverage["displayed_count_matched"] is True
    assert coverage["missing_expected_work_ids"] == [D]
    assert coverage["count_match_proves_membership"] is False
    assert result["coverage"]["catalogue_complete_verified"] is False
    assert reconcile_inventory([], previous=result)["coverage"] == result["coverage"]


@pytest.mark.parametrize("baseline", [
    {"expected_asins": [A]}, {"marketplace": "amazon.com", "expected_asins": ["oops"]},
    {"marketplace": "amazon.com.evil.example"}, {"expected_work_ids": ["one"]},
    {"displayed_title_count": -1}, {"displayed_title_count": True},
])
def test_ambiguous_or_invalid_baseline_is_rejected(baseline):
    with pytest.raises(ValueError):
        reconcile_inventory([record()], baseline=baseline)


def test_empty_baseline_denominator_is_unknown_not_full_coverage():
    result = reconcile_inventory([], baseline={"marketplace": "amazon.com", "expected_asins": []})
    assert result["coverage"]["provided_baseline"]["observed_asin_fraction"] is None
    assert result["coverage"]["catalogue_complete_verified"] is False


def test_json_checkpoint_roundtrip_and_revision_guard_preserve_existing_data(tmp_path):
    path = tmp_path / "inventory.json"
    first = reconcile_inventory([record()])
    assert save_checkpoint(first, path) == str(path)
    assert load_checkpoint(path) == first
    assert save_checkpoint(first, path) == str(path)
    second = reconcile_inventory([record(B)], previous=first)
    with pytest.raises(CheckpointConflict):
        save_checkpoint(second, path)
    assert load_checkpoint(path) == first
    save_checkpoint(second, path, expected_revision=first["revision"])
    assert load_checkpoint(path) == second
    third = reconcile_inventory([record(C)], previous=second)
    with pytest.raises(CheckpointConflict):
        save_checkpoint(third, path, expected_revision=first["revision"])
    assert load_checkpoint(path) == second
    assert not Path(str(path) + ".lock").exists()


def test_existing_writer_lock_is_not_removed_or_bypassed(tmp_path):
    path = tmp_path / "inventory.json"
    lock = Path(str(path) + ".lock")
    lock.write_text("another writer", encoding="utf-8")
    with pytest.raises(CheckpointConflict, match="lock"):
        save_checkpoint(reconcile_inventory([record()]), path)
    assert lock.read_text() == "another writer"
    assert not path.exists()


def test_failed_atomic_replacement_keeps_previous_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "inventory.json"
    first = reconcile_inventory([record()])
    second = reconcile_inventory([record(B)], previous=first)
    save_checkpoint(first, path)

    def fail_replace(*args):
        raise OSError("synthetic interrupted replacement")

    monkeypatch.setattr(inventory.os, "replace", fail_replace)
    with pytest.raises(OSError, match="interrupted"):
        save_checkpoint(second, path, expected_revision=first["revision"])
    assert load_checkpoint(path) == first
    assert list(tmp_path.iterdir()) == [path]


def test_corrupt_checkpoint_is_detected_and_not_reconciled(tmp_path):
    path = tmp_path / "inventory.json"
    result = reconcile_inventory([record()])
    save_checkpoint(result, path)
    damaged = json.loads(path.read_text())
    damaged["counts"]["book_edition_listings"] = 999
    path.write_text(json.dumps(damaged), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        load_checkpoint(path)
    with pytest.raises(ValueError, match="checksum"):
        reconcile_inventory([], previous=damaged)


def test_exports_include_provenance_descriptions_isbns_reviews_and_manifest_hashes(tmp_path):
    row = record()
    row["work"].update(title=" =HYPERLINK(\"https://example.org\")", description="Synthetic, multilingual description\nDeuxième ligne.", authors=["Example Author"], language="English")
    row["edition"].update(format="Paperback", isbn_10="0306406152", isbn_13="9780306406157")
    row["ratings"] = {"average": None, "rating_count": 0, "review_count": 10, "scope": "unknown"}
    row["reviews"] = [{"source_url": "https://www.amazon.com/review/SYNTHETIC", "text": "Only an observed synthetic subset"}]
    row["custom_field"] = {"retain": True}
    result = reconcile_inventory([row])
    paths = export_inventory(result, tmp_path)
    assert load_checkpoint(paths["json"]) == result
    with open(paths["listings_csv"], newline="", encoding="utf-8") as handle:
        exported = list(csv.DictReader(handle))[0]
    assert exported["work.title"].startswith("' =HYPERLINK")
    assert exported["work.description"] == row["work"]["description"]
    assert exported["edition.isbn_10"] == "0306406152"
    assert exported["ratings.average"] == ""
    assert exported["ratings.rating_count"] == "0"
    assert exported["ratings.review_count"] == "10"
    assert exported["visible_reviews_count"] == "1"
    assert json.loads(exported["review_source_urls"]) == [row["reviews"][0]["source_url"]]
    with open(paths["observations_csv"], newline="", encoding="utf-8") as handle:
        source = list(csv.DictReader(handle))[0]
    assert json.loads(source["record_json"]) == row
    manifest = json.loads(Path(paths["manifest"]).read_text())
    for key, entry in manifest["files"].items():
        raw = Path(paths[key]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
        assert len(raw) == entry["bytes"]
    assert manifest["inventory_revision"] == result["revision"]
    assert manifest["catalogue_complete_verified"] is False


@pytest.mark.parametrize("prefix", ["../outside", "/absolute", "bad/name", "", "x" * 81])
def test_export_prefix_cannot_escape_selected_directory(tmp_path, prefix):
    with pytest.raises(ValueError, match="prefix"):
        export_inventory(reconcile_inventory([]), tmp_path / "output", prefix=prefix)
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("bad", [{"bad": float("nan")}, {"bad": float("inf")}, {1: "non-string key"}, {"bad": ("tuple",)}])
def test_non_json_values_are_rejected_instead_of_silently_changed(bad):
    with pytest.raises(ValueError):
        reconcile_inventory([bad])


def test_unrecognized_classifications_remain_unknown_without_crashing():
    row = record()
    row["record_kind"] = {"unexpected": "object"}
    row["author_identity"] = {"status": []}
    row["work_relation"] = {"work_id": "one", "basis": []}
    result = reconcile_inventory([row])
    assert listing(result)["record_kind"] == "unknown_product"
    assert listing(result)["work_keys"] == []
    assert listing(result)["author_identity"]["status"] == "unverified"


def test_oversized_inputs_raise_without_truncating_existing_checkpoint(tmp_path, monkeypatch):
    result = reconcile_inventory([record()])
    path = tmp_path / "inventory.json"
    save_checkpoint(result, path)
    before = path.read_bytes()
    monkeypatch.setattr(inventory, "MAX_CHECKPOINT_BYTES", 100)
    with pytest.raises(ValueError, match="size"):
        load_checkpoint(path)
    with pytest.raises(ValueError, match="size"):
        save_checkpoint(result, path)
    assert path.read_bytes() == before
