"""Append-only rule history, effective versions and reversible schema changes."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError

from app import models as m
from app.config import ROOT
from app.notice_rules import effective_rule, pin_rules, record_upgrade
from app.periods import FIXED_NOW


@pytest.fixture
def rule_db(test_database):
    with test_database.engine.connect() as conn:
        transaction = conn.begin()
        schema = "py_test_" + uuid4().hex
        try:
            conn.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "0014_retrieval_vectors")
            conn.execute(
                m.notices.insert(),
                [
                    {
                        "id": v,
                        "url": "https://example.invalid/" + v,
                        "title": v,
                        "kind": "version",
                    }
                    for v in ["node", "v1", "v2"]
                ],
            )
            pin_rules(conn, ["node"], "node")
            pin_rules(conn, ["v1"], "v1")
            yield conn, config, schema
        finally:
            transaction.rollback()


def effective(conn):
    return dict(
        conn.execute(
            sa.select(m.notices.c.id, effective_rule()).outerjoin(
                m.notice_rule_versions,
                m.notice_rule_versions.c.notice_id == m.notices.c.id,
            )
        ).all()
    )


def test_upgrade_adds_history_and_never_rewrites_original_choices(rule_db):
    conn, config, _ = rule_db
    before = list(conn.execute(sa.select(m.notice_rule_versions)).all())
    command.upgrade(config, "head")
    assert list(conn.execute(sa.select(m.notice_rule_versions)).all()) == before
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.notice_rule_upgrades)) == 0
    )
    pin_rules(conn, ["v2"], "v2")
    assert effective(conn) == {"node": "node", "v1": "v1", "v2": "v2"}
    assert record_upgrade(conn, "v1", FIXED_NOW) == "v1"
    assert record_upgrade(conn, "v1", FIXED_NOW) is None
    assert effective(conn)["v1"] == "v2"
    row = conn.execute(sa.select(m.notice_rule_upgrades)).mappings().one()
    assert row["from_version"] == "v1" and row["to_version"] == "v2"
    assert row["upgraded_at"] == FIXED_NOW
    assert dict(conn.execute(sa.select(m.notice_rule_versions)).all())["v1"] == "v1"
    for table in [m.notice_rule_versions, m.notice_rule_upgrades]:
        for statement in [table.update().values(notice_id="v1"), table.delete()]:
            with pytest.raises(DBAPIError, match="immutable"), conn.begin_nested():
                conn.execute(statement)
    for nid in ["node", "v2"]:
        with pytest.raises(DBAPIError, match="pinned v1"), conn.begin_nested():
            record_upgrade(conn, nid, FIXED_NOW)
    with pytest.raises(ValueError, match="Cannot downgrade"):
        command.downgrade(config, "0014_retrieval_vectors")


def test_empty_upgrade_can_downgrade_and_restore_v1_constraint(rule_db):
    conn, config, schema = rule_db
    command.upgrade(config, "head")
    command.downgrade(config, "0014_retrieval_vectors")
    assert "notice_rule_upgrades" not in sa.inspect(conn).get_table_names(schema=schema)
    with pytest.raises(DBAPIError), conn.begin_nested():
        pin_rules(conn, ["v2"], "v2")
    command.upgrade(config, "head")
    record_upgrade(conn, "v1", FIXED_NOW)
    with pytest.raises(ValueError, match="Cannot downgrade"):
        command.downgrade(config, "0014_retrieval_vectors")
