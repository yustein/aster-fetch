"""Offline traversal scenarios exercise bounded work and evidence attribution."""

from copy import deepcopy

import pytest

from aster_search.catalogue import crawl_author_catalogue

AUTHOR_ID = "B0AUTH0001"
AUTHOR = f"https://www.amazon.com/stores/Example/author/{AUTHOR_ID}"
SECOND = AUTHOR + "?page=2"
ASIN_A = "B0TEST0001"
ASIN_B = "B0TEST0002"
ASIN_C = "B0TEST0003"
ASIN_D = "B0TEST0004"


def product_url(asin):
    return "https://www.amazon.com/dp/" + asin


def page(*asins, next_url=None, extra=""):
    links = "".join(f'<a href="/dp/{asin}">Candidate {asin}</a>' for asin in asins)
    following = f'<a class="s-pagination-next" href="{next_url}">Next</a>' if next_url else ""
    return "<html><body>" + links + following + extra + "</body></html>"


def product(asin, *, author=AUTHOR_ID, variants=(), description="Synthetic description"):
    byline = f'<div id="bylineInfo"><a href="/stores/Example/author/{author}">Example Author</a></div>' if author else ""
    formats = '<div id="tmmSwatches">' + "".join(f'<a href="/dp/{other}">Other format</a>' for other in variants) + "</div>"
    return (f'<span id="productTitle">Synthetic {asin}</span><input id="ASIN" value="{asin}">'
            f'<div id="bookDescription_feature_div">{description}</div>'
            '<span id="acrCustomerReviewText">25 global ratings</span>' + byline + formats)


def document(url, html, **extra):
    return {"status": "ok", "final_url": url, "source_url": url,
            "retrieved_at": "2026-11-28T09:00:00Z", "provider": "synthetic",
            "live": False, "html": html, **extra}


class Fetcher:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def __call__(self, url, **options):
        self.calls.append((url, options))
        response = self.responses[url]
        if isinstance(response, BaseException):
            raise response
        return deepcopy(response)


@pytest.mark.asyncio
async def test_two_pages_deduplicate_listings_and_keep_reference_coverage_separate():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, next_url=SECOND)),
                       SECOND: document(SECOND, page(ASIN_A, ASIN_B))})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher, expected_asins=[ASIN_A, ASIN_B, ASIN_C])
    assert [call[0] for call in fetcher.calls] == [AUTHOR, SECOND]
    assert len(result["items"]) == 2
    assert len(result["items"][0]["discovered_on"]) == 2
    assert result["coverage"]["catalogue_pages_succeeded"] == 2
    assert result["coverage"]["author_attributed_candidates"] == 0
    assert result["reference_baseline"]["missing_expected_asins"] == [ASIN_C]
    assert result["reference_baseline"]["observed_fraction"] == 2 / 3
    assert result["completeness"]["observed_pagination_exhausted"] is True
    assert result["completeness"]["catalogue_complete"] is False
    assert result["reconciliation"]["ratings_summed"] is False
    assert all(call[1]["allowed_hosts"] == frozenset({"amazon.com", "www.amazon.com", "m.amazon.com", "smile.amazon.com"}) for call in fetcher.calls)


@pytest.mark.asyncio
async def test_matching_one_item_reference_does_not_prove_complete_catalogue():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A))})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher, expected_asins=[ASIN_A])
    assert result["reference_baseline"]["provided_baseline_observed"] is True
    assert result["reference_baseline"]["provided_baseline_author_confirmed"] is False
    assert result["reference_baseline"]["catalogue_complete"] is False
    assert result["coverage"]["author_work_count"] is None


@pytest.mark.asyncio
async def test_page_budget_does_not_fetch_next_page_or_claim_exhaustion():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, next_url=SECOND))})
    result = await crawl_author_catalogue(AUTHOR, max_pages=1, fetcher=fetcher)
    assert len(fetcher.calls) == 1
    assert result["status"] == "partial"
    assert "page_limit" in result["completeness"]["stop_reasons"]
    assert result["completeness"]["observed_pagination_exhausted"] is False
    assert result["skipped_link_counts"]["page_limit"] == 1


@pytest.mark.asyncio
async def test_book_budget_preserves_partial_candidates_and_caps_requests():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, ASIN_B, next_url=SECOND)),
                       product_url(ASIN_A): document(product_url(ASIN_A), product(ASIN_A, variants=[ASIN_C]))})
    result = await crawl_author_catalogue(AUTHOR, max_books=1, include_metadata=True, fetcher=fetcher)
    assert [call[0] for call in fetcher.calls] == [AUTHOR, product_url(ASIN_A)]
    assert len(result["items"]) == 1
    assert result["coverage"]["metadata_pages_attempted"] == 1
    assert result["status"] == "partial"
    assert "book_limit" in result["completeness"]["stop_reasons"]
    assert result["coverage"]["unvisited_queued_pages"] == 1


@pytest.mark.asyncio
async def test_unattributed_pagination_and_foreign_products_are_not_followed():
    wrong_author = AUTHOR.replace(AUTHOR_ID, "B0AUTH0002") + "?page=2"
    extra = ('<a rel="next" href="/stores/page/unknown?page=3">Next</a>'
             '<a href="https://www.amazon.co.uk/dp/B0TEST0003">Foreign</a>'
             '<a href="https://amazon.com.evil.example/dp/B0TEST0004">Lookalike</a>')
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, next_url=wrong_author, extra=extra))})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert len(fetcher.calls) == 1
    assert [item["asin"] for item in result["items"]] == [ASIN_A]
    assert result["skipped_link_counts"]["unverified_author_pagination"] == 2
    assert result["skipped_link_counts"]["different_marketplace_product"] == 1
    assert result["completeness"]["observed_pagination_exhausted"] is False


@pytest.mark.asyncio
async def test_tracking_variants_and_pagination_cycles_do_not_repeat_requests():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, next_url=SECOND + "&ref_=first")),
                       SECOND: document(SECOND, page(ASIN_B, next_url=AUTHOR + "?tag=ignored#top"))})
    result = await crawl_author_catalogue(AUTHOR + "?ref_=start&utm_source=x", fetcher=fetcher)
    assert [call[0] for call in fetcher.calls] == [AUTHOR, SECOND]
    assert result["skipped_link_counts"]["duplicate_or_cycle"] == 1
    assert result["completeness"]["catalogue_complete"] is False


@pytest.mark.asyncio
async def test_recommendation_body_name_does_not_establish_author_and_cannot_expand_formats():
    fetcher = Fetcher({
        AUTHOR: document(AUTHOR, page(ASIN_A, ASIN_B)),
        product_url(ASIN_A): document(product_url(ASIN_A), product(ASIN_A)),
        product_url(ASIN_B): document(product_url(ASIN_B), product(ASIN_B, author="B0AUTH0002", variants=[ASIN_C], description="Discusses Example Author in the text.")),
    })
    result = await crawl_author_catalogue(AUTHOR, include_metadata=True, fetcher=fetcher)
    assert result["coverage"]["author_attributed_candidates"] == 1
    assert result["coverage"]["different_author_candidates"] == 1
    assert result["items"][1]["candidate_status"] == "different_author"
    assert product_url(ASIN_C) not in [call[0] for call in fetcher.calls]


@pytest.mark.asyncio
async def test_observed_format_link_is_enriched_but_does_not_inherit_authorship():
    fetcher = Fetcher({
        AUTHOR: document(AUTHOR, page(ASIN_A)),
        product_url(ASIN_A): document(product_url(ASIN_A), product(ASIN_A, variants=[ASIN_A, ASIN_B])),
        product_url(ASIN_B): document(product_url(ASIN_B), product(ASIN_B, author=None)),
    })
    result = await crawl_author_catalogue(AUTHOR, include_metadata=True, fetcher=fetcher, expected_asins=[ASIN_A, ASIN_B])
    assert len(fetcher.calls) == 3
    assert len(result["items"]) == 2
    assert result["items"][1]["discovered_on"][0]["basis"] == "observed_format_selector_link"
    assert result["items"][1]["author_match"]["confirmed"] is False
    assert result["reference_baseline"]["observed_fraction"] == 1
    assert result["reference_baseline"]["author_confirmed_fraction"] == 0.5


@pytest.mark.asyncio
async def test_blocked_metadata_preserves_candidate_without_unavailable_inference():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A)),
                       product_url(ASIN_A): {"status": "blocked", "error_code": "target_blocked"}})
    result = await crawl_author_catalogue(AUTHOR, include_metadata=True, fetcher=fetcher)
    assert result["status"] == "partial"
    assert len(result["items"]) == 1
    assert result["items"][0]["metadata"] is None
    assert result["items"][0]["metadata_status"] == "blocked"
    assert result["items"][0]["author_match"]["confirmed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("destination", [
    "https://www.amazon.co.uk/stores/Example/author/B0AUTH0001",
    "https://www.amazon.com/stores/Other/author/B0AUTH0002",
    "https://www.amazon.com/ap/signin",
])
async def test_redirected_wrong_author_market_or_login_is_not_successful_progress(destination):
    fetcher = Fetcher({AUTHOR: document(destination, page(ASIN_A))})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert result["status"] == "error"
    assert result["coverage"]["catalogue_pages_succeeded"] == 0
    assert result["items"] == []
    assert result["pages"][0]["error_code"] == "unexpected_redirect_identity"
    assert result["completeness"]["observed_pagination_exhausted"] is False


@pytest.mark.asyncio
async def test_product_redirect_to_different_asin_does_not_enrich_wrong_book():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A)),
                       product_url(ASIN_A): document(product_url(ASIN_B), product(ASIN_B))})
    result = await crawl_author_catalogue(AUTHOR, include_metadata=True, fetcher=fetcher)
    assert result["items"][0]["asin"] == ASIN_A
    assert result["items"][0]["metadata"] is None
    assert result["items"][0]["metadata_error_code"] == "unexpected_redirect_identity"


@pytest.mark.asyncio
async def test_deadline_on_next_page_returns_first_pages_evidence_and_stops_enrichment():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, next_url=SECOND)), SECOND: TimeoutError()})
    result = await crawl_author_catalogue(AUTHOR, include_metadata=True, fetcher=fetcher)
    assert result["status"] == "partial"
    assert len(result["items"]) == 1
    assert result["coverage"]["pending_metadata_candidates"] == 1
    assert result["coverage"]["metadata_pages_attempted"] == 0
    assert "time_limit" in result["completeness"]["stop_reasons"]


@pytest.mark.asyncio
async def test_fetch_exception_is_sanitized_and_not_retried():
    fetcher = Fetcher({AUTHOR: RuntimeError("secret-token-should-not-appear")})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert result["status"] == "error"
    assert len(fetcher.calls) == 1
    assert "secret-token" not in str(result)
    assert result["pages"][0]["error_code"] == "fetcher_error"


@pytest.mark.asyncio
@pytest.mark.parametrize(("timeout", "expected"), [(None, 900), (1200, 1200)])
async def test_browser_scroll_evidence_is_not_a_complete_census(timeout, expected):
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A), renderer="playwright_chromium", traversal={
        "scrolls_attempted": 3, "scroll_height_stable": True, "requests_attempted": 12,
        "requests_blocked": 0, "bytes_received": 1024, "limits_hit": ["scroll_limit"], "network_failures": [],
    })})
    result = await crawl_author_catalogue(AUTHOR, mode="browser", max_scrolls=3, timeout_seconds=timeout, fetcher=fetcher)
    assert fetcher.calls[0][1]["max_scrolls"] == 3
    assert expected - 2 <= fetcher.calls[0][1]["timeout_seconds"] <= expected
    assert result["limits"]["timeout_seconds"] == expected
    assert fetcher.calls[0][1]["interaction_profile"] == "amazon_author"
    assert result["status"] == "partial"
    assert result["completeness"]["browser_end_observations"][0]["scroll_height_stable"] is True
    assert result["completeness"]["catalogue_complete"] is False


@pytest.mark.asyncio
async def test_browser_short_remaining_deadline_is_an_integer():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A))})
    result = await crawl_author_catalogue(AUTHOR, mode="browser", timeout_seconds=10, fetcher=fetcher)
    timeout = fetcher.calls[0][1]["timeout_seconds"]
    assert isinstance(timeout, int)
    assert 5 <= timeout <= 10
    assert result["coverage"]["unique_listing_candidates"] == 1


@pytest.mark.asyncio
async def test_cumulative_browser_links_preserve_virtualized_products_without_author_claim():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_B), traversal={
        "observed_links": [
            {"url": product_url(ASIN_A), "text": "Earlier visible product"},
            {"url": product_url(ASIN_B), "text": "Still visible"},
            {"url": "https://www.amazon.co.uk/dp/" + ASIN_C, "text": "Foreign"},
            {"url": "https://amazon.com.evil.example/dp/" + ASIN_D, "text": "Unsafe"},
        ],
        "scroll_height_stable": True,
    })})
    result = await crawl_author_catalogue(AUTHOR, mode="browser", fetcher=fetcher)
    assert {item["asin"] for item in result["items"]} == {ASIN_A, ASIN_B}
    old_product = next(item for item in result["items"] if item["asin"] == ASIN_A)
    assert old_product["discovered_on"][0]["basis"] == "observed_browser_product_link"
    assert old_product["author_match"]["confirmed"] is False
    assert result["coverage"]["author_attributed_candidates"] == 0


@pytest.mark.asyncio
async def test_browser_load_more_is_unexpanded_when_renderer_only_scrolled():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, extra="<button>Load more books</button>"), traversal={"scroll_height_stable": True})})
    result = await crawl_author_catalogue(AUTHOR, mode="browser", fetcher=fetcher)
    assert result["status"] == "partial"
    assert "dynamic_controls_unexpanded" in result["completeness"]["stop_reasons"]
    assert result["completeness"]["observed_pagination_exhausted"] is False


@pytest.mark.asyncio
async def test_blocked_first_page_has_no_exhaustion_evidence():
    fetcher = Fetcher({AUTHOR: {"status": "blocked", "error_code": "target_blocked"}})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert result["status"] == "error"
    assert result["coverage"]["catalogue_pages_succeeded"] == 0
    assert result["completeness"]["observed_pagination_exhausted"] is False


@pytest.mark.asyncio
async def test_source_truncation_and_parser_link_caps_propagate(monkeypatch):
    from aster_search import books
    monkeypatch.setattr(books, "MAX_DISCOVERY_LINKS", 1)
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, ASIN_B), truncated=True, completeness="partial")})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert result["status"] == "partial"
    assert set(result["completeness"]["stop_reasons"]) >= {"catalogue_link_scan_limit", "source_partial_content", "truncated_page"}
    assert result["completeness"]["observed_pagination_exhausted"] is False


@pytest.mark.asyncio
async def test_parser_control_cap_propagates(monkeypatch):
    from aster_search import books
    monkeypatch.setattr(books, "MAX_DISCOVERY_CONTROLS", 1)
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, extra="<button>Other</button><button>Load more</button>"))})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert result["status"] == "partial"
    assert "catalogue_control_scan_limit" in result["completeness"]["stop_reasons"]


@pytest.mark.asyncio
async def test_static_load_more_control_is_reported_as_unexpanded():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A, extra="<button>Load more books</button>"))})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher)
    assert result["status"] == "partial"
    assert "dynamic_controls_unexpanded" in result["completeness"]["stop_reasons"]
    assert result["completeness"]["observed_pagination_exhausted"] is False


@pytest.mark.asyncio
async def test_metadata_description_is_bounded_with_explicit_truncation():
    fetcher = Fetcher({AUTHOR: document(AUTHOR, page(ASIN_A)),
                       product_url(ASIN_A): document(product_url(ASIN_A), product(ASIN_A, description="x" * 8000))})
    result = await crawl_author_catalogue(AUTHOR, include_metadata=True, fetcher=fetcher)
    metadata = result["items"][0]["metadata"]
    assert len(metadata["work"]["description"]) == 4000
    assert metadata["work"]["description_truncated"] is True
    assert metadata["catalogue_output_limits"]["review_bodies_included"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    {"max_pages": 0}, {"max_pages": 21}, {"max_pages": True},
    {"max_books": 1001}, {"max_scrolls": 11}, {"timeout_seconds": 601},
    {"mode": "browser", "timeout_seconds": 1201},
    {"expected_asins": []}, {"expected_asins": ["not-an-asin"]},
    {"mode": "unbounded"}, {"include_metadata": "yes"},
])
async def test_invalid_limits_references_and_modes_make_no_requests(options):
    fetcher = Fetcher({})
    result = await crawl_author_catalogue(AUTHOR, fetcher=fetcher, **options)
    assert result["status"] == "error"
    assert fetcher.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://amazon.com.evil.example/stores/Example/author/B0AUTH0001",
    "https://www.amazon.com/s?k=Example+Author",
    "https://www.amazon.com/stores/Example/author/B0AUTH0001/../page",
    AUTHOR + "?authorId=B0AUTH0002",
])
async def test_author_identity_is_required_before_fetching(url):
    fetcher = Fetcher({})
    result = await crawl_author_catalogue(url, fetcher=fetcher)
    assert result["status"] == "error"
    assert fetcher.calls == []


@pytest.mark.parametrize("status", ["ok", "blocked"])
async def test_zero_dom_grid_evidence_survives_without_promoting_listings(status):
    profile = {"source_url": AUTHOR, "marketplace": "amazon.com", "author_id": "B0AUTH0001",
               "cards": [], "allbooks_identifiers": {"distinct_listed_count": 1,
               "listed_primary_asins": [{"asin": ASIN_A, "observed_as_card_primary": False}]}}
    saved = document(AUTHOR, "<html><body>Catalogue</body></html>", author_catalogue=profile)
    saved["status"] = status
    if status == "blocked":
        saved.pop("html")
        saved["error_code"] = "target_challenge"
    source = Fetcher({AUTHOR: saved})
    result = await crawl_author_catalogue(AUTHOR, mode="browser", include_metadata=True, fetcher=source)
    assert len(source.calls) == 1
    assert result["items"] == [] and result["author_cards"] == []
    observed, = result["author_profile_observations"]
    assert observed["retrieval_status"] == status
    assert observed["allbooks_identifiers"] == profile["allbooks_identifiers"]
    assert result["coverage"]["catalogue_complete"] is False


@pytest.mark.parametrize("code", ["catalogue_read_blocked", "catalogue_access_denied"])
async def test_read_denial_stops_followup_even_if_existing_html_is_usable(code):
    capture = document(AUTHOR, page(ASIN_A, next_url=SECOND), traversal={"catalogue_error": code})
    fetcher = Fetcher({AUTHOR: capture})
    result = await crawl_author_catalogue(AUTHOR, mode="browser", include_metadata=True, fetcher=fetcher)
    assert [url for url, _ in fetcher.calls] == [AUTHOR]
    assert result["pages"][0]["catalogue_read_denied"] is True
    assert result["items"][0]["asin"] == ASIN_A
    assert "blocked_page" in result["completeness"]["stop_reasons"]
    assert result["coverage"]["pending_metadata_candidates"] == 1
