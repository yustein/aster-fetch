"""Synthetic public author-grid state fixtures; no scripts run or pages fetched."""

import copy
import json

import pytest

from aster_search import author_state
from aster_search.author_state import extract_author_state

AUTHOR = "B012345678"
SOURCE = f"https://www.amazon.com/stores/-/author/{AUTHOR}/allbooks"
MARKET_ID = "ATVPDKIKX0DER"
SECRET = "session-secret-that-must-not-leave-the-parser"


def asin(number):
    return f"B{number:09d}"


def media(number, label="Kindle Edition", *, market=MARKET_ID):
    return {
        "product": f"/marketplaces/{market}/products/{asin(number)}",
        "binding": {"symbol": label.lower().replace(" ", "_"), "displayString": label},
        "metabinding": {"displayString": label, "opaqueToken": SECRET},
    }


def product(number=1, *, variants=(), author=AUTHOR):
    return {
        "asin": asin(number),
        "title": {"displayString": f"Synthetic book {number}", "unknownField": SECRET},
        "bindingInformation": {
            "binding": {"symbol": "kindle_edition", "displayString": "Kindle Edition"}
        },
        "detailPageLinkURL": f"/Synthetic-Book/dp/{asin(number)}?session={SECRET}#private",
        "byLine": {
            "contributors": [
                {
                    "name": "Fixture Writer",
                    "roles": [{"type": "author"}],
                    "contributor": {
                        "author": f"/marketplaces/{MARKET_ID}/contributors/authors/{author}",
                        "opaque": SECRET,
                    },
                    "links": [
                        {"url": f"/stores/-/author/{author}?session={SECRET}", "authToken": SECRET}
                    ],
                }
            ]
        },
        "mediaMatrix": {
            "item": media(number),
            "items": [media(number)] + list(variants),
            "csrfToken": SECRET,
        },
        "productImages": {
            "altText": SECRET,
            "images": [
                {
                    "variant": "MAIN",
                    "hiRes": {
                        "url": f"https://m.media-amazon.com/images/I/fixture-{number}.jpg?token={SECRET}",
                        "height": 1200,
                        "unknown": SECRET,
                    },
                }
            ],
        },
        "buyingOptions": {"sessionId": SECRET},
        "genres": {"unknown": SECRET},
        "requestContext": {"ipAddress": "10.11.12.13", "slateToken": SECRET},
    }


def config(
    *, products=None, listed=None, requested=None, total=259, section="AuthorAllBooksProductGrid"
):
    return {
        "sectionType": section,
        "widgetType": "ProductGrid",
        "pageContext": {
            "storeType": "AUTHOR",
            "rootPagePath": f"/author/{AUTHOR}",
            "authorId": AUTHOR,
            "pagePath": f"/author/{AUTHOR}/allbooks",
            "afid": AUTHOR,
        },
        "requestContext": {"ip": "10.11.12.13", "session": SECRET, "csrf": SECRET},
        "content": {
            "ASINList": listed if listed is not None else [asin(1), asin(2)],
            "requestedAsins": requested if requested is not None else [asin(1)],
            "products": products if products is not None else [product()],
            "totalCount": total,
            "totalResultCount": total,
            "isSuccess": True,
            "allProductsReturned": True,
            "slateToken": SECRET,
        },
    }


def script(value):
    return "!(function(){ var config = " + json.dumps(value) + "; window.unexecuted(config); }());"


def test_total_listed_requested_and_editions_are_distinct_counts():
    products = []
    for index in range(16):
        variants = [media(index + 100, "Paperback"), media(index + 200, "Hardcover")]
        products.extend(
            [product(index, variants=variants), product(index + 100), product(index + 200)]
        )
    state = extract_author_state(
        script(
            config(
                products=products,
                listed=[asin(i) for i in range(112)],
                requested=[asin(i) for i in range(16)],
            )
        ),
        SOURCE,
    )
    assert state["status"] == "ok"
    assert state["author_id"] == AUTHOR
    assert state["displayed_title_count"] == 259
    assert len(state["listed_primary_asins"]) == 112
    assert len(state["requested_asins"]) == 16
    assert len(state["products"]) == 48
    assert len(state["cards"]) == 16
    coverage = state["coverage"]
    assert coverage["catalogue_complete"] is False
    assert coverage["reported_total_matches_listed_asins"] is False
    assert coverage["reported_total_matches_primary_cards"] is False
    assert coverage["state_response_all_products_returned"] == [True]
    assert coverage["primary_card_count"] == 16


def test_whitelist_excludes_tokens_raw_config_and_query_secrets():
    state = extract_author_state(script(config()), SOURCE + "?session=" + SECRET)
    serialized = json.dumps(state)
    for forbidden in (
        SECRET,
        "10.11.12.13",
        "requestContext",
        "csrf",
        "slateToken",
        "buyingOptions",
        "window.unexecuted",
    ):
        assert forbidden not in serialized
    record = state["products"][0]
    assert record["byline"][0]["name"] == "Fixture Writer"
    assert record["byline"][0]["author_id"] == AUTHOR
    assert record["author_match"]["status"] == "matched_embedded_author_id"
    assert record["author_match"]["independently_verified"] is False
    assert record["cover_url"] == "https://m.media-amazon.com/images/I/fixture-1.jpg"
    assert state["source_url"] == SOURCE
    assert "?" not in record["observed_detail_url"]


def test_media_matrix_links_preserve_basis_without_inventing_hyperlink_or_isbn():
    state = extract_author_state(
        script(config(products=[product(1, variants=[media(101, "Paperback")])])), SOURCE
    )
    card = state["cards"][0]
    assert card["primary_asin"] == asin(1)
    assert card["source_basis"] == "public_embedded_state"
    assert card["relation_basis"] == "embedded_media_matrix"
    assert card["format"] == "Kindle Edition"
    direct, derived = card["links"]
    assert direct["url_basis"] == "embedded_detail_page_link"
    assert direct["observed_hyperlink"] is False
    assert derived["url"] == f"https://www.amazon.com/dp/{asin(101)}"
    assert derived["url_basis"] == "embedded_product_identifier"
    assert derived["observed_hyperlink"] is False
    assert derived["relation_basis"] == "embedded_media_matrix"
    assert "isbn" not in json.dumps(state).lower()


def test_sanitized_observed_links_keep_valid_encoded_paths():
    item = product()
    item["detailPageLinkURL"] = f"/Synthetic%20Book/dp/{asin(1)}?token={SECRET}"
    source = SOURCE.replace("/stores/-/", "/stores/Fixture%20Writer/")
    state = extract_author_state(script(config(products=[item])), source)
    assert state["source_url"] == source
    assert (
        state["cards"][0]["links"][0]["url"]
        == f"https://www.amazon.com/Synthetic%20Book/dp/{asin(1)}"
    )
    assert SECRET not in json.dumps(state)


@pytest.mark.parametrize("field", ["authorId", "rootPagePath", "pagePath", "storeType"])
def test_wrong_author_context_cannot_produce_catalogue(field):
    value = config()
    value["pageContext"][field] = "AUTHOR_WRONG" if field == "storeType" else "/author/B999999999"
    state = extract_author_state(script(value), SOURCE)
    assert state["status"] == "not_found"
    assert state["products"] == []
    assert state["cards"] == []
    assert any(row["code"] == "author_identity_mismatch" for row in state["diagnostics"])


@pytest.mark.parametrize(
    "source",
    [
        "https://evil.example/author/" + AUTHOR,
        "https://user:secret@amazon.com/author/" + AUTHOR,
        "https://amazon.com/author/" + AUTHOR + "/../author/B999999999",
        SOURCE + "?authorId=B999999999",
        "file:///author/" + AUTHOR,
    ],
)
def test_invalid_source_is_not_reflected(source):
    state = extract_author_state(script(config()), source)
    assert state == {"status": "error", "error_code": "unsupported_author_url"}


@pytest.mark.parametrize(
    "raw",
    [
        "var config = window.secret;",
        "var config = (function(){ throw 'must not execute'; })();",
        'var config = {"sectionType": Infinity};',
        'var config = {"sectionType":"ProductGrid", "sectionType":"Other"};',
        "var config = {invalidJavaScriptObject: true};",
        'var config = {"unfinished":true',
    ],
)
def test_malformed_or_executable_values_do_not_run(raw):
    state = extract_author_state(raw, SOURCE)
    assert state["status"] == "not_found"
    assert state["listed_primary_asins"] == []
    assert state["cards"] == []


def test_wrong_widget_and_recommendation_section_are_ignored():
    first, second = config(), config()
    first["sectionType"] = "Recommendations"
    second["widgetType"] = "UnrelatedWidget"
    state = extract_author_state([script(first), script(second)], SOURCE)
    assert state["status"] == "not_found"
    assert state["listed_primary_asins"] == []


@pytest.mark.parametrize("section_type", [[], {}, 42, None])
def test_malformed_section_type_is_ignored_without_raising(section_type):
    value = config()
    value["sectionType"] = section_type
    state = extract_author_state(script(value), SOURCE)
    assert state["status"] == "not_found"
    assert state["cards"] == []


def test_only_requested_matching_primary_products_create_cards():
    value = config(
        products=[product(1), product(101)], listed=[asin(1), asin(2)], requested=[asin(1), asin(2)]
    )
    state = extract_author_state(script(value), SOURCE)
    assert [row["primary_asin"] for row in state["cards"]] == [asin(1)]
    assert len(state["products"]) == 2
    assert state["coverage"]["requested_asins_without_product"] == [asin(2)]


def test_contradictory_embedded_byline_does_not_become_author_card():
    state = extract_author_state(script(config(products=[product(author="B999999999")])), SOURCE)
    assert state["products"][0]["author_match"]["status"] == "different_embedded_author_id"
    assert state["cards"] == []


def test_one_contributor_with_conflicting_api_identifier_and_link_is_not_matched():
    item = product(author="B999999999")
    item["byLine"]["contributors"][0]["links"] = [{"url": f"/stores/-/author/{AUTHOR}"}]
    state = extract_author_state(script(config(products=[item])), SOURCE)
    assert state["products"][0]["author_match"]["status"] == "conflicting_embedded_author_id"
    assert state["products"][0]["byline"][0]["identity_conflict"] is True
    assert state["cards"] == []
    assert state["coverage"]["requested_asins_with_conflicting_author"] == [asin(1)]


def test_separate_consistent_coauthors_are_allowed():
    item = product()
    other = product(author="B999999999")["byLine"]["contributors"][0]
    item["byLine"]["contributors"].append(other)
    state = extract_author_state(script(config(products=[item])), SOURCE)
    assert state["products"][0]["author_match"]["status"] == "matched_embedded_author_id"
    assert len(state["cards"]) == 1


def test_known_different_author_variant_is_not_attributed_through_a_card_group():
    primary = product(1, variants=[media(2, "Paperback")])
    other = product(2, author="B999999999")
    state = extract_author_state(script(config(products=[primary, other])), SOURCE)
    assert len(state["products"]) == 2  # Preserve both conflicting source claims.
    assert len(state["products"][0]["media_matrix"]) == 2
    assert len(state["cards"]) == 1
    assert len(state["cards"][0]["links"]) == 1
    assert asin(2) not in json.dumps(state["cards"])
    assert {"code": "conflicting_variant_author_omitted", "count": 1} in state["diagnostics"]


@pytest.mark.parametrize(
    "selected", [media(999), {"product": "wrong-format"}, media(1, market="A33AVAJ2PDY3EV")]
)
def test_contradictory_selected_media_item_cannot_merge_groups(selected):
    item = product(1, variants=[media(2, "Paperback")])
    item["mediaMatrix"]["item"] = selected
    state = extract_author_state(script(config(products=[item])), SOURCE)
    assert state["products"][0]["media_matrix"] == []
    assert state["cards"][0]["relation_basis"] == "public_author_state"
    assert len(state["cards"][0]["links"]) == 1
    assert any(row["code"] == "media_matrix_primary_mismatch" for row in state["diagnostics"])


def test_foreign_market_resource_does_not_create_local_edition_link():
    state = extract_author_state(
        script(
            config(products=[product(1, variants=[media(2, "Paperback", market="A33AVAJ2PDY3EV")])])
        ),
        SOURCE,
    )
    assert len(state["cards"][0]["links"]) == 1
    assert all(row["asin"] != asin(2) for row in state["products"][0]["media_matrix"])


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/private",
        "https://evil.example/cover.jpg",
        "https://m.media-amazon.com/other/secret",
        "javascript:alert(1)",
    ],
)
def test_cover_is_only_from_approved_public_image_path(url):
    item = product()
    item["productImages"]["images"][0]["hiRes"]["url"] = url
    state = extract_author_state(script(config(products=[item])), SOURCE)
    assert state["products"][0]["cover_url"] is None
    assert state["cards"][0]["cover"] is None


def test_counts_do_not_silently_choose_max_or_promote_all_returned_flag():
    value = config(total=1)
    value["content"]["totalResultCount"] = 259
    state = extract_author_state(script(value), SOURCE)
    assert state["displayed_title_count"] is None
    assert state["coverage"]["catalogue_complete"] is False
    assert any(row["code"] == "conflicting_reported_counts" for row in state["diagnostics"])
    value["content"]["totalResultCount"] = 1
    value["content"]["ASINList"] = [asin(1)]
    state = extract_author_state(script(value), SOURCE)
    assert state["coverage"]["reported_total_matches_listed_asins"] is True
    assert state["coverage"]["catalogue_complete"] is False


def test_all_books_count_has_precedence_over_home_subset_count():
    home = config(section="AuthorProductGrid", total=16)
    all_books = config(total=259)
    state = extract_author_state([script(home), script(all_books)], SOURCE)
    assert state["displayed_title_count"] == 259
    assert len(state["products"]) == 1


def test_failure_state_is_not_presented_as_successful_catalogue():
    value = config()
    value["content"]["isSuccess"] = False
    state = extract_author_state(script(value), SOURCE)
    assert state["status"] == "not_found"
    assert state["cards"] == []


def test_depth_input_and_safe_output_budgets(monkeypatch):
    nested = "var config = " + '{"a":' * 70 + "null" + "}" * 70
    assert extract_author_state(nested, SOURCE)["status"] == "not_found"
    monkeypatch.setattr(author_state, "MAX_SCRIPT_CHARS", 50)
    assert extract_author_state(script(config()), SOURCE)["error_code"] == "script_input_limit"
    monkeypatch.setattr(author_state, "MAX_SCRIPT_CHARS", 1_000_000)
    monkeypatch.setattr(author_state, "MAX_SAFE_PRODUCT_CHARS", 10)
    state = extract_author_state(script(config()), SOURCE)
    assert state["products"] == []
    assert state["cards"] == []
    assert any(row["code"] == "product_output_limit" for row in state["diagnostics"])


def test_embedded_assignment_text_inside_json_is_not_a_second_config():
    value = config()
    value["ignored"] = "var config = " + json.dumps(config(products=[product(99)]))
    state = extract_author_state(script(value), SOURCE)
    assert [row["asin"] for row in state["products"]] == [asin(1)]


def test_parser_does_not_mutate_fixture_and_handles_json_braces_in_title():
    value = config()
    value["content"]["products"][0]["title"]["displayString"] = 'Book {one} [two] "three"'
    original = copy.deepcopy(value)
    state = extract_author_state(script(value), SOURCE)
    assert state["cards"][0]["title"] == 'Book {one} [two] "three"'
    assert value == original
