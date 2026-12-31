"""Read-only calendar projection of current timelines and official dated benefits."""

import calendar
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import select

from app import models as m
from app.activity_titles import activity_title
from app.calendar_export import export_activities
from app.date_groups import date_groups
from app.notes import activity_note
from app.notice_periods import announcement_period, with_announcement
from app.periods import TAIPEI, activity_state, database_timelines
from app.resets import method_reset_rules
from app.watch import current_targets, saved_watches


def month_start(value, *, now):
    """Invalid URL months fall back to the caller's Taipei month."""
    if now.tzinfo is None:
        raise ValueError("The calendar clock must include a timezone")
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}", value):
        try:
            return date.fromisoformat(value + "-01")
        except ValueError:
            pass
    return now.astimezone(TAIPEI).date().replace(day=1)


def _day(point):
    if not point:
        return None
    try:
        if point.get("exact") is not None:
            return datetime.fromtimestamp(point["exact"] / 1000, TAIPEI).date()
        return date.fromisoformat(point["date"])
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return None


def _boundaries(timeline):
    for kind, name, side in (
        ("start", "participation", "start"),
        ("end", "participation", "end"),
        ("claim_end", "claim", "end"),
    ):
        period = timeline.get(name, {})
        parts = period.get("phases") or [period]
        for part in parts:
            source = part.get("source") or period.get("source") or {}
            if source and not (source.get("source_id") or source.get("id")):
                parent = period.get("source") or {}
                source = {**source, "id": parent.get("source_id") or parent.get("id")}
            day = _day(part.get(side))
            if day:
                yield kind, day, source, False
            elif source and not period.get("permanent"):
                yield kind, None, source, True


def build_month(records, month, *, now, watched=False, notice=""):
    """Project loaded records without I/O; days include every date of the month.

    Records contain activity identity, timelines, current methods and optional
    dated own_sources. Unknown boundaries stay separate and never invent dates.
    Notice choices are computed before applying the notice filter.
    """
    first = month_start(month, now=now)
    last = date(
        first.year, first.month, calendar.monthrange(first.year, first.month)[1]
    )
    days = {
        date(first.year, first.month, n).isoformat(): []
        for n in range(1, calendar.monthrange(first.year, first.month)[1] + 1)
    }
    events, unknown, spans, choices = [], [], {}, {}
    resets, reset_pending = [], []
    seen, uncertain_seen, providers = {}, set(), {}
    for record in records:
        if watched and not record.get("watched"):
            continue
        aid, nid = record["activity_id"], record["notice_id"]
        methods = {method["method_id"]: method for method in record.get("methods", [])}
        activity_dates = {
            (kind, day)
            for kind, day, _, missing in _boundaries(record["timeline"])
            if not missing
        }
        scopes = [
            (None, activity_title(record["activity_title"]), record["timeline"], [])
        ] + [
            (
                method["method_id"],
                activity_title(method["title"]),
                method["timeline"],
                method.get("own_sources", []),
            )
            for method in record.get("methods", [])
        ]
        related = [
            day
            for _, _, timeline, _ in scopes
            for _, day, _, _ in _boundaries(timeline)
            if day
        ]
        related.extend(
            day
            for side in ("start", "end")
            if (day := _day((record.get("announcement_period") or {}).get(side)))
        )
        unknown_in_month = (
            bool(related) and min(related) <= last and max(related) >= first
        )
        ended = (
            activity_state(
                with_announcement(
                    record["timeline"], record.get("announcement_period")
                ),
                now,
            )
            == "已結束"
        )

        def add(
            kind,
            day,
            mid,
            title,
            source,
            sources=None,
            *,
            aid=aid,
            nid=nid,
            record=record,
            unknown_in_month=unknown_in_month,
            ended=ended,
        ):
            if (day and day.isoformat() not in days) or (
                not day and (not unknown_in_month or ended)
            ):
                return
            key = (aid, kind, day)
            if day and key in seen:
                existing = seen[key]
                providers[key].add(mid)
                if len(providers[key]) > 1:
                    existing.update(
                        method_id=None,
                        title=activity_title(record["activity_title"]),
                        url="/activities/" + aid,
                    )
                if kind == "sunday":
                    for item in sources or []:
                        if item not in existing["sources"]:
                            existing["sources"].append(item)
                return
            if not day:
                uncertain_key = (*key, title)
                if uncertain_key in uncertain_seen:
                    return
                uncertain_seen.add(uncertain_key)
            event = {
                "kind": kind,
                "activity_id": aid,
                "method_id": mid,
                "date": day.isoformat() if day else None,
                "source_id": source.get("source_id", source.get("id")),
                "source_text": source.get("text", ""),
                "notice_id": nid,
                "activity_title": activity_title(record["activity_title"]),
                "title": title,
                "sources": list(sources or []),
                "url": "/activities/" + aid + ("#" + mid if mid else ""),
            }
            (events if day else unknown).append(event)
            if day:
                seen[key] = event
                providers[key] = {mid}

        for mid, title, timeline, sources in scopes:
            label = activity_title(record["activity_title"])
            if mid and title != label:
                label += " › " + title
            from app.recurrence_store import windows

            for a, b in windows(
                timeline.get("participation", {}),
                datetime.combine(first, datetime.min.time(), TAIPEI),
                datetime.combine(last + timedelta(days=1), datetime.min.time(), TAIPEI),
            ):
                day = max(first, a.date())
                while day <= min(last, b.date()):
                    add(
                        "recurrence",
                        day,
                        mid,
                        label,
                        timeline["participation"]["source"],
                    )
                    day += timedelta(days=1)
            for kind, day, source, _missing in _boundaries(timeline):
                if mid and (kind, day) in activity_dates:
                    continue
                if kind in ("start", "end") and timeline.get("participation", {}).get(
                    "confirmed_time"
                ):
                    from app.periods import period_text

                    source = {**source, "text": period_text(timeline["participation"])}
                add(kind, day, mid, label, source)
            if mid and "星期天楓之谷" in activity_title(record["activity_title"]):
                grouped = date_groups(sources, timeline.get("participation", {}))
                for group in grouped["groups"] if grouped else []:
                    add(
                        "sunday",
                        date.fromisoformat(group["date"]),
                        mid,
                        activity_title(record["activity_title"]),
                        group,
                        group["sources"],
                    )

            if mid:
                parsed = method_reset_rules(record, methods[mid])
                identity = {
                    "activity_id": aid,
                    "method_id": mid,
                    "notice_id": nid,
                    "activity_title": activity_title(record["activity_title"]),
                    "title": label,
                    "url": "/activities/" + aid + "#" + mid,
                }
                if unknown_in_month:
                    reset_pending.extend({**identity, **p} for p in parsed["pending"])
                for rule in parsed["rules"]:
                    if rule["frequency"] != "WEEKLY":
                        continue
                    current = max(first, rule["first"].date())
                    current += timedelta(days=(rule["weekday"] - current.weekday()) % 7)
                    while (
                        current <= last
                        and datetime.combine(current, rule["first"].timetz())
                        <= rule["until"]
                    ):
                        resets.append(
                            {
                                **identity,
                                "kind": "reset",
                                "date": current.isoformat(),
                                "rule": rule,
                            }
                        )
                        current += timedelta(days=7)

        whole = record.get("announcement_period")
        start, end = (_day((whole or {}).get(side)) for side in ("start", "end"))
        span = spans.setdefault(
            nid,
            {
                "notice_id": nid,
                "title": record["notice_title"],
                "start": start,
                "end": end,
                "inferred": not (start and end),
            },
        )
        if span["inferred"]:
            for kind, day in activity_dates:
                if kind == "start":
                    span["start"] = min(filter(None, (span["start"], day)))
                elif kind == "end":
                    span["end"] = max(filter(None, (span["end"], day)))

    for event in events + resets:
        choices[event["notice_id"]] = next(
            s["title"] for s in spans.values() if s["notice_id"] == event["notice_id"]
        )
        if not notice or event["notice_id"] == notice:
            days[event["date"]].append(event)
    bars = []
    for span in spans.values():
        if (
            span["start"]
            and span["end"]
            and span["start"] <= last
            and span["end"] >= first
        ):
            if not notice or span["notice_id"] == notice:
                bars.append(
                    {
                        **span,
                        "start": span["start"].isoformat(),
                        "end": span["end"].isoformat(),
                        "description": "依活動日期彙整"
                        if span["inferred"]
                        else "公告期間",
                    }
                )
    return {
        "month": first.isoformat()[:7],
        "today": now.astimezone(TAIPEI).date().isoformat(),
        "days": days,
        "unknown": [e for e in unknown if not notice or e["notice_id"] == notice],
        "reset_pending": [
            e for e in reset_pending if not notice or e["notice_id"] == notice
        ],
        "bars": bars,
        "notices": choices,
        "empty_watches": watched and not any(r.get("watched") for r in records),
        "export_activities": export_activities(records, watched=watched, notice=notice),
    }


def calendar_month(connection, month, *, now, watched=False, notice=""):
    """Load current versions only. The caller owns the read transaction."""
    current = (
        m.activities.join(
            m.activity_versions,
            (m.activities.c.id == m.activity_versions.c.activity_id)
            & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id)
            & (
                m.activities.c.source_fingerprint
                == m.activity_versions.c.source_fingerprint
            )
            & (
                m.activities.c.result_fingerprint
                == m.activity_versions.c.result_fingerprint
            ),
        )
        .join(m.notices, m.activities.c.notice_id == m.notices.c.id)
        .join(
            m.source_snapshots,
            m.activities.c.snapshot_id == m.source_snapshots.c.id,
        )
        .outerjoin(
            m.notice_registry, m.activities.c.notice_id == m.notice_registry.c.notice_id
        )
    )
    rows = list(
        connection.execute(
            select(
                m.activities,
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.payload,
                m.notices.c.title.label("notice_title"),
                m.notices.c.url.label("official_url"),
                m.source_snapshots.c.html,
                m.notice_registry.c.published_date,
            )
            .select_from(current)
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        ).mappings()
    )
    timelines = database_timelines(connection)
    evidence = {
        (r["activity_id"], r["source_id"]): r["original_id"]
        for r in connection.execute(
            select(
                m.activity_blocks.c.activity_id,
                m.activity_blocks.c.source_id,
                m.original_blocks.c.source_id.label("original_id"),
            )
            .join(
                m.original_blocks,
                m.activity_blocks.c.block_id == m.original_blocks.c.id,
            )
            .where(
                m.activity_blocks.c.activity_version_id.in_(
                    [r["version_id"] for r in rows]
                )
            )
        ).mappings()
    }
    # Imported source IDs may be aliases; expose canonical official block IDs.
    for (aid, _mid), timeline in timelines.items():
        for period in timeline.values():
            if not isinstance(period, dict):
                continue
            source = period.get("source")
            if source:
                source["id"] = evidence.get((aid, source.get("id")), source.get("id"))
    methods = {r["id"]: r for r in connection.execute(select(m.methods)).mappings()}
    own = {}
    for source in connection.execute(
        select(
            m.method_blocks.c.activity_id,
            m.method_blocks.c.method_id,
            m.original_blocks.c.source_id,
            m.original_blocks.c.text,
            m.original_blocks.c.kind,
            m.original_blocks.c.structure,
        )
        .select_from(
            m.method_blocks.join(
                m.activity_blocks,
                (
                    m.method_blocks.c.activity_version_id
                    == m.activity_blocks.c.activity_version_id
                )
                & (m.method_blocks.c.source_id == m.activity_blocks.c.source_id),
            ).join(
                m.original_blocks,
                m.activity_blocks.c.block_id == m.original_blocks.c.id,
            )
        )
        .where(
            m.method_blocks.c.activity_version_id.in_([r["version_id"] for r in rows]),
            m.method_blocks.c.role == "own",
        )
        .order_by(
            m.method_blocks.c.activity_id,
            m.method_blocks.c.method_id,
            m.original_blocks.c.source_id,
        )
    ).mappings():
        own.setdefault((source["activity_id"], source["method_id"]), []).append(
            dict(source)
        )
    watched_ids = set()
    if watched:
        saved = saved_watches(connection)
        watched_ids = {
            urlsplit(target["url"]).path.rsplit("/", 1)[-1]
            for key, target in current_targets(connection).items()
            if key in saved
        }
    records = []
    for row in rows:
        aid = row["id"]
        if watched and aid not in watched_ids:
            continue
        # Reuse the activity page's canonical, ordered own evidence projection.
        note = (
            activity_note(connection, aid, now=now)
            if "星期天楓之谷" in row["title"]
            else None
        )
        sunday_own = (
            {s["id"]: s["own_sources"] for s in note["methods"]} if note else {}
        )
        records.append(
            {
                "activity_id": aid,
                "activity_title": row["title"],
                "notice_id": row["notice_id"],
                "notice_title": row["notice_title"],
                "official_url": row["official_url"],
                "watched": aid in watched_ids,
                "timeline": timelines.get((aid, None), {}),
                "announcement_period": announcement_period(
                    bytes(row["html"]).decode("utf-8"), row["published_date"]
                ),
                "methods": [
                    {
                        "method_id": mid,
                        "title": methods[mid]["title"],
                        "timeline": timelines.get((aid, mid), {}),
                        "own_sources": sunday_own.get(mid, own.get((aid, mid), [])),
                    }
                    for mid in dict.fromkeys(row["payload"].get("method_ids", []))
                    if mid in methods and methods[mid]["activity_id"] == aid
                ],
            }
        )
    return build_month(records, month, now=now, watched=watched, notice=notice)
