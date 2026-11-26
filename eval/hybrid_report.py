"""Compare completed observe/fit/confirm runs without executing retrieval."""

import argparse
import json
from pathlib import Path

from scoring import summarize


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def details(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def group(root, phase, composition):
    return [
        d
        for label in ["original", "supplement"]
        for d in details(root / phase / composition / label / "details.jsonl")
    ]


def identities(response):
    return [(r["activity_id"], r.get("method_id")) for r in response["results"]]


def summary_row(label, values):
    assert len({d["mode"] for d in values}) == 1
    mode = values[0]["mode"]
    metrics = summarize(values)["search"][mode]
    original = [d for d in values if not d["answerable"] and d["id"].startswith("q")]
    supplement = [d for d in values if not d["answerable"] and d["id"].startswith("s")]
    false = [
        d["id"]
        for d in values
        if d["answerable"]
        and (d["response"].get("not_found") or not d["response"]["results"])
    ]
    return {
        "label": label,
        "mode": mode,
        "metrics": metrics,
        "original_traps": sum(d["score"]["correct_rejection"] for d in original),
        "supplement_traps": sum(d["score"]["correct_rejection"] for d in supplement)
        if supplement
        else None,
        "total_traps": metrics["correct_rejections"] if supplement else None,
        "false_rejection_ids": false,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    root = args.root
    integrity = load(root / "integrity.json")
    assert integrity["complete"] and integrity["vector_cache_unchanged"]
    node = details(root.parent / "node-baseline-2026-11-23-final/details.jsonl")
    rows = [
        summary_row(
            "Node " + mode,
            [d for d in node if d["level"] == "search" and d["mode"] == mode],
        )
        for mode in ["semantic", "vector"]
    ]
    names = {}
    for composition in ["method", "block"]:
        observed = group(root, "unthresholded", composition)
        formal = group(root, "formal", composition)
        vector = [d for d in observed if d["mode"].startswith("vector:")]
        hybrid = [d for d in observed if d["mode"].startswith("hybrid:")]
        assert len(vector) == len(hybrid) == len(formal) == 54
        rows += [
            summary_row(composition + " vector / no threshold", vector),
            summary_row(composition + " hybrid / no threshold", hybrid),
            summary_row(composition + " hybrid / selected", formal),
        ]
        vmap = {d["id"]: d for d in vector}
        fmap = {d["id"]: d for d in formal}
        changed = []
        for d in hybrid:
            trace = d["response"]["trace"]
            if not trace["name_hit"]:
                continue
            threshold = fmap[d["id"]]["response"]["trace"]["threshold"]
            changed.append(
                {
                    "id": d["id"],
                    "name_results": trace["name_results"],
                    "changed_order": identities(d["response"])
                    != identities(vmap[d["id"]]["response"]),
                    "prevented_rejection": threshold is not None
                    and trace["top1_distance"] > threshold,
                }
            )
        names[composition] = changed
    report = {"rows": rows, "name_effects": names, "curves": load(root / "curves.json")}
    (root / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "| Variant | Method Recall@5 | Method MRR | Activity Recall@5 | "
        "Traps original /2 | Supplement /16 | Total /18 | False not-found count | "
        "False not-found IDs |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in rows:
        m = row["metrics"]
        lines.append(
            "| "
            + " | ".join(
                [
                    row["label"],
                    f"{m['method']['recall_at_5']:.6f}",
                    f"{m['method']['mrr']:.6f}",
                    f"{m['activity']['recall_at_5']:.6f}",
                    str(row["original_traps"]),
                    str(row["supplement_traps"])
                    if row["supplement_traps"] is not None
                    else "not run",
                    str(row["total_traps"])
                    if row["total_traps"] is not None
                    else "not run",
                    str(len(row["false_rejection_ids"])),
                    ", ".join(row["false_rejection_ids"]) or "none",
                ]
            )
            + " |"
        )
    lines += [
        "",
        "| Composition | Curve index (zero-based) | Threshold | Recall | "
        "Trap rejections | Admissible |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for composition, fit in report["curves"].items():
        selected = fit["selected"]["index"]
        indexes = sorted(
            {
                0,
                len(fit["curve"]) - 1,
                selected,
                max(0, selected - 1),
                max(0, selected - 2),
                min(len(fit["curve"]) - 1, selected + 1),
            }
        )
        for index in indexes:
            r = fit["curve"][index]
            lines.append(
                f"| {composition} | {index} | {r['threshold']!r} | "
                f"{r['method_recall_at_5']:.6f} | {r['trap_rejections']} | "
                f"{r['admissible']} |"
            )
    (root / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(
        json.dumps(
            {
                "name_effects": names,
                "nearest": {c: f["distances"] for c, f in report["curves"].items()},
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
