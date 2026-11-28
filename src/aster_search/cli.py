"""Command-line entry point. JSON responses go to stdout; diagnostics to stderr."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from . import DISPLAY_NAME, __version__


def _local_path(value: str) -> Path:
    try:
        return Path(value).expanduser().absolute()
    except RuntimeError as exc:
        raise ValueError("The local file path could not be expanded.") from exc


def _read_json_input(value: str, label: str):
    from .inventory import MAX_CHECKPOINT_BYTES

    with _local_path(value).open("rb") as handle:
        raw = handle.read(MAX_CHECKPOINT_BYTES + 1)
    if len(raw) > MAX_CHECKPOINT_BYTES:
        raise ValueError(f"{label} exceeds the supported inventory size limit.")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        # Input content may be private. Do not reflect malformed data in errors.
        raise ValueError(f"{label} is not valid JSON.") from exc


def _operation_error(result: dict, operation: str, phase: str, error: Exception) -> dict:
    from .inventory import CheckpointConflict

    # If export failed after a successful import, acknowledge the durable part.
    partial = phase == "export" and result.get("checkpoint_saved") is True
    return {
        **result,
        "status": "partial" if partial else "error",
        "error_code": "checkpoint_conflict"
        if isinstance(error, CheckpointConflict)
        else f"{operation}_{phase}_failed",
        "error": str(error),
        "failed_phase": phase,
    }


def _inventory_command(args) -> dict:
    from .inventory import (
        _validate_inventory,
        export_inventory,
        load_checkpoint,
        reconcile_inventory,
        save_checkpoint,
    )
    from .pipelines import observations_from_author_result

    result = {
        "status": "error",
        "checkpoint_saved": False,
        "checkpoint_updated": False,
        "exports": {},
    }
    phase = "read_checkpoint"
    try:
        path = _local_path(args.checkpoint)
        result["checkpoint"] = str(path)
        if args.operation == "import" and path.is_symlink():
            raise ValueError("Checkpoint destination must not be a symbolic link.")
        prior = load_checkpoint(path) if path.exists() else None
        if args.operation == "import":
            phase = "read_input"
            data = _read_json_input(args.input, "Inventory input")
            inherited_baseline = None
            if args.kind == "author-result":
                records = observations_from_author_result(data)
            elif isinstance(data, dict) and "schema_version" in data and "observations" in data:
                # Native export JSON is a complete, checksum-protected inventory.
                # Import originals rather than treating projections as new facts.
                _validate_inventory(data)
                records = [row["record"] for row in data["observations"]]
                coverage = data.get("coverage")
                if not isinstance(coverage, dict):
                    raise ValueError("Exported inventory is missing its coverage object.")
                provided = coverage.get("provided_baseline")
                inherited_baseline = provided.get("source") if isinstance(provided, dict) else None
            else:
                records = data
            phase = "read_baseline"
            baseline = (
                _read_json_input(args.baseline, "Reference baseline")
                if args.baseline
                else (inherited_baseline if prior is None else None)
            )
            phase = "reconcile"
            inventory = reconcile_inventory(records, previous=prior, baseline=baseline)
            phase = "write_checkpoint"
            save_checkpoint(inventory, path, expected_revision=prior["revision"] if prior else None)
            result.update(
                checkpoint_saved=True,
                checkpoint_updated=prior is None or inventory["revision"] != prior["revision"],
                imported_observations=len(records),
            )
        else:
            if prior is None:
                raise ValueError("Inventory export requires an existing checkpoint.")
            inventory = prior
        result.update(
            status="ok",
            counts=inventory["counts"],
            coverage=inventory["coverage"],
            revision=inventory["revision"],
        )
        if args.export_directory:
            phase = "export"
            result["exports"] = export_inventory(inventory, _local_path(args.export_directory))
        return result
    except (ValueError, OSError) as exc:
        return _operation_error(result, "inventory", phase, exc)


def _catalogue_command(args) -> dict:
    from .catalogue import crawl_author_catalogue
    from .inventory import export_inventory, load_checkpoint, reconcile_inventory, save_checkpoint
    from .pipelines import observations_from_author_result

    checkpoint = None
    prior = None
    result = {"status": "error"}
    phase = "read_checkpoint"
    try:
        if args.checkpoint:
            checkpoint = _local_path(args.checkpoint)
            result.update(
                checkpoint=str(checkpoint),
                checkpoint_saved=False,
                checkpoint_updated=False,
                refresh_status="not_started",
                exports={},
            )
            if checkpoint.is_symlink():
                raise ValueError("Checkpoint destination must not be a symbolic link.")
            prior = load_checkpoint(checkpoint) if checkpoint.exists() else None
        phase = "retrieve"
        retrieved = asyncio.run(
            crawl_author_catalogue(
                args.url,
                mode=args.mode,
                max_pages=args.max_pages,
                max_books=args.max_books,
                include_metadata=args.metadata,
                max_scrolls=args.max_scrolls,
                timeout_seconds=args.timeout,
                expected_asins=args.expected_asin,
            )
        )
        if checkpoint is None:
            return retrieved
        result.update(
            status=retrieved.get("status", "error"),
            retrieval_status=retrieved.get("status", "error"),
            retrieval_completeness=retrieved.get("completeness"),
            catalogue_complete_verified=False,
            counts=prior["counts"] if prior else None,
            coverage=prior["coverage"] if prior else None,
            revision=prior["revision"] if prior else None,
        )
        if retrieved.get("status") not in {"ok", "partial"}:
            result.update(refresh_status="failed", observations_imported=0)
            for key in ("error_code", "error", "warnings"):
                if key in retrieved:
                    result[key] = retrieved[key]
            # A failed discovery cannot replace or re-export an old catalogue as
            # a successful refresh, and cannot create an empty checkpoint.
            return result
        phase = "reconcile"
        records = observations_from_author_result(retrieved)
        result["observations_imported"] = len(records)
        if not records:
            result.update(
                status="partial",
                refresh_status="no_observations",
                warnings=[
                    "No usable observations were returned; no checkpoint or export was written."
                ],
            )
            return result
        inventory = reconcile_inventory(records, previous=prior)
        phase = "write_checkpoint"
        save_checkpoint(
            inventory, checkpoint, expected_revision=prior["revision"] if prior else None
        )
        result.update(
            checkpoint_saved=True,
            checkpoint_updated=prior is None or inventory["revision"] != prior["revision"],
            refresh_status="partial" if retrieved["status"] == "partial" else "observations_merged",
            counts=inventory["counts"],
            coverage=inventory["coverage"],
            revision=inventory["revision"],
        )
        if args.export_directory:
            phase = "export"
            result["exports"] = export_inventory(inventory, _local_path(args.export_directory))
        return result
    except (ValueError, OSError) as exc:
        result["refresh_status"] = (
            "failed" if not result.get("checkpoint_saved") else "export_failed"
        )
        return _operation_error(result, "catalogue", phase, exc)


def _enrich_command(args) -> dict:
    from .enrichment import enrich_inventory

    try:
        return asyncio.run(
            enrich_inventory(
                _local_path(args.checkpoint),
                expected_author_id=args.author_id,
                mode=args.mode,
                max_items=args.max_items,
                max_seconds=args.timeout,
                refresh=args.refresh,
                delay_seconds=args.delay_seconds,
                listing_keys=args.listing,
            )
        )
    except (ValueError, OSError) as exc:
        # Per-item writes can already have succeeded before a filesystem error;
        # do not claim rollback or a completed refresh when handling that error.
        return _operation_error({"refresh_completed": False}, "enrichment", "run", exc)


def main() -> None:
    # HTTPX logs full query URLs at INFO; debug transport traces can include private headers.
    for logger_name in ("httpx", "httpcore"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=f"{DISPLAY_NAME} self-hosted MCP")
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
    render.add_argument("--timeout", type=int, help="Overall timeout in seconds. Defaults to 900 for the author profile and 35 for other renders.")
    render.add_argument("--profile", choices=("none", "amazon_author"), default="none")
    render.add_argument("--max-actions", type=int, default=40)
    catalogue_cmd = commands.add_parser(
        "catalogue", help="Traverse an Amazon author catalogue within explicit limits"
    )
    catalogue_cmd.add_argument("url")
    catalogue_cmd.add_argument("--mode", choices=("http", "browser"), default="http")
    catalogue_cmd.add_argument("--max-pages", type=int, default=5)
    catalogue_cmd.add_argument("--max-books", type=int, default=100)
    catalogue_cmd.add_argument("--max-scrolls", type=int, default=4)
    catalogue_cmd.add_argument("--timeout", type=int, help="Overall timeout in seconds. Defaults to 900 in browser mode and 120 in HTTP mode.")
    catalogue_cmd.add_argument("--metadata", action="store_true")
    catalogue_cmd.add_argument("--expected-asin", action="append", default=None)
    catalogue_cmd.add_argument(
        "--checkpoint", help="Atomically merge observations into a local inventory"
    )
    catalogue_cmd.add_argument("--export-directory", help="Export JSON and CSV inventory snapshots")
    inventory_cmd = commands.add_parser(
        "inventory", help="Import supplied observations or export a durable inventory"
    )
    inventory_cmd.add_argument("operation", choices=("import", "export"))
    inventory_cmd.add_argument("checkpoint")
    inventory_cmd.add_argument(
        "--input", help="JSON observations, exported inventory, or author retrieval result"
    )
    inventory_cmd.add_argument(
        "--kind", choices=("observations", "author-result"), default="observations"
    )
    inventory_cmd.add_argument("--baseline", help="JSON reference-baseline file")
    inventory_cmd.add_argument("--export-directory")
    enrich_cmd = commands.add_parser(
        "enrich", help="Resume bounded product metadata refresh into a local inventory"
    )
    enrich_cmd.add_argument("checkpoint")
    enrich_cmd.add_argument("--author-id")
    enrich_cmd.add_argument("--mode", choices=("http", "browser"), default="http")
    enrich_cmd.add_argument("--max-items", type=int, default=50)
    enrich_cmd.add_argument("--timeout", type=int, default=600)
    enrich_cmd.add_argument("--refresh", action="store_true")
    enrich_cmd.add_argument(
        "--listing", action="append", metavar="MARKETPLACE:ASIN",
        help="Select an exact book listing in the checkpoint; repeat to set the processing order",
    )
    enrich_cmd.add_argument("--delay-seconds", type=float, default=0.5, help="Pause between listing requests")
    search_cmd = commands.add_parser(
        "search", help="Search through an operator-configured provider"
    )
    search_cmd.add_argument("query")
    search_cmd.add_argument("--provider", choices=("auto", "searxng", "brave", "keenable"), default="auto")
    search_cmd.add_argument("--site")
    search_cmd.add_argument("--intent", choices=("auto", "general", "amazon_marketplace"), default="auto")
    search_cmd.add_argument("--max-results", type=int, default=10)
    args = parser.parse_args()
    if args.command == "catalogue" and args.export_directory and not args.checkpoint:
        parser.error("--export-directory requires --checkpoint")
    if args.command == "inventory":
        if args.operation == "import" and not args.input:
            parser.error("inventory import requires --input")
        if args.operation == "export" and not args.export_directory:
            parser.error("inventory export requires --export-directory")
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

        result = asyncio.run(
            render_page(
                args.url,
                args.format,
                args.max_chars,
                max_scrolls=args.max_scrolls,
                wait_ms=args.wait_ms,
                timeout_seconds=args.timeout,
                interaction_profile=args.profile,
                max_actions=args.max_actions,
            )
        )
    elif args.command == "catalogue":
        result = _catalogue_command(args)
    elif args.command == "inventory":
        result = _inventory_command(args)
    elif args.command == "enrich":
        result = _enrich_command(args)
    else:
        from .search import search_web

        result = asyncio.run(search_web(args.query, args.max_results, args.provider, args.site, args.intent))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("status") == "partial":
        sys.exit(2)
    if result.get("status") != "ok":
        sys.exit(1)
