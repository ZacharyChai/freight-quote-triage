"""Generate the n8n workflow JSON from the versioned prompt file.

The prompt lives in prompts/extraction_vN.md and is injected here at build time.
That keeps one source of truth: changing the prompt and re-importing is a
two-command operation, and a prompt diff is a real diff rather than a
recollection of what was typed into a node.

    python n8n/build_workflow.py --prompt-version v2
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS_BASE = "http://tools:8000"
PROVIDERS = {
    "gemini": {
        "type": "@n8n/n8n-nodes-langchain.lmChatGoogleGemini",
        "typeVersion": 1,
        "default_model": "gemini-3.5-flash-lite",
        "params": lambda m: {"modelName": f"models/{m}", "options": {}},
    },
    "anthropic": {
        "type": "@n8n/n8n-nodes-langchain.lmChatAnthropic",
        "typeVersion": 1.6,
        "default_model": "claude-haiku-4-5",
        "params": lambda m: {
            "model": {"__rl": True, "mode": "id", "value": m},
            "options": {"maxTokensToSample": 4096},
        },
    },
}

TOOL_NODES = [
    {
        "name": "check_lane_coverage",
        "path": "/tools/check_lane_coverage",
        "description": (
            "Check whether we serve freight on the corridor between two places. "
            "Returns covered=true with modes and transit times, or covered=false "
            "with reason 'ambiguous_place' / 'unknown_place' / 'lane_not_served'."
        ),
        "placeholders": [
            ("origin", "Origin city or port, exactly as the customer wrote it"),
            ("destination", "Destination city or port, exactly as the customer wrote it"),
        ],
    },
    {
        "name": "lookup_duty_rate",
        "path": "/tools/lookup_duty_rate",
        "description": (
            "Look up the ad valorem MFN import duty rate for an HS code into a "
            "destination country. Accepts 4, 6 or 10 digit HS codes."
        ),
        "placeholders": [
            ("hs_code", "HS code, for example 6109 or 6109.10.00"),
            ("destination_country", "ISO-2 destination country code, for example US"),
        ],
    },
    {
        "name": "estimate_landed_cost",
        "path": "/tools/estimate_landed_cost",
        "description": (
            "Estimate delivered cost: freight, duty, statutory fees, insurance and "
            "brokerage. Call check_lane_coverage and lookup_duty_rate first."
        ),
        "placeholders": [
            ("weight_kg", "Gross weight in kilograms, digits only"),
            ("value_usd", "Declared commercial value in USD, digits only"),
            ("duty_rate_pct", "Duty rate percentage from lookup_duty_rate, digits only"),
            ("origin", "Origin as written"),
            ("destination", "Destination as written"),
            ("mode", "One of ocean_lcl, air, truck_ltl"),
            ("incoterm", "Incoterm if known, otherwise the string null"),
        ],
    },
]

PARSE_CODE = """// The agent returns its JSON as text. Pull it out defensively - a fenced code
// block or a stray sentence in front of the object should not fail the run.
const raw = $input.first().json.output ?? '';
const match = String(raw).match(/\\{[\\s\\S]*\\}/);
if (!match) {
  throw new Error('agent returned no JSON object: ' + String(raw).slice(0, 200));
}
return [{ json: { extraction: JSON.parse(match[0]) } }];
"""

AUTO_QUOTE_CODE = """// Auto-quote branch: the guardrails passed and we have a price.
const g = $input.first().json;
const f = $('Parse extraction').first().json.extraction.fields;
const q = g.quote;
return [{ json: {
  properties: {
    dealname: `Auto-quote ${f.origin?.value ?? '?'} to ${f.destination?.value ?? '?'}`,
    pipeline: 'default',
    dealstage: 'presentationscheduled',
    amount: String(Math.round(q.landed_cost_usd)),
    description: [
      `Decision: AUTO-QUOTE`,
      `Commodity: ${f.commodity_description?.value ?? 'n/a'} (HS ${f.hs_code_guess?.value ?? 'n/a'})`,
      `Weight: ${f.gross_weight_kg?.value ?? 'n/a'} kg | Declared: USD ${f.declared_value_usd?.value ?? 'n/a'}`,
      `Incoterm: ${f.incoterm?.value ?? 'n/a'} | Ship date: ${f.requested_ship_date?.value ?? 'n/a'}`,
      `Mode: ${q.mode} | Transit: ${q.transit_days} days`,
      `Freight USD ${q.freight_usd} | Duty USD ${q.duty_usd} at ${q.duty_rate_pct}% (${q.duty_basis})`,
      `Landed cost USD ${q.landed_cost_usd}`,
    ].join('\\n'),
  },
  triage: { decision: g.decision, reasons: g.reasons, landed_cost_usd: q.landed_cost_usd },
} }];
"""

ESCALATE_CODE = """// Escalation branch: a human prices this one. Carry the reasons across so the
// desk sees why it landed in their queue.
const g = $input.first().json;
const f = $('Parse extraction').first().json.extraction.fields ?? {};
return [{ json: {
  properties: {
    dealname: `ESCALATED ${f.origin?.value ?? '?'} to ${f.destination?.value ?? '?'}`,
    pipeline: 'default',
    dealstage: 'appointmentscheduled',
    description: [
      `Decision: ESCALATE`,
      `Reasons: ${(g.reasons || []).join(', ')}`,
      `Commodity: ${f.commodity_description?.value ?? 'n/a'} (HS ${f.hs_code_guess?.value ?? 'n/a'})`,
      `Weight: ${f.gross_weight_kg?.value ?? 'n/a'} kg | Declared: USD ${f.declared_value_usd?.value ?? 'n/a'}`,
      `Incoterm: ${f.incoterm?.value ?? 'n/a'} | Ship date: ${f.requested_ship_date?.value ?? 'n/a'}`,
    ].join('\\n'),
  },
  triage: { decision: g.decision, reasons: g.reasons, landed_cost_usd: null },
} }];
"""


def load_prompt(version: str) -> str:
    text = (ROOT / "prompts" / f"extraction_{version}.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        _, _, body = text.split("---", 2)
        return body.strip()
    return text.strip()


def build(prompt_version: str, provider: str = "gemini", model: str | None = None) -> dict:
    model = model or PROVIDERS[provider]["default_model"]
    system_message = load_prompt(prompt_version)
    nodes: list[dict] = []

    nodes.append(
        {
            "parameters": {
                "httpMethod": "POST",
                "path": "freight-quote",
                "responseMode": "responseNode",
                "options": {},
            },
            "id": "webhook-inbound",
            "name": "Inbound quote request",
            "type": "n8n-nodes-base.webhook",
            "typeVersion": 2,
            "position": [-460, 0],
            "webhookId": "freight-quote-triage",
        }
    )

    nodes.append(
        {
            "parameters": {
                "promptType": "define",
                "text": "=From: {{ $json.body.from }}\nSubject: {{ $json.body.subject }}\n\n{{ $json.body.body }}",
                "hasOutputParser": False,
                "needsFallback": False,
                "options": {"systemMessage": system_message},
            },
            "id": "agent-extract",
            "name": "Extract quote fields",
            "type": "@n8n/n8n-nodes-langchain.agent",
            "typeVersion": 3.1,
            "position": [-200, 0],
        }
    )

    spec = PROVIDERS[provider]
    nodes.append(
        {
            "parameters": spec["params"](model),
            "id": "chat-model",
            "name": "Chat model",
            "type": spec["type"],
            "typeVersion": spec["typeVersion"],
            "position": [-300, 220],
        }
    )

    for i, tool in enumerate(TOOL_NODES):
        body = ", ".join(f'"{name}": "{{{name}}}"' for name, _ in tool["placeholders"])
        nodes.append(
            {
                "parameters": {
                    "toolDescription": tool["description"],
                    "method": "POST",
                    "url": f"{TOOLS_BASE}{tool['path']}",
                    "sendBody": True,
                    "specifyBody": "json",
                    "jsonBody": "={" + body + "}",
                    "placeholderDefinitions": {
                        "values": [
                            {"name": name, "description": desc, "type": "string"}
                            for name, desc in tool["placeholders"]
                        ]
                    },
                },
                "id": f"tool-{tool['name']}",
                "name": tool["name"],
                "type": "@n8n/n8n-nodes-langchain.toolHttpRequest",
                "typeVersion": 1.1,
                "position": [-140 + i * 190, 220],
            }
        )

    nodes.append(
        {
            "parameters": {"jsCode": PARSE_CODE},
            "id": "parse-extraction",
            "name": "Parse extraction",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [60, 0],
        }
    )

    nodes.append(
        {
            "parameters": {
                "method": "POST",
                "url": f"{TOOLS_BASE}/guardrails",
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify({ extraction: $json.extraction }) }}",
                "options": {},
            },
            "id": "guardrails",
            "name": "Apply guardrails",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [280, 0],
        }
    )

    nodes.append(
        {
            "parameters": {
                "conditions": {
                    "options": {"caseSensitive": True, "version": 2},
                    "conditions": [
                        {
                            "id": "auto-quote-check",
                            "leftValue": "={{ $json.decision }}",
                            "rightValue": "auto_quote",
                            "operator": {"type": "string", "operation": "equals"},
                        }
                    ],
                    "combinator": "and",
                },
                "options": {},
            },
            "id": "route-decision",
            "name": "Auto-quote or escalate?",
            "type": "n8n-nodes-base.if",
            "typeVersion": 2.2,
            "position": [500, 0],
        }
    )

    nodes.append(
        {
            "parameters": {"jsCode": AUTO_QUOTE_CODE},
            "id": "payload-auto",
            "name": "Build auto-quote deal",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [720, -120],
        }
    )
    nodes.append(
        {
            "parameters": {"jsCode": ESCALATE_CODE},
            "id": "payload-escalate",
            "name": "Build escalation deal",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [720, 120],
        }
    )

    nodes.append(
        {
            "parameters": {
                "method": "POST",
                "url": "https://api.hubapi.com/crm/v3/objects/deals",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify({ properties: $json.properties }) }}",
                "options": {},
            },
            "id": "hubspot-deal",
            "name": "Create HubSpot deal",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [960, 0],
        }
    )

    nodes.append(
        {
            "parameters": {
                "respondWith": "json",
                "responseBody": "={{ JSON.stringify({ hubspot_deal_id: $json.id, triage: $('Apply guardrails').first().json }) }}",
                "options": {},
            },
            "id": "respond",
            "name": "Respond",
            "type": "n8n-nodes-base.respondToWebhook",
            "typeVersion": 1.1,
            "position": [1180, 0],
        }
    )

    connections = {
        "Inbound quote request": {"main": [[{"node": "Extract quote fields", "type": "main", "index": 0}]]},
        "Chat model": {
            "ai_languageModel": [[{"node": "Extract quote fields", "type": "ai_languageModel", "index": 0}]]
        },
        "Extract quote fields": {"main": [[{"node": "Parse extraction", "type": "main", "index": 0}]]},
        "Parse extraction": {"main": [[{"node": "Apply guardrails", "type": "main", "index": 0}]]},
        "Apply guardrails": {"main": [[{"node": "Auto-quote or escalate?", "type": "main", "index": 0}]]},
        "Auto-quote or escalate?": {
            "main": [
                [{"node": "Build auto-quote deal", "type": "main", "index": 0}],
                [{"node": "Build escalation deal", "type": "main", "index": 0}],
            ]
        },
        "Build auto-quote deal": {"main": [[{"node": "Create HubSpot deal", "type": "main", "index": 0}]]},
        "Build escalation deal": {"main": [[{"node": "Create HubSpot deal", "type": "main", "index": 0}]]},
        "Create HubSpot deal": {"main": [[{"node": "Respond", "type": "main", "index": 0}]]},
    }
    for tool in TOOL_NODES:
        connections[tool["name"]] = {
            "ai_tool": [[{"node": "Extract quote fields", "type": "ai_tool", "index": 0}]]
        }

    return {
        "id": f"freight-quote-triage-{prompt_version}",
        "name": f"Freight quote triage ({prompt_version})",
        "active": False,
        "pinData": {},
        "tags": [],
        "nodes": nodes,
        "connections": connections,
        "settings": {"executionOrder": "v1"},
        "meta": {"prompt_version": prompt_version},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt-version", default="v1")
    parser.add_argument("--provider", default="gemini", choices=sorted(PROVIDERS))
    parser.add_argument("--model", default=None)
    parser.add_argument("--out", default=str(ROOT / "n8n" / "freight-quote-triage.workflow.json"))
    args = parser.parse_args()

    workflow = build(args.prompt_version, args.provider, args.model)
    Path(args.out).write_text(json.dumps(workflow, indent=2), encoding="utf-8")
    print(f"wrote {args.out} ({len(workflow['nodes'])} nodes, prompt {args.prompt_version})")
