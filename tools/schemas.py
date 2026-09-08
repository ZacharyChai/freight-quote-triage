"""JSON schemas for the tools exposed to the model, and for its final output.

The output schema is deliberately held constant across prompt versions so a v1
vs v2 comparison isolates the prompt text and nothing else.
"""

TOOL_DEFS = [
    {
        "name": "check_lane_coverage",
        "description": (
            "Check whether we serve freight on the corridor between two places. "
            "Pass the origin and destination exactly as the customer wrote them. "
            "Returns whether the lane is covered, the resolved countries, and the "
            "available modes with transit times. If a place name is ambiguous "
            "(several real cities share it) this returns covered=false with "
            "reason='ambiguous_place' - that is information, not an error."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Origin city or port, as written"},
                "destination": {"type": "string", "description": "Destination city or port, as written"},
            },
            "required": ["origin", "destination"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lookup_duty_rate",
        "description": (
            "Look up the ad valorem MFN import duty rate for an HS code into a "
            "destination country. Accepts a 4-, 6- or 10-digit HS code; only the "
            "first 4 digits are used. destination_country is an ISO-2 code."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "hs_code": {"type": "string", "description": "HS code, e.g. '6109' or '6109.10.00'"},
                "destination_country": {"type": "string", "description": "ISO-2 country code, e.g. 'US'"},
            },
            "required": ["hs_code", "destination_country"],
            "additionalProperties": False,
        },
    },
    {
        "name": "estimate_landed_cost",
        "description": (
            "Estimate delivered cost for one shipment: freight, duty, statutory "
            "fees, insurance and brokerage. Call check_lane_coverage first to get "
            "a mode, and lookup_duty_rate to get the duty rate."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "weight_kg": {"type": "number", "description": "Gross weight in kilograms"},
                "value_usd": {"type": "number", "description": "Declared commercial value in USD"},
                "duty_rate_pct": {"type": "number", "description": "Ad valorem duty rate as a percentage"},
                "origin": {"type": "string", "description": "Origin, as resolved by check_lane_coverage"},
                "destination": {"type": "string", "description": "Destination, as resolved by check_lane_coverage"},
                "mode": {
                    "type": "string",
                    "description": "Transport mode from check_lane_coverage options",
                    "enum": ["ocean_lcl", "air", "truck_ltl"],
                },
                "incoterm": {
                    "type": ["string", "null"],
                    "description": "Incoterm if known, e.g. FOB, EXW, DDP",
                },
            },
            "required": ["weight_kg", "value_usd", "duty_rate_pct", "origin", "destination", "mode", "incoterm"],
            "additionalProperties": False,
        },
    },
]


def _field(value_type):
    return {
        "type": "object",
        "properties": {
            "value": {"type": value_type},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["value", "confidence"],
        "additionalProperties": False,
    }


EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "is_quote_request": {"type": "boolean"},
        "fields": {
            "type": "object",
            "properties": {
                "origin": _field(["string", "null"]),
                "destination": _field(["string", "null"]),
                "commodity_description": _field(["string", "null"]),
                "hs_code_guess": _field(["string", "null"]),
                "incoterm": _field(["string", "null"]),
                "gross_weight_kg": _field(["number", "null"]),
                "declared_value_usd": _field(["number", "null"]),
                "requested_ship_date": _field(["string", "null"]),
            },
            "required": [
                "origin",
                "destination",
                "commodity_description",
                "hs_code_guess",
                "incoterm",
                "gross_weight_kg",
                "declared_value_usd",
                "requested_ship_date",
            ],
            "additionalProperties": False,
        },
        "notes": {"type": "string"},
    },
    "required": ["is_quote_request", "fields", "notes"],
    "additionalProperties": False,
}

FIELD_NAMES = tuple(EXTRACTION_SCHEMA["properties"]["fields"]["properties"].keys())
