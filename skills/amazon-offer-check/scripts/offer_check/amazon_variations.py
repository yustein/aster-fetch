"""Selected variants and family membership from Amazon's product-page controls."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from bs4 import Tag

from .identifiers import _asin

_DECODER = json.JSONDecoder()
_FIELDS = re.compile(
    r'^([ \t]*)"(parentAsin|currentAsin|dimensions|dimensionToAsinMap|dimensionValuesDisplayData)"'
    r"[ \t]*:[ \t]*([^\r\n]+)",
    re.M,
)
MAX_VARIATIONS = 100


@dataclass(frozen=True)
class VariationFamily:
    parent_asin: str
    selected_asin: str
    children: dict[str, dict[str, str]]

    def contains(self, asin: str) -> bool:
        return asin == self.parent_asin or asin in self.children


def _fields(script: str) -> dict:
    """Read only the JSON literals for the observed Twister bootstrap fields."""
    matches = list(_FIELDS.finditer(script))
    if not matches:
        return {}
    # The bootstrap also nests copies of fields for subordinate widgets.
    indentation = min(len(match[1]) for match in matches)
    result = {}
    for field in matches:
        indent, key, raw = field.groups()
        if len(indent) != indentation:
            continue
        if key in result or len(raw) > 100_000:
            return {}
        try:
            value, end = _DECODER.raw_decode(raw)
        except (ValueError, RecursionError):
            return {}
        if raw[end:].strip() not in {"", ","}:
            return {}
        result[key] = value
    return result


def _family(fields: dict) -> VariationFamily | None:
    parent, selected = _asin(fields.get("parentAsin")), _asin(fields.get("currentAsin"))
    combinations = fields.get("dimensionToAsinMap")
    if not parent or not selected or not isinstance(combinations, dict):
        return None
    members = dict.fromkeys(
        asin for value in combinations.values() if (asin := _asin(value)) and asin != parent
    )
    if selected not in members:
        return None
    dimensions, rows = fields.get("dimensions"), fields.get("dimensionValuesDisplayData")
    if (
        not isinstance(dimensions, list)
        or not 1 <= len(dimensions) <= 10
        or not all(
            isinstance(k, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,40}", k) for k in dimensions
        )
        or len(set(dimensions)) != len(dimensions)
        or not isinstance(rows, dict)
    ):
        dimensions, rows = [], {}
    children = {}
    for asin in members:
        values = rows.get(asin)
        children[asin] = (
            {
                key: " ".join(value.split())
                for key, value in zip(dimensions, values, strict=True)
                if isinstance(value, str) and 0 < len(value) <= 120 and value.strip()
            }
            if isinstance(values, list) and len(values) == len(dimensions)
            else {}
        )
    return VariationFamily(parent, selected, children)


def variation_family(product: Tag) -> VariationFamily | None:
    """Use only a single consistent variation bootstrap in the main product widget."""
    family = None
    for node in product.select("#twister_feature_div script, #twister script", limit=8):
        script = node.string or ""
        if len(script) > 512_000 or "twister-js-init-dpx-data" not in script:
            continue
        candidate = _family(_fields(script))
        if candidate is None or (family is not None and family != candidate):
            return None
        family = candidate
    return family


def variation_options(family: VariationFamily, market: str) -> list[dict]:
    """Expose observed child links, without treating a choice as an available offer."""
    members = [
        family.selected_asin,
        *(asin for asin in family.children if asin != family.selected_asin),
    ]
    return [
        {
            "asin": asin,
            "url": f"https://www.{market}/dp/{asin}",
            "attributes": family.children[asin],
            "selected": asin == family.selected_asin,
        }
        for asin in members[:MAX_VARIATIONS]
    ]
