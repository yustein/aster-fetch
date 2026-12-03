# Optional Aster Fetch skills

Each folder contains a separately versioned Agent Skill. Use a package ZIP from the downloads below in an Agent Skills-compatible client or follow its command-line workflow.

- [Amazon Offer Check](amazon-offer-check/SKILL.md) checks one exact Amazon offer and its selected variation; version 1.1.0 adds seller-reputation and feedback-coverage auditing with a compatible Aster Fetch backend. The bundled parser reads saved HTML and can use a local Aster Fetch installation for a public HTTP read.
- [Amazon Author Catalogue](amazon-author-catalogue/SKILL.md) audits a dated storefront capture. The offline audit uses Python's standard library.

## Downloads

| Skill | Version | Package | Checksum |
| --- | --- | --- | --- |
| Amazon Offer Check | 1.1.0 | [Download ZIP](https://raw.githubusercontent.com/yustein/aster-fetch/optional-skills/downloads/amazon-offer-check/1.1.0/amazon-offer-check-1.1.0.zip) | [SHA256SUMS](https://raw.githubusercontent.com/yustein/aster-fetch/optional-skills/downloads/amazon-offer-check/1.1.0/SHA256SUMS) |
| Amazon Author Catalogue | 1.0.0 | [Download ZIP](https://github.com/yustein/aster-fetch/releases/download/v0.4.0rc1/amazon-author-catalogue-1.0.0.zip) | [SHA256SUMS](https://github.com/yustein/aster-fetch/releases/download/v0.4.0rc1/SHA256SUMS) |

The Amazon Offer Check 1.1.0 download is a versioned repository package built from
[source commit b927be1](https://github.com/yustein/aster-fetch/commit/b927be1da1edc6ed0ac1c8feecd613b9220694a3).
Its ZIP SHA-256 is `dbebb2f979177a403e4c50f468b2b03ca71d9c5772ff01e4c962afc4f6909a38`.

The bundled seller-feedback auditor runs locally on a saved structured response.
**Live seller-feedback pagination requires a connected Aster Fetch backend that
advertises `amazon_seller_feedback`; public core 0.4.0rc1 alone does not implement
that capability.** Optional skill versions are independent of the core version.

Both packages use the MIT license. For local development, run `python -m pytest -q skills/tests` with pytest and beautifulsoup4 installed.
