"""Read or parse one bounded public Amazon product page."""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup
from offer_check.identifiers import _product_url
from offer_check.retail import amazon_product_observation

MAX_BYTES = 2_000_000


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.isoformat()
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use an ISO-8601 timestamp with a timezone.")


def check(args):
    product = _product_url(args.url)
    if not product:
        raise ValueError("Supply an exact Amazon product URL with an ASIN.")
    if args.html:
        if not _product_url(args.final_url):
            raise ValueError("Saved HTML requires its actual final Amazon product URL.")
        with args.html.open("rb") as source:
            data = source.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("The saved document exceeds the 2 MB evidence limit.")
        html = data.decode("utf-8", errors="replace")
        result = {
            "source_mode": "caller_supplied_html",
            "final_url": args.final_url,
            "observed_at": args.observed_at,
        }
    else:
        if args.final_url or args.observed_at:
            raise ValueError("The final URL and timestamp come from the live response.")
        try:
            from aster_search.retrieval import fetch_document
        except ImportError as exc:
            raise ValueError("Install Aster Fetch locally for live checks or supply saved HTML.") from exc
        market = product["marketplace"]
        document = asyncio.run(fetch_document(
            product["canonical_url"], allowed_hosts=frozenset({market, f"www.{market}"}),
        ))
        result = {
            "source_mode": "live_native_http",
            "final_url": document.get("final_url"),
            "observed_at": document.get("retrieved_at"),
            "requested_url": args.url,
        }
        if document["status"] != "ok":
            return {**result, "status": document["status"], "error_code": document.get("error_code")}
        if document.get("content_type") not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("The source did not return product HTML.")
        html = document["html"]
    observation = amazon_product_observation(
        BeautifulSoup(html, "html.parser"), result["final_url"], args.url,
    )
    return {
        **result, "status": "ok" if observation else "inconclusive",
        "requested_url": args.url, "observation": observation,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--html", type=Path, help="UTF-8 saved HTML from a permitted public read.")
    parser.add_argument("--final-url", help="Actual final URL for the saved page.")
    parser.add_argument("--observed-at", type=timestamp, help="Timestamp for a saved observation.")
    try:
        result = check(parser.parse_args())
    except (ValueError, OSError) as exc:
        result = {"status": "error", "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
