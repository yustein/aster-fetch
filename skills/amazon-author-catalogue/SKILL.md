---
name: amazon-author-catalogue
description: Audit an Amazon author storefront or reconcile a saved catalogue capture. Use for visible title counts, observed cards, grouped edition ASINs, historical coverage and optional comparison of dated captures.
license: MIT
compatibility: Python 3.11 or newer for the offline audit. Live collection can use an agent's permitted browser or the optional self-hosted Aster Fetch MCP.
metadata:
  version: "1.0.0"
---

# Amazon Author Catalogue

Start with one exact Amazon author storefront and marketplace. Record the capture time and the reported title count if shown. Follow the storefront's own All Books link or pagination. Stop on an access denial, sign-in, or challenge.

With Aster Fetch, call `crawl_author_catalogue` with the storefront URL and bounded `max_pages` and `max_books`. Use browser mode only when available and permitted. Preserve coverage, termination reason and author attribution from the result. With an ordinary browser, record each observed card and the edition links shown under it. Treat other product links as candidates until their role is verified.

Save one JSON object per observation. Use an observed card's stable ID when available, and record distinct primary and linked format ASINs. `end_evidence` identifies the saved observation of the final grid or explicit end marker. Omit it when the capture was incomplete. The identifiers below are synthetic.

```json
{
  "author_url": "https://www.amazon.com/stores/-/author/B0TEST0001",
  "captured_at": "2026-11-29T10:00:00Z",
  "reported_titles": 2,
  "cards": [
    {"card_id": "card-1", "primary_asin": "B0TEST0002", "linked_asins": ["B0TEST0003"]}
  ],
  "listed_asins": ["B0TEST0002", "B0TEST0003"]
}
```

```sh
python scripts/audit_catalogue.py capture.json
python scripts/audit_catalogue.py capture.json --baseline earlier-capture.json
```

Report the original source and date, reported titles, observed cards, unique ASINs, linked-only editions, and any unmet coverage. A reported-title difference does not identify missing cards. A second snapshot supports its own date and does not complete a historical gap. When comparing counts, state the denominator and the grouping evidence.
