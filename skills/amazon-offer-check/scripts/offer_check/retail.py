"""Public, target-bound retail evidence from the primary Amazon product offer."""

from __future__ import annotations

import re
from itertools import chain
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag

from .amazon_variations import MAX_VARIATIONS, variation_family, variation_options
from .identifiers import _asin, _count, _labelled_counts, _product_url, _rating

# These are the main purchasing regions, in preference order. Alternate sellers,
# comparison cards and installment widgets are deliberately outside the scope.
_BOXES = (
    "#qualifiedBuybox",
    "#desktop_qualifiedBuyBox",
    "#mobile_qualifiedBuyBox",
    "#buybox",
    "#desktop_buybox",
    "#buyBoxAccordion",
    "#mobile_buybox",
)
_ASIN_FIELDS = 'input#ASIN, input[name="ASIN"], input[name="asin"], input[name="ASIN.0"]'
_BUY_FORMS = 'form#addToCart, form#add-to-cart-form, form[action^="/gp/product/handle-buy-box/"]'
_PRICE = (
    ".apex-pricetopay-value .a-offscreen",
    ".priceToPay .a-offscreen",
    "#price_inside_buybox",
    "#newBuyBoxPrice",
    "#priceblock_ourprice",
)
_CURRENCIES = {
    "TL": "TRY",
    "₺": "TRY",
    "EUR": "EUR",
    "€": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "USD": "USD",
    "US$": "USD",
    "CA$": "CAD",
    "A$": "AUD",
    "R$": "BRL",
    "TRY": "TRY",
    "CAD": "CAD",
    "AUD": "AUD",
    "MXN": "MXN",
    "BRL": "BRL",
    "₹": "INR",
    "INR": "INR",
    "￥": "JPY",
    "¥": "JPY",
    "JPY": "JPY",
    "PLN": "PLN",
    "zł": "PLN",
    "SEK": "SEK",
}
_DOLLARS = {
    "amazon.com": "USD",
    "amazon.ca": "CAD",
    "amazon.com.au": "AUD",
    "amazon.com.mx": "MXN",
    "amazon.sg": "SGD",
}


def _visible(node: Tag) -> bool:
    """Exclude hidden, alternative and deferred purchasing regions."""
    for item in chain((node,), node.parents):
        if not isinstance(item, Tag):
            continue
        if item.name == "template" or item.has_attr("hidden") or item.get("aria-hidden") == "true":
            return False
        if {"aok-hidden", "a-popover-preload", "a-hidden"} & set(item.get("class", [])):
            return False
        if re.search(
            r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", str(item.get("style", "")), re.I
        ):
            return False
        region_id = str(item.get("id", "")).lower()
        if region_id.startswith(
            (
                "sims-",
                "similarities",
                "product-comparison",
                "comparison",
                "aod-",
                "sp_detail",
                "olp_",
                "usedbuybox",
                "sns",
                "subscribeandsave",
            )
        ) or any(
            part in region_id
            for part in ("installment", "financing", "paymentplan", "tradein", "subscription")
        ):
            return False
        if "a-carousel" in item.get("class", []):
            return False
    return True


def _direct_asins(node: Tag) -> set[str]:
    return {asin for key in ("data-asin", "data-csa-c-asin") if (asin := _asin(node.get(key)))}


def _input_asins(root: Tag, selectors: str) -> set[str]:
    return {
        asin
        for node in root.select(selectors, limit=32)
        if not node.has_attr("disabled") and _visible(node) and (asin := _asin(node.get("value")))
    }


def _belongs(node: Tag, asin: str) -> bool:
    if not _visible(node):
        return False
    for item in chain((node,), node.parents):
        if not isinstance(item, Tag):
            continue
        if _direct_asins(item) - {asin}:
            return False
        if item.name == "form" and _input_asins(item, _ASIN_FIELDS) - {asin}:
            return False
    return True


def _label(node: Tag | None, asin: str) -> str | None:
    if node is None:
        return None
    # The accessible delivery control duplicates its label in aria-hidden text.
    if node.get("id") == "contextualIngressPtLink" and node.get("aria-label"):
        return " ".join(str(node["aria-label"]).split())[:400] or None
    parts: list[str] = []
    size = 0
    for child in node.strings:
        if (
            type(child) is not NavigableString
            or child.parent is None
            or not _belongs(child.parent, asin)
        ):
            continue
        text = " ".join(child.split())
        if text:
            parts.append(text)
            size += len(text) + 1
            if size >= 400:
                break
    return " ".join(parts)[:400] or None


def _first(root: Tag, selectors: tuple[str, ...], asin: str) -> Tag | None:
    for selector in selectors:
        for node in root.select(selector, limit=16):
            if _belongs(node, asin) and _label(node, asin):
                return node
    return None


def _price(raw: str, market: str) -> dict:
    """Preserve the literal. Ambiguous numerals or currency symbols stay unparsed."""
    result = {"display": raw, "amount": None, "currency": None}
    m = re.fullmatch(r"([^\d\s.,]*)\s*(\d[\d., '\u2019\u202f]*)\s*([^\d\s.,]*)", raw)
    if not m or bool(m[1]) == bool(m[3]):
        return result
    unit = m[1] or m[3]
    currency = _DOLLARS.get(market) if unit == "$" else _CURRENCIES.get(unit)
    if not currency:
        return result
    number = m[2].strip()
    # Grouped thousands and one or two decimal places cover the currencies above.
    for sep, group in ((".", ","), (",", ".")):
        integer, dec = re.escape(group), re.escape(sep)
        match = re.fullmatch(
            rf"(\d+|\d{{1,3}}(?:[{integer} '\u2019\u202f]\d{{3}})+)(?:{dec}(\d{{1,2}}))?", number
        )
        if match:
            whole = re.sub(r"\D", "", match[1])
            result.update(amount=whole + ("." + match[2] if match[2] else ""), currency=currency)
            break
    return result


def _availability(label: str | None) -> str:
    if not label:
        return "unknown"
    t = label.lower()
    if re.search(
        r"\b(?:out of stock|not (?:currently )?in stock|no longer in stock|"
        r"(?:currently|temporarily) unavailable|stokta yok|stokta bulunmuyor|mevcut değil|"
        r"stokta (?:sadece |yalnızca )?0 adet kald[ıi])\b",
        t,
    ):
        return "out_of_stock"
    if re.search(
        r"\b(?:in stock|stokta var|stokta (?:sadece |yalnızca )?[1-9]\d* adet kald[ıi])\b",
        t,
    ):
        return "in_stock"
    return "unknown"


def _buy_form(form: Tag, market: str) -> bool:
    if not _visible(form) or form.get("aria-disabled") == "true":
        return False
    action = form.get("action")
    if not action:
        return form.get("id") in {"addToCart", "add-to-cart-form"}
    try:
        target = urlsplit(action)
        public_action = not target.netloc or target.hostname in {market, f"www.{market}"}
    except ValueError:
        return False
    return (
        public_action
        and target.scheme in {"", "https"}
        and target.path.startswith("/gp/product/handle-buy-box")
    )


def _primary_box(
    soup: Tag, asin: str, market: str
) -> tuple[Tag | None, str | None, set[str], set[str]]:
    fallback: tuple[Tag | None, str | None, set[str], set[str]] = (None, None, set(), set())
    for selector in _BOXES:
        for box in soup.select(selector, limit=8):
            if not _visible(box):
                continue
            form_ids = set().union(
                *(
                    _input_asins(form, _ASIN_FIELDS)
                    for form in box.select(_BUY_FORMS, limit=12)
                    if _buy_form(form, market)
                )
            )
            box_ids = _direct_asins(box) | {
                value
                for node in box.select("input#ASIN", limit=16)
                if node.find_parent("form") is None
                and not node.has_attr("disabled")
                and _visible(node)
                and (value := _asin(node.get("value")))
            }
            if not (form_ids or box_ids):
                continue
            if form_ids or box_ids - {asin}:
                return box, selector, form_ids, box_ids
            if fallback[0] is None:
                fallback = box, selector, form_ids, box_ids
    return fallback


def _offer(box: Tag, product: dict, selector: str) -> dict:
    asin = product["asin"]

    def field(*selectors: str) -> str | None:
        return _label(_first(box, selectors, asin), asin)

    raw_price = field(*_PRICE)
    stock = field("#availability span", "#availability", "#outOfStock")
    seller_node = _first(
        box,
        (
            "#merchantInfoFeature_feature_div #sellerProfileTriggerId",
            "#sellerProfileTriggerId",
            "#merchantInfoFeature_feature_div .offer-display-feature-text-message",
            "#tabular-buybox [tabular-attribute-name='Sold by'] .tabular-buybox-text-message",
        ),
        asin,
    )
    seller = _label(seller_node, asin)
    if seller_node and seller_node.has_attr("href"):
        try:
            linked = parse_qs(urlsplit(seller_node["href"]).query).get("asin", [])
        except ValueError:
            seller = None
        else:
            if any(_asin(value) != asin for value in linked):
                seller = None
    heading = field("#merchantInfoFeature_feature_div .offer-display-feature-label")
    ships_from = field(
        "#fulfillerInfoFeature_feature_div .offer-display-feature-text-message",
        "#tabular-buybox [tabular-attribute-name='Ships from'] .tabular-buybox-text-message",
    )
    if (
        not ships_from
        and heading
        and heading.casefold()
        in {
            "gönderici / satıcı",
            "ships from / sold by",
            "ships from and sold by",
            "versand / verkauf",
            "expédié / vendu par",
        }
    ):
        ships_from = seller
    primary_delivery = "#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE"
    delivery = _first(
        box,
        (
            primary_delivery + " [data-csa-c-delivery-time]",
            primary_delivery,
            "#deliveryBlockMessage",
            "#deliveryMessageMirId",
        ),
        asin,
    )
    return {
        "source_region": selector,
        "price": _price(raw_price, product["marketplace"]) if raw_price else None,
        "availability": stock,
        "availability_state": _availability(stock),
        "seller": seller,
        "ships_from": ships_from,
        "delivery": _label(delivery, asin),
        "delivery_window": str(delivery.get("data-csa-c-delivery-time", ""))[:200] or None
        if delivery
        else None,
        "shipping_price": str(delivery.get("data-csa-c-delivery-price", ""))[:100] or None
        if delivery
        else None,
        "delivery_location": field(
            "#contextualIngressPtLink",
            "#contextualIngressPtLabel_deliveryShortLine",
            "#contextualIngressPtLabel",
        ),
        "returns": field("#returnsInfoFeature_feature_div .offer-display-feature-text-message"),
    }


def amazon_product_observation(
    soup: BeautifulSoup, url: str, requested_url: str | None
) -> dict | None:
    product = _product_url(url)
    if not product:
        return None
    final_asin, market = product["asin"], product["marketplace"]
    primary = soup.select_one("#ppd") or soup
    canonical = soup.find("link", rel="canonical")
    declared = _product_url(canonical.get("href"), url) if canonical else None
    requested = _product_url(requested_url)
    asin = requested["asin"] if requested else final_asin
    canonical_asin = declared["asin"] if declared else None
    family = variation_family(primary)
    box, selector, forms, box_ids = _primary_box(primary, asin, market)
    differing = {a for a in (final_asin, canonical_asin) if a and a != asin}
    if any(p and p["marketplace"] != market for p in (requested, declared)):
        identity, reason = "conflict", "marketplace_mismatch"
    elif (forms | box_ids) - {asin}:
        identity, reason = "conflict", "purchase_asin_mismatch"
    elif family and family.selected_asin != asin:
        identity, reason = "conflict", "selected_variant_mismatch"
    elif differing and (
        forms != {asin} or not family or not all(family.contains(other) for other in differing)
    ):
        identity, reason = "conflict", "unverified_url_asin_mismatch"
    elif differing:
        identity, reason = "matched", "purchase_form_confirms_family_variant"
    elif box is not None or declared is not None:
        identity, reason = "matched", "purchase_region_matches" if box else "canonical_matches"
    else:
        identity, reason = "unconfirmed", "missing_identity_evidence"
    result = {
        "asin": asin,
        "marketplace": market,
        "identity": identity,
        "identity_diagnostics": {
            "reason": reason,
            "requested_asin": requested["asin"] if requested else None,
            "requested_marketplace": requested["marketplace"] if requested else None,
            "final_asin": final_asin,
            "canonical_asin": canonical_asin,
            "canonical_marketplace": declared["marketplace"] if declared else None,
            "parent_asin": family.parent_asin if family else None,
            "selected_asin": family.selected_asin if family else asin if forms == {asin} else None,
            "purchase_form_asins": sorted(forms),
            "purchase_region_asins": sorted(box_ids),
        },
        "selected_variant": None,
        "variations": [],
        "variations_truncated": False,
        "title": None,
        "primary_offer": None,
        "customer_rating": None,
        "rating_count": None,
        "written_review_count": None,
        "rating_scope": None,
    }
    if identity != "matched":
        return result
    if family:
        options = variation_options(family, market)
        result.update(
            selected_variant=options[0],
            variations=options,
            variations_truncated=len(family.children) > MAX_VARIATIONS,
        )
    result["title"] = _label(_first(primary, ("#productTitle", "#ebooksProductTitle"), asin), asin)
    if box and selector:
        offer = _offer(box, {"asin": asin, "marketplace": market}, selector)
        if any(offer[k] for k in ("price", "availability", "seller", "ships_from", "delivery")):
            result["primary_offer"] = offer
    ratings_scope = primary.select_one("#averageCustomerReviews")
    rating_asin = asin
    scope = "unknown"
    if ratings_scope and family and _direct_asins(ratings_scope) == {family.parent_asin}:
        rating_asin, scope = family.parent_asin, "family"
    if ratings_scope and _belongs(ratings_scope, rating_asin):
        stars = _first(ratings_scope, ("#acrPopover .a-icon-alt", "#acrPopover"), rating_asin)
        result["customer_rating"] = _rating(_label(stars, rating_asin))
        counts = _label(
            _first(ratings_scope, ("#acrCustomerReviewText",), rating_asin), rating_asin
        )
        result["rating_count"], result["written_review_count"] = _labelled_counts(counts)
        if result["rating_count"] is None:
            link_count = _label(
                _first(ratings_scope, ("#acrCustomerReviewLink",), rating_asin), rating_asin
            )
            if link_count and (parenthesized := re.fullmatch(r"\(([^()]{1,30})\)", link_count)):
                result["rating_count"] = _count(parenthesized[1])
        if any(
            result[k] is not None
            for k in ("customer_rating", "rating_count", "written_review_count")
        ):
            if ratings_scope.get("data-rating-scope") == "variant" and _direct_asins(
                ratings_scope
            ) == {asin}:
                scope = "variant"
            result["rating_scope"] = scope
    return result
