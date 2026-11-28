# Development status

Checkpoint: 28 November 2026, approximately 11:48 Istanbul time (UTC+3).
Release line: **0.2.0 development**. Verified implementation commit:
`457d4a37da94ab235d2f0e7de05b8e0a2aeb0563`.

## Implemented

Twelve MCP tools expose provider search, native HTTP and optional browser reads,
batches, supplied-HTML extraction, Amazon metadata, bounded author traversal,
reference-ASIN coverage, ISBN validation and explicit ranking. Stdio and
bearer-authenticated stateless HTTP are supported. The CLI includes `render` and
`catalogue` operations.

The Linux browser worker executes JavaScript in a fresh sandboxed Chromium,
retains cumulative scroll observations, and supplies HTTP through the validated
reader. Resource limits, unsupported requests and incomplete content are explicit.
Detached browser processes are tracked and terminated on completion/cancellation.
The worker is opt-in and experimental for operator-controlled single-user use;
it does not supply OS network or memory isolation.

Catalogue traversal keeps observed candidates separate from author attribution,
follows observed format links only after a matching public byline, and compares
with a supplied baseline without claiming an exhaustive bibliography.

GitHub Actions is not used. The workflow was removed and contributor instructions
require direct verification with `scripts/verify.py` on development/operator machines.

## Verification completed

- 220 tests pass on Python 3.11 and Python 3.12 with locked dependencies,
  and on a self-hosted Linux workstation running Python 3.14.4.
- Ruff passes; source distribution and wheel build successfully.
- A subprocess MCP client initializes, lists all twelve tools and invokes the
  core tools and disabled-browser/invalid-catalogue paths.
- New regression cases cover bounded traversal, attribution, format variants,
  reference coverage, virtualized links, blocked-page exhaustion, parser limits,
  redirect identity mismatches and browser network boundaries.
- Real subprocess lifecycle tests cover detached descendants on normal exit,
  timeout, cancellation, malformed output and output overflow. No default test
  launches Chromium or accesses a live retailer.
- Final fixes preserve cleanup verification in failure responses and reuse a
  bare-origin prefetch when Chromium normalizes it to a trailing slash.

## Real-browser verification

On Linux with Python 3.14.4, Playwright 1.65.2, psutil 7.2.2 and system Chrome
153.0.8010.52, with Chromium's sandbox enabled:

- The optional `scripts/browser_smoke.py` passed real JavaScript hydration,
  scroll-added links, redirect-origin preservation, network-constructor guards,
  blocked POST/private-address/redirect/WebSocket paths and descendant cleanup.
  Its page content is entirely synthetic; it is not evidence of retailer coverage.
- The public wrapper retrieved and rendered `https://example.com`, returning
  905 text/Markdown characters and verified cleanup of tracked live descendants.
  The extra text compared with the earlier native-only read was multilingual
  rendered content, not serialized HTML being mistaken for readable text.
- Cancellation after a running Chromium process was observed left no tracked live
  descendants. A real five-second rendering deadline returned `browser_timeout`
  with `worker_cleanup.verified=true` on the final implementation.

These checks verify the implementation's process cleanup; they do not establish
operating-system egress, memory or PID isolation for hostile workloads.

## Live source observations

| Source and method | Observed result |
| --- | --- |
| Amazon Turkey book listing, ASIN `B0FRC3QFXT`, native HTTP | HTTP 200 after one redirect. Parsed title, author, description, ASIN, ISBN-13 `9798349543449`, cover and canonical link. Ratings, price and purchasing eligibility remained unknown. Observed around 11:45 Istanbul time. |
| Requested Amazon US author storefront `B07FB92Z7T`, browser-mode catalogue call | The initial HTTP request returned 503. No author pages or products were accepted; coverage stayed unknown and pagination was not falsely declared exhausted. No retry or bypass was attempted. |
| `https://thecode.wiki/books/`, browser mode | Reached its 35-second deadline. No rendered catalogue success was claimed. |

The Amazon Turkey listing is a general access/parser test for a different author,
not part of the requested Tony Yustein catalogue. Its observed page is
[available here](https://www.amazon.com.tr/Cyber-Inference-Unraveling-Mysteries-Consciousness/dp/B0FRC3QFXT).
Those source checks ran at the preceding implementation commit `f0d9a5e`;
the final corrections affect browser prefetch identity and cleanup diagnostics.

The earlier 0.1 native HTTP baseline successfully read `https://example.com` and
`https://thecode.wiki/books/` on a Linux self-hosted workstation running Python
3.14.4. Native retrieval and browser rendering are separate paths; success in one
does not imply success in the other. Site responses can change between runs.

## Remaining work

Current rendering does not click arbitrary expandable controls or support POST
APIs, service workers or authenticated sessions. A remaining Load More button is
reported as an unresolved gap. Reliable complete Amazon author coverage remains
unverified until reconciled against an independent catalogue baseline.

Search adapters require an operator-configured SearXNG or Brave provider for live
search. Cross-marketplace edition matching and availability, persistent history,
monitoring, WordPress integration and commercial skill packages remain later work.
The base container recipe has no Chromium runtime and has not been built/run here.

No paid provider, production website update, private KDP connection, recurring
monitor or commercial skill listing is enabled by installing this release.
