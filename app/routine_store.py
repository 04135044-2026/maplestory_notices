"""Batch official evidence on writes, project saved choices on reads."""

import logging
import re
from datetime import datetime
from functools import lru_cache

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.notice_jobs import write_lock
from app.periods import TAIPEI, _current_period_query, _restore_timelines
from app.routine_times import SIDES, effective, match_activity, ranges, sections

log = logging.getLogger(__name__)
matches, choices = m.routine_matches, m.routine_choices


def available(connection):
    schema = (
        connection.get_execution_options().get("schema_translate_map", {}).get(None)
    )
    name = (
        connection.dialect.identifier_preparer.quote_schema(schema) + "."
        if schema
        else ""
    )
    return (
        connection.scalar(sa.select(sa.func.to_regclass(name + matches.name)))
        is not None
    )


def recent_choices():
    return (
        sa.select(choices)
        .distinct(choices.c.activity_id)
        .order_by(choices.c.activity_id, choices.c.version.desc())
    )


def latest(connection, ids=None):
    query = recent_choices()
    if ids is not None:
        query = query.where(choices.c.activity_id.in_(ids))
    return {row.activity_id: row for row in connection.execute(query)}


def needs_review(evidence, decision):
    if not decision or decision["source"] == "auto":
        return False
    for key in ("page", "routine"):
        old = decision["baseline"].get(key)
        if old is None:
            continue
        new = evidence.get(key)
        if key == "routine" and not new:
            continue
        if not new or len(old) != len(new):
            return True
        for a, b in zip(old, new, strict=True):
            for side in SIDES:
                if a[side]["date"] != b[side]["date"]:
                    return True
                previous = a[side]["exact"]
                current = b[side]["exact"]
                if previous is not None and current is not None and previous != current:
                    return True
    return False


def state(connection, aid):
    """Read the current comparison, supplements, and decision for maintenance."""
    row = connection.execute(
        sa.select(matches.c.evidence).where(matches.c.activity_id == aid)
    ).first()
    if not row:
        return None
    last = latest(connection, [aid]).get(aid)
    decision = last.decision if last and last.decision["source"] != "auto" else None
    return {
        "evidence": row.evidence,
        "version": last.version if last else 0,
        "choice": decision,
        "review": needs_review(row.evidence, decision),
    }


def manual_times(parts):
    result = []
    for number, part in enumerate(parts, 1):
        if not isinstance(part, dict) or not all(
            isinstance(part.get(k), dict) and part[k].get("date") for k in SIDES
        ):
            raise ValueError(f"第{number}波需填寫起訖日期")
        value = {
            k: {"date": part[k]["date"], "exact": part[k].get("exact")} for k in SIDES
        }
        if part.get("after_maintenance"):
            value["start"]["exact"] = None
            value["after_maintenance"] = True
        result.append(value)
    return result


def validate(parts):
    previous = None
    for number, part in enumerate(parts, 1):
        start, end = [part[side] for side in SIDES]
        for point in (start, end):
            try:
                day = datetime.strptime(point["date"], "%Y-%m-%d").date()
            except (TypeError, ValueError) as error:
                raise ValueError(f"第{number}波日期格式不正確") from error
            if day.isoformat() != point["date"]:
                raise ValueError(f"第{number}波日期格式不正確")
            exact = point["exact"]
            if exact is not None and (
                not isinstance(exact, int)
                or exact % 60000
                or datetime.fromtimestamp(exact / 1000, TAIPEI).date() != day
            ):
                raise ValueError(f"第{number}波時刻格式不正確")
        if start["date"] > end["date"] or (
            start["exact"] is not None
            and end["exact"] is not None
            and start["exact"] > end["exact"]
        ):
            raise ValueError(f"第{number}波截止早於開始")
        if previous and (
            previous["date"] > start["date"]
            or previous["date"] == start["date"]
            and (
                previous["exact"] is None
                or start["exact"] is None
                or previous["exact"] >= start["exact"]
            )
        ):
            raise ValueError(f"第{number}波和前一波重疊")
        previous = end


def save(connection, aid, expected, source, *, manual=None):
    """Reject stale submissions under the import lock."""
    write_lock(connection)
    current = state(connection, aid)
    if not current or expected != current:
        raise ValueError("官方資料剛更新，請重新核對")
    evidence = current["evidence"]
    if evidence["status"] == "absent" and source not in ("keep", "auto"):
        raise ValueError("目前沒有可比較的公告")
    if source == "keep":
        if not current["choice"]:
            raise ValueError("尚未確認時間")
        baseline = evidence
        if not evidence.get("routine"):
            baseline = {
                **evidence,
                "routine": current["choice"]["baseline"].get("routine"),
            }
        decision = {**current["choice"], "baseline": baseline}
    elif source == "auto":
        decision = {"source": "auto", "baseline": evidence}
    else:
        if source not in ("manual", "page", "routine"):
            raise ValueError("請選擇時間來源")
        selected = manual if source == "manual" else evidence.get(source)
        if (
            not isinstance(selected, list)
            or not selected
            or len(selected) != len(evidence["page"])
        ):
            raise ValueError("請逐波確認時間")
        try:
            if source == "manual":
                selected = manual_times(selected)
            validate(selected)
        except (TypeError, AttributeError, KeyError, OverflowError, OSError) as error:
            raise ValueError("請檢查起訖日期和時刻") from error
        decision = {
            "source": source,
            "selected": selected,
            "baseline": evidence,
            "origin": evidence,
        }
    version = current["version"] + 1
    connection.execute(
        choices.insert().values(activity_id=aid, version=version, decision=decision)
    )
    clear_cache()
    return version


@lru_cache(maxsize=64)
def parsed(snapshot_id, sha, html):
    return sections(html.decode("utf8"))


def notices(connection):
    n, g, s = m.notices, m.notice_registry, m.source_snapshots
    query = (
        sa.select(
            n.c.id,
            n.c.url,
            n.c.title,
            g.c.published_date,
            s.c.id.label("snapshot"),
            s.c.sha256,
            s.c.html,
        )
        .select_from(
            n.join(g, n.c.id == g.c.notice_id).join(s, g.c.snapshot_id == s.c.id)
        )
        .where(n.c.kind == "routine", g.c.published_date.is_not(None))
    )
    result = []
    for r in connection.execute(query):
        number = re.search(r"[?&]bid=(\d+)", r.url)
        if not r.html or not number:
            continue
        result.append(
            {
                "id": r.id,
                "url": r.url,
                "title": r.title,
                "snapshot": r.snapshot,
                "published": r.published_date.isoformat(),
                "number": int(number[1]),
                "sections": parsed(r.snapshot, r.sha256, bytes(r.html)),
            }
        )
    return sorted(result, key=lambda n: (n["published"], n["number"]), reverse=True)


def rebuild(connection, *, apply=False):
    if not available(connection):
        return []
    if apply:
        write_lock(connection)
    old = dict(connection.execute(sa.select(matches)).all())
    decisions = latest(connection)
    sources = notices(connection)
    stored = {}
    if sources or old or decisions:
        from app.recurrence_store import evidence_query, load

        rows = (
            connection.execute(
                evidence_query(
                    _current_period_query().where(m.periods.c.method_id.is_(None)),
                    connection,
                )
            )
            .mappings()
            .all()
        )
        values = load(
            connection, _restore_timelines(rows), rows=rows, official_only=True
        )
        pages = {
            r.id: r
            for r in connection.execute(
                sa.select(m.notices.c.id, m.notices.c.title, m.notices.c.url)
            )
        }
        from app.discovery import current_activities

        for activity in current_activities(connection):
            aid = activity["id"]
            page = values.get((aid, None), {}).get("participation", {})
            match = match_activity(
                activity["title"], pages[activity["notice_id"]].title, page, sources
            )
            choice = decisions.get(aid)
            if match or choice and choice.decision["source"] != "auto":
                stored[aid] = {
                    "page": ranges(page),
                    "status": "absent",
                    **(match or {}),
                    "version_id": activity["version_id"],
                    "page_url": pages[activity["notice_id"]].url,
                }
    report = []
    for aid in sorted(old.keys() | stored.keys()):
        evidence = stored.get(aid)
        changed = evidence != old.get(aid)
        report.append(
            {
                "activity_id": aid,
                "status": evidence["status"] if evidence else "removed",
                "changed": changed,
                "notice": (evidence or {}).get("notice", {}).get("url"),
                "original": (evidence or {}).get("original", []),
            }
        )
        if apply and changed:
            if not evidence:
                connection.execute(matches.delete().where(matches.c.activity_id == aid))
            else:
                statement = insert(matches).values(activity_id=aid, evidence=evidence)
                connection.execute(
                    statement.on_conflict_do_update(
                        index_elements=[matches.c.activity_id],
                        set_={"evidence": statement.excluded.evidence},
                    )
                )
    if apply and any(row["changed"] for row in report):
        clear_cache()
    return report


def clear_cache():
    from app.recurrence_store import request_anchors

    cache = request_anchors.get()
    if cache is not None:
        cache.clear()


def refresh(connection):
    """Isolate failures and retry on the next import."""
    try:
        with connection.begin_nested():
            rebuild(connection, apply=True)
    except Exception:
        log.exception("Unable to refresh routine times; retry at next import")


def batch_evidence():
    """One current decision per match. Load alongside the existing anchor batch."""
    recent = recent_choices().subquery()
    return sa.select(matches, recent.c.decision).outerjoin(
        recent, matches.c.activity_id == recent.c.activity_id
    )


def project(values, records):
    # Compare methods with the current activity before replacing any dates.
    pages = {
        aid: ranges(values.get((aid, None), {}).get("participation", {}))
        for aid, row in records.items()
        if row.decision and row.decision["source"] != "auto"
    }
    for (aid, _), timeline in values.items():
        row = records.get(aid)
        if row is None:
            continue
        choice = row.decision if aid in pages else None
        period = timeline.get("participation", {})
        result = effective(period, row.evidence, choice, activity_page=pages.get(aid))
        if result is not period:
            timeline["participation"] = result
    return values
