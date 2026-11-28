import json
import logging
import sys
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from aster_search import cli, search
from aster_search.retrieval import Download


@pytest.fixture(autouse=True)
def clean_provider_environment(monkeypatch):
    for name in [
        "ASTER_SEARCH_SEARXNG_URL",
        "ASTER_SEARCH_BRAVE_API_KEY",
        "ASTER_SEARCH_TRUSTED_SEARCH_ORIGINS",
        "ASTER_SEARCH_KEENABLE_ENABLED",
    ]:
        monkeypatch.delenv(name, raising=False)


def response(data, status=200):
    return Download(
        "https://search.example/search",
        status,
        json.dumps(data).encode(),
        "application/json",
        "utf-8",
        0,
    )


async def test_unconfigured_is_honest_and_does_not_access_network(monkeypatch):
    request = AsyncMock(side_effect=AssertionError("No network expected"))
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("some books")
    assert result["status"] == "not_configured"
    assert result["results"] == []
    request.assert_not_awaited()


async def test_searxng_normalizes_deduplicates_and_enforces_site(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_SEARXNG_URL", "http://127.0.0.1:8888")
    monkeypatch.setenv("ASTER_SEARCH_TRUSTED_SEARCH_ORIGINS", "http://127.0.0.1:8888")
    request = AsyncMock(
        return_value=response(
            {
                "results": [
                    {
                        "url": "https://example.com/book",
                        "title": "A book",
                        "content": "<b>Useful</b> snippet",
                    },
                    {"url": "https://example.com/book", "title": "Duplicate"},
                    {"url": "https://other.example/book", "title": "Wrong site"},
                    {"url": "javascript:alert(1)", "title": "Invalid"},
                    {"url": "https://shop.example.com/book", "title": "Subdomain"},
                ]
            }
        )
    )
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("books", site="example.com")
    assert result["status"] == "ok"
    assert len(result["results"]) == 2
    assert result["results"][0]["snippet"] == "Useful snippet"
    assert result["live_search"] and not result["page_content_live"]
    assert all(not item["content_live_verified"] for item in result["results"])
    assert request.call_args.kwargs["trusted_origins"] == frozenset({"http://127.0.0.1:8888"})
    assert request.call_args.kwargs["allow_redirects"] is False


async def test_brave_key_goes_only_to_header(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_BRAVE_API_KEY", "test-secret")
    request = AsyncMock(
        return_value=response(
            {
                "web": {
                    "results": [
                        {
                            "title": "Result",
                            "url": "https://example.com",
                            "description": "Description",
                        }
                    ]
                }
            }
        )
    )
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("question")
    assert result["status"] == "ok"
    assert request.call_args.kwargs["headers"]["X-Subscription-Token"] == "test-secret"
    assert "test-secret" not in request.call_args.args[0]
    assert "test-secret" not in str(result)


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "provider_denied"),
        (403, "provider_denied"),
        (429, "provider_rate_limited"),
        (500, "provider_http_error"),
    ],
)
async def test_provider_failure_is_not_empty_success(monkeypatch, status, code):
    monkeypatch.setenv("ASTER_SEARCH_BRAVE_API_KEY", "test-secret")
    monkeypatch.setattr(
        search, "request_bytes", AsyncMock(return_value=response({"error": "secret body"}, status))
    )
    result = await search.search_web("books")
    assert result["status"] == "error"
    assert result["error_code"] == code
    assert "secret" not in str(result)


async def test_malformed_json_cannot_leak_provider_body(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_BRAVE_API_KEY", "test-secret")
    download = Download(
        "https://search.example", 200, b"test-secret not JSON", "text/plain", "utf-8", 0
    )
    monkeypatch.setattr(search, "request_bytes", AsyncMock(return_value=download))
    result = await search.search_web("books")
    assert result["error_code"] == "provider_response_error"
    assert "test-secret" not in str(result)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": ""},
        {"query": "test", "max_results": 0},
        {"query": "test", "max_results": True},
        {"query": "test", "site": "evil.com/path"},
        {"query": "test", "provider": "nonexistent"},
    ],
)
async def test_invalid_arguments_fail_without_network(kwargs):
    result = await search.search_web(**kwargs)
    assert result["error_code"] == "invalid_argument"

@pytest.mark.parametrize("enabled", [None, "0", "false"])
async def test_keenable_requires_operator_opt_in(monkeypatch, enabled):
    if enabled is not None:
        monkeypatch.setenv("ASTER_SEARCH_KEENABLE_ENABLED", enabled)
    request = AsyncMock()
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("books", provider="keenable")
    assert result["status"] == "not_configured"
    request.assert_not_awaited()


async def test_keenable_uses_public_api_and_preserves_provenance(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_KEENABLE_ENABLED", "1")
    request = AsyncMock(return_value=response({"results": [
        {"url": "https://example.com/docs", "title": "Docs", "snippet": "<b>Indexed</b> text",
         "acquired_at": "2026-01-13T00:00:00Z"},
        {"url": "https://other.example/news", "title": "Wrong site"},
        {"url": "https://example.com/news", "title": "News", "published_at": "2026-01-01"},
    ]}))
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("books & news", max_results=2, site="example.com")
    assert result["status"] == "ok"
    assert result["provider"] == "keenable"
    assert result["live_search"] and not result["page_content_live"]
    url = urlsplit(request.call_args.args[0])
    assert (url.scheme, url.netloc, url.path) == ("https", "api.keenable.ai", "/v1/search/public")
    assert parse_qs(url.query) == {
        "query": ["books & news"], "site": ["example.com"], "max_results": ["2"],
        "snippet_max_length": ["2000"], "disable_cards": ["true"],
    }
    assert request.call_args.kwargs["headers"] == {
        "Accept": "application/json", "X-Keenable-Title": "Aster Search"
    }
    assert request.call_args.kwargs["trusted_origins"] == frozenset()
    assert request.call_args.kwargs["allow_redirects"] is False
    first, second = result["results"]
    assert first["snippet"] == "Indexed text"
    assert first["acquired_at"] == "2026-01-13T00:00:00Z"
    assert first["published_at"] is None and not first["content_live_verified"]
    assert second["published_at"] == "2026-01-01" and second["acquired_at"] is None


@pytest.mark.parametrize(
    "payload,status,code",
    [({"error": "failure"}, 200, "provider_response_error"), ({}, 429, "provider_rate_limited")],
)
async def test_keenable_failure_does_not_retry_or_return_empty_success(monkeypatch, payload, status, code):
    monkeypatch.setenv("ASTER_SEARCH_KEENABLE_ENABLED", "1")
    request = AsyncMock(return_value=response(payload, status))
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("test")
    assert result["status"] == "error" and result["error_code"] == code
    request.assert_awaited_once()

def test_cli_excludes_outbound_query_from_diagnostic_logs(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger="httpx")
    caplog.set_level(logging.DEBUG, logger="httpcore")

    async def simulated_search(*args):
        transport = httpx.MockTransport(lambda _: httpx.Response(200))
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://example.com/search?q=private-query-marker")
        logging.getLogger("httpcore.connection").debug("private-header-marker")
        logging.getLogger("httpcore").warning("transport warning retained")
        return {"status": "ok"}

    monkeypatch.setattr(search, "search_web", simulated_search)
    monkeypatch.setattr(sys, "argv", ["aster-search", "search", "example"])
    cli.main()
    assert "private-query-marker" not in caplog.text
    assert "private-header-marker" not in caplog.text
    assert "transport warning retained" in caplog.text
