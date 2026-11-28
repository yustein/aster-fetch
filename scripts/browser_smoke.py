#!/usr/bin/env python3
"""Manual real-Chromium smoke using synthetic responses; never live web data.

Run as a non-root user with the optional browser extra and sandbox-capable
Chromium. ASTER_SEARCH_BROWSER_EXECUTABLE can name an existing system browser.
No fixture endpoint is exposed by the MCP server and no network reader is used.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os

from aster_search.browser import _ProcessTracker
from aster_search.browser_worker import _enable_child_subreaper, render_in_worker
from aster_search.retrieval import Download, RetrievalError
from aster_search.security import URLRejected, parse_http_url, public_address

INITIAL = "https://start.fixture.example/author"
FINAL = "https://fixture.example/books/"
HTML = b"""<!doctype html><html><head><title>Synthetic dynamic catalogue</title></head>
<body style="min-height:3000px"><h1>Synthetic author catalogue</h1>
<a href="/book-one">First fixture book</a><script src="app.js"></script></body></html>"""
SCRIPT = b"""
const hydration = document.createElement('p');
hydration.id = 'hydration'; hydration.textContent = 'Synthetic JavaScript hydration succeeded';
document.body.appendChild(hydration);
const guards = document.createElement('p'); guards.id='guards';
guards.textContent='Network constructor guards: '+[typeof Worker, typeof SharedWorker, typeof RTCPeerConnection, typeof WebTransport].join(',');
document.body.appendChild(guards);
let expanded=false;
window.addEventListener('scroll', () => {
  if (expanded) return;
  expanded=true;
  const link=document.createElement('a'); link.href='/book-two'; link.textContent='Second fixture book after scroll';
  document.body.appendChild(link);
  document.body.style.minHeight='3500px';
});
fetch('/write', {method:'POST',body:'never sent'}).catch(()=>{});
fetch('http://127.0.0.1/private').catch(()=>{});
fetch('/redirected-resource').catch(()=>{});
try { new WebSocket('wss://socket.fixture.example/events'); } catch (_) {}
"""


async def main() -> None:
    assert _enable_child_subreaper(), "This manual Linux test requires child-subreaper support"
    tracker = _ProcessTracker(os.getpid())
    monitor = asyncio.create_task(tracker.monitor())
    calls = []

    async def fixture_reader(
        url, *, allowed_hosts=None, method="GET", allow_redirects=True, **kwargs
    ):
        parsed = parse_http_url(url)
        if allowed_hosts is not None and parsed.host not in allowed_hosts:
            raise URLRejected("host_not_allowed", "Fixture host is not permitted.")
        try:
            literal = ipaddress.ip_address(parsed.host)
        except ValueError:
            literal = None
        if literal is not None and not public_address(str(literal)):
            raise URLRejected("private_address", "Private fixture request denied.")
        calls.append({"url": str(parsed), "method": method, "allow_redirects": allow_redirects})
        if url == INITIAL:
            assert allow_redirects and method == "GET"
            return Download(
                FINAL,
                200,
                HTML,
                "text/html",
                "utf-8",
                1,
                {"content-type": "text/html; charset=utf-8"},
            )
        if url == "https://fixture.example/books/app.js":
            assert not allow_redirects and method == "GET"
            return Download(
                url,
                200,
                SCRIPT,
                "application/javascript",
                "utf-8",
                0,
                {"content-type": "application/javascript"},
            )
        if url == "https://fixture.example/redirected-resource":
            assert not allow_redirects
            raise RetrievalError("redirect_denied", "Redirected fixture resource denied.")
        raise URLRejected("fixture_request_denied", "Unexpected fixture URL was not fetched.")

    try:
        async with asyncio.timeout(30):
            result = await render_in_worker(
                {
                    "url": INITIAL,
                    "max_scrolls": 4,
                    "wait_ms": 300,
                    "timeout_seconds": 30,
                    "allowed_hosts": ["start.fixture.example", "fixture.example"],
                },
                fetcher=fixture_reader,
            )
        tracker.snapshot()
        survivors = [process for process in tracker.live() if process.pid != os.getpid()]
        assert not survivors, "Verified browser descendants survived normal cleanup"
    finally:
        # Never leave a failing manual check's detached Chrome processes running.
        tracker.snapshot()
        for process in tracker.live():
            if process.pid != os.getpid():
                try:
                    process.kill()
                except tracker.psutil.Error:
                    pass
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
    assert result["status"] == "ok", {
        key: result.get(key) for key in ["status", "error_code", "error"]
    }
    assert result["final_url"] == FINAL
    assert "Synthetic JavaScript hydration succeeded" in result["html"]
    assert "undefined,undefined,undefined,undefined" in result["html"]
    links = {link["url"] for link in result["traversal"]["observed_links"]}
    assert "https://fixture.example/book-one" in links
    assert "https://fixture.example/book-two" in links
    codes = {item["code"] for item in result["traversal"]["network_failures"]}
    assert {"method_denied", "private_address", "redirect_denied", "websocket_denied"} <= codes, (
        codes
    )
    assert all(call["method"] == "GET" for call in calls)
    assert not any(call["url"].endswith("/write") for call in calls)
    print(
        json.dumps(
            {
                "status": "passed",
                "data": "synthetic fixtures, no live catalogue assertions",
                "browser_sandbox_required": True,
                "javascript_hydration": True,
                "scroll_discovery": True,
                "redirect_origin_preserved": True,
                "network_constructor_guards": True,
                "policy_denials": sorted(codes),
                "observed_links": sorted(links),
                "browser_descendant_cleanup": True,
                "tracked_process_count": len(tracker.identities),
                "traversal": result["traversal"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
