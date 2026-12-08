import socket

import pytest
from sqlalchemy import text
from subprocess_guard.database_guard import install

from app.config import Settings, postgres_url
from app.db import create_database

install()


@pytest.fixture(autouse=True)
def block_real_network(monkeypatch):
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


@pytest.fixture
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
