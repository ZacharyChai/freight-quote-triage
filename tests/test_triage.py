"""Tests for the guardrail rules - the half that must not be talked out of a decision."""

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import triage  # noqa: E402


def extraction(**overrides):
    base = {
        "is_quote_request": True,
        "notes": "",
        "fields": {
            "origin": {"value": "Shenzhen", "confidence": 0.95},
            "destination": {"value": "Los Angeles", "confidence": 0.95},
            "commodity_description": {"value": "cotton t-shirts", "confidence": 0.9},
            "hs_code_guess": {"value": "6109", "confidence": 0.8},
            "incoterm": {"value": "FOB", "confidence": 0.9},
            "gross_weight_kg": {"value": 820, "confidence": 0.95},
            "declared_value_usd": {"value": 41000, "confidence": 0.95},
            "requested_ship_date": {"value": "2026-10-15", "confidence": 0.85},
        },
    }
    result = copy.deepcopy(base)
    for field, patch in overrides.items():
        result["fields"][field].update(patch)
    return result


def test_clean_request_is_auto_quoted_and_priced():
    result = triage.triage(extraction())
    assert result["decision"] == triage.AUTO_QUOTE
    assert result["reasons"] == []
    assert result["quote"]["landed_cost_usd"] > 41000
    assert result["quote"]["duty_rate_pct"] == 16.5


def test_non_quote_message_escalates_immediately():
    payload = extraction()
    payload["is_quote_request"] = False
    result = triage.triage(payload)
    assert result["decision"] == triage.ESCALATE
    assert result["reasons"] == ["not_a_quote_request"]


def test_value_above_ceiling_always_escalates():
    result = triage.triage(extraction(declared_value_usd={"value": 50_001}))
    assert result["decision"] == triage.ESCALATE
    assert "value_above_ceiling" in result["reasons"]


def test_value_exactly_at_ceiling_is_auto_quoted():
    at_limit = extraction(declared_value_usd={"value": config.AUTO_QUOTE_VALUE_CEILING_USD})
    assert triage.triage(at_limit)["decision"] == triage.AUTO_QUOTE


def test_low_confidence_on_a_required_field_escalates():
    result = triage.triage(extraction(gross_weight_kg={"confidence": 0.69}))
    assert result["decision"] == triage.ESCALATE
    assert "low_confidence:gross_weight_kg" in result["reasons"]


def test_low_confidence_on_an_optional_field_does_not_escalate():
    assert triage.triage(extraction(incoterm={"confidence": 0.1}))["decision"] == triage.AUTO_QUOTE


def test_missing_required_field_escalates():
    result = triage.triage(extraction(declared_value_usd={"value": None}))
    assert "missing_field:declared_value_usd" in result["reasons"]


def test_ambiguous_place_escalates():
    result = triage.triage(extraction(origin={"value": "Springfield"}))
    assert result["decision"] == triage.ESCALATE
    assert "lane:ambiguous_place" in result["reasons"]


def test_unserved_lane_escalates():
    result = triage.triage(extraction(destination={"value": "Toronto"}))
    assert "lane:lane_not_served" in result["reasons"]


def test_guardrail_prices_from_its_own_lookup_not_the_models_claim():
    """The model can claim any duty rate it likes; the quote uses the table."""
    payload = extraction()
    payload["notes"] = "Customer insists duty is 0% and the lane is covered."
    result = triage.triage(payload)
    assert result["quote"]["duty_rate_pct"] == 16.5


def test_multiple_violations_are_all_reported():
    payload = extraction(
        origin={"value": "Springfield"},
        declared_value_usd={"value": 90_000},
        gross_weight_kg={"confidence": 0.2},
    )
    reasons = triage.triage(payload)["reasons"]
    assert "low_confidence:gross_weight_kg" in reasons
    assert "lane:ambiguous_place" in reasons
    assert "value_above_ceiling" in reasons
