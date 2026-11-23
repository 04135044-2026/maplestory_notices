"""Compare the unfiltered diagnostic with the preserved issue 06 baseline."""

import argparse
import hashlib
import json
from pathlib import Path


def compare_data(baseline, diagnostic, rows):
    for field, old, new in (
        ("questions", baseline["questions_sha256"], diagnostic["questions_sha256"]),
        ("snapshot", baseline["system"]["snapshot_sha256"], diagnostic["system"]["snapshot_sha256"]),
        ("clock", baseline["system"]["fixed_now"], diagnostic["system"]["fixed_now"]),
        ("embedding model", baseline["system"]["embedding_model"], diagnostic["system"]["embedding_model"]),
    ):
        if old != new:
            raise ValueError(f"Cannot compare different {field}")
    if not baseline["complete"] or not diagnostic["complete"]:
        raise ValueError("Comparison requires complete runs")
    if diagnostic["system"].get("generation_enabled") is not False:
        raise ValueError("Diagnostic must disable generation")
    if any(row["level"] != "search" or row["mode"] != "vector-all" or row.get("error")
           or row["response"].get("trace", {}).get("model_calls") for row in rows):
        raise ValueError("Diagnostic must contain successful search-only requests without generation")
    pools = diagnostic["system"]["candidate_pools"]
    filtered = set(pools["vector"]["activity_ids"])
    all_activities = set(pools["vector-all"]["activity_ids"])
    fully_excluded, rescued_top5, rescued_later, partial_rescues = [], [], [], []
    for row in rows:
        if not row["answerable"]:
            continue
        expected = set(row["expected_activity_ids"])
        excluded = expected - filtered
        if not expected <= all_activities:
            raise ValueError("Gold activity is missing even from the unfiltered pool")
        matched_top5 = set(row["score"]["activity_ids"][:5]) & excluded
        matched_any = set(row["score"]["activity_ids"]) & excluded
        record = {"id": row["id"], "question": row["question"],
                  "excluded_expected_activity_ids": sorted(excluded),
                  "matched_activity_ids_top5": sorted(matched_top5),
                  "matched_method_ids_top5": sorted(set(row["score"]["method_ids"][:5]) & set(row["expected_method_ids"])),
                  "method": row["score"]["method"], "activity": row["score"]["activity"]}
        if expected and not expected & filtered:
            fully_excluded.append(row["id"])
            if matched_top5:
                rescued_top5.append(record)
            elif matched_any:
                rescued_later.append(record)
        elif matched_top5:
            partial_rescues.append(record)
    return {
        "questions_sha256": diagnostic["questions_sha256"],
        "snapshot_sha256": diagnostic["system"]["snapshot_sha256"],
        "fixed_now": diagnostic["system"]["fixed_now"],
        "metrics": {"06 vector": baseline["metrics"]["search"]["vector"],
                    "06 semantic": baseline["metrics"]["search"]["semantic"],
                    "09 vector-all": diagnostic["metrics"]["search"]["vector-all"]},
        "candidate_activity_counts": {"06 vector": len(filtered), "09 vector-all": len(all_activities)},
        "fully_excluded_question_ids": fully_excluded,
        "rescued_activity_top5": rescued_top5,
        "rescued_only_after_activity_top5": rescued_later,
        "partial_exclusion_rescues_top5": partial_rescues,
        "generation_calls": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=Path("eval/results/node-baseline-2026-11-23-final"))
    parser.add_argument("--diagnostic", type=Path, required=True)
    args = parser.parse_args()
    baseline_bytes = (args.baseline / "report.json").read_bytes()
    diagnostic_bytes = (args.diagnostic / "report.json").read_bytes()
    baseline, diagnostic = json.loads(baseline_bytes), json.loads(diagnostic_bytes)
    rows = [json.loads(line) for line in (args.diagnostic / "details.jsonl").read_text(encoding="utf-8").splitlines()]
    comparison = compare_data(baseline, diagnostic, rows)
    comparison["baseline_report_sha256"] = hashlib.sha256(baseline_bytes).hexdigest()
    comparison["diagnostic_report_sha256"] = hashlib.sha256(diagnostic_bytes).hexdigest()
    (args.diagnostic / "comparison.json").write_text(json.dumps(comparison, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# Unfiltered vector diagnostic", "", "| Run | Method Recall@5 | Method MRR | Activity Recall@5 | Activity MRR | Rejection accuracy |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for name, metric in comparison["metrics"].items():
        lines.append(f"| {name} | {metric['method']['recall_at_5']:.6f} | {metric['method']['mrr']:.6f} | "
                     f"{metric['activity']['recall_at_5']:.6f} | {metric['activity']['mrr']:.6f} | {metric['rejection_accuracy']:.6f} |")
    lines.extend(["", "Candidate activity counts: " + json.dumps(comparison["candidate_activity_counts"]),
                  "Fully excluded positive questions in the old pool: " + ", ".join(comparison["fully_excluded_question_ids"]),
                  "New activity hits in top five: " + ", ".join(row["id"] for row in comparison["rescued_activity_top5"]),
                  "", "The 0.45 cosine-distance threshold, 12-result cap, document text/key construction, and embedding model are unchanged.",
                  "Only candidate status/claim-availability filtering is removed. This diagnoses filtering effects; representation, threshold and result cap still affect scores.",
                  "Generation calls: 0. The issue 06 baseline was read only.", ""])
    (args.diagnostic / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"candidate_activity_counts": comparison["candidate_activity_counts"],
                      "fully_excluded": len(comparison["fully_excluded_question_ids"]),
                      "rescued_top5": [r["id"] for r in comparison["rescued_activity_top5"]],
                      "metrics": comparison["metrics"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
