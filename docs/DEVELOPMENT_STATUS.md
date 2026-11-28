# Development status

Checkpoint: 28 November 2026. Release line: **0.2.0 development**.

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

- 215 tests pass on both Python 3.11 and Python 3.12 with locked dependencies.
- Ruff passes; source distribution and wheel build successfully.
- A subprocess MCP client initializes, lists all twelve tools and invokes the
  core tools and disabled-browser/invalid-catalogue paths.
- New regression cases cover bounded traversal, attribution, format variants,
  reference coverage, virtualized links, blocked-page exhaustion, parser limits,
  redirect identity mismatches and browser network boundaries.
- Real subprocess lifecycle tests cover detached descendants on normal exit,
  timeout, cancellation, malformed output and output overflow. No default test
  launches Chromium or accesses a live retailer.

## Live integration gate

The optional `scripts/browser_smoke.py` gate exercises real Chromium using only
synthetic page/script responses. Public wrapper and live source checks are recorded
separately after execution; fixture tests do not establish current Amazon access.

The earlier 0.1 native HTTP baseline successfully read `https://example.com` and
`https://thecode.wiki/books/` on a Linux self-hosted workstation running Python
3.14.4. The 0.2 live browser gate is pending at this code checkpoint.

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
