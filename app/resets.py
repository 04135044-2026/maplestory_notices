"""Deterministic reset rules from a method's official evidence, without I/O."""

import re
from datetime import datetime, time, timedelta

from app.periods import TAIPEI

WEEKDAYS = "一二三四五六日"
RESET_PATTERNS = {
    "schedule": re.compile(
        r"(?P<frequency>(?:每週(?:星期)?|[於在](?:星期|週))"
        r"(?P<weekday>[一二三四五六日天])|每日|每天)"
        r"\s*(?P<ampm>上午|下午|晚上|凌晨|中午)?\s*"
        r"(?P<hour>\d{1,2})(?:[:：](?P<minute>\d{2})|點)"
        r"(?!\d|[:：])"
    ),
    "action": re.compile(r"進行初始化|初始化|重置|增加\s*[\d,]+\s*[次個點隻]"),
    "first": re.compile(
        r"活動首[周週]除外|首個(?:週|星期)([一二三四五六日天])"
        r"(除外|不會初始化|也會初始化)"
    ),
    "exclude": re.compile(
        r"不會|不再|不重置|不初始化|取消|停用|UTC|GMT|"
        r"初始化票券|初始化卷軸|技能初始化|未正常初始化",
        re.I,
    ),
}


def reset_spans(text):
    """Return display offsets using the calendar's shared recognition patterns.

    Mask first-week clauses to preserve offsets in the original text. This
    projection has no effect on calendar rule output.
    """
    spans = []
    for sentence in re.finditer(r"[^。；;\n!?！？]+", text):
        prose = sentence[0]
        first = list(RESET_PATTERNS["first"].finditer(prose))
        cleaned = RESET_PATTERNS["first"].sub(lambda m: " " * len(m[0]), prose)
        if RESET_PATTERNS["exclude"].search(cleaned):
            continue
        for match in first:
            start, end = match.span()
            if prose[:start].endswith("活動開始後的"):
                start -= len("活動開始後的")
            if start and end < len(prose):
                if (prose[start - 1], prose[end]) in {("(", ")"), ("（", "）")}:
                    start, end = start - 1, end + 1
            spans.append((sentence.start() + start, sentence.start() + end))
        schedules = list(RESET_PATTERNS["schedule"].finditer(cleaned))
        for index, schedule in enumerate(schedules):
            if schedule["frequency"].startswith(("於", "在")) and "每週" not in cleaned:
                continue
            if int(schedule["hour"]) > 23 or int(schedule["minute"] or 0) > 59:
                continue
            stop = (
                schedules[index + 1].start()
                if index + 1 < len(schedules)
                else len(prose)
            )
            action = RESET_PATTERNS["action"].search(cleaned, schedule.end(), stop)
            if action:
                spans.append(
                    (
                        sentence.start() + schedule.start(),
                        sentence.start() + action.end(),
                    )
                )
    return spans


def _endpoint(point, *, end=False):
    if not point:
        return None
    try:
        if point.get("exact") is not None:
            return datetime.fromtimestamp(point["exact"] / 1000, TAIPEI)
        day = datetime.fromisoformat(point["date"]).date()
        return datetime.combine(day, time.max if end else time.min, TAIPEI)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def reset_rules(sources, participation, *, period_conflict=False):
    """Return rules and unresolved first-week conflicts; never mutate evidence.

    Each rule keeps all merged subjects/actions and their exact source sentences.
    Date-only bounds include the whole Taipei day. Phases stay separate ranges.
    """
    prose = [
        s
        for s in sources
        if s.get("kind") != "table"
        and not any(k in (s.get("structure") or {}) for k in ("rows", "table"))
    ]
    first_rules = [
        (match, source)
        for source in prose
        for match in RESET_PATTERNS["first"].finditer(source.get("text", ""))
    ]
    rules, pending, seen_pending = {}, [], set()
    for source in prose:
        for sentence in re.split(r"[。；;\n!?！？]", source.get("text", "")):
            sentence = sentence.strip()
            cleaned = RESET_PATTERNS["first"].sub("", sentence)
            if RESET_PATTERNS["exclude"].search(cleaned):
                continue
            schedules = list(RESET_PATTERNS["schedule"].finditer(cleaned))
            for index, schedule in enumerate(schedules):
                if (
                    schedule["frequency"].startswith(("於", "在"))
                    and "每週" not in cleaned
                ):
                    continue
                stop = (
                    schedules[index + 1].start()
                    if index + 1 < len(schedules)
                    else len(cleaned)
                )
                action = RESET_PATTERNS["action"].search(cleaned, schedule.end(), stop)
                if not action:
                    continue
                hour, minute = int(schedule["hour"]), int(schedule["minute"] or 0)
                if hour > 23 or minute > 59:
                    continue
                ampm = schedule["ampm"]
                if ampm:
                    if not 1 <= hour <= 12:
                        if not (ampm == "凌晨" and hour == 0):
                            continue
                    hour %= 12
                    if ampm in ("下午", "晚上", "中午"):
                        hour += 12
                weekday = schedule["weekday"]
                weekday = (
                    WEEKDAYS.index(weekday.replace("天", "日")) if weekday else None
                )
                frequency = "WEEKLY" if weekday is not None else "DAILY"
                applicable = first_rules if frequency == "WEEKLY" else []
                conflict = any(
                    match[1] and WEEKDAYS.index(match[1].replace("天", "日")) != weekday
                    for match, _ in applicable
                )
                modes = {
                    "include" if m[2] == "也會初始化" else "skip" for m, _ in applicable
                }
                if conflict or len(modes) > 1:
                    key = (source.get("source_id"), sentence)
                    if key not in seen_pending:
                        seen_pending.add(key)
                        pending.append(
                            {
                                "source": source,
                                "text": sentence,
                                "reason": "首週規則與重置星期或規則不一致",
                            }
                        )
                    continue
                first_week = next(iter(modes), "unknown")
                prefix = re.sub(r"[會將於在，,\s]+$", "", cleaned[: schedule.start()])
                prefix = re.split(r"[，,、：:]", prefix)[-1]
                prefix = re.sub(r"^[^A-Za-z0-9\u4e00-\u9fff]+", "", prefix).strip()
                suffix = cleaned[schedule.end() : action.start()].strip(" ,，：:")
                suffix = re.sub(r"(?:會|將|進行)+$", "", suffix)
                subject = prefix or suffix or "公告未寫對象"
                if subject.endswith(("分為", "包含", "包括")):
                    subject = "公告未寫對象"
                detail = {
                    "subject": subject,
                    "action": "增加" + re.sub(r"\s", "", action[0][2:])
                    if action[0].startswith("增加")
                    else "初始化",
                    "source_id": source.get("source_id", source.get("id")),
                    "text": sentence,
                }
                if period_conflict:
                    key = (detail["source_id"], sentence)
                    if key not in seen_pending:
                        seen_pending.add(key)
                        pending.append(
                            {
                                "source": source,
                                "text": sentence,
                                "reason": "同一活動有多個不同的完整參加期間，"
                                "無法確認重置期間",
                            }
                        )
                    continue
                for part in participation.get("phases") or [participation]:
                    start = _endpoint(part.get("start"))
                    end = _endpoint(part.get("end"), end=True)
                    if not start or not end or start > end:
                        continue
                    first = start.replace(
                        hour=hour, minute=minute, second=0, microsecond=0
                    )
                    step = timedelta(days=7 if weekday is not None else 1)
                    if weekday is not None:
                        first += timedelta(days=(weekday - first.weekday()) % 7)
                    if first_week == "skip" or first <= start:
                        first += step
                    if first > end:
                        continue
                    key = (frequency, first, end)
                    rule = rules.setdefault(
                        key,
                        {
                            "frequency": frequency,
                            "first": first,
                            "until": end,
                            "weekday": weekday,
                            "time": f"{hour:02}:{minute:02}",
                            "first_week": {
                                "skip": "活動首週除外",
                                "include": "首週也會初始化",
                                "unknown": "首週：公告未寫",
                            }[first_week],
                            "details": [],
                            "first_week_sources": [s for _, s in applicable],
                        },
                    )
                    if detail not in rule["details"]:
                        rule["details"].append(detail)
    return {"rules": list(rules.values()), "pending": pending}


def _period_key(period):
    """Compare complete participation ranges by instants, not source labels."""
    ranges = []
    for part in period.get("phases") or [period]:
        start = _endpoint(part.get("start"))
        end = _endpoint(part.get("end"), end=True)
        if not start or not end or start > end:
            return None
        ranges.append((start, end))
    return tuple(sorted(ranges))


def method_reset_rules(record, method):
    """Resolve approved period precedence for calendar and future ICS callers.

    This projection never changes stored timelines or adopts shared reset text.
    Duplicate sibling ranges count once even if their evidence IDs differ.
    """
    own = method.get("timeline", {}).get("participation", {})
    activity = record.get("timeline", {}).get("participation", {})
    for period in (own, activity):
        if _period_key(period):
            return reset_rules(method.get("own_sources", []), period)
    siblings = {
        key: period
        for sibling in record.get("methods", [])
        if sibling["method_id"] != method["method_id"]
        if (period := sibling.get("timeline", {}).get("participation", {}))
        if (key := _period_key(period))
    }
    return reset_rules(
        method.get("own_sources", []),
        next(iter(siblings.values()), {}) if len(siblings) == 1 else {},
        period_conflict=len(siblings) > 1,
    )
