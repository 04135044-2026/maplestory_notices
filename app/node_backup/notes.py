"""Capture display context; evidence remains in versioned original blocks."""

import re

from app.node_backup.html import ELIGIBILITY
from app.periods import timeline


def note_context(item, run_id):
    sources = item["sources"]

    def presentation(source):
        if not source:
            return None
        return {
            "text": source["text"],
            "source_id": source.get("original_id", source["id"]),
        }

    def qualification(scope):
        return next((s for s in scope if ELIGIBILITY.search(s["text"])), None)

    eligibility = item.get("eligibility") or qualification(item.get("local", []))
    shared = item.get("sharedEligibility")
    if item["template"].startswith("beanfun-eventad"):
        shared = shared or qualification(
            [s for s in sources if s.get("scope") == "版本共用條件與說明"]
        )
    makeup = [
        presentation(s)
        for s in item.get("local", [])
        if not s.get("rows")
        and re.search("補完|補簽|補領", s["text"])
        and re.search(r"\d{1,2}/\d{1,2}.*(?:維護後|起|開始|截止|為止)", s["text"])
    ]
    scopes = {}
    for method in [None, *[m for m in item["methods"] if m["kind"] == "method"]]:
        periods = timeline(item, method)
        scopes[method["id"] if method else "activity"] = {
            key: (periods[key].get("source") or {}).get("id")
            for key in ["participation", "opening", "claim", "effect"]
        }
    return {
        "eligibility": presentation(eligibility),
        "shared_eligibility": presentation(shared),
        "makeup": makeup,
        "period_sources": scopes,
        "source_order": [s.get("original_id", s["id"]) for s in sources],
        "fact_order": [],
        "agent_run_id": run_id,
    }
