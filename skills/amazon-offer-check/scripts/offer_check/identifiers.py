"""Amazon identity and locale helpers from the MIT Aster Fetch project."""

import math
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

AMAZON_MARKETPLACES = frozenset(
    {
        "amazon.com", "amazon.co.uk", "amazon.ca", "amazon.de", "amazon.fr",
        "amazon.it", "amazon.es", "amazon.nl", "amazon.se", "amazon.pl",
        "amazon.com.be", "amazon.ie", "amazon.com.au", "amazon.co.jp",
        "amazon.in", "amazon.com.br", "amazon.com.mx", "amazon.com.tr",
        "amazon.ae", "amazon.sa", "amazon.eg", "amazon.sg", "amazon.co.za",
    }
)


ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")


PRODUCT_PATH_RE = re.compile(
    r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE
)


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
