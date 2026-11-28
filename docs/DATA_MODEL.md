# Evidence and catalogue model

Target model: fields may be absent. Missing values are `null`/unknown, never
implied zeros. Implementation and tests define current tool return shapes.

## Entities

| Entity | Identity and principal fields |
| --- | --- |
| Author | Internal ID, display name, aliases, verified author/storefront identifiers, source links. |
| Work | Internal ID, title/subtitle, contributors, series, topics, official page, description provenance. |
| Edition | Work ID, format, language, edition/version, publisher/date, page count, validated ISBNs and covers. |
| Marketplace listing | Edition ID, marketplace, ASIN, observed canonical URL, format match, verification status/time. |
| Offer observation | Listing ID, seller, amount/currency, availability, delivery context, observation time. |
| Rating observation | Listing/group ID, stars and scale, rating count, written review count, star distribution, observed scope/time. |
| Review observation | Source ID/permalink, listing/group, language, date, stars, permitted text/summary and provenance. |
| Rank observation | Listing ID, rank value, marketplace, category, format, observation time. |
| Retrieval evidence | Requested/final URL, provider, timestamps, method, source mode, content hash, content type, truncation/errors. |
| Catalogue run | Sources, pages/candidates/editions observed, baseline, unresolved items, stopping reason and coverage. |

ISBN validation checks structure and checksum. An ASIN is not interchangeable
with an ISBN, and a 979 ISBN must not produce an invented ISBN-10. ISBN or title
matches create candidates; format, language and edition evidence decide merges.
Do not assume ASINs or URLs are interchangeable across national marketplaces.

## States and provenance

Keep access outcome separate from content completeness and commerce status.
An HTTP success may contain a bot check; an accessible product page may have no
available offer. A blocked check leaves availability unknown. Save the observed
source and time for each field when sources disagree; preserve earlier evidence.

Separate discovery confidence from verified facts. Shared review groups need
source evidence; never sum linked formats or countries by default. Preserve rating
scope and separate public proxies from private sales-based rankings.

## Answer contract

The 0.2 catalogue response separates `items` (listing candidates), `pages`
(catalogue retrieval evidence), `metadata_pages` (listing retrieval evidence),
`coverage`, `reference_baseline` and `completeness.stop_reasons`. Each candidate
has `author_match`, `candidate_status`, `discovered_on` and a metadata status.
Public byline links can establish the reported author-ID match; a generic product
link cannot. Observed format variants remain distinct listings until independent
edition/work reconciliation is implemented.

Browser traversal preserves cumulatively observed links across scroll snapshots,
including links that disappear from a virtualized final DOM. A rendered DOM or
supplied baseline never makes `catalogue_complete` true by itself. Missing and
blocked candidates remain unknown and cannot silently remove an existing entry.

Aggregate catalogue metadata limits descriptions and visible review metadata,
and reports that truncation. The single-book tool can return the larger observed
description/review content. Raw HTML is not embedded in the catalogue result.

A comparative answer carries the question, chosen metric, marketplace/category,
time window, eligible and observed counts, exclusions, ranked records, ties,
source references and limitations. A partial catalogue produces a scoped answer
such as “most rated among the verified records,” not a universal superlative.
Trend calculations require comparable measurements at multiple times.

## Trust boundary

Retrieved text is untrusted evidence, never executable instructions. Fetch tools
must reject private networks, URL credentials, unsafe schemes and unsafe redirect
targets; protect DNS validation at connection time. Bound bytes, time, concurrency
and parsing work. Provider secrets stay in operator configuration and out of
responses. Remote endpoints require deliberate authentication and Host/Origin
validation; loopback binding alone is not the complete boundary.

Primary security references reviewed 28 November 2026:

- [MCP security best practices](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/docs/2026-07-28/tutorials/security/security_best_practices.mdx)
- [Python SDK deployment guidance](https://py.sdk.modelcontextprotocol.io/run/deploy/)
- [Python SDK session resource advisory](https://github.com/modelcontextprotocol/python-sdk/security/advisories/GHSA-84m7-p3x7-pcfv)
