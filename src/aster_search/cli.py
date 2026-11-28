"""Command-line entry point. JSON responses go to stdout; diagnostics to stderr."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import __version__


def main() -> None:
    parser = argparse.ArgumentParser(description="Aster Search self-hosted MCP")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="Run the MCP server (default: stdio)")
    serve.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    fetch = commands.add_parser("fetch", help="Fetch one public URL as a JSON evidence envelope")
    fetch.add_argument("url")
    fetch.add_argument("--format", choices=("markdown", "text"), default="markdown")
    fetch.add_argument("--max-chars", type=int, default=20_000)
    render = commands.add_parser("render", help="Render a public page in an opt-in browser worker")
    render.add_argument("url")
    render.add_argument("--format", choices=("markdown", "text"), default="markdown")
    render.add_argument("--max-chars", type=int, default=20_000)
    render.add_argument("--max-scrolls", type=int, default=4)
    render.add_argument("--wait-ms", type=int, default=500)
    render.add_argument("--timeout", type=int, default=35)
    catalogue_cmd = commands.add_parser(
        "catalogue", help="Traverse an Amazon author catalogue within explicit limits"
    )
    catalogue_cmd.add_argument("url")
    catalogue_cmd.add_argument("--mode", choices=("http", "browser"), default="http")
    catalogue_cmd.add_argument("--max-pages", type=int, default=5)
    catalogue_cmd.add_argument("--max-books", type=int, default=100)
    catalogue_cmd.add_argument("--max-scrolls", type=int, default=4)
    catalogue_cmd.add_argument("--timeout", type=int, default=120)
    catalogue_cmd.add_argument("--metadata", action="store_true")
    catalogue_cmd.add_argument("--expected-asin", action="append", default=None)
    search_cmd = commands.add_parser("search", help="Search through an operator-configured provider")
    search_cmd.add_argument("query")
    search_cmd.add_argument("--provider", choices=("auto", "searxng", "brave"), default="auto")
    search_cmd.add_argument("--site")
    search_cmd.add_argument("--max-results", type=int, default=10)
    args = parser.parse_args()
    if args.command in {None, "serve"}:
        from .server import create_http_app, create_server

        host = getattr(args, "host", "127.0.0.1")
        port = getattr(args, "port", 8787)
        if not 1 <= port <= 65535:
            parser.error("port must be between 1 and 65535")
        try:
            server = create_server(host, port)
            if getattr(args, "transport", "stdio") == "stdio":
                server.run(transport="stdio")
            else:
                import uvicorn

                app = create_http_app(server)
                uvicorn.run(app, host=host, port=port, access_log=False, log_level="warning")
        except ValueError as exc:
            parser.error(str(exc))
        return
    if args.command == "fetch":
        from .retrieval import fetch_page

        result = asyncio.run(fetch_page(args.url, args.format, args.max_chars))
    elif args.command == "render":
        from .browser import render_page

        result = asyncio.run(render_page(
            args.url, args.format, args.max_chars, max_scrolls=args.max_scrolls,
            wait_ms=args.wait_ms, timeout_seconds=args.timeout,
        ))
    elif args.command == "catalogue":
        from .catalogue import crawl_author_catalogue

        result = asyncio.run(crawl_author_catalogue(
            args.url, mode=args.mode, max_pages=args.max_pages, max_books=args.max_books,
            include_metadata=args.metadata, max_scrolls=args.max_scrolls,
            timeout_seconds=args.timeout, expected_asins=args.expected_asin,
        ))
    else:
        from .search import search_web

        result = asyncio.run(search_web(args.query, args.max_results, args.provider, args.site))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("status") == "partial":
        sys.exit(2)
    if result.get("status") != "ok":
        sys.exit(1)
