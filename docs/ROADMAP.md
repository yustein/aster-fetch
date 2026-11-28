# Delivery roadmap

Baseline: 28 November 2026. Gates describe required evidence, not committed dates.
[Development status](DEVELOPMENT_STATUS.md) distinguishes implementation from
verification. All checks run on development/operator machines; GitHub Actions is
not used.

## Delivered foundation: 0.1

Python package, MCP/CLI, Docker recipe, bounded public HTTP retrieval,
Markdown/text/JSON output, batch reads, configurable SearXNG/Brave search,
Amazon metadata and loaded-link parsing, ISBN validation and explicit rankings.
Missing configuration, blocked pages, truncated content and identity ambiguity
produce explicit results rather than fabricated data.

## Current development: 0.2

Implemented: opt-in Linux rendering; bridge and native pinned-HTTPS transports;
fixed author All Books/Show more interactions; cumulative structured cards;
whitelisted public embedded state; bounded catalogue traversal; public-byline
checks; reference coverage; durable inventory/import/export; resumable metadata
refresh; and pure country/format bookstore suggestions from supplied evidence.

Acceptance gates still matter after the code exists:

- Verify sandboxed runtime operation and descendant cleanup on supported hosts.
- Reconcile observed card/work/edition identities against an independent reference;
  keep unknown products, series containers and recommendation contamination separate.
- Exercise changing layouts, virtualized cards, ambiguous controls, denied responses,
  uncertain clicks, time limits and partial metadata without losing earlier evidence.
- Measure extraction coverage and cost separately from retrieval success. A complete
  display-count match cannot certify an entire bibliography or all editions.
- Keep public fixtures synthetic and secret-free; report source/transport limitations.

## Next: catalogue integration and international stores

Build verified cross-marketplace edition matching and bounded listing refresh.
Connect existing inventory/export evidence to a reader-controlled website selector,
with explicit country choice, optional coarse geolocation, fallback choices and
freshness labels. Keep current editorial corrections and review proposed website
changes before publication. Never replace a hostname and label the result verified.

Publisher observations can already be imported in the JSON schema. Dedicated
publisher-file/KDP import adapters, authorization boundaries and private report
handling remain future work. Private analytics must stay out of public responses.

## Reviews, questions and historical analysis

Extend permitted review retrieval, source-linked summaries and sentiment with
clear coverage. Local observation history exists; trend queries, dashboards and
scheduled observation storage do not. Add only comparable time-window metrics and
keep sales, ratings, downloads, reading engagement and traffic distinct. Do not
turn ranks or ratings into invented sales estimates.

## Monitoring and portable specialized skills

Add durable schedules, topic/site/change monitors, signed webhooks, idempotent
retry rules and independent reader cursors. Resumable local enrichment already
exists; a distributed job service is separate work.

Package independently installable workflows with declared MCP dependencies,
versions, provider costs, validation rules and output schemas. Candidate skills
include Web Reader, Dynamic Extractor, Amazon Author Intelligence, Global Bookstore,
Review Intelligence, Catalogue Auditor, Author Analytics and Publisher Suite.
Skill creation, hosted subscriptions and marketplace publication are not delivered
by the core package. Verify current Agensi eligibility and commercial terms before
submission; prices and delivery estimates remain unapproved.

## Later search quality and scale

Evaluate multilingual retrieval, semantic reranking, selective archive ingestion,
specialist indexes and evidence-based parser improvements. Use observed failures
as regression cases and measure freshness, useful coverage, latency, resources and
cost before expanding infrastructure. An internet-wide search index is not the
current implementation.
