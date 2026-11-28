# Browser rendering and author catalogue traversal

This describes the current 0.2 development implementation. Browser execution is
optional and experimental. It does not guarantee access to a site, a complete
author bibliography, or purchasing availability.

## Enable a supported runtime

Browser execution requires Linux, Python 3.11+, the `browser` extra, and a
sandbox-capable Chromium runtime. Native HTTP retrieval and pure parsing do not
require Playwright and can be used on other supported Python platforms.

```bash
uv sync --frozen --extra browser
uv run --frozen playwright install chromium
export ASTER_SEARCH_BROWSER_ENABLED=1
uv run --frozen aster-search render https://example.com --max-scrolls 4
```

An operator may set `ASTER_SEARCH_BROWSER_EXECUTABLE` to an absolute path to an
existing Chrome/Chromium executable. It is never a tool argument. Capability
checks do not launch Chromium: `runtime_verified=false` means the subsequent
render, not the configuration report, is the actual runtime test.

The worker keeps the Chromium sandbox enabled and uses a fresh context. It does
not import browser profiles, operator login cookies, provider keys or ambient
proxy variables. Linux child-subreaper tracking and PID identities cover detached
browser descendants. Completion and failure responses report cleanup verification;
an unavailable or failed verification is not reported as successful termination.

## Choose transport as an operator

Set `ASTER_SEARCH_BROWSER_TRANSPORT` in the server/CLI environment. There is no
MCP argument for arbitrary proxies, executable paths, scripts or transport changes.

| Transport | Network behavior | Limits and tradeoffs |
| --- | --- | --- |
| `bridge` (default) | The Python reader validates and pins each public destination. It fetches the initial document with validated redirects, then fulfills browser requests from the observed final URL. | GET/HEAD only. Later resource redirects are denied. No browser cookie exchange is forwarded through the reader. Some applications will not hydrate. |
| `native` | Chromium uses its normal HTTPS/TLS stack through a private, ephemeral HTTPS CONNECT proxy. The proxy validates all resolved addresses and connects to a pinned public IP on port 443. | HTTPS only. Fresh ephemeral cookies are permitted. Wire-byte, connection, idle and overall budgets apply. The proxy does not decrypt TLS or inspect methods/paths. |

The native browser routing policy permits GET/HEAD plus one narrowly validated
public author-grid read operation when the author profile is selected. It denies
other POSTs, subframe/popup documents, WebSockets, service workers and downloads;
images, media and fonts are omitted. The fixed POST uses Playwright's API request
transport through the same proxy, with zero redirects and no retries; ordinary
document GETs use Chromium TLS.

Redirects in native mode remain inside the configured proxy host policy when one
is supplied. Final author, marketplace or listing identity is checked separately.
A CONNECT proxy cannot enforce each redirect's URL path or semantic identity
inside TLS. It is not a universal access-control or website-unblocking service.

The proxy bounds encrypted bytes, not decompressed renderer memory. Application
routing and Chromium's sandbox do not provide OS-level egress, memory or PID
isolation. Use externally enforced network/resource controls before admitting
hostile content or untrusted tenants.

## Fixed Amazon author profile

The CLI uses `render --profile amazon_author`; MCP uses
`render_page(interaction_profile="amazon_author")`. Both require operator-selected
native transport. Set `AUTHOR_URL` to an actual observed public storefront URL:

```bash
export ASTER_SEARCH_BROWSER_TRANSPORT=native
uv run --frozen aster-search render "$AUTHOR_URL" \
  --profile amazon_author --wait-ms 5000 --timeout 900 \
  --max-actions 40 --max-chars 100000 > author-result.json
```

The fixed adapter captures product-grid cards before settling, selects an observed
same-author/same-market All Books link, and uses only a unique visible catalogue
Show more/Load more button. It scrolls the control into view, checks actionability
without clicking, then sends one real click within a shared 15-second budget.
It waits up to eight seconds for card growth. A click exception is observed once
for resulting growth; the uncertain click is never blindly redispatched.

The page's author-grid POST must match the fixed origin, endpoint, widget and
requested author context. It cannot carry an arbitrary caller-supplied payload.
Pagination supports both initial `ASINList` batches and later bounded
`authorSearch` page requests through the same fixed `/juvec` read operation.
The search branch permits only the observed catalogue fields, empty keywords and
bounded page/page-size values; it does not enable arbitrary searches or endpoints.
An explicit access denial, including an HTTP-200 challenge page, stops further
catalogue read requests. No challenge solver, stealth setting, credential import
or automatic transport fallback is provided.

Cards accumulate across snapshots, including virtualized cards that later leave
the DOM. Output includes primary ASINs, observed product/format links, titles,
covers, displayed count evidence and interaction stages. Denials, a disappearing
grid, uncertain clicks, no growth and exhausted budgets retain previous cards
and have separate stop reasons. Matching a displayed count does not prove that
all published works or editions have been found.

The native profile also parses a bounded, whitelisted subset of initial public
embedded storefront state. It checks the author and marketplace before accepting
products, ASIN lists or media-matrix relationships. It does not evaluate arbitrary
scripts or export raw configuration/session values. An embedded identifier is
labelled as such; it is not equivalent to a clicked or verified product listing.

### Listed ASINs and rendered All Books cards

The native author profile includes `author_catalogue.allbooks_identifiers`.
Its ordered `listed_primary_asins` come from the All Books grid's explicit
`ASINList`. The separate `requested_asins` track IDs selected for product detail
batches. The reader uses the initial embedded grid and successful, identity-matched
responses to the two supported pagination operations. Each list deduplicates
repeated ASINs and gives their first observed source. Order reflects when the reader
observed the IDs. `responses_omitted` and `identifier_limit_hit` expose collection
limits. Raw request/response bodies and session fields are omitted.

A listed ID can appear as a link inside another All Books card. Inspect
`observed_as_card_primary` and `linked_from_other_allbooks_cards` to distinguish
the two observations. Only rendered primary cards contribute to
`observed_allbooks_card_count`. Product detail and media-matrix IDs outside the
explicit lists never increase the listed count. `crawl_author_catalogue` returns
these observations per page in `author_profile_observations`, including IDs
observed before a denial. Retain the retrieval timestamp and status with the
evidence. The counts describe the observed storefront, marketplace and retrieval time.

## Bounds and evidence

| Setting | Generic rendering | Author profile |
| --- | --- | --- |
| Default overall deadline | 35 seconds | 900 seconds |
| Maximum overall deadline | 60 seconds | 1,200 seconds |
| Settling input | 100–2,000 ms; default 500 | 100–8,000 ms; initial settle at least 5,000 |
| Scroll input ceiling | 10 | 100 accepted; fixed adapter is governed by action budget |
| Catalogue actions | None | Up to 40; includes observed All Books navigation |
| Cumulative structured cards | Not captured | Up to 1,000, with a separate output-size cap |

Request, connection, DOM, output and cumulative-link budgets apply in addition.
Inspect `traversal`, `author_catalogue`, `author_state`, `limits_hit`,
`worker_cleanup`, `status` and `completeness`. A usable `status=ok` page may still
be partial. Stable scrolling is an observation, not a completeness test.

## Catalogue traversal and persistence

`crawl_author_catalogue` follows observed same-author pagination and can fetch
listing metadata. HTTP is the default. Its browser mode selects the fixed author
profile, so native transport must be configured. Defaults are five pages, 100 listing candidates and 120 seconds in HTTP mode
or 900 seconds in browser mode. Ceilings are 20 pages, 1,000 candidates, and
600 seconds in HTTP mode or 1,200 seconds in browser mode. Each browser author
page and its native proxy receive a timeout within the remaining overall budget.
Metadata shares the overall deadline and keeps its existing per-page limit.

```bash
uv run --frozen aster-search catalogue "$AUTHOR_URL" \
  --mode browser --max-books 100 --timeout 900 \
  --checkpoint /absolute/data/catalogue.json
```

Recommendations and other incidental links remain unverified candidates. A
matching public product byline establishes the reported author-ID match; embedded
byline evidence and catalogue attribution retain separate evidence levels.
Observed format relationships can group records, but no title-based edition
merge or cross-country URL substitution is performed.

Use repeated CLI `--expected-asin` values or MCP `expected_asins` to measure a
supplied reference list. Missing or blocked observations remain unknown and must
not delete older inventory evidence. Durable import/export and resumable product
enrichment are described in [INVENTORY.md](INVENTORY.md).

## Verification and references

Run `uv run --frozen python scripts/verify.py` after installing the `dev` extra.
GitHub Actions is not used. Fixture/protocol tests are offline; a live browser
check is a separate observation and never evidence of universal retailer access.

Official implementation references:

- [Playwright actionability and trial actions](https://playwright.dev/python/docs/actionability)
- [Locator click and scroll controls](https://playwright.dev/python/docs/api/class-locator)
- [Page routing and redirect behavior](https://playwright.dev/python/docs/api/class-page#page-route)
- [Route fetch redirect controls](https://playwright.dev/python/docs/api/class-route#route-fetch)
- [Browser installation](https://playwright.dev/python/docs/browsers)
