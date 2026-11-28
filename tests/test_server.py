"""Verify the service boundary, including auth and provenance across adapters."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from aster_search import server


async def test_http_requires_auth_before_processing_body():
    mcp = server.create_server()
    app = server.create_http_app(mcp, "a" * 40)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost") as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            response = await client.post("/mcp", headers=headers, content=b"x" * 300_000)
            assert response.status_code == 401
            assert response.json() == {"error": "unauthorized"}
        response = await client.post(
            "/mcp", headers=[("Authorization", "Bearer " + "a" * 40)] * 2,
        )
        assert response.status_code == 401


def test_http_never_starts_without_a_sufficient_token(monkeypatch):
    monkeypatch.delenv("ASTER_SEARCH_API_KEY", raising=False)
    with pytest.raises(ValueError, match="at least 32 bytes"):
        server.create_http_app(server.create_server())


@pytest.mark.parametrize("name", ["ASTER_SEARCH_ALLOWED_HOSTS", "ASTER_SEARCH_ALLOWED_ORIGINS"])
def test_transport_never_accepts_global_wildcard(monkeypatch, name):
    monkeypatch.setenv(name, "*")
    with pytest.raises(ValueError, match="explicit"):
        server.create_server()


async def test_authenticated_http_initializes_and_rejects_unexpected_origin():
    mcp = server.create_server()
    app = server.create_http_app(mcp, "test-" * 8)
    headers = {
        "Authorization": "Bearer " + "test-" * 8,
        "Accept": "application/json, text/event-stream",
    }
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "integration-test", "version": "1"}},
    }
    async with mcp.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost") as client:
            response = await client.post("/mcp", headers=headers, json=payload)
            assert response.status_code == 200
            assert response.json()["result"]["serverInfo"]["name"] == "Aster Search and Retrieve"
            assert "mcp-session-id" not in response.headers
            response = await client.post("/mcp", headers={**headers, "Origin": "https://evil.example"}, json=payload)
            assert response.status_code == 403
            response = await client.post("/mcp", headers={**headers, "Host": "evil.example"}, json=payload)
            assert response.status_code == 421
            response = await client.post("/mcp", headers=headers, content=b"x" * 300_000)
            assert response.status_code == 413


async def test_batch_keeps_input_order_and_per_item_failures(monkeypatch):
    async def fake_fetch(url, output_format, max_chars):
        return {"status": "blocked" if url.endswith("denied") else "ok", "source_url": url}

    monkeypatch.setattr(server.retrieval, "fetch_page", fake_fetch)
    mcp = server.create_server()
    _text, result = await mcp.call_tool("fetch_batch", {"urls": ["https://example.com/denied", "https://example.com/good"]})
    assert result["status"] == "partial"
    assert result["successful"] == 1
    assert [row["status"] for row in result["results"]] == ["blocked", "ok"]


async def test_book_adapter_keeps_retrieval_provenance(monkeypatch):
    html = (Path(__file__).parent / "fixtures" / "book_product.html").read_text()

    async def fake_document(url, **kwargs):
        return {"status": "ok", "html": html, "final_url": url,
                "source_url": url, "retrieved_at": "2026-11-28T08:00:00Z", "live": True}

    monkeypatch.setattr(server.retrieval, "fetch_document", fake_document)
    mcp = server.create_server()
    _text, result = await mcp.call_tool("get_book_metadata", {"url": "https://www.amazon.com/dp/B012345678"})
    assert result["retrieval"]["live"] is True
    assert "html" not in result["retrieval"]
    assert result["observed_at"] == "2026-11-28T08:00:00Z"


async def test_book_adapter_rejects_non_amazon_before_network(monkeypatch):
    async def unexpected(url, **kwargs):
        raise AssertionError("must not fetch an unsupported domain")

    monkeypatch.setattr(server.retrieval, "fetch_document", unexpected)
    mcp = server.create_server()
    _text, result = await mcp.call_tool("get_book_metadata", {"url": "https://amazon.com.evil.example/dp/B012345678"})
    assert result["status"] == "error"


async def test_browser_book_metadata_preserves_partial_retrieval_and_market_scope(monkeypatch):
    html = (Path(__file__).parent / "fixtures" / "book_product.html").read_text()

    async def fake_render(url, **kwargs):
        assert kwargs["allowed_hosts"] == frozenset({"amazon.com", "www.amazon.com"})
        return {"status": "ok", "html": html, "source_url": url, "final_url": url,
                "retrieved_at": "2026-11-28T10:00:00Z", "live": True,
                "completeness": "partial", "traversal": {"limits_hit": ["request_limit"]}}

    monkeypatch.setattr(server.browser, "render_document", fake_render)
    _text, result = await server.create_server().call_tool(
        "get_book_metadata", {"url": "https://www.amazon.com/dp/B012345678", "mode": "browser"}
    )
    assert result["retrieval"]["completeness"] == "partial"
    assert result["retrieval"]["traversal"]["limits_hit"] == ["request_limit"]
    assert "html" not in result["retrieval"]
    assert result["observed_at"] == "2026-11-28T10:00:00Z"


async def test_browser_and_catalogue_mcp_limits_reject_before_execution():
    mcp = server.create_server()
    for name, arguments in (
        ("render_page", {"url": "https://example.com", "max_scrolls": 101}),
        ("render_page", {"url": "https://example.com", "timeout_seconds": 1201}),
        ("crawl_author_catalogue", {"url": "https://www.amazon.com/stores/-/author/B012345678",
                                     "timeout_seconds": 1201}),
        ("crawl_author_catalogue", {"url": "https://www.amazon.com/stores/-/author/B012345678",
                                     "max_pages": 21}),
        ("crawl_author_catalogue", {"url": "https://www.amazon.com/stores/-/author/B012345678",
                                     "expected_asins": ["not-an-asin"]}),
    ):
        with pytest.raises(Exception, match="validation error"):
            await mcp.call_tool(name, arguments)

    _, generic = await mcp.call_tool(
        "render_page", {"url": "https://example.com", "timeout_seconds": 61}
    )
    assert generic["error_code"] == "invalid_argument"
    _, http_catalogue = await mcp.call_tool(
        "crawl_author_catalogue",
        {"url": "https://www.amazon.com/stores/-/author/B012345678", "timeout_seconds": 601},
    )
    assert http_catalogue["error_code"] == "invalid_limits"


async def test_capabilities_does_not_imply_browser_runtime_verified(monkeypatch):
    monkeypatch.delenv("ASTER_SEARCH_BROWSER_ENABLED", raising=False)
    _text, result = await server.create_server().call_tool("capabilities", {})
    assert result["dynamic_browser_rendering"] is False
    assert result["browser"]["runtime_verified"] is False
    assert result["complete_author_catalogue"] is False


async def test_book_redirect_cannot_silently_replace_requested_asin(monkeypatch):
    html = (Path(__file__).parent / "fixtures" / "book_product.html").read_text()

    async def redirected(url, **kwargs):
        return {"status": "ok", "html": html, "source_url": url,
                "final_url": "https://www.amazon.com/dp/B087654321", "live": True}

    monkeypatch.setattr(server.retrieval, "fetch_document", redirected)
    _text, result = await server.create_server().call_tool(
        "get_book_metadata", {"url": "https://www.amazon.com/dp/B012345678"}
    )
    assert result["status"] == "error"
    assert result["error_code"] == "redirect_identity_mismatch"
    assert result["requested_asin"] == "B012345678"
    assert "work" not in result
    assert "html" not in result["retrieval"]


async def test_book_metadata_requires_product_url_before_network(monkeypatch):
    async def unexpected(*args, **kwargs):
        raise AssertionError("an author URL is not a product listing")

    monkeypatch.setattr(server.retrieval, "fetch_document", unexpected)
    _text, result = await server.create_server().call_tool(
        "get_book_metadata", {"url": "https://www.amazon.com/stores/-/author/B012345678"}
    )
    assert result["error_code"] == "unsupported_product_url"


async def test_browser_discovery_keeps_links_removed_from_final_dom(monkeypatch):
    async def rendered(url, **kwargs):
        return {"status": "ok", "html": "<html><title>Author</title><body></body></html>",
                "source_url": url, "final_url": url, "live": True,
                "traversal": {"observed_links": [
                    {"url": "https://www.amazon.com/dp/B012345678", "text": "Earlier card"},
                    {"url": "https://www.amazon.com/dp/B012345678", "text": "Duplicate"},
                ]}}

    monkeypatch.setattr(server.browser, "render_document", rendered)
    _text, result = await server.create_server().call_tool(
        "discover_author_books", {"url": "https://www.amazon.com/stores/-/author/B087654321",
                                    "mode": "browser"}
    )
    assert result["cumulative_browser_candidates_added"] == 1
    assert result["completeness"]["discovered_count"] == 1
    assert result["completeness"]["status"] == "partial"
    assert result["items"][0]["author_match"] == "unverified"
