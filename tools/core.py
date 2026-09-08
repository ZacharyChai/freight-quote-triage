"""Core tool logic for the freight quote triage agent.

Three tools are exposed to the model:
    lookup_duty_rate(hs_code, destination_country)
    estimate_landed_cost(weight_kg, value_usd, duty_rate_pct, lane, incoterm)
    check_lane_coverage(origin, destination)

These are plain functions so the eval harness can import them directly and the
n8n workflow can reach the same code over HTTP (see tools/app.py). One
implementation, two callers - the eval measures what the workflow runs.

Duty rates in tools/duty_rates.csv are a hand-built subset of published MFN
schedules, simplified to ad valorem percentages. They are good enough to make
the agent's tool calls meaningful and are NOT valid for actual customs entry.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).parent

# Fees are US-specific statutory rates (19 CFR 24.23 / 24.24), current as of the
# 2025 schedule. Kept as named constants so the write-up can cite them.
US_MPF_RATE = 0.003464
US_MPF_MIN = 32.71
US_MPF_MAX = 634.62
US_HMF_RATE = 0.00125
INSURANCE_RATE = 0.004
BROKERAGE_FLAT_USD = 125.00
EXW_ORIGIN_HANDLING_USD = 185.00

# Import VAT is charged at destination but is normally recoverable by a
# VAT-registered importer, so it is reported separately and excluded from the
# headline landed cost.
DEST_VAT_RATE = {"EU": 0.21, "GB": 0.20, "CA": 0.05, "MX": 0.16, "US": 0.0}

# Countries we treat as the EU customs union for duty lookup purposes.
EU_MEMBERS = {"NL", "DE", "BE", "FR", "IT", "ES", "PL", "SE", "IE", "AT", "CZ", "PT", "DK", "FI"}


class ToolError(ValueError):
    """Raised when a tool is called with input it cannot act on."""


@lru_cache(maxsize=1)
def _duty_table() -> dict[tuple[str, str], dict]:
    table: dict[tuple[str, str], dict] = {}
    with open(DATA_DIR / "duty_rates.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            table[(row["hs4"], row["destination"])] = {
                "duty_rate_pct": float(row["duty_rate_pct"]),
                "commodity": row["commodity"],
                "basis": row["basis"],
            }
    return table


@lru_cache(maxsize=1)
def _cities() -> dict[str, list[dict]]:
    aliases: dict[str, list[dict]] = {}
    with open(DATA_DIR / "cities.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            aliases.setdefault(row["alias"], []).append(
                {
                    "city": row["city"],
                    "country": row["country"] or None,
                    "unlocode": row["unlocode"] or None,
                    "ambiguous": row["ambiguous"] == "true",
                }
            )
    return aliases


@lru_cache(maxsize=1)
def _lanes() -> dict[tuple[str, str], list[dict]]:
    lanes: dict[tuple[str, str], list[dict]] = {}
    with open(DATA_DIR / "lanes.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            lanes.setdefault((row["origin_country"], row["dest_country"]), []).append(
                {
                    "mode": row["mode"],
                    "transit_days": int(row["transit_days"]),
                    "base_rate_usd_per_kg": float(row["base_rate_usd_per_kg"]),
                    "min_charge_usd": float(row["min_charge_usd"]),
                }
            )
    return lanes


def _duty_zone(country: str) -> str:
    """Map an ISO-2 country to the key used in the duty table."""
    country = (country or "").strip().upper()
    if country in EU_MEMBERS:
        return "EU"
    return country


def resolve_place(name: str) -> dict:
    """Resolve a free-text city or port name to a country.

    Returns ``resolved=False`` when the name is unknown or ambiguous. Ambiguity
    is a first-class outcome here: "Springfield" and "Santiago" are in the
    gazetteer precisely so the agent has something it can get wrong, and so the
    guardrail layer has a real reason to escalate.
    """
    raw = (name or "").strip()
    key = raw.lower().replace(".", "")
    # Accept "Springfield, IL" or "Santiago, Chile" by splitting off a qualifier.
    qualifier = None
    if "," in key:
        key, qualifier = [p.strip() for p in key.split(",", 1)]

    matches = _cities().get(key)
    if not matches:
        return {"resolved": False, "reason": "unknown_place", "input": raw, "country": None}

    if len(matches) == 1 and not matches[0]["ambiguous"]:
        m = matches[0]
        return {
            "resolved": True,
            "input": raw,
            "city": m["city"],
            "country": m["country"],
            "unlocode": m["unlocode"],
        }

    return {
        "resolved": False,
        "reason": "ambiguous_place",
        "input": raw,
        "country": None,
        "qualifier_seen": qualifier,
        "note": f"'{raw}' matches more than one place and needs a country or UN/LOCODE",
    }


def lookup_duty_rate(hs_code: str, destination_country: str) -> dict:
    """Look up the ad valorem MFN duty rate for an HS code into a destination."""
    if not hs_code:
        raise ToolError("hs_code is required")
    digits = "".join(ch for ch in str(hs_code) if ch.isdigit())
    if len(digits) < 4:
        raise ToolError(f"hs_code {hs_code!r} has fewer than 4 digits; cannot classify")
    hs4 = digits[:4]
    zone = _duty_zone(destination_country)
    if not zone:
        raise ToolError("destination_country is required")

    hit = _duty_table().get((hs4, zone))
    if hit is None:
        return {
            "found": False,
            "hs4": hs4,
            "destination": zone,
            "duty_rate_pct": None,
            "reason": "no_rate_on_file",
        }
    return {
        "found": True,
        "hs4": hs4,
        "destination": zone,
        "duty_rate_pct": hit["duty_rate_pct"],
        "commodity": hit["commodity"],
        "basis": hit["basis"],
    }


def check_lane_coverage(origin: str, destination: str) -> dict:
    """Check whether we serve the corridor between two free-text places."""
    o = resolve_place(origin)
    d = resolve_place(destination)
    if not o["resolved"] or not d["resolved"]:
        unresolved = [p for p in (o, d) if not p["resolved"]]
        return {
            "covered": False,
            "reason": unresolved[0]["reason"],
            "origin": o,
            "destination": d,
        }

    o_zone = "EU" if o["country"] in EU_MEMBERS else o["country"]
    d_zone = "EU" if d["country"] in EU_MEMBERS else d["country"]
    options = _lanes().get((o_zone, d_zone)) or _lanes().get((o["country"], d["country"]))
    if not options:
        return {
            "covered": False,
            "reason": "lane_not_served",
            "origin": o,
            "destination": d,
        }

    return {
        "covered": True,
        "origin": o,
        "destination": d,
        "options": options,
        "default_mode": options[0]["mode"],
    }


@dataclass
class CostLine:
    label: str
    amount_usd: float


@dataclass
class LandedCost:
    freight_usd: float
    duty_usd: float
    lines: list[CostLine] = field(default_factory=list)
    landed_cost_usd: float = 0.0
    recoverable_vat_usd: float = 0.0

    def as_dict(self) -> dict:
        return {
            "freight_usd": round(self.freight_usd, 2),
            "duty_usd": round(self.duty_usd, 2),
            "breakdown": [{"label": l.label, "amount_usd": round(l.amount_usd, 2)} for l in self.lines],
            "landed_cost_usd": round(self.landed_cost_usd, 2),
            "recoverable_vat_usd": round(self.recoverable_vat_usd, 2),
        }


def estimate_landed_cost(
    weight_kg: float,
    value_usd: float,
    duty_rate_pct: float,
    lane: dict,
    incoterm: str | None = None,
) -> dict:
    """Estimate delivered cost for one shipment.

    ``lane`` is a dict from :func:`check_lane_coverage` options - it carries the
    per-kg rate, the minimum charge and the destination country.
    """
    if weight_kg is None or weight_kg <= 0:
        raise ToolError("weight_kg must be positive")
    if value_usd is None or value_usd < 0:
        raise ToolError("value_usd must be non-negative")
    duty_rate_pct = float(duty_rate_pct or 0.0)

    rate = float(lane["base_rate_usd_per_kg"])
    freight = max(float(lane["min_charge_usd"]), weight_kg * rate)

    incoterm = (incoterm or "").strip().upper()
    dest = _duty_zone(lane.get("dest_country", ""))
    mode = lane.get("mode", "")

    lines = [CostLine("goods_value", value_usd), CostLine("freight", freight)]

    # Under DDP the seller bears duty and destination clearance; the buyer's
    # landed cost is the invoice value plus nothing else we would bill.
    seller_pays_duty = incoterm == "DDP"
    duty = 0.0 if seller_pays_duty else value_usd * duty_rate_pct / 100.0
    if duty:
        lines.append(CostLine(f"duty_at_{duty_rate_pct:g}pct", duty))

    if incoterm == "EXW":
        lines.append(CostLine("origin_handling_exw", EXW_ORIGIN_HANDLING_USD))

    if dest == "US" and not seller_pays_duty:
        mpf = min(max(value_usd * US_MPF_RATE, US_MPF_MIN), US_MPF_MAX)
        lines.append(CostLine("us_merchandise_processing_fee", mpf))
        if mode.startswith("ocean"):
            lines.append(CostLine("us_harbor_maintenance_fee", value_usd * US_HMF_RATE))

    insurance = (value_usd + freight) * INSURANCE_RATE
    lines.append(CostLine("cargo_insurance", insurance))
    if not seller_pays_duty:
        lines.append(CostLine("customs_brokerage", BROKERAGE_FLAT_USD))

    total = sum(l.amount_usd for l in lines)

    vat_rate = DEST_VAT_RATE.get(dest, 0.0)
    vat_base = value_usd + freight + duty
    recoverable_vat = vat_base * vat_rate if (vat_rate and not seller_pays_duty) else 0.0

    return LandedCost(
        freight_usd=freight,
        duty_usd=duty,
        lines=lines,
        landed_cost_usd=total,
        recoverable_vat_usd=recoverable_vat,
    ).as_dict()
