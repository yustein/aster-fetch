"""Identity and evidence regressions for importing author retrieval results."""

from copy import deepcopy

import pytest

from aster_search.inventory import reconcile_inventory
from aster_search.pipelines import observations_from_author_result

AUTHOR = "B012345678"
OTHER = "B999999999"
ASIN = "B000000001"
SOURCE = f"https://www.amazon.com/stores/-/author/{AUTHOR}"
ALL_BOOKS = SOURCE + "/allbooks"
OTHER_SOURCE = f"https://www.amazon.com/stores/-/author/{OTHER}/allbooks"
URL = f"https://www.amazon.com/dp/{ASIN}"
STAMP = "2026-11-28T00:00:00Z"


def card():
    return {
        "primary_asin": ASIN,
        "title": "Fixture title",
        "format": "Paperback",
        "source_url": ALL_BOOKS,
        "source_urls": [SOURCE, ALL_BOOKS],
        "links": [{"url": URL, "text": "Paperback"}],
        "cover": None,
    }


def embedded_product():
    return {
        "asin": ASIN,
        "title": "Fixture title",
        "format": "Paperback",
        "cover_url": "https://m.media-amazon.com/images/I/fixture.jpg",
        "canonical_url": URL,
        "canonical_url_basis": "embedded_detail_page_link",
        "author_match": {"status": "matched_embedded_author_id"},
        "byline": [{"name": "Fixture Author", "author_id": AUTHOR}],
    }


def state():
    return {
        "status": "ok",
        "source_url": ALL_BOOKS,
        "author_id": AUTHOR,
        "listed_primary_asins": [ASIN],
        "products": [embedded_product()],
        "cards": [],
    }


def result():
    return {
        "status": "ok",
        "source_url": SOURCE,
        "final_url": ALL_BOOKS,
        "retrieved_at": STAMP,
        "author_catalogue": {
            "source_url": SOURCE,
            "final_url": ALL_BOOKS,
            "author_id": AUTHOR,
            "cards": [card()],
        },
        "author_state": state(),
    }


def item():
    return {
        "asin": ASIN,
        "marketplace": "amazon.com",
        "canonical_url": URL,
        "author_match": {
            "status": "matched_public_author_id",
            "confirmed": True,
            "evidence": [{"author_id": AUTHOR, "url": SOURCE}],
        },
        "metadata": {
            "status": "ok",
            "observed_at": STAMP,
            "work": {"title": "Fixture title", "description": None},
            "edition": {"asin": ASIN, "format": "Paperback"},
            "listing": {"marketplace": "amazon.com", "canonical_url": URL},
            "ratings": None,
            "reviews": [],
        },
    }


def test_redirect_to_different_author_cannot_attribute_cards_to_requested_author():
    value = result()
    value["final_url"] = OTHER_SOURCE
    value["author_catalogue"]["source_url"] = OTHER_SOURCE
    with pytest.raises(ValueError, match="same author and marketplace"):
        observations_from_author_result(value)


@pytest.mark.parametrize(
    "part",
    [
        "requested",
        "profile",
        "state",
        "state_id",
        "card",
        "card_sources",
        "card_identity",
        "root_author",
    ],
)
def test_all_source_identity_seams_reject_contradictions(part):
    value = result()
    if part == "requested":
        value["requested_url"] = OTHER_SOURCE
    elif part == "profile":
        value["author_catalogue"]["author_id"] = OTHER
    elif part == "state":
        value["author_state"]["source_url"] = OTHER_SOURCE
    elif part == "state_id":
        value["author_state"]["author_id"] = OTHER
    elif part == "card":
        value["author_catalogue"]["cards"][0]["source_url"] = OTHER_SOURCE
    elif part == "card_sources":
        value["author_catalogue"]["cards"][0]["source_urls"].append(OTHER_SOURCE)
    elif part == "card_identity":
        value["author_catalogue"]["cards"][0]["author_identity"] = {"author_id": OTHER}
    else:
        value["author"] = {"amazon_author_id": OTHER}
    with pytest.raises(ValueError):
        observations_from_author_result(value)


def test_cross_market_state_is_rejected_before_assigning_parent_market():
    value = result()
    value["author_state"]["source_url"] = ALL_BOOKS.replace("amazon.com", "amazon.com.tr")
    with pytest.raises(ValueError):
        observations_from_author_result(value)


def test_actual_observed_card_source_and_same_author_navigation_are_preserved():
    value = result()
    value["source_url"] += "?session=do-not-retain"
    records = observations_from_author_result(value)
    assert all(row["source_url"] == ALL_BOOKS for row in records)
    assert "do-not-retain" not in str(records)
    assert records[0]["work_relation"]["scope"] == f"amazon.com:author:{AUTHOR}"


def test_embedded_byline_basis_survives_inventory_projection():
    records = observations_from_author_result(result())
    inventory = reconcile_inventory(records)
    listing = inventory["listings"][0]
    assert listing["author_identity"]["status"] == "public_embedded_byline"
    assert "embedded_author_attribution_requires_embedded_byline_basis" not in listing["issues"]
    assert inventory["counts"]["author_byline_confirmed_book_listings"] == 0


def test_fetched_byline_basis_survives_without_promoting_embedded_evidence():
    value = result()
    value["items"] = [item()]
    inventory = reconcile_inventory(observations_from_author_result(value))
    assert inventory["listings"][0]["author_identity"]["status"] == "confirmed_byline"
    assert (
        "author_confirmation_requires_product_byline_basis"
        not in inventory["listings"][0]["issues"]
    )


@pytest.mark.parametrize(
    "status", ["different_embedded_author_id", "conflicting_embedded_author_id"]
)
def test_conflicting_byline_cannot_be_erased_by_asin_list_or_dom_card(status):
    value = result()
    product = value["author_state"]["products"][0]
    product["author_match"]["status"] = status
    product["byline"][0]["author_id"] = OTHER
    records = observations_from_author_result(value)
    assert not any(row.get("work_relation") for row in records)
    assert any(row.get("provenance", {}).get("disputed_work_relation") for row in records)
    inventory = reconcile_inventory(records)
    assert inventory["listings"][0]["author_identity"]["status"] == "conflict"
    assert inventory["works"] == []
    assert any(row["author_identity"].get("observed_author_ids") == [OTHER] for row in records)


def test_separate_coauthors_do_not_create_false_identity_conflict():
    value = result()
    value["author_state"]["products"][0]["byline"].append({"name": "Coauthor", "author_id": OTHER})
    inventory = reconcile_inventory(observations_from_author_result(value))
    assert inventory["listings"][0]["author_identity"]["status"] == "public_embedded_byline"


def test_negative_fetched_byline_removes_active_author_scoped_grouping():
    value = result()
    fetched = item()
    fetched["author_match"] = {
        "status": "different_public_author_id",
        "confirmed": False,
        "evidence": [{"author_id": OTHER}],
    }
    value["items"] = [fetched]
    records = observations_from_author_result(value)
    assert not any(row.get("work_relation") for row in records)
    assert reconcile_inventory(records)["listings"][0]["author_identity"]["status"] == "conflict"


def test_explicit_card_identity_conflict_is_not_replaced_with_catalogue_attribution():
    value = result()
    value.pop("author_state")
    value["author_catalogue"]["cards"][0]["author_identity"] = {
        "status": "conflict",
        "author_id": AUTHOR,
    }
    records = observations_from_author_result(value)
    assert records[0]["author_identity"]["status"] == "conflict"
    assert not records[0].get("work_relation")


def test_sparse_card_cannot_clear_richer_same_timestamp_embedded_metadata():
    value = result()
    sparse = value["author_catalogue"]["cards"][0]
    sparse.update(title=None, format=None, cover=None)
    sparse["links"] = [{"url": URL, "text": ""}]
    records = observations_from_author_result(value)
    assert not any(row.get("work", {}).get("title", "absent") is None for row in records)
    snapshot = reconcile_inventory(records)["listings"][0]["snapshot"]
    assert snapshot["work"]["title"] == "Fixture title"
    assert snapshot["edition"]["format"] == "Paperback"
    assert snapshot["edition"]["cover_url"].endswith("fixture.jpg")


def test_later_sparse_state_does_not_clear_existing_inventory_fields():
    initial = reconcile_inventory(observations_from_author_result(result()))
    value = result()
    value["retrieved_at"] = "2026-11-28T01:00:00Z"
    value.pop("author_catalogue")
    product = value["author_state"]["products"][0]
    product.update(title=None, format=None, cover_url=None, byline=[])
    inventory = reconcile_inventory(observations_from_author_result(value), previous=initial)
    assert inventory["listings"][0]["snapshot"]["work"]["title"] == "Fixture title"
    assert inventory["listings"][0]["snapshot"]["edition"]["format"] == "Paperback"


def test_known_zero_and_false_metadata_remain_explicit():
    value = result()
    fetched = item()
    fetched["metadata"]["ratings"] = {"rating_count": 0, "average": None}
    fetched["metadata"]["listing"]["available"] = False
    value["items"] = [fetched]
    records = observations_from_author_result(value)
    metadata = records[-1]
    assert metadata["ratings"] == {"rating_count": 0}
    assert metadata["listing"]["available"] is False


def test_asin_list_only_is_candidate_without_book_or_work_evidence():
    value = {
        "source_url": SOURCE,
        "retrieved_at": STAMP,
        "author_state": {
            "status": "ok",
            "source_url": ALL_BOOKS,
            "author_id": AUTHOR,
            "listed_primary_asins": [ASIN],
            "products": [],
            "cards": [],
        },
    }
    inventory = reconcile_inventory(observations_from_author_result(value))
    assert inventory["listings"][0]["record_kind"] == "unknown_product"
    assert inventory["works"] == []
    assert inventory["counts"]["book_edition_listings"] == 0


@pytest.mark.parametrize("where", ["state", "metadata", "relation"])
def test_product_and_work_identity_contradictions_fail_closed(where):
    value = result()
    if where == "state":
        value["author_state"]["products"][0]["canonical_url"] = (
            "https://www.amazon.com/dp/B000000099"
        )
    else:
        fetched = item()
        if where == "metadata":
            fetched["metadata"]["edition"]["asin"] = "B000000099"
        else:
            fetched["work_relation"] = {"scope": f"amazon.com:author:{OTHER}", "work_id": ASIN}
        value["items"] = [fetched]
    with pytest.raises(ValueError):
        observations_from_author_result(value)


def test_identity_conflict_from_metadata_is_not_dropped():
    value = {"source_url": SOURCE, "retrieved_at": STAMP, "items": [item()]}
    value["items"][0]["metadata"]["identity_conflict"] = True
    records = observations_from_author_result(value)
    assert records[0]["identity_conflict"] is True
    assert reconcile_inventory(records)["listings"] == []


def test_unknown_private_blobs_are_not_copied_into_state_provenance():
    value = result()
    value["author_state"]["requestContext"] = "secret-token"
    value["author_state"]["products"][0]["privateConfig"] = "secret-token"
    value["author_catalogue"]["cards"][0]["requestContext"] = "secret-token"
    value["author_catalogue"]["cards"][0]["links"][0]["csrf"] = "secret-token"
    original = deepcopy(value)
    records = observations_from_author_result(value)
    assert "secret-token" not in str(records)
    assert value == original
