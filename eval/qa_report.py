"""Aggregate immutable QA runs without model calls or question selection."""

import argparse
import json
from pathlib import Path

from scoring import score_answer, score_pipeline, summarize


def details(root):
    return [
        {**json.loads(line), "run": path.parent.name}
        for path in sorted(root.glob("*/details.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def attempts(rows):
    result = {
        "primary_answers": 0,
        "fallback_answers": 0,
        "retry_or_switch_ids": [],
        "actual_models": {},
        "attempts": 0,
        "failed_request_ids": [],
    }
    for row in rows:
        trace = row["response"].get("trace", {})
        history = trace.get("generation_attempts", [])
        result["attempts"] += len(history)
        if len(history) > 1:
            result["retry_or_switch_ids"].append(row["id"])
        if row.get("error"):
            result["failed_request_ids"].append(row["id"])
            continue
        success = [a for a in history if a["success"]]
        if success:
            final = success[-1]
            result["fallback_answers" if final["fallback"] else "primary_answers"] += 1
            actual = final["actual_model"]
            result["actual_models"][actual] = result["actual_models"].get(actual, 0) + 1
    return result


def number(value):
    return "n/a" if value is None else f"{value:.6f}"


def citation_rows(rows, *, corrected):
    """Rescore a copy; the frozen question rows and model output stay unchanged."""
    rescored = []
    for row in rows:
        response = row["response"]
        citations = response.get("trace", {}).get(
            "model_citations", response.get("citations", [])
        )
        if corrected:
            provided = (
                {bid for fact in response.get("facts", []) for bid in fact["block_ids"]}
                if response.get("refused") is not True
                else set()
            )
            citations = [c for c in citations if c.get("block_id") in provided]
        response = {**response, "citations": citations}
        scorer = score_answer if row["level"] == "answer" else score_pipeline
        rescored.append(
            {
                **row,
                "response": response,
                "score": scorer(row, response, row.get("error")),
            }
        )
    return rescored


def rejection_breakdown(rows):
    full, partial = [], []
    for row in rows:
        if row["level"] != "pipeline" or not row["answerable"] or row.get("error"):
            continue
        response = row["response"]
        if response.get("refused") is True or not response.get("facts"):
            full.append(row["id"])
        elif response.get("incomplete") is True:
            partial.append(row["id"])
    return {"full_refusal_ids": sorted(full), "partial_incomplete_ids": sorted(partial)}


def citation_pair(metrics):
    return (
        f"{number(metrics['source_id_precision_micro'])} / "
        f"{number(metrics['source_id_precision_macro'])}"
    )


def recovery(root, current):
    replays = []
    for path in sorted(root.glob("*/recovery-history.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            entry = json.loads(line)
            previous = entry["previous"]
            replays.append(
                {
                    "group": path.parent.name,
                    "id": entry["id"],
                    "previous_round": entry["recovery_round"],
                    "error": previous.get("error"),
                    "attempts": previous.get("response", {})
                    .get("trace", {})
                    .get("generation_attempts", []),
                }
            )
    stops = {}
    for path in sorted(root.glob("*/quota-stops.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            entry = json.loads(line)
            stops[entry["time"]] = {
                "time": entry["time"],
                "questions": [
                    {
                        "group": r["group"],
                        "id": r["id"],
                        "attempts": r["response"]
                        .get("trace", {})
                        .get("generation_attempts", []),
                    }
                    for r in entry["questions"]
                ],
            }
    return {
        "service_replay_history": replays,
        "final_recovery_rounds": [
            {"group": r["run"], "id": r["id"], "rounds": r.get("recovery_round", 0)}
            for r in current
            if r.get("recovery_round", 0)
        ],
        "quota_stop_count": len(stops),
        "quota_stops": list(stops.values()),
    }


def report(root, node):
    comparison = {}
    for provider in ("gemini", "codex"):
        rows = details(root / provider)
        if len(rows) != 83 or len({(r["level"], r["id"]) for r in rows}) != 83:
            raise ValueError(
                "Each provider needs all 25 answer and 58 pipeline questions"
            )
        registered_rows = citation_rows(rows, corrected=False)
        corrected_rows = citation_rows(rows, corrected=True)
        metrics = summarize(registered_rows)
        corrected = summarize(corrected_rows)
        # Missing retrieval telemetry on errors does not prove a retrieval miss.
        unknown = {
            r["id"]
            for r in rows
            if r["level"] == "pipeline"
            and r["answerable"]
            and r.get("error")
            and "methods" not in r["response"].get("trace", {})
        }
        for result in (metrics, corrected):
            diagnostic = result["pipeline"]["diagnostics"]
            diagnostic["unobserved_due_to_error"] = sorted(unknown)
            diagnostic["expected_not_in_top5"] = [
                qid for qid in diagnostic["expected_not_in_top5"] if qid not in unknown
            ]
        comparison[provider] = {
            "metrics": metrics,
            "corrected_metrics": corrected,
            "rejection_breakdown": rejection_breakdown(rows),
            "generation": attempts(rows),
            "recovery": recovery(root / provider, rows),
        }
    comparison["node"] = json.loads(node.read_text(encoding="utf-8"))["metrics"][
        "answer"
    ]
    lines = [
        "# Issue 30: player QA evaluation",
        "",
        "## Single-activity answers",
        "",
        "| Provider | Pre-registered micro / macro | Corrected micro / macro | "
        "Incomplete ratio | Traps /2 | Errors |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for provider in ("gemini", "codex", "node"):
        metrics = (
            comparison[provider]
            if provider == "node"
            else comparison[provider]["metrics"]["answer"]
        )
        corrected_pair = (
            citation_pair(comparison[provider]["corrected_metrics"]["answer"])
            if provider != "node"
            else "n/a (unchanged Node baseline)"
        )
        lines.append(
            f"| {provider} | {citation_pair(metrics)} | "
            f"{corrected_pair} | "
            f"{number(metrics['incomplete_ratio'])} | "
            f"{metrics['correct_rejections']} | {metrics['errors']} |"
        )
    lines += [
        "",
        "## Complete pipeline",
        "",
        "| Provider | Original /2 | Supplement /16 | QA /4 | Total /22 | "
        "Full refusal | Partial + incomplete | Pre-registered micro / macro | "
        "Corrected micro / macro | Errors |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |",
    ]
    for provider in ("gemini", "codex"):
        metrics = comparison[provider]["metrics"]["pipeline"]
        groups = metrics["trap_groups"]
        ids = metrics["false_rejection_ids"]
        split = comparison[provider]["rejection_breakdown"]
        assert set(ids) == set(
            split["full_refusal_ids"] + split["partial_incomplete_ids"]
        )
        lines.append(
            f"| {provider} | {groups['q']['rejected']} | "
            f"{groups['s']['rejected']} | {groups['h']['rejected']} | "
            f"{metrics['correct_rejections']} | {len(split['full_refusal_ids'])} | "
            f"{len(split['partial_incomplete_ids'])} | "
            f"{citation_pair(metrics)} | "
            f"{citation_pair(comparison[provider]['corrected_metrics']['pipeline'])} | "
            f"{metrics['errors']} |"
        )
    lines += [
        "",
        "Issue 29 block threshold reference: 5/18 traps rejected, "
        "2 false rejections (q029, q039). QA adds four traps, so denominators differ.",
        "The defect was in the tested Python system, not in the scorer. Both citation "
        "columns use the unchanged scoring functions and the same recorded "
        "model output. "
        "Corrected citations retain only blocks of facts actually supplied; refusals "
        "have no citations. Codex used the old system and offline correction. Gemini "
        "used the corrected system; its pre-registered column reconstructs "
        "the original citations from trace.model_citations. "
        "The frozen Node baseline is unchanged.",
        "",
        "## Diagnostics and model attempts",
        "",
    ]
    for provider in ("gemini", "codex"):
        item = comparison[provider]
        lines += [
            f"### {provider}",
            "",
            "```json",
            json.dumps(
                {
                    "generation": item["generation"],
                    "recovery": item["recovery"],
                    "diagnostics": item["metrics"]["pipeline"]["diagnostics"],
                    "corrected_diagnostics": item["corrected_metrics"]["pipeline"][
                        "diagnostics"
                    ],
                    "rejection_breakdown": item["rejection_breakdown"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
        ]
    (root / "comparison.json").write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (root / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return comparison


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument(
        "--node",
        type=Path,
        default=Path("eval/results/node-baseline-2026-11-23-final/report.json"),
    )
    args = parser.parse_args()
    report(args.root, args.node)
