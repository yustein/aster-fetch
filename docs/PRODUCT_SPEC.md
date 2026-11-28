# Aster Fetch — product specification

Design baseline: 28 November 2026. This document describes the intended product;
the [roadmap](ROADMAP.md) separates implemented features from later work.

## Current implementation boundary

The 0.3 development line provides fourteen default MCP tools and CLI workflows for
provider search, HTTP/browser retrieval, fixed public Amazon author expansion,
public embedded-state parsing, metadata, explicit rankings, local inventory and
evidence-based store suggestions. Inventory checkpoints preserve observation
history; resumable enrichment and JSON/CSV export are available through the CLI.
The inventory reconciliation and bookstore recommendation tools use supplied data.
An optional project store adds three MCP tools to save, retrieve and delete
source observations. Each observation retains its citation and the time supplied
by the caller.

The broader requirements below remain the product direction. Complete author
coverage, automatic international edition matching, geolocation, a website widget,
full review retrieval/sentiment, private KDP adapters, monitoring and commercial
skills are not delivered. MCP includes optional Streamable HTTP; a separate general
REST API is still a target, not an implemented endpoint set.

## Purpose

Aster Fetch is a provider-independent, self-hosted web retrieval service for AI
agents. It retrieves accessible source pages, renders public dynamic content,
and returns structured evidence with provenance and coverage. Agents can bring
a source URL or use an optional discovery adapter to find one. Amazon author
and book intelligence is its first specialization.

Initial uses are reading public pages inaccessible to a client's built-in reader,
discovering dynamic author catalogues, and maintaining international book lists.
Access depends on the target site:
the product does not guarantee success on blocked pages or defeat authentication,
CAPTCHAs, paywalls, or other access controls. Alternative providers and authorized
APIs are explicit retrieval options.

## Architecture and capabilities

| Component | Responsibility |
| --- | --- |
| Core engine | Bounded retrieval, rendering, extraction, source metadata and verification. |
| Search providers | Replaceable independent indexes or metasearch services; honest capability and cost reporting. |
| Site adapters | Amazon and other site-specific parsing, pagination and identity rules. |
| Skills | Portable task workflows, validation rules and output schemas. |
| Intelligence | Comparisons, rankings and source-linked answers. |
| Evidence store | Local immutable observations and reproducible projections now; broader permitted snapshots, trend queries and monitoring later. |
| Evaluation and release | Independent regression checks and controlled deployment of proposed improvements. |

The target interface set is MCP, REST and CLI. Output includes Markdown, plain
text, structured JSON and tabular exports. Core requirements include batch reads,
domain/date filters where providers support them, JavaScript rendering, pagination,
lazy loading, expandable content, tables, images and document discovery. PDF
extraction, semantic reranking, source comparison and focused extraction follow.

Each result identifies the provider, source URL, retrieval time, available
publication/index time, live/cache/index provenance, limits, truncation and errors.
A search executed now does not make its indexed snippets live page evidence.
A successfully loaded page does not establish catalogue completeness.

## Amazon author and book intelligence

Given an author URL or identifier, discover candidate books from the author
storefront, public product pages, search and existing publisher records. Reconcile
work, edition and marketplace listing separately; preserve conflicting evidence.

| Area | Required information where available |
| --- | --- |
| Bibliography | Title, subtitle, authors, language, genre/categories, series, edition, publisher, publication date, page count and dimensions. |
| Identifiers and links | Edition ASIN, validated ISBN-10/ISBN-13, canonical product URL, author URL and official book page. |
| Content | Description with attribution, covers and permitted promotional assets. |
| Formats | Kindle, paperback, hardcover, audiobook and their distinct identifiers. |
| Commerce | Marketplace, price/currency, seller, availability, shipping context and verification time. |
| Reputation | Average stars, rating count, written review count, star distribution, accessible review dates/ratings/links and shared review scope. |
| Analysis | Bestseller/category rank, review themes and sentiment, changes in price, ratings, reviews and availability. |

Do not invent missing fields or treat a missing Kindle ISBN as an error. Review
text, covers, descriptions and historical retention have separate access and
reuse conditions. Internal analysis and public display are distinct.
Do not label imported descriptions as independent reviews or factual verification.

Catalogue discovery must report traversed pages, unique candidates, unresolved
formats, inaccessible pages and the stopping reason. A completeness claim needs
an explicit baseline, such as authorized publisher records, not search results
alone. Temporarily blocked or absent listings must not silently delete books.

## Localized book catalogue

The initial integration target is TheCode.Wiki. Retain its canonical book pages,
existing catalogue, editorial corrections and downloads. Propose catalogue changes
as reviewable diffs before applying website updates.

The implemented pure selector accepts a caller-supplied country and listing
evidence. The future website integration may suggest a marketplace using
approximate country information and must let the reader choose another.
Do not force redirects. A country suggestion is not proof of
delivery eligibility, Kindle account eligibility or available formats. Verify
individual edition listings; never obtain a supposedly verified link by simply
replacing an Amazon hostname. Offer clearly labelled international alternatives
or a local search when a matching listing is unknown. Refresh in background jobs,
not on every visitor request. Affiliate support is optional and marketplace-aware.

## Questions the service should answer

“What is Tony Yustein's most popular book?” must name its measure, marketplace,
time and catalogue coverage. Most rated, most reviewed, highest rated, bestselling,
most downloaded and fastest growing are different questions. A default public
answer can use rating count as a stated proxy and expose alternatives and ties.
It must not convert bestseller rank or ratings into invented sales estimates.

Optional authorized KDP reports can provide sales and Kindle Unlimited engagement.
Authorized website analytics and downloads can add other measures. Keep private
publisher evidence out of public responses and public source control. Historical
answers require comparable observations rather than a single snapshot. Avoid
double-counting shared reviews across formats or marketplaces.

## Skills and commercial direction

The public MCP is self-hostable. Separate skills include Web Reader, Dynamic
Extractor, Amazon Author Intelligence, Global
Bookstore, Review Intelligence, Shopping Intelligence, Academic Research, Website
Monitor, Catalogue Auditor, Author Analytics and a Publisher Suite.

No independent skill package is included in the core development release.
Agensi is a proposed sales channel. Skills declare compatible tools, providers,
costs, limits and output contracts. Hosted plans, subscriptions, bundles and paid
skills remain options. Marketplace
eligibility, revenue shares, prices, licenses and distribution rules require
current verification before publication. There is no approved price list.
