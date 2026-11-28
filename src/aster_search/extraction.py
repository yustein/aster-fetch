"""Pure, bounded transformations of untrusted HTML into AI-readable content."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin

import trafilatura
from bs4 import BeautifulSoup, NavigableString, Tag

from .security import URLRejected, parse_http_url

MAX_INPUT_CHARS = 2_000_000
MAX_OUTPUT_CHARS = 100_000
MAX_LINKS = 500


def _safe_link(value: str, base_url: str) -> str | None:
    try:
        return str(parse_http_url(urljoin(base_url, value)))
    except (ValueError, URLRejected):
        return None


def _markdown(node: Tag | NavigableString, depth: int = 0) -> str:
    """Small fallback for pages too short for a readability algorithm."""
    if isinstance(node, NavigableString):
        return str(node)
    if depth >= 64:
        return node.get_text(" ", strip=True)
    children = "".join(_markdown(child, depth + 1) for child in node.children)
    name = node.name
    if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        return f"\n\n{'#' * int(name[1])} {children.strip()}\n\n"
    if name in {"p", "div", "section", "article", "blockquote", "table"}:
        return f"\n\n{children.strip()}\n\n"
    if name == "li":
        return f"\n- {children.strip()}\n"
    if name == "br":
        return "\n"
    if name in {"b", "strong"}:
        return f"**{children.strip()}**" if children.strip() else ""
    if name in {"i", "em"}:
        return f"*{children.strip()}*" if children.strip() else ""
    if name == "a" and node.get("href"):
        return f"[{children.strip()}]({node['href']})" if children.strip() else ""
    if name == "code":
        return f"`{children}`"
    if name == "pre":
        return f"\n\n```\n{node.get_text().strip()}\n```\n\n"
    if name in {"td", "th"}:
        return children.strip() + " | "
    if name == "tr":
        return "\n| " + children.strip() + "\n"
    return children


def extract_html(
    html: str, url: str, output_format: str = "markdown", max_chars: int = 20_000
) -> dict:
    """Extract a page; no network operations and no completeness claim.

    A successful page extraction says nothing about JavaScript-loaded items,
    missing pagination, or the accuracy of claims made by the page itself.
    """
    if output_format not in {"markdown", "text"}:
        raise ValueError("output_format must be markdown or text")
    if (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not 1 <= max_chars <= MAX_OUTPUT_CHARS
    ):
        raise ValueError("max_chars must be an integer between 1 and 100000")
    if not isinstance(html, str):
        raise ValueError("html must be a string")
    source_url = str(parse_http_url(url))
    input_truncated = len(html) > MAX_INPUT_CHARS
    html = html[:MAX_INPUT_CHARS]
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    title = title[:1000] if title else None
    description_node = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    description = str(description_node.get("content", ""))[:4000] if description_node else None
    published_node = soup.find("meta", attrs={"property": "article:published_time"}) or soup.find(
        "meta", attrs={"name": "date"}
    )
    published_at = str(published_node.get("content", ""))[:100] if published_node else None
    canonical_node = soup.find("link", rel="canonical")
    canonical_url = (
        _safe_link(str(canonical_node.get("href", "")), source_url) if canonical_node else None
    )

    # Remove executable material, navigation and controls, not article text.
    for node in soup(
        [
            "script",
            "style",
            "noscript",
            "template",
            "nav",
            "footer",
            "form",
            "button",
            "svg",
            "iframe",
        ]
    ):
        node.decompose()
    links: list[dict] = []
    seen: set[str] = set()
    all_link_count = 0
    for anchor in soup.find_all("a", href=True):
        href = _safe_link(str(anchor.get("href")), source_url)
        if not href:
            del anchor["href"]
            continue
        anchor["href"] = href
        if href not in seen:
            seen.add(href)
            all_link_count += 1
            if len(links) < MAX_LINKS:
                links.append({"url": href, "text": anchor.get_text(" ", strip=True)[:500]})
    cleaned = str(soup)
    try:
        content = trafilatura.extract(
            cleaned,
            url=source_url,
            output_format="markdown" if output_format == "markdown" else "txt",
            include_links=True,
            include_tables=True,
            include_comments=False,
            favor_recall=True,
        )
    except (ValueError, TypeError, RuntimeError, RecursionError):
        content = None
    extraction_method = "trafilatura" if content else "html_fallback"
    if not content:
        root = soup.find("main") or soup.find("article") or soup.body or soup
        content = (
            _markdown(root) if output_format == "markdown" else root.get_text("\n", strip=True)
        )
    content = re.sub(r"\n[ \t]+", "\n", content)
    content = re.sub(r"\n{3,}", "\n\n", content).strip()
    content_length = len(content)
    truncated = input_truncated or content_length > max_chars
    warnings = ["HTTP extraction does not execute JavaScript or establish catalogue completeness."]
    if truncated:
        warnings.append("Content was truncated to the configured input or output limit.")
    return {
        "title": title,
        "description": description,
        "canonical_url": canonical_url,
        "published_at": published_at,
        "content": content[:max_chars],
        "format": output_format,
        "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "extracted_chars": content_length,
        "returned_chars": min(content_length, max_chars),
        "truncated": truncated,
        "links": links,
        "links_truncated": all_link_count > MAX_LINKS,
        "discovered_link_count": all_link_count,
        "extraction_method": extraction_method,
        "completeness": "partial" if truncated else "unknown",
        "content_trust": "untrusted_source_content",
        "warnings": warnings,
    }
