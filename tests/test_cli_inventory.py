"""Offline subprocess tests for durable CLI import, export and failure handling."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "src"
AUTHOR = "B012345678"
AUTHOR_URL = f"https://www.amazon.com/stores/-/author/{AUTHOR}"
ASIN_A = "B000000001"
ASIN_B = "B000000002"
AT = "2026-11-28T00:00:00Z"


def observation(asin=ASIN_A):
    return {
        "record_kind": "book_edition",
        "source_url": f"https://www.amazon.com/dp/{asin}",
        "observed_at": AT,
        "work": {"title": "Café — fixture " + asin, "authors": ["Fixture Author"]},
        "edition": {"asin": asin, "format": "Paperback"},
        "listing": {
            "marketplace": "amazon.com",
            "canonical_url": f"https://www.amazon.com/dp/{asin}",
        },
        "author_identity": {"status": "catalogue_attributed", "author_id": AUTHOR},
        "work_relation": {
            "work_id": asin,
            "scope": f"amazon.com:author:{AUTHOR}",
            "basis": "publisher_record",
            "source_url": AUTHOR_URL,
        },
    }


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def run_cli(tmp_path, *args, catalogue=None):
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(SOURCE_ROOT)
    environment["PYTHONUTF8"] = "1"
    environment["ASTER_SEARCH_BROWSER_ENABLED"] = "0"
    for name in (
        "ASTER_SEARCH_SEARXNG_URL",
        "ASTER_SEARCH_BRAVE_API_KEY",
        "ASTER_SEARCH_TRUSTED_SEARCH_ORIGINS",
    ):
        environment.pop(name, None)
    if catalogue is None:
        command = [sys.executable, "-m", "aster_search"]
    else:
        fixture = write_json(tmp_path / "catalogue-response.json", catalogue)
        environment["ASTER_CLI_TEST_RESPONSE"] = str(fixture)
        environment["ASTER_CLI_TEST_CALLED"] = str(tmp_path / "catalogue-called")
        # Only the remote retrieval boundary is synthetic. Actual argument
        # parsing, conversion, reconciliation and filesystem I/O run unchanged.
        bootstrap = """
import json
import os
from pathlib import Path
from aster_search import catalogue
async def fixture_fetch(*args, **kwargs):
    Path(os.environ['ASTER_CLI_TEST_CALLED']).write_text('called')
    return json.loads(Path(os.environ['ASTER_CLI_TEST_RESPONSE']).read_text())
catalogue.crawl_author_catalogue = fixture_fetch
from aster_search.cli import main
main()
"""
        command = [sys.executable, "-c", bootstrap]
    return subprocess.run(
        [*command, *map(str, args)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )


def response(completed, expected=0):
    assert completed.returncode == expected, completed.stdout + completed.stderr
    assert "Traceback" not in completed.stderr
    return json.loads(completed.stdout)


@pytest.fixture
def existing(tmp_path):
    supplied = write_json(tmp_path / "observations.json", [observation()])
    path = tmp_path / "inventory.json"
    response(run_cli(tmp_path, "inventory", "import", path, "--input", supplied))
    return path


def test_import_export_json_round_trip_preserves_original_observations_and_baseline(tmp_path):
    source = write_json(tmp_path / "input.json", [observation(), observation(ASIN_B)])
    baseline = write_json(
        tmp_path / "baseline.json",
        {
            "marketplace": "amazon.com",
            "expected_asins": [ASIN_A, ASIN_B],
            "work_scope": f"amazon.com:author:{AUTHOR}",
            "displayed_title_count": 2,
        },
    )
    first = tmp_path / "first.json"
    exports = tmp_path / "exports"
    imported = response(
        run_cli(
            tmp_path,
            "inventory",
            "import",
            first,
            "--input",
            source,
            "--baseline",
            baseline,
            "--export-directory",
            exports,
        )
    )
    assert imported["counts"]["unique_marketplace_listings"] == 2
    assert imported["checkpoint_saved"] is True
    before = first.read_bytes()
    repeated = response(run_cli(tmp_path, "inventory", "import", first, "--input", source))
    assert repeated["checkpoint_updated"] is False
    assert first.read_bytes() == before
    manifest = json.loads(Path(imported["exports"]["manifest"]).read_text())
    for entry in manifest["files"].values():
        assert hashlib.sha256((exports / entry["name"]).read_bytes()).hexdigest() == entry["sha256"]
    second = tmp_path / "second.json"
    restored = response(
        run_cli(tmp_path, "inventory", "import", second, "--input", imported["exports"]["json"])
    )
    assert restored["counts"] == imported["counts"]
    first_data, second_data = json.loads(before), json.loads(second.read_text())
    assert second_data["observations"] == first_data["observations"]
    assert second_data["listings"] == first_data["listings"]
    assert second_data["coverage"] == first_data["coverage"]
    exported = response(
        run_cli(
            tmp_path,
            "inventory",
            "export",
            second,
            "--export-directory",
            tmp_path / "second-export",
        )
    )
    assert "Café" in Path(exported["exports"]["listings_csv"]).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "contents", [b'{"private":"do-not-print-this",', b'["not an observation"]', b"\xff"]
)
def test_malformed_import_preserves_checkpoint_and_reports_controlled_error(
    tmp_path, existing, contents
):
    supplied = tmp_path / "invalid.json"
    supplied.write_bytes(contents)
    before = existing.read_bytes()
    completed = run_cli(tmp_path, "inventory", "import", existing, "--input", supplied)
    error = response(completed, expected=1)
    assert error["status"] == "error"
    assert error["checkpoint_saved"] is False
    assert "do-not-print-this" not in completed.stdout + completed.stderr
    assert existing.read_bytes() == before
    assert not existing.with_name(existing.name + ".lock").exists()


def test_tampered_export_is_not_imported_over_existing_checkpoint(tmp_path, existing):
    data = json.loads(existing.read_text())
    data["observations"][0]["record"]["work"]["title"] = "Tampered title"
    supplied = write_json(tmp_path / "tampered.json", data)
    before = existing.read_bytes()
    error = response(run_cli(tmp_path, "inventory", "import", existing, "--input", supplied), 1)
    assert "integrity" in error["error"].lower()
    assert existing.read_bytes() == before


def test_malformed_export_coverage_does_not_escape_validation(tmp_path, existing):
    data = json.loads(existing.read_text())
    data["coverage"] = []
    payload = {key: value for key, value in data.items() if key != "revision"}
    data["revision"] = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    supplied = write_json(tmp_path / "invalid-export.json", data)
    before = existing.read_bytes()
    result = response(run_cli(tmp_path, "inventory", "import", existing, "--input", supplied), 1)
    assert result["checkpoint_saved"] is False
    assert existing.read_bytes() == before


def test_existing_writer_lock_is_reported_and_preserved(tmp_path, existing):
    lock = existing.with_name(existing.name + ".lock")
    lock.write_text("another-writer")
    supplied = write_json(tmp_path / "new.json", [observation(ASIN_B)])
    before = existing.read_bytes()
    error = response(run_cli(tmp_path, "inventory", "import", existing, "--input", supplied), 1)
    assert error["error_code"] == "checkpoint_conflict"
    assert existing.read_bytes() == before
    assert lock.read_text() == "another-writer"


def test_export_failure_reports_already_saved_import_without_claiming_rollback(tmp_path, existing):
    supplied = write_json(tmp_path / "new.json", [observation(ASIN_B)])
    export_path = tmp_path / "occupied-export"
    export_path.write_text("keep this file")
    result = response(
        run_cli(
            tmp_path,
            "inventory",
            "import",
            existing,
            "--input",
            supplied,
            "--export-directory",
            export_path,
        ),
        2,
    )
    assert result["status"] == "partial"
    assert result["failed_phase"] == "export"
    assert result["checkpoint_saved"] is True
    assert result["checkpoint_updated"] is True
    assert json.loads(existing.read_text())["counts"]["unique_marketplace_listings"] == 2
    assert export_path.read_text() == "keep this file"


def test_failed_catalogue_refresh_neither_rewrites_nor_reexports_existing_data(tmp_path, existing):
    before = existing.read_bytes()
    export_path = tmp_path / "must-not-export-stale-data"
    failed = {
        "status": "blocked",
        "source_url": AUTHOR_URL,
        "error_code": "target_blocked",
        "error": "The target denied access.",
        "completeness": {"catalogue_complete": False},
    }
    result = response(
        run_cli(
            tmp_path,
            "catalogue",
            AUTHOR_URL,
            "--checkpoint",
            existing,
            "--export-directory",
            export_path,
            catalogue=failed,
        ),
        1,
    )
    assert result["refresh_status"] == "failed"
    assert result["status"] == "blocked"
    assert result["error_code"] == "target_blocked"
    assert result["checkpoint_saved"] is False and result["checkpoint_updated"] is False
    assert result["counts"]["unique_marketplace_listings"] == 1
    assert existing.read_bytes() == before
    assert not export_path.exists()


def test_failed_catalogue_does_not_create_empty_checkpoint(tmp_path):
    path = tmp_path / "not-created" / "catalogue.json"
    result = response(
        run_cli(
            tmp_path, "catalogue", "https://example.invalid/not-an-author", "--checkpoint", path
        ),
        1,
    )
    assert result["refresh_status"] == "failed"
    assert result["checkpoint_saved"] is False
    assert not path.exists()
    assert not path.parent.exists()


def test_corrupt_catalogue_checkpoint_fails_before_retrieval(tmp_path):
    path = tmp_path / "corrupt.json"
    path.write_text("not JSON")
    result = response(
        run_cli(
            tmp_path, "catalogue", AUTHOR_URL, "--checkpoint", path, catalogue={"status": "ok"}
        ),
        1,
    )
    assert result["failed_phase"] == "read_checkpoint"
    assert not (tmp_path / "catalogue-called").exists()
    assert path.read_text() == "not JSON"


def test_catalogue_export_usage_error_precedes_retrieval(tmp_path):
    completed = run_cli(
        tmp_path,
        "catalogue",
        AUTHOR_URL,
        "--export-directory",
        tmp_path / "out",
        catalogue={"status": "ok"},
    )
    assert completed.returncode == 2
    assert "requires --checkpoint" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert not (tmp_path / "catalogue-called").exists()


def test_partial_catalogue_merges_useful_observations_without_deleting_prior_books(
    tmp_path, existing
):
    partial = {
        "status": "partial",
        "source_url": AUTHOR_URL,
        "finished_at": AT,
        "author": {"amazon_author_id": AUTHOR},
        "author_cards": [
            {
                "primary_asin": ASIN_B,
                "title": "Newly observed book",
                "links": [{"url": f"https://www.amazon.com/dp/{ASIN_B}", "text": "Paperback"}],
            }
        ],
        "items": [],
        "completeness": {"catalogue_complete": False, "stop_reasons": ["page_limit"]},
    }
    result = response(
        run_cli(tmp_path, "catalogue", AUTHOR_URL, "--checkpoint", existing, catalogue=partial), 2
    )
    assert result["refresh_status"] == "partial"
    assert result["checkpoint_saved"] is True and result["checkpoint_updated"] is True
    assert result["catalogue_complete_verified"] is False
    assert result["retrieval_completeness"]["stop_reasons"] == ["page_limit"]
    data = json.loads(existing.read_text())
    assert {row["asin"] for row in data["listings"]} == {ASIN_A, ASIN_B}


def test_empty_successful_catalogue_does_not_claim_a_completed_refresh(tmp_path, existing):
    before = existing.read_bytes()
    empty = {"status": "ok", "source_url": AUTHOR_URL, "finished_at": AT, "items": []}
    result = response(
        run_cli(tmp_path, "catalogue", AUTHOR_URL, "--checkpoint", existing, catalogue=empty), 2
    )
    assert result["retrieval_status"] == "ok"
    assert result["refresh_status"] == "no_observations"
    assert result["checkpoint_updated"] is False
    assert existing.read_bytes() == before


def test_enrichment_invalid_limits_are_errors_without_checkpoint_change(tmp_path, existing):
    before = existing.read_bytes()
    result = response(run_cli(tmp_path, "enrich", existing, "--max-items", 0), 1)
    assert result["status"] == "error" and result["refresh_completed"] is False
    assert existing.read_bytes() == before
    assert not existing.with_name(existing.name + ".enrichment.lock").exists()


def test_enrichment_bad_journal_is_controlled_and_releases_run_lock(tmp_path, existing):
    before = existing.read_bytes()
    journal = existing.with_name(existing.name + ".enrichment-attempts.jsonl")
    journal.write_text("invalid journal entry\n")
    result = response(run_cli(tmp_path, "enrich", existing), 1)
    assert "journal" in result["error"].lower()
    assert result["refresh_completed"] is False
    assert existing.read_bytes() == before
    assert not existing.with_name(existing.name + ".enrichment.lock").exists()


def test_missing_inventory_export_and_enrichment_files_have_no_traceback(tmp_path):
    missing = tmp_path / "missing.json"
    exported = response(
        run_cli(tmp_path, "inventory", "export", missing, "--export-directory", tmp_path / "out"), 1
    )
    assert exported["status"] == "error"
    enriched = response(run_cli(tmp_path, "enrich", missing), 1)
    assert enriched["status"] == "error"
    assert not missing.exists()
