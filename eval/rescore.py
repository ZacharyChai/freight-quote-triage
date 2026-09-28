"""Re-grade a saved eval run against the current labels.

When a label is corrected, the old run's stored extractions are still valid -
only the grading changes. Re-scoring offline keeps the comparison honest (same
model outputs, new labels) and costs no API quota.

    python eval/rescore.py eval/results/v1_gemini-3.5-flash-lite_*.json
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

LABEL_REVISION = 2


def regrade(record: dict, case: dict) -> dict:
    """Recompute a record's field grades from its stored extraction."""
    extraction = record.get("extraction")
    if not extraction:
        record["field_grades"] = {}
        return record

    label = case["label"]
    record["is_quote_request_correct"] = (
        extraction.get("is_quote_request") == label["is_quote_request"]
    )

    grades: dict[str, bool | None] = {}
    if case.get("grade_fields", True):
        predicted = extraction.get("fields", {})
        for field, (label_key, grader) in harness.FIELD_GRADERS.items():
            if label_key not in label["fields"]:
                continue
            pred = (predicted.get(field) or {}).get("value")
            grades[field] = grader(pred, label["fields"][label_key])
    record["field_grades"] = grades
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+")
    parser.add_argument("--in-place", action="store_true", help="overwrite instead of writing .rescored.json")
    args = parser.parse_args()

    rows = [json.loads(line) for line in harness.CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = {r["id"]: r for r in rows}

    for path_str in args.results:
        path = Path(path_str)
        data = json.loads(path.read_text(encoding="utf-8"))
        records = [regrade(r, cases[r["id"]]) for r in data["records"] if r["id"] in cases]
        before = data["summary"]["decision_accuracy"]
        data["records"] = records
        data["summary"] = harness.summarize(records, cases)
        data["label_revision"] = LABEL_REVISION

        out = path if args.in_place else path.with_suffix(".rescored.json")
        out.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")

        s = data["summary"]
        print(f"\n{out.name}  (label revision {LABEL_REVISION})")
        print(f"  decision accuracy {before:.1%} -> {s['decision_accuracy']:.1%}")
        print("  per-field accuracy")
        for field, stats in s["per_field_accuracy"].items():
            print(f"    {field:<24} {stats['accuracy']:.1%}  ({stats['correct']}/{stats['graded']})")


if __name__ == "__main__":
    main()
