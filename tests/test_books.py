"""Synthetic fixtures exercise identity, missing-data and comparison failure modes."""

from copy import deepcopy
from pathlib import Path

import pytest

from aster_search.books import (
    discover_book_links,
    extract_book_metadata,
    rank_author_books,
    validate_isbn,
)

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://www.amazon.com/dp/B0TEST0001?tag=tracking&ref=example"


@pytest.mark.parametrize(
    ("value", "valid", "kind", "isbn10", "isbn13"),
    [
        ("0-306-40615-2", True, "ISBN-10", "0306406152", "9780306406157"),
        ("0-8044-2957-X", True, "ISBN-10", "080442957X", "9780804429573"),
        ("978-0-306-40615-7", True, "ISBN-13", "0306406152", "9780306406157"),
        ("979-8-19959-973-3", True, "ISBN-13", None, "9798199599733"),
        ("979-8-19959-973-4", False, None, None, None),
        ("9780306406158", False, None, None, None),
        ("B0TEST0001", False, None, None, None),
        ("0000000000000", False, None, None, None),
        (9780306406157, False, None, None, None),
        (True, False, None, None, None),
    ],
)
def test_isbn_checksum_and_979_conversion(value, valid, kind, isbn10, isbn13):
    result = validate_isbn(value)
    assert result["valid"] is valid
    assert result["kind"] == kind
    assert result["isbn_10"] == isbn10
    assert result["isbn_13"] == isbn13
    assert result["assignment_verified"] is False


def test_extract_identity_ratings_and_review_count_separately():
    result = extract_book_metadata((FIXTURES / "book_product.html").read_text(), URL)
    assert result["status"] == "ok"
    assert result["work"]["title"] == "Synthetic Field Guide"
    assert result["work"]["authors"] == ["Example Author"]
    assert result["work"]["description"] == "An original synthetic description for parser tests."
    assert result["edition"]["asin"] == "B0TEST0001"
    assert result["edition"]["isbn_10"] == "0306406152"
    assert result["edition"]["isbn_13"] == "9780306406157"
    assert result["edition"]["format"] == "Paperback"
    assert result["edition"]["page_count"] == 120
    assert result["listing"]["canonical_url"] == "https://www.amazon.com/dp/B0TEST0001"
    assert result["listing"]["availability"] == "in_stock"
    assert result["listing"]["purchase_eligibility"] == "unknown"
    assert result["ratings"]["rating_count"] == 1234
    assert result["ratings"]["review_count"] == 81
    assert result["ratings"]["average"] == 4.6
    assert result["ratings"]["star_distribution"] == {"5": 75.0, "4": 15.0}
    assert result["ratings"]["scope"] == "unknown"
    assert result["ratings"]["shared_group_id"] is None
    assert len(result["reviews"]) == 1
    assert result["reviews"][0]["verified_purchase"] is None
    assert result["completeness"]["reviews_complete"] is False
    assert result["provenance"]["live_fetch_verified"] is False
    assert result["identity_verified"] is False


def test_missing_values_are_unknown_and_no_purchased_availability_inference():
    html = '<span id="productTitle">Kindle Test</span><div id="tmmSwatches"><span class="selected"><span class="a-button-text">Kindle Edition</span></span></div>'
    result = extract_book_metadata(html, URL)
    assert result["edition"]["format"] == "Kindle"
    assert result["edition"]["isbn_10"] is None
    assert result["edition"]["isbn_13"] is None
    assert result["listing"]["availability"] == "unknown"
    assert result["ratings"]["rating_count"] is None
    assert result["ratings"]["review_count"] is None
    assert result["ratings"]["average"] is None


def test_html_count_label_is_ratings_not_written_reviews():
    html = '<span id="productTitle">HTML Book</span><span id="acrCustomerReviewText">1,234 global ratings</span><span id="acrPopover"><span class="a-icon-alt">4.6 out of 5 stars</span></span>'
    result = extract_book_metadata(html, URL)
    assert result["ratings"]["rating_count"] == 1234
    assert result["ratings"]["review_count"] is None
    assert result["ratings"]["average"] == 4.6


@pytest.mark.parametrize("label, ratings, reviews", [
    ("100 total ratings, 12 with reviews", 100, 12),
    ("1,234 customer reviews", None, 1234),
    ("1,234", None, None),
])
def test_count_meaning_comes_from_label_not_dom_id(label, ratings, reviews):
    html = f'<span id="productTitle">Book</span><span id="acrCustomerReviewText">{label}</span>'
    result = extract_book_metadata(html, URL)
    assert result["ratings"]["rating_count"] == ratings
    assert result["ratings"]["review_count"] == reviews


def test_localized_rating_numbers():
    html = '<span id="productTitle">HTML Book</span><span id="acrCustomerReviewText">1.234 değerlendirme</span><span id="acrPopover"><span class="a-icon-alt">5 yıldız üzerinden 4,6</span></span>'
    result = extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")
    assert result["ratings"]["rating_count"] == 1234
    assert result["ratings"]["average"] == 4.6


def test_turkish_selected_format_and_localized_product_details_keep_edition_scope():
    html = '''
    <span id="productTitle">Örnek Gezi Kitabı</span><input id="ASIN" value="B0TEST0001">
    <div id="tmmSwatches">
      <div class="swatchElement unselected"><a class="a-button-text" href="/dp/B0TEST0002">
        <span class="slot-title">Ciltli Kapak</span> ISBN 9780306406157
      </a></div>
      <div class="swatchElement selected"><a class="a-button-text" aria-checked="true">
        <span class="slot-title">Ciltsiz</span><span>100,00 TL</span>
      </a></div>
    </div>
    <div id="detailBullets_feature_div"><ul>
      <li><span class="a-text-bold">Yayıncı ‏ : ‎</span><span>Örnek Yayınları</span></li>
      <li><span class="a-text-bold">Yayınlanma Tarihi ‏ : ‎</span><span>4 Ocak 2026</span></li>
      <li><span class="a-text-bold">Dil ‏ : ‎</span><span>Türkçe</span></li>
      <li><span class="a-text-bold">ISBN-13 ‏ : ‎</span><span>979-10-90636-07-1</span></li>
      <li><span class="a-text-bold">Boyutlar ‏ : ‎</span><span>15 x 2 x 23 cm</span></li>
    </ul></div>
    <div id="availability">Stokta var</div>
    '''
    result = extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")
    assert result["edition"]["format"] == "Paperback"
    assert result["edition"]["publisher"] == "Örnek Yayınları"
    assert result["edition"]["publication_date"] == "4 Ocak 2026"
    assert result["work"]["language"] == "Türkçe"
    assert result["edition"]["isbn_13"] == "9791090636071"
    assert result["edition"]["isbn_10"] is None
    assert result["edition"]["page_count"] is None
    assert result["listing"]["availability"] == "in_stock"
    assert result["listing"]["availability_evidence"] == "Stokta var"
    assert result["listing"]["purchase_eligibility"] == "unknown"
    assert result["provenance"]["fields"]["edition.format"] == "html.selected_format"
    assert result["provenance"]["fields"]["edition.publisher"] == "html.details.yayinci"
    assert result["provenance"]["fields"]["listing.availability"] == "html.availability"


def test_turkish_rpi_detail_labels_handle_dotted_i_without_changing_values():
    html = '''<span id="productTitle">Synthetic localized book</span>
    <div id="tmmSwatches"><a aria-checked="true"><span class="slot-title">CİLTSİZ</span></a></div>
    <div id="rpi-attribute-language" class="rpi-attribute-content">
      <div class="rpi-attribute-label">DİL</div><div class="rpi-attribute-value">İngilizce</div>
    </div>
    <div id="rpi-attribute-book_details-publication_date" class="rpi-attribute-content">
      <div class="rpi-attribute-label">YAYINLANMA TARİHİ</div><div class="rpi-attribute-value">2 Mayıs 2026</div>
    </div>
    <div id="rpi-attribute-book_details-print_length" class="rpi-attribute-content">
      <div class="rpi-attribute-label">Baskı Uzunluğu</div><div class="rpi-attribute-value">321 sayfa</div>
    </div>
    <p>A recommendation elsewhere has 999 pages.</p>'''
    result = extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")
    assert result["edition"]["format"] == "Paperback"
    assert result["edition"]["publication_date"] == "2 Mayıs 2026"
    assert result["edition"]["page_count"] == 321
    assert result["work"]["language"] == "İngilizce"
    assert result["edition"]["publisher"] is None
    assert result["edition"]["isbn_13"] is None


@pytest.mark.parametrize("stock, expected", [
    ("Stokta var", "in_stock"),
    ("STOKTA VAR.", "in_stock"),
    ("Stokta yok", "out_of_stock"),
    ("Şu anda mevcut değil.", "out_of_stock"),
    ("Stokta yok. Benzer ürünler stokta var.", "out_of_stock"),
    ("Ön sipariş", "preorder"),
    ("Stok durumu bilinmiyor.", "unknown"),
    ("Stokta var mı?", "unknown"),
    ("Bu ürün için stokta var ifadesi gösterilmiyor.", "unknown"),
])
def test_turkish_stock_state_is_explicit_and_unknown_is_preserved(stock, expected):
    html = f'<span id="productTitle">Synthetic book</span><div id="availability">{stock}</div>'
    result = extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")
    assert result["listing"]["availability"] == expected
    assert result["listing"]["availability_evidence"] == stock
    assert result["listing"]["purchase_eligibility"] == "unknown"


def test_turkish_stock_does_not_override_identity_conflict_or_description_only_text():
    html = '<span id="productTitle">Synthetic book</span><input id="ASIN" value="B0TEST0002"><div id="availability">Stokta var</div>'
    result = extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")
    assert result["identity_conflict"] is True
    assert result["listing"]["availability"] == "unknown"
    assert "listing.availability" not in result["provenance"]["fields"]
    html = '<span id="productTitle">Synthetic book</span><div id="bookDescription_feature_div">Stokta var</div>'
    assert extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")["listing"]["availability"] == "unknown"


def test_page_count_does_not_take_another_binding_when_current_format_is_known():
    html = '''<span id="productTitle">Synthetic book</span>
    <div id="tmmSwatches"><div class="selected"><span class="a-button-text">Kindle Edition</span></div></div>
    <div id="detailBullets_feature_div"><li><b class="a-text-bold">Ciltli Kapak:</b>400 sayfa</li></div>'''
    result = extract_book_metadata(html, "https://www.amazon.com.tr/dp/B0TEST0001")
    assert result["edition"]["format"] == "Kindle"
    assert result["edition"]["page_count"] is None


@pytest.mark.parametrize("rating_text", ["4,5 sur 5 étoiles", "5つ星のうち4.5", "4,5 von 5 Sternen", "4.5 out of 5 stars"])
def test_international_rating_does_not_read_denominator_as_average(rating_text):
    html = f'<span id="productTitle">Book</span><span id="acrPopover"><span class="a-icon-alt">{rating_text}</span></span>'
    assert extract_book_metadata(html, URL)["ratings"]["average"] == 4.5


@pytest.mark.parametrize("aggregate", [
    '{"ratingValue":4.5,"bestRating":10}',
    '{"ratingValue":4.5,"worstRating":2}',
    '{"ratingValue":"-1"}',
    '{"ratingValue":4.5,"bestRating":true}',
])
def test_invalid_or_incompatible_rating_scale_is_unknown(aggregate):
    html = '<span id="productTitle">Book</span><script type="application/ld+json">{"@type":"Book","aggregateRating":' + aggregate + '}</script>'
    assert extract_book_metadata(html, URL)["ratings"]["average"] is None


def test_reviews_do_not_imply_exhaustive_count_or_false_unverified_badge():
    html = '<span id="productTitle">Review Book</span><div data-hook="review" id="RTEST"><a data-hook="review-title" href="/gp/customer-reviews/RTEST">Review</a><span data-hook="review-body">Entirely synthetic.</span><span data-hook="review-star-rating">4.0 out of 5</span><span class="a-profile-name">Sample reader</span><span data-hook="review-date">Reviewed on 1 January 2026</span></div>'
    result = extract_book_metadata(html, URL)
    assert len(result["reviews"]) == 1
    assert result["ratings"]["review_count"] is None
    assert result["reviews"][0]["source_url"] == "https://www.amazon.com/gp/customer-reviews/RTEST"
    assert result["reviews"][0]["verified_purchase"] is None


@pytest.mark.parametrize("url", [
    "https://amazon.com.evil.test/dp/B0TEST0001",
    "https://amazon.com@evil.test/dp/B0TEST0001",
    "https://user:pass@amazon.com/dp/B0TEST0001",
    "file:///amazon.com/dp/B0TEST0001",
    "https://amazon.com:8443/dp/B0TEST0001",
    "https://www.amazon.com\\@127.0.0.1/dp/B0TEST0001",
])
def test_reject_lookalike_or_unsupported_urls(url):
    assert extract_book_metadata("<html></html>", url)["status"] == "error"
    assert discover_book_links("<html></html>", url)["status"] == "error"


def test_block_page_does_not_mean_book_unavailable():
    result = extract_book_metadata("<title>Robot Check</title><input id='captchacharacters'>", URL)
    assert result["status"] == "blocked"
    assert result["availability"] == "unknown"
    result = discover_book_links("<title>Robot Check</title>", URL)
    assert result["items"] == []
    assert result["completeness"]["status"] == "unknown"


def test_product_identity_conflict_is_flagged():
    html = '<span id="productTitle">Book</span><input id="ASIN" value="B0TEST0002"><div id="availability">In Stock</div>'
    result = extract_book_metadata(html, URL)
    assert result["identity_conflict"] is True
    assert result["status"] == "partial"
    assert result["listing"]["availability"] == "unknown"
    assert result["edition"]["asin"] == "B0TEST0001"


def test_recommendation_jsonld_cannot_replace_requested_book():
    html = '<span id="productTitle">Actual Book</span><script type="application/ld+json">{"@type":"Book","name":"Recommendation","sku":"B0TEST0002","aggregateRating":{"ratingCount":999}}</script>'
    result = extract_book_metadata(html, URL)
    assert result["work"]["title"] == "Actual Book"
    assert result["ratings"]["rating_count"] is None
    assert result["warnings"]


def test_invalid_isbn_is_not_accepted():
    html = '<span id="productTitle">Book</span><div id="detailBullets_feature_div"><li><b class="a-text-bold">ISBN-13 :</b>9798199599734</li></div>'
    result = extract_book_metadata(html, URL)
    assert result["edition"]["isbn_13"] is None
    assert result["warnings"]


def test_979_isbn_has_no_invented_isbn10():
    html = '<span id="productTitle">Book</span><script type="application/ld+json">{"@type":"Book","isbn":"9798199599733"}</script>'
    result = extract_book_metadata(html, URL)
    assert result["edition"]["isbn_13"] == "9798199599733"
    assert result["edition"]["isbn_10"] is None


def test_discovery_deduplicates_asins_without_claiming_complete_or_foreign_availability():
    result = discover_book_links((FIXTURES / "author_page.html").read_text(), "https://www.amazon.com/stores/-/author/B0AUTHOR01")
    assert len(result["items"]) == 3
    assert {item["asin"] for item in result["items"]} == {"B0TEST0001", "B0TEST0002", "B0TEST0005"}
    assert all(item["author_match"] == "unverified" for item in result["items"])
    assert result["next_pages"] == ["https://www.amazon.com/stores/page/example?page=2"]
    assert result["completeness"]["has_more_controls"] is True
    assert result["completeness"]["end_reached"] is False
    assert result["completeness"]["catalogue_total"] is None


def record(asin="B0TEST0001", title="Synthetic A", count=100, average=4.5, market="amazon.com", work_id=None, shared=None):
    return {
        "status": "ok", "marketplace": market,
        "work": {"title": title, "work_id": work_id, "authors": ["Example Author"]},
        "edition": {"asin": asin, "format": "Paperback"},
        "listing": {"canonical_url": f"https://www.{market}/dp/{asin}"},
        "ratings": {"rating_count": count, "average": average, "review_count": None, "shared_group_id": shared},
    }


def test_rankings_are_metric_specific_with_ties_and_input_coverage():
    records = [record(), record("B0TEST0002", "Synthetic B"), record("B0TEST0003", count=None)]
    result = rank_author_books(records)
    assert result["status"] == "ok"
    assert result["tied_first"] is True
    assert len(result["winners"]) == 2
    assert result["coverage"]["input_records"] == 3
    assert result["coverage"]["eligible_records"] == 2
    assert result["coverage"]["catalogue_complete"] is False
    assert result["coverage"]["catalogue_total"] is None
    assert result["excluded"][0]["reason"] == "metric_missing_invalid_or_insufficient_evidence"
    assert "Most rated" in result["meaning"]


def test_highest_rated_requires_sample_and_never_arithmetically_averages():
    records = [record(count=100, average=4.5), record("B0TEST0002", "Five stars once", count=1, average=5), record("B0TEST0003", "Third", count=12, average=4.8)]
    result = rank_author_books(records, metric="highest_rated", min_ratings=10)
    assert result["winners"][0]["title"] == "Third"
    assert result["coverage"]["excluded_records"] == 1


def test_shared_and_work_groups_are_not_summed_even_with_transitive_duplicates():
    records = [
        record(count=100, work_id="work-a", shared="reviews-1"),
        record("B0TEST0002", count=100, work_id="work-a"),
        record("B0TEST0003", count=100, work_id="work-b", shared="reviews-1"),
        record("B0TEST0004", title="Other", count=150, work_id="work-c"),
    ]
    result = rank_author_books(records)
    assert len(result["rankings"]) == 2
    assert result["winners"][0]["title"] == "Other"
    shared_group = result["rankings"][1]
    assert shared_group["score"] == 100
    assert shared_group["observations_in_group"] == 3
    assert shared_group["ambiguous_work_group"] is True


def test_duplicate_observations_of_same_asin_are_one_group():
    result = rank_author_books([record(count=100), record(count=100)])
    assert result["coverage"]["comparison_groups"] == 1
    assert result["winners"][0]["score"] == 100


def test_highest_rated_work_uses_largest_sample_not_most_flattering_edition():
    records = [record(count=100, average=4.2, work_id="a"), record("B0TEST0002", count=11, average=5.0, work_id="a"), record("B0TEST0003", title="Other", count=20, average=4.5)]
    result = rank_author_books(records, metric="highest_rated")
    assert result["winners"][0]["title"] == "Other"
    assert result["rankings"][1]["score"] == 4.2


@pytest.mark.parametrize("bad", [-1, "-12", "−12", True, float("nan"), float("inf"), "1.2K", "9" * 5000])
def test_invalid_counts_cannot_win(bad):
    result = rank_author_books([record(count=bad), record("B0TEST0002", title="Valid", count=3)])
    assert result["winners"][0]["title"] == "Valid"
    assert result["coverage"]["eligible_records"] == 1


def test_markets_and_blocked_records_are_not_mixed():
    blocked = record("B0TEST0003", count=999)
    blocked["status"] = "blocked"
    result = rank_author_books([record(count=10), record("B0TEST0002", count=1000, market="amazon.co.uk"), blocked])
    assert result["winners"][0]["score"] == 10
    assert result["coverage"]["excluded_records"] == 2


@pytest.mark.parametrize("mutation", [
    {"listing": {"marketplace": "amazon.de"}},
    {"listing": {"canonical_url": "https://www.amazon.de/dp/B0TEST0002"}},
    {"listing": {"canonical_url": "https://www.amazon.com/dp/B0TEST0002"}},
    {"source_url": "https://www.amazon.com/dp/B0TEST0002"},
    {"source_url": "https://amazon.com.evil.example/dp/B0TEST0001"},
    {"asin": "B0TEST0002"},
])
def test_present_contradictory_listing_identities_are_excluded(mutation):
    supplied = record(count=1000)
    supplied.update(mutation)
    result = rank_author_books([supplied, record("B0TEST0003", title="Valid", count=3)])
    assert result["winners"][0]["title"] == "Valid"
    assert result["excluded"][0]["reason"] == "contradictory_or_invalid_identity_fields"


def test_written_reviews_are_not_replaced_by_ratings_count():
    result = rank_author_books([record(count=1000)], metric="review_count")
    assert result["status"] == "insufficient_evidence"
    assert result["rankings"] == []


def ranked(asin, rank, category="Books", book_format="Paperback", observed="2026-11-28T09:00:00Z"):
    result = record(asin)
    result["sales_rank"] = {"rank": rank, "category": category, "format": book_format, "observed_at": observed}
    return result


def test_sales_rank_lower_is_better_only_in_matching_scope():
    records = [ranked("B0TEST0001", 400), ranked("B0TEST0002", 200)]
    result = rank_author_books(records, metric="sales_rank")
    assert result["winners"][0]["asins"] == ["B0TEST0002"]
    assert result["winners"][0]["score"] == 200


@pytest.mark.parametrize("change", [
    {"category": "Books > Fiction"},
    {"format": "Kindle"},
    {"observed_at": "2026-11-01T09:00:00Z"},
])
def test_sales_rank_incompatible_scopes_refuse_to_choose(change):
    records = [ranked("B0TEST0001", 400), ranked("B0TEST0002", 200)]
    records[1]["sales_rank"].update(change)
    result = rank_author_books(records, metric="sales_rank")
    assert result["status"] == "insufficient_evidence"
    assert result["error"] == "incomparable_sales_rank_scope_or_time"
    assert result["winners"] == []


def test_naive_or_missing_sales_rank_time_is_unknown():
    result = rank_author_books([ranked("B0TEST0001", 1, observed="2026-11-28T09:00:00")], metric="sales_rank")
    assert result["status"] == "insufficient_evidence"


def test_parser_and_ranker_are_deterministic_and_do_not_mutate_input():
    html = (FIXTURES / "book_product.html").read_text()
    assert extract_book_metadata(html, URL) == extract_book_metadata(html, URL)
    records = [record()]
    original = deepcopy(records)
    assert rank_author_books(records) == rank_author_books(records)
    assert records == original
