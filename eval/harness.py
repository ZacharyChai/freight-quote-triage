"""Eval harness: run the labelled set through the agent and score it.

Graded per field, not as one blended number, because the failure modes are
different per field and a single accuracy figure hides all of them.

Labels are fixed in eval/cases/labelled_v1.jsonl before any model runs. If a
label turns out to be wrong, fix the label file and say so in the write-up -
do not adjust a grader until the number looks better.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent  # noqa: E402
import config  # noqa: E402
import triage as triage_rules  # noqa: E402

CASES = ROOT / "eval" / "cases" / "labelled_v1.jsonl"
RESULTS_DIR = ROOT / "eval" / "results"

NUMERIC_TOLERANCE = 0.01  # 1% relative, to absorb lb->kg rounding


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def grade_place(pred, label) -> bool:
    if label is None:
        return pred is None
    if pred is None:
        return False
    p, l = _norm(pred), _norm(label)
    if not p:
        return False
    # "Springfield, IL" vs "Springfield" and "Shenzhen, China" vs "Shenzhen"
    return p == l or p.startswith(l) or l.startswith(p)


def grade_hs(pred, label) -> bool:
    if label is None:
        return pred in (None, "")
    if pred in (None, ""):
        return False
    digits = "".join(ch for ch in str(pred) if ch.isdigit())[:4]
    accepted = label if isinstance(label, list) else [label]
    return digits in {str(a)[:4] for a in accepted}


def grade_incoterm(pred, label) -> bool:
    if label is None:
        return pred in (None, "")
    if pred in (None, ""):
        return False
    return str(pred).strip().upper() == str(label).strip().upper()


def grade_number(pred, label) -> bool:
    if label is None:
        return pred is None
    if not isinstance(pred, (int, float)):
        return False
    if label == 0:
        return abs(pred) < 1e-9
    return abs(pred - label) / abs(label) <= NUMERIC_TOLERANCE


def grade_date(pred, label) -> bool:
    if label is None:
        return pred in (None, "")
    if pred in (None, ""):
        return False
    match = re.search(r"\d{4}-\d{2}-\d{2}", str(pred))
    return bool(match) and match.group(0) == label


def grade_keywords(pred, label) -> bool | None:
    """None means 'not graded' - used when the label lists no keywords."""
    if not label:
        return None
    if pred in (None, ""):
        return False
    text = _norm(pred)
    return any(_norm(k) in text for k in label)


FIELD_GRADERS = {
    "origin": ("origin", grade_place),
    "destination": ("destination", grade_place),
    "commodity_description": ("commodity_keywords", grade_keywords),
    "hs_code_guess": ("hs_code_guess", grade_hs),
    "incoterm": ("incoterm", grade_incoterm),
    "gross_weight_kg": ("gross_weight_kg", grade_number),
    "declared_value_usd": ("declared_value_usd", grade_number),
    "requested_ship_date": ("requested_ship_date", grade_date),
}


def flatten_message(msg: dict) -> str:
    return f"From: {msg['from']}\nSubject: {msg['subject']}\n\n{msg['body']}"


def run_case(case: dict, prompt_version: str, model: str) -> dict:
    run = agent.run_extraction(flatten_message(case["message"]), prompt_version, model)
    record = {
        "id": case["id"],
        "tags": case["tags"],
        "error": run.error,
        "latency_s": round(run.latency_s, 3),
        # Wall-clock includes time spent waiting on the provider's per-minute
        # quota, which says nothing about the model. Report both.
        "throttle_wait_s": round(run.throttle_wait_s, 2),
        "model_latency_s": round(max(0.0, run.latency_s - run.throttle_wait_s), 3),
        "rate_limit_hits": run.rate_limit_hits,
        "cost_usd": run.cost_usd,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "api_turns": run.api_turns,
        "tool_calls": [tc["name"] for tc in run.tool_calls],
        "extraction": run.extraction,
    }

    if run.extraction is None:
        record.update({"decision": None, "reasons": ["extraction_failed"], "field_grades": {}})
        return record

    verdict = triage_rules.triage(run.extraction)
    record["decision"] = verdict["decision"]
    record["reasons"] = verdict["reasons"]
    record["quote_usd"] = (verdict["quote"] or {}).get("landed_cost_usd")

    label = case["label"]
    record["is_quote_request_correct"] = (
        run.extraction.get("is_quote_request") == label["is_quote_request"]
    )

    grades: dict[str, bool | None] = {}
    if case.get("grade_fields", True):
        predicted = run.extraction.get("fields", {})
        for field, (label_key, grader) in FIELD_GRADERS.items():
            if label_key not in label["fields"]:
                continue
            pred = (predicted.get(field) or {}).get("value")
            grades[field] = grader(pred, label["fields"][label_key])
    record["field_grades"] = grades
    return record


def summarize(records: list[dict], cases: dict[str, dict]) -> dict:
    per_field: dict[str, dict[str, int]] = {}
    for rec in records:
        for field, ok in rec["field_grades"].items():
            if ok is None:
                continue
            bucket = per_field.setdefault(field, {"correct": 0, "graded": 0})
            bucket["graded"] += 1
            bucket["correct"] += int(ok)

    matrix = {
        ("auto_quote", "auto_quote"): 0,
        ("auto_quote", "escalate"): 0,
        ("escalate", "auto_quote"): 0,
        ("escalate", "escalate"): 0,
    }
    decision_errors, unresolved = [], []
    for rec in records:
        expected = cases[rec["id"]]["label"]["expected_decision"]
        actual = rec["decision"]
        if actual is None:
            unresolved.append(rec["id"])
            continue
        matrix[(expected, actual)] += 1
        if expected != actual:
            decision_errors.append(
                {
                    "id": rec["id"],
                    "tags": rec["tags"],
                    "expected": expected,
                    "actual": actual,
                    "reasons": rec["reasons"],
                }
            )

    reason_hits = 0
    reason_graded = 0
    for rec in records:
        expected_reasons = cases[rec["id"]]["label"].get("expected_reasons") or []
        if not expected_reasons or rec["decision"] is None:
            continue
        reason_graded += 1
        reason_hits += int(any(r in rec["reasons"] for r in expected_reasons))

    latencies = [r["model_latency_s"] for r in records if r["error"] is None]
    wall = [r["latency_s"] for r in records if r["error"] is None]
    quote_flags = [r for r in records if "is_quote_request_correct" in r]

    return {
        "n_cases": len(records),
        "errors": [r["id"] for r in records if r["error"]],
        "unresolved": unresolved,
        "per_field_accuracy": {
            f: {
                "accuracy": round(v["correct"] / v["graded"], 4) if v["graded"] else None,
                "correct": v["correct"],
                "graded": v["graded"],
            }
            for f, v in sorted(per_field.items())
        },
        "is_quote_request_accuracy": (
            round(sum(r["is_quote_request_correct"] for r in quote_flags) / len(quote_flags), 4)
            if quote_flags
            else None
        ),
        "decision_confusion_matrix": {f"{e}->{a}": n for (e, a), n in matrix.items()},
        "decision_accuracy": round(
            (matrix[("auto_quote", "auto_quote")] + matrix[("escalate", "escalate")])
            / max(1, sum(matrix.values())),
            4,
        ),
        "expected_reason_hit_rate": (
            round(reason_hits / reason_graded, 4) if reason_graded else None
        ),
        "decision_errors": decision_errors,
        "cost_usd_total": round(sum(r["cost_usd"] for r in records), 4),
        "cost_usd_per_run": round(sum(r["cost_usd"] for r in records) / max(1, len(records)), 6),
        "latency_s_mean": round(statistics.mean(latencies), 3) if latencies else None,
        "latency_s_p50": round(statistics.median(latencies), 3) if latencies else None,
        "latency_s_p95": (
            round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 3) if len(latencies) >= 20 else None
        ),
        "tool_calls_per_run": round(
            sum(len(r["tool_calls"]) for r in records) / max(1, len(records)), 2
        ),
        "wall_latency_s_mean": round(statistics.mean(wall), 3) if wall else None,
        "throttle_wait_s_total": round(sum(r["throttle_wait_s"] for r in records), 1),
        "rate_limit_hits_total": sum(r["rate_limit_hits"] for r in records),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt-version", default="v1")
    parser.add_argument("--model", default=config.MODEL)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--limit", type=int, default=None, help="run only the first N cases")
    parser.add_argument("--tag", default=None, help="run only cases carrying this tag")
    args = parser.parse_args()

    rows = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.tag:
        rows = [r for r in rows if args.tag in r["tags"]]
    if args.limit:
        rows = rows[: args.limit]
    cases = {r["id"]: r for r in rows}

    print(f"running {len(rows)} cases | prompt {args.prompt_version} | model {args.model}", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        records = list(pool.map(lambda c: run_case(c, args.prompt_version, args.model), rows))
    records.sort(key=lambda r: r["id"])

    summary = summarize(records, cases)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"{args.prompt_version}_{args.model}_{stamp}.json"
    out.write_text(
        json.dumps(
            {
                "prompt_version": args.prompt_version,
                "model": args.model,
                "run_at": stamp,
                "config": {
                    "confidence_floor": config.CONFIDENCE_FLOOR,
                    "value_ceiling_usd": config.AUTO_QUOTE_VALUE_CEILING_USD,
                    "required_fields": list(config.REQUIRED_FIELDS),
                },
                "summary": summary,
                "records": records,
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )

    print(f"\nwrote {out.relative_to(ROOT)}\n")
    print(f"decision accuracy      {summary['decision_accuracy']:.1%}")
    print(f"confusion matrix       {summary['decision_confusion_matrix']}")
    print(f"is_quote_request acc   {summary['is_quote_request_accuracy']}")
    print(f"expected-reason hits   {summary['expected_reason_hit_rate']}")
    print(f"cost/run               ${summary['cost_usd_per_run']:.5f}  (total ${summary['cost_usd_total']:.3f})")
    print(f"model latency m/p50/p95 {summary['latency_s_mean']}s / {summary['latency_s_p50']}s / {summary['latency_s_p95']}s")
    print(f"wall latency mean      {summary['wall_latency_s_mean']}s  (throttled {summary['throttle_wait_s_total']}s total, {summary['rate_limit_hits_total']} rate-limit hits)")
    print(f"tool calls per run     {summary['tool_calls_per_run']}")
    print("\nper-field accuracy")
    for field, stats in summary["per_field_accuracy"].items():
        print(f"  {field:<24} {stats['accuracy']:.1%}  ({stats['correct']}/{stats['graded']})")
    if summary["errors"]:
        print(f"\nerrored cases: {summary['errors']}")


if __name__ == "__main__":
    main()
