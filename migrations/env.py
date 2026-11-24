import re

from alembic import context
from sqlalchemy import text

from app.config import Settings, postgres_url
from app.db import create_database
from app.logging import configure_logging
from app.models import metadata

config = context.config


def run_migrations(connection, schema=None):
    context.configure(
        connection=connection,
        target_metadata=metadata,
        version_table_schema=schema,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    # No credentials are needed to inspect the generated migration SQL.
    context.configure(url="postgresql+psycopg://", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
elif (connection := config.attributes.get("connection")) is not None:
    # External connections are reserved for transactionally isolated tests.
    if (
        connection.engine.url.database != "maple_test"
        or not connection.in_transaction()
    ):
        raise ValueError("Migration tests require a maple_test transaction")
    schema = config.attributes.get("version_table_schema", "")
    if not re.fullmatch(r"py_test_[0-9a-f]{32}", schema):
        raise ValueError("Migration tests require a private version-table schema")
    if (
        connection.execute(text("SELECT current_database()")).scalar_one()
        != "maple_test"
    ):
        raise ValueError("Migration tests require maple_test")
    run_migrations(
        connection.execution_options(schema_translate_map={None: schema}), schema
    )
else:
    configure_logging()
    settings = Settings()
    if settings.maple_py_database_url is None:
        raise ValueError("Configure MAPLE_PY_DATABASE_URL before running migrations")
    database = create_database(postgres_url(settings.maple_py_database_url, "maple_py"))
    try:
        with database.engine.connect() as connection:
            run_migrations(connection)
    finally:
        database.close()
