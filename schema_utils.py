"""Convert the canonical JSON schemas into the dialects each provider accepts.

The Anthropic path takes the schemas in tools/schemas.py as written. Gemini's
schema validator does not accept union type arrays (``"type": ["string",
"null"]``), so those are rewritten as ``anyOf``, which is standard JSON Schema
and accepted by both. Keeping one canonical schema and converting at the edge
means a field added in schemas.py reaches both providers.
"""

from __future__ import annotations

from copy import deepcopy


def to_standard_json_schema(schema: dict) -> dict:
    """Rewrite union type arrays as anyOf, recursively."""
    node = deepcopy(schema)

    if isinstance(node, dict):
        if isinstance(node.get("type"), list):
            types = node.pop("type")
            rest = {k: v for k, v in node.items() if k not in ("anyOf",)}
            return {"anyOf": [dict(rest, type=t) for t in types]}

        for key in ("properties", "$defs"):
            if key in node and isinstance(node[key], dict):
                node[key] = {k: to_standard_json_schema(v) for k, v in node[key].items()}

        if "items" in node and isinstance(node["items"], dict):
            node["items"] = to_standard_json_schema(node["items"])

        for key in ("anyOf", "oneOf", "allOf"):
            if key in node and isinstance(node[key], list):
                node[key] = [to_standard_json_schema(v) for v in node[key]]

    return node
