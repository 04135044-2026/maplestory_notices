"""Pure equipment slot matching; this never changes reward classification."""

import re
from collections import defaultdict

from app.search_terms import normalize_name

SUFFIX = re.compile(r"(?:兌換券|交換券|選擇券|選擇箱|箱子|箱)$")
SET_WORDS = ("套組", "套裝", "服裝")
SET_NOTE = "套組內含，未逐件確認部位"
SLOT_WORDS = {
    **{
        s: (s,)
        for s in (
            "帽子",
            "上衣",
            "褲子",
            "套服",
            "鞋子",
            "手套",
            "披風",
            "武器",
            "臉飾",
            "眼飾",
            "耳環",
        )
    },
    "輔助武器": ("武器",),
    **dict.fromkeys(("衣服", "時裝", "服裝"), ("上衣", "褲子", "套服", "套組")),
}


def requested_slots(question):
    needle = normalize_name(question)
    slots = {
        slot for word, values in SLOT_WORDS.items() if word in needle for slot in values
    }
    if slots.intersection({"上衣", "褲子", "套服"}):
        slots.add("套組")
    return slots


def name_index(rows):
    result = defaultdict(set)
    for row in rows:
        result[row["normalized_name"]].add(row["slot"])
    return dict(result)


def match_slot(name, index):
    """Try exact, then one terminal suffix; ambiguous names never guess a slot."""
    key = normalize_name(name)
    for candidate, method in ((key, "exact"), (SUFFIX.sub("", key), "suffix")):
        slots = index.get(candidate, set())
        if len(slots) == 1:
            return dict(slot=next(iter(slots)), method=method)
        if len(slots) > 1:
            return dict(slot=None, method="ambiguous")
    if any(word in key for word in SET_WORDS):
        return dict(slot="套組", method="set")
    return dict(slot=None, method="unknown")
