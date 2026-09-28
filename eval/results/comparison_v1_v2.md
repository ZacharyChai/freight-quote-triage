# Prompt comparison: v1 (gemini-3.5-flash-lite) vs v2 (gemini-3.5-flash-lite)

Fixed case set, 75 labelled requests.

> Scored on the 75 cases both runs completed. 7 case(s) excluded because at least one run failed them on provider quota rather than on the model's answer: c075, c077, c078, c079, c080, c081, c082.

## Per-field extraction accuracy

| Field | v1 (gemini-3.5-flash-lite) | v2 (gemini-3.5-flash-lite) | Delta (pp) |
|---|---|---|---|
| `commodity_description` | 100.0% | 100.0% | 0.0 |
| `declared_value_usd` | 100.0% | 100.0% | 0.0 |
| `destination` | 98.5% | 98.5% | 0.0 |
| `gross_weight_kg` | 98.5% | 100.0% | +1.5 |
| `hs_code_guess` | 100.0% | 100.0% | 0.0 |
| `incoterm` | 98.5% | 100.0% | +1.5 |
| `origin` | 98.5% | 100.0% | +1.5 |
| `requested_ship_date` | 97.0% | 98.5% | +1.5 |
| **is_quote_request** | 98.7% | 98.7% | 0.0 |

## Escalation decision

| Metric | v1 (gemini-3.5-flash-lite) | v2 (gemini-3.5-flash-lite) |
|---|---|---|
| Decision accuracy | 96.0% | 98.7% |
| auto_quote labelled, auto_quote predicted | 43 | 42 |
| auto_quote labelled, escalate predicted | 0 | 1 |
| escalate labelled, auto_quote predicted | 3 | 0 |
| escalate labelled, escalate predicted | 29 | 32 |
| Expected-reason hit rate | 87.5% | 87.5% |

## Cost and latency

| Metric | v1 (gemini-3.5-flash-lite) | v2 (gemini-3.5-flash-lite) |
|---|---|---|
| Cost per run | $0.00000 | $0.00000 |
| Total run cost | $0.000 | $0.000 |
| Latency mean | 3.748s | 7.235s |
| Latency p50 | 3.453s | 6.842s |
| Latency p95 | 5.409s | 10.472s |
| Tool calls per run | 0.15 | 2.57 |

## Decision changes

- Fixed by v2: c069, c070, c071
- Newly wrong in v2: c063
- Wrong in both: none

### Regressions in detail

- `c063` ['messy', 'terse']: expected **auto_quote**, got **escalate** (lane:unknown_place)
