"""Calendar URL state and layout, kept outside the HTML template."""

import calendar
from datetime import date
from urllib.parse import urlencode

from app.calendar import month_start

KINDS = (
    ("recurrence", "隔週活動"),
    ("sunday", "星期天楓之谷"),
    ("reset", "每週重置"),
    ("start", "開始"),
    ("end", "截止"),
    ("claim_end", "領獎截止"),
)
WEEKDAYS = "一二三四五六日"


def calendar_selection(month, day, *, now):
    first = month_start(month, now=now)
    selected = None
    if day:
        try:
            selected = date.fromisoformat(day)
            if selected.isoformat() != day or selected.replace(day=1) != first:
                raise ValueError("Day is outside the displayed month")
        except (ValueError, TypeError):
            first, selected = month_start(None, now=now), None
    return first.strftime("%Y-%m"), selected.isoformat() if selected else ""


def present_calendar(
    data, *, day="", watched=False, notice="", expanded="", export_state=None
):
    first = date.fromisoformat(data["month"] + "-01")
    default_day = data["today"]
    if not data["days"].get(default_day):
        default_day = next(
            (
                value
                for value, events in sorted(data["days"].items())
                if value >= data["today"] and events
            ),
            default_day,
        )
    day = day or default_day
    weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(first.year, first.month)
    week_ids = [
        date(first.year, first.month, next(n for n in w if n)).isoformat()
        for w in weeks
    ]
    opened = (
        set(week_ids) if expanded == "all" else set(expanded.split(",")) & set(week_ids)
    )
    show_periods = bool(notice or opened) and expanded != "none"
    expanded_state = "none" if expanded == "none" else ",".join(sorted(opened))

    def url(**changes):
        state = dict(
            month=data["month"],
            day=day,
            watched="1" if watched else "",
            notice=notice,
            expanded=expanded_state,
        )
        state.update(export_state or {})
        state.update(changes)
        return "/calendar?" + urlencode({k: v for k, v in state.items() if v})

    rows = []
    for numbers, week_id in zip(weeks, week_ids, strict=True):
        dates = [date(first.year, first.month, n) for n in numbers if n]
        cells = []
        for n in numbers:
            if not n:
                cells.append(None)
                continue
            current = date(first.year, first.month, n).isoformat()
            daily = data["days"][current]
            counts = [
                {"kind": k, "label": label, "count": sum(e["kind"] == k for e in daily)}
                for k, label in KINDS
                if k not in ("sunday", "reset")
            ]
            cells.append(
                {
                    "date": current,
                    "number": n,
                    "url": url(day=current),
                    "label": f"{first.month}/{n} 活動清單",
                    "today": current == data["today"],
                    "selected": current == day,
                    "counts": [c for c in counts if c["count"]],
                    "sundays": [e for e in daily if e["kind"] == "sunday"],
                    "resets": [e for e in daily if e["kind"] == "reset"],
                    "reset_tip": "每週重置 "
                    + str(sum(e["kind"] == "reset" for e in daily))
                    + " 項\n"
                    + "\n".join(e["title"] for e in daily if e["kind"] == "reset"),
                }
            )
        bars = []
        week_start = dates[0].toordinal() - dates[0].weekday()
        week_end = week_start + 6
        for bar in data["bars"]:
            start, end = (
                date.fromisoformat(bar["start"]),
                date.fromisoformat(bar["end"]),
            )
            if start > dates[-1] or end < dates[0]:
                continue
            visible_start, visible_end = max(start, dates[0]), min(end, dates[-1])
            bars.append(
                {
                    **bar,
                    "column": visible_start.weekday() + 1,
                    "length": (visible_end - visible_start).days + 1,
                    "label": ("‹ " if start < dates[0] else "開始 · ")
                    + bar["title"]
                    + (" ›" if end > dates[-1] else " · 截止"),
                    "url": url(day=visible_start.isoformat(), notice=bar["notice_id"]),
                    "tooltip": (
                        f"{bar['title']} · {bar['start']}～{bar['end']}"
                        f" · {bar['description']}"
                    ),
                }
            )

        def priority(bar, week_start=week_start, week_end=week_end):
            start = date.fromisoformat(bar["start"]).toordinal()
            end = date.fromisoformat(bar["end"]).toordinal()
            duration = end - start + 1
            if week_start <= start <= week_end:
                return (0, start, duration)
            if end <= week_end and duration > 45:
                return (2, end, 0)
            return (1, duration, 0)

        # Stable sorting preserves catalogue order when priorities tie.
        bars.sort(key=priority)
        is_open = week_id in opened
        rows.append(
            {
                "cells": cells,
                "bars": (bars if is_open else bars[:3]) if show_periods else [],
                "hidden": max(0, len(bars) - 3) if show_periods else 0,
                "open": is_open,
                "expand_url": url(expanded=",".join(sorted(opened ^ {week_id}))),
            }
        )
    index = first.year * 12 + first.month - 1

    def neighbor(offset):
        year, month = divmod(index + offset, 12)
        return (
            url(month=f"{year:04d}-{month + 1:02d}", day="", expanded="")
            if 1 <= year <= 9999
            else None
        )

    def daily_panel(value):
        selected = date.fromisoformat(value)
        events = data["days"].get(value, [])
        parts = []
        for kind, label in KINDS:
            matching = [e for e in events if e["kind"] == kind]
            if not matching:
                continue
            text = f"{len(matching)} 項{label}"
            times = (
                {e.get("rule", {}).get("time") for e in matching}
                if kind == "reset"
                else set()
            )
            if len(times) == 1 and None not in times:
                text += "，都在 " + next(iter(times))
            parts.append(text)
        return {
            "day": value,
            "label": f"{selected.month}/{selected.day}"
            f"（{WEEKDAYS[selected.weekday()]}）",
            "summary": "；".join(parts) or "這天沒有活動。",
            "groups": [
                {
                    "kind": k,
                    "label": label,
                    "events": [e for e in events if e["kind"] == k],
                }
                for k, label in KINDS
                if k != "reset" or any(e["kind"] == k for e in events)
            ],
        }

    panels = [daily_panel(value) for value in data["days"]]
    selected = next((p for p in panels if p["day"] == day), None) or daily_panel(day)
    return {
        **data,
        "weeks": rows,
        "previous_url": neighbor(-1),
        "next_url": neighbor(1),
        "day": day,
        "default_day": default_day,
        "month_label": f"{first.year} 年 {first.month} 月",
        "previous_label": f"← {12 if first.month == 1 else first.month - 1} 月",
        "next_label": f"{1 if first.month == 12 else first.month + 1} 月 →",
        "show_periods": show_periods,
        "periods_url": url(
            expanded=("none" if notice else "") if show_periods else "all"
        ),
        "export_url": url(export_open="1") + "#calendar-export",
        "day_label": selected["label"] if selected else "",
        "groups": selected["groups"] if selected else [],
        "panels": panels,
        "selected_panel": selected,
        "has_events": any(data["days"].values()),
        "watched": watched,
        "notice": notice,
        "expanded": expanded_state,
        "export_state": export_state or {},
        "export_urls": {
            mode: url(
                export_range=mode, export_start="", export_end="", export_open="1"
            )
            for mode in ("today", "month", "all")
        },
    }
