"""Tunable knobs for the triage pipeline.

Everything the write-up needs to cite lives here rather than being scattered
through the workflow, so a threshold change is one edit and one re-run.
"""

import os

MODEL = os.getenv("TRIAGE_MODEL", "claude-haiku-4-5")
MAX_TOKENS = 4096
MAX_TOOL_TURNS = 6

# Guardrails. These are enforced in code after extraction, not requested in the
# prompt - a prompt can be talked out of a rule, an if-statement cannot.
AUTO_QUOTE_VALUE_CEILING_USD = 50_000.0
CONFIDENCE_FLOOR = 0.70
REQUIRED_FIELDS = ("origin", "destination", "gross_weight_kg", "declared_value_usd")

# USD per million tokens for the extraction model. Update alongside MODEL.
PRICING_USD_PER_MTOK = {
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    "claude-sonnet-5": {"input": 2.00, "output": 10.00},
    "claude-opus-5": {"input": 5.00, "output": 25.00},
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    rates = PRICING_USD_PER_MTOK.get(model)
    if rates is None:
        return 0.0
    return (input_tokens * rates["input"] + output_tokens * rates["output"]) / 1_000_000
