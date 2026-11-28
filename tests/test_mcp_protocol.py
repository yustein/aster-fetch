"""An actual subprocess handshake catches broken entry points and stdout noise."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_stdio_initialize_list_and_call():
    env = {key: value for key, value in os.environ.items() if not key.startswith("ASTER_SEARCH_")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "aster_search", "serve"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            assert initialized.serverInfo.name == "Aster Search and Retrieve"
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert names == {
                "capabilities", "search_web", "fetch_page", "fetch_batch", "extract_content",
                "get_book_metadata", "discover_author_books", "parse_book_metadata", "verify_isbn",
                "rank_author_books",
                "render_page", "crawl_author_catalogue",
                "reconcile_book_records", "recommend_bookstores",
            }
            assert all(tool.annotations.readOnlyHint for tool in tools.tools)
            for tool in tools.tools:
                if tool.name in {"render_page", "crawl_author_catalogue"}:
                    budget = tool.inputSchema["properties"]["timeout_seconds"]
                    assert any(branch.get("maximum") == 1200 for branch in budget["anyOf"])
                    assert budget["default"] is None
            pure_tools = {tool.name: tool for tool in tools.tools if tool.name in {
                "reconcile_book_records", "recommend_bookstores",
            }}
            assert all(tool.annotations.openWorldHint is False for tool in pure_tools.values())
            result = await session.call_tool("verify_isbn", {"value": "9780306406157"})
            assert not result.isError
            assert result.structuredContent["valid"] is True
            result = await session.call_tool("fetch_page", {"url": "http://127.0.0.1/"})
            assert result.structuredContent["status"] == "error"
            result = await session.call_tool("search_web", {"query": "example"})
            assert result.structuredContent["status"] == "not_configured"
            result = await session.call_tool("fetch_batch", {"urls": ["https://example.com"] * 11})
            assert result.isError
            result = await session.call_tool("render_page", {"url": "https://example.com"})
            assert result.structuredContent["error_code"] == "browser_disabled"
            result = await session.call_tool(
                "crawl_author_catalogue", {"url": "https://amazon.com.evil.example/stores/-/author/B012345678"}
            )
            assert result.structuredContent["status"] == "error"

            # Exercise the new pure-data contract through a real protocol client.
            # These synthetic URLs are identifiers only; neither tool fetches.
            observed_at = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            records = []
            for asin, fmt in (("B0TEST0001", "Kindle"), ("B0TEST0002", "Paperback")):
                url = f"https://www.amazon.com/dp/{asin}"
                records.append({
                    "record_kind": "book_edition", "observed_at": observed_at,
                    "source_url": url, "work": {"title": "Synthetic protocol fixture"},
                    "edition": {"asin": asin, "format": fmt},
                    "listing": {"marketplace": "amazon.com", "canonical_url": url},
                    "work_relation": {
                        "work_id": "fixture-work", "scope": "fixture-publisher",
                        "basis": "publisher_record", "source_url": "https://example.com/catalogue",
                    },
                })
            result = await session.call_tool("reconcile_book_records", {
                "records": [*records, records[0]],
                "baseline": {"marketplace": "amazon.com", "expected_asins": ["B0TEST0001", "B0TEST0002"]},
            })
            assert not result.isError
            inventory = result.structuredContent
            assert inventory["counts"]["source_observations"] == 2
            assert inventory["counts"]["book_edition_listings"] == 2
            assert inventory["counts"]["observed_asserted_work_groups"] == 1
            assert inventory["reconciliation"]["ratings_summed"] is False
            assert inventory["coverage"]["catalogue_complete_verified"] is False
            assert inventory["coverage"]["provided_baseline"]["missing_expected_book_asins"] == []
            assert "observations" not in inventory  # The MCP surface returns projections, not a disk checkpoint.

            result = await session.call_tool("reconcile_book_records", {"records": []})
            assert result.isError
            result = await session.call_tool("reconcile_book_records", {
                "records": records,
                "baseline": {"expected_asins": ["invalid"], "marketplace": "amazon.com"},
            })
            assert result.structuredContent["error_code"] == "invalid_inventory_records"
            contradictory = {**records[0], "asin": "B0TEST0099"}
            result = await session.call_tool("reconcile_book_records", {"records": [contradictory]})
            assert not result.isError
            assert result.structuredContent["counts"]["rejected_observations"] == 1
            assert result.structuredContent["listings"] == []

            listings = []
            for market, asin, fmt in (
                ("amazon.com", "B0TEST0001", "Kindle"),
                ("amazon.com.tr", "B0TEST0002", "Paperback"),
            ):
                url = f"https://www.{market}/dp/{asin}"
                listings.append({
                    "asin": asin, "marketplace": market, "canonical_url": url,
                    "format": fmt, "availability": "unknown", "observed_at": observed_at,
                    "evidence": {"kind": "product_page", "source_url": url,
                                 "observed_asin": asin, "listing_exists": True},
                })
            result = await session.call_tool("recommend_bookstores", {
                "listings": listings, "country_code": "TR", "preferred_format": "Kindle",
            })
            assert not result.isError
            choices = result.structuredContent
            assert choices["recommendation"]["marketplace"] == "amazon.com.tr"
            assert choices["recommendation"]["format"] == "Paperback"
            assert len(choices["options"]) == 2
            assert all(choice["stock_status"] == "stock_unknown" for choice in choices["options"])
            assert choices["routing"]["automatic_redirect"] is False
            assert choices["policy"]["candidate_urls_generated"] is False
            assert choices["policy"]["book_equivalence"] == "caller_supplied_listing_set_not_independently_verified"

            guessed = {**listings[0], "marketplace": "amazon.com.tr",
                       "canonical_url": "https://www.amazon.com.tr/dp/B0TEST0001"}
            result = await session.call_tool("recommend_bookstores", {"listings": [guessed], "country_code": "TR"})
            assert result.structuredContent["recommendation"] is None
            assert result.structuredContent["options"] == []
            assert result.structuredContent["excluded"][0]["reason"] == "evidence_url_identity_mismatch"
            result = await session.call_tool("recommend_bookstores", {"listings": [], "country_code": "TUR"})
            assert result.isError
            result = await session.call_tool("recommend_bookstores", {"listings": [], "country_code": "1?"})
            assert result.structuredContent["error_code"] == "invalid_store_evidence"
