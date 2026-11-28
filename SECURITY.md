# Security and deployment boundaries

## Supported development release

0.2.x is an early development series for operator-controlled use, not a hardened
multi-tenant hosted service. The MCP dependency is constrained to the patched
1.30-or-newer 1.x line. HTTP is stateless; installing the package does not deploy
a public service, OAuth enrollment or tenant accounts.

## Public HTTP retrieval and pure-data tools

Native HTTP retrieval rejects private, loopback, link-local and special addresses,
mixed private/public DNS answers, URL credentials and unsupported schemes/ports.
Connections use validated pinned IPs with the original Host/TLS hostname. Redirects
are validated again; search-provider requests do not follow redirects. Deadlines,
redirect limits and wire/decompressed-body caps bound native reads.

Provider credentials are sent only to their configured provider. A private SearXNG
service requires an explicit trusted origin in operator configuration; this never
opens a private-target override in the general page reader. Do not trust unrelated
private services or metadata endpoints as search origins.

Supplied HTML parsing, inventory reconciliation and store recommendations do not
execute supplied scripts or retrieve URLs. Their inputs remain unverified claims.
Parsed text returned to an agent can still contain prompt injection: source content
must stay separate from the caller's instructions and authorization decisions.

## Optional browser execution

Browser rendering is disabled by default and requires Linux, a sandbox-capable
Chromium and optional dependencies. A fresh process/context executes public page
JavaScript. The Chromium sandbox stays enabled. No operator browser profile,
persistent login cookies, provider token or ambient proxy environment is imported.

The operator chooses one transport:

- **Bridge:** the validated Python reader supplies HTTP bytes. Initial redirects
  are checked before navigation; later resource redirects are denied. GET/HEAD only.
- **Native:** Chromium uses normal end-to-end HTTPS through an ephemeral loopback
  CONNECT proxy. Every tunnel resolves and validates public addresses, pins the
  numeric destination, verifies the connected peer and is confined to port 443.
  Connection, encrypted-byte, idle and wall-time budgets apply. Fresh context cookies
  are allowed; arbitrary caller cookies and upstream proxies are not arguments.

Native browser routing allows GET/HEAD and, only for the fixed author profile,
one narrowly validated public author-grid read operation. Other methods, WebSockets,
service workers, subframe/popup documents and downloads are restricted. The fixed
POST uses the same proxy via Playwright's API request transport, with zero redirects
and retries. Explicit access-denial responses stop further author-grid reads.

The CONNECT proxy does not decrypt TLS. It cannot inspect methods, page payloads,
redirect paths or cookies; browser policy supplies those additional restrictions.
When a host policy is configured, tunnels stay within it, including approved asset
hosts. Final author, marketplace and product identity checks are separate from
per-hop host confinement. Generic public browsing is not confined to one website.

Wire-byte caps do not bound decompressed DOM/JavaScript memory. Routing, browser
settings and Chromium's sandbox do not provide OS-level egress, memory or PID
isolation and cannot guarantee immunity to browser exploits. Use externally enforced
network and resource isolation before admitting hostile content or untrusted tenants.
Do not disable the sandbox to make a failing runtime appear functional.

The worker tracks detached descendants by PID/creation identity with a Linux child
subreaper and a bounded shutdown fallback. Results expose `worker_cleanup`; unknown
or failed verification must not be read as confirmed termination. This lifecycle
check is not a claim of general OS resource isolation.

## API and filesystem boundaries

HTTP requires a dedicated bearer token of at least 32 bytes, including localhost,
and applies Host/Origin validation. Use TLS before transmitting the token over a
network; configure explicit allowed hosts/origins and gateway rate/concurrency
limits. No wildcard-origin deployment is required or recommended. Stdio inherits
the local process trust boundary.

MCP arguments do not accept arbitrary filesystem paths, executable paths, scripts,
request headers, login credentials or private-network bypass settings. Local
inventory import/export/enrichment are explicitly invoked CLI/trusted-Python
operations. Checkpoints retain source observations, conflicts and timestamps;
attempt journals retain sanitized diagnostic metadata. They are not encrypted by
the application. Protect these files with the operator's filesystem controls.

Checkpoint locks, revision guards and atomic writes prevent ordinary concurrent
updates from silently overwriting each other. They do not authorize untrusted
users to select arbitrary output paths. No stale lock is automatically removed.
Export manifests permit detection of interrupted multi-file output; CSV formula
prefixes are escaped while JSON preserves original values.

## Operator responsibilities

Run under a dedicated unprivileged account or appropriately isolated container.
The base image supplies HTTP retrieval and does not install Chromium. Configure
runtime prerequisites normally and keep dependencies/browser builds maintained.

Requests disclose the requesting server's public IP and the requested URL/query
to the destination. URLs and extracted content can be sensitive. Retrieval does
not automatically persist page content, but explicitly requested inventories,
callers and infrastructure can retain it. Keep secrets and personal data out of
URLs, public examples, diagnostics and source fixtures.

There is no hosted billing, token rotation, recurring scheduler or private KDP
connection in this release. Technical access does not establish reuse rights for
descriptions, covers or reviews. Login/CAPTCHA denials are stop conditions; no
challenge solving or stealth access path is supplied.

## Reporting

Use GitHub private vulnerability reporting when available. Otherwise request a
private contact in a minimal issue without publishing exploit details, credentials
or private records. See [browser operation](docs/BROWSER_AND_CATALOGUE.md) for
runtime controls and [inventory operation](docs/INVENTORY.md) for persistence.
