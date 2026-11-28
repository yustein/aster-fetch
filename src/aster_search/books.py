"""Evidence-preserving book extraction and transparent author comparisons.

These functions parse HTML supplied by the caller. They do not fetch pages, log
into Amazon, establish catalogue completeness, or establish purchase eligibility.
An edition, a marketplace listing, and a creative work are distinct identities.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

AMAZON_MARKETPLACES = frozenset(
    {
        "amazon.com", "amazon.co.uk", "amazon.ca", "amazon.de", "amazon.fr",
        "amazon.it", "amazon.es", "amazon.nl", "amazon.se", "amazon.pl",
        "amazon.com.be", "amazon.ie", "amazon.com.au", "amazon.co.jp",
        "amazon.in", "amazon.com.br", "amazon.com.mx", "amazon.com.tr",
        "amazon.ae", "amazon.sa", "amazon.eg", "amazon.sg", "amazon.co.za",
    }
)
MAX_HTML_CHARS = 5_000_000
MAX_REVIEWS = 50
MAX_DISCOVERY_LINKS = 20_000
MAX_DISCOVERY_CONTROLS = 500
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
PRODUCT_PATH_RE = re.compile(
    r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE
)


def _text(value: Any, limit: int = 20_000) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    if isinstance(value, Tag):
        value = value.get_text(" ", strip=True)
    else:
        value = str(value)
        if "<" in value:
            value = BeautifulSoup(value[:100_000], "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", value).strip()[:limit] or None


def _marketplace(value: str) -> str | None:
    host = value.lower().rstrip(".")
    for prefix in ("www.", "m.", "smile."):
        if host.startswith(prefix):
            host = host[len(prefix):]
            break
    return host if host in AMAZON_MARKETPLACES else None


def _amazon_url(value: Any, base: str | None = None) -> tuple[str, str] | None:
    if not isinstance(value, str) or len(value) > 4096:
        return None
    value = urljoin(base, value) if base else value
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 80 if parsed.scheme == "http" else 443}
            or not parsed.hostname
        ):
            return None
        market = _marketplace(parsed.hostname)
        if not market:
            return None
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, "")), market
    except ValueError:
        return None


def _asin(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 1000:
        return None
    candidate = value.strip().upper()
    return candidate if ASIN_RE.fullmatch(candidate) else None


def _product_url(value: Any, base: str | None = None) -> dict[str, str] | None:
    checked = _amazon_url(value, base)
    if not checked:
        return None
    observed, market = checked
    match = PRODUCT_PATH_RE.search(unquote(urlsplit(observed).path))
    if not match:
        return None
    asin = match.group(1).upper()
    return {
        "asin": asin,
        "marketplace": market,
        "canonical_url": f"https://www.{market}/dp/{asin}",
        "observed_url": observed,
    }


def validate_isbn(value: Any) -> dict[str, Any]:
    """Validate an ISBN and return only mathematically valid equivalents.

    ISBN-13 values beginning 979 have no ISBN-10 equivalent. A valid checksum is
    not proof that an identifier was assigned to a particular book.
    """
    result: dict[str, Any] = {
        "valid": False, "normalized": None, "kind": None,
        "isbn_10": None, "isbn_13": None,
        "assignment_verified": False,
    }
    if not isinstance(value, str):
        result["reason"] = "ISBN must be a string, preserving any leading zeroes."
        return result
    cleaned = re.sub(r"[\s\-]", "", value).upper()
    if re.fullmatch(r"[0-9]{9}[0-9X]", cleaned):
        digits = [int(c) if c != "X" else 10 for c in cleaned]
        if sum((10 - i) * digit for i, digit in enumerate(digits)) % 11 == 0:
            stem = "978" + cleaned[:9]
            check = (-sum(int(c) * (1 if i % 2 == 0 else 3)
                          for i, c in enumerate(stem))) % 10
            result.update(valid=True, normalized=cleaned, kind="ISBN-10",
                          isbn_10=cleaned, isbn_13=stem + str(check))
            return result
    elif re.fullmatch(r"97[89][0-9]{10}", cleaned):
        if sum(int(c) * (1 if i % 2 == 0 else 3)
               for i, c in enumerate(cleaned)) % 10 == 0:
            equivalent = None
            if cleaned.startswith("978"):
                stem = cleaned[3:12]
                check = (-sum((10 - i) * int(c) for i, c in enumerate(stem))) % 11
                equivalent = stem + ("X" if check == 10 else str(check))
            result.update(valid=True, normalized=cleaned, kind="ISBN-13",
                          isbn_10=equivalent, isbn_13=cleaned)
            return result
    result["reason"] = "Invalid ISBN length, prefix, characters, or checksum."
    return result


def _count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 2**53 - 1 else None
    if not isinstance(value, str) or len(value) > 1000:
        return None
    if re.search(r"[-\u2212]\s*\d", value):
        return None
    # Counts may contain grouping punctuation, but never decimal or K/M suffixes.
    match = re.search(r"(?<![\d.,])(?:\d{1,3}(?:[,.\s\u00a0\u202f']\d{3})+|\d+)(?![\d.,]|\s*[kKmMbB]\b)", value)
    if not match:
        return None
    candidate = re.sub(r"[^0-9]", "", match.group(0))
    return _count(int(candidate)) if candidate and len(candidate) <= 16 else None


def _rating(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        raw = value.strip()
        if re.search(r"[-\u2212]\s*\d", raw):
            return None
        if re.fullmatch(r"\d+(?:[.,]\d+)?", raw):
            value = raw.replace(",", ".")
        else:
            number = r"(\d+(?:[.,]\d+)?)"
            patterns = [
                rf"5\s+yıldız\s+üzerinden\s+{number}",
                rf"5\s*つ星(?:のうち)?\s*{number}",
                rf"{number}\s*(?:out of|sur|von|su|de|av|op|/)\s*5(?:[.,]0)?(?:\D|$)",
                rf"^{number}\s*(?:stars?|étoiles|Sterne|yıldız)(?:\D|$)",
            ]
            match = next((match for pattern in patterns if (match := re.search(pattern, raw, re.I))), None)
            if not match:
                return None
            value = match.group(1).replace(",", ".")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 5 else None


def _five_star_scale(value: dict[str, Any]) -> bool:
    """Reject incompatible structured scales instead of mislabelling /10 as /5."""
    try:
        best = value.get("bestRating", 5)
        worst = value.get("worstRating", 1)
        if isinstance(best, bool) or isinstance(worst, bool):
            return False
        return float(best) == 5 and float(worst) in {0, 1}
    except (TypeError, ValueError, OverflowError):
        return False


def _labelled_counts(value: str | None) -> tuple[int | None, int | None]:
    if not value:
        return None, None
    number = r"(\d{1,3}(?:[,.\s\u00a0\u202f']\d{3})+|\d+)"
    ratings = re.search(
        number + r"\s*(?:(?:global|total|customer)\s+)?(?:ratings?|değerlendirme|évaluations?|Bewertungen|valutazioni)\b",
        value, re.I,
    )
    reviews = re.search(
        number + r"\s*(?:(?:global|total|customer|written|with)\s+)?(?:reviews?|yorum|Rezensionen)\b",
        value, re.I,
    )
    return (_count(ratings.group(1)) if ratings else None,
            _count(reviews.group(1)) if reviews else None)


def _jsonld_nodes(soup: BeautifulSoup) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 12 or len(nodes) >= 1000:
            return
        if isinstance(value, list):
            for child in value[:1000]:
                visit(child, depth + 1)
        elif isinstance(value, dict):
            if "@type" in value:
                nodes.append(value)
            for key in ("@graph", "mainEntity", "itemListElement", "item"):
                if key in value:
                    visit(value[key], depth + 1)

    for script in soup.select('script[type="application/ld+json"]')[:100]:
        raw = script.string or script.get_text()
        if len(raw) > 1_000_000:
            continue
        try:
            visit(json.loads(raw))
        except (ValueError, RecursionError):
            continue
    return nodes


def _types(node: dict[str, Any]) -> set[str]:
    value = node.get("@type", [])
    values = value if isinstance(value, list) else [value]
    return {item.rsplit("/", 1)[-1] for item in values if isinstance(item, str)}


def _names(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    names = [_text(item.get("name") if isinstance(item, dict) else item, 300) for item in values]
    return list(dict.fromkeys(name for name in names if name))


def _first_text(soup: BeautifulSoup, selectors: list[str], limit: int = 20_000) -> str | None:
    for selector in selectors:
        node = soup.select_one(selector)
        if node and (value := _text(node, limit)):
            return value
    return None


def _detail_key(value: str) -> str:
    # Turkish display labels can contain dotted/dotless I in either case. This
    # normalization is for comparing labels only; observed values stay intact.
    return value.casefold().replace("\u0307", "").replace("ı", "i")


def _detail_fields(soup: BeautifulSoup) -> dict[str, str]:
    result: dict[str, str] = {}
    for row in soup.select(
        "#detailBullets_feature_div li, #productDetails_detailBullets_sections1 tr, "
        "#productDetails_techSpec_section_1 tr, #productDetails_techSpec_section_2 tr"
    )[:200]:
        label = row.select_one("th, .a-text-bold")
        if not label:
            continue
        key = (_text(label, 300) or "").replace("\u200e", "").strip(" :\u200f")
        cell = row.select_one("td")
        if cell:
            value = _text(cell)
        else:
            raw = _text(row) or ""
            label_text = _text(label) or ""
            value = raw[len(label_text):].strip(" :\u200e\u200f")
        if key and value:
            result[_detail_key(key)] = value
    for row in soup.select('[id^="rpi-attribute-"].rpi-attribute-content')[:30]:
        key = _first_text(row, [".rpi-attribute-label"], 300)
        value = _first_text(row, [".rpi-attribute-value"])
        if key and value:
            result.setdefault(_detail_key(key.strip(" :\u200e\u200f")), value)
    return result


def _detail_value(details: dict[str, str], *labels: str) -> tuple[str | None, str | None]:
    for label in labels:
        key = _detail_key(label)
        if key in details:
            return details[key], "html.details." + key
    return None, None


def _format(value: Any) -> str | None:
    raw = _detail_key(_text(value, 200) or "").rsplit("/", 1)[-1]
    for pattern, name in (
        (r"kindle|ebook|e-book", "Kindle"),
        (r"paperback|softcover|karton kapak|\bciltsiz(?: kapak)?\b", "Paperback"),
        (r"hardcover|hardback|ciltli", "Hardcover"),
        (r"audiobook|audio book|audible", "Audiobook"),
    ):
        if re.search(pattern, raw):
            return name
    return None


def _safe_public_url(value: Any, base: str) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("url") or value.get("contentUrl")
    if not isinstance(value, str) or len(value) > 4096:
        return None
    try:
        parsed = urlsplit(urljoin(base, value))
        if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None and parsed.password is None:
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
    except ValueError:
        pass
    return None


def _blocked(soup: BeautifulSoup) -> bool:
    title = _text(soup.title, 500) or ""
    return bool(
        re.search(r"robot check|captcha|access denied", title, re.I)
        or soup.select_one('#captchacharacters, form[action*="validateCaptcha"]')
    )


def _reviews(soup: BeautifulSoup, book: dict[str, Any], url: str) -> list[dict[str, Any]]:
    reviews: list[dict[str, Any]] = []
    raw_reviews = book.get("review", [])
    raw_reviews = raw_reviews if isinstance(raw_reviews, list) else [raw_reviews]
    for raw in raw_reviews[:MAX_REVIEWS]:
        if not isinstance(raw, dict):
            continue
        review_rating = raw.get("reviewRating", {})
        body = _text(raw.get("reviewBody"), 20_001)
        reviews.append({
            "review_id": _text(raw.get("@id"), 500),
            "source_url": _safe_public_url(raw.get("url"), url),
            "title": _text(raw.get("name"), 1000),
            "body": body[:20_000] if body else None,
            "body_truncated": bool(body and len(body) > 20_000),
            "author_public_name": next(iter(_names(raw.get("author"))), None),
            "rating": _rating(review_rating.get("ratingValue")) if isinstance(review_rating, dict) and _five_star_scale(review_rating) else None,
            "date": _text(raw.get("datePublished"), 200),
            "verified_purchase": None,
            "source": "json_ld",
        })
    for node in soup.select('[data-hook="review"]')[:MAX_REVIEWS]:
        title_node = node.select_one('[data-hook="review-title"]')
        link = title_node if title_node and title_node.name == "a" else node.select_one('a[href*="/customer-reviews/"]')
        body = _first_text(node, ['[data-hook="review-body"]'], 20_001)
        reviews.append({
            "review_id": _text(node.get("id"), 500),
            "source_url": _safe_public_url(link.get("href"), url) if link else None,
            "title": _text(title_node, 1000),
            "body": body[:20_000] if body else None,
            "body_truncated": bool(body and len(body) > 20_000),
            "author_public_name": _first_text(node, [".a-profile-name"], 300),
            "rating": _rating(_first_text(node, ['[data-hook="review-star-rating"]', '[data-hook="cmps-review-star-rating"]'], 100)),
            "date": _first_text(node, ['[data-hook="review-date"]'], 200),
            "verified_purchase": True if node.select_one('[data-hook="avp-badge"]') else None,
            "source": "html",
        })
    unique: dict[str, dict[str, Any]] = {}
    for review in reviews:
        key = review["source_url"] or review["review_id"] or hashlib.sha256(
            json.dumps([review["body"], review["author_public_name"], review["date"]], ensure_ascii=False).encode()
        ).hexdigest()
        unique.setdefault(key, review)
    return list(unique.values())[:MAX_REVIEWS]


def extract_book_metadata(html: str, url: str) -> dict[str, Any]:
    """Extract observed metadata from one Amazon product page, without networking."""
    checked = _amazon_url(url)
    if not checked:
        return {"status": "error", "error": "unsupported_amazon_url"}
    if not isinstance(html, str) or len(html) > MAX_HTML_CHARS:
        return {"status": "error", "error": "invalid_or_oversized_html"}
    source_url, marketplace = checked
    soup = BeautifulSoup(html, "html.parser")
    if _blocked(soup):
        return {"status": "blocked", "source_url": source_url, "marketplace": marketplace,
                "error": "access_challenge", "availability": "unknown"}
    url_product = _product_url(source_url)
    url_asin = url_product["asin"] if url_product else None
    warnings: list[str] = []
    provenance: dict[str, Any] = {
        "source_url": source_url, "source_type": "supplied_html",
        "live_fetch_verified": False, "fields": {},
    }
    product_candidates = [node for node in _jsonld_nodes(soup) if _types(node) & {"Book", "Product"}]
    book: dict[str, Any] = {}
    scores: list[tuple[int, dict[str, Any]]] = []
    for node in product_candidates:
        candidate_url = _product_url(node.get("url"), source_url)
        node_asin = _asin(node.get("sku")) or _asin(node.get("asin"))
        if candidate_url:
            node_asin = candidate_url["asin"]
            if candidate_url["marketplace"] != marketplace:
                continue
        if url_asin and node_asin and node_asin != url_asin:
            warnings.append("Ignored structured data identifying a different product.")
            continue
        score = (10 if node_asin == url_asin and url_asin else 0) + (2 if "Book" in _types(node) else 0)
        scores.append((score, node))
    if scores:
        book = max(scores, key=lambda item: item[0])[1]

    details = _detail_fields(soup)
    hidden_asin = soup.select_one('input#ASIN, input[name="ASIN"]')
    observed_asin = _asin(hidden_asin.get("value")) if hidden_asin else None
    observed_asin = observed_asin or _asin(details.get("asin")) or _asin(book.get("sku")) or _asin(book.get("asin"))
    identity_conflict = bool(url_asin and observed_asin and url_asin != observed_asin)
    if identity_conflict:
        warnings.append("Product identifier in HTML conflicts with the requested URL; identity is unverified.")
    asin = url_asin or observed_asin
    canonical = f"https://www.{marketplace}/dp/{asin}" if asin else None

    title = _first_text(soup, ["#productTitle", "#ebooksProductTitle"], 1000) or _text(book.get("name"), 1000)
    authors = _names(book.get("author"))
    if not authors:
        authors = list(dict.fromkeys(
            value for node in soup.select("#bylineInfo .author .a-link-normal, #bylineInfo .author a, .contributorNameID")[:30]
            if (value := _text(node, 300))
        ))
    description = _text(book.get("description")) or _first_text(
        soup, ["#bookDescription_feature_div .a-expander-content", "#bookDescription_feature_div", "#productDescription"]
    )
    format_value = _format(book.get("bookFormat"))
    format_origin = "json_ld.bookFormat" if format_value else None
    if not format_value:
        format_value = _format(details.get("format"))
        format_origin = "html.details.format" if format_value else None
    if not format_value:
        format_value = _format(_first_text(soup, [
            "#tmmSwatches .selected .slot-title",
            '#tmmSwatches [aria-checked="true"] .slot-title',
            "#tmmSwatches .selected .a-button-text", ".swatchElement.selected .a-button-text",
        ], 300))
        format_origin = "html.selected_format" if format_value else None
    if not format_value:
        for key in details:
            if (detected := _format(key)):
                format_value = detected
                format_origin = "html.details." + key
                break
    if format_origin:
        provenance["fields"]["edition.format"] = format_origin
    isbn_10 = None
    isbn_13 = None
    observed_isbns: list[tuple[str, str]] = []
    for key in ("isbn", "gtin13", "gtin"):
        values = book.get(key, [])
        for value in values if isinstance(values, list) else [values]:
            if isinstance(value, str):
                observed_isbns.append((value, "json_ld." + key))
    identifiers = book.get("identifier", [])
    for value in identifiers if isinstance(identifiers, list) else [identifiers]:
        if isinstance(value, dict) and "isbn" in str(value.get("propertyID", value.get("name", ""))).lower():
            observed_isbns.append((value.get("value"), "json_ld.identifier"))
    for key, value in details.items():
        if "isbn" in key:
            observed_isbns.append((value, "html.details." + key))
    for value, origin in observed_isbns:
        normalized = validate_isbn(value)
        if not normalized["valid"]:
            warnings.append(f"Invalid ISBN observed at {origin}; not accepted as an identifier.")
            continue
        field = "isbn_10" if normalized["kind"] == "ISBN-10" else "isbn_13"
        if field == "isbn_10":
            isbn_10 = normalized["normalized"]
        else:
            isbn_13 = normalized["normalized"]
        provenance["fields"][f"edition.{field}"] = origin
    if isbn_10 and isbn_13 and validate_isbn(isbn_10)["isbn_13"] != isbn_13:
        identity_conflict = True
        warnings.append("Observed ISBN-10 and ISBN-13 identify different editions.")

    pages = _count(book.get("numberOfPages"))
    pages_origin = "json_ld.numberOfPages" if pages is not None else None
    if pages is None:
        for label in ("print length", "page count", "baskı uzunluğu", "sayfa sayısı",
                      "paperback", "hardcover", "ciltsiz", "karton kapak", "ciltli kapak"):
            binding = _format(label)
            if binding and format_value and binding != format_value:
                continue
            value, origin = _detail_value(details, label)
            pages = _count(value)
            if pages is not None:
                pages_origin = origin
                break
    if pages_origin:
        provenance["fields"]["edition.page_count"] = pages_origin
    publisher = next(iter(_names(book.get("publisher"))), None)
    publisher_origin = "json_ld.publisher" if publisher else None
    if not publisher:
        publisher, publisher_origin = _detail_value(details, "publisher", "yayıncı")
    publication_date = _text(book.get("datePublished"), 200)
    publication_origin = "json_ld.datePublished" if publication_date else None
    if not publication_date:
        publication_date, publication_origin = _detail_value(details, "publication date", "yayınlanma tarihi", "yayın tarihi")
    language = _text(book.get("inLanguage"), 100)
    language_origin = "json_ld.inLanguage" if language else None
    if not language:
        language, language_origin = _detail_value(details, "language", "dil")
    for field, origin in (("edition.publisher", publisher_origin), ("edition.publication_date", publication_origin), ("work.language", language_origin)):
        if origin:
            provenance["fields"][field] = origin
    aggregate = book.get("aggregateRating", {})
    aggregate = aggregate if isinstance(aggregate, dict) else {}
    compatible_scale = _five_star_scale(aggregate)
    average = _rating(aggregate.get("ratingValue")) if compatible_scale else None
    if not compatible_scale:
        warnings.append("Ignored structured rating with a non-five-star or invalid scale.")
    if average is None:
        average = _rating(_first_text(soup, ['#acrPopover .a-icon-alt', '[data-hook="rating-out-of-text"]'], 200))
    rating_count = _count(aggregate.get("ratingCount"))
    review_count = _count(aggregate.get("reviewCount"))
    for selector in ("#acrCustomerReviewText", '[data-hook="total-review-count"]'):
        labelled_ratings, labelled_reviews = _labelled_counts(_first_text(soup, [selector], 1000))
        if rating_count is None:
            rating_count = labelled_ratings
        if review_count is None:
            review_count = labelled_reviews
    # The DOM id includes "Review" even when the displayed number means ratings.
    # Read the label; never silently substitute one count for the other.
    distribution: dict[str, float] = {}
    for row in soup.select("#histogramTable tr, #histogramTable a, [data-hook=rating-distribution] tr")[:40]:
        label = str(row.get("aria-label", "")) + " " + (_text(row, 500) or "")
        stars = re.search(r"\b([1-5])\s*(?:stars?|yıldız)", label, re.I)
        percent = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*%", label)
        if stars and percent:
            value = float(percent.group(1).replace(",", "."))
            if 0 <= value <= 100:
                distribution[stars.group(1)] = value
    offers = book.get("offers", {})
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    offers = offers if isinstance(offers, dict) else {}
    structured_availability = _text(offers.get("availability"), 500)
    raw_availability = structured_availability or _first_text(soup, ["#availability"], 500)
    availability = "unknown"
    if raw_availability:
        raw = _detail_key(raw_availability)
        if "outofstock" in raw or "out of stock" in raw or "currently unavailable" in raw or re.search(r"\bstokta\s+yok\b|\bmevcut\s+değil\b", raw):
            availability = "out_of_stock"
        elif "preorder" in raw or "pre-order" in raw or re.match(r"^ön\s+sipariş(?:\s|[.!]|$)", raw):
            availability = "preorder"
        elif "instock" in raw or "in stock" in raw or re.match(r"^stokta\s+var(?:[.!](?:\s|$)|$)", raw):
            availability = "in_stock"
    if identity_conflict:
        availability = "unknown"
    if availability != "unknown":
        provenance["fields"]["listing.availability"] = "json_ld.offers.availability" if structured_availability else "html.availability"
    result = {
        "status": "ok" if asin and title and not identity_conflict else "partial",
        "source_url": source_url,
        "marketplace": marketplace,
        "identity_verified": False,
        "identity_conflict": identity_conflict,
        "work": {
            "work_id": None, "title": title,
            "subtitle": _text(book.get("alternativeHeadline"), 2000),
            "authors": authors, "description": description,
            "language": language,
        },
        "edition": {
            "asin": asin, "isbn_10": isbn_10, "isbn_13": isbn_13, "format": format_value,
            "publisher": publisher,
            "publication_date": publication_date,
            "page_count": pages,
            "cover_url": _safe_public_url(book.get("image"), source_url),
        },
        "listing": {
            "canonical_url": canonical, "marketplace": marketplace,
            "availability": availability, "availability_evidence": raw_availability,
            "purchase_eligibility": "unknown",
            "price": _text(offers.get("price"), 100),
            "currency": _text(offers.get("priceCurrency"), 10),
            "seller": next(iter(_names(offers.get("seller"))), None),
        },
        "ratings": {
            "average": average, "rating_count": rating_count, "review_count": review_count,
            "star_distribution": distribution or None, "distribution_unit": "percent",
            "scope": "unknown", "shared_group_id": None,
        },
        "reviews": _reviews(soup, book, source_url),
        "provenance": provenance,
        "completeness": {
            "status": "partial", "reviews_complete": False,
            "reason": "Only supplied page content was parsed; additional formats, dynamic content and reviews may exist.",
        },
        "warnings": list(dict.fromkeys(warnings)),
    }
    if not result["edition"]["cover_url"]:
        cover = soup.select_one("#imgBlkFront, #ebooksImgBlkFront, #landingImage")
        if cover:
            result["edition"]["cover_url"] = _safe_public_url(cover.get("data-old-hires") or cover.get("src"), source_url)
    for key, value in result["ratings"].items():
        if key in {"average", "rating_count", "review_count", "star_distribution"} and value is not None:
            provenance["fields"]["ratings." + key] = "observed_page_content"
    return result


def discover_book_links(html: str, url: str) -> dict[str, Any]:
    """Find product links present in HTML, never claiming an entire author catalogue."""
    checked = _amazon_url(url)
    if not checked:
        return {"status": "error", "error": "unsupported_amazon_url"}
    if not isinstance(html, str) or len(html) > MAX_HTML_CHARS:
        return {"status": "error", "error": "invalid_or_oversized_html"}
    source_url, marketplace = checked
    soup = BeautifulSoup(html, "html.parser")
    if _blocked(soup):
        return {"status": "blocked", "error": "access_challenge", "items": [],
                "completeness": {"status": "unknown", "end_reached": False}}
    items: dict[tuple[str, str], dict[str, Any]] = {}
    next_pages: list[str] = []
    anchors = soup.select("a[href]")
    for anchor in anchors[:MAX_DISCOVERY_LINKS]:
        product = _product_url(anchor.get("href"), source_url)
        if product:
            items.setdefault((product["marketplace"], product["asin"]), {
                **product, "title": _text(anchor, 1000), "author_match": "unverified",
            })
        label = (str(anchor.get("aria-label", "")) + " " + (_text(anchor, 100) or "")).casefold()
        classes = set(anchor.get("class", []))
        if (
            "next" in anchor.get("rel", [])
            or "s-pagination-next" in classes
            or re.fullmatch(r"\s*(?:next(?: page)?|sonraki(?: sayfa)?|weiter|suivant)\s*", label)
            or (anchor.parent and "a-last" in anchor.parent.get("class", []))
        ):
            target = _amazon_url(anchor.get("href"), source_url)
            if target and target[1] == marketplace:
                next_pages.append(target[0])
    load_more = []
    controls = soup.select("button, [role=button]")
    for node in controls[:MAX_DISCOVERY_CONTROLS]:
        label = _text(node, 200) or ""
        if re.search(r"load more|show more|more books|daha fazla", label, re.I):
            load_more.append(label)
    return {
        "status": "ok", "source_url": source_url, "marketplace": marketplace,
        "items": list(items.values()), "next_pages": list(dict.fromkeys(next_pages)),
        "load_more_controls": list(dict.fromkeys(load_more)),
        "completeness": {
            "status": "partial" if items else "unknown", "end_reached": False,
            "discovered_count": len(items), "catalogue_total": None,
            "has_more_controls": bool(next_pages or load_more),
            "link_scan_truncated": len(anchors) > MAX_DISCOVERY_LINKS,
            "control_scan_truncated": len(controls) > MAX_DISCOVERY_CONTROLS,
            "reason": "Only links in supplied HTML were observed; author association, pagination and dynamic loading are not exhaustively verified.",
        },
    }


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 100:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp if stamp.tzinfo is not None and stamp.utcoffset() is not None else None
    except ValueError:
        return None


def rank_author_books(
    records: list[dict[str, Any]], metric: str = "rating_count",
    marketplace: str = "amazon.com", min_ratings: int = 10,
) -> dict[str, Any]:
    """Rank supplied evidence by one named metric; never infer sales or a full census.

    Repeated ASINs, explicitly grouped works, and shared review groups are merged
    without summing overlapping ratings. Groups use a representative observation,
    so the output is a comparison of observed listings, not global lifetime totals.
    """
    supported = {"rating_count", "review_count", "highest_rated", "sales_rank"}
    market = _marketplace(marketplace) if isinstance(marketplace, str) else None
    if metric not in supported or not market:
        return {"status": "error", "error": "unsupported_metric_or_marketplace", "supported_metrics": sorted(supported)}
    if not isinstance(records, list) or len(records) > 10_000:
        return {"status": "error", "error": "records_must_be_a_list_of_at_most_10000_items"}
    if isinstance(min_ratings, bool) or not isinstance(min_ratings, int) or min_ratings < 0:
        return {"status": "error", "error": "min_ratings_must_be_a_nonnegative_integer"}
    candidates: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            excluded.append({"index": index, "reason": "invalid_record"})
            continue
        work, edition, listing, ratings = (_dict(record.get(key)) for key in ("work", "edition", "listing", "ratings"))
        record_market = record.get("marketplace") or listing.get("marketplace")
        if not record_market:
            source = _amazon_url(record.get("source_url"))
            record_market = source[1] if source else None
        if not isinstance(record_market, str) or _marketplace(record_market) != market:
            excluded.append({"index": index, "reason": "marketplace_missing_or_mismatched"})
            continue
        if record.get("identity_conflict") or record.get("status") in {"blocked", "error"}:
            excluded.append({"index": index, "reason": "unreliable_record_identity_or_access"})
            continue
        asin = _asin(edition.get("asin") or record.get("asin"))
        explicit_markets = [record.get("marketplace"), listing.get("marketplace")]
        explicit_asins = [edition.get("asin"), record.get("asin")]
        conflicting_identity = False
        for supplied_url in (record.get("source_url"), listing.get("canonical_url")):
            if supplied_url is None:
                continue
            validated = _amazon_url(supplied_url)
            if not validated:
                conflicting_identity = True
                break
            explicit_markets.append(validated[1])
            product = _product_url(supplied_url)
            if product:
                explicit_asins.append(product["asin"])
        if any(not isinstance(item, str) or _marketplace(item) != market
               for item in explicit_markets if item is not None):
            conflicting_identity = True
        asin_values = {_asin(item) for item in explicit_asins if item is not None}
        if None in asin_values or len(asin_values) > 1:
            conflicting_identity = True
        if conflicting_identity:
            excluded.append({"index": index, "reason": "contradictory_or_invalid_identity_fields"})
            continue
        asin = asin or next(iter(asin_values), None)
        work_id = _text(record.get("work_id") or work.get("work_id"), 256)
        if not asin and not work_id:
            excluded.append({"index": index, "reason": "missing_stable_identity"})
            continue
        count = _count(ratings.get("rating_count"))
        average = _rating(ratings.get("average"))
        rank_info = _dict(record.get("sales_rank") or listing.get("sales_rank"))
        stamp = _timestamp(rank_info.get("observed_at") or record.get("observed_at") or record.get("retrieved_at"))
        scope = None
        if metric == "rating_count":
            score = count
        elif metric == "review_count":
            score = _count(ratings.get("review_count"))
        elif metric == "highest_rated":
            score = average if count is not None and count >= min_ratings else None
        else:
            score = _count(rank_info.get("rank"))
            category = _text(rank_info.get("category"), 300)
            book_format = _text(rank_info.get("format") or edition.get("format"), 100)
            if not category or not book_format or not stamp or score == 0:
                score = None
            scope = (category, book_format)
        if score is None:
            excluded.append({"index": index, "reason": "metric_missing_invalid_or_insufficient_evidence"})
            continue
        shared_group = _text(ratings.get("shared_group_id"), 256) if metric != "sales_rank" else None
        candidates.append({
            "index": index, "asin": asin, "work_id": work_id,
            "shared_group_id": shared_group,
            "title": _text(work.get("title") or record.get("title"), 1000),
            "authors": _names(work.get("authors") or record.get("authors")),
            "score": score, "rating_count": count, "average_rating": average,
            "rating_scope": _text(ratings.get("scope"), 100) or "unknown",
            "source_url": _safe_public_url(listing.get("canonical_url") or record.get("source_url"), "https://www." + market),
            "scope": scope, "observed_at": stamp.isoformat() if stamp else None,
            "_stamp": stamp,
        })
    coverage = {
        "input_records": len(records), "eligible_records": len(candidates),
        "excluded_records": len(excluded), "catalogue_total": None,
        "catalogue_complete": False,
    }
    if metric == "sales_rank" and candidates:
        scopes = {candidate["scope"] for candidate in candidates}
        dates = [candidate["_stamp"] for candidate in candidates]
        if len(scopes) != 1 or (max(dates) - min(dates)).total_seconds() > 86_400:
            return {
                "status": "insufficient_evidence", "error": "incomparable_sales_rank_scope_or_time",
                "metric": metric, "marketplace": market, "coverage": coverage,
                "rankings": [], "winners": [], "excluded": excluded,
                "reason": "Sales ranks require one category and format, with observations no more than 24 hours apart.",
            }

    # Union identities so repeated editions cannot evade shared/work grouping.
    parents = list(range(len(candidates)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    identity_owner: dict[tuple[str, str], int] = {}
    for i, candidate in enumerate(candidates):
        for field in ("asin", "work_id", "shared_group_id"):
            if candidate[field]:
                key = (field, candidate[field])
                if key in identity_owner:
                    parents[find(i)] = find(identity_owner[key])
                else:
                    identity_owner[key] = i
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for i, candidate in enumerate(candidates):
        groups[find(i)].append(candidate)
    rankings = []
    for group in groups.values():
        # Highest-rated work comparisons use the largest observed rating sample,
        # not whichever edition happens to have the most flattering average.
        if metric == "highest_rated":
            representative = max(group, key=lambda item: (item["rating_count"], item["observed_at"] or "", -(item["index"])))
        else:
            representative = sorted(group, key=lambda item: (item["score"] if metric == "sales_rank" else -item["score"], item["index"]))[0]
        work_ids = sorted({item["work_id"] for item in group if item["work_id"]})
        titles = list(dict.fromkeys(item["title"] for item in group if item["title"]))
        rankings.append({
            "title": representative["title"], "titles": titles,
            "work_ids": work_ids, "asins": sorted({item["asin"] for item in group if item["asin"]}),
            "shared_group_ids": sorted({item["shared_group_id"] for item in group if item["shared_group_id"]}),
            "ambiguous_work_group": len(work_ids) > 1,
            "score": representative["score"], "rating_count": representative["rating_count"],
            "average_rating": representative["average_rating"],
            "rating_scopes": sorted({item["rating_scope"] for item in group}),
            "source_url": representative["source_url"], "observed_at": representative["observed_at"],
            "observations_in_group": len(group), "aggregation": "representative_observation_no_summing",
            "grouping": "explicit_work" if work_ids else "listing_or_shared_review_group",
        })
    rankings.sort(key=lambda item: (item["score"] if metric == "sales_rank" else -item["score"], item["title"] or ""))
    previous = None
    rank = 0
    for i, item in enumerate(rankings):
        if item["score"] != previous:
            rank = i + 1
        item["rank"] = rank
        previous = item["score"]
    coverage["comparison_groups"] = len(rankings)
    winners = [item for item in rankings if item["rank"] == 1]
    limitations = [
        "Only supplied records were compared; this is not proof of the author's complete catalogue.",
        "Ratings and review counts are engagement proxies, not verified sales.",
        "Shared or edition-level totals were not added; work identity requires explicit reconciliation.",
        "Observation freshness and author attribution require verification by the caller.",
    ]
    if metric == "highest_rated":
        limitations.append(f"Only observations with at least {min_ratings} ratings qualify; the largest rating sample represents each group.")
    if metric == "sales_rank":
        limitations.append("A lower sales rank is better; ranks do not reveal sales quantities or cross-category performance.")
    elif candidates:
        scopes = {candidate["rating_scope"] for candidate in candidates}
        if "unknown" in scopes or len(scopes) > 1:
            limitations.append("Rating scope is unknown or mixed; displayed totals may cover multiple editions, so these are observed groups rather than independently verified edition totals.")
    return {
        "status": "ok" if rankings else "insufficient_evidence",
        "metric": metric, "marketplace": market,
        "meaning": {
            "rating_count": "Most rated among observed groups",
            "review_count": "Most written reviews among observed groups",
            "highest_rated": "Highest displayed rating above the minimum sample threshold",
            "sales_rank": "Best observed sales rank in a single category, format and time window",
        }[metric],
        "rankings": rankings, "winners": winners, "tied_first": len(winners) > 1,
        "coverage": coverage, "excluded": excluded, "limitations": limitations,
    }
