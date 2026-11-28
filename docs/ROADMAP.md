# Delivery roadmap

Baseline: 28 November 2026. These are acceptance gates; see README/changelog for
implementation and test results. No delivery dates are committed.

## 0.1 — First runnable foundation

Scope: Python package, MCP tools, CLI, Docker setup, bounded HTTP retrieval,
Markdown/text extraction and JSON results; configurable SearXNG and Brave
search; HTML-based Amazon metadata and discovered-link parsing; explicit-metric
book ranking; synthetic fixtures and automated tests.

Acceptance gates:

- A fresh installation can list and invoke tools through MCP.
- Missing search configuration produces a useful structured error.
- Fetching respects byte, character, time and redirect limits; blocks non-public
  addresses and credential-bearing URLs; preserves TLS checks and DNS safety.
- Blocked, failed, truncated and successful reads remain distinguishable.
- Identifier validation, duplicate handling and incomplete-catalogue reporting
  survive malformed and misleading inputs.
- Rankings disclose coverage, missing values, ties and their chosen measure.
- Public files contain no secrets, private reports or invented real reviews.

This milestone does **not** deliver full dynamic catalogue traversal, unrestricted
Amazon access, private KDP ingestion, complete author rankings, website changes,
scheduled monitoring or commercial marketplace publication.

## 0.2 — Bounded rendering and catalogue traversal

Implemented in the development line: an opt-in Linux Chromium worker, controlled
HTTP request fulfillment, bounded scrolling and cumulative observed links;
same-author observed pagination; optional metadata and observed format-link
expansion; public-byline attribution; reference-ASIN coverage; explicit budget,
failure and stopping reports. Both new operations have MCP and CLI entry points.

The worker is experimental for operator-controlled single-user deployment.
Request routing and a browser sandbox do not replace external OS network/resource
isolation. Tests and live verification are listed in [development status](DEVELOPMENT_STATUS.md).
All verification runs on development/operator machines; GitHub Actions is not used.

Still required before claiming exhaustive author coverage: reference-catalogue
reconciliation, site-specific expandable controls and format selectors beyond
observed links, dynamic request patterns unsupported by the current GET/HEAD
policy, and an explicit approved provider adapter where needed. A Load More
button or a blocked endpoint remains a reported gap, not an empty result.

## 0.3 — Reconciled author catalogue and marketplaces

Add publisher-file imports and optional authorized KDP records, edition matching,
provenance/conflict handling, marketplace-specific listing checks and incremental
updates. Preserve unknowns instead of inventing absence. Build the TheCode.Wiki
integration and reader-controlled store suggestion on verified mappings.

## 0.4 — Reviews, questions and historical intelligence

Add permitted review retrieval, deduplication, source-linked summaries and trend
storage. Extend rankings to comparable sales ranks, authorized sales/downloads,
and recent growth with clear time windows. Evaluate representative questions
against explicit expected answers; do not hide incomparable signals in an opaque
“popularity” score. Separate public display rights from internal processing.

## 0.5 — Monitoring and portable skills

Add durable jobs, resumable batch work, content/price/availability changes,
topic monitors, signed webhooks, idempotent retries and per-reader cursors.
Package independent skills with declared dependencies, version history, schemas
and examples. Verify Agensi's current acceptance and commercial terms before
submission. Selling, deployment and automatic publication are separate actions.

## Later — Search quality and scale

Evaluate semantic reranking, multilingual retrieval, selective archive ingestion,
specialist indexes and feedback-driven parser improvements. Use real query and
extraction failures as regression cases; require independent evaluation before
release. Measure success, freshness, useful content coverage, latency, resource
usage and cost before expanding infrastructure.
