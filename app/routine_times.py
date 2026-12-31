"""Match routine sections and project participation while preserving evidence."""

import re
import unicodedata
from copy import deepcopy
from datetime import date

from app.node_backup.html import review_blocks
from app.periods import date_range

HEADING = re.compile(r"^[【〖](.+?)[】〗]")
CHAPTER = re.compile(r"^[一二三四五六七八九十]+、")
WAVE = re.compile(r"第(\d+)波活動時間")
RANGE = re.compile(
    r"^([^:：]*活動時間)\s*[:：]\s*"
    r"(\d{4}/\d{1,2}/\d{1,2}[^~～]*[~～]\s*"
    r"\d{4}/\d{1,2}/\d{1,2}"
    r"(?:\s*[（(].[）)])?\s*(?:\d{1,2}:\d{2}|維護[前後])?)"
)
SUPPLEMENT = re.compile(r"\d{1,2}/\d{1,2}|\d{1,2}:\d{2}|\d{1,2}\s*[點時]")
SIDES = ("start", "end")


def normalized(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def sections(html):
    result = []
    current = None
    shop = False
    for _, block in review_blocks(html)[1]:
        text = block["text"].strip()
        if CHAPTER.match(text):
            current = None
            shop = "商城" in text
        elif not shop and (heading := HEADING.match(text)):
            name = heading[1]
            current = {
                "name": name,
                "heading": text,
                "lines": [],
                "ranges": [],
                "names": {normalized(n) for n in [name, *re.split("[&＆]", name)]},
            }
            result.append(current)
        elif current is not None:
            current["lines"].append(text)
            if line := RANGE.match(text):
                period = date_range({"text": re.sub(r"[（(].[）)]", " ", line[2])}, [])
                if "start" in period and "end" in period:
                    current["ranges"].append(
                        {"label": line[1].strip(), "text": text, **points(period)}
                    )
    return result


def explanation(match, choice):
    if choice and choice["source"] == "manual":
        return "維護者確認的時間"
    if choice and choice["source"] == "page":
        return "維護者確認採用當時的活動頁 " + choice["origin"].get("page_url", "")
    evidence = choice["origin"] if choice else match
    notice = evidence["notice"]
    label = "維護者確認採用開機公告" if choice else "活動頁日期，開機公告補充時刻"
    return "\n".join(
        [
            label + " " + notice["url"],
            *evidence.get("selected_lines", evidence["original"]),
        ]
    )


def points(part):
    result = {side: part[side] for side in SIDES}
    if part.get("after_maintenance") or (
        part["start"]["exact"] is None
        and "維護後" in (part.get("source") or {}).get("text", "")
    ):
        result["after_maintenance"] = True
    return result


def ranges(page):
    if any(
        page.get(k)
        for k in ("permanent", "recurrence", "recurrence_pending", "deadline_only")
    ):
        return []
    parts = page.get("phases") or [page]
    if not all(p.get("start") and p.get("end") for p in parts):
        return []
    return [points(p) for p in parts]


def dates(parts):
    return [(p["start"]["date"], p["end"]["date"]) for p in parts]


def candidate(page, lines, own):
    if len(page) > 1:
        waves = [line for line in lines if WAVE.fullmatch(line["label"])]
        if len(waves) != len(page) or [
            int(WAVE.fullmatch(line["label"])[1]) for line in waves
        ] != list(range(1, len(page) + 1)):
            return None
        options = [waves]
    else:
        options = [[line] for line in lines if not WAVE.fullmatch(line["label"])]
    same = [parts for parts in options if dates(parts) == dates(page)]
    if same:
        for parts in same:
            if any(
                p[k]["exact"] is None and line[k]["exact"] is not None
                for p, line in zip(page, parts, strict=True)
                for k in SIDES
            ):
                return "same", parts
        return "same", same[0]
    if own:
        for parts in options:
            if len(parts) == 1 and parts[0]["label"] != "活動時間":
                continue
            if any(a <= d and c <= b for a, b in dates(page) for c, d in dates(parts)):
                return "different", parts
    return None


def match_activity(title, parent, period, notices):
    page = ranges(period)
    if not page:
        return None
    names = (normalized(title), normalized(parent))
    for notice in notices:
        for scope, name in zip(("own", "parent"), names, strict=True):
            matching = [s for s in notice["sections"] if name and name in s["names"]]
            if not matching:
                continue
            for section in matching:
                found = candidate(page, section["ranges"], scope == "own")
                if found:
                    status, lines = found
                    used = [line["text"] for line in lines]
                    if (
                        len(page) == 1
                        and status == "same"
                        and all(page[0][side]["exact"] is not None for side in SIDES)
                    ):
                        used = [
                            row["text"]
                            for row in section["ranges"]
                            if dates([row]) == dates(page)
                            and not WAVE.fullmatch(row["label"])
                        ]
                    return {
                        "status": status,
                        "scope": scope,
                        "page": page,
                        "routine": [points(line) for line in lines],
                        "notice": {k: v for k, v in notice.items() if k != "sections"},
                        "heading": section["heading"],
                        "name": section["name"],
                        "lines": section["lines"],
                        "original": used,
                        "selected_lines": [line["text"] for line in lines],
                        "supplements": [
                            line
                            for line in section["lines"]
                            if line not in used and SUPPLEMENT.search(line)
                        ],
                    }
            break
    return None


def effective(period, match, choice, *, activity_page=None):
    """Keep source identity and per-method precision. Only a decision replaces times."""
    page = ranges(period)
    if not match or not page:
        return period
    reference = activity_page if choice and activity_page is not None else match["page"]
    if dates(page) != dates(reference):
        return period
    if choice:
        selected = choice["selected"]
    elif match["status"] == "same":
        selected = match["routine"]
    else:
        return period
    if len(selected) != len(page):
        if not choice:
            return period
        # A maintainer's frozen waves survive later changes in the official wave count.
        period = {"source": period.get("source")}
        if len(selected) > 1:
            period["phases"] = [{"source": period["source"]} for _ in selected]
            if all(
                (
                    date.fromisoformat(b["start"]["date"])
                    - date.fromisoformat(a["end"]["date"])
                ).days
                == 1
                for a, b in zip(selected, selected[1:], strict=False)
            ):
                period.update(start=selected[0]["start"], end=selected[-1]["end"])
            else:
                period["phase_rule"] = "v2"
    result = deepcopy(period)
    parts = result.get("phases") or [result]
    for part, replacement in zip(parts, selected, strict=True):
        for side in SIDES:
            if choice or part[side]["exact"] is None:
                part[side] = replacement[side].copy()
                if side == "start":
                    if choice:
                        part.pop("after_maintenance", None)
                    if (
                        replacement.get("after_maintenance")
                        and part[side]["exact"] is None
                    ):
                        part["after_maintenance"] = True
    if result.get("phases"):
        for side, part in (("start", parts[0]), ("end", parts[-1])):
            if side in result:
                result[side] = part[side]

    if result == period and not choice:
        return period
    result["confirmed_time"] = choice["source"] if choice else "routine"
    result["time_source"] = explanation(match, choice)
    if result["confirmed_time"] == "routine":
        evidence = choice["origin"] if choice else match
        result["routine_url"] = evidence["notice"]["url"]
    for part in parts:
        part["confirmed_time"] = result["confirmed_time"]
    return result
