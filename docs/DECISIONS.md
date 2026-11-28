# Decisions and assumptions

Baseline: 28 November 2026. This separates direction, proposals and
unverified planning inputs.

## Accepted direction

| Decision | Consequence |
| --- | --- |
| Use the single name **Aster Search**. | General search, site access and Amazon intelligence share one platform. |
| Publish a public, self-hosted MCP version and begin development. | Provide runnable code, installation instructions and tests; keep operational secrets and private records out of the repository. |
| Retain real-time search and content extraction as the core. | Book features extend the service; they do not replace general retrieval. |
| Support Markdown and other AI-readable output. | Preserve source evidence and structured data as well as readable text. |
| Discover complete author catalogues and all editions. | Track coverage and unknowns; do not present partial extraction as complete. |
| Include ratings and reviews. | Separate average stars, rating counts, written reviews and shared groups. |
| Support international purchasing options. | Match each format and marketplace; offer a reader-controlled store selector. |
| Answer comparative questions such as “most popular book.” | State the metric and scope and disclose missing evidence. |
| Create independently distributable specialized skills. | Keep workflows portable and commercial packaging separate from the core. |
| Do not use GitHub Actions. | Run verification directly on development machines; keep the public repository free of Actions workflows. |

## Dynamic retrieval iteration

The 0.3 development line extends the optional Linux Chromium worker and bounded
catalogue traversal. HTTP remains the default retrieval mode; the browser's default
transport is a validated HTTP bridge. Native Chromium HTTPS is an explicit operator
choice through a bounded DNS-pinned CONNECT proxy, not a transparent fallback after
an access denial. The Chromium sandbox remains enabled.

The fixed native Amazon adapter may follow an observed same-author All Books link,
expand the exact catalogue control and issue the page's narrowly validated public
read-only author-grid POST. Arbitrary interactions and caller scripts remain out of
scope. Preserve cumulative cards, safe embedded-state evidence and explicit stop
reasons, including failed/uncertain clicks and denial. Private session values never
belong in normalized output.

Separate observed links, embedded identifiers, catalogue attribution, embedded
bylines and confirmed product-byline matches. Compare supplied references without
equating reference or display-count coverage to an exhaustive bibliography.

## Inventory and store choices

Local checkpoints, field provenance, conflict history, atomic JSON/CSV export and
resumable enrichment are implemented. Disk operations stay CLI/trusted-local only;
MCP reconciliation takes supplied records. Work grouping requires explicit source
relationships. Ratings and reviews remain whole observations, never totals summed
across formats. Missing or failed refreshes do not delete prior evidence.

Resume skips prior attempts, including failures and interruption. An explicit
`--refresh` starts another attempt; no automatic denial retry loop is added.
Store recommendations are pure and use supplied country/format preferences and
listing evidence. There is no geolocation, automatic redirect, guessed national
store URL, or claimed purchase guarantee. A hosted widget and live international
matching remain future integration work.

## Engineering choices for the first iteration

Python, local MCP transport, optional loopback HTTP, bounded native retrieval,
configurable SearXNG/Brave search, pure book parsers and deterministic rankings
form the initial implementation plan. These are implementation choices, not a
claim of parity with a global search provider. No GPU is a prerequisite for this
scope; resource requirements will be measured.

Separate access, extraction, reasoning, evaluation and release permissions.
Keep content untrusted and data provenance explicit. Default to no external
LLM requirement and no vendor API key requirement for ordinary direct reads.
Search providers may need operator configuration, API credentials and fees.

## Proposals retained for later evaluation

Broader historical snapshot/trend services; topic and website monitors; signed
webhook delivery; independent reader cursors; scheduled catalogue synchronization;
semantic reranking; multilingual query support; authorized publisher analytics;
WordPress integration; dashboards; provider fallback; specialized independent
indexes; selective Common Crawl ingestion; and evaluation-driven parser fixes.

Applications include shopping, research, software documentation, publishing and
sports records. An internet-wide index and global low-latency infrastructure
remain longer-term options.

## Unverified planning inputs

Earlier provider prices, quotas, benchmarks, marketplace statistics, Agensi terms,
revenue shares, skill prices, durations and costs are unverified planning inputs.
They are not approved budgets or delivery commitments. Recheck official sources.
Amazon store support is not proof
that an individual edition exists or is purchasable in that store.
