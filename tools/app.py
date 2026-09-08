"""HTTP surface for the triage tools, so n8n can call them.

n8n owns the orchestration; this service owns the domain logic and the
guardrail rules. The same functions back the Python eval harness, so there is
one implementation of "what is the duty rate" and one of "may we auto-quote".
"""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import core  # noqa: E402
import config  # noqa: E402
import triage as triage_rules  # noqa: E402

app = FastAPI(
    title="Freight quote triage tools",
    version="1.0.0",
    description="Duty lookup, lane coverage, landed cost and the escalation guardrails.",
)


class LaneQuery(BaseModel):
    origin: str = Field(..., examples=["Shenzhen"])
    destination: str = Field(..., examples=["Los Angeles"])


class DutyQuery(BaseModel):
    hs_code: str = Field(..., examples=["6109.10.00"])
    destination_country: str = Field(..., examples=["US"])


class LandedCostQuery(BaseModel):
    weight_kg: float
    value_usd: float
    duty_rate_pct: float = 0.0
    origin: str
    destination: str
    mode: str | None = None
    incoterm: str | None = None


class GuardrailQuery(BaseModel):
    extraction: dict


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "confidence_floor": config.CONFIDENCE_FLOOR,
        "auto_quote_value_ceiling_usd": config.AUTO_QUOTE_VALUE_CEILING_USD,
    }


@app.post("/tools/check_lane_coverage")
def lane_coverage(q: LaneQuery) -> dict:
    return core.check_lane_coverage(q.origin, q.destination)


@app.post("/tools/lookup_duty_rate")
def duty_rate(q: DutyQuery) -> dict:
    try:
        return core.lookup_duty_rate(q.hs_code, q.destination_country)
    except core.ToolError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/tools/estimate_landed_cost")
def landed_cost(q: LandedCostQuery) -> dict:
    coverage = core.check_lane_coverage(q.origin, q.destination)
    if not coverage["covered"]:
        raise HTTPException(status_code=422, detail=f"lane unavailable: {coverage['reason']}")
    options = coverage["options"]
    chosen = next((o for o in options if o["mode"] == q.mode), options[0])
    lane = dict(chosen, dest_country=coverage["destination"]["country"])
    try:
        result = core.estimate_landed_cost(
            weight_kg=q.weight_kg,
            value_usd=q.value_usd,
            duty_rate_pct=q.duty_rate_pct,
            lane=lane,
            incoterm=q.incoterm,
        )
    except core.ToolError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result.update({"mode": chosen["mode"], "transit_days": chosen["transit_days"]})
    return result


@app.post("/guardrails")
def guardrails(q: GuardrailQuery) -> dict:
    """Apply the escalation rules to an extraction and price it if it passes."""
    return triage_rules.triage(q.extraction)
