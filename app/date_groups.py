"""All-or-nothing dated official benefits, reusable by a future calendar."""

import re
from datetime import date

from app.summary_content import clause_kind

DAY = re.compile(r"^(\d{1,2})/(\d{1,2})$")
WEEKDAYS = "一二三四五六日"


def date_groups(sources, period):
    """Return ordered ISO dates and original IDs only with unambiguous years."""
    start, end = period.get("start", {}).get("date"), period.get("end", {}).get("date")
    if not start or not end:
        return None
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    groups, prelude = [], []
    for source in sources:
        if clause_kind(source["text"]):
            continue
        if not any(DAY.fullmatch(line.strip()) for line in source["text"].splitlines()):
            if source["text"].strip() or source.get("images"):
                (groups[-1]["sources"] if groups else prelude).append(source)
            continue
        # Splitting a multi-line block retains the ID on every displayed part.
        for line in source["text"].splitlines():
            line = line.strip()
            if not line:
                continue
            match = DAY.fullmatch(line)
            if match:
                candidates = []
                for year in range(first.year, last.year + 1):
                    try:
                        day = date(year, int(match[1]), int(match[2]))
                        if first <= day <= last:
                            candidates.append(day)
                    except ValueError:
                        continue
                if len(candidates) != 1:
                    return None
                day = candidates[0]
                if groups and day.isoformat() <= groups[-1]["date"]:
                    return None
                groups.append(
                    {
                        "date": day.isoformat(),
                        "label": f"{day.month}/{day.day}（{WEEKDAYS[day.weekday()]}）",
                        "source_id": source["source_id"],
                        "sources": [],
                    }
                )
            else:
                part = {**source, "text": line}
                (groups[-1]["sources"] if groups else prelude).append(part)
    if len(groups) < 2 or any(not g["sources"] for g in groups):
        return None
    return {"groups": groups, "prelude": prelude}
