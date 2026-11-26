"""Offline threshold curves; labels never enter online retrieval."""

from fractions import Fraction


def rejected(detail, threshold):
    trace = detail["response"]["trace"]
    distance = trace["top1_distance"]
    return not trace["name_hit"] and (
        distance is None or threshold is not None and distance > threshold
    )


def choose_threshold(details):
    if not details or any(d.get("error") for d in details):
        raise ValueError("Threshold fitting requires complete, successful observations")
    if len({d["id"] for d in details}) != len(details):
        raise ValueError("Duplicate question IDs")
    positives = [d for d in details if d["answerable"]]
    traps = [d for d in details if not d["answerable"]]
    if not positives or not traps:
        raise ValueError("Both answerable and unanswerable questions are required")

    def point(threshold):
        scores = []
        false_rejections = []
        for d in positives:
            if rejected(d, threshold):
                scores.append(Fraction(0))
                false_rejections.append(d["id"])
            else:
                scores.append(
                    Fraction(
                        d["score"]["method"]["hits_at_5"],
                        min(len(set(d["expected_method_ids"])), 5),
                    )
                )
        recall = sum(scores) / len(positives)
        return {
            "threshold": threshold,
            "method_recall_at_5": float(recall),
            "recall_fraction": str(recall),
            "trap_rejections": sum(rejected(d, threshold) for d in traps),
            "false_rejection_ids": false_rejections,
        }

    baseline = point(None)
    cutpoints = sorted(
        {
            d["response"]["trace"]["top1_distance"]
            for d in details
            if d["response"]["trace"]["top1_distance"] is not None
        }
    )
    curve = [point(value) for value in cutpoints] + [baseline]
    minimum = Fraction(baseline["recall_fraction"]) - Fraction(1, 20)
    for index, row in enumerate(curve):
        row["index"] = index
        row["admissible"] = Fraction(row["recall_fraction"]) >= minimum
    selected = max(
        (r for r in curve if r["admissible"]),
        key=lambda r: (
            r["trap_rejections"],
            float("inf") if r["threshold"] is None else r["threshold"],
        ),
    )
    return {
        "baseline_recall": baseline["method_recall_at_5"],
        "maximum_drop": 0.05,
        "positive_questions": len(positives),
        "trap_questions": len(traps),
        "curve": curve,
        "selected": selected,
    }
