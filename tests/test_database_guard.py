"""Database isolation must hold for direct drivers and child processes."""

import asyncio
import os
import subprocess
import sys

import psycopg
import pytest
import sqlalchemy as sa

from app.config import Settings


def test_default_settings_cannot_read_production_url_from_dotenv():
    settings = Settings()
    assert settings.maple_py_database_url is None
    assert os.environ["MAPLE_DATABASE_URL"] == ""


@pytest.mark.parametrize("database", ["maple_py", "maple_native"])
def test_engine_is_blocked_before_creator_or_pool_access(database):
    calls = []
    engine = sa.create_engine(
        f"postgresql+psycopg://ignored/{database}", creator=lambda: calls.append(True)
    )
    try:
        with pytest.raises(AssertionError, match="pytest database guard"):
            engine.connect()
        assert not calls
    finally:
        engine.dispose()


@pytest.mark.parametrize("connect", [psycopg.connect, psycopg.Connection.connect])
@pytest.mark.parametrize("database", ["maple_py", "maple_native"])
def test_direct_driver_and_url_encoded_database_are_blocked(connect, database):
    encoded = database.replace("_", "%5F")
    with pytest.raises(AssertionError, match="pytest database guard"):
        connect(f"postgresql://ignored@127.0.0.1:1/{encoded}")


def test_driver_kwargs_cannot_override_safe_url_to_production():
    engine = sa.create_engine(
        "postgresql+psycopg://ignored@127.0.0.1:1/maple_test",
        connect_args={"dbname": "maple_py"},
    )
    try:
        with pytest.raises(AssertionError, match="pytest database guard"):
            engine.connect()
    finally:
        engine.dispose()


def test_async_driver_is_blocked():
    with pytest.raises(AssertionError, match="pytest database guard"):
        asyncio.run(
            psycopg.AsyncConnection.connect("host=127.0.0.1 port=1 dbname=maple_py")
        )


@pytest.mark.parametrize("connect", [psycopg.connect, psycopg.Connection.connect])
def test_none_dbname_does_not_hide_protected_database_in_conninfo(connect):
    with pytest.raises(AssertionError, match="blocked maple_py"):
        connect("host=127.0.0.1 port=1 dbname=maple_py", dbname=None)


@pytest.mark.parametrize("custom_env", [False, True])
@pytest.mark.parametrize("database", ["maple_py", "maple_native"])
@pytest.mark.parametrize("driver", ["sqlalchemy", "psycopg"])
def test_child_cannot_restore_production_config_or_connect(
    tmp_path, custom_env, database, driver
):
    code = f"""
import os
assert os.environ['MAPLE_PY_DATABASE_URL'] == ''
assert os.environ['MAPLE_DATABASE_URL'] == ''
assert os.environ['PGDATABASE'] == 'maple_test'
try:
    if {driver!r} == 'sqlalchemy':
        import sqlalchemy as sa
        sa.create_engine('postgresql+psycopg://ignored@127.0.0.1:1/{database}').connect()
    else:
        import psycopg
        psycopg.connect('host=127.0.0.1 port=1 dbname={database}')
except AssertionError as exc:
    assert 'pytest database guard' in str(exc)
    print('BLOCKED BEFORE CONNECT')
else:
    raise AssertionError('Production connection escaped the child guard')
"""
    environment = None
    if custom_env:
        environment = {
            **os.environ,
            "MAPLE_PY_DATABASE_URL": "postgresql://ignored/maple_py",
            "MAPLE_DATABASE_URL": "postgresql://ignored/maple_native",
            "PGDATABASE": "maple_py",
            "PYTHONPATH": "",
        }
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "BLOCKED BEFORE CONNECT"


@pytest.mark.parametrize("flag", ["-I", "-E", "-S", "-IS", "-ES"])
@pytest.mark.parametrize("as_string", [False, True])
def test_python_child_cannot_disable_guard_startup(flag, as_string):
    args = [sys.executable, flag, "-c", "pass"]
    with pytest.raises(AssertionError, match="startup bypass"):
        subprocess.run(subprocess.list2cmdline(args) if as_string else args, check=True)


@pytest.mark.database
def test_maple_test_remains_available(test_database):
    with test_database.engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT current_database()")) == "maple_test"
