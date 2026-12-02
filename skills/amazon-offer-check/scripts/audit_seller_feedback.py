"""Audit a caller-supplied Aster Fetch seller response without network requests."""
import argparse
import json
from collections import Counter
from pathlib import Path


def audit(result):
    f = result.get("seller_feedback")
    if not isinstance(f, dict):
        raise ValueError("No structured seller_feedback evidence")
    rows, pages = f.get("records"), f.get("pages")
    if not isinstance(rows, list) or not isinstance(pages, list):
        raise ValueError("Invalid feedback records or page receipts")
    stars = Counter()
    for row in rows:
        rating = row.get("rating")
        if type(rating) is not int or not 1 <= rating <= 5:
            raise ValueError("Invalid rating")
        stars[rating] += 1
    counts = Counter(row.get("page") for row in rows)
    expected = f.get("summary", {}).get("lifetime_count")
    page_ok = bool(pages) and all(
        p.get("page") == n and p.get("rows") == counts[n]
        and p.get("has_next") is (n < len(pages))
        and isinstance(p.get("sha256"), str) and len(p["sha256"]) == 64
        for n, p in enumerate(pages, 1)
    ) and set(counts) <= set(range(1, len(pages) + 1))
    complete = (
        result.get("status") == "ok" and f.get("scope") == "Lifetime"
        and type(expected) is int and expected == len(rows) == f.get("observed_count")
        and f.get("duplicate_count") == 0 and f.get("has_next_page") is False
        and not f.get("error") and f.get("coverage") == "complete" and page_ok
    )
    return {
        "source_mode": "caller_supplied_response",
        "source_url": result.get("final_url"),
        "retrieved_at": result.get("retrieved_at"),
        "seller_id": f.get("seller_id"),
        "marketplace": f.get("marketplace"),
        "expected_lifetime_count": expected,
        "observed_count": len(rows),
        "star_counts": {str(i): stars[i] for i in range(1, 6)},
        "suppressed_count": sum(row.get("suppressed") is True for row in rows),
        "coverage": "caller_supplied_complete_receipts" if complete else "partial",
        "page_receipts_consistent": page_ok,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("response", type=Path)
    args = parser.parse_args()
    try:
        result = audit(json.loads(args.response.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(json.dumps({"error": str(exc), "coverage": "partial"}))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
