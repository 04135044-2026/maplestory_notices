"""Write-once rule choices; imports must never upgrade an existing choice."""

from sqlalchemy.dialects.postgresql import insert

from app import models as m


def pin_rules(connection, notice_ids, version):
    ids = list(dict.fromkeys(notice_ids))
    if ids:
        connection.execute(
            insert(m.notice_rule_versions)
            .values([{"notice_id": nid, "rule_version": version} for nid in ids])
            .on_conflict_do_nothing()
        )
