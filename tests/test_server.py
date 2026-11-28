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
            assert response.json()["result"]["serverInfo"]["name"] == "Aster Search"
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

    async def fake_document(url):
        return {"status": "ok", "html": html, "final_url": url,
                "source_url": url, "retrieved_at": "2026-11-28T08:00:00Z", "live": True}

    monkeypatch.setattr(server.retrieval, "fetch_document", fake_document)
    mcp = server.create_server()
    _text, result = await mcp.call_tool("get_book_metadata", {"url": "https://www.amazon.com/dp/B012345678"})
    assert result["retrieval"]["live"] is True
    assert "html" not in result["retrieval"]
    assert result["observed_at"] == "2026-11-28T08:00:00Z"


async def test_book_adapter_rejects_non_amazon_before_network(monkeypatch):
    async def unexpected(url):
        raise AssertionError("must not fetch an unsupported domain")

    monkeypatch.setattr(server.retrieval, "fetch_document", unexpected)
    mcp = server.create_server()
    _text, result = await mcp.call_tool("get_book_metadata", {"url": "https://amazon.com.evil.example/dp/B012345678"})
    assert result["status"] == "error"
