"""Calendar export projection and RFC 5545 serialization, without I/O."""

import calendar
import hashlib
import json
from datetime import UTC, date, datetime, timedelta

from app.activity_titles import activity_title
from app.periods import TAIPEI
from app.resets import method_reset_rules

KINDS = (
    ("start", "開始", "participation", "start"),
    ("end", "截止", "participation", "end"),
    ("claim_open", "開始領獎", "claim", "start"),
    ("claim_end", "領獎截止", "claim", "end"),
    ("effect", "效果到期", "effect", "end"),
)
FREQUENCIES = (("WEEKLY", "每週重置提醒"), ("DAILY", "每日重置提醒"))
EMPTY_SELECTION = "請勾選至少一個在區段內有日期的活動，或同時勾選它的重置提醒。"


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def _points(timeline):
    for kind, label, name, side in KINDS:
        period = timeline.get(name, {})
        if kind == "claim_open" and not any(
            p.get(side) for p in period.get("phases") or [period]
        ):
            period = timeline.get("opening", {})
        for phase, part in enumerate(period.get("phases") or [period]):
            point = part.get(side)
            if not point:
                continue
            try:
                date.fromisoformat(point["date"])
                if point.get("exact") is not None:
                    datetime.fromtimestamp(point["exact"] / 1000, UTC)
            except (KeyError, ValueError, TypeError, OverflowError, OSError):
                continue
            yield {
                "kind": kind,
                "label": label,
                "phase": phase,
                "point": point,
                "source": part.get("source") or period.get("source") or {},
                **(
                    {"effective_period": period} if period.get("confirmed_time") else {}
                ),
            }


def export_activities(records, *, watched=False, notice=""):
    """Match the current filters; export full activity ranges across months."""
    activities = []
    for record in records:
        if (
            watched
            and not record.get("watched")
            or notice
            and record["notice_id"] != notice
        ):
            continue
        dates = [
            {**entry, "method_id": None, "method_title": ""}
            for entry in _points(record["timeline"])
        ]
        base = {(d["kind"], d["point"]["date"], d["point"].get("exact")) for d in dates}
        reminders = []
        for method in record.get("methods", []):
            for entry in _points(method["timeline"]):
                if (
                    entry["kind"],
                    entry["point"]["date"],
                    entry["point"].get("exact"),
                ) not in base:
                    dates.append(
                        {
                            **entry,
                            "method_id": method["method_id"],
                            "method_title": method["title"],
                        }
                    )
            reminders.extend(
                {
                    **rule,
                    "method_id": method["method_id"],
                    "method_title": method["title"],
                }
                for rule in method_reset_rules(record, method)["rules"]
            )
        activity = {
            k: record.get(k, "")
            for k in (
                "activity_id",
                "activity_title",
                "notice_id",
                "notice_title",
                "official_url",
            )
        }
        activity.update(dates=dates, reminders=reminders)
        recurrence = record["timeline"].get("participation", {}).get("recurrence")
        if recurrence:
            activity["recurrence"] = recurrence
        activity["version"] = _hash(
            sorted(
                (
                    d["method_id"] or "",
                    d["kind"],
                    d["phase"],
                    d["point"]["date"],
                    str(d["point"].get("exact")),
                )
                for d in dates
            )
        )
        if recurrence:
            activity["version"] = _hash([activity["version"], recurrence])
        activity["reminder_versions"] = {
            freq: _hash(
                sorted(
                    (r["method_id"], r["frequency"], r["first"], r["until"])
                    for r in reminders
                    if r["frequency"] == freq
                )
            )
            for freq, _ in FREQUENCIES
        }
        activity["options"] = [
            {
                "frequency": f,
                "label": label,
                "count": sum(r["frequency"] == f for r in reminders),
            }
            for f, label in FREQUENCIES
            if any(r["frequency"] == f for r in reminders)
        ]
        activities.append(activity)
    return activities


def export_changed(activity, previous):
    return bool(previous) and (
        activity["version"] != previous["version"]
        or any(
            activity["reminder_versions"].get(freq) != version
            for freq, version in previous["reminder_versions"].items()
        )
    )


def export_point_day(point):
    """Use the same Taipei date for export filtering and presentation."""
    return (
        datetime.fromtimestamp(point["exact"] / 1000, TAIPEI).date()
        if point.get("exact") is not None
        else date.fromisoformat(point["date"])
    )


def recurrence_end(now):
    today = now.astimezone(TAIPEI).date()
    month = today.month + 6
    year, month = today.year + (month - 1) // 12, (month - 1) % 12 + 1
    return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))


def clip_export_activity(activity, start=None, end=None, *, now=None):
    """Project inclusive Taipei dates without mutating the full-activity versions.

    Bounds are dates or None. Reminder occurrences always follow the original
    first occurrence, so overlapping exports share both their times and UIDs.
    Keep the original activity for history updates using export_record.
    """
    if start is not None and end is not None and start > end:
        raise ValueError("開始日期不能晚於結束日期。")

    def included(day):
        return (start is None or day >= start) and (end is None or day <= end)

    dates = []
    for entry in activity["dates"]:
        day = export_point_day(entry["point"])
        if included(day):
            dates.append(entry)

    reminders, seen = [], set()
    for rule in activity["reminders"]:
        occurrence = rule["first"].astimezone(TAIPEI)
        step = timedelta(days=7 if rule["frequency"] == "WEEKLY" else 1)
        if start is not None and occurrence.date() < start:
            # Jump by whole periods, preserving the rule's weekday and time.
            days = (start - occurrence.date()).days
            jump = ((days + step.days - 1) // step.days) * step.days
            if jump > (date.max - occurrence.date()).days:
                continue
            occurrence += timedelta(days=jump)
        candidates = rule.get("occurrences")
        if candidates is None:
            candidates = []
            while occurrence <= rule["until"] and (
                end is None or occurrence.date() <= end
            ):
                candidates.append(occurrence)
                # Avoid overflowing when the final occurrence is at date.max.
                if (date.max - occurrence.date()).days < step.days:
                    break
                occurrence += step
        occurrences = []
        for candidate in candidates:
            key = (rule["method_id"], rule["frequency"], candidate)
            if included(candidate.date()) and key not in seen:
                occurrences.append(candidate)
                seen.add(key)
        if occurrences:
            reminders.append({**rule, "occurrences": occurrences})

    sessions = []
    if activity.get("recurrence"):
        from app.recurrence_store import windows

        clock = now or datetime.now(TAIPEI)
        lower = (
            start
            or datetime.fromisoformat(
                activity["recurrence"]["anchor"]["not_before"]
            ).date()
        )
        upper = end or recurrence_end(clock)
        if lower <= upper:
            sessions = [
                (a, b)
                for a, b in windows(
                    {"recurrence": activity["recurrence"]},
                    datetime.combine(lower, datetime.min.time(), TAIPEI),
                    datetime.combine(
                        upper + timedelta(days=1), datetime.min.time(), TAIPEI
                    ),
                )
                if lower <= a.date() <= upper
            ]
    return {
        **activity,
        "sessions": sessions,
        "dates": dates,
        "reminders": reminders,
        "options": [
            {
                "frequency": frequency,
                "label": label,
                "count": sum(
                    len(rule["occurrences"])
                    for rule in reminders
                    if rule["frequency"] == frequency
                ),
            }
            for frequency, label in FREQUENCIES
            if any(rule["frequency"] == frequency for rule in reminders)
        ],
    }


def export_record(activity, selected, previous, now):
    available = {r["frequency"] for r in activity["reminders"]}
    versions = {
        freq: version
        for freq, version in (previous["reminder_versions"] if previous else {}).items()
        if freq in available
    }
    versions.update(
        {
            freq: activity["reminder_versions"][freq]
            for freq in selected
            if freq in available
        }
    )
    return {
        "activity_id": activity["activity_id"],
        "version": activity["version"],
        "reminder_versions": versions,
        "exported_at": now,
    }


def _text(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def _utc(value):
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _fold(line):
    parts, current, size = [], "", 0
    for character in line:
        width = len(character.encode("utf-8"))
        if size + width > 75:
            parts.append(current)
            current, size = " ", 1
        current += character
        size += width
    return "\r\n".join([*parts, current])


def event_period(entry):
    from app.periods import period_text

    if "effective_period" in entry:
        return period_text(entry["effective_period"])
    return entry["source"].get("text", "")


def export_calendar(activities, now, origin, options, *, start=None, end=None):
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Maple Notices//Calendar//ZH-TW",
        "CALSCALE:GREGORIAN",
    ]
    for activity in activities:
        activity = clip_export_activity(activity, start, end, now=now)
        aid = activity["activity_id"]

        def event(identity, title, description, start, extra=()):
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    "UID:" + _hash(identity)[:32] + "@maplestory-notices",
                    "DTSTAMP:" + _utc(now),
                    "SUMMARY:" + _text(title),
                    "DESCRIPTION:" + _text(description),
                    start,
                    *extra,
                    "END:VEVENT",
                ]
            )

        def description(mid, source, text, *, aid=aid, activity=activity):
            href = (
                origin.rstrip("/") + "/activities/" + aid + ("#" + mid if mid else "")
            )
            return "\n".join(
                [
                    "活動筆記 " + href,
                    "官方來源 "
                    + (
                        source.get("url")
                        or activity["official_url"]
                        or "https://maplestory.beanfun.com/"
                    ),
                    text,
                ]
            )

        for entry in activity["dates"]:
            point, mid = entry["point"], entry["method_id"]
            names = list(
                dict.fromkeys(
                    n
                    for n in (
                        activity["notice_title"],
                        activity["activity_title"],
                        entry["method_title"],
                    )
                    if n
                )
            )
            title = (
                entry["label"] + " · " + " › ".join(activity_title(n) for n in names)
            )
            dtstart = (
                "DTSTART:" + _utc(datetime.fromtimestamp(point["exact"] / 1000, UTC))
                if point.get("exact") is not None
                else "DTSTART;VALUE=DATE:" + point["date"].replace("-", "")
            )
            event(
                [aid, mid, entry["kind"], entry["phase"]],
                title,
                description(mid, entry["source"], event_period(entry)),
                dtstart,
            )
        for a, b in activity.get("sessions", []):
            from app.recurrence_store import inference_note

            value = activity["recurrence"]
            event(
                [aid, "recurrence", a.isoformat()],
                activity_title(activity["activity_title"]),
                description(
                    None,
                    value["rule"]["source"],
                    value["rule"]["source"]["text"]
                    + "\n"
                    + inference_note(value["anchor"]),
                ),
                "DTSTART:" + _utc(a),
                ["DTEND:" + _utc(b)],
            )
        for rule in activity["reminders"]:
            if rule["frequency"] not in options.get(aid, []):
                continue
            weekly = rule["frequency"] == "WEEKLY"
            increases = all(d["action"].startswith("增加") for d in rule["details"])
            label = ("每週" if weekly else "每日") + ("增加" if increases else "重置")
            names = dict.fromkeys(
                n for n in (activity["activity_title"], rule["method_title"]) if n
            )
            title = label + " · " + " › ".join(activity_title(n) for n in names)
            text = "\n".join(
                dict.fromkeys(
                    [
                        *(d["text"] for d in rule["details"]),
                        rule["first_week"],
                        *(s["text"] for s in rule["first_week_sources"]),
                    ]
                )
            )
            for occurrence in rule["occurrences"]:
                event(
                    [
                        aid,
                        rule["method_id"],
                        "reset-occurrence",
                        rule["frequency"],
                        occurrence.isoformat(),
                    ],
                    title,
                    description(rule["method_id"], {}, text),
                    "DTSTART:" + _utc(occurrence),
                    [
                        "BEGIN:VALARM",
                        "TRIGGER:PT0M",
                        "ACTION:DISPLAY",
                        "DESCRIPTION:" + _text(title),
                        "END:VALARM",
                    ],
                )
    return "\r\n".join(_fold(line) for line in [*lines, "END:VCALENDAR", ""])
