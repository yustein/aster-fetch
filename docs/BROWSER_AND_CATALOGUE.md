# Browser rendering and author catalogue traversal

The 0.2 development line adds an optional browser worker and bounded traversal.
It does not claim universal access or an exhaustive author bibliography.

## Installation and execution

Native HTTP and pure parsing still work without Playwright. Browser execution
currently requires a Linux host, Python 3.11+, the `browser` dependency extra,
and a sandbox-capable Chromium runtime. Windows can use the native HTTP features;
run the browser component on a supported Linux host for this version.

```bash
uv sync --frozen --extra browser
uv run --frozen playwright install chromium
export ASTER_SEARCH_BROWSER_ENABLED=1
uv run --frozen aster-search render https://example.com --max-scrolls 4
```

For an already installed Chrome/Chromium, the operator can set an absolute
`ASTER_SEARCH_BROWSER_EXECUTABLE` path instead of installing Playwright's browser.
`capabilities` reports package/configuration checks; `runtime_verified=false`
means it has not launched a browser merely to answer that capabilities query.
The actual render result is the runtime check.

The worker uses a fresh process and browser context. Its Linux lifecycle control
tracks detached browser children, closes them on completion/cancellation and
uses a bounded forced-shutdown fallback when necessary. It does not reuse the
operator's browser profile, login cookies, provider tokens or proxy environment.
It keeps the Chromium sandbox enabled. Install the runtime's normal prerequisites
instead of weakening the sandbox when startup fails.

## Rendering contract

The initial document is fetched with the native public-address policy and
validated redirects, then Chromium renders the observed final URL. HTTP requests
are fulfilled through the Python reader, which connects to validated IPs while
preserving TLS verification. Later resource redirects are denied: Playwright
does not promise a second route-handler invocation for each redirect hop.

The worker restricts non-GET/HEAD requests, sockets, service workers, downloads
and popups. It does not click arbitrary controls, import credentials or solve
challenges. A site that relies on a POST API or an unsupported interactive
selector can remain incomplete. A blocked HTTP response is recorded as a denial;
browser rendering is not automatically attempted after that denial.

Defaults are four scroll attempts, 500 milliseconds of settling time and a
35-second overall deadline. Configurable ceilings are ten scrolls, two seconds
per settling interval and a 60-second deadline. Per-render resource budgets
also bound request count, concurrent downloads, total bytes and DOM size; the
current values are returned by `capabilities.browser.limits`.

The result retains the source/final URL, retrieval timestamp, live status,
content hashes, warnings and a traversal report. `status=ok` means usable content
was obtained; `completeness=partial` and `traversal.limits_hit` can still report
limits. A stable scroll height does not prove that hidden tabs, API results or
other editions have all loaded.

Request interception and browser settings are not operating-system network or
memory isolation. This experimental mode is intended for an operator-controlled
single-user deployment. Supply external egress and resource controls before
offering browser execution to untrusted tenants or hostile workloads.

## Catalogue traversal

`crawl_author_catalogue` accepts an Amazon author URL and an explicit `http` or
`browser` mode. It follows observed pagination tied to the same author and
marketplace, deduplicates listings, and records page evidence and stop reasons.
Optional metadata retrieval inspects only observed product links, using the
same selected mode and bounded budgets.

```bash
uv run --frozen aster-search catalogue \
  https://www.amazon.com/stores/-/author/B07FB92Z7T \
  --mode browser --max-pages 5 --max-books 100 --metadata
```

An author page may contain recommendations. Therefore a discovered product link
is a candidate, not automatic proof of authorship. Product byline evidence is
needed to confirm the author association. Format variants must come from actual
observed format links; no ASIN is created by guessing or modifying an identifier.
Cross-marketplace matching and verified purchasing availability remain later work.

Use `expected_asins` in MCP, or repeated `--expected-asin` CLI arguments, to compare
with a supplied baseline. The report distinguishes observed reference entries,
confirmed author matches and missing entries. This measures coverage of the
supplied list, not every work the author has ever published. Even an exhausted
observed queue remains an incomplete bibliography claim until independently
reconciled.

## Verification without GitHub Actions

```bash
uv sync --frozen --extra dev
uv run --frozen python scripts/verify.py
```

The regular suite uses synthetic inputs and mocked network/process boundaries.
Live browser and Amazon access checks are separate and recorded in
[development status](DEVELOPMENT_STATUS.md). A fixture pass does not establish
current retailer access, real catalogue coverage or purchasing availability.

## Implementation references

- [Playwright network routing](https://playwright.dev/python/docs/network)
- [Playwright page route and redirect behavior](https://playwright.dev/python/docs/api/class-page#page-route)
- [Playwright browser contexts and service workers](https://playwright.dev/python/docs/api/class-browsercontext)
- [Playwright browser installation and system channels](https://playwright.dev/python/docs/browsers)
