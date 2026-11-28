"""Native transport policy: read operation boundaries and denial-page handling."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aster_search import browser
from aster_search.browser_native import NativeRequestPolicy, author_catalogue_post_allowed
from aster_search.browser_worker import RenderState
from aster_search.retrieval import _blocked_html

AUTHOR = "B0AUTH0001"
URL = f"https://www.amazon.com/stores/Example/author/{AUTHOR}/allbooks"


def read_request(**changes):
    payload = {
        "requestContext": {"pageSubType": "Author", "sessionId": "never-return-this"},
        "pageContext": {"storeType": "AUTHOR", "authorId": AUTHOR,
                        "rootPagePath": f"/author/{AUTHOR}", "pagePath": f"/author/{AUTHOR}/allbooks"},
        "widgetType": "ProductGrid", "sectionType": "AuthorAllBooksProductGrid",
        "productGridType": "ma", "isManualGrid": True,
        "content": {"includeOutOfStock": True}, "includeOutOfStock": True,
        "endpoint": "ajax-data", "ASINList": ["B0BOOK0001"],
    }
    payload.update(changes)
    return SimpleNamespace(url="https://www.amazon.com/juvec", method="POST", resource_type="xhr",
                           post_data=json.dumps(payload), is_navigation_request=lambda: False)


def test_exact_public_catalogue_read_is_recognized():
    assert author_catalogue_post_allowed(read_request(), URL)


@pytest.mark.parametrize("change", [
    {"endpoint": "add-to-cart"}, {"widgetType": "Checkout"},
    {"sectionType": "AuthorRecommendations"}, {"ASINList": ["invalid"]},
    {"ASINList": ["B0BOOK0001"] * 49}, {"mutation": "purchase"},
    {"content": {"includeOutOfStock": True, "action": "write"}},
    {"pageContext": {"authorId": "B0OTHER001", "storeType": "AUTHOR"}},
])
def test_non_catalogue_payloads_are_denied(change):
    assert not author_catalogue_post_allowed(read_request(**change), URL)


@pytest.mark.parametrize("url", [
    "https://evil.example/juvec", "https://www.amazon.com/juvec?endpoint=write",
    "https://www.amazon.com:8443/juvec", "https://user:pass@www.amazon.com/juvec",
    "https://www.amazon.com/cart", "http://www.amazon.com/juvec",
])
def test_read_operation_is_scoped_to_exact_origin_and_path(url):
    request = read_request()
    request.url = url
    assert not author_catalogue_post_allowed(request, URL)


DENIAL = "<html><title>Amazon.com</title><h1>Access restricted</h1><p>Continued access by an unauthorized AI agent violates the conditions.</p></html>"


def test_http200_automation_denial_is_not_usable_content():
    assert _blocked_html(DENIAL)
    assert not _blocked_html("<h1>Research</h1><p>A paper about an unauthorized AI agent and access restricted notices.</p>")


async def test_catalogue_read_does_not_follow_redirects_and_preserves_denial():
    state = RenderState(requests_attempted=0)
    policy = NativeRequestPolicy(URL, state, author_profile=True)
    response = SimpleNamespace(status=200, body=AsyncMock(return_value=DENIAL.encode()), dispose=AsyncMock())
    route = SimpleNamespace(request=read_request(), fetch=AsyncMock(return_value=response),
                            abort=AsyncMock(), fulfill=AsyncMock(), continue_=AsyncMock())
    await policy.route(route)
    assert route.fetch.call_args.kwargs["max_redirects"] == 0
    assert route.fetch.call_args.kwargs["max_retries"] == 0
    assert policy.catalogue_error == "catalogue_access_denied"
    route.fulfill.assert_not_called()
    response.dispose.assert_awaited_once()
    assert "never-return-this" not in json.dumps(state.evidence())
    route.fetch.reset_mock()
    await policy.route(route)
    route.fetch.assert_not_called()


async def test_post_redirect_is_not_fulfilled():
    policy = NativeRequestPolicy(URL, RenderState(), author_profile=True)
    response = SimpleNamespace(status=307, body=AsyncMock(), dispose=AsyncMock())
    route = SimpleNamespace(request=read_request(), fetch=AsyncMock(return_value=response),
                            abort=AsyncMock(), fulfill=AsyncMock())
    await policy.route(route)
    route.fulfill.assert_not_called()
    response.body.assert_not_called()
    assert policy.state.failures[0]["code"] == "catalogue_post_redirect_denied"


@pytest.mark.parametrize(("timeout", "expected"), [(None, 900), (1200, 1200)])
async def test_operator_selects_native_transport_not_tool_caller(monkeypatch, timeout, expected):
    monkeypatch.setenv("ASTER_SEARCH_BROWSER_ENABLED", "1")
    monkeypatch.setenv("ASTER_SEARCH_BROWSER_TRANSPORT", "native")
    monkeypatch.setattr(browser.importlib.util, "find_spec", lambda name: object())
    worker = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(browser, "_run_worker", worker)
    await browser.render_document(URL, interaction_profile="amazon_author", wait_ms=5000, timeout_seconds=timeout)
    payload = deepcopy(worker.call_args.args[0])
    assert payload["transport"] == "native"
    assert payload["interaction_profile"] == "amazon_author"
    assert payload["wait_ms"] == 5000
    assert payload["timeout_seconds"] == expected


async def test_native_plain_http_and_unknown_profile_are_rejected(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_BROWSER_TRANSPORT", "native")
    for url, kwargs, code in [
        ("http://example.com", {}, "https_required"),
        (URL, {"interaction_profile": "click_anything"}, "invalid_argument"),
        (URL, {"interaction_profile": "amazon_author", "timeout_seconds": 1201}, "invalid_argument"),
        ("https://example.com", {"timeout_seconds": 61}, "invalid_argument"),
        ("https://example.com", {"interaction_profile": "amazon_author"}, "invalid_argument"),
    ]:
        result = await browser.render_document(url, **kwargs)
        assert result["error_code"] == code


@pytest.mark.parametrize("observed", [
    f"https://www.amazon.com.tr/stores/-/author/{AUTHOR}",
    f"https://example.com/stores/-/author/{AUTHOR}",
    "https://www.amazon.com/stores/-/author/B0OTHER001",
])
def test_author_navigation_rejects_market_or_identity_change(observed):
    from aster_search.browser_native import _same_author_page
    assert not _same_author_page(URL, observed)
    assert _same_author_page(URL, f"https://amazon.com/stores/author/{AUTHOR}/allbooks")


async def test_pending_catalogue_read_reserves_request_budget():
    import asyncio
    state = RenderState(requests_attempted=799)
    policy = NativeRequestPolicy(URL, state, author_profile=True)
    started = asyncio.Event()
    release = asyncio.Event()
    response = SimpleNamespace(status=200, body=AsyncMock(return_value=b"{}"), dispose=AsyncMock())
    async def fetch(**kwargs):
        started.set()
        await release.wait()
        return response
    first = SimpleNamespace(request=read_request(), fetch=AsyncMock(side_effect=fetch),
                            abort=AsyncMock(), fulfill=AsyncMock())
    second = SimpleNamespace(request=read_request(), fetch=AsyncMock(),
                             abort=AsyncMock(), fulfill=AsyncMock())
    task = asyncio.create_task(policy.route(first))
    await started.wait()
    await policy.route(second)
    second.fetch.assert_not_called()
    assert state.requests_attempted == 800
    assert "request_budget" in state.limits_hit
    release.set()
    await task


def test_later_main_navigation_status_replaces_initial_status():
    state = RenderState(main_http_status=200)
    policy = NativeRequestPolicy(URL, state, author_profile=True)
    main_frame = object()
    policy.primary_page = SimpleNamespace(main_frame=main_frame)
    policy.observe_response(SimpleNamespace(status=503, request=SimpleNamespace(
        frame=main_frame, is_navigation_request=lambda: True)))
    assert state.main_http_status == 503
    policy.observe_response(SimpleNamespace(status=200, request=SimpleNamespace(
        frame=main_frame, is_navigation_request=lambda: False)))
    assert state.main_http_status == 503


def author_search_request():
    request = read_request()
    body = json.loads(request.post_data)
    del body["ASINList"]
    search = {"includeOutOfStock": True, "pageSize": 112, "sort": "author-sidecar-rank",
              "page": 2, "keywords": "", "isSpellCorrectionEnabled": True}
    body["authorSearch"] = search
    body["content"] = {"includeOutOfStock": True, "authorSearch": dict(search)}
    request.post_data = json.dumps(body)
    return request


def test_observed_author_search_batch_after_initial_asins_is_allowed():
    assert author_catalogue_post_allowed(author_search_request(), URL)


@pytest.mark.parametrize("change", [
    {"pageSize": 1000}, {"page": -1}, {"page": True}, {"keywords": "other author"},
    {"sort": "mutation"}, {"isSpellCorrectionEnabled": False}, {"action": "purchase"},
])
def test_author_search_request_stays_bounded_and_read_specific(change):
    request = author_search_request()
    body = json.loads(request.post_data)
    body["authorSearch"].update(change)
    request.post_data = json.dumps(body)
    assert not author_catalogue_post_allowed(request, URL)


def test_author_search_cannot_mix_asin_batch_or_hide_content_options():
    request = author_search_request()
    body = json.loads(request.post_data)
    body["ASINList"] = ["B0BOOK0001"]
    request.post_data = json.dumps(body)
    assert not author_catalogue_post_allowed(request, URL)
    del body["ASINList"]
    body["content"]["authorSearch"]["action"] = "purchase"
    request.post_data = json.dumps(body)
    assert not author_catalogue_post_allowed(request, URL)


def test_catalogue_request_rejects_duplicate_keys_and_nonfinite_json():
    request = read_request()
    request.post_data = request.post_data.replace('"endpoint": "ajax-data"', '"endpoint": "purchase", "endpoint": "ajax-data"')
    assert not author_catalogue_post_allowed(request, URL)
    request = read_request()
    request.post_data = request.post_data.replace('"pageSubType": "Author"', '"pageSubType": "Author", "number": NaN')
    assert not author_catalogue_post_allowed(request, URL)


@pytest.mark.parametrize("section,key,value", [
    ("pageContext", "afid", "B0OTHER001"),
    ("authorFilters", "authorId", "B0OTHER001"),
    ("requestContext", "obfuscatedMarketplaceId", "A33AVAJ2PDY3EV"),
])
def test_catalogue_request_rejects_conflicting_context_identity(section, key, value):
    request = read_request()
    body = json.loads(request.post_data)
    body.setdefault(section, {})[key] = value
    request.post_data = json.dumps(body)
    assert not author_catalogue_post_allowed(request, URL)


def test_native_author_identity_requires_storefront_path():
    from aster_search.browser_native import _same_author_page
    assert not _same_author_page(URL, f"https://www.amazon.com/unrelated/author/{AUTHOR}/cart")
    assert not author_catalogue_post_allowed(read_request(), f"https://www.amazon.com/unrelated/author/{AUTHOR}/cart")


async def test_catalogue_read_uses_validated_current_canonical_host():
    policy = NativeRequestPolicy(URL.replace('www.amazon.com', 'amazon.com'), RenderState(), author_profile=True)
    policy.primary_page = SimpleNamespace(url=URL, main_frame=object())
    response = SimpleNamespace(status=200, body=AsyncMock(return_value=b'{}'), dispose=AsyncMock())
    route = SimpleNamespace(request=read_request(), fetch=AsyncMock(return_value=response),
                            abort=AsyncMock(), fulfill=AsyncMock())
    await policy.route(route)
    route.fetch.assert_awaited_once()
    route.fulfill.assert_awaited_once()


async def test_catalogue_http_failure_is_reported_and_stops_further_reads():
    state = RenderState(requests_attempted=0)
    policy = NativeRequestPolicy(URL, state, author_profile=True)
    response = SimpleNamespace(status=503, body=AsyncMock(), dispose=AsyncMock())
    route = SimpleNamespace(request=read_request(), fetch=AsyncMock(return_value=response),
                            abort=AsyncMock(), fulfill=AsyncMock())
    await policy.route(route)
    assert policy.catalogue_error == 'catalogue_read_http_error'
    assert state.requests_attempted == 1
    assert policy.catalogue_posts == 0
    route.fulfill.assert_not_called()
    route.fetch.reset_mock()
    await policy.route(route)
    route.fetch.assert_not_called()


def test_live_author_search_omits_default_sort_and_requires_matching_copies():
    request = author_search_request()
    body = json.loads(request.post_data)
    del body["authorSearch"]["sort"]
    del body["content"]["authorSearch"]["sort"]
    request.post_data = json.dumps(body)
    assert author_catalogue_post_allowed(request, URL)
    body["content"]["authorSearch"]["page"] = 3
    request.post_data = json.dumps(body)
    assert not author_catalogue_post_allowed(request, URL)


def test_live_author_filter_arrays_are_allowed_without_nested_payloads():
    request = read_request(authorFilters={"format": ["allFormats"], "language": ["All Languages"]})
    assert author_catalogue_post_allowed(request, URL)
    for filters in [
        {"format": [{"action": "purchase"}]}, {"language": ["English"] * 41},
        {"format": "x" * 101}, {"language": True},
    ]:
        assert not author_catalogue_post_allowed(read_request(authorFilters=filters), URL)
