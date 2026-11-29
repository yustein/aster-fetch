import pytest
from bs4 import BeautifulSoup

from aster_search.extraction import _preserve_block_labels, extract_html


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


@pytest.mark.parametrize("output_format", ["markdown", "text"])
def test_repeated_visible_block_captions_keep_their_group_values(output_format):
    html = """<html><body><main><article><h1>Visitor information</h1>
    <p>Information about admission and the visitor center is available in advance.
    Please consult office hours before making the journey.</p></article><section>
    <span class="d-block caption-text">Autumn access window</span>
    <div><span>08:30-21:00</span></div><div>Office closing 20:15</div>
    <span style="display: block" class="group-caption">Winter access window</span>
    <div><span>08:30-17:30</span></div><div>Office closing 16:45</div>
    </section></main></body></html>"""
    body = extract_html(html, "https://example.com/visit", output_format)["content"]
    facts = ("Autumn access window", "08:30-21:00", "20:15",
             "Winter access window", "08:30-17:30", "16:45")
    positions = [body.index(fact) for fact in facts]
    assert positions == sorted(positions)
    assert all(body.count(label) == 1 for label in ("Autumn access window", "Winter access window"))


def test_block_label_promotion_excludes_hidden_figure_and_isolated_captions():
    markup = '<span class="d-block caption-text">Label</span><div>Value</div>'
    html = (
        f'<figure>{markup * 2}</figure><div hidden>{markup * 2}</div>'
        f'<div class="visually-hidden">{markup * 2}</div><div>{markup}</div>'
        + markup.replace("d-block", "d-block sr-only") * 2
    )
    soup = BeautifulSoup(html, "html.parser")
    _preserve_block_labels(soup)
    assert len(soup.select("span.caption-text")) == 9
    assert not soup.find("p")


@pytest.mark.parametrize("output_format", ["markdown", "text"])
def test_fragment_extracts_named_section_before_the_page_output_limit(output_format):
    url = "https://example.com/manual"
    html = """
    <main><h1>Manual</h1><p>Unrelated introduction.</p>
    <section id="partagé"><h2>Public link</h2>
    <ul><li>Set an expiration date for the public link.</li></ul>
    <p class="hidden">Hidden copy.</p></section>
    <section><h2>Private shares</h2><p>Unrelated private share.</p></section>
    </main>"""
    full = extract_html(html, url + "#partag%C3%A9", output_format, max_chars=500)
    limited = extract_html(html, url + "#partag%C3%A9", output_format, max_chars=12)

    assert full["extraction_method"] == "html_section"
    assert full["content_scope"] == "section_first"
    assert full["section_anchor"] == "partagé"
    section = full["content"][:full["section_chars"]]
    assert "Set an expiration date" in section
    assert "Unrelated" not in section
    assert "Hidden copy" not in section
    assert "Unrelated private share" in full["content"][full["section_chars"]:]
    assert len(limited["content"]) == 12
    assert limited["content_hash"] == full["content_hash"]
    assert limited["truncated"]


def test_heading_anchor_keeps_subsections_and_stops_before_next_peer():
    result = extract_html(
        """<main><h2>Before</h2><p>BEFORE</p><span id="timeout"></span>
        <h2>Timeouts</h2><p>Set separate values for both phases.</p>
        <h3>Example</h3><pre><code>timeout=(2, 5)</code></pre>
        <h2>After</h2><p>AFTER</p></main>""",
        "https://example.com/manual#timeout",
    )
    assert result["section_anchor"] == "timeout"
    assert "timeout=(2, 5)" in result["content"]
    section = result["content"][:result["section_chars"]]
    assert "BEFORE" not in section
    assert "AFTER" not in section


def test_fragment_extracts_definition_without_adjacent_options():
    result = extract_html(
        """<main><dl><dt><span id="option"></span><code>--local</code></dt>
        <dd><p>Reads files in the named directory.</p></dd>
        <dt>--remote</dt><dd><p>Reads a remote source.</p></dd></dl></main>""",
        "https://example.com/manual#option",
    )
    assert result["section_anchor"] == "option"
    assert "Reads files" in result["content"]
    assert "--remote" not in result["content"][:result["section_chars"]]


@pytest.mark.parametrize(
    "target",
    ['<h2 id="target" hidden>Hidden heading</h2>',
     '<h2 id="target">A</h2><h2 id="target">B</h2>',
     '<a id="target" href="/link">Unrelated inline link</a>',
     '<h2 id="unrelated">Missing section</h2>'],
)
def test_missing_hidden_duplicate_or_inline_target_falls_back(target):
    result = extract_html(
        f"<main><p>Public manual text.</p>{target}</main>",
        "https://example.com/manual#target",
    )
    assert "section_anchor" not in result
    assert "Public manual text" in result["content"]
    assert any("could not be located" in warning for warning in result["warnings"])


def test_cross_origin_redirect_ignores_the_original_fragment():
    result = extract_html(
        "<main><p>Landing page.</p><h2 id='target'>Other publisher</h2><p>Body text.</p></main>",
        "https://redirected.example/manual",
        requested_url="https://example.com/manual#target",
    )
    assert "section_anchor" not in result
    assert "Landing page." in result["content"]
