"""Parse whitelisted public Amazon author-grid state without executing JavaScript.

Only JSON immediately following ``var config =`` is decoded. The config's author
identity and grid type must match the requested public author URL. The returned
objects are newly constructed; requestContext, headers, tokens, buying options,
and arbitrary script/config fields are never copied. Source-page claims are not
independent author, availability, ISBN or full-bibliography verification.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit

from .books import _amazon_url, _asin, _product_url, _text
from .security import URLRejected, parse_http_url

MAX_SCRIPT_CHARS = 8_000_000
MAX_SCRIPT_COUNT = 128
MAX_CONFIGS = 32
MAX_JSON_DEPTH = 64
MAX_JSON_NODES = 100_000
MAX_PRODUCTS = 1000
MAX_ASINS = 2000
MAX_MEDIA_ITEMS = 20
MAX_SAFE_PRODUCT_CHARS = 1_500_000
_CONFIG = re.compile(r"(?<![\w$])var\s+config\s*=\s*(?=\{)")
_AUTHOR = re.compile(r"/author/([A-Z0-9]{10})(?:/|$)", re.I)
_API_PRODUCT = re.compile(r"/marketplaces/([A-Z0-9]{6,20})/products/([A-Z0-9]{10})/?\Z")
_API_AUTHOR = re.compile(r"/marketplaces/([A-Z0-9]{6,20})/contributors/authors/([A-Z0-9]{10})/?\Z")
_SECTION_TYPES = {"AuthorProductGrid": 1, "AuthorAllBooksProductGrid": 2}
_IMAGE_HOSTS = frozenset(
    {
        "m.media-amazon.com",
        "images-na.ssl-images-amazon.com",
        "images-eu.ssl-images-amazon.com",
        "images-fe.ssl-images-amazon.com",
        "images-cn.ssl-images-amazon.com",
        "images-jp.ssl-images-amazon.com",
    }
)

# Public store identifiers, used only to avoid assigning an API resource to the
# wrong national store. Source: Amazon Selling Partner API, Store Identifiers:
# https://developer-docs.amazon/sp-api/lang-us/docs/store-identifiers
MARKETPLACE_IDS = {
    "amazon.com": "ATVPDKIKX0DER",
    "amazon.ca": "A2EUQ1WTGCTBG2",
    "amazon.com.mx": "A1AM78C64UM0Y8",
    "amazon.com.br": "A2Q3Y263D00KWC",
    "amazon.ie": "A28R8C7NBKEWEA",
    "amazon.es": "A1RKKUPIHCS9HS",
    "amazon.co.uk": "A1F83G8C2ARO7P",
    "amazon.fr": "A13V1IB3VIYZZH",
    "amazon.com.be": "AMEN7PMS3EDWL",
    "amazon.nl": "A1805IZSGTT6HS",
    "amazon.de": "A1PA6795UKMFR9",
    "amazon.it": "APJ6JRA9NG5V4",
    "amazon.se": "A2NODRKZP88ZB9",
    "amazon.co.za": "AE08WJ6YKNBMC",
    "amazon.pl": "A1C3SOZRARQ6R3",
    "amazon.eg": "ARBP9OOSHTCHU",
    "amazon.com.tr": "A33AVAJ2PDY3EV",
    "amazon.sa": "A17E79C6D8DWNP",
    "amazon.ae": "A2VIGQ35RCS4UG",
    "amazon.in": "A21TJRUUN4KGV",
    "amazon.sg": "A19VAU5U5O7RUS",
    "amazon.com.au": "A39IBJ37TRP1C6",
    "amazon.co.jp": "A1VC38T7YXB528",
}


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _label(value: Any, maximum: int = 1000) -> str | None:
    return _text(value[: maximum * 2], maximum) if isinstance(value, str) else None


def _count(value: Any) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1_000_000
        else None
    )


def _source_identity(source_url: str) -> tuple[str, str, str] | None:
    try:
        parsed = parse_http_url(source_url)
        # Inspect the supplied path too: URL canonicalizers may remove literal
        # dot segments before the two embedded author identities can be compared.
        supplied_path = unquote(urlsplit(source_url).path)
    except (URLRejected, ValueError):
        return None
    checked = _amazon_url(str(parsed))
    if not checked:
        return None
    path = supplied_path
    if (
        "\\" in path
        or any(ord(char) < 32 for char in path)
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        return None
    matches = _AUTHOR.findall(path)
    if len(matches) != 1:
        return None
    author_id = matches[0].upper()
    if any(
        key.lower() in {"authorid", "author_id"} and value.upper() != author_id
        for key, value in parse_qsl(urlsplit(str(parsed)).query)
    ):
        return None
    # Query/fragment may contain session or tracking values. Retain only the
    # observed public page path and normalized marketplace host.
    safe_url = urlunsplit(("https", "www." + checked[1], urlsplit(str(parsed)).path, "", ""))
    return safe_url, checked[1], author_id


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys are not supported.")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("Non-finite JSON values are not supported.")


def _json_end(text: str, start: int) -> int:
    """Bound nesting and object/list nodes before the JSON decoder allocates."""
    depth, nodes = 0, 0
    quoted = escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            nodes += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("JSON depth limit reached.")
        elif char in "]}":
            depth -= 1
            if depth == 0:
                return index + 1
        elif char == ",":
            nodes += 1
        if nodes > MAX_JSON_NODES:
            raise ValueError("JSON node limit reached.")
    raise ValueError("Incomplete JSON object.")


def _asins(value: Any, diagnostics: Counter) -> list[str]:
    if not isinstance(value, list):
        return []
    if len(value) > MAX_ASINS:
        diagnostics["asin_list_limit"] += 1
    result = {}
    for item in value[:MAX_ASINS]:
        asin = _asin(item)
        if asin:
            result.setdefault(asin, None)
        else:
            diagnostics["invalid_asin_omitted"] += 1
    return list(result)


class AllBooksIdentifiers:
    """Listed and requested primary IDs for one author's All Books grid."""

    def __init__(self, source_url: str):
        self.identity = _source_identity(source_url)
        self.listed: dict[str, str] = {}
        self.requested: dict[str, str] = {}
        self.truncated = False
        self.responses_used = 0
        self.responses_omitted = 0

    def matches_grid(self, envelope: dict) -> bool:
        if self.identity is None or not isinstance(envelope, dict):
            return False
        _, marketplace, author = self.identity
        context = _dict(envelope.get("pageContext"))
        request = _dict(envelope.get("requestContext"))
        paths = (f"/author/{author}", f"/author/{author}/allbooks")
        return (
            envelope.get("sectionType") == "AuthorAllBooksProductGrid"
            and envelope.get("widgetType") == "ProductGrid"
            and context.get("storeType") == "AUTHOR"
            and context.get("authorId") == author
            and context.get("afid", author) == author
            and context.get("rootPagePath") == f"/author/{author}"
            and context.get("pagePath") in paths
            and marketplace in MARKETPLACE_IDS
            and request.get("obfuscatedMarketplaceId")
            == MARKETPLACE_IDS[marketplace]
        )

    def record(self, content: dict, basis: str) -> None:
        for name, seen in (("ASINList", self.listed), ("requestedAsins", self.requested)):
            values = content.get(name)
            if not isinstance(values, list):
                continue
            self.truncated |= len(values) > MAX_ASINS
            for value in values[:MAX_ASINS]:
                asin = _asin(value)
                if asin and asin not in seen:
                    if len(seen) >= MAX_ASINS:
                        self.truncated = True
                        break
                    seen[asin] = basis

    def observe_response(self, body: bytes, request_body: str) -> None:
        """Read only an already authorized, successful and fulfilled grid response."""
        self.responses_omitted += 1
        if not isinstance(body, bytes) or len(body) > 5_000_000 or not isinstance(request_body, str) or len(request_body) > 65_536:
            return
        try:
            text = body.decode("utf-8").strip()
            if not text.startswith("{") or _json_end(text, 0) != len(text):
                return
            response = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            request = json.loads(request_body, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        except (UnicodeError, ValueError, RecursionError):
            return
        if not (self.matches_grid(response) and self.matches_grid(request)):
            return
        if not all(response.get(key) == request.get(key) == expected for key, expected in (
            ("productGridType", "ma"), ("endpoint", "ajax-data"), ("isManualGrid", True),
            ("includeOutOfStock", True),
        )):
            return
        listed, requested = response.get("ASINList"), response.get("requestedAsins")
        if not isinstance(listed, list) or not isinstance(requested, list):
            return
        if max(len(listed), len(requested)) > MAX_ASINS:
            self.truncated = True
            return
        if not all(isinstance(asin, str) and _asin(asin) == asin for asin in listed + requested):
            return
        if not set(requested).issubset(listed) or response.get("isSuccess", True) is not True:
            return
        if "ASINList" in request:
            if request["ASINList"] != listed or listed != requested or response.get("allProductsReturned") is not True:
                return
            basis = "explicit_asin_response"
        else:
            search = request.get("authorSearch")
            if (not isinstance(search, dict) or type(search.get("page")) is not int
                    or not 1 <= search["page"] <= 100 or response.get("isSuccess") is not True
                    or response.get("authorSearch") != search):
                return
            basis = f"author_search_response_page_{search['page']}"
        self.record(response, basis)
        self.responses_omitted -= 1
        self.responses_used += 1

    def compare(self, cards: list[dict]) -> dict:
        rendered = set()
        linked_from: dict[str, dict[str, None]] = {}
        for card in cards:
            if not isinstance(card, dict) or card.get("observed_in_allbooks") is not True:
                continue
            primary = _asin(card.get("primary_asin"))
            if not primary:
                continue
            rendered.add(primary)
            for link in card.get("links", []):
                if isinstance(link, dict) and link.get("observed_in_allbooks") is True:
                    product = _product_url(link.get("url"))
                    if product and product["marketplace"] == self.identity[1]:
                        asin = product["asin"]
                        if asin != primary and asin in self.listed:
                            linked_from.setdefault(asin, {})[primary] = None
        return {
            "listed_primary_asins": [
                {"asin": asin, "first_source": source, "observed_as_card_primary": asin in rendered,
                 "linked_from_other_allbooks_cards": list(linked_from.get(asin, {}))}
                for asin, source in self.listed.items()
            ],
            "requested_asins": [{"asin": asin, "first_source": source}
                                for asin, source in self.requested.items()],
            "distinct_listed_count": len(self.listed),
            "distinct_requested_count": len(self.requested),
            "observed_allbooks_card_count": len(rendered),
            "listed_without_own_observed_card_count": len(self.listed.keys() - rendered),
            "responses_used": self.responses_used,
            "responses_omitted": self.responses_omitted,
            "identifier_limit_hit": self.truncated,
        }


def _binding(value: Any) -> tuple[str | None, str | None]:
    value = _dict(value)
    label = _label(value.get("displayString"), 100)
    symbol = value.get("symbol")
    if not isinstance(symbol, str) or not re.fullmatch(r"[a-zA-Z_]{1,60}", symbol):
        symbol = None
    return label, symbol


def _safe_detail_url(value: Any, source_url: str, market: str, asin: str) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = parse_http_url(urljoin(source_url, value))
    except URLRejected:
        return None
    product = _product_url(str(parsed))
    path = unquote(parsed.path)
    if not product or product["marketplace"] != market or product["asin"] != asin:
        return None
    if (
        "\\" in path
        or any(ord(char) < 32 for char in path)
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        return None
    safe_path = re.sub(r"/ref=[^/]*.*$", "", urlsplit(str(parsed)).path)
    return urlunsplit(("https", "www." + market, safe_path, "", ""))


def _cover(value: Any) -> str | None:
    images = _dict(value).get("images")
    if not isinstance(images, list):
        return None
    for image in images[:20]:
        if not isinstance(image, dict) or image.get("variant") != "MAIN":
            continue
        for size in ("hiRes", "lowRes"):
            url = _dict(image.get(size)).get("url")
            if not isinstance(url, str) or len(url) > 2048:
                continue
            try:
                parsed = parse_http_url(url)
            except URLRejected:
                continue
            if (
                parsed.scheme == "https"
                and parsed.host in _IMAGE_HOSTS
                and parsed.port in {None, 443}
                and re.fullmatch(r"/images/I/[A-Za-z0-9!+_.%(),=\-]{1,512}", parsed.path)
                and ".." not in unquote(parsed.path)
            ):
                return urlunsplit(("https", parsed.host, parsed.path, "", ""))
    return None


def _author_links(value: Any, source_url: str, market: str) -> list[dict]:
    result, queue = {}, [(value, 0)]
    seen = 0
    while queue and seen < 50:
        node, depth = queue.pop()
        seen += 1
        if depth > 4:
            continue
        if isinstance(node, dict):
            for key in ("url", "href"):
                url = node.get(key)
                if not isinstance(url, str):
                    continue
                identity = _source_identity(urljoin(source_url, url))
                if identity and identity[1] == market:
                    result.setdefault(
                        identity[0],
                        {
                            "url": identity[0],
                            "author_id": identity[2],
                            "url_basis": "embedded_byline_link",
                            "observed_hyperlink": False,
                        },
                    )
            queue.extend(
                (item, depth + 1)
                for item in list(node.values())[:20]
                if isinstance(item, (dict, list))
            )
        elif isinstance(node, list):
            queue.extend((item, depth + 1) for item in node[:20])
    return list(result.values())[:10]


def _byline(value: Any, source_url: str, market: str, author_id: str) -> tuple[list[dict], dict]:
    contributors = _dict(value).get("contributors")
    authors = []
    author_ids = set()
    conflicting_contributor = False
    for item in contributors[:20] if isinstance(contributors, list) else []:
        if not isinstance(item, dict):
            continue
        roles = item.get("roles")
        if not isinstance(roles, list) or not any(
            _dict(role).get("type") == "author" for role in roles[:10]
        ):
            continue
        identifier = _dict(item.get("contributor")).get("author")
        match = _API_AUTHOR.fullmatch(identifier) if isinstance(identifier, str) else None
        observed_id = match[2] if match and match[1] == MARKETPLACE_IDS.get(market) else None
        links = _author_links(item.get("links"), source_url, market)
        ids = {link["author_id"] for link in links}
        if observed_id:
            ids.add(observed_id)
        identity_conflict = len(ids) > 1
        conflicting_contributor = conflicting_contributor or identity_conflict
        author_ids.update(ids)
        authors.append(
            {
                "name": _label(item.get("name"), 250),
                "role": "author",
                "author_id": observed_id or (next(iter(ids)) if len(ids) == 1 else None),
                "observed_author_identifier": identifier if observed_id else None,
                "links": links,
                "identity_conflict": identity_conflict,
            }
        )
    state = (
        "conflicting_embedded_author_id"
        if conflicting_contributor
        else (
            "matched_embedded_author_id"
            if author_id in author_ids
            else ("different_embedded_author_id" if author_ids else "unverified")
        )
    )
    return authors, {
        "status": state,
        "independently_verified": False,
        "basis": "Public byline data in the same author-page state.",
    }


def _safe_product(
    value: Any, source_url: str, market: str, author_id: str, diagnostics: Counter
) -> dict | None:
    if not isinstance(value, dict) or not (asin := _asin(value.get("asin"))):
        diagnostics["invalid_product_omitted"] += 1
        return None
    title = _label(_dict(value.get("title")).get("displayString"))
    fmt, symbol = _binding(_dict(value.get("bindingInformation")).get("binding"))
    detail = _safe_detail_url(value.get("detailPageLinkURL"), source_url, market, asin)
    canonical = f"https://www.{market}/dp/{asin}"
    authors, author_match = _byline(value.get("byLine"), source_url, market, author_id)
    matrix = _dict(value.get("mediaMatrix"))
    if "item" in matrix:
        selected = _dict(matrix["item"]).get("product")
        selected_match = _API_PRODUCT.fullmatch(selected) if isinstance(selected, str) else None
        if (
            not selected_match
            or selected_match[1] != MARKETPLACE_IDS.get(market)
            or selected_match[2] != asin
        ):
            diagnostics["media_matrix_primary_mismatch"] += 1
            matrix = {}
    variants = {}
    for item in (
        matrix.get("items", [])[:MAX_MEDIA_ITEMS] if isinstance(matrix.get("items"), list) else []
    ):
        if not isinstance(item, dict):
            continue
        identifier = item.get("product")
        match = _API_PRODUCT.fullmatch(identifier) if isinstance(identifier, str) else None
        if not match or match[1] != MARKETPLACE_IDS.get(market):
            diagnostics["invalid_or_foreign_media_product_omitted"] += 1
            continue
        variant_format, variant_symbol = _binding(item.get("binding"))
        variants.setdefault(
            match[2],
            {
                "asin": match[2],
                "format": variant_format,
                "binding_symbol": variant_symbol,
                "canonical_url": f"https://www.{market}/dp/{match[2]}",
                "observed_product_identifier": identifier,
                "url_basis": "embedded_product_identifier",
                "observed_hyperlink": False,
                "relation_basis": "embedded_media_matrix",
            },
        )
    if isinstance(matrix.get("items"), list) and len(matrix["items"]) > MAX_MEDIA_ITEMS:
        diagnostics["media_matrix_limit"] += 1
    return {
        "asin": asin,
        "title": title,
        "format": fmt,
        "binding_symbol": symbol,
        "canonical_url": canonical,
        "canonical_url_basis": "embedded_detail_page_link" if detail else "embedded_asin",
        "observed_detail_url": detail,
        "byline": authors,
        "author_match": author_match,
        "cover_url": _cover(value.get("productImages")),
        "media_matrix": list(variants.values()),
        "source_basis": "public_embedded_state",
    }


def _card(product: dict, author_id: str, conflicting_asins: set[str]) -> dict:
    links = []
    if product["observed_detail_url"]:
        links.append(
            {
                "url": product["observed_detail_url"],
                "canonical_url": product["canonical_url"],
                "text": product["format"] or product["title"] or "",
                "label": product["format"] or "",
                "url_basis": "embedded_detail_page_link",
                "observed_hyperlink": False,
            }
        )
    linked = {product["asin"]} if links else set()
    for variant in product["media_matrix"]:
        if variant["asin"] in linked or variant["asin"] in conflicting_asins:
            continue
        linked.add(variant["asin"])
        links.append(
            {
                "url": variant["canonical_url"],
                "text": variant["format"] or "",
                "label": variant["format"] or "",
                "url_basis": variant["url_basis"],
                "observed_hyperlink": False,
                "observed_product_identifier": variant["observed_product_identifier"],
                "relation_basis": "embedded_media_matrix",
            }
        )
    return {
        "primary_asin": product["asin"],
        "title": product["title"],
        "format": product["format"],
        "links": links,
        "cover": product["cover_url"],
        "text": " ".join(value for value in (product["title"], product["format"]) if value),
        "source_basis": "public_embedded_state",
        "relation_basis": "embedded_media_matrix"
        if product["media_matrix"]
        else "public_author_state",
        "author_identity": {
            "status": "catalogue_attributed",
            "author_id": author_id,
            "independently_verified": False,
        },
    }


def extract_author_state(
    script_texts: str | list[str], source_url: str, *, allbooks: AllBooksIdentifiers | None = None
) -> dict:
    """Return bounded catalogue claims from supplied public script text only."""
    identity = _source_identity(source_url)
    if identity is None:
        return {"status": "error", "error_code": "unsupported_author_url"}
    safe_url, market, author_id = identity
    diagnostics: Counter[str] = Counter()
    result = {
        "status": "not_found",
        "source_url": safe_url,
        "author_id": author_id,
        "displayed_title_count": None,
        "listed_primary_asins": [],
        "requested_asins": [],
        "products": [],
        "cards": [],
        "coverage": {
            "catalogue_complete": False,
            "independently_verified": False,
            "basis": "Public embedded author-grid state",
        },
    }
    if isinstance(script_texts, str):
        texts = [script_texts]
    elif (
        isinstance(script_texts, list)
        and len(script_texts) <= MAX_SCRIPT_COUNT
        and all(isinstance(text, str) for text in script_texts)
    ):
        texts = script_texts
    else:
        return {**result, "status": "error", "error_code": "invalid_script_input"}
    if sum(len(text) for text in texts) > MAX_SCRIPT_CHARS:
        return {**result, "status": "error", "error_code": "script_input_limit"}
    decoder = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    grids = []
    attempts = 0
    for text in texts:
        processed_until = 0
        for marker in _CONFIG.finditer(text):
            if marker.start() < processed_until:
                continue
            attempts += 1
            if attempts > MAX_CONFIGS:
                diagnostics["config_count_limit"] += 1
                break
            try:
                end = _json_end(text, marker.end())
            except ValueError:
                diagnostics["invalid_or_over_budget_config"] += 1
                # An unbalanced/over-budget assignment makes the remainder of
                # this script ambiguous. Do not rescan overlapping huge tails.
                break
            processed_until = end
            try:
                config, decoded_end = decoder.raw_decode(text[marker.end() : end])
                if decoded_end != end - marker.end() or not isinstance(config, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                diagnostics["invalid_or_over_budget_config"] += 1
                continue
            section = config.get("sectionType")
            if (
                config.get("widgetType") != "ProductGrid"
                or not isinstance(section, str)
                or section not in _SECTION_TYPES
            ):
                continue
            context = _dict(config.get("pageContext"))
            if context.get("authorId") != author_id or context.get("storeType") != "AUTHOR":
                diagnostics["author_identity_mismatch"] += 1
                continue
            if any(
                context.get(key) is not None
                and not (
                    isinstance(context[key], str)
                    and (match := _AUTHOR.search(context[key]))
                    and match[1].upper() == author_id
                )
                for key in ("rootPagePath", "pagePath")
            ):
                diagnostics["author_identity_mismatch"] += 1
                continue
            content = _dict(config.get("content"))
            if content.get("isSuccess") is False:
                diagnostics["catalogue_state_reports_failure"] += 1
                continue
            if allbooks is not None and content.get("isSuccess") is True and allbooks.matches_grid(config):
                allbooks.record(content, "embedded_grid")
            grids.append((section, content))
        if attempts > MAX_CONFIGS:
            break
    listed, requested, products = {}, {}, {}
    counts, response_complete = [], []
    product_chars = 0
    highest_section = max((_SECTION_TYPES[section] for section, _ in grids), default=0)
    for section, content in grids:
        for asin in _asins(content.get("ASINList"), diagnostics):
            if len(listed) < MAX_ASINS:
                listed.setdefault(asin, None)
            else:
                diagnostics["asin_list_limit"] += 1
        for asin in _asins(content.get("requestedAsins"), diagnostics):
            if len(requested) < MAX_ASINS:
                requested.setdefault(asin, None)
            else:
                diagnostics["asin_list_limit"] += 1
        if _SECTION_TYPES[section] == highest_section:
            counts.append(
                {
                    "section_type": section,
                    "total_count": _count(content.get("totalCount")),
                    "total_result_count": _count(content.get("totalResultCount")),
                }
            )
        if isinstance(content.get("allProductsReturned"), bool):
            response_complete.append(content["allProductsReturned"])
        raw_products = content.get("products")
        for raw in raw_products[:MAX_PRODUCTS] if isinstance(raw_products, list) else []:
            if len(products) >= MAX_PRODUCTS or product_chars >= MAX_SAFE_PRODUCT_CHARS:
                diagnostics["product_output_limit"] += 1
                break
            product = _safe_product(raw, safe_url, market, author_id, diagnostics)
            if product and product["asin"] not in products:
                size = len(json.dumps(product, ensure_ascii=False))
                if product_chars + size > MAX_SAFE_PRODUCT_CHARS:
                    diagnostics["product_output_limit"] += 1
                    break
                product_chars += size
                products[product["asin"]] = product
        if isinstance(raw_products, list) and len(raw_products) > MAX_PRODUCTS:
            diagnostics["product_output_limit"] += 1
    reported = {
        row[key]
        for row in counts
        for key in ("total_count", "total_result_count")
        if row[key] is not None
    }
    displayed = next(iter(reported)) if len(reported) == 1 else None
    if len(reported) > 1:
        diagnostics["conflicting_reported_counts"] += 1
    conflicting_asins = {
        asin
        for asin, product in products.items()
        if product["author_match"]["status"]
        in {"different_embedded_author_id", "conflicting_embedded_author_id"}
    }
    for asin in requested:
        if asin in products and asin not in conflicting_asins:
            diagnostics["conflicting_variant_author_omitted"] += sum(
                variant["asin"] in conflicting_asins for variant in products[asin]["media_matrix"]
            )
    cards = [
        _card(products[asin], author_id, conflicting_asins)
        for asin in requested
        if asin in products and asin not in conflicting_asins
    ]
    result.update(
        status="ok" if grids else "not_found",
        displayed_title_count=displayed,
        listed_primary_asins=list(listed),
        requested_asins=list(requested),
        products=list(products.values()),
        cards=cards,
        coverage={
            "catalogue_complete": False,
            "independently_verified": False,
            "basis": "Public embedded author-grid state",
            "reported_counts": counts,
            "reported_title_count": displayed,
            "listed_primary_asin_count": len(listed),
            "requested_asin_count": len(requested),
            "product_record_count": len(products),
            "primary_card_count": len(cards),
            "reported_total_matches_listed_asins": displayed == len(listed)
            if displayed is not None
            else None,
            "reported_total_matches_primary_cards": displayed == len(cards)
            if displayed is not None
            else None,
            "requested_asins_without_product": [asin for asin in requested if asin not in products],
            "requested_asins_with_conflicting_author": [
                asin for asin in requested if asin in conflicting_asins
            ],
            "state_response_all_products_returned": response_complete,
            "limitations": [
                "ASINList contains catalogue-listed candidates, not independently verified author metadata.",
                "Reported total, listed ASINs, requested primary books and edition product records are distinct counts.",
                "allProductsReturned describes an embedded response and never proves the whole author catalogue.",
                "Canonical URLs derived from API product identifiers are not observed page hyperlinks.",
            ],
        },
        diagnostics=[
            {"code": key, "count": value} for key, value in sorted(diagnostics.items()) if value
        ],
    )
    return result
