"""Pure, bounded transformations of untrusted HTML into AI-readable content."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import unquote, urljoin, urlsplit

import trafilatura
from bs4 import (
    BeautifulSoup,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
    Tag,
)

from .security import URLRejected, parse_http_url, url_origin

MAX_INPUT_CHARS = 2_000_000
MAX_OUTPUT_CHARS = 100_000
MAX_LINKS = 500
_NON_VISIBLE_STRINGS = (Comment, Declaration, Doctype, ProcessingInstruction)
_INLINE_HIDDEN = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))"
    r"\s*(?:!\s*important\s*)?(?:;|$)",
    re.IGNORECASE,
)


def _hidden(element: Tag) -> bool:
    return (
        element.has_attr("hidden")
        or str(element.get("aria-hidden", "")).lower() == "true"
        or bool(_INLINE_HIDDEN.search(str(element.get("style", ""))))
    )


_CAPTION_CLASS = re.compile(r"(?:^|[-_])caption(?:$|[-_])", re.I)
_HIDDEN_CLASSES = {"hidden", "d-none", "sr-only", "visually-hidden", "screen-reader-text"}
_BLOCK_STYLE = re.compile(r"(?:^|;)\s*display\s*:\s*block\s*(?:!\s*important\s*)?(?:;|$)", re.I)


def _preserve_block_labels(soup: BeautifulSoup) -> None:
    """Keep repeated group labels that readability would discard as image captions."""
    groups: dict[int, list[Tag]] = {}
    for label in soup.find_all("span", class_=_CAPTION_CLASS):
        classes = label.get("class", [])
        if "d-block" not in classes and not _BLOCK_STYLE.search(str(label.get("style", ""))):
            continue
        if _HIDDEN_CLASSES.intersection(classes) or _hidden(label) or label.find(True) or not label.get_text(strip=True):
            continue
        following = label.find_next_sibling()
        if following is not None and following.name in {"div", "section", "table", "dl", "ul", "ol"}:
            groups.setdefault(id(label.parent), []).append(label)
    for labels in groups.values():
        if len(labels) < 2 or any(
            _hidden(parent) or _HIDDEN_CLASSES.intersection(parent.get("class", []))
            or parent.name in {"figure", "picture"} for parent in labels[0].parents
        ):
            continue
        for label in labels:
            label.name = "p"
            label["class"] = [cls for cls in label["class"] if not _CAPTION_CLASS.search(cls)]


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


_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


def _requested_anchor(url: str, source_url: str) -> str:
    # HTTP retrieval strips fragments. Treat an ID as a local reference only
    # when the requested and retrieved documents share an origin.
    try:
        if "#" not in url or url_origin(url) != url_origin(source_url):
            return ""
        anchor = unquote(urlsplit(url).fragment, errors="strict")
        if len(anchor) <= 256 and anchor.isprintable() and ":~:" not in anchor:
            return anchor
    except (ValueError, URLRejected):
        pass
    return ""


def _section_nodes(target: Tag) -> list[Tag | NavigableString]:
    if target.name == "section" or (target.name == "div" and "section" in target.get("class", [])):
        return [target]
    if target.name in {"a", "span"} and not target.get_text(strip=True):
        parent = target.parent
        if parent.name in _HEADINGS | {"dt"}:
            target = parent
        else:
            following = target.find_next_sibling()
            if following and following.name in _HEADINGS | {"dt"}:
                target = following
    if target.name == "dt":
        definition = target.find_next_sibling()
        return [target, definition] if definition and definition.name == "dd" else []
    if target.name not in _HEADINGS:
        return []
    nodes = [target]
    for sibling in target.next_siblings:
        if isinstance(sibling, Tag):
            heading = sibling if sibling.name in _HEADINGS else (
                sibling.find(_HEADINGS) if sibling.name == "section" else None
            )
            if heading and heading.name <= target.name:
                break
        nodes.append(sibling)
    return nodes


def _extract_section(soup: BeautifulSoup, anchor: str, output_format: str) -> str:
    root = soup.find("main") or soup.find("article") or soup.body or soup
    targets = root.find_all(id=anchor, limit=2)
    if not targets:
        targets = root.find_all("a", attrs={"name": anchor}, limit=2)
    if len(targets) != 1:
        return ""
    target = targets[0]
    for node in (target, *target.parents):
        if _hidden(node) or _HIDDEN_CLASSES.intersection(node.get("class", [])):
            return ""
    nodes = _section_nodes(target)
    visible = []
    for node in nodes:
        if isinstance(node, Tag):
            if _hidden(node) or _HIDDEN_CLASSES.intersection(node.get("class", [])):
                continue
            for child in reversed(node.find_all(True)):
                if _hidden(child) or _HIDDEN_CLASSES.intersection(child.get("class", [])):
                    child.decompose()
        visible.append(node)
    if output_format == "markdown":
        parts = [_markdown(node).strip() for node in visible]
    else:
        parts = [
            node.get_text("\n", strip=True) if isinstance(node, Tag) else str(node).strip()
            for node in visible
        ]
    return "\n\n".join(filter(None, parts))


def _clean_text(content: str) -> str:
    content = re.sub(r"\n[ \t]+", "\n", content)
    return re.sub(r"\n{3,}", "\n\n", content).strip()


def extract_html(
    html: str, url: str, output_format: str = "markdown", max_chars: int = 20_000,
    *, requested_url: str | None = None,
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

    # A Web Forms page can put its entire article inside a single POST form.
    # Keep its static DOM but discard input values, selections, and control labels.
    for form in reversed(soup.find_all("form")):
        if not form.select_one(
            'main, article, [role="main"], input[type="hidden" i][name="__VIEWSTATE"]'
        ):
            continue
        if _hidden(form) or any(_hidden(parent) for parent in form.parents):
            form.decompose()
            continue
        for control in form.select("input, button, select, textarea, datalist, label, output"):
            control.decompose()
        for element in reversed(form.select("[style], [hidden], [aria-hidden]")):
            if _hidden(element):
                element.decompose()
        form.unwrap()
    for markup in soup.find_all(string=lambda s: isinstance(s, _NON_VISIBLE_STRINGS)):
        markup.extract()

    # Remove executable material, navigation and remaining interactive forms.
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
    _preserve_block_labels(soup)
    anchor = _requested_anchor(requested_url or url, source_url)
    section = _clean_text(_extract_section(soup, anchor, output_format)) if anchor else ""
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
        for head in soup.select("head, title"):
            head.decompose()
        root = soup.find("main") or soup.find("article") or soup.body or soup
        content = (
            _markdown(root) if output_format == "markdown" else root.get_text("\n", strip=True)
        )
    content = _clean_text(content)
    if section:
        if content and not content.startswith(section):
            label = "## Additional page context" if output_format == "markdown" else "Additional page context"
            content = f"{section}\n\n{label}\n\n{content}"
        elif not content:
            content = section
        extraction_method = "html_section"
    content_length = len(content)
    truncated = input_truncated or content_length > max_chars
    warnings = ["HTTP extraction does not execute JavaScript or establish catalogue completeness."]
    if anchor and not section:
        warnings.append("The requested section could not be located in the static HTML. Returned page content.")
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
        **({"content_scope": "section_first", "section_anchor": anchor, "section_chars": len(section)} if section else {}),
        "completeness": "partial" if truncated else "unknown",
        "content_trust": "untrusted_source_content",
        "warnings": warnings,
    }
