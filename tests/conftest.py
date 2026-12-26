import os
import socket
from contextlib import contextmanager
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.schema import CreateSchema, DropSchema
from subprocess_guard.database_guard import install

from app.config import ROOT, Settings, postgres_url
from app.db import create_database

install()


def pytest_addoption(parser):
    parser.addoption(
        "--reverse", action="store_true", help="Reverse collected test order"
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_collection_modifyitems(config, items):
    yield
    if config.getoption("--reverse"):
        items.reverse()


@pytest.fixture(scope="session", autouse=True)
def _initialized_templates():
    # Direct template tests need the filters normally installed at app startup;
    # another test creating an app must not be their hidden prerequisite.
    from app.db import Database
    from app.main import create_app

    create_app(
        Settings(
            _env_file=None,
            maple_py_database_url=None,
            maple_test_database_url=None,
            discord_webhook_url=None,
        ),
        database=Database(),
    )


@pytest.fixture(autouse=True)
def block_real_network(monkeypatch):
    # Production may enable daily imports in .env; tests opt in explicitly.
    monkeypatch.setenv("NOTICE_AUTO_CHECK_TIME", "")

    def blocked(*args, **kwargs):
        raise AssertionError(
            "Real network is disabled in pytest; inject a fake HTTP client"
        )

    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        maple_py_database_url=None,
        maple_test_database_url=None,
        discord_webhook_url=None,
    )


@pytest.fixture(scope="session")
def test_database():
    # Never fall back to the development or Node database connection.
    settings = Settings(maple_py_database_url=None)
    if settings.maple_test_database_url is None:
        pytest.skip("MAPLE_TEST_DATABASE_URL is not configured")
    database = create_database(
        postgres_url(settings.maple_test_database_url, "maple_test")
    )
    try:
        with database.engine.connect() as connection:
            assert (
                connection.execute(text("SELECT current_database()")).scalar_one()
                == "maple_test"
            )
        yield database
    finally:
        database.close()


@contextmanager
def seeded_schema(database, seed):
    """Seed once, release transaction locks, then roll back all test changes."""
    schema = "py_test_" + uuid4().hex
    with database.engine.connect() as connection:
        try:
            with connection.begin():
                assert (
                    connection.scalar(text("SELECT current_database()")) == "maple_test"
                )
                connection.execute(CreateSchema(schema))
                config = Config(str(ROOT / "alembic.ini"))
                config.attributes.update(
                    connection=connection, version_table_schema=schema
                )
                command.upgrade(config, "head")
                seeded = seed(connection)
            # A committed seed must not retain the Node import advisory lock.
            with connection.begin() as transaction:
                try:
                    yield connection, config, schema, seeded
                finally:
                    transaction.rollback()
        finally:
            connection.rollback()
            with connection.begin():
                connection.execute(DropSchema(schema, cascade=True, if_exists=True))
            assert (
                connection.scalar(
                    text("SELECT to_regnamespace(:schema)"), {"schema": schema}
                )
                is None
            )


@pytest.fixture(scope="session")
def _node_import_template(test_database):
    # Keep session fixtures in conftest: imported fixture aliases in test modules
    # have separate FixtureDefs even when their scope is changed to session.
    from test_node_import import SNAPSHOT, SNAPSHOT_SHA

    from app.import_node import import_backup
    from app.node_backup.backup import Backup

    if not SNAPSHOT.exists():
        pytest.skip("The private frozen snapshot is unavailable")
    backup = Backup.read(SNAPSHOT)
    assert backup.sha256 == SNAPSHOT_SHA
    with seeded_schema(test_database, lambda conn: import_backup(conn, backup)) as seed:
        connection, _, _, report = seed
        yield connection, report


@pytest.fixture(scope="session")
def _summary_template(test_database):
    from test_summary_apply import HTML, URL, reimport

    from app import models as m
    from app.node_backup.html import fingerprint
    from app.notice_rules import pin_rules

    nid = fingerprint(URL)[:24]

    def seed(connection):
        connection.execute(
            m.notices.insert().values(id=nid, url=URL, title="Summary", kind="version")
        )
        pin_rules(connection, [nid], "v2")
        reimport(connection, HTML)

    with seeded_schema(test_database, seed) as template:
        connection, _, schema, _ = template
        yield connection, nid, schema


@pytest.fixture
def private_trial_inputs():
    from app.organization_eval import FROZEN

    if any(not (ROOT / path).exists() for path in FROZEN):
        pytest.skip("Private frozen trial backup, manifest or model calls unavailable")


def pytest_sessionstart(session):
    if os.environ.get("CI", "").lower() not in {"true", "1"}:
        return
    settings = Settings(_env_file=None, maple_py_database_url=None)
    if not settings.maple_test_database_url:
        raise pytest.UsageError(
            "CI requires MAPLE_TEST_DATABASE_URL; database tests must run"
        )
    database = create_database(
        postgres_url(settings.maple_test_database_url, "maple_test")
    )
    try:
        with database.engine.connect() as connection:
            if connection.scalar(text("SELECT current_database()")) != "maple_test":
                raise ValueError("Wrong test database")
    except Exception:
        # Do not expose connection strings or credentials in public CI logs.
        raise pytest.UsageError(
            "CI cannot connect to maple_test; check service and test role"
        ) from None
    finally:
        database.close()
