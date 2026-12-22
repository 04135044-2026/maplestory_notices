"""Pure official recurrence parsing and independently sourced anchor validation.

Persistence and activity/calendar projection are deliberately separate callers.
"""

import re
from datetime import datetime, timedelta

from app.periods import TAIPEI

_DAY = "一二三四五六日"
_RULE = re.compile(
    r"以(?:兩|二|2)週為週期進行[，,\s]*星期([一二三四五六日天])"
    r"\s*(\d{1,2})(?:點|:(\d{2}))\s*[~～]\s*星期([一二三四五六日天])"
    r"\s*(\d{1,2})(?:點|:(\d{2}))"
)


def recurrence_rule(source):
    """Keep official evidence intact; never infer an anchor from publication."""
    match = _RULE.search(source.get("text", ""))
    if not match:
        return None
    start_day, sh, sm, end_day, eh, em = match.groups()
    sh, sm, eh, em = int(sh), int(sm or 0), int(eh), int(em or 0)
    if sh > 23 or eh > 23 or sm > 59 or em > 59:
        return None
    return {
        "weeks": 2,
        "start_weekday": _DAY.index(start_day.replace("天", "日")),
        "end_weekday": _DAY.index(end_day.replace("天", "日")),
        "start_time": f"{sh:02}:{sm:02}",
        "end_time": f"{eh:02}:{em:02}",
        "source": source,
    }


def occurrences(rule, anchor, start, end):
    """Return overlapping windows; missing or incompatible anchors stay unknown."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("Query clocks must include a timezone")
    if not rule or not anchor:
        return []
    if (
        anchor.get("timezone") != "Asia/Taipei"
        or anchor.get("source_type") != "maintainer"
        or not anchor.get("source_note")
    ):
        return []
    try:
        a, b = (datetime.fromisoformat(anchor[k]) for k in ("start", "end"))
        if a.tzinfo is None or b.tzinfo is None:
            return []
        a, b = a.astimezone(TAIPEI), b.astimezone(TAIPEI)
        if any(
            p.weekday() != rule[f"{side}_weekday"]
            or p.strftime("%H:%M") != rule[f"{side}_time"]
            or p.second
            or p.microsecond
            for p, side in ((a, "start"), (b, "end"))
        ):
            return []
        step = timedelta(weeks=rule["weeks"])
        if not timedelta(0) < b - a < timedelta(days=7):
            return []
    except (KeyError, TypeError, ValueError):
        return []
    offset = (start - b) // step
    a, b = a + offset * step, b + offset * step
    result = []
    while a < end:
        if b >= start:
            result.append((a, b))
        a, b = a + step, b + step
    return result
