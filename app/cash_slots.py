"""Pure equipment slot matching; this never changes reward classification."""

import re
from collections import defaultdict

from app.search_terms import normalize_name

SUFFIX = re.compile(r"(?:兌換券|交換券|選擇券|選擇箱|箱子|箱)$")
SET_WORDS = ("套組", "套裝", "服裝套")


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
