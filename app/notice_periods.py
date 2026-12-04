"""Announcement-wide dates used only to supplement uncertain display states."""

import re
from functools import lru_cache

from app.node_backup.html import clean, review_blocks
from app.periods import SOURCE_DATE, date_range


@lru_cache(maxsize=128)
def announcement_period(html):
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
    return candidates[0] if len(candidates) == 1 else None


def with_announcement(periods, whole):
    return {**periods, "announcement": whole} if whole else periods
