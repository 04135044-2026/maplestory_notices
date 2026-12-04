"""Announcement-wide dates used only to supplement uncertain display states."""

import re
from functools import lru_cache

from app.node_backup.html import clean, review_blocks
from app.period_reference import inferred_range, reference_date
from app.periods import SOURCE_DATE, date_range


@lru_cache(maxsize=128)
def announcement_period(html, published=None):
    soup, pairs = review_blocks(html)
    root = soup.select_one(".content, .bulletin_main")
    if root is None:
        return None
    candidates = []
    for node, block in pairs:
        pane = node
        while pane.parent is not root and pane.parent is not None:
            pane = pane.parent
        label = pane.find("h3", recursive=False) if pane is not root else None
        if (
            not label
            or node is label
            or not re.fullmatch(r"活動(?:時間|期間)[：:]?", clean(label.get_text()))
        ):
            continue
        matches = list(SOURCE_DATE.finditer(block["text"]))
        if len(matches) != 2 or not all(m[1] for m in matches):
            continue
        if any(int(m[1]) in {1900, 2100} for m in matches):
            continue
        value = date_range({"id": block["id"], "text": block["text"]}, [])
        if value.get("start") and value.get("end"):
            candidates.append(value)
    if candidates:
        return candidates[0] if len(candidates) == 1 else None
    # A placeholder header supplies no year. Only a unique local activity range
    # can stand in for the whole notice; conflicting sections stay uncertain.
    if not re.search(r"1900/.*2100/", clean(root.get_text(" "))):
        return None
    reference = reference_date(html, published)
    inferred = {}
    for _, block in pairs:
        if not re.match(r"^活動(?:日期|期間|時間)[：:]", block["text"]):
            continue
        value = inferred_range({"id": block["id"], "text": block["text"]}, reference)
        if value.get("start") and value.get("end"):
            inferred[(value["start"]["date"], value["end"]["date"])] = value
    return next(iter(inferred.values())) if len(inferred) == 1 else None


def with_announcement(periods, whole):
    return {**periods, "announcement": whole} if whole else periods
