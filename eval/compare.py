"""Compare two eval runs on the same fixed case set and emit a markdown table.

    python eval/compare.py eval/results/v1_*.json eval/results/v2_*.json

Prints per-field accuracy side by side, the decision confusion matrices, cost
and latency, and the individual cases whose decision changed - which is the
part worth reading, because a flat headline number can hide an equal number of
regressions and improvements.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

import harness  # noqa: E402

CASES = ROOT / "eval" / "cases" / "labelled_v1.jsonl"


def load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pct(value) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def delta(a, b) -> str:
    if a is None or b is None:
        return "-"
    diff = (b - a) * 100
    if abs(diff) < 1e-9:
        return "0.0"
    return f"{diff:+.1f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    args = parser.parse_args()

    a, b = load(args.baseline), load(args.candidate)

    # A run that lost cases to a quota wall has not measured the same set. Score
    # both on the cases both completed, and say so, rather than comparing a
    # complete run against a partial one.
    rows = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = {r["id"]: r for r in rows}
    done_a = {r["id"] for r in a["records"] if not r["error"]}
    done_b = {r["id"] for r in b["records"] if not r["error"]}
    common = done_a & done_b
    dropped = (done_a | done_b) - common

    if dropped:
        a = dict(a, records=[r for r in a["records"] if r["id"] in common])
        b = dict(b, records=[r for r in b["records"] if r["id"] in common])
        a["summary"] = harness.summarize(a["records"], cases)
        b["summary"] = harness.summarize(b["records"], cases)

    sa, sb = a["summary"], b["summary"]
    label_a = f"{a['prompt_version']} ({a['model']})"
    label_b = f"{b['prompt_version']} ({b['model']})"

    lines: list[str] = []
    lines.append(f"# Prompt comparison: {label_a} vs {label_b}\n")
    lines.append(f"Fixed case set, {sa['n_cases']} labelled requests.\n")
    if dropped:
        lines.append(
            f"> Scored on the {len(common)} cases both runs completed. "
            f"{len(dropped)} case(s) excluded because at least one run failed them "
            f"on provider quota rather than on the model's answer: "
            f"{', '.join(sorted(dropped))}.\n"
        )

    lines.append("## Per-field extraction accuracy\n")
    lines.append(f"| Field | {label_a} | {label_b} | Delta (pp) |")
    lines.append("|---|---|---|---|")
    fields = sorted(set(sa["per_field_accuracy"]) | set(sb["per_field_accuracy"]))
    for field in fields:
        fa = sa["per_field_accuracy"].get(field, {}).get("accuracy")
        fb = sb["per_field_accuracy"].get(field, {}).get("accuracy")
        lines.append(f"| `{field}` | {pct(fa)} | {pct(fb)} | {delta(fa, fb)} |")
    lines.append(
        f"| **is_quote_request** | {pct(sa['is_quote_request_accuracy'])} | "
        f"{pct(sb['is_quote_request_accuracy'])} | "
        f"{delta(sa['is_quote_request_accuracy'], sb['is_quote_request_accuracy'])} |"
    )

    lines.append("\n## Escalation decision\n")
    lines.append(f"| Metric | {label_a} | {label_b} |")
    lines.append("|---|---|---|")
    lines.append(f"| Decision accuracy | {pct(sa['decision_accuracy'])} | {pct(sb['decision_accuracy'])} |")
    for key in ("auto_quote->auto_quote", "auto_quote->escalate", "escalate->auto_quote", "escalate->escalate"):
        nice = key.replace("->", " labelled, ") + " predicted"
        lines.append(f"| {nice} | {sa['decision_confusion_matrix'][key]} | {sb['decision_confusion_matrix'][key]} |")
    lines.append(
        f"| Expected-reason hit rate | {pct(sa['expected_reason_hit_rate'])} | {pct(sb['expected_reason_hit_rate'])} |"
    )

    lines.append("\n## Cost and latency\n")
    lines.append(f"| Metric | {label_a} | {label_b} |")
    lines.append("|---|---|---|")
    lines.append(f"| Cost per run | ${sa['cost_usd_per_run']:.5f} | ${sb['cost_usd_per_run']:.5f} |")
    lines.append(f"| Total run cost | ${sa['cost_usd_total']:.3f} | ${sb['cost_usd_total']:.3f} |")
    lines.append(f"| Latency mean | {sa['latency_s_mean']}s | {sb['latency_s_mean']}s |")
    lines.append(f"| Latency p50 | {sa['latency_s_p50']}s | {sb['latency_s_p50']}s |")
    lines.append(f"| Latency p95 | {sa['latency_s_p95']}s | {sb['latency_s_p95']}s |")
    lines.append(f"| Tool calls per run | {sa['tool_calls_per_run']} | {sb['tool_calls_per_run']} |")

    da = {r["id"]: r for r in sa["decision_errors"]}
    db = {r["id"]: r for r in sb["decision_errors"]}
    fixed = sorted(set(da) - set(db))
    broken = sorted(set(db) - set(da))
    still = sorted(set(da) & set(db))

    lines.append("\n## Decision changes\n")
    lines.append(f"- Fixed by {b['prompt_version']}: {', '.join(fixed) or 'none'}")
    lines.append(f"- Newly wrong in {b['prompt_version']}: {', '.join(broken) or 'none'}")
    lines.append(f"- Wrong in both: {', '.join(still) or 'none'}")

    if broken:
        lines.append("\n### Regressions in detail\n")
        for case_id in broken:
            row = db[case_id]
            lines.append(
                f"- `{case_id}` {row['tags']}: expected **{row['expected']}**, "
                f"got **{row['actual']}** ({', '.join(row['reasons']) or 'no reasons'})"
            )

    print("\n".join(lines))


if __name__ == "__main__":
    main()
