import pytest

from aster_search import retrieval
from aster_search.extraction import extract_html

URL = "https://example.org/collection"


@pytest.mark.parametrize("output_format", ["markdown", "text"])
def test_extracts_visible_catalogue_from_page_wide_webform(output_format):
    html = """<html><head><title>Collection</title></head><body>
    <!-- tracking annotation --> <form method="post" action="/publish">
    <input type="hidden" name="__VIEWSTATE" value="state-sentinel">
    <div><h2>River delta</h2><p>Survey 28</p>
    <a href="/survey/28">Survey record</a></div>
    <label>Control label<input type="password" value="password-sentinel"></label>
    <textarea>typed-sentinel</textarea><select><option>option-sentinel</option></select>
    <button>submit-sentinel</button><output>output-sentinel</output>
    <span hidden>hidden-sentinel</span><span aria-hidden="true">aria-sentinel</span>
    <span style="color: red; DISPLAY : none !important">style-sentinel</span>
    <span style="visibility: hidden">invisible-sentinel</span><span style="display:inline">Visible text</span>
    </form></body></html>"""
    result = extract_html(html, URL, output_format)
    assert "River delta" in result["content"]
    assert "Survey 28" in result["content"]
    assert "Visible text" in result["content"]
    assert result["links"] == [{"text": "Survey record", "url": "https://example.org/survey/28"}]
    assert "sentinel" not in str(result)
    assert "tracking annotation" not in str(result)
    assert "Control label" not in str(result)


@pytest.mark.parametrize("landmark", ["main", "article", 'section role="main"'])
def test_preserves_editorial_landmarks_in_forms_and_drops_unrelated_forms(landmark):
    name = landmark.split()[0]
    html = f"""<form><{landmark}><h1>Species survey</h1><p>Field observations</p>
    </{name}></form><form><p>Ancillary form</p><button>Subscribe</button></form>
    <form hidden><main>Invisible content</main></form>
    <div style="display:none"><form><main>Hidden ancestor</main></form></div>"""
    result = extract_html(html, URL)
    assert "Field observations" in result["content"]
    assert "Ancillary form" not in result["content"]
    assert "Invisible content" not in result["content"]
    assert "Hidden ancestor" not in result["content"]


@pytest.mark.parametrize("output_format", ["markdown", "text"])
async def test_comments_and_document_metadata_are_not_extracted_content(monkeypatch, output_format):
    async def shell(url):
        return {
            "status": "ok",
            "content_type": "text/html",
            "final_url": url,
            "html": "<!doctype html><head><title>Application</title></head><!-- tracking -->",
            "warnings": [],
        }

    monkeypatch.setattr(retrieval, "fetch_document", shell)
    result = await retrieval.fetch_page(URL, output_format)
    assert result["status"] == "error"
    assert result["error_code"] == "empty_content"
    assert result["title"] == "Application"
    assert result["content"] == ""
