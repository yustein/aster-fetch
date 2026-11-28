import json
from unittest.mock import AsyncMock

import pytest

from aster_search import search
from aster_search.retrieval import Download


async def search_response(monkeypatch, payload):
    monkeypatch.setenv("ASTER_SEARCH_SEARXNG_URL", "https://search.example")
    response = Download(
        "https://search.example/search", 200, json.dumps(payload).encode(),
        "application/json", "utf-8", 0,
    )
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(search, "request_bytes", request)
    result = await search.search_web("local tree species", provider="searxng")
    request.assert_awaited_once()
    return result


async def test_upstreams_and_credits_survive_partial_coverage(monkeypatch):
    result = await search_response(monkeypatch, {
        "results": [{
            "url": "https://example.org/source",
            "engine": "wiby",
            "engines": ["freeserp", "wiby", "wikipedia", "<bad>"],
        }],
        "unresponsive_engines": [["another engine", "private upstream diagnostic"]],
    })
    assert result["status"] == "ok"
    assert result["unresponsive_engines"] == ["another engine"]
    assert "private upstream diagnostic" not in str(result)
    item = result["results"][0]
    assert item["upstream_engines"] == ["wiby", "freeserp", "wikipedia"]
    assert item["upstream_links"] == {"wiby": "https://wiby.me/", "freeserp": "https://freeserp.ai/"}
    assert not item["content_live_verified"]


@pytest.mark.parametrize("rows", [[], [{"url": "invalid"}]])
async def test_incomplete_search_does_not_report_an_empty_success(monkeypatch, rows):
    result = await search_response(monkeypatch, {
        "results": rows,
        "unresponsive_engines": [["primary", "failed"], "secondary", ["<bad>", "private"]],
    })
    assert result["status"] == "error"
    assert result["error_code"] == "provider_incomplete_results"
    assert result["unresponsive_engines"] == ["primary", "secondary"]
    assert result["returned_count"] == 0


async def test_genuine_no_matches_remains_an_empty_success(monkeypatch):
    result = await search_response(monkeypatch, {"results": [], "unresponsive_engines": []})
    assert result["status"] == "ok" and result["returned_count"] == 0
