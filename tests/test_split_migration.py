"""Upgrade a populated old schema without changing existing personal rows."""

from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from test_node_import import frozen_backup as frozen_backup

from app import models as m
from app.config import ROOT
from app.node_backup.prepare import prepare


@pytest.mark.database
def test_upgrade_existing_node_data_keeps_all_old_rows_and_personal_content(
    test_database, frozen_backup
):
    rows, _ = prepare(frozen_backup)
    schema = "py_test_" + uuid4().hex
    with test_database.engine.connect() as connection:
        with connection.begin():
            connection.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=connection, version_table_schema=schema)
            command.upgrade(config, "0011_notice_discovery")
            old_tables = sa.inspect(connection).get_table_names(schema=schema)
            for table in m.metadata.sorted_tables:
                values = list(rows.get(table.name, {}).values())
                if values and table.name in old_tables:
                    for start in range(0, len(values), 100):
                        connection.execute(table.insert(), values[start : start + 100])
            target = next(
                t
                for row in rows["activity_versions"].values()
                for t in row["watch_context"]
                if t["kind"] == "reward"
            )
            url = urlsplit(target["url"])
            aid, mid = url.path.rsplit("/", 1)[-1], url.fragment
            connection.execute(
                m.watches.insert().values(
                    id=target["id"],
                    kind="reward",
                    label=target["label"],
                    version=target["version"],
                    seen_version=target["version"],
                )
            )
            connection.execute(
                m.correction_versions.insert().values(
                    activity_id=aid,
                    method_id=mid,
                    method_title="Original",
                    field="steps",
                    text="Personal",
                    action="save",
                    baseline={},
                    origin="web",
                )
            )
            before = {
                table: connection.scalar(
                    sa.text(f'SELECT count(*) FROM "{schema}"."{table}"')
                )
                for table in old_tables
            }
            personal = {
                t.name: list(connection.execute(sa.select(t)).mappings())
                for t in (m.watches, m.correction_versions)
            }
            command.upgrade(config, "head")
            assert before == {
                table: connection.scalar(
                    sa.text(f'SELECT count(*) FROM "{schema}"."{table}"')
                )
                for table in old_tables
            }
            assert personal == {
                t.name: list(connection.execute(sa.select(t)).mappings())
                for t in (m.watches, m.correction_versions)
            }
            binding = connection.execute(sa.select(m.watch_sources)).mappings().one()
            assert binding["method_id"] == mid and binding["activity_id"] == aid
            assert (
                connection.scalar(
                    sa.select(sa.func.count()).select_from(m.method_versions)
                )
                > 0
            )
            assert (
                connection.scalar(
                    sa.select(sa.func.count()).select_from(m.imported_split_reviews)
                )
                == 5
            )
            assert (
                connection.scalar(
                    sa.select(sa.func.count()).select_from(m.split_versions)
                )
                == 0
            )
            # Roll back the whole private schema, including DDL.
            connection.rollback()
