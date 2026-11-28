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

The 0.2 development line adds an optional Chromium worker and bounded catalogue
traversal. Native HTTP remains the default. Browser execution requires an explicit
operator opt-in and is not a transparent workaround after an access denial.
Record the observed stop reason, unsupported network requests and traversal budgets.
Preserve candidate and confirmed author attribution as separate states, and report
reference-list coverage without equating it to an exhaustive bibliography.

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

Permitted historical snapshots; topic and website monitors; signed webhook
delivery; independent reader cursors; incremental catalogue synchronization;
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
