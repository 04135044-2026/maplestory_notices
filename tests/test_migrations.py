from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema

from app.config import ROOT
from app.image_rules import INITIAL, rule_table
from app.image_schema import review_tables, tables
from app.models import metadata


def migration_config():
    return Config(str(ROOT / "alembic.ini"))


def test_offline_sql_has_only_extension_and_alembic_metadata():
    config = migration_config()
    config.output_buffer = StringIO()
    command.upgrade(config, "0001_enable_vector", sql=True)
    sql = config.output_buffer.getvalue()
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql
    assert sql.count("CREATE TABLE") == 1
    assert "CREATE TABLE alembic_version" in sql
    config.output_buffer = StringIO()
    command.downgrade(config, "0001_enable_vector:base", sql=True)
    assert "DROP EXTENSION" not in config.output_buffer.getvalue()


@pytest.mark.parametrize(
    ("database", "transaction", "schema"),
    [
        ("maple_native", True, ""),
        ("maple_test", False, ""),
        ("maple_test", True, "public"),
    ],
)
def test_external_migration_connections_require_isolated_test_transaction(
    database, transaction, schema
):
    connection = SimpleNamespace(
        engine=SimpleNamespace(url=make_url(f"postgresql://localhost/{database}")),
        in_transaction=lambda: transaction,
    )
    config = migration_config()
    config.attributes.update(connection=connection, version_table_schema=schema)
    with pytest.raises(ValueError, match="Migration tests require"):
        command.upgrade(config, "head")


@pytest.mark.database
def test_image_rules_upgrade_and_downgrade_preserve_0031_data(test_database):
    schema = "py_test_" + uuid4().hex
    private = MetaData(schema=schema)
    drafts, jobs = tables(private)
    urls, reviews = review_tables(private)
    versions = rule_table(private)
    sha = "a" * 64
    url = "https://example.org/image.png"
    with test_database.engine.connect() as connection:
        with connection.begin() as transaction:
            connection.execute(CreateSchema(schema))
            config = migration_config()
            config.attributes.update(connection=connection, version_table_schema=schema)
            command.upgrade(config, "0031_image_drafts")
            connection.execute(
                drafts.insert().values(
                    sha256=sha,
                    classification={
                        "group": "appearance",
                        "manual": True,
                        "title": "手動名稱",
                    },
                    selected=True,
                    claude={"text": "甲"},
                    codex={"text": "乙"},
                )
            )
            connection.execute(urls.insert().values(url=url, sha256=sha))
            connection.execute(
                reviews.insert().values(
                    sha256=sha, content={"text": "甲"}, unused=False
                )
            )
            connection.execute(
                jobs.insert().values(
                    id="job", operation="classify", status="done", urls=[url]
                )
            )

            def image_rows():
                return [
                    connection.execute(select(table)).one()
                    for table in (drafts, urls, reviews, jobs)
                ]

            before = image_rows()
            command.upgrade(config, "0032_image_rules")
            assert connection.execute(select(versions.c.rules)).scalar_one() == INITIAL
            assert image_rows() == before
            command.downgrade(config, "0031_image_drafts")
            assert versions.name not in inspect(connection).get_table_names(
                schema=schema
            )
            assert image_rows() == before
            transaction.rollback()


@pytest.mark.database
def test_upgrade_downgrade_uses_private_schema_and_preserves_shared_extension(
    test_database,
):
    schema = "py_test_" + uuid4().hex
    engine = test_database.engine
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            before_tables = inspect(connection).get_table_names(schema="public")
            before_extension = connection.execute(
                text("SELECT oid, extversion FROM pg_extension WHERE extname='vector'")
            ).all()
            connection.execute(CreateSchema(schema))
            config = migration_config()
            config.attributes.update(connection=connection, version_table_schema=schema)
            command.upgrade(config, "head")
            assert set(inspect(connection).get_table_names(schema=schema)) == set(
                metadata.tables
            ) | {
                "alembic_version",
                "image_drafts",
                "image_jobs",
                "image_urls",
                "image_reviews",
                "image_rule_versions",
            }
            assert (
                connection.execute(
                    text(f'SELECT version_num FROM "{schema}".alembic_version')
                ).scalar_one()
                == "0033_infographic_storage"
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM pg_extension WHERE extname='vector'")
                ).scalar_one()
                == 1
            )
            command.downgrade(config, "base")
            assert (
                connection.execute(
                    text(f'SELECT count(*) FROM "{schema}".alembic_version')
                ).scalar_one()
                == 0
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM pg_extension WHERE extname='vector'")
                ).scalar_one()
                == 1
            )
            command.upgrade(config, "head")
            assert inspect(connection).get_table_names(schema="public") == before_tables
        finally:
            # Roll back metadata/schema changes even if a migration assertion fails.
            transaction.rollback()
        assert (
            connection.execute(
                text("SELECT to_regnamespace(:schema)"), {"schema": schema}
            ).scalar_one()
            is None
        )
        assert (
            connection.execute(
                text("SELECT oid, extversion FROM pg_extension WHERE extname='vector'")
            ).all()
            == before_extension
        )
