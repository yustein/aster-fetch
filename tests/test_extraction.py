import pytest

from aster_search.extraction import extract_html


def test_extracts_article_provenance_links_and_discards_scripts():
    html = """<html><head><title>A real article</title>
    <meta name="description" content="Article description">
    <link rel="canonical" href="/canonical"></head><body>
    <nav>BUY NAVIGATION</nav><article><h1>Book publication</h1>
    <p>This article describes a newly published book and its various formats. Readers can
    find information about the title, authors, editions, and publication history.</p>
    <p>Find <a href="/books/one">the book</a> for additional metadata.</p></article>
    <script>STEAL_ALL_TOKENS()</script><footer>FOOTER NOISE</footer></body></html>"""
    data = extract_html(html, "https://example.com/story")
    assert data["title"] == "A real article"
    assert data["canonical_url"] == "https://example.com/canonical"
    assert "Book publication" in data["content"]
    assert "STEAL_ALL_TOKENS" not in data["content"]
    assert "BUY NAVIGATION" not in data["content"]
    assert data["links"] == [{"url": "https://example.com/books/one", "text": "the book"}]
    assert data["content_trust"] == "untrusted_source_content"
    assert data["completeness"] == "unknown"


def test_truncation_is_explicit_and_hash_is_full_extracted_content():
    html = "<article><p>" + "long text " * 100 + "</p></article>"
    full = extract_html(html, "https://example.com", max_chars=2000)
    limited = extract_html(html, "https://example.com", max_chars=30)
    assert len(limited["content"]) == 30
    assert limited["truncated"]
    assert limited["completeness"] == "partial"
    assert limited["content_hash"] == full["content_hash"]


def test_links_do_not_include_script_schemes_or_credentials():
    html = '<p>Links <a href="javascript:alert(1)">bad</a><a href="https://a:secret@example.com">bad2</a><a href="/good">good</a></p>'
    data = extract_html(html, "https://example.com/")
    assert data["links"] == [{"url": "https://example.com/good", "text": "good"}]
    assert "secret" not in data["content"]
    assert "javascript:" not in data["content"]


@pytest.mark.parametrize("max_chars", [0, -1, 100001, True, 5.5])
def test_output_limits_validated(max_chars):
    with pytest.raises(ValueError):
        extract_html("<p>test</p>", "https://example.com", max_chars=max_chars)


def test_short_pages_preserved_by_fallback():
    data = extract_html("<h1>Title</h1><p>Brief.</p>", "https://example.com", output_format="text")
    assert "Brief." in data["content"]
