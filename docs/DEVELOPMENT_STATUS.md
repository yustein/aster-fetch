# Development status

Checkpoint: 28 November 2026. Release line: **0.1.0 development foundation**.

## Implemented

Ten MCP tools expose provider search, direct HTTP reads, batches, supplied-HTML
extraction, Amazon metadata and loaded-link discovery, ISBN validation and explicit
ranking. Both stdio and bearer-authenticated stateless HTTP are implemented.
The project includes source, synthetic fixtures, tests, a locked dependency set,
CLI, container recipe, security guidance and a Python 3.11/3.12 CI workflow.

## Verification completed

- 144 offline tests pass with the committed dependency set on both Python 3.11
  and Python 3.12.
- Ruff passes, and both source distribution and wheel build successfully.
- An actual subprocess MCP client initializes, lists all ten tools and calls the
  ISBN, fetch, search and batch-validation paths.
- HTTP tests check bearer authentication, duplicate headers, unexpected Host and
  Origin values, body limits and stateless initialization.
- Independent review found and corrected IPv6 site-local access, challenge false
  positives, localized rating parsing and contradictory book-identity handling.

## Integration status

Live native retrieval passed on a Linux self-hosted workstation running Python
3.14.4, using implementation commit `50e1526ebfd53077005cc068d66c6f0548a11dfe`.
At approximately 08:12 UTC on 28 November 2026:

| Source | Result |
| --- | --- |
| `https://example.com` | HTTP 200, live content, title and 156 Markdown characters. |
| `https://thecode.wiki/books/` | HTTP 200, live content, title and 2,210 extracted characters; requested 1,500-character cap correctly reported truncation and partial content. |

Search adapters have mocked protocol coverage but need an operator-configured
SearXNG or Brave account for live search. No claim of successful Amazon access or
complete author discovery follows from fixture or general-page tests.

Container files are supplied; a container build/run has not yet been verified.
The hosted CI workflow did not reach its test steps. Local verification above is
reported separately; it is not presented as a passing GitHub-hosted run.

## Next milestone

Implement an isolated dynamic-rendering worker with request controls, explicit
pagination/infinite-scroll termination and completeness reporting. Test against
an author catalogue baseline before promising exhaustive extraction. Then add
marketplace/edition reconciliation and portable author-analysis workflows.

No paid provider, production website update, private KDP connection, recurring
monitor or commercial skill listing is enabled by installing this release.
