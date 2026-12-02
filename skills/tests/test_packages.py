import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1]
OFFER = SKILLS / "amazon-offer-check" / "scripts" / "check_offer.py"
AUDIT = SKILLS / "amazon-author-catalogue" / "scripts" / "audit_catalogue.py"
ASIN, OTHER, PARENT = "B0TEST0001", "B0TEST0002", "B0TEST0003"
URL = f"https://www.amazon.com.tr/dp/{ASIN}"
AUTHOR = "https://www.amazon.com/stores/-/author/B0TEST0004"


def cli(script, *args):
    command = subprocess.run([sys.executable, str(script), *map(str, args)],
                             capture_output=True, text=True, check=False)
    return command.returncode, json.loads(command.stdout)


@pytest.mark.parametrize(("canonical", "form_asin", "expected"), [
    (ASIN, ASIN, "matched"),
    (PARENT, ASIN, "matched"),
    (PARENT, OTHER, "conflict"),
    ("B0TEST0009", ASIN, "conflict"),
])
def test_purchase_identity_and_stock(tmp_path, canonical, form_asin, expected):
    fixture = tmp_path / "source.html"
    family = {
        "parentAsin": PARENT,
        "currentAsin": ASIN,
        "dimensions": ["size_name", "color_name"],
        "dimensionToAsinMap": {"0_0": ASIN, "1_0": OTHER},
        "dimensionValuesDisplayData": {ASIN: ["45 EU", "Blue"], OTHER: ["44 EU", "Blue"]},
    }
    fields = ",\n".join(f'  "{key}": {json.dumps(value)}' for key, value in family.items())
    fixture.write_text(f"""<html>
      <head><link rel="canonical" href="https://www.amazon.com.tr/dp/{canonical}"></head>
      <body><main id="ppd"><h1 id="productTitle">Synthetic footwear</h1>
      <div id="twister_feature_div"><script>
      P.register('twister-js-init-dpx-data', function () {{
        var dataToReturn = {{
{fields}
    }};
        return dataToReturn;
      }});
      </script></div>
      <div id="qualifiedBuybox"><form id="addToCart">
        <input id="ASIN" name="ASIN" value="{form_asin}">
        <span class="priceToPay"><span class="a-offscreen">4.799,00 TL</span></span>
        <div id="availability"><span>Stokta sadece 1 adet kaldı</span></div>
        <a id="sellerProfileTriggerId" href="/sp?seller=123&amp;asin={form_asin}">Fixture Seller</a>
      </form></div></main></body></html>""", encoding="utf-8")
    code, result = cli(OFFER, "--url", URL, "--html", fixture, "--final-url", URL,
                       "--observed-at", "2026-11-29T10:00:00Z")
    assert code == 0 and result["source_mode"] == "caller_supplied_html"
    product = result["observation"]
    assert product["identity"] == expected
    assert product["identity_diagnostics"]["requested_asin"] == ASIN
    if expected == "conflict":
        assert product["primary_offer"] is None
    else:
        assert product["primary_offer"]["availability_state"] == "in_stock"
        assert product["primary_offer"]["price"]["currency"] == "TRY"
        assert product["selected_variant"]["asin"] == ASIN


def test_saved_offer_requires_final_url(tmp_path):
    fixture = tmp_path / "saved.html"
    fixture.write_text("<p>Public product</p>")
    code, result = cli(OFFER, "--url", URL, "--html", fixture)
    assert code == 2 and "actual final" in result["error"]


def test_catalogue_counts_grouped_formats_and_separates_dates(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    base = {
        "author_url": AUTHOR, "captured_at": "2026-11-28T10:00:00Z", "reported_titles": 3,
        "cards": [{"card_id": "one", "primary_asin": ASIN, "linked_asins": [OTHER]}],
        "listed_asins": [ASIN, OTHER, PARENT],
    }
    first.write_text(json.dumps(base))
    second.write_text(json.dumps({
        **base, "captured_at": "2026-11-29T10:00:00Z", "reported_titles": 1,
        "cards": [{"card_id": "two", "primary_asin": PARENT}], "end_evidence": "last-grid.html",
    }))
    code, result = cli(AUDIT, first)
    assert code == 0 and result["observed_cards"] == 1
    assert result["coverage"] == "end_unproven"
    assert result["format_asins_without_own_card"] == [OTHER]
    assert result["listed_asins_without_card_or_format_link"] == [PARENT]
    code, result = cli(AUDIT, second, "--baseline", first)
    assert code == 0 and result["coverage"] == "caller_supplied_end_evidence"
    assert result["baseline_comparison"]["observed_only_in_baseline"] == [ASIN]


def test_catalogue_duplicate_cards_do_not_inflate_counts(tmp_path):
    capture = tmp_path / "duplicate.json"
    item = {"card_id": "duplicate", "primary_asin": ASIN}
    capture.write_text(json.dumps({
        "author_url": AUTHOR, "captured_at": "2026-11-29T10:00:00Z", "cards": [item, item],
    }))
    code, result = cli(AUDIT, capture)
    assert code == 2 and "distinct" in result["error"]


def test_seller_feedback_audit(tmp_path):
    script = SKILLS / "amazon-offer-check" / "scripts" / "audit_seller_feedback.py"
    capture = tmp_path / "seller.json"
    feedback = {
        "scope": "Lifetime", "coverage": "complete",
        "summary": {"lifetime_count": 2}, "observed_count": 2,
        "duplicate_count": 0, "has_next_page": False, "error": None,
        "pages": [{"page": 1, "rows": 1, "has_next": True, "sha256": "a" * 64},
                  {"page": 2, "rows": 1, "has_next": False, "sha256": "b" * 64}],
        "records": [{"rating": 5, "page": 1}, {"rating": 1, "page": 2}],
    }
    result = {"status": "ok", "seller_feedback": feedback}
    capture.write_text(json.dumps(result))
    code, report = cli(script, capture)
    assert code == 0 and report["coverage"] == "caller_supplied_complete_receipts"
    assert report["star_counts"]["5"] == report["star_counts"]["1"] == 1
    feedback["has_next_page"] = True
    capture.write_text(json.dumps(result))
    assert cli(script, capture)[1]["coverage"] == "partial"
