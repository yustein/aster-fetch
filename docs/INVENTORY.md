# Inventory, enrichment and store suggestions

These local workflows are implemented in the 0.2 development line. They preserve
evidence; they do not certify the truth, completeness or publication rights of
supplied records. Keep private records and generated catalogues outside source
control. The examples below contain synthetic identifiers only.

## Import and reconcile

The CLI accepts a JSON observation array or an Aster author-render/catalogue
result. `--kind author-result` uses the fixed conversion pipeline, which checks
source author/marketplace consistency and retains observed evidence classes.

```bash
aster-search inventory import /absolute/data/catalogue.json \
  --input /absolute/data/author-result.json --kind author-result
aster-search inventory import /absolute/data/catalogue.json \
  --input /absolute/data/observations.json --kind observations \
  --baseline /absolute/data/reference.json
```

A minimal observation can look like this; the date, ASIN and title are examples,
not a real product assertion:

```json
{
  "record_kind": "book_edition",
  "source_url": "https://www.amazon.com/dp/B0TEST0001",
  "observed_at": "2026-01-02T03:04:05Z",
  "work": {"title": "Synthetic example"},
  "edition": {"asin": "B0TEST0001", "format": "Paperback"},
  "listing": {
    "marketplace": "amazon.com",
    "canonical_url": "https://www.amazon.com/dp/B0TEST0001"
  },
  "work_relation": {
    "work_id": "example-work",
    "scope": "example-publisher",
    "basis": "publisher_record",
    "source_url": "https://example.com/catalogue"
  }
}
```

Wrap observations in a JSON array for `--kind observations`. Omit a work relation
when no explicit evidence supports it. A title match alone never merges editions.
The MCP `reconcile_book_records` tool accepts 1–500 records and an optional
baseline, returns projections/counts/conflicts, and performs no network or disk
operation. The CLI can merge into an existing checkpoint and retain history.

Listings use `(marketplace, ASIN)` identity. Work groups use explicit scoped
relationships. Series containers, other products, unclassified identifiers and
classification conflicts remain separate from book-edition counts. Exact duplicate
observations are idempotent; changed fields, timestamps or sources create new
observations. Missing later entries do not delete old records.

The newest explicitly supplied field wins with provenance; absent fields retain
earlier evidence, while an explicitly supplied null means unknown. Dated records
outrank undated records. Rating blocks and visible review arrays are whole
observations, preventing mixtures of old averages and new counts or sums across
formats. Earlier differing values remain in observation history/conflicts.

An optional baseline can contain `marketplace`, `expected_asins`,
`expected_work_ids`, `work_scope` and `displayed_title_count`, with source/date
metadata. ASIN coverage requires an explicit marketplace; work coverage requires
a scope. A displayed count comparison requires both. Matching a reference or a
count never sets `catalogue_complete_verified` or `all_formats_verified` true.

## Durable checkpoints and exports

Checkpoints contain immutable source observations, listing/work projections,
coverage and a content-derived revision. Saves use a lock, expected-revision
guard, atomic replacement and filesystem synchronization. Integrity or concurrent
write failures are reported; no automatic stale-lock removal is performed.
The current cap is 50,000 observations and a 128 MiB checkpoint.

```bash
aster-search inventory export /absolute/data/catalogue.json \
  --export-directory /absolute/data/export
```

Export writes `catalogue.json`, `catalogue_listings.csv`, `catalogue_works.csv`,
`catalogue_observations.csv` and `catalogue_manifest.json`. The manifest is written
last and carries the revision, hashes and byte counts so consumers can detect an
interrupted multi-file export. Reusing the directory replaces those export files.
CSV blanks mean unknown, not zero; formula-leading strings are escaped while JSON
preserves source values. Export does not publish to a website or external store.

## Resumable metadata enrichment

```bash
aster-search enrich /absolute/data/catalogue.json \
  --author-id B0AUTH0001 --mode browser --max-items 20 --timeout 600
```

Replace the example author ID with the identifier that should appear in public
product bylines. Browser mode requires the enabled Linux worker; transport remains
operator-selected. The internal Amazon product content profile captures fixed
title/byline/details/description/review regions with a bounded DOM serializer.

Enrichment visits eligible book editions with canonical product URLs, checks final
ASIN/marketplace identity, and can confirm the exact requested author from a public
byline. It does not claim that an ISBN-shaped value, URL, or name proves authorship.
It preserves established work relations and earlier fields when retrieval fails
or new scalar metadata is missing. Each accepted observation is atomically saved
before the next listing.

Use repeatable `--listing marketplace:ASIN` to enrich selected book listings in
the specified order. The key must already exist with a matching product URL in
the checkpoint. The same ASIN in another marketplace is a separate listing.
Resume rules still apply within the selection, and `--refresh` only reopens the
selected listings when a selection is supplied. An invalid selection fails
before fetching any listings.

Defaults are 50 items, 600 seconds overall and a half-second delay between items.
Set `--delay-seconds` up to 30 to pace requests for the source.
The CLI permits up to 1,000 items and 3,600 seconds. A sibling
`<checkpoint>.enrichment-attempts.jsonl` journal records bounded, sanitized attempt
metadata. Resume skips previous successes, partial successes, failures, denials
and interrupted attempts. `--refresh` makes previously attempted listings eligible
again; it is an explicit new run, not an automatic retry loop.

An explicit authentication/automation denial or HTTP 429 stops the batch. Remaining
listings are retained for a later authorized run. Cancellation preserves previously
committed observations. Journal/capacity limits stop work rather than truncating
history. Summary counts distinguish saved, successful, partial, blocked, failed,
remaining and previously skipped attempts. The filesystem API is CLI/trusted-local
only and is not exposed as an MCP file-writing tool.

## Store recommendation inputs

`recommend_bookstores` is a pure selector. It does not geolocate, fetch, prove
cross-marketplace book equivalence, discover missing stores or redirect visitors.
Supply observations for the same intended book plus an optional country and
format preference. An explicit reader choice should override inferred country.

Each eligible observation needs a matching ASIN, marketplace, actual product URL,
availability state, aware observation timestamp and evidence. For example:

```json
{
  "asin": "B0TEST0001",
  "marketplace": "amazon.com",
  "canonical_url": "https://www.amazon.com/dp/B0TEST0001",
  "format": "Paperback",
  "availability": "unknown",
  "observed_at": "2026-01-02T03:04:05Z",
  "evidence": {
    "kind": "product_page",
    "source_url": "https://www.amazon.com/dp/B0TEST0001",
    "observed_asin": "B0TEST0001",
    "listing_exists": true
  }
}
```

This dated synthetic example will become stale; use the actual observation time
in real inputs. `product_page` or compatible `official_api` evidence can support
existence. `published_listing_link` proves only that a link was published and
remains an unverified option. Official-API evidence is accepted as supplied data;
the project does not currently connect to that API on the caller's behalf.

Only fresh, verified existing listings that are not explicitly unavailable are
suggested. Within that set, country match precedes format preference. Freshness
defaults to 24 hours and is configurable. Stale, unavailable and unverified options
remain labelled; unknown stock on an observed listing stays unknown. Every option
keeps `purchase_guaranteed=false`. Contradictory or hostname-swapped evidence is
excluded. The caller must provide the required evidence block even when using
inventory snapshots; an inventory record alone is not a live store verification.
