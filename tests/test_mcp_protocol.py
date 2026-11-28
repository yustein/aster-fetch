"""An actual subprocess handshake catches broken entry points and stdout noise."""

from __future__ import annotations

import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_stdio_initialize_list_and_call():
    env = {key: value for key, value in os.environ.items() if not key.startswith("ASTER_SEARCH_")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "aster_search", "serve"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            assert initialized.serverInfo.name == "Aster Search"
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert names == {
                "capabilities", "search_web", "fetch_page", "fetch_batch", "extract_content",
                "get_book_metadata", "discover_author_books", "parse_book_metadata", "verify_isbn",
                "rank_author_books",
                "render_page", "crawl_author_catalogue",
            }
            assert all(tool.annotations.readOnlyHint for tool in tools.tools)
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
