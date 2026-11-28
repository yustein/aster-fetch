import gzip

import httpx
import pytest

from aster_search import retrieval
from aster_search.security import URLRejected, ValidatedTarget, parse_http_url

RealAsyncClient = httpx.AsyncClient


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, value):
        self.value = value

    async def __aiter__(self):
        yield self.value


def streamed_response(
    status=200, body=b"<html><h1>Article</h1><p>Useful content.</p></html>", headers=None
):
    return httpx.Response(
        status,
        headers={"content-type": "text/html; charset=utf-8", **(headers or {})},
        stream=BytesStream(body),
    )


def wire_mock(monkeypatch, handler, validations=None):
    async def validate(url, **kwargs):
        if validations is not None:
            validations.append(url)
        parsed = parse_http_url(url)
        if parsed.host in {"127.0.0.1", "169.254.169.254"}:
            raise URLRejected("private_address", "Private network destination denied.")
        return ValidatedTarget(parsed, ("93.184.216.34",))

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return RealAsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(retrieval, "validate_target", validate)
    monkeypatch.setattr(retrieval.httpx, "AsyncClient", client)


async def test_fetch_pins_ip_and_keeps_tls_identity(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request)
        return streamed_response()

    wire_mock(monkeypatch, handler)
    data = await retrieval.fetch_page("https://example.com/article")
    assert data["status"] == "ok"
    assert data["live"] is True
    assert data["source_url"] == data["final_url"] == "https://example.com/article"
    assert seen[0].url.host == "93.184.216.34"
    assert seen[0].headers["host"] == "example.com"
    assert seen[0].extensions["sni_hostname"] == "example.com"
    assert "html" not in data
    assert data["completeness"] == "unknown"


async def test_redirect_to_private_host_is_rejected_before_second_request(monkeypatch):
    requests = []
    validations = []

    def handler(request):
        requests.append(request)
        return streamed_response(302, headers={"location": "http://169.254.169.254/metadata"})

    wire_mock(monkeypatch, handler, validations)
    data = await retrieval.fetch_page("https://example.com/")
    assert data["status"] == "error"
    assert data["error_code"] == "private_address"
    assert len(requests) == 1
    assert len(validations) == 2


async def test_relative_redirect_uses_original_domain(monkeypatch):
    validations = []

    def handler(request):
        if request.url.path == "/old":
            return streamed_response(302, headers={"location": "/new"})
        return streamed_response()

    wire_mock(monkeypatch, handler, validations)
    data = await retrieval.fetch_page("https://example.com/old")
    assert data["status"] == "ok"
    assert data["final_url"] == "https://example.com/new"
    assert validations == ["https://example.com/old", "https://example.com/new"]


@pytest.mark.parametrize("status", [401, 403, 429, 451])
async def test_access_refusals_are_structured(monkeypatch, status):
    wire_mock(monkeypatch, lambda request: streamed_response(status))
    data = await retrieval.fetch_page("https://example.com/")
    assert data["status"] == "blocked"
    assert "content" not in data
    assert data["http_status"] == status


async def test_http_200_amazon_robot_check_is_not_success(monkeypatch):
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(
            body=b"<title>Robot Check</title><form>Enter the characters you see below</form>"
        ),
    )
    data = await retrieval.fetch_page("https://www.amazon.com/dp/B012345678")
    assert data["status"] == "blocked"
    assert data["error_code"] == "target_challenge"


async def test_decompression_bomb_is_bounded(monkeypatch):
    payload = gzip.compress(b"A" * 5000)
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(body=payload, headers={"content-encoding": "gzip"}),
    )
    with pytest.raises(retrieval.RetrievalError, match="decompressed"):
        await retrieval.request_bytes("https://example.com/", max_bytes=100)


async def test_supported_gzip_stream(monkeypatch):
    payload = gzip.compress(b"<h1>Compression works</h1><p>Retrieved over gzip.</p>")
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(body=payload, headers={"content-encoding": "gzip"}),
    )
    data = await retrieval.fetch_page("https://example.com/")
    assert data["status"] == "ok"
    assert "Compression works" in data["content"]


async def test_binary_document_rejected(monkeypatch):
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(
            body=b"%PDF-1.7", headers={"content-type": "application/pdf"}
        ),
    )
    data = await retrieval.fetch_page("https://example.com/file.pdf")
    assert data["error_code"] == "unsupported_content_type"


async def test_plain_text_is_not_interpreted_as_html(monkeypatch):
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(
            body=b"Keep <tag> literally.", headers={"content-type": "text/plain"}
        ),
    )
    data = await retrieval.fetch_page("https://example.com/plain")
    assert data["content"] == "Keep <tag> literally."


async def test_provider_credentials_cannot_follow_redirect(monkeypatch):
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(302, headers={"location": "https://evil.example/steal"}),
    )
    with pytest.raises(retrieval.RetrievalError, match="redirected"):
        await retrieval.request_bytes(
            "https://example.com/",
            headers={"X-Subscription-Token": "secret"},
            allow_redirects=False,
        )


async def test_url_credentials_are_not_returned():
    data = await retrieval.fetch_page("https://user:secret@example.com/")
    assert data["error_code"] == "url_credentials"
    assert "secret" not in str(data)


async def test_challenge_documentation_is_not_misclassified(monkeypatch):
    html = b"""<html><title>How CAPTCHA works</title><article>
    <p>Cloudflare uses cf-chl- identifiers. Amazon can display /errors/validateCaptcha.
    A challenge may ask you to verify you are human.</p></article>
    <form action="/subscribe"><label>Subscribe to the newsletter</label></form></html>"""
    wire_mock(monkeypatch, lambda request: streamed_response(body=html))
    data = await retrieval.fetch_page("https://example.com/captcha-explainer")
    assert data["status"] == "ok"
    assert "Cloudflare" in data["content"]


async def test_amazon_challenge_form_without_title_is_blocked(monkeypatch):
    html = b'<form action="/errors/validateCaptcha"><input name="guess"></form>'
    wire_mock(monkeypatch, lambda request: streamed_response(body=html))
    data = await retrieval.fetch_page("https://www.amazon.com/dp/B012345678")
    assert data["status"] == "blocked"


async def test_plain_text_challenge_example_is_not_html(monkeypatch):
    body = b"Documentation example: <title>Robot Check</title>"
    wire_mock(
        monkeypatch,
        lambda request: streamed_response(body=body, headers={"content-type": "text/plain"}),
    )
    data = await retrieval.fetch_page("https://example.com/captcha.txt")
    assert data["status"] == "ok"
    assert data["content"] == body.decode()
