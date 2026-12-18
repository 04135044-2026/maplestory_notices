"""Seven Taipei dates of source changes, in one read-only query."""

from datetime import datetime, time, timedelta

import sqlalchemy as sa

from app import models as m
from app.notice_schedule import TAIPEI


def recent_changes(connection, now):
    start = datetime.combine(
        now.astimezone(TAIPEI).date() - timedelta(days=6), time(), TAIPEI
    )
    imports = m.notice_imports
    first_success = (
        sa.select(
            imports.c.notice_id,
            sa.func.min(imports.c.checked_at).label("first_success_at"),
        )
        .where(
            imports.c.result["outcome"].astext != "failed",
            imports.c.checked_at <= now,
        )
        .group_by(imports.c.notice_id)
        .cte("first_success")
    )
    history = (
        sa.select(
            imports,
            sa.func.lag(imports.c.snapshot_id)
            .over(partition_by=imports.c.notice_id, order_by=imports.c.attempt)
            .label("previous_snapshot"),
        )
        .where(
            imports.c.snapshot_id.is_not(None),
            imports.c.result["outcome"].astext != "failed",
            imports.c.checked_at <= now,
        )
        .cte("successful_sources")
    )
    changes = (
        sa.select(
            history,
            (first_success.c.first_success_at >= start).label("is_new"),
            sa.func.row_number()
            .over(
                partition_by=history.c.notice_id,
                order_by=(history.c.checked_at.desc(), history.c.attempt.desc()),
            )
            .label("latest"),
        )
        .join(first_success, first_success.c.notice_id == history.c.notice_id)
        .where(
            history.c.checked_at >= start,
            history.c.result["outcome"].astext != "unchanged",
            sa.or_(
                history.c.previous_snapshot.is_(None),
                history.c.previous_snapshot != history.c.snapshot_id,
            ),
        )
        .cte("changed_sources")
    )
    # Count current projected activities, including any later personal split.
    counts = (
        sa.select(m.activities.c.notice_id, sa.func.count().label("activity_count"))
        .join(
            m.activity_versions,
            sa.and_(
                m.activities.c.id == m.activity_versions.c.activity_id,
                m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                m.activities.c.source_fingerprint
                == m.activity_versions.c.source_fingerprint,
                m.activities.c.result_fingerprint
                == m.activity_versions.c.result_fingerprint,
            ),
        )
        .join(
            m.notice_registry,
            sa.and_(
                m.notice_registry.c.notice_id == m.activities.c.notice_id,
                m.notice_registry.c.snapshot_id == m.activities.c.snapshot_id,
            ),
        )
        .where(m.activity_versions.c.payload["method_ids"] != [])
        .group_by(m.activities.c.notice_id)
        .subquery()
    )
    rows = connection.execute(
        sa.select(
            changes.c.notice_id,
            changes.c.checked_at,
            changes.c.is_new,
            m.notices.c.title,
            m.notices.c.kind,
            m.notice_registry.c.result,
            sa.func.coalesce(counts.c.activity_count, 0).label("activity_count"),
        )
        .join(m.notices, m.notices.c.id == changes.c.notice_id)
        .join(m.notice_registry, m.notice_registry.c.notice_id == changes.c.notice_id)
        .outerjoin(counts, counts.c.notice_id == changes.c.notice_id)
        .where(changes.c.latest == 1)
    ).mappings()
    entries, ignored = [], 0
    for r in rows:
        row = dict(r)
        result = row["result"]
        if row["kind"] == "related" and result.get("ignored"):
            ignored += 1
            continue
        if row["activity_count"]:
            label = f"{row['activity_count']} 個活動"
        elif row["kind"] == "version":
            label = "需要人工拆分"
        elif result["outcome"] == "unmatched":
            label = "未找到對應活動"
        else:
            label = "已比對異動"
        row.update(
            label=label, needs_action=label in {"需要人工拆分", "未找到對應活動"}
        )
        entries.append(row)
    entries.sort(
        key=lambda r: (
            not r["needs_action"],
            -r["checked_at"].timestamp(),
            r["notice_id"],
        )
    )
    return {"entries": entries, "ignored": ignored}
