"""Local checkpoints and synthetic fetches test resumability without live access."""

import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from aster_search import enrichment, inventory

AUTHOR = "B0AUTH0001"
A, B, C = "B0TEST0001", "B0TEST0002", "B0TEST0003"
AT = "2026-01-02T03:04:05Z"
NEW = "2026-11-28T12:00:00Z"


def product(asin=A, market="amazon.com"):
    return f"https://www.{market}/dp/{asin}"


def initial(asin=A, *, confirmed=False):
    return {
        "record_kind": "book_edition", "source_url": product(asin), "observed_at": AT,
        "work": {"title": "Previous title", "authors": ["Previous author"],
                 "description": "Previous description"},
        "edition": {"asin": asin, "format": "Paperback", "cover_url": "https://example.org/old.jpg"},
        "listing": {"marketplace": "amazon.com", "canonical_url": product(asin)},
        "ratings": {"average": 4.0, "rating_count": 100, "review_count": 50, "scope": "edition"},
        "author_identity": {"status": "confirmed_byline" if confirmed else "catalogue_attributed",
                            "basis": "observed_product_byline" if confirmed else "observed_author_grid",
                            "author_id": AUTHOR},
        "work_relation": {"work_id": "explicit-work", "scope": "synthetic-publisher",
                          "basis": "publisher_record", "source_url": "https://example.org/catalogue"},
    }


def checkpoint(tmp_path, rows=None):
    path = tmp_path / "inventory.json"
    data = inventory.reconcile_inventory(rows or [initial()])
    inventory.save_checkpoint(data, path)
    return path, data


def html(asin=A, *, author=AUTHOR, rating=3.5, rating_count=12, review_count=7):
    data = {
        "@context": "https://schema.org", "@type": "Book", "sku": asin,
        "url": product(asin), "name": "New observed title", "author": {"name": "Observed Author"},
        "description": "New observed description", "bookFormat": "Paperback", "inLanguage": "en",
        "isbn": "9780306406157", "image": "https://m.media-amazon.com/images/I/book.jpg",
        "aggregateRating": {"ratingValue": rating, "ratingCount": rating_count, "reviewCount": review_count},
        "review": {"@type": "Review", "reviewBody": "One observed review",
                   "author": {"name": "Public reader"}, "reviewRating": {"ratingValue": 4}},
    }
    byline = f'<div id="bylineInfo"><a href="/stores/Author/author/{author}">Observed Author</a></div>' if author else ""
    return f'<script type="application/ld+json">{json.dumps(data)}</script>{byline}'


def document(asin=A, **changes):
    result = {"status": "ok", "final_url": product(asin), "html": html(asin),
              "http_status": 200, "retrieved_at": NEW, "live": False,
              "provider": "synthetic", "completeness": "unknown"}
    result.update(changes)
    return result


def listing(data, asin=A):
    return next(row for row in data["listings"] if row["asin"] == asin)


def journal(path):
    file = path.with_name(path.name + ".enrichment-attempts.jsonl")
    return [json.loads(line) for line in file.read_text().splitlines()]


async def test_metadata_commit_confirms_exact_byline_and_preserves_explicit_work_relation(tmp_path):
    path, before = checkpoint(tmp_path)
    fetch = AsyncMock(return_value=document())
    result = await enrichment.enrich_inventory(path, expected_author_id=AUTHOR, fetcher=fetch, delay_seconds=0)
    after = inventory.load_checkpoint(path)
    row = listing(after)
    assert result["success"] == result["processed"] == result["saved"] == 1
    assert row["snapshot"]["work"]["title"] == "New observed title"
    assert row["author_identity"]["status"] == "confirmed_byline"
    assert row["work_keys"] == listing(before)["work_keys"]
    assert after["counts"]["source_observations"] == before["counts"]["source_observations"] + 1
    assert fetch.call_args.kwargs["allowed_hosts"] == frozenset({"amazon.com", "www.amazon.com", "m.amazon.com", "smile.amazon.com"})
    assert journal(path)[0]["status"] == "success"


async def test_ratings_and_reviews_are_replaced_as_one_observation_never_summed(tmp_path):
    path, _ = checkpoint(tmp_path)
    await enrichment.enrich_inventory(path, fetcher=AsyncMock(return_value=document()), delay_seconds=0)
    row = listing(inventory.load_checkpoint(path))
    assert row["snapshot"]["ratings"]["rating_count"] == 12
    assert row["snapshot"]["ratings"]["review_count"] == 7
    assert row["snapshot"]["ratings"]["average"] == 3.5
    assert len(row["snapshot"]["reviews"]) == 1
    assert inventory.load_checkpoint(path)["reconciliation"]["ratings_summed"] is False


@pytest.mark.parametrize("destination", [product(B), product(A, "amazon.co.uk"), "https://evil.example/secret?token=private"])
async def test_redirect_identity_mismatch_cannot_change_prior_metadata(tmp_path, destination):
    path, before = checkpoint(tmp_path, [initial(confirmed=True)])
    result = await enrichment.enrich_inventory(path, fetcher=AsyncMock(return_value=document(final_url=destination)))
    assert result["failed"] == 1 and result["saved"] == 0
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]
    assert journal(path)[0]["error_code"] == "redirect_identity_mismatch"
    assert "private" not in str(journal(path))


async def test_contradictory_html_asin_and_different_byline_are_not_applied(tmp_path):
    path, before = checkpoint(tmp_path)
    for content, expected in [
        (f'<span id="productTitle">Wrong identity</span><input id="ASIN" value="{B}">', "metadata_identity_conflict"),
        (html(author="B0OTHER001"), "author_byline_mismatch"),
    ]:
        result = await enrichment.enrich_inventory(path, expected_author_id=AUTHOR, refresh=True,
                                                   fetcher=AsyncMock(return_value=document(html=content)))
        assert result["failed"] == 1
        assert journal(path)[-1]["error_code"] == expected
        assert inventory.load_checkpoint(path)["revision"] == before["revision"]


async def test_resume_skips_success_and_advances_to_next_listing(tmp_path):
    path, _ = checkpoint(tmp_path, [initial(A), initial(B)])

    async def fetch(url, **kwargs):
        return document(url.rsplit("/", 1)[-1])

    fetcher = AsyncMock(side_effect=fetch)
    first = await enrichment.enrich_inventory(path, max_items=1, fetcher=fetcher, delay_seconds=0)
    second = await enrichment.enrich_inventory(path, max_items=1, fetcher=fetcher, delay_seconds=0)
    assert first["remaining"] == 1 and second["remaining"] == 0
    assert second["already_enriched"] == 1
    assert [call.args[0] for call in fetcher.call_args_list] == [product(A), product(B)]
    third = await enrichment.enrich_inventory(path, fetcher=fetcher)
    assert third["processed"] == 0 and fetcher.await_count == 2


async def test_ordered_listing_selection_preserves_resume_and_limits_refresh(tmp_path):
    uk = initial(B)
    uk["source_url"] = product(B, "amazon.co.uk")
    uk["listing"] = {"marketplace": "amazon.co.uk", "canonical_url": uk["source_url"]}
    path, _ = checkpoint(tmp_path, [initial(A), initial(B), initial(C), uk])

    async def fetch(url, **kwargs):
        return document(url.rsplit("/", 1)[-1])

    fetcher = AsyncMock(side_effect=fetch)
    selected = [f"amazon.com:{B}", f"amazon.com:{A}", f"amazon.com:{B}"]
    first = await enrichment.enrich_inventory(
        path, listing_keys=selected, max_items=1, fetcher=fetcher, delay_seconds=0,
    )
    second = await enrichment.enrich_inventory(
        path, listing_keys=selected, fetcher=fetcher, delay_seconds=0,
    )
    await enrichment.enrich_inventory(
        path, listing_keys=[f"amazon.com:{B}"], refresh=True, fetcher=fetcher, delay_seconds=0,
    )
    assert first["selected_listings"] == 2 and first["remaining"] == 1
    assert second["already_enriched"] == 1 and second["remaining"] == 0
    assert [call.args[0] for call in fetcher.call_args_list] == [product(B), product(A), product(B)]


async def test_invalid_listing_selection_fails_before_fetching(tmp_path):
    path, original = checkpoint(tmp_path, [initial(A)])
    fetch = AsyncMock()
    with pytest.raises(ValueError, match="eligible book listing"):
        await enrichment.enrich_inventory(
            path, listing_keys=[f"amazon.com:{A}", f"amazon.co.uk:{A}"], fetcher=fetch,
        )
    fetch.assert_not_called()
    assert inventory.load_checkpoint(path)["revision"] == original["revision"]


async def test_checkpoint_success_marker_survives_missing_journal(tmp_path):
    path, _ = checkpoint(tmp_path)
    await enrichment.enrich_inventory(path, fetcher=AsyncMock(return_value=document()))
    path.with_name(path.name + ".enrichment-attempts.jsonl").unlink()
    fetch = AsyncMock()
    result = await enrichment.enrich_inventory(path, fetcher=fetch)
    assert result["already_enriched"] == 1 and result["processed"] == 0
    fetch.assert_not_called()


async def test_failed_fetch_retains_metadata_attribution_and_requires_explicit_refresh(tmp_path):
    path, before = checkpoint(tmp_path, [initial(confirmed=True)])
    fetch = AsyncMock(side_effect=RuntimeError("secret-token private user path"))
    first = await enrichment.enrich_inventory(path, fetcher=fetch)
    second = await enrichment.enrich_inventory(path, fetcher=fetch)
    assert first["failed"] == 1 and second["processed"] == 0
    assert second["skipped_previous_attempts"] == 1 and fetch.await_count == 1
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]
    assert "secret-token" not in str(journal(path))
    good = AsyncMock(return_value=document())
    third = await enrichment.enrich_inventory(path, fetcher=good, refresh=True)
    assert third["saved"] == 1 and good.await_count == 1


@pytest.mark.parametrize("http_status", [401, 403, 407, 429, 451])
async def test_explicit_denial_stops_batch_without_retrying_or_downgrading(tmp_path, http_status):
    path, before = checkpoint(tmp_path, [initial(A, confirmed=True), initial(B), initial(C)])
    fetch = AsyncMock(return_value=document(status="error", http_status=http_status))
    result = await enrichment.enrich_inventory(path, fetcher=fetch, delay_seconds=0)
    assert result["blocked"] == 1 and result["remaining"] == 2
    assert result["stop_reason"] == "provider_blocked" and fetch.await_count == 1
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]


async def test_http200_automation_denial_stops_batch(tmp_path):
    path, before = checkpoint(tmp_path, [initial(A), initial(B)])
    denial = "<html><title>Amazon.com</title><h1>Access restricted</h1><p>Continued access by an unauthorized AI agent violates the conditions.</p></html>"
    result = await enrichment.enrich_inventory(path, fetcher=AsyncMock(return_value=document(html=denial)))
    assert result["status"] == "blocked" and result["remaining"] == 1
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]


async def test_partial_observation_does_not_erase_missing_old_fields_or_confirmed_author(tmp_path):
    path, _ = checkpoint(tmp_path, [initial(confirmed=True)])
    result = await enrichment.enrich_inventory(path, expected_author_id=AUTHOR,
                                               fetcher=AsyncMock(return_value=document(html='<span id="productTitle">Updated title only</span>')))
    row = listing(inventory.load_checkpoint(path))
    assert result["partial"] == result["saved"] == 1
    assert row["snapshot"]["work"]["description"] == "Previous description"
    assert row["snapshot"]["work"]["authors"] == ["Previous author"]
    assert row["snapshot"]["ratings"]["rating_count"] == 100
    assert row["author_identity"]["status"] == "confirmed_byline"


async def test_browser_fetch_uses_bounded_product_options_without_author_interaction_profile(tmp_path):
    path, _ = checkpoint(tmp_path)
    fetch = AsyncMock(return_value=document())
    await enrichment.enrich_inventory(path, mode="browser", fetcher=fetch)
    options = fetch.call_args.kwargs
    assert options["max_scrolls"] == 0 and options["wait_ms"] == 1000
    assert options["timeout_seconds"] == 35
    assert options["content_profile"] == "amazon_product"
    assert "interaction_profile" not in options


async def test_nonbook_and_missing_url_records_are_never_fetched(tmp_path):
    rows = [initial(A), initial(B), initial(C)]
    rows[0]["record_kind"] = "series_container"
    rows[1]["record_kind"] = "other_product"
    rows[2]["listing"]["canonical_url"] = None
    rows[2]["source_url"] = f"https://www.amazon.com/stores/Author/author/{AUTHOR}"
    path, _ = checkpoint(tmp_path, rows)
    fetch = AsyncMock()
    result = await enrichment.enrich_inventory(path, fetcher=fetch)
    assert result["ineligible_listings"] == 3 and result["processed"] == 0
    fetch.assert_not_called()


async def test_conflicting_work_relations_are_not_reasserted_by_metadata(tmp_path):
    first, second = initial(), initial()
    second["work_relation"]["work_id"] = "contradictory-work"
    path, _ = checkpoint(tmp_path, [first, second])
    await enrichment.enrich_inventory(path, fetcher=AsyncMock(return_value=document()))
    updated = inventory.load_checkpoint(path)
    enrichment_record = next(row["record"] for row in updated["observations"]
                             if row["record"].get("provenance", {}).get("source_type") == enrichment.SOURCE_TYPE)
    assert "work_relation" not in enrichment_record
    assert listing(updated)["work_relation_conflict"] is True


async def test_cancellation_is_journaled_preserves_checkpoint_and_releases_lock(tmp_path):
    path, before = checkpoint(tmp_path)
    ready = asyncio.Event()

    async def stalled(url, **kwargs):
        ready.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(enrichment.enrich_inventory(path, fetcher=stalled))
    await ready.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert journal(path)[0]["status"] == "cancelled"
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]
    assert not path.with_name(path.name + ".enrichment.lock").exists()


async def test_total_deadline_cancels_fetch_and_preserves_checkpoint(tmp_path):
    path, before = checkpoint(tmp_path)
    cancelled = asyncio.Event()

    async def stalled(url, **kwargs):
        try:
            await asyncio.sleep(5)
        finally:
            cancelled.set()

    result = await enrichment.enrich_inventory(path, max_seconds=1, fetcher=stalled)
    assert result["stop_reason"] == "time_budget" and cancelled.is_set()
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]


async def test_revision_conflict_stops_without_overwriting_external_update(tmp_path):
    path, before = checkpoint(tmp_path)
    external = inventory.reconcile_inventory([initial(B)], previous=before)

    async def changed_during_fetch(url, **kwargs):
        inventory.save_checkpoint(external, path, expected_revision=before["revision"])
        return document()

    result = await enrichment.enrich_inventory(path, fetcher=changed_during_fetch)
    assert result["stop_reason"] == "checkpoint_conflict"
    assert result["ending_revision"] == external["revision"]
    assert result["counts"]["book_edition_listings"] == 2
    assert inventory.load_checkpoint(path)["revision"] == external["revision"]


async def test_attempt_entry_budget_stops_before_an_unjournalable_request(tmp_path, monkeypatch):
    path, before = checkpoint(tmp_path, [initial(A), initial(B)])
    monkeypatch.setattr(enrichment, "MAX_ATTEMPTS", 1)
    fetch = AsyncMock(return_value={"status": "error", "error_code": "network_error"})
    result = await enrichment.enrich_inventory(path, fetcher=fetch, delay_seconds=0)
    assert fetch.await_count == 1
    assert result["remaining"] == 1
    assert result["stop_reason"] == "attempt_journal_budget"
    assert len(journal(path)) == 1
    assert inventory.load_checkpoint(path)["revision"] == before["revision"]


async def test_corrupt_journal_or_existing_run_lock_fails_before_network(tmp_path):
    path, _ = checkpoint(tmp_path)
    attempts = path.with_name(path.name + ".enrichment-attempts.jsonl")
    attempts.write_text('{"incomplete":')
    fetch = AsyncMock()
    with pytest.raises(ValueError):
        await enrichment.enrich_inventory(path, fetcher=fetch)
    attempts.unlink()
    lock = path.with_name(path.name + ".enrichment.lock")
    lock.write_text("")
    with pytest.raises(inventory.CheckpointConflict):
        await enrichment.enrich_inventory(path, fetcher=fetch)
    fetch.assert_not_called()
    assert lock.exists()


@pytest.mark.parametrize("kwargs", [
    {"max_items": 0}, {"max_items": 1001}, {"max_items": True},
    {"max_seconds": 0}, {"max_seconds": 3601}, {"max_seconds": 1.5},
    {"delay_seconds": -1}, {"delay_seconds": float("nan")}, {"delay_seconds": 31},
    {"mode": "automatic"}, {"expected_author_id": "wrong"}, {"refresh": "yes"},
])
async def test_invalid_configuration_fails_before_network(tmp_path, kwargs):
    path, _ = checkpoint(tmp_path)
    fetch = AsyncMock()
    with pytest.raises(ValueError):
        await enrichment.enrich_inventory(path, fetcher=fetch, **deepcopy(kwargs))
    fetch.assert_not_called()
