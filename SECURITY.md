# Security and deployment boundaries

## Supported development release

0.2.x is an early development series. It is not a hardened multi-tenant hosted
service. The MCP SDK dependency requires patched 1.30.0 or newer in the 1.x line.
HTTP is stateless to avoid accumulating per-client sessions.

## Protections

- Public retrieval rejects private, loopback, link-local and special addresses,
  mixed private/public DNS responses, URL credentials and unsupported schemes.
- Each connection uses a validated IP with the original Host/TLS SNI. Redirects
  are validated again; provider requests do not follow redirects.
- Time, redirect, output and compressed/decompressed byte limits bound a request.
- HTTP transport requires a dedicated bearer token and applies Host/Origin
  validation. Stdio inherits the local process's trust boundary.
- Provider credentials never become page request credentials. Arbitrary headers,
  cookies, filesystem paths and private-target overrides are not MCP arguments.
- Supplied HTML is parsed as data and JavaScript is not executed.
- Pages returned to an agent are labeled untrusted. They can still contain prompt
  injection; the caller must separate source text from its own instructions.

## Optional browser execution

Browser rendering is experimental and disabled by default. It is intended for an
operator-controlled single-user deployment. A fresh worker process and browser
context execute public page JavaScript; this is a different trust boundary from
the pure supplied-HTML parser. The Chromium sandbox must remain enabled.

HTTP bytes are supplied through the validated, DNS-pinned Python reader. The
initial page's redirects are validated before navigation. Later redirect responses
are denied rather than handed to Chromium to follow without another route check.
Service workers, sockets, non-read requests, downloads and popups are restricted.
The worker does not inherit provider tokens or existing browser cookies.

Application routing, a rejecting proxy and Chromium settings are defense in depth,
not a claim of operating-system egress isolation or immunity to browser exploits.
Use external network and resource isolation before exposing browser rendering to
untrusted tenants or hostile workloads. Do not disable the Chromium sandbox to
make a failing installation appear functional. See
[browser operation](docs/BROWSER_AND_CATALOGUE.md) for limitations and controls.

## Operator responsibilities and limitations

Run in a dedicated container or unprivileged account. Restrict outbound traffic
with a firewall/proxy as defense in depth. Requests sent to public destinations can
still disclose the requesting server's public IP and user-supplied URL/query.
The service does not assess whether a site permits each requested use.

Use TLS before sending tokens over a network, and configure request-rate and
concurrency limits at the gateway. The application does not provide multi-tenant
accounts, billing, token rotation, OAuth enrollment or an audit database. A token
holder can use the available retrieval tools within their per-request limits.

Search may reach an internal SearXNG service only when the operator explicitly
lists its exact origin. Never include metadata endpoints or unrelated private
services in this list. There is no analogous override for public page retrieval.

URLs and extracted content may be sensitive. The application does not persist
content by default, but callers and infrastructure may log it. Keep secrets out
of URLs, examples, telemetry, bug reports and public fixtures.

Do not publish another user's private data or full review collections as test
fixtures. Review-reuse rights and API terms are separate from technical access.
Stop on login/CAPTCHA blocks; no challenge-solving or stealth path is supplied.

## Reporting

For a suspected vulnerability, use GitHub's private vulnerability reporting if
enabled. Do not put exploit details, credentials or private data in a public issue.
Until a private reporting channel is available, open a minimal issue requesting
a private contact without disclosing the vulnerability itself.
