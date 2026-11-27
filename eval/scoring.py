"""Metrics are independent of the application and transport implementation."""

from statistics import mean


def unique_ids(results, field):
    return list(dict.fromkeys(row[field] for row in results if row.get(field)))


def ranking_score(ranked, expected):
    expected = set(expected)
    if not expected:
        raise ValueError("Answerable ranking questions need expected IDs")
    ranked = list(dict.fromkeys(ranked))
    hits = len(set(ranked[:5]) & expected)
    first = next((i for i, value in enumerate(ranked, 1) if value in expected), None)
    return {
        "recall_at_5": hits / min(len(expected), 5),
        "mrr": 1 / first if first else 0.0,
        "hits_at_5": hits,
        "first_relevant_rank": first,
    }


def score_search(question, response, error=None):
    results = response.get("results", []) if not error else []
    methods = unique_ids(results, "method_id")
    activities = unique_ids(results, "activity_id")
    scored = {"method_ids": methods, "activity_ids": activities}
    if question["answerable"]:
        scored["method"] = ranking_score(methods, question["expected_method_ids"])
        scored["activity"] = ranking_score(
            activities, question["expected_activity_ids"]
        )
    else:
        scored["correct_rejection"] = not error and (
            not results or response.get("not_found") is True
        )
    return scored


def score_answer(question, response, error=None):
    citations = (
        {
            (row.get("activity_id"), row.get("source_id"))
            for row in response.get("citations", [])
        }
        if not error
        else set()
    )
    expected = {
        (activity, source)
        for activity in question["expected_activity_ids"]
        for source in question["expected_source_ids"]
    }
    correct = len(citations & expected)
    incomplete = response.get("incomplete") is True and not error
    refused = not error and (
        incomplete or response.get("refused") is True or response.get("facts") == []
    )
    result = {
        "citation_correct": correct,
        "citation_total": len(citations),
        "source_id_precision": correct / len(citations) if citations else 0.0,
        "incomplete": bool(incomplete),
        "refused": bool(refused),
    }
    if not question["answerable"]:
        result["correct_rejection"] = bool(refused)
    return result


def summarize(details):
    summary = {"search": {}, "answer": {}}
    for mode in dict.fromkeys(d["mode"] for d in details if d["level"] == "search"):
        rows = [d for d in details if d["level"] == "search" and d["mode"] == mode]
        positive = [d for d in rows if d["answerable"]]
        negative = [d for d in rows if not d["answerable"]]
        metrics = {
            "questions": len(rows),
            "answerable": len(positive),
            "unanswerable": len(negative),
            "errors": sum(bool(d.get("error")) for d in rows),
        }
        for unit in ("method", "activity"):
            metrics[unit] = {
                key: mean(d["score"][unit][key] for d in positive) if positive else None
                for key in ("recall_at_5", "mrr")
            }
        metrics["correct_rejections"] = sum(
            d["score"]["correct_rejection"] for d in negative
        )
        metrics["rejection_accuracy"] = (
            metrics["correct_rejections"] / len(negative) if negative else None
        )
        metrics["retrieval_paths"] = {}
        for row in rows:
            path = row.get("response", {}).get("retrieval_path", "error")
            metrics["retrieval_paths"][path] = (
                metrics["retrieval_paths"].get(path, 0) + 1
            )
        summary["search"][mode] = metrics
    rows = [d for d in details if d["level"] == "answer"]
    if rows:
        correct = sum(d["score"]["citation_correct"] for d in rows)
        total = sum(d["score"]["citation_total"] for d in rows)
        negative = [d for d in rows if not d["answerable"]]
        summary["answer"] = {
            "questions": len(rows),
            "errors": sum(bool(d.get("error")) for d in rows),
            "citation_correct": correct,
            "citation_total": total,
            "source_id_precision_micro": correct / total if total else None,
            "source_id_precision_macro": mean(
                d["score"]["source_id_precision"] for d in rows
            ),
            "incomplete_count": sum(d["score"]["incomplete"] for d in rows),
            "incomplete_ratio": sum(d["score"]["incomplete"] for d in rows) / len(rows),
            "unanswerable": len(negative),
            "correct_rejections": sum(
                d["score"]["correct_rejection"] for d in negative
            ),
            "rejection_accuracy": mean(
                d["score"]["correct_rejection"] for d in negative
            )
            if negative
            else None,
        }
    pipeline = [d for d in details if d["level"] == "pipeline"]
    if pipeline:
        summary["pipeline"] = summarize_pipeline(pipeline)
    return summary


def score_pipeline(question, response, error=None):
    """Score canonical block citations; never confuse a failed call with refusal."""
    citations = response.get("citations", []) if not error else []
    expected_methods = set(question.get("expected_method_ids", []))
    expected_pairs = {
        (a, s)
        for a in question.get("expected_activity_ids", [])
        for s in question.get("expected_source_ids", [])
    }
    groups = {}
    for citation in citations:
        key = (citation.get("activity_id"), citation.get("block_id"))
        valid = citation.get("source_id") is not None and (
            citation.get("method_id") in expected_methods
            or (citation.get("activity_id"), citation.get("source_id"))
            in expected_pairs
        )
        groups[key] = groups.get(key, False) or valid
    correct, total = sum(groups.values()), len(groups)
    refused = not error and (
        response.get("refused") is True
        or response.get("incomplete") is True
        or response.get("facts") == []
    )
    methods = {r["method_id"] for r in response.get("trace", {}).get("methods", [])}
    return {
        "citation_correct": correct,
        "citation_total": total,
        "source_id_precision": correct / total if total else 0.0,
        "refused": bool(refused),
        "correct_rejection": bool(refused) and not question["answerable"],
        "false_rejection": bool(refused) and question["answerable"],
        "expected_in_top5": bool(methods & expected_methods),
    }


def summarize_pipeline(rows):
    positive = [d for d in rows if d["answerable"]]
    negative = [d for d in rows if not d["answerable"]]
    correct = sum(d["score"]["citation_correct"] for d in positive)
    total = sum(d["score"]["citation_total"] for d in positive)
    wrong = [
        d
        for d in positive
        if d.get("error")
        or d["score"]["false_rejection"]
        or not d["score"]["citation_correct"]
        or d["score"]["source_id_precision"] < 1
    ]
    return {
        "questions": len(rows),
        "errors": sum(bool(d.get("error")) for d in rows),
        "correct_rejections": sum(d["score"]["correct_rejection"] for d in negative),
        "trap_groups": {
            prefix: {
                "questions": sum(d["id"].startswith(prefix) for d in negative),
                "rejected": sum(
                    d["score"]["correct_rejection"]
                    for d in negative
                    if d["id"].startswith(prefix)
                ),
            }
            for prefix in ("q", "s", "h")
        },
        "false_rejection_ids": [
            d["id"] for d in positive if d["score"]["false_rejection"]
        ],
        "source_id_precision_micro": correct / total if total else 0.0,
        "source_id_precision_macro": mean(
            d["score"]["source_id_precision"] for d in positive
        )
        if positive
        else None,
        "diagnostics": {
            "expected_in_top5": [
                d["id"] for d in wrong if d["score"]["expected_in_top5"]
            ],
            "expected_not_in_top5": [
                d["id"] for d in wrong if not d["score"]["expected_in_top5"]
            ],
        },
    }
