# Development status

Implementation checkpoint: **28 November 2026, 0.3.0 development line**.
This document describes the checked-in feature scope. It is not a claim that every
feature has passed a live retailer test or that all planned product goals are complete.

## Implemented

The server exposes fourteen MCP tools by default. They cover configured SearXNG,
Brave or Keenable search,
native HTTP retrieval, optional dynamic rendering, batches, supplied-HTML extraction,
Amazon metadata, observed author discovery/traversal, ISBN validation, explicit
ranking, pure inventory reconciliation and pure bookstore recommendations.
Stdio and bearer-authenticated stateless Streamable HTTP are supported.

The optional Linux browser worker uses sandboxed Chromium in a fresh process and
context. An operator selects the default HTTP bridge or native HTTPS through a
bounded DNS-pinned CONNECT proxy. The native author adapter follows observed All
Books navigation, expands a fixed catalogue control, preserves cumulative cards
and parses a whitelisted subset of public embedded catalogue state. It supports
one narrowly validated read-only author-grid POST and stops that expansion on an
explicit denial. It does not solve challenges or import authenticated sessions.

Local inventory import, atomic checkpoints, JSON/CSV exports and resumable metadata
enrichment are implemented. Records keep marketplace/ASIN identity, explicit work
relationships, field provenance, conflicts and distinct author-evidence levels.
A failed refresh cannot silently delete an older book. Catalogue files are managed through the CLI. The MCP reconciler operates on supplied data.

Operators can separately enable a private project store for source observations.
This adds three MCP tools to save, read and delete a note with its source URL and
observation time. Saves support idempotent retries. Deletion requires the stored
revision. Each store belongs to one project and shares its contents with the
clients authorized for that project.

Bookstore recommendations use supplied evidence, country and format preferences,
with stale/unknown/unavailable options labelled. They do not geolocate, crawl missing
stores, establish cross-marketplace equivalence or force a visitor redirect.

## Verification scope

`python scripts/verify.py` runs Ruff, the offline test suite and package builds.
Verification runs directly on development/operator machines; no GitHub Actions
workflow is used. Build dependency installation may contact the configured package
registry when dependencies are not cached.

The tests cover request/DNS/redirect boundaries, budgets, malformed metadata,
identity and author mismatches, unknown values, rating scope, partial catalogue
reporting, cumulative cards, embedded-state sanitization, inventory revision guards,
resume/cancellation behavior, safe export, and recommendation evidence/freshness.
An actual subprocess MCP client initializes, lists the default tools and invokes
representative success and invalid-input paths, including the two pure-data tools.

Real subprocess tests verify cleanup of tracked detached descendants on success,
timeout, cancellation, invalid output and output overflow. They do not require a
live retailer. `scripts/browser_smoke.py` is a separate optional runtime check;
fixture tests do not imply that Chromium is installed or that a live site is accessible.

Current test totals belong in the release verification output, not a permanently
frozen count here. Re-run the local verification command for the exact checkout.
No live personal catalogue, private archive extract or internal host inventory is
included in this repository's evidence fixtures.

## Remaining gaps

Independently verified complete author/edition coverage is still unproven. Site
layouts, availability and access responses can change. Product metadata, review
counts and format availability may remain unknown even when a catalogue card is
visible. Displayed counts and supplied baselines do not settle those questions.

Automatic cross-marketplace matching/checking, geolocation and a deployed website
selector are not implemented. Neither are full review collection/sentiment,
private KDP integration, hosted trend queries, recurring monitoring, signed webhooks,
commercial skill packages or Agensi publication. There is no paid provider or
production website change enabled by installing the package.

The browser remains experimental for operator-controlled single-user deployment;
external OS egress/resource isolation is required for hostile or multi-tenant
workloads. The base container recipe does not install Chromium. Search requires
an operator-configured provider. See [ROADMAP.md](ROADMAP.md) for acceptance gates.
