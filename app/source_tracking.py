"""Source retention decisions from current evidence at an explicit clock."""

import re
from datetime import datetime, timedelta

from sqlalchemy import select

from app import models as m
from app.node_backup.html import OFFICIAL
from app.periods import database_timelines, date_range, timeline


def tracking_state(periods, now):
    if now.tzinfo is None:
        raise ValueError("Tracking requires a timezone-aware clock")
    if any(p.get("participation", {}).get("permanent") for p in periods):
        return {"track": True, "reason": "常駐活動"}
    if any(
        not p.get("participation", {}).get("end")
        or (
            (
                p.get("claim", {}).get("source")
                or p.get("opening", {}).get("source")
                or p.get("claim", {}).get("start")
            )
            and not p.get("claim", {}).get("end")
        )
        for p in periods
    ):
        return {"track": True, "reason": "期限待確認"}

    def end_of_day(point):
        return (
            point["exact"]
            if point.get("exact") is not None
            else int(
                datetime.fromisoformat(
                    point["date"] + "T23:59:59.999+08:00"
                ).timestamp()
                * 1000
            )
        )

    def maximum(points):
        return max((end_of_day(p) for p in points if p), default=float("-inf"))

    participation = maximum(p["participation"].get("end") for p in periods)
    claim = maximum(p.get("claim", {}).get("end") for p in periods)
    special = maximum(
        point
        for p in periods
        for point in [
            p.get("effect", {}).get("end"),
            *[r.get("end") for r in p.get("makeup", [])],
        ]
    )
    moment = now.timestamp() * 1000
    for deadline, reason in (
        (participation, "參加期限尚未結束"),
        (claim, "領獎期限尚未結束"),
        (special, "效果或補完期限尚未結束"),
    ):
        if deadline >= moment:
            return {"track": True, "reason": reason}
    grace = (
        moment - max(participation, claim, special)
        < timedelta(days=30).total_seconds() * 1000
    )
    return {
        "track": grace,
        "reason": "最後期限結束未滿 30 天" if grace else "最後期限已滿 30 天",
    }


def makeup_sources(sources, years, bounds=None):
    return [
        date_range(s, years, bounds)
        for s in sources
        if not s.get("rows")
        and re.search("補完|補簽|補領", s["text"])
        and re.search(r"\d{1,2}/\d{1,2}.*(?:維護後|起|開始|截止|為止)", s["text"])
    ]


def activity_tracking(item, now):
    manual = [
        s
        for s in item.get("local", [])
        if item.get("template") == "manual-v1"
        and re.fullmatch(
            r"\d{4}/\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?\s*[~～]\s*\d{4}/\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?",
            s["text"],
        )
        and not re.search("1900/.*2100/", s["text"])
    ]
    version = next(
        (s for s in item["sources"] if s.get("scope", "").startswith("版本共用期間")),
        manual[0] if len(manual) == 1 else None,
    )
    shared = date_range(version, [])
    bounds = (
        shared
        if shared.get("start")
        and shared.get("end")
        and not re.search("1900/.*2100/", (version or {}).get("text", ""))
        else None
    )
    years = (
        list(dict.fromkeys(re.findall(r"(\d{4})/", (version or {}).get("text", ""))))
        if bounds
        else []
    )
    deadline_bounds = (
        None
        if item.get("template") == "beanfun-event-layout-v1" and len(years) == 1
        else bounds
    )
    base_makeup = makeup_sources(item.get("local", []), years, deadline_bounds)
    periods = [{**timeline(item), "makeup": base_makeup}]
    for method in item["methods"]:
        if method["kind"] == "method":
            own = [s for s in item["sources"] if s["id"] in method["sourceIds"]]
            periods.append(
                {
                    **timeline(item, method),
                    "makeup": base_makeup + makeup_sources(own, years, deadline_bounds),
                }
            )
    return tracking_state(periods, now)


def source_tracking(items, entries, now):
    result = {}
    for item in items:
        state = activity_tracking(item, now)
        urls = [
            item.get("officialUrl") or OFFICIAL,
            *[r["url"] for r in item.get("linkedSources", [])],
            *[
                entries[n["id"]]["url"]
                for n in item.get("relatedNotices", [])
                if n["id"] in entries
            ],
        ]
        for url in dict.fromkeys(urls):
            result.setdefault(url, []).append(
                {"id": item["id"], "title": item["title"], **state}
            )
    return result


def database_tracking(connection, now):
    """Use the already selected versions, not snapshot files or model calls."""
    from app.discovery import current_activities

    activities = current_activities(connection)
    contexts = {
        r["id"]: r
        for r in connection.execute(
            select(
                m.activity_versions.c.id,
                m.activity_versions.c.activity_id,
                m.activity_versions.c.note_context,
            ).where(m.activity_versions.c.id.in_([r["version_id"] for r in activities]))
        ).mappings()
    }
    periods = database_timelines(connection)
    links = list(
        connection.execute(
            select(
                m.activity_blocks.c.activity_id,
                m.activity_blocks.c.activity_version_id,
                m.activity_blocks.c.source_id,
                m.original_blocks.c.source_id.label("original_id"),
                m.original_blocks.c.text,
                m.original_blocks.c.kind,
                m.method_blocks.c.method_id,
                m.method_blocks.c.role,
            )
            .join(
                m.original_blocks,
                m.original_blocks.c.id == m.activity_blocks.c.block_id,
            )
            .outerjoin(
                m.method_blocks,
                (
                    m.method_blocks.c.activity_version_id
                    == m.activity_blocks.c.activity_version_id
                )
                & (m.method_blocks.c.source_id == m.activity_blocks.c.source_id),
            )
            .where(
                m.activity_blocks.c.activity_version_id.in_(
                    [r["version_id"] for r in activities]
                )
            )
        ).mappings()
    )
    notices = {r["id"]: r for r in connection.execute(select(m.notices)).mappings()}
    matches = list(
        connection.execute(
            select(m.notice_registry.c.notice_id, m.notice_registry.c.result)
        ).mappings()
    )
    states, sources = {}, {}
    for activity in activities:
        aid, vid = activity["id"], activity["version_id"]
        context = contexts[vid]["note_context"] or {}
        base = periods.get((aid, None), {})
        years = list(
            dict.fromkeys(
                p["date"][:4]
                for p in [
                    base.get("participation", {}).get("start"),
                    base.get("participation", {}).get("end"),
                ]
                if p
            )
        )
        values = []
        for (owner, mid), period in periods.items():
            if owner != aid:
                continue
            wanted = {r.get("source_id") for r in context.get("makeup", [])}
            selected = {
                r["original_id"]: {"id": r["original_id"], "text": r["text"]}
                for r in links
                if r["activity_version_id"] == vid
                and r["kind"] != "table"
                and (
                    r["original_id"] in wanted
                    or mid is not None
                    and r["method_id"] == mid
                    and r["role"] == "own"
                )
            }
            values.append(
                {**period, "makeup": makeup_sources(selected.values(), years)}
            )
        state = tracking_state(values or [base], now)
        states[aid] = state
        related_ids = {n["id"] for n in context.get("related_notices", [])}
        related_ids.update(
            r["notice_id"]
            for r in matches
            if any(
                a["id"] == aid
                for block in r["result"].get("matches", [])
                for a in block["activities"]
            )
        )
        for nid in {activity["notice_id"], *related_ids}:
            if nid in notices:
                sources.setdefault(notices[nid]["url"], []).append(
                    {"id": aid, "title": activity["title"], **state}
                )
    return states, sources
