"""Guardrails and the auto-quote / escalate decision.

Two things matter here:

1. The rules are code, not prompt text. A prompt can be argued out of a rule by
   a persuasive inbound message; an ``if`` cannot.
2. The guardrail re-runs lane coverage and landed cost itself instead of
   trusting the tool results the model reported. The model chooses which tools
   to call; it does not get to report what they returned.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "tools"))
import core  # noqa: E402

import config  # noqa: E402

AUTO_QUOTE = "auto_quote"
ESCALATE = "escalate"


def _value(extraction: dict, name: str):
    return (extraction.get("fields", {}).get(name) or {}).get("value")


def _confidence(extraction: dict, name: str) -> float:
    conf = (extraction.get("fields", {}).get(name) or {}).get("confidence")
    return float(conf) if isinstance(conf, (int, float)) else 0.0


def triage(extraction: dict) -> dict:
    """Decide whether this request can be auto-quoted, and price it if so."""
    reasons: list[str] = []

    if not extraction.get("is_quote_request", False):
        return {
            "decision": ESCALATE,
            "reasons": ["not_a_quote_request"],
            "coverage": None,
            "quote": None,
        }

    # Rule: every required field must be present and confidently extracted.
    for name in config.REQUIRED_FIELDS:
        if _value(extraction, name) in (None, ""):
            reasons.append(f"missing_field:{name}")
        elif _confidence(extraction, name) < config.CONFIDENCE_FLOOR:
            reasons.append(f"low_confidence:{name}")

    # Rule: we only auto-quote lanes we actually serve, on places we can resolve.
    origin, destination = _value(extraction, "origin"), _value(extraction, "destination")
    coverage = None
    if origin and destination:
        coverage = core.check_lane_coverage(str(origin), str(destination))
        if not coverage["covered"]:
            reasons.append(f"lane:{coverage['reason']}")
    else:
        reasons.append("lane:origin_or_destination_missing")

    # Rule: high-value shipments always get a human, however confident we are.
    value_usd = _value(extraction, "declared_value_usd")
    if isinstance(value_usd, (int, float)) and value_usd > config.AUTO_QUOTE_VALUE_CEILING_USD:
        reasons.append("value_above_ceiling")

    if reasons:
        return {"decision": ESCALATE, "reasons": reasons, "coverage": coverage, "quote": None}

    # Clean request on a served lane - price it ourselves rather than trusting
    # whatever the model said its tool calls returned.
    hs_code = _value(extraction, "hs_code_guess")
    dest_country = coverage["destination"]["country"]
    duty_rate = 0.0
    duty_basis = "no_hs_code_defaulted_to_zero"
    if hs_code:
        try:
            duty = core.lookup_duty_rate(str(hs_code), dest_country)
            if duty["found"]:
                duty_rate = duty["duty_rate_pct"]
                duty_basis = duty["basis"]
            else:
                duty_basis = "hs_code_not_in_table"
        except core.ToolError as exc:
            duty_basis = f"duty_lookup_failed: {exc}"

    option = coverage["options"][0]
    lane = dict(option, dest_country=dest_country)
    quote = core.estimate_landed_cost(
        weight_kg=float(_value(extraction, "gross_weight_kg")),
        value_usd=float(value_usd),
        duty_rate_pct=duty_rate,
        lane=lane,
        incoterm=_value(extraction, "incoterm"),
    )
    quote.update(
        {
            "mode": option["mode"],
            "transit_days": option["transit_days"],
            "duty_rate_pct": duty_rate,
            "duty_basis": duty_basis,
        }
    )
    return {"decision": AUTO_QUOTE, "reasons": [], "coverage": coverage, "quote": quote}
