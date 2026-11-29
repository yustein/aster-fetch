"""Opt-in, process-bounded Chromium rendering for trusted single-user use.

HTTP routing is a controlled retrieval mechanism, not an OS network sandbox.
Deployers must provide OS egress/resource isolation for hostile or multi-tenant
workloads. Chromium's own sandbox is always required and never disabled.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import signal
import sys
from pathlib import Path

from .browser_limits import (
    AUTHOR_BROWSER_DEFAULT_TIMEOUT_SECONDS,
    AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS,
)
from .extraction import MAX_OUTPUT_CHARS, extract_html
from .retrieval import _envelope
from .security import URLRejected, parse_http_url

MAX_WORKER_OUTPUT = 8_000_000
MAX_WORKER_STDERR = 64_000
BROWSER_LIMITS = {
    "max_scrolls": 10,
    "max_wait_ms": 2000,
    "max_timeout_seconds": 60,
    "max_author_timeout_seconds": AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS,
    "default_author_timeout_seconds": AUTHOR_BROWSER_DEFAULT_TIMEOUT_SECONDS,
    "max_requests": 80,
    "max_parallel_requests": 4,
    "max_total_download_bytes": 12_000_000,
    "max_resource_bytes": 2_000_000,
    "max_dom_chars": 1_000_000,
    "max_dom_nodes": 20_000,
    "max_observed_links": 500,
}
ISOLATION_WARNING = (
    "Experimental trusted single-user renderer. Request routing and Chromium's sandbox "
    "do not provide OS-level network, memory or process isolation; use externally enforced "
    "egress and resource controls for hostile or multi-tenant workloads."
)


def browser_capabilities() -> dict:
    """Report configuration/package checks without pretending a browser was launched."""
    try:
        package_available = importlib.util.find_spec("playwright") is not None
        process_monitor_available = importlib.util.find_spec("psutil") is not None
    except (ImportError, ValueError):
        package_available = False
        process_monitor_available = False
    enabled = os.environ.get("ASTER_SEARCH_BROWSER_ENABLED", "").lower() in {"1", "true", "yes"}
    supported_platform = sys.platform.startswith("linux")
    transport = os.environ.get("ASTER_SEARCH_BROWSER_TRANSPORT", "bridge").lower()
    return {
        "enabled": enabled,
        "available": package_available and process_monitor_available and supported_platform,
        "package_available": package_available,
        "process_monitor_available": process_monitor_available,
        "child_subreaper_required": True,
        "supported_platform": supported_platform,
        "executable_configured": bool(os.environ.get("ASTER_SEARCH_BROWSER_EXECUTABLE")),
        "runtime_verified": False,
        "worker_process_isolation": supported_platform,
        "chromium_sandbox_required": True,
        "os_egress_isolation": False,
        "support_level": "experimental_trusted_single_user",
        "transport": transport,
        "network_policy": (
            "dns_pinned_https_connect_proxy" if transport == "native"
            else "pinned_http_fetch_and_route_fulfill"
        ),
        "interaction_profiles": ["none", "amazon_author"] if transport == "native" else ["none"],
        "limits": dict(BROWSER_LIMITS),
        "limitations": [
            ISOLATION_WARNING,
            "GET/HEAD only by default; native amazon_author also allows the fixed public catalogue read POST. Arbitrary POST, WebSockets, service workers, downloads and popups are blocked.",
            "The default bridge blocks later redirects; native transport pins every HTTPS tunnel and keeps only ephemeral session cookies.",
            "No authentication, caller cookies, automatic challenge bypass or guarantee of catalogue completeness.",
        ],
    }


def _browser_envelope(url: str) -> dict:
    result = _envelope(url)
    result.update(provider="browser_http_bridge", renderer="playwright_chromium")
    result["warnings"] = [ISOLATION_WARNING]
    return result


def _worker_environment() -> dict[str, str]:
    # In particular, no API keys, proxy variables, cloud credentials or inherited
    # PYTHONPATH are sent to the child or browser process.
    allowed = {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TMPDIR",
        "TEMP",
        "TMP",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
        "PLAYWRIGHT_BROWSERS_PATH",
        "ASTER_SEARCH_BROWSER_EXECUTABLE",
        "ASTER_SEARCH_PROXY_LOOPBACK",
    }
    environment = {name: value for name, value in os.environ.items() if name in allowed}
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    environment["PYTHONUTF8"] = "1"
    environment["ASTER_SEARCH_BROWSER_ENABLED"] = "1"
    return environment


class WorkerOutputExceeded(Exception):
    pass


async def _bounded_read(stream: asyncio.StreamReader, limit: int) -> bytes:
    chunks = bytearray()
    while True:
        chunk = await stream.read(min(65536, limit - len(chunks) + 1))
        if not chunk:
            return bytes(chunks)
        chunks.extend(chunk)
        if len(chunks) > limit:
            raise WorkerOutputExceeded


async def _bounded_line(stream: asyncio.StreamReader, limit: int) -> bytes:
    output = bytearray()
    while True:
        chunk = await stream.read(min(65536, limit - len(output) + 1))
        if not chunk:
            return bytes(output)
        newline = chunk.find(b"\n")
        output.extend(chunk if newline < 0 else chunk[:newline])
        if len(output) > limit:
            raise WorkerOutputExceeded
        if newline >= 0:
            return bytes(output)


class _ProcessTracker:
    """Track verified descendant identities, including Playwright's detached groups."""

    def __init__(self, root_pid: int):
        import psutil

        self.psutil = psutil
        self.root_pid = root_pid
        self.identities: dict[int, tuple[float, int]] = {}

    def snapshot(self) -> None:
        try:
            root = self.psutil.Process(self.root_pid)
            processes = [root]
            try:
                processes.extend(root.children(recursive=True))
            except self.psutil.Error:
                pass
        except self.psutil.Error:
            processes = []
        for process in processes:
            try:
                self.identities[process.pid] = (process.create_time(), os.getpgid(process.pid))
            except (self.psutil.Error, ProcessLookupError):
                pass

    def live(self) -> list:
        found = []
        for pid, (created, _group) in self.identities.items():
            try:
                process = self.psutil.Process(pid)
                if (
                    process.create_time() == created
                    and process.status() != self.psutil.STATUS_ZOMBIE
                ):
                    found.append(process)
            except self.psutil.Error:
                pass
        return found

    async def monitor(self) -> None:
        while True:
            self.snapshot()
            await asyncio.sleep(0.05)

    def kill_verified_groups(self) -> None:
        groups = set()
        for process in self.live():
            try:
                group = os.getpgid(process.pid)
                if group != os.getpgrp():
                    groups.add(group)
            except ProcessLookupError:
                pass
        for group in groups:
            try:
                os.killpg(group, signal.SIGKILL)
            except ProcessLookupError:
                pass


async def _finish_worker(process, tracker: _ProcessTracker, *, acknowledge: bool) -> dict:
    # The worker becomes a Linux child subreaper and waits for ACK after its
    # terminal result. Thus detached/orphaned Chromium descendants are still
    # discoverable here, even if Playwright's Node driver exited quickly.
    tracker.snapshot()
    if acknowledge and process.stdin is not None:
        try:
            process.stdin.write(b"ACK\n")
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
    elif process.returncode is None:
        try:
            os.kill(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    # SIGTERM targets Python only: its handler cancels rendering and allows
    # Playwright's own graceful browser shutdown before forceful group cleanup.
    for _ in range(20):
        tracker.snapshot()
        if not tracker.live():
            break
        await asyncio.sleep(0.05)
    tracker.snapshot()
    tracker.kill_verified_groups()
    if process.stdin is not None:
        process.stdin.close()
    try:
        async with asyncio.timeout(2):
            await process.wait()
    except TimeoutError:
        tracker.kill_verified_groups()
    for _ in range(20):
        if not tracker.live():
            break
        await asyncio.sleep(0.05)
    return {
        "verified": not tracker.live() and process.returncode is not None,
        "tracked_process_count": len(tracker.identities),
        "detached_group_tracking": True,
    }


async def _run_worker(payload: dict) -> dict:
    """Private injectable process seam; no arbitrary program/script tool exists."""
    # Resolve the optional monitor before spawning anything; a missing extra
    # must not leave an untracked child behind.
    tracker = _ProcessTracker(0)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "aster_search.browser_worker",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_worker_environment(),
        start_new_session=True,
        limit=65536,
    )
    tracker.root_pid = process.pid
    tracker.snapshot()
    monitor = asyncio.create_task(tracker.monitor())
    readers: list[asyncio.Task] = []
    acknowledge = False
    data = None
    failure: BaseException | None = None
    try:
        assert (
            process.stdin is not None and process.stdout is not None and process.stderr is not None
        )
        async with asyncio.timeout(payload["timeout_seconds"]):
            process.stdin.write(json.dumps(payload).encode("utf-8") + b"\n")
            await process.stdin.drain()
            readers = [
                asyncio.create_task(_bounded_line(process.stdout, MAX_WORKER_OUTPUT)),
                asyncio.create_task(_bounded_read(process.stderr, MAX_WORKER_STDERR)),
            ]
            done, _ = await asyncio.wait(readers, return_when=asyncio.FIRST_COMPLETED)
            if readers[1] in done:
                readers[1].result()  # Detect oversized stderr before waiting on stdout.
            stdout = await readers[0]
            if readers[1].done():
                readers[1].result()
            data = json.loads(stdout)
            if not isinstance(data, dict) or data.get("status") not in {"ok", "blocked", "error"}:
                raise ValueError("Invalid browser worker output.")
            acknowledge = True
            return data
    except BaseException as exc:
        failure = exc
        raise
    finally:
        cleanup_task = asyncio.create_task(
            _finish_worker(process, tracker, acknowledge=acknowledge)
        )
        cleanup = {"verified": False, "state": "unknown"}
        try:
            cleanup = await asyncio.shield(cleanup_task)
        except asyncio.CancelledError as exc:
            # A second cancellation must not abandon process cleanup.
            cleanup = await cleanup_task
            exc.worker_cleanup = cleanup
            raise
        except Exception:
            cleanup = {"verified": False, "state": "failed", "error_code": "cleanup_error"}
        finally:
            if failure is not None:
                failure.worker_cleanup = cleanup
            monitor.cancel()
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(monitor, *readers, return_exceptions=True)
        if isinstance(data, dict):
            data["worker_cleanup"] = cleanup
            if not cleanup["verified"]:
                data.clear()
                data.update(
                    status="error",
                    error_code="browser_cleanup_failed",
                    error="Browser descendant termination could not be verified.",
                    worker_cleanup=cleanup,
                )


def _error_cleanup(result: dict, error: BaseException) -> str:
    """Keep failure-path cleanup evidence without asserting unobserved success."""
    cleanup = getattr(error, "worker_cleanup", None)
    if not isinstance(cleanup, dict):
        cleanup = {"verified": False, "state": "unknown"}
    result["worker_cleanup"] = cleanup
    if cleanup.get("verified") is True:
        return "Tracked live worker and browser descendants were verified terminated."
    if cleanup.get("state") == "unknown":
        return "Cleanup verification is unavailable; termination must not be assumed."
    return "Termination of tracked live worker and browser descendants could not be verified."


async def render_document(
    url: str,
    *,
    max_scrolls: int = 4,
    wait_ms: int = 500,
    timeout_seconds: int | None = None,
    allowed_hosts: frozenset[str] | None = None,
    interaction_profile: str = "none",
    max_actions: int = 40,
    content_profile: str = "document",
) -> dict:
    """Render a bounded public document; opt-in and supported Chromium required."""
    result = _browser_envelope(url)
    try:
        source_url = str(parse_http_url(url))
        if content_profile not in {"document", "amazon_product"}:
            raise ValueError("content_profile must be document or amazon_product")
        if content_profile == "amazon_product":
            from .books import _product_url
            if _product_url(source_url) is None:
                raise ValueError("The product content profile requires an Amazon product URL")
        if interaction_profile not in {"none", "amazon_author"}:
            raise ValueError("interaction_profile must be none or amazon_author")
        author_profile = interaction_profile == "amazon_author"
        if author_profile:
            from .author_profile import _author_identity
            from .author_state import _source_identity
            identity = _source_identity(source_url)
            if identity is None or _author_identity(source_url) is None:
                raise ValueError("The amazon_author profile requires an Amazon author storefront URL")
            if allowed_hosts is None:
                market = identity[1]
                allowed_hosts = frozenset({market, "www." + market, "m." + market, "smile." + market})
        if isinstance(max_actions, bool) or not isinstance(max_actions, int) or not 1 <= max_actions <= 40:
            raise ValueError("max_actions must be an integer between 1 and 40")
        if (
            isinstance(max_scrolls, bool)
            or not isinstance(max_scrolls, int)
            or not 0 <= max_scrolls <= (100 if author_profile else 10)
        ):
            raise ValueError("max_scrolls must be an integer between 0 and 10")
        if isinstance(wait_ms, bool) or not isinstance(wait_ms, int) or not 100 <= wait_ms <= (8000 if author_profile else 2000):
            raise ValueError("wait_ms is outside the selected profile's bounded range")
        if timeout_seconds is None:
            timeout_seconds = AUTHOR_BROWSER_DEFAULT_TIMEOUT_SECONDS if author_profile else 35
        timeout_ceiling = (
            AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS if author_profile else BROWSER_LIMITS["max_timeout_seconds"]
        )
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or not 5 <= timeout_seconds <= timeout_ceiling
        ):
            raise ValueError(f"timeout_seconds must be an integer between 5 and {timeout_ceiling}")
        if allowed_hosts is not None and parse_http_url(url).host not in allowed_hosts:
            raise URLRejected("host_not_allowed", "The destination is outside the permitted hosts.")
    except URLRejected as exc:
        result.update(error_code=exc.code, error=str(exc))
        return result
    except ValueError as exc:
        result.update(error_code="invalid_argument", error=str(exc))
        return result
    capabilities = browser_capabilities()
    if capabilities["transport"] not in {"bridge", "native"}:
        result.update(error_code="invalid_browser_transport", error="Operator transport must be bridge or native.")
        return result
    if capabilities["transport"] == "native" and parse_http_url(source_url).scheme != "https":
        result.update(error_code="https_required", error="The native browser transport supports HTTPS URLs only.")
        return result
    if author_profile and capabilities["transport"] != "native":
        result.update(
            error_code="profile_requires_native_transport",
            error="The Amazon author profile requires operator-selected ASTER_SEARCH_BROWSER_TRANSPORT=native.",
        )
        return result
    if not capabilities["enabled"]:
        result.update(
            error_code="browser_disabled",
            error="Browser rendering is opt-in. Set ASTER_SEARCH_BROWSER_ENABLED=1 for trusted single-user use.",
        )
        return result
    if not capabilities["available"]:
        result.update(
            error_code="browser_unavailable",
            error="Install the browser extra and a sandbox-capable Chromium on a supported Linux host. Browser executable startup has not been verified.",
        )
        return result
    payload = {
        "url": source_url,
        "max_scrolls": max_scrolls,
        "wait_ms": wait_ms,
        "timeout_seconds": timeout_seconds,
        "allowed_hosts": sorted(allowed_hosts) if allowed_hosts is not None else None,
        "transport": capabilities["transport"],
        "interaction_profile": interaction_profile,
        "max_actions": max_actions,
        "content_profile": content_profile,
    }
    try:
        return await _run_worker(payload)
    except TimeoutError as exc:
        result.update(
            error_code="browser_timeout",
            error="Browser rendering exceeded its overall deadline. " + _error_cleanup(result, exc),
        )
    except WorkerOutputExceeded as exc:
        result.update(
            error_code="browser_output_limit",
            error="Browser worker output exceeded its byte limit. " + _error_cleanup(result, exc),
        )
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        result.update(
            error_code="browser_worker_error",
            error="The isolated browser worker failed. " + _error_cleanup(result, exc),
        )
    return result


async def render_page(
    url: str,
    output_format: str = "markdown",
    max_chars: int = 20_000,
    *,
    max_scrolls: int = 4,
    wait_ms: int = 500,
    timeout_seconds: int | None = None,
    interaction_profile: str = "none",
    max_actions: int = 40,
) -> dict:
    """Return rendered text/Markdown while preserving traversal evidence."""
    if output_format not in {"markdown", "text"}:
        return {
            **_browser_envelope(url),
            "error_code": "invalid_argument",
            "error": "output_format must be markdown or text",
        }
    if (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not 1 <= max_chars <= MAX_OUTPUT_CHARS
    ):
        return {
            **_browser_envelope(url),
            "error_code": "invalid_argument",
            "error": "max_chars must be an integer between 1 and 100000",
        }
    result = await render_document(
        url, max_scrolls=max_scrolls, wait_ms=wait_ms, timeout_seconds=timeout_seconds,
        interaction_profile=interaction_profile, max_actions=max_actions,
    )
    if result["status"] != "ok":
        return result
    html = result.pop("html")
    warnings = list(result.get("warnings", []))
    original_completeness = result.get("completeness", "unknown")
    extracted = extract_html(
        html, result["final_url"], output_format, max_chars, requested_url=url
    )
    extracted["warnings"] = [
        warning
        for warning in extracted["warnings"]
        if not warning.startswith("HTTP extraction does not execute JavaScript")
    ]
    result.update(extracted)
    result["warnings"] = list(
        dict.fromkeys(
            warnings
            + extracted["warnings"]
            + [
                "Content was extracted from a bounded rendered DOM. Scroll stabilization does not prove catalogue completeness.",
                "Live indicates current network retrieval, not the date the publisher updated the content.",
            ]
        )
    )
    if original_completeness == "partial":
        result["completeness"] = "partial"
    if not result.get("content", "").strip():
        result.update(
            status="error",
            error_code="empty_content",
            error="The rendered document contained no extractable text.",
        )
    return result
