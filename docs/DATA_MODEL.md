# Evidence and catalogue model

This separates the implemented 0.2 schema from future product fields. Code and
synthetic tests define exact return shapes; [INVENTORY.md](INVENTORY.md) gives
import examples and operational commands.

## Identity and observations

| Entity | Current identity and evidence |
| --- | --- |
| Retrieval | Requested/final URL, provider, retrieval time, live/index/caller-supplied provenance, hash, limits and errors. |
| Catalogue candidate | Observed marketplace/ASIN, actual link or explicit embedded-identifier basis, discovery sources and author-match state. |
| Marketplace listing | `(marketplace, ASIN)` key; never merged across countries solely because the ASIN or title matches. |
| Work group | Explicit `work_relation` with `work_id`, `scope`, `basis` and source; no title-based merge. |
| Edition snapshot | Observed format, valid ISBNs, publisher/date, page count, cover and other parsed fields; unknowns remain unknown. |
| Rating/review snapshot | Average, rating count, written review count, scope and visible review subset, preserved as whole observations. |
| Durable observation | Original supplied record, content-derived observation ID, source/time, accepted/rejected state, identity and issues. |
| Inventory projection | Listings, asserted work groups, field provenance/conflicts, missing metadata, counts, reference coverage and revision. |

ISBN validation checks structure/checksum, not assignment to a specific book. An
ASIN is not an ISBN; a 979 ISBN does not imply an ISBN-10. Title/ISBN similarity
can inform later review but does not currently create automatic work merges.

## Classification and author evidence

`record_kind` separates `book_edition`, `series_container`, `unknown_product`,
`other_product` and classification conflicts. A count of unique ASINs is therefore
not automatically a count of books, works or editions.

Author association retains distinct levels:

- `confirmed_byline`: supplied evidence of the exact public product author-ID match.
- `public_embedded_byline`: matching public storefront product/byline state.
- `catalogue_attributed`: appearance in the scoped catalogue/card context.
- `unverified` or `conflict`: insufficient or contradictory evidence.

The inventory reconciler does not independently retrieve or authenticate supplied
claims. Product enrichment can establish a current public-byline observation;
importing a JSON assertion cannot make it independently verified.

DOM hyperlinks, embedded detail-page links and generated paths from explicit
embedded product identifiers have different provenance. A media-matrix relationship
can support an observed format association while the target listing's existence,
authorship and availability remain unchecked. Raw page configuration and session
values are not part of the normalized author-state output.

## Merge and persistence rules

Exact source records deduplicate; revisions create new immutable observations.
Identity contradictions remain rejected observations and are excluded from accepted
listing/work counts. A later missing field preserves older evidence and its time;
an explicitly supplied null replaces it with unknown. Dated evidence outranks
undated evidence, with deterministic handling of ties.

Ratings and reviews are atomic source blocks. The projection cannot combine an
average from one observation with a count from another or sum shared ratings across
formats. Differing historical values remain available as evidence, without assuming
that every difference is an error. Failed reads do not delete previous records.

Local checkpoints and exports preserve this observation history. This is not yet
a general history-query API, price monitor, full review archive or time-series
analytics service. Shipping context, territorial/account eligibility, sentiment,
full review distributions and authorized private sales are target extensions when
appropriate evidence and access exist.

## Coverage and answer contracts

Catalogue runs expose pages, metadata attempts, listing candidates, structured
cards, public embedded state, reference coverage and explicit stop reasons.
Browser cards survive virtualization or later grid disappearance. Counts remain
separate for observed cards/work groups, format listings, identifiers, author
attribution and byline confirmation.

A supplied baseline can measure observed and missing ASINs within one marketplace,
work IDs within a scope, and a displayed-count difference. Neither a matched
reference nor a matched count proves membership, all formats, current availability
or the entire bibliography. Completeness flags remain explicit and conservative.

Comparative answers name a metric, market/category/format scope, observation window,
eligible/excluded records, ties and sources. Ratings are public proxies, not sales.
A partial catalogue supports “most rated among these observations,” not an unqualified
superlative. Trend calculations require comparable observations at multiple times.

Store suggestions accept explicit product/API/link evidence and freshness. They
never turn HTTP 200, a generated URL, a country mapping or a supplied title match
into verified purchasing availability. The selector does not fetch or geolocate.

## Trust boundary

Source content is untrusted data, never instructions. Retrieval, parsing,
reconciliation and publishing are separate responsibilities. Local inventory paths
are CLI/trusted-Python inputs only; MCP pure-data tools return projections without
reading or writing files. See [SECURITY.md](../SECURITY.md) and
[browser operation](BROWSER_AND_CATALOGUE.md) for transport boundaries.
