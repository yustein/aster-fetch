"""Offline renderer policy tests; Chromium is never launched by this suite."""

import asyncio
import os
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aster_search import browser
from aster_search.browser_worker import (
    NetworkBridge,
    RenderState,
    _fulfillment_headers,
    _resource_identity,
)
from aster_search.retrieval import Download, RetrievalError, request_bytes


@pytest.fixture(autouse=True)
def opt_out_by_default(monkeypatch):
    monkeypatch.delenv("ASTER_SEARCH_BROWSER_ENABLED", raising=False)


def enable_browser(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_BROWSER_ENABLED", "1")
    monkeypatch.setattr(browser.importlib.util, "find_spec", lambda name: object())


async def test_disabled_browser_never_starts_worker(monkeypatch):
    worker = AsyncMock(side_effect=AssertionError("must not start"))
    monkeypatch.setattr(browser, "_run_worker", worker)
    result = await browser.render_document("https://example.com")
    assert result["error_code"] == "browser_disabled"
    worker.assert_not_called()


async def test_missing_optional_package_is_explicit(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_BROWSER_ENABLED", "1")
    monkeypatch.setattr(browser.importlib.util, "find_spec", lambda name: None)
    result = await browser.render_document("https://example.com")
    assert result["error_code"] == "browser_unavailable"
    assert browser.browser_capabilities()["runtime_verified"] is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_scrolls": -1},
        {"max_scrolls": 11},
        {"max_scrolls": True},
        {"wait_ms": 0},
        {"wait_ms": 2001},
        {"timeout_seconds": 0},
        {"timeout_seconds": 61},
    ],
)
async def test_bounded_arguments_before_worker(monkeypatch, kwargs):
    enable_browser(monkeypatch)
    worker = AsyncMock()
    monkeypatch.setattr(browser, "_run_worker", worker)
    result = await browser.render_document("https://example.com", **kwargs)
    assert result["error_code"] == "invalid_argument"
    worker.assert_not_called()


def test_child_environment_strips_secrets_and_inherited_pythonpath(monkeypatch):
    monkeypatch.setenv("ASTER_SEARCH_BRAVE_API_KEY", "private-token")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "cloud-token")
    monkeypatch.setenv("HTTPS_PROXY", "https://secret@proxy")
    monkeypatch.setenv("PYTHONPATH", "/untrusted/code")
    monkeypatch.setenv("ASTER_SEARCH_BROWSER_EXECUTABLE", "/usr/bin/chromium")
    environment = browser._worker_environment()
    assert "private-token" not in str(environment)
    assert "cloud-token" not in str(environment)
    assert "HTTPS_PROXY" not in environment
    assert environment["PYTHONPATH"] != "/untrusted/code"
    assert environment["ASTER_SEARCH_BROWSER_EXECUTABLE"] == "/usr/bin/chromium"


async def test_render_page_preserves_traversal_and_partial_state(monkeypatch):
    monkeypatch.setattr(
        browser,
        "render_document",
        AsyncMock(
            return_value={
                "status": "ok",
                "html": "<h1>Dynamic result</h1><p>Loaded by JavaScript.</p>",
                "final_url": "https://example.com/final",
                "completeness": "partial",
                "traversal": {"limits_hit": ["scroll_budget"]},
                "warnings": ["Browser note"],
            }
        ),
    )
    result = await browser.render_page("https://example.com")
    assert "Dynamic result" in result["content"]
    assert "html" not in result
    assert result["completeness"] == "partial"
    assert result["traversal"]["limits_hit"] == ["scroll_budget"]
    assert not any("does not execute JavaScript" in text for text in result["warnings"])


async def test_blank_render_is_not_success(monkeypatch):
    monkeypatch.setattr(
        browser,
        "render_document",
        AsyncMock(
            return_value={
                "status": "ok",
                "html": "<html></html>",
                "final_url": "https://example.com",
            }
        ),
    )
    result = await browser.render_page("https://example.com")
    assert result["status"] == "error"
    assert result["error_code"] == "empty_content"


async def test_worker_output_is_bounded():
    stream = asyncio.StreamReader()
    stream.feed_data(b"A" * 11)
    stream.feed_eof()
    with pytest.raises(browser.WorkerOutputExceeded):
        await browser._bounded_read(stream, 10)


class FakeRoute:
    def __init__(
        self, url="https://example.com/app.js", method="GET", resource_type="script", frame=None
    ):
        self.request = SimpleNamespace(
            url=url,
            method=method,
            resource_type=resource_type,
            frame=frame,
            is_navigation_request=lambda: resource_type == "document",
        )
        self.abort = AsyncMock()
        self.fulfill = AsyncMock()


def make_bridge(fetcher=None, allowed_hosts=None):
    initial = Download("https://example.com/final", 200, b"<p>Initial</p>", "text/html", "utf-8", 1)
    state = RenderState(
        bytes_received=len(initial.content), bytes_budget_charged=len(initial.content)
    )
    bridge = NetworkBridge(
        initial, state, allowed_hosts=allowed_hosts, fetcher=fetcher or AsyncMock()
    )
    frame = object()
    bridge.primary_page = SimpleNamespace(main_frame=frame)
    return bridge, state, frame


async def test_initial_main_document_is_fulfilled_at_resolved_url():
    reader = AsyncMock(side_effect=AssertionError("prefetch should be reused"))
    bridge, state, frame = make_bridge(reader)
    route = FakeRoute("https://example.com/final", resource_type="document", frame=frame)
    await bridge.route(route)
    assert state.initial_served
    assert route.fulfill.call_args.kwargs["body"] == b"<p>Initial</p>"
    reader.assert_not_called()


async def test_bare_origin_prefetch_is_reused_for_chromium_root_slash():
    reader = AsyncMock(side_effect=AssertionError("Root slash must not trigger another fetch"))
    bridge, state, frame = make_bridge(reader)
    bridge.initial = Download(
        "https://example.com", 200, b"<p>Prefetched</p>", "text/html", "utf-8", 0
    )
    route = FakeRoute("https://example.com/", resource_type="document", frame=frame)
    await bridge.route(route)
    assert state.initial_served
    assert route.fulfill.call_args.kwargs["body"] == b"<p>Prefetched</p>"
    reader.assert_not_called()


def test_resource_identity_preserves_query_and_nonroot_path_distinctions():
    assert _resource_identity("https://example.com?x=1") == _resource_identity(
        "https://example.com/?x=1"
    )
    assert _resource_identity("https://example.com/?x=1") != _resource_identity(
        "https://example.com/?x=2"
    )
    assert _resource_identity("https://example.com/book") != _resource_identity(
        "https://example.com/book/"
    )
    assert _resource_identity("https://example.com/a%2Fb") != _resource_identity(
        "https://example.com/a/b"
    )


async def test_post_is_refused_without_fetch():
    reader = AsyncMock()
    bridge, state, _ = make_bridge(reader)
    route = FakeRoute(method="POST", resource_type="fetch")
    await bridge.route(route)
    route.abort.assert_awaited_once()
    reader.assert_not_called()
    assert state.failures[0]["code"] == "method_denied"


@pytest.mark.parametrize("resource_type", ["document", "fetch"])
async def test_private_main_and_subresource_use_same_ssrf_guard(resource_type):
    bridge, state, frame = make_bridge(request_bytes)
    route = FakeRoute("http://127.0.0.1/metadata", resource_type=resource_type, frame=frame)
    await bridge.route(route)
    route.abort.assert_awaited_once()
    route.fulfill.assert_not_called()
    assert state.failures[0]["code"] == "private_address"


async def test_main_navigation_cannot_leave_marketplace_allowlist():
    reader = AsyncMock()
    bridge, state, frame = make_bridge(reader, frozenset({"example.com"}))
    route = FakeRoute("https://other.example/", resource_type="document", frame=frame)
    await bridge.route(route)
    reader.assert_not_called()
    assert state.main_error[0] == "host_not_allowed"


async def test_subframe_or_popup_document_is_denied():
    reader = AsyncMock()
    bridge, state, _ = make_bridge(reader)
    route = FakeRoute("https://example.com/popup", resource_type="document", frame=object())
    await bridge.route(route)
    reader.assert_not_called()
    assert state.failures[0]["code"] == "subframe_or_popup_denied"


async def test_subresource_redirect_is_not_followed():
    reader = AsyncMock(side_effect=RetrievalError("redirect_denied", "Redirect refused"))
    bridge, state, _ = make_bridge(reader)
    route = FakeRoute()
    await bridge.route(route)
    assert reader.call_args.kwargs["allow_redirects"] is False
    route.abort.assert_awaited_once()
    route.fulfill.assert_not_called()
    assert state.failures[0]["code"] == "redirect_denied"


def test_headers_preserve_csp_and_cors_without_transport_or_secrets():
    response = Download(
        "https://example.com",
        200,
        b"abc",
        "text/html",
        "utf-8",
        0,
        {
            "Content-Security-Policy": "default-src 'self'",
            "Access-Control-Allow-Origin": "https://example.com",
            "Set-Cookie": "session=secret",
            "Authorization": "Bearer private",
            "Content-Encoding": "gzip",
            "Location": "http://localhost",
            "Content-Length": "5000",
            "Report-To": "http://localhost",
        },
    )
    headers = _fulfillment_headers(response)
    assert headers["content-security-policy"] == "default-src 'self'"
    assert headers["access-control-allow-origin"] == "https://example.com"
    assert not any(
        word in str(headers) for word in ["secret", "private", "gzip", "localhost", "5000"]
    )


async def test_failed_streams_still_consume_aggregate_download_budget(monkeypatch):
    reader = AsyncMock(side_effect=RetrievalError("response_too_large", "Too large"))
    bridge, state, _ = make_bridge(reader)
    monkeypatch.setitem(
        browser.BROWSER_LIMITS, "max_total_download_bytes", len(bridge.initial.content) + 100
    )
    await bridge.route(FakeRoute())
    assert state.bytes_budget_charged == len(bridge.initial.content) + 100
    await bridge.route(FakeRoute())
    assert reader.await_count == 1
    assert "download_budget" in state.limits_hit


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Worker lifecycle requires Linux")
@pytest.mark.parametrize("mode", ["normal", "timeout", "cancel", "invalid_json", "output_limit"])
async def test_worker_exit_timeout_and_cancellation_reap_child_group(monkeypatch, tmp_path, mode):
    """Real short-lived subprocess test, without starting any browser or network."""
    pytest.importorskip("psutil")
    real_exec = asyncio.create_subprocess_exec
    pid_file = tmp_path / "grandchild.pid"
    program = (
        "import subprocess,sys,time,json,pathlib\n"
        "import ctypes\nassert ctypes.CDLL(None).prctl(36,1,0,0,0)==0\n"
        "sys.stdin.buffer.readline()\n"
        "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        + (
            "print(json.dumps({'status':'ok'}),flush=True)\nsys.stdin.buffer.readline()\n"
            if mode == "normal"
            else "print('invalid json',flush=True)\nsys.stdin.buffer.readline()\n"
            if mode == "invalid_json"
            else "print('A'*1000,flush=True)\nsys.stdin.buffer.readline()\n"
            if mode == "output_limit"
            else "time.sleep(60)\n"
        )
    )
    created = []

    async def launch(*args, **kwargs):
        process = await real_exec(sys.executable, "-c", program, **kwargs)
        created.append(process)
        return process

    monkeypatch.setattr(browser.asyncio, "create_subprocess_exec", launch)
    if mode == "output_limit":
        monkeypatch.setattr(browser, "MAX_WORKER_OUTPUT", 100)
    task = asyncio.create_task(
        browser._run_worker({"timeout_seconds": 0.25 if mode == "timeout" else 5})
    )
    try:
        if mode == "cancel":
            for _ in range(100):
                if pid_file.exists():
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as raised:
                await task
            assert raised.value.worker_cleanup["verified"] is True
        elif mode == "timeout":
            with pytest.raises(TimeoutError) as raised:
                await task
            assert raised.value.worker_cleanup["verified"] is True
        elif mode == "invalid_json":
            with pytest.raises(ValueError) as raised:
                await task
            assert raised.value.worker_cleanup["verified"] is True
        elif mode == "output_limit":
            with pytest.raises(browser.WorkerOutputExceeded) as raised:
                await task
            assert raised.value.worker_cleanup["verified"] is True
        else:
            assert (await task)["status"] == "ok"
        assert created[0].returncode is not None
        grandchild_pid = int(pid_file.read_text())
        stat = Path(f"/proc/{grandchild_pid}/stat")

        def terminated():
            try:
                return stat.read_text().split()[2] == "Z"
            except (FileNotFoundError, ProcessLookupError):
                return True

        for _ in range(100):
            if terminated():
                break
            await asyncio.sleep(0.01)
        assert terminated()
    finally:
        for process in created:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()


@pytest.mark.parametrize(
    "cleanup",
    [
        {"verified": True, "tracked_process_count": 4, "detached_group_tracking": True},
        {"verified": False, "state": "failed"},
        None,
    ],
)
async def test_timeout_envelope_retains_cleanup_evidence(monkeypatch, cleanup):
    enable_browser(monkeypatch)
    error = TimeoutError()
    if cleanup is not None:
        error.worker_cleanup = cleanup
    monkeypatch.setattr(browser, "_run_worker", AsyncMock(side_effect=error))
    result = await browser.render_document("https://example.com")
    assert result["error_code"] == "browser_timeout"
    assert result["worker_cleanup"] == (cleanup or {"verified": False, "state": "unknown"})
    if cleanup and cleanup["verified"]:
        assert "verified terminated" in result["error"]
    else:
        assert "verified terminated" not in result["error"]
        assert (
            "could not be verified" in result["error"] or "must not be assumed" in result["error"]
        )


async def test_render_page_places_the_named_document_section_first(monkeypatch):
    monkeypatch.setattr(
        browser,
        "render_document",
        AsyncMock(
            return_value={
                "status": "ok",
                "html": (
                    '<main><h1>Guide</h1><p>Introduction</p>'
                    '<section id="timeout"><h2>Timeout</h2>'
                    '<p>Set the deadline in seconds.</p></section></main>'
                ),
                "final_url": "https://example.com/guide",
                "warnings": [],
            }
        ),
    )
    result = await browser.render_page("https://example.com/guide#timeout")
    assert result["content_scope"] == "section_first"
    assert result["section_anchor"] == "timeout"
    assert "Set the deadline in seconds." in result["content"][:result["section_chars"]]
    assert "Introduction" in result["content"][result["section_chars"]:]
