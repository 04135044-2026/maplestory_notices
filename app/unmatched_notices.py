"""Saved unmatched notices, offline rematching and rule-based source suggestions."""

import re
import unicodedata

import sqlalchemy as sa

from app import models as m
from app.discovery import current_activities, related_matches
from app.notice_jobs import write_lock


class UnmatchedError(ValueError):
    def __init__(self, message, status=404):
        super().__init__(message)
        self.status = status


def activity_name(title):
    value = unicodedata.normalize("NFKC", title).strip()
    value = re.sub(r"^(?:新楓之谷|《\s*新楓之谷\s*》)\s*", "", value)
    if value.startswith("《") and "》" in value:
        value = value[1 : value.index("》")]
    # Treat only MMDD as a date; preserve a leading year in activity names.
    value = re.sub(
        r"^(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
        r"\s*(?:\([一二三四五六日天]\))?\s*",
        "",
        value,
    )
    while True:
        shorter = re.sub(r"(?:活動|追加|說明|更正|異動|公告)\s*$", "", value)
        if shorter == value:
            break
        value = shorter
    return re.sub(r"\s+", "", value)


def unmatched_view(connection):
    rows = [
        dict(row)
        for row in connection.execute(
            sa.select(m.notices, m.notice_registry.c.published_date)
            .join(m.notice_registry, m.notice_registry.c.notice_id == m.notices.c.id)
            .where(
                m.notices.c.kind == "related",
                m.notice_registry.c.result["outcome"].astext == "unmatched",
                sa.func.coalesce(
                    m.notice_registry.c.result["ignored"].as_boolean(), False
                ).is_(False),
            )
            .order_by(
                m.notice_registry.c.published_date.desc().nullslast(), m.notices.c.id
            )
        ).mappings()
    ]
    queries = []
    for row in rows:
        row.update(name=activity_name(row["title"]), sources=[])
        if not row["name"]:
            continue
        source = (
            sa.select(
                sa.literal(row["id"]).label("for_notice"),
                m.notices.c.id,
                m.notices.c.title,
                m.notice_registry.c.published_date,
            )
            .join(m.notice_registry, m.notice_registry.c.notice_id == m.notices.c.id)
            .where(
                m.notices.c.kind.in_(["version", "routine"]),
                sa.select(m.original_blocks.c.id)
                .where(
                    m.original_blocks.c.snapshot_id == m.notice_registry.c.snapshot_id,
                    sa.func.regexp_replace(
                        m.original_blocks.c.text, r"\s+", "", "g"
                    ).contains(row["name"], autoescape=True),
                )
                .exists(),
            )
            .order_by(
                m.notice_registry.c.published_date.desc().nullslast(),
                m.notice_registry.c.checked_at.desc(),
                m.notices.c.id,
            )
            .limit(3)
            .subquery()
        )
        queries.append(sa.select(source))
    if queries:
        by_id = {r["id"]: r for r in rows}
        for source in connection.execute(sa.union_all(*queries)).mappings():
            by_id[source["for_notice"]]["sources"].append(
                {key: source[key] for key in ("id", "title", "published_date")}
            )
    return rows


def related_entry(connection, nid):
    row = (
        connection.execute(
            sa.select(m.notice_registry, m.source_snapshots.c.html)
            .join(m.notices, m.notices.c.id == m.notice_registry.c.notice_id)
            .outerjoin(
                m.source_snapshots,
                m.source_snapshots.c.id == m.notice_registry.c.snapshot_id,
            )
            .where(m.notices.c.id == nid, m.notices.c.kind == "related")
        )
        .mappings()
        .first()
    )
    if row is None:
        raise UnmatchedError("找不到已保存的異動公告。")
    return row


def rematch(connection, nid, now):
    write_lock(connection)
    entry = related_entry(connection, nid)
    if entry["html"] is None:
        raise UnmatchedError("尚無已保存原文，請先重試匯入公告。", 422)
    matches = related_matches(
        bytes(entry["html"]).decode("utf-8"), current_activities(connection)
    )
    result = {
        **entry["result"],
        "outcome": "related" if matches else "unmatched",
        "matches": matches,
    }
    attempt = (
        max(
            entry["attempts"],
            connection.scalar(
                sa.select(sa.func.max(m.notice_imports.c.attempt)).where(
                    m.notice_imports.c.notice_id == nid
                )
            )
            or 0,
        )
        + 1
    )
    connection.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(result=result, attempts=attempt, checked_at=now)
    )
    connection.execute(
        m.notice_imports.insert().values(
            notice_id=nid,
            snapshot_id=entry["snapshot_id"],
            attempt=attempt,
            checked_at=now,
            result=result,
        )
    )
    return result


def set_ignored(connection, nid, ignored):
    write_lock(connection)
    entry = related_entry(connection, nid)
    connection.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(result={**entry["result"], "ignored": ignored})
    )
