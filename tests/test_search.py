import json
from unittest.mock import AsyncMock

import pytest

from aster_search import search
from aster_search.retrieval import Download


@pytest.fixture(autouse=True)
def clean_provider_environment(monkeypatch):
    for name in [
        "ASTER_SEARCH_SEARXNG_URL",
        "ASTER_SEARCH_BRAVE_API_KEY",
        "ASTER_SEARCH_TRUSTED_SEARCH_ORIGINS",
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
