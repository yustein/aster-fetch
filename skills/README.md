# Optional Aster Fetch skills

Each folder contains a separately versioned Agent Skill. Use the release ZIP in an Agent Skills-compatible client or follow its command-line workflow.

- [Amazon Offer Check](amazon-offer-check/SKILL.md) checks one exact Amazon offer and its selected variation; version 1.1.0 adds seller-reputation and feedback-coverage auditing with a compatible Aster Fetch backend. The bundled parser reads saved HTML and can use a local Aster Fetch installation for a public HTTP read.
- [Amazon Author Catalogue](amazon-author-catalogue/SKILL.md) audits a dated storefront capture. The offline audit uses Python's standard library.

Both packages use the MIT license. For local development, run `python -m pytest -q skills/tests` with pytest and beautifulsoup4 installed.
