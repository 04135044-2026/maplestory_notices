"""Export range input and list presentation, independent of the month grid."""

import calendar
from datetime import date

from app.calendar_export import clip_export_activity, export_changed, export_point_day
from app.periods import TAIPEI


def export_range(mode="", start="", end="", *, month, now):
    """Resolve GET shortcuts; custom bounds preserve invalid input for errors."""
    if not mode and (start or end):
        mode = "custom"
    if mode in ("", "today"):
        start, end = now.astimezone(TAIPEI).date().isoformat(), ""
    elif mode == "month":
        first = date.fromisoformat(month + "-01")
        start = first.isoformat()
        end = first.replace(
            day=calendar.monthrange(first.year, first.month)[1]
        ).isoformat()
    elif mode == "all":
        start, end = "", ""
    else:
        mode = "custom"
    result = {"mode": mode, "start_text": start, "end_text": end, "error": ""}
    try:
        for key, raw in (("start", start), ("end", end)):
            result[key] = date.fromisoformat(raw) if raw else None
            if raw and result[key].isoformat() != raw:
                raise ValueError
        if result["start"] and result["end"] and result["start"] > result["end"]:
            result["error"] = "開始日期不能晚於結束日期。"
    except ValueError:
        result["error"] = "日期格式錯誤，請使用 YYYY-MM-DD。"
    return result


def range_query(bounds):
    if bounds["mode"] == "custom":
        return {
            "export_range": "custom",
            "export_start": bounds["start_text"],
            "export_end": bounds["end_text"],
        }
    return {"export_range": bounds["mode"]} if bounds["mode"] else {}


def has_export_events(activity, selected=()):
    return bool(activity["dates"] or activity.get("sessions")) or any(
        r["frequency"] in selected and r["occurrences"] for r in activity["reminders"]
    )


def empty_changed(activity, previous):
    return (
        not activity["dates"]
        and not activity["reminders"]
        and export_changed(activity, previous.get(activity["activity_id"]))
    )


def _ongoing(activity, start, end):
    if start is None or end is None:
        return False
    periods = {}
    for entry in activity["dates"]:
        if entry["kind"] in ("start", "end"):
            periods.setdefault((entry["method_id"], entry["phase"]), {})[
                entry["kind"]
            ] = export_point_day(entry["point"])
    return any(
        p.get("start", date.max) < start and p.get("end", date.min) > end
        for p in periods.values()
    )


def present_export(activities, previous, bounds, *, now):
    rows, changed, ongoing = [], [], 0
    # Invalid bounds still render the choices so a failed POST keeps selection.
    start, end = (None, None) if bounds["error"] else (bounds["start"], bounds["end"])
    all_dates = []
    for activity in activities:
        clipped = clip_export_activity(activity, start, end, now=now)
        dates = sorted(
            {(export_point_day(d["point"]), d["label"]) for d in clipped["dates"]}
        )
        dates.extend((a.date(), "場次") for a, b in clipped.get("sessions", []))
        from app.calendar_export import recurrence_end

        clipped["recurrence_limit"] = (
            ("只匯出到 " + recurrence_end(now).strftime("%Y/%m/%d") + "（半年內）")
            if activity.get("recurrence") and end is None
            else ""
        )
        all_dates.extend(day for day, _ in dates)
        has_content = has_export_events(clipped, ("DAILY", "WEEKLY"))
        listed = has_content or (
            start is None and end is None and empty_changed(activity, previous)
        )
        if export_changed(activity, previous.get(activity["activity_id"])):
            changed.append({**activity, "in_range": listed})
        if listed:
            rows.append({**clipped, "display_dates": dates})
        elif _ongoing(activity, start, end):
            ongoing += 1
    rows.sort(
        key=lambda row: min((d for d, _ in row["display_dates"]), default=date.max)
    )
    years = {d.year for d in all_dates}
    show_year = (
        len(years) > 1
        or any(y != now.astimezone(TAIPEI).year for y in years)
        or bool(start and end and start.year != end.year)
    )
    for row in rows:
        row["date_label"] = "・".join(
            (f"{day.year}/" if show_year else "") + f"{day.month}/{day.day} {label}"
            for day, label in row["display_dates"]
        )
    return {"rows": rows, "changed": changed, "ongoing": ongoing}
