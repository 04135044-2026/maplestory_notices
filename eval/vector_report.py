"""Summarize completed Python retrieval runs and immutable Node references."""

import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(directory, label):
    report = load(directory / "report.json")
    details = [
        json.loads(line)
        for line in (directory / "details.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    result = []
    for mode, metrics in report["metrics"]["search"].items():
        strata = {}
        for kind, agent in [("agent", True), ("other", False)]:
            subset = [
                d
                for d in details
                if d["mode"] == mode
                and d["answerable"]
                and any(mid.startswith("agent-") for mid in d["expected_method_ids"])
                == agent
            ]
            strata[kind] = {
                "questions": len(subset),
                "recall": mean(d["score"]["method"]["recall_at_5"] for d in subset)
                if subset
                else None,
            }
        result.append(
            {
                "label": "Python name search"
                if mode == "keyword" and label.startswith("Python ")
                else label,
                "mode": mode,
                "metrics": metrics,
                "strata": strata,
            }
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    root = args.root
    protected = load(root / "protected-before.json")
    after = {
        path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in protected
    }
    if protected != after:
        raise ValueError("Protected question, snapshot, scorer or Node results changed")
    (root / "protected-after.json").write_text(
        json.dumps(after, indent=2), encoding="utf-8"
    )
    baseline = root.parent / "node-baseline-2026-11-23-final"
    diagnostic = root.parent / "node-vector-all-2026-11-23"
    node_rows = {r["mode"]: r for r in rows(baseline, "Node baseline")}
    result = [node_rows[mode] for mode in ["semantic", "vector"]]
    result += rows(diagnostic, "Node diagnostic")
    performance = []
    python_rows = []
    for folder in [
        "e5-method",
        "e5-block",
        "bge-method",
        "bge-block",
        "gemma-method",
        "gemma-block",
    ]:
        path = root / folder
        python_rows += rows(path, "Python " + folder)
        performance.append({"group": folder, **load(path / "performance.json")})
    result += [r for r in python_rows if r["mode"] != "keyword"]
    result += [r for r in python_rows if r["mode"] == "keyword"]
    summary = {
        "rows": result,
        "performance": performance,
        "protected_files_unchanged": True,
    }
    (root / "comparison.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "| System / mode | Method Recall@5 | Method MRR | Activity Recall@5 | "
        "Activity MRR | Rejection (reference) | Agent recall | Other recall |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in result:
        m = row["metrics"]
        lines.append(
            "| "
            + " | ".join(
                [
                    row["label"] + " / " + row["mode"],
                    f"{m['method']['recall_at_5']:.6f}",
                    f"{m['method']['mrr']:.6f}",
                    f"{m['activity']['recall_at_5']:.6f}",
                    f"{m['activity']['mrr']:.6f}",
                    f"{m['correct_rejections']}/{m['unanswerable']}",
                    f"{row['strata']['agent']['recall']:.6f}",
                    f"{row['strata']['other']['recall']:.6f}",
                ]
            )
            + " |"
        )
    lines += [
        "",
        "| Group | Build seconds | Query mean seconds | Peak combined RSS MiB | "
        "Documents | Embedded / reused |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for p in performance:
        lines.append(
            f"| {p['group']} | {p['build_seconds']:.3f} | "
            f"{p['query_mean_seconds']:.3f} | "
            f"{p['sampled_peak_rss_bytes'] / 1024**2:.1f} | "
            f"{p['build']['documents']} | "
            f"{p['build']['embedded']} / {p['build']['reused']} |"
        )
    (root / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
