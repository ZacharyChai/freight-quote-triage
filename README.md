# Freight quote triage agent

A side project. An inbound freight quote request arrives as an unstructured
email. This workflow extracts it into structured fields, calls real tools to
price it, applies rule-based guardrails to decide whether to auto-quote or
escalate to a human, and writes the outcome to HubSpot as a deal.

Then it measures how often that was right, per field, across prompt versions.

The measurement is the point. A demo without an accuracy number is a
screenshot; the numbers below are what make the failure modes discussable.

---

## Architecture

```
POST /webhook/freight-quote
        |
        v
   [ n8n Webhook ]
        |
        v
   [ n8n AI Agent ] --- ai_languageModel ---> [ Anthropic chat model ]
        |            \
        |             \-- ai_tool --> check_lane_coverage  --\
        |             \-- ai_tool --> lookup_duty_rate      --+--> FastAPI tools service
        |             \-- ai_tool --> estimate_landed_cost  --/    (tools/app.py)
        v
   [ Parse extraction ]   (Code node: pull the JSON object out of the agent text)
        v
   [ Apply guardrails ]   (HTTP -> POST /guardrails, rules live in triage.py)
        v
   [ Auto-quote or escalate? ]  (IF node on decision)
        |                    \
        v                     v
 [ Build auto-quote deal ]  [ Build escalation deal ]
        \                    /
         v                  v
        [ Create HubSpot deal ]
                 |
                 v
            [ Respond ]
```

n8n owns the orchestration. The tools service owns the domain logic and the
guardrail rules, so the same code backs both the workflow and the eval harness.

### Why the rules are not in the prompt

The escalation rules are enforced in `triage.py`, not requested in the prompt,
and the guardrail **re-runs lane coverage and the duty lookup itself** rather
than trusting what the model reported from its own tool calls. The model
chooses which tools to call; it does not get to report what they returned.
`tests/test_triage.py::test_guardrail_prices_from_its_own_lookup_not_the_models_claim`
pins that down.

---

## The tools

| Tool | What it does | Data |
|---|---|---|
| `check_lane_coverage(origin, destination)` | Resolves two free-text place names and checks whether we serve the corridor | `tools/cities.csv`, `tools/lanes.csv` |
| `lookup_duty_rate(hs_code, destination_country)` | Ad valorem MFN duty rate for an HS heading into a destination | `tools/duty_rates.csv` |
| `estimate_landed_cost(...)` | Freight, duty, statutory fees, insurance, brokerage | `tools/core.py` |

The landed cost model applies US MPF (19 CFR 24.23) with its statutory floor and
cap, US HMF on ocean shipments only, cargo insurance on CIF value, and flat
brokerage. It handles Incoterm effects: under DDP the seller carries duty and
clearance, under EXW an origin handling charge is added. Destination VAT is
computed but reported separately as `recoverable_vat_usd`, because a
VAT-registered importer reclaims it and rolling it into the headline landed
cost would overstate the number.

**The duty table is a hand-built subset of published MFN schedules, simplified
to ad valorem percentages.** Specific duties (wine) are entered as approximate
ad valorem equivalents. It is good enough to make the agent's tool calls
meaningful. It is not valid for actual customs entry.

The city gazetteer deliberately contains ambiguous entries — Springfield,
Santiago, Portland, Birmingham, Cambridge, London, Valencia — so that ambiguity
is a first-class outcome the agent can get wrong and the guardrail can catch.

---

## Guardrails

Enforced in `triage.py`, thresholds in `config.py`:

| Rule | Outcome |
|---|---|
| Message is not a quote request | escalate |
| Any required field missing (`origin`, `destination`, `gross_weight_kg`, `declared_value_usd`) | escalate |
| Any required field extracted below confidence 0.70 | escalate |
| Lane not served, place unknown, or place ambiguous | escalate |
| Declared value above USD 50,000 | escalate |
| Otherwise | auto-quote, priced by the tools |

---

## Running it

```bash
cp .env.example .env    # add ANTHROPIC_API_KEY and HUBSPOT_TOKEN
docker compose up -d --build
```

- n8n editor: http://localhost:5678
- Tools service: http://localhost:8000/health (OpenAPI at `/docs`)

Import the workflow, then add two credentials in the n8n UI (see
[docs/SETUP.md](docs/SETUP.md) for the click-by-click):

```bash
python n8n/build_workflow.py --prompt-version v1
docker cp n8n/freight-quote-triage.workflow.json fqt-n8n:/tmp/wf.json
docker exec fqt-n8n n8n import:workflow --input=/tmp/wf.json
```

Fire a request at it:

```bash
curl -X POST http://localhost:5678/webhook/freight-quote \
  -H 'Content-Type: application/json' \
  -d '{"from":"ops@example.com","subject":"LCL quote Shenzhen to LA","body":"820 kg cotton t-shirts, value USD 41,000, FOB Shenzhen, ship 2026-10-15."}'
```

Local development without Docker:

```bash
python -m venv .venv && ./.venv/bin/pip install -r requirements.txt
./.venv/bin/python -m pytest
./.venv/bin/uvicorn tools.app:app --reload
```

---

## Prompt versioning

Prompts live in `prompts/extraction_v*.md` and are injected into the n8n
workflow at build time by `n8n/build_workflow.py`. The prompt file is the
source of truth, not text typed into a node, so a prompt change is a diff and
a re-import rather than a recollection.

The same files are loaded by `agent.py` for the eval harness, so both paths run
the same prompt text.

---

## Evaluation

82 labelled requests in `eval/cases/labelled_v1.jsonl`, hand-written with the
awkward cases built in on purpose:

| Category | n | What it tests |
|---|---|---|
| Clean auto-quotable | 25 | Baseline extraction |
| Ambiguous city name | 8 | Springfield, Santiago, Portland, Birmingham, Cambridge, London, Valencia |
| High declared value | 7 | The escalation ceiling |
| Value at the boundary | 3 | 49,900 / 50,000 / 50,100 |
| Lane not served | 5 | Corridors we do not run |
| Unknown place | 2 | Not in the gazetteer at all |
| Missing required field | 5 | Weight, value, origin, destination |
| Missing optional field | 3 | Incoterm, ship date — should still auto-quote |
| Unit conversion | 4 | lbs, metric tons, tonnes |
| HS heading straddle | 3 | Commodities that sit across two headings |
| Not a quote request | 6 | Invoice query, spam, job application, tracking chase, document request, rate-card ask |
| Messy real-world formatting | 5 | Forwarded threads, reply chains, ALL CAPS, terse shorthand, data in the subject line |
| Known unhandled | 3 | Multi-shipment messages, self-contradicting weights |

**Labels were fixed before any model was run.** If a label turns out to be
wrong it gets fixed in the case file and the change is stated — graders are not
loosened until the number improves.

### Grading

Per field, not one blended number, because the failure modes differ per field:

| Field | Grader |
|---|---|
| `origin`, `destination` | Normalised prefix match, so "Shenzhen, China" matches "Shenzhen" |
| `hs_code_guess` | First four digits; straddle cases accept either heading |
| `incoterm` | Case-insensitive exact, null-aware |
| `gross_weight_kg`, `declared_value_usd` | Within 1%, to absorb lb→kg rounding |
| `requested_ship_date` | ISO date, exact |
| `commodity_description` | Keyword overlap against a labelled keyword list |

The escalate-vs-auto-quote decision is scored as a confusion matrix.
`expected_decision` is derived from the labelled field values and true lane
coverage, so a case that escalates only because the model was under-confident
counts as a decision error — which is the behaviour worth measuring.

Three cases (`c069`, `c070`, `c071`) are tagged `known_gap`: multi-shipment
messages and a self-contradicting weight. No rule can currently catch these, so
they are expected to fail. They are in the set deliberately rather than
excluded to flatter the score.

```bash
./.venv/bin/python eval/harness.py --prompt-version v1
./.venv/bin/python eval/compare.py eval/results/v1_*.json eval/results/v2_*.json
```

### Results

*Not yet run — this section is filled from `eval/results/` once the harness has
been executed against a real API key. No numbers are quoted here until they
come from an actual run.*

---

## Tests

```bash
./.venv/bin/python -m pytest
```

44 tests covering the duty lookup, lane resolution and ambiguity handling, the
landed cost arithmetic (minimum charges, MPF cap, HMF on ocean only, DDP and
EXW effects, VAT separation), every guardrail rule including both sides of the
value boundary, and the eval graders themselves.

---

## What this is and is not

**It is:** a side project. Local n8n, a hand-built duty table, synthetic
labelled data written by me, and a HubSpot free-tier portal.

**It is not:** deployed for anyone, integrated with a real TMS, or using real
customer data. The duty rates are not fit for customs use.
