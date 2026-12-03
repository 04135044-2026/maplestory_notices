"""Write-once rule choices; imports must never upgrade an existing choice."""

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app import models as m


def effective_rule(notice_id=m.notices.c.id):
    upgraded = (
        select(m.notice_rule_upgrades.c.to_version)
        .where(m.notice_rule_upgrades.c.notice_id == notice_id)
        .correlate(m.notices)
        .scalar_subquery()
    )
    return func.coalesce(upgraded, m.notice_rule_versions.c.rule_version, "node")


def record_upgrade(connection, notice_id, now):
    """Called only by the explicit locked upgrade operation, never by importers."""
    return connection.scalar(
        insert(m.notice_rule_upgrades)
        .values(
            notice_id=notice_id, from_version="v1", to_version="v2", upgraded_at=now
        )
        .on_conflict_do_nothing()
        .returning(m.notice_rule_upgrades.c.notice_id)
    )


def pin_rules(connection, notice_ids, version):
    ids = list(dict.fromkeys(notice_ids))
    if ids:
        connection.execute(
            insert(m.notice_rule_versions)
            .values([{"notice_id": nid, "rule_version": version} for nid in ids])
            .on_conflict_do_nothing()
        )
