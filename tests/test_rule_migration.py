"""New pin rows backfill legacy choices without rewriting any old content."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError
from test_node_import import frozen_backup as frozen_backup

from app import models as m
from app.config import ROOT
from app.node_backup.prepare import prepare
from app.notice_rules import pin_rules


@pytest.mark.database
def test_populated_upgrade_is_additive_and_rule_choices_are_immutable(
    test_database, frozen_backup
):
    rows, _ = prepare(frozen_backup)
    rows["method_versions"] = {
        (r["method_id"], r["activity_version_id"]): {
            k: r[k]
            for k in ("method_id", "activity_version_id", "activity_id", "snapshot_id")
        }
        for name in ("method_blocks", "facts", "rewards", "periods")
        for r in rows[name].values()
        if r["method_id"]
    }
    schema = "py_test_" + uuid4().hex
    with test_database.engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "0012_manual_splits")
            old_tables = sa.inspect(conn).get_table_names(schema=schema)
            for table in m.metadata.sorted_tables:
                values = list(rows.get(table.name, {}).values())
                if table.name in old_tables:
                    for start in range(0, len(values), 100):
                        conn.execute(table.insert(), values[start : start + 100])

            def audit():
                return {
                    name: dict(
                        conn.execute(
                            sa.text(f'''SELECT count(*) AS count,
                    md5(coalesce(string_agg(h,'' ORDER BY h),'')) AS hash FROM
                    (SELECT md5(to_jsonb(t)::text) h FROM "{schema}"."{name}" t) r''')
                        )
                        .mappings()
                        .one()
                    )
                    for name in old_tables
                    if name != "alembic_version"
                }

            before = audit()
            command.upgrade(config, "head")
            assert audit() == before
            versions = dict(conn.execute(sa.select(m.notice_rule_versions)).all())
            assert len(versions) == before["notices"]["count"] and set(
                versions.values()
            ) == {"node"}
            pin_rules(conn, list(versions), "v1")
            assert (
                dict(conn.execute(sa.select(m.notice_rule_versions)).all()) == versions
            )
            for statement in (
                m.notice_rule_versions.update().values(rule_version="v1"),
                m.notice_rule_versions.delete(),
            ):
                with pytest.raises(DBAPIError, match="immutable"), conn.begin_nested():
                    conn.execute(statement)
            command.downgrade(config, "0012_manual_splits")
            assert audit() == before
            command.upgrade(config, "head")
            conn.execute(
                m.notices.insert().values(
                    id="new", url="https://example.invalid", title="New", kind="version"
                )
            )
            pin_rules(conn, ["new"], "v1")
            with pytest.raises(ValueError, match="Cannot downgrade"):
                command.downgrade(config, "0012_manual_splits")
        finally:
            tx.rollback()
