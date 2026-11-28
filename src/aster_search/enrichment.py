"""Resumable metadata refresh for a trusted local inventory checkpoint.

Filesystem paths and the injectable fetcher are CLI/Python interfaces, never MCP
arguments. Every accepted observation is committed atomically. Failed attempts
go to a bounded sibling journal and cannot overwrite existing catalogue data.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import books, catalogue, inventory, retrieval

MAX_ITEMS = 1000
MAX_SECONDS = 3600
MAX_ATTEMPT_BYTES = 16 * 1024 * 1024
MAX_ATTEMPT_LINE = 8192
MAX_ATTEMPTS = 50_000
SOURCE_TYPE = "product_metadata_enrichment"
DENIAL_CODES = frozenset({
    "target_blocked", "target_challenge", "access_challenge", "catalogue_access_denied",
    "authentication_required", "login_required", "rate_limited", "automation_denied",
})
DENIAL_STATUSES = frozenset({401, 403, 407, 429, 451})
Fetcher = Callable[..., Awaitable[dict[str, Any]]]


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _safe_code(value: Any, default: str) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,80}", value) else default


@contextlib.contextmanager
def _run_lock(path: Path):
    lock = path.with_name(path.name + ".enrichment.lock")
    try:
        descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise inventory.CheckpointConflict("Another metadata refresh owns the run lock.") from exc
    try:
        os.close(descriptor)
        yield
    finally:
        lock.unlink()


def _read_attempts(path: Path, created_at: str) -> tuple[set[str], int]:
    if not path.exists():
        return set(), 0
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ATTEMPT_BYTES:
        raise ValueError("The enrichment journal is not a supported bounded regular file.")
    attempted: set[str] = set()
    entries = 0
    with path.open("rb") as handle:
        for index in range(MAX_ATTEMPTS + 1):
            raw = handle.readline(MAX_ATTEMPT_LINE + 1)
            if not raw:
                break
            if index >= MAX_ATTEMPTS or len(raw) > MAX_ATTEMPT_LINE or not raw.endswith(b"\n"):
                raise ValueError("The enrichment journal is oversized or has an incomplete entry.")
            try:
                entry = json.loads(raw)
            except (ValueError, UnicodeDecodeError, RecursionError) as exc:
                raise ValueError("The enrichment journal contains an invalid entry.") from exc
            if not isinstance(entry, dict):
                raise ValueError("The enrichment journal contains a non-object entry.")
            entries += 1
            if entry.get("inventory_created_at") == created_at and isinstance(entry.get("listing_key"), str):
                attempted.add(entry["listing_key"])
    return attempted, entries


def _append_attempt(path: Path, entry: dict) -> None:
    raw = (json.dumps(entry, ensure_ascii=True, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_ATTEMPT_LINE:
        raise ValueError("The enrichment attempt exceeds its journal entry limit.")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("The enrichment journal must be a regular file.")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        if os.fstat(descriptor).st_size + len(raw) > MAX_ATTEMPT_BYTES:
            raise ValueError("The enrichment journal byte budget is exhausted.")
        if os.write(descriptor, raw) != len(raw):
            raise OSError("The enrichment attempt could not be committed completely.")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _listing_url(listing: dict) -> str | None:
    if listing.get("record_kind") != "book_edition":
        return None
    raw = listing.get("snapshot", {}).get("listing", {}).get("canonical_url")
    product = books._product_url(raw)
    if not product or (product["asin"], product["marketplace"]) != (
        listing.get("asin"), listing.get("marketplace"),
    ):
        return None
    return product["canonical_url"]


def _enriched_keys(checkpoint: dict) -> set[str]:
    return {
        row["identity"]["listing_key"] for row in checkpoint["observations"]
        if row["accepted"] and inventory._dict(row["record"].get("provenance")).get("source_type") == SOURCE_TYPE
    }


def _known_fields(section: Any) -> dict:
    if not isinstance(section, dict):
        return {}
    return {
        key: value for key, value in section.items()
        if value not in (None, "", [], {})
        and not (key in {"availability", "purchase_eligibility"} and value == "unknown")
    }


def _observation(document: Any, listing: dict, expected_author: str | None) -> tuple[dict | None, str, str]:
    """Return (accepted metadata record, attempt status, fixed diagnostic)."""
    if not isinstance(document, dict):
        return None, "failed", "invalid_fetch_result"
    http_status = document.get("http_status")
    if document.get("status") == "blocked" or http_status in DENIAL_STATUSES or document.get("error_code") in DENIAL_CODES:
        return None, "blocked", "target_denied"
    if document.get("status") not in {"ok", "partial"}:
        return None, "failed", _safe_code(document.get("error_code"), "fetch_failed")
    html = document.get("html")
    if not isinstance(html, str) or not html.strip() or len(html) > books.MAX_HTML_CHARS:
        return None, "failed", "missing_or_oversized_html"
    if retrieval._blocked_html(html):
        return None, "blocked", "target_challenge"
    final = books._product_url(document.get("final_url"))
    if not final or (final["asin"], final["marketplace"]) != (listing["asin"], listing["marketplace"]):
        return None, "failed", "redirect_identity_mismatch"
    parsed = books.extract_book_metadata(html, final["canonical_url"])
    if parsed.get("status") == "blocked":
        return None, "blocked", "target_challenge"
    if parsed.get("identity_conflict"):
        return None, "failed", "metadata_identity_conflict"
    if parsed.get("status") not in {"ok", "partial"}:
        return None, "failed", "metadata_parse_failed"
    if not parsed.get("work", {}).get("title"):
        return None, "failed", "metadata_title_missing"
    if (parsed.get("edition", {}).get("asin"), parsed.get("marketplace")) != (
        listing["asin"], listing["marketplace"],
    ):
        return None, "failed", "metadata_identity_mismatch"
    match = catalogue._public_author_match(html, final["canonical_url"], listing["marketplace"], expected_author) if expected_author else None
    if match and match["status"] == "different_public_author_id":
        return None, "failed", "author_byline_mismatch"
    observed_at = document.get("retrieved_at")
    if inventory._stamp(observed_at) is None:
        observed_at = _now()
    record = {
        "record_kind": "book_edition", "source_url": final["canonical_url"],
        "observed_at": observed_at,
        "work": _known_fields(parsed.get("work")),
        "edition": _known_fields(parsed.get("edition")),
        "listing": _known_fields(parsed.get("listing")),
        "provenance": {
            "source_type": SOURCE_TYPE, "source_url": final["canonical_url"],
            "observed_at": observed_at, "live_fetch_verified": document.get("live") is True,
            "provider": _safe_code(document.get("provider"), "unknown"),
            "raw_content_hash": document.get("raw_content_hash")
            if isinstance(document.get("raw_content_hash"), str)
            and re.fullmatch(r"[a-f0-9]{64}", document["raw_content_hash"]) else None,
            "parsed_field_evidence": parsed.get("provenance", {}).get("fields", {}),
            "author_byline_check": match["status"] if match else "not_requested",
            "reviews_complete": False,
        },
    }
    # Keep each rating/review observation intact: never splice in older totals.
    ratings = parsed.get("ratings", {})
    if any(ratings.get(field) is not None for field in (
        "average", "rating_count", "review_count", "star_distribution",
    )):
        record["ratings"] = ratings
    if parsed.get("reviews"):
        record["reviews"] = parsed["reviews"]
    if match and match["confirmed"]:
        record["author_identity"] = {
            "status": "confirmed_byline", "author_id": expected_author,
            "basis": "observed_product_byline", "evidence": match["evidence"],
        }
    if len(listing.get("work_keys", [])) == 1 and not listing.get("work_relation_conflict"):
        relations = listing.get("work_relations", [])
        if relations:
            record["work_relation"] = {
                key: value for key, value in relations[-1].items()
                if key not in {"observation_id", "work_key"}
            }
            record["provenance"]["work_relation_inherited"] = True
    essential = (record["work"].get("authors"), record["work"].get("description"), record["edition"].get("format"))
    partial = (parsed["status"] != "ok" or document.get("completeness") == "partial"
               or document.get("truncated") is True or not all(essential))
    record["provenance"]["metadata_status"] = "partial" if partial else "success"
    return record, "partial" if partial else "success", "metadata_saved"


async def enrich_inventory(
    checkpoint_path: str | os.PathLike[str], *, expected_author_id: str | None = None,
    mode: str = "http", max_items: int = 50, max_seconds: int = 600,
    refresh: bool = False, delay_seconds: float = 0.5, fetcher: Fetcher | None = None,
    listing_keys: list[str] | None = None,
) -> dict:
    """Refresh a bounded batch, optionally restricted to exact checkpoint listing keys.

    Selected listings are considered in the supplied order. Previous attempts
    still require an explicit refresh, including for a targeted run.

    Successful/partial observations also mark their own checkpoint, so a crash
    between checkpoint replacement and journal append cannot repeat a completed
    fetch. Cancellation is journaled and propagated. No failed fetch is retried
    within a run; a later explicit ``refresh=True`` makes prior attempts eligible.
    """
    if mode not in {"http", "browser"} or not isinstance(refresh, bool):
        raise ValueError("mode must be http or browser and refresh must be boolean.")
    for value, ceiling in ((max_items, MAX_ITEMS), (max_seconds, MAX_SECONDS)):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= ceiling:
            raise ValueError("Metadata refresh limits are outside supported bounds.")
    if (isinstance(delay_seconds, bool) or not isinstance(delay_seconds, (int, float))
            or not math.isfinite(delay_seconds) or not 0 <= delay_seconds <= 30):
        raise ValueError("delay_seconds must be between zero and thirty seconds.")
    author = books._asin(expected_author_id) if expected_author_id is not None else None
    if expected_author_id is not None and author is None:
        raise ValueError("expected_author_id must be a valid author identifier.")
    if fetcher is not None and not callable(fetcher):
        raise ValueError("fetcher must be an internal asynchronous callable.")
    if listing_keys is not None:
        if (not isinstance(listing_keys, list) or not 1 <= len(listing_keys) <= MAX_ITEMS
                or any(not isinstance(key, str) or not 1 <= len(key) <= 80 for key in listing_keys)):
            raise ValueError("Supply a bounded, nonempty list of exact marketplace:ASIN keys.")
        listing_keys = list(dict.fromkeys(listing_keys))
    path = Path(checkpoint_path).expanduser().absolute()
    if path.is_symlink() or not path.is_file():
        raise ValueError("Use an existing regular inventory checkpoint file.")
    journal = path.with_name(path.name + ".enrichment-attempts.jsonl")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_seconds
    with _run_lock(path):
        current = inventory.load_checkpoint(path)
        attempts, journal_entries = _read_attempts(journal, current["created_at"])
        enriched = _enriched_keys(current)
        eligible = {
            row["listing_key"]: (row, url)
            for row in current["listings"] if (url := _listing_url(row))
        }
        if listing_keys is not None and any(key not in eligible for key in listing_keys):
            raise ValueError("Each selected key must identify an eligible book listing in the checkpoint.")
        candidates = eligible.values() if listing_keys is None else [eligible[key] for key in listing_keys]
        pending = [(row, url) for row, url in candidates
                   if refresh or row["listing_key"] not in attempts | enriched]
        summary = {
            "status": "ok", "checkpoint_path": str(path), "attempts_path": str(journal),
            "mode": mode, "refresh": refresh, "processed": 0, "success": 0, "partial": 0,
            "blocked": 0, "failed": 0, "saved": 0, "remaining": len(pending),
            "already_enriched": len({row["listing_key"] for row, _ in candidates} & enriched),
            "skipped_previous_attempts": 0 if refresh else sum(
                row["listing_key"] in attempts - enriched for row, _ in candidates
            ),
            "ineligible_listings": len(current["listings"]) - len(eligible),
            "selected_listings": len(candidates),
            "stop_reason": "completed", "started_at": _now(),
            "starting_revision": current["revision"],
            "catalogue_complete_verified": False,
        }
        if fetcher is None:
            if mode == "browser":
                from .browser import render_document
                fetcher = render_document
            else:
                fetcher = retrieval.fetch_document
        for listing, url in pending[:max_items]:
            remaining = deadline - loop.time()
            if remaining <= (5 if mode == "browser" else 0):
                summary["stop_reason"] = "time_budget"
                break
            if len(current["observations"]) >= inventory.MAX_OBSERVATIONS:
                summary["stop_reason"] = "observation_budget"
                break
            if journal_entries >= MAX_ATTEMPTS or (
                journal.exists() and journal.stat().st_size + MAX_ATTEMPT_LINE > MAX_ATTEMPT_BYTES
            ):
                summary["stop_reason"] = "attempt_journal_budget"
                break
            market = listing["marketplace"]
            options = {"allowed_hosts": frozenset({market, "www." + market, "m." + market, "smile." + market})}
            if mode == "browser":
                options.update(max_scrolls=0, wait_ms=1000, timeout_seconds=min(35, int(remaining)),
                               content_profile="amazon_product")
            attempt = {
                "inventory_created_at": current["created_at"], "listing_key": listing["listing_key"],
                "canonical_url": url, "attempted_at": _now(), "mode": mode,
            }
            summary["processed"] += 1
            stop = False
            try:
                async with asyncio.timeout(remaining):
                    document = await fetcher(url, **options)
            except asyncio.CancelledError:
                attempt.update(status="cancelled", error_code="caller_cancelled")
                with contextlib.suppress(OSError, ValueError):
                    _append_attempt(journal, attempt)
                raise
            except TimeoutError:
                document = {"status": "error", "error_code": "time_budget"}
                summary["stop_reason"] = "time_budget"
                stop = True
            except Exception:
                document = {"status": "error", "error_code": "fetch_failed"}
            try:
                record, outcome, code = _observation(document, listing, author)
            except Exception:
                record, outcome, code = None, "failed", "metadata_parse_failed"
            if record is not None:
                try:
                    updated = inventory.reconcile_inventory([record], previous=current)
                    inventory.save_checkpoint(updated, path, expected_revision=current["revision"])
                    current = updated
                    summary["saved"] += 1
                    attempt["saved_revision"] = current["revision"]
                except inventory.CheckpointConflict:
                    outcome, code = "failed", "checkpoint_conflict"
                    summary["stop_reason"], stop = code, True
                except (OSError, ValueError):
                    outcome, code = "failed", "checkpoint_write_failed"
                    summary["stop_reason"], stop = code, True
            summary[outcome] += 1
            attempt.update(status=outcome, error_code=code, finished_at=_now())
            if (isinstance(document, dict) and isinstance(document.get("http_status"), int)
                    and not isinstance(document["http_status"], bool)
                    and 100 <= document["http_status"] <= 599):
                attempt["http_status"] = document["http_status"]
            try:
                _append_attempt(journal, attempt)
                journal_entries += 1
            except (OSError, ValueError):
                summary["stop_reason"], stop = "attempt_journal_write_failed", True
            if outcome == "blocked":
                summary["stop_reason"], stop = "provider_blocked", True
            summary["remaining"] = len(pending) - summary["processed"]
            if stop:
                break
            if summary["processed"] < min(len(pending), max_items) and delay_seconds:
                delay = min(delay_seconds, max(0, deadline - loop.time()))
                if delay:
                    await asyncio.sleep(delay)
        summary["remaining"] = len(pending) - summary["processed"]
        if summary["stop_reason"] == "completed" and summary["remaining"]:
            summary["stop_reason"] = "item_budget"
        summary["status"] = "blocked" if summary["blocked"] else (
            "partial" if summary["failed"] or summary["partial"] or summary["remaining"]
            or summary["stop_reason"] != "completed" else "ok"
        )
        # An unrelated inventory writer may have won the revision guard. Report
        # a fresh validated checkpoint snapshot rather than stale local counts.
        try:
            durable = inventory.load_checkpoint(path)
            summary["ending_revision"] = durable["revision"]
            summary["counts"] = durable["counts"]
            summary["checkpoint_readback_verified"] = True
        except (OSError, ValueError):
            summary["ending_revision"] = None
            summary["counts"] = None
            summary["checkpoint_readback_verified"] = False
            summary["status"] = "partial"
        summary["finished_at"] = _now()
        summary["limitations"] = [
            "A saved observation is not a claim that every metadata field or review was available.",
            "Unknown scalar fields preserve prior evidence; ratings and reviews remain unmixed source snapshots.",
            "Previously attempted listings require an explicit refresh, including interrupted or denied attempts.",
        ]
        return summary
