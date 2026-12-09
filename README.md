# Freight quote triage agent

A side project. An inbound freight quote request arrives as an unstructured
email. This workflow extracts it into structured fields, calls real tools to
price it, applies rule-based guardrails to decide whether to auto-quote or
escalate to a human, and writes the outcome to HubSpot as a deal.

Then it measures how often that was right, per field, across prompt versions.

The measurement is the point. A demo without an accuracy number is a
screenshot; the numbers below are what make the failure modes discussable.

**Result.** On 82 synthetic labelled requests, the first prompt got the
auto-quote-or-escalate decision right 96.3% of the time, with no false
escalations. A second prompt version took decision accuracy from 96.0% to 98.7%
on the 75 cases both runs completed and cut false auto-quotes from 3 to 0, at
the cost of one false escalation and about twice the latency. Tables are under
[Results](#results); what still breaks is under [Where it fails](#where-it-fails).

---

## Architecture

```
POST /webhook/freight-quote
        |
        v
   [ n8n Webhook ]
        |
        v
   [ n8n AI Agent ] --- ai_languageModel ---> [ Chat model: Gemini or Claude ]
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

**The duty table is a small subset of published MFN schedules, simplified
to ad valorem percentages.** Specific duties (wine) are entered as approximate
ad valorem equivalents. It is good enough to make the agent's tool calls
meaningful. It is not valid for actual customs entry.

The city gazetteer deliberately contains ambiguous entries (Springfield,
Santiago, Portland, Birmingham, Cambridge, London, Valencia) so that ambiguity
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
cp .env.example .env    # add GEMINI_API_KEY (or ANTHROPIC_API_KEY) and HUBSPOT_TOKEN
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

## Model and provider

`agent.py` runs against Gemini or Claude, chosen by model name. The prompt, the
tool definitions and the output schema are shared - only the transport differs,
which is what makes runs on different providers comparable on the same labelled
set. `schema_utils.py` handles the one real incompatibility: Gemini's validator
rejects union type arrays (`"type": ["string", "null"]`), so those are rewritten
as `anyOf` at the edge, leaving one canonical schema in `tools/schemas.py`.

Model versions are pinned rather than using a `-latest` alias. An eval whose
model can change underneath it is not reproducible.

### Free-tier quotas shaped this build

The eval runs on Gemini's free tier, which meters requests per model per day.
Measured on this project:

| Model | Free-tier limit hit | Usable for an 82-case run |
|---|---|---|
| `gemini-3.7-flash` | 20 requests **per day** | No |
| `gemini-3.6-flash` | 504 deadline exceeded on a trivial call | No |
| `gemini-3.8-flash` | Responds, but ~11s on a trivial call | Marginal |
| `gemini-3.5-flash-lite` | No limit hit at this volume | Yes - the model used |

Each case costs roughly two to three API calls, so one pass over 82 cases is
~200 requests. That rules out the newest flash models entirely on the free tier.

`ratelimit.py` paces requests with a token bucket shared across worker threads,
and honours the `retryDelay` the server returns rather than guessing at backoff.
Without global pacing every worker discovers the quota at the same instant and
they all back off together, which wastes the window. The harness reports model
latency separately from time spent waiting on quota, because a wall-clock
latency that includes throttling says nothing about the model.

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

82 labelled requests in `eval/cases/labelled_v1.jsonl`, with the awkward cases
built in on purpose:

| Category | n | What it tests |
|---|---|---|
| Clean auto-quotable | 25 | Baseline extraction |
| Ambiguous city name | 8 | Springfield, Santiago, Portland, Birmingham, Cambridge, London, Valencia |
| High declared value | 7 | The escalation ceiling |
| Value at the boundary | 3 | 49,900 / 50,000 / 50,100 |
| Lane not served | 5 | Corridors we do not run |
| Unknown place | 2 | Not in the gazetteer at all |
| Missing required field | 5 | Weight, value, origin, destination |
| Missing optional field | 3 | Incoterm, ship date; should still auto-quote |
| Unit conversion | 4 | lbs, metric tons, tonnes |
| HS heading straddle | 3 | Commodities that sit across two headings |
| Not a quote request | 6 | Invoice query, spam, job application, tracking chase, document request, rate-card ask |
| Messy real-world formatting | 5 | Forwarded threads, reply chains, ALL CAPS, terse shorthand, data in the subject line |
| Known unhandled | 3 | Multi-shipment messages, self-contradicting weights |

**Labels were fixed before any model was run.** If a label turns out to be
wrong it gets fixed in the case file and the change is stated; graders are not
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
counts as a decision error, which is the behaviour worth measuring.

Three cases (`c069`, `c070`, `c071`) are tagged `known_gap`: multi-shipment
messages and a self-contradicting weight. No rule can currently catch these, so
they are expected to fail. They are in the set deliberately rather than
excluded to flatter the score.

```bash
./.venv/bin/python eval/harness.py --prompt-version v1
./.venv/bin/python eval/compare.py eval/results/v1_*.json eval/results/v2_*.json
```

### Results

Run 2026-09-08 on `gemini-3.5-flash-lite`, label revision 2, 82 labelled cases.
Full tables in [eval/results/comparison_v1_v2.md](eval/results/comparison_v1_v2.md).

**v1, full 82 cases: 96.3% decision accuracy.**

| | predicted auto-quote | predicted escalate |
|---|---|---|
| **labelled auto-quote** | 47 | 0 |
| **labelled escalate** | 3 | 32 |

No false escalations. All three misses are the `known_gap` cases - the two
multi-shipment messages and the self-contradicting weight - which no rule was
written to catch.

**v1 vs v2**, scored on the 75 cases both runs completed. Seven v2 cases
(`c075`, `c077`-`c082`) hit the provider's 500-request daily cap and are
unscored; they failed on quota, not on the model's answer, so including them
would misattribute a quota wall to the prompt.

| Metric | v1 | v2 |
|---|---|---|
| Decision accuracy | 96.0% | **98.7%** |
| False escalations (auto-quote sent to a human) | 0 | 1 |
| False auto-quotes (escalation quoted automatically) | 3 | **0** |
| Tool calls per run | 0.15 | **2.57** |
| Model latency mean | 3.75s | 7.24s |
| Model latency p95 | 5.41s | 10.47s |

Per field, v2 is level or better everywhere:

| Field | v1 | v2 | Delta |
|---|---|---|---|
| `commodity_description` | 100.0% | 100.0% | - |
| `declared_value_usd` | 100.0% | 100.0% | - |
| `hs_code_guess` | 100.0% | 100.0% | - |
| `destination` | 98.5% | 98.5% | - |
| `gross_weight_kg` | 98.5% | 100.0% | +1.5 |
| `incoterm` | 98.5% | 100.0% | +1.5 |
| `origin` | 98.5% | 100.0% | +1.5 |
| `requested_ship_date` | 97.0% | 98.5% | +1.5 |

**What v2 changed and what it bought.** Every v2 rule was written against a
specific v1 failure, not from intuition:

| v1 failure | v2 rule | Result |
|---|---|---|
| Called a tool in 14 of 82 cases | Tool calls made mandatory | 0.15 -> 2.57 calls per run |
| Quoted multi-shipment and self-contradicting messages confidently | Confidence below 0.4 for contradictory or multi-shipment messages | `c069`, `c070`, `c071` now escalate |
| Returned "Asia" / "USA" as locations | A country or region alone is not a location | No recurrence |
| Returned "FOB Los Angeles" | Incoterm is the three-letter code only | `incoterm` 98.5% -> 100% |
| Took the midpoint of "800 to 900 kg" | Ranges take the upper bound | `gross_weight_kg` 98.5% -> 100% |
| Emitted "Mid October 2026" | Strict `YYYY-MM-DD` or null | Partly fixed - see below |

The three `known_gap` cases were fixed **without adding a rule**. v2 routes them
through the existing confidence floor: the model marks the fields low, and the
guardrail escalates on the floor it already had. That was the intended bet and
it paid, at the cost of one new false escalation.

The tool mandate roughly doubled latency (3.75s to 7.24s mean). On this set the
tools rarely changed an answer the model would have got anyway - their value is
in the cases where the lane does not resolve, which the guardrail catches
independently. If latency mattered more than it does here, that trade is worth
re-examining rather than assuming more tool calls are better.

---

## Where it fails

Written straight. These are real, they are measured, and most are unfixed.

**Year inference on dates with no year.** `c063` is the terse message
`shenzhen>LA lcl 900kg tshirts 20k usd fob 12 oct`. v1 returned `2023-10-12`,
v2 returned `2024-10-12`. The label is `2026-10-12`. Both are wrong, and the
cause is structural: the model has no reliable notion of when the message
arrived, so "12 oct" has no anchor. The fix is to inject the received date into
the prompt. **Not done**, because it changes the input contract and would land
in the middle of a v1-vs-v2 comparison that is otherwise clean. It belongs in
v3, run on the same fixed set.

**v2 regressed one case by being too literal.** Also `c063`: v1 expanded "LA" to
"Los Angeles"; v2 left it as "LA", which the gazetteer cannot resolve, so the
lane check returned `unknown_place` and it escalated. The cause is the
wording - v2 says to pass places to the tool "exactly as the customer wrote
them", an instruction meant for the tool input that bled into the extracted
field value. A prompt rule aimed at one part of the output changed another. This
is the clearest argument in the project for keeping prompts versioned and
re-running the whole set rather than eyeballing a few examples.

**The gazetteer cannot use a qualifier it is given.** `c034` says "Springfield,
IL" and still escalates as `ambiguous_place`. `resolve_place` splits the
qualifier off and then ignores it, because `cities.csv` has no state-level
entries. A human desk resolves this instantly. This is a tool-data gap, not a
model gap, and it is the single change that would most improve real-world
behaviour. **Not fixed** - it needs a real gazetteer with administrative
subdivisions, which is a different project from a weekend build.

**Seven v2 cases are unscored.** The free tier allows 500 requests per model per
day and v2, which calls more tools, exhausted it. The comparison is scored on
the 75 cases both runs completed. The v2 numbers are therefore on a smaller set
than the v1 headline, and should be read that way until the run is completed.

**The eval does not test the n8n wiring.** It exercises the Python agent loop,
which shares the prompts, tools and guardrails with the workflow but not the
node graph, the JSON parsing in the Code node, or the HubSpot write. A broken
connection in n8n would not show up in any number on this page.

**The labelled data is synthetic.** The messages were invented for this
project, so they carry assumptions about what an awkward inbound email looks
like. Real quote requests are likely messier in ways the set does not
simulate, and a set built alongside the guardrails will flatter the
guardrails. The honest read of 98.7% is "98.7% on a synthetic set", not
"98.7% on inbound freight mail".

**The eval found bugs in the labels, not just in the model.** Seven `hs_code`
mismatches turned out to be one bad label and six genuine ambiguities,
where the commodity description supports two headings. Corrections are in
[eval/cases/LABEL_CHANGES.md](eval/cases/LABEL_CHANGES.md), and the run was
re-scored offline against the same stored model outputs so only the labels
moved. Worth stating plainly: the first version of a labelled set is itself
unreliable, and the eval is what exposed that.

---

## Tests

```bash
./.venv/bin/python -m pytest
```

49 tests covering the duty lookup, lane resolution and ambiguity handling, the
landed cost arithmetic (minimum charges, MPF cap, HMF on ocean only, DDP and
EXW effects, VAT separation), every guardrail rule including both sides of the
value boundary, the eval graders themselves, and the shared rate limiter.

---

## What this is and is not

**It is:** a side project. Local n8n, a small simplified duty table, synthetic
labelled data, and a HubSpot free-tier portal.

**It is not:** deployed for anyone, integrated with a real TMS, or using real
customer data. The duty rates are not fit for customs use.
