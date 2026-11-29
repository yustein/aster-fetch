"""Summarize one caller-supplied Amazon author capture and an optional dated baseline."""

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ASIN = re.compile(r"[A-Z0-9]{10}")
MARKET = re.compile(
    r"amazon\.(?:com(?:\.(?:au|be|br|mx|tr))?|co\.(?:jp|uk|za)|"
    r"ae|ca|de|eg|es|fr|ie|in|it|nl|pl|sa|se|sg)"
)


def asin_set(values):
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not ASIN.fullmatch(value) for value in values
    ):
        raise ValueError("ASIN lists must contain ten-character uppercase identifiers.")
    return set(values)


def audit(source):
    if not isinstance(source, dict):
        raise ValueError("Expected a capture object.")
    url = urlsplit(source["author_url"])
    market = (url.hostname or "").removeprefix("www.")
    if (
        url.scheme != "https" or not MARKET.fullmatch(market)
        or url.username is not None or url.password is not None or url.port not in {None, 443}
    ):
        raise ValueError("Use an HTTPS Amazon author storefront URL.")
    captured = datetime.fromisoformat(source["captured_at"])
    if captured.utcoffset() is None:
        raise ValueError("The capture timestamp requires a timezone.")
    cards = source["cards"]
    if not isinstance(cards, list) or any(not isinstance(card, dict) for card in cards):
        raise ValueError("Cards must be a list of objects.")
    keys = [card["card_id"] for card in cards]
    if any(not isinstance(key, str) or not key.strip() for key in keys) or len(set(keys)) != len(keys):
        raise ValueError("Each observed card needs a distinct non-empty card_id.")
    primary = asin_set([card["primary_asin"] for card in cards])
    linked = set().union(*(asin_set(card.get("linked_asins", [])) for card in cards))
    listed = asin_set(source.get("listed_asins", []))
    reported = source.get("reported_titles")
    if reported is not None and (type(reported) is not int or reported < 0):
        raise ValueError("Reported titles must be a nonnegative integer.")
    end = source.get("end_evidence")
    if end is not None and (not isinstance(end, str) or not end.strip()):
        raise ValueError("End evidence must identify a saved observation or be omitted.")
    return {
        "source_mode": "caller_supplied_capture",
        "author_url": source["author_url"],
        "marketplace": market,
        "captured_at": captured.isoformat(),
        "reported_titles": reported,
        "observed_cards": len(cards),
        "reported_titles_minus_observed_cards": None if reported is None else reported - len(cards),
        "primary_asins": sorted(primary),
        "format_asins_without_own_card": sorted(linked - primary),
        "listed_asins_without_card_or_format_link": sorted(listed - primary - linked),
        "end_evidence": end,
        "coverage": "caller_supplied_end_evidence" if end else "end_unproven",
    }


def read(path):
    with path.open("rb") as file:
        data = file.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("The capture exceeds the 2 MB evidence limit.")
    return audit(json.loads(data.decode("utf-8")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    try:
        result = read(args.capture)
        if args.baseline:
            baseline = read(args.baseline)
            if baseline["author_url"] != result["author_url"]:
                raise ValueError("Use the same storefront URL for both observations.")
            old, new = set(baseline["primary_asins"]), set(result["primary_asins"])
            result["baseline_comparison"] = {
                "baseline_captured_at": baseline["captured_at"],
                "observed_only_in_baseline": sorted(old - new),
                "observed_only_in_capture": sorted(new - old),
            }
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
