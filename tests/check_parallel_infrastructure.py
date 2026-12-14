"""Standalone checks for pytest isolation; does not add collected test cases."""

# Imports follow the standalone script's repository path bootstrap.
# ruff: noqa: E402

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sqlalchemy as sa
from subprocess_guard.database_guard import install
from subprocess_guard.parallel_locks import lock_namespace, rewrite_locks

from app.config import Settings, postgres_url
from app.db import create_database

install()


def database():
    settings = Settings(maple_py_database_url=None)
    result = create_database(
        postgres_url(settings.maple_test_database_url, "maple_test")
    )
    assert result.engine is not None, "Configure MAPLE_TEST_DATABASE_URL"
    return result


def child(mode):
    assert sys.flags.utf8_mode == 1, "Worker startup must read UTF-8 paths"
    store = database()
    try:
        with store.engine.connect() as conn:
            assert conn.scalar(sa.text("SELECT current_database()")) == "maple_test"
            acquired = conn.scalar(
                sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": 160022}
            )
            write = conn.scalar(sa.text("SELECT pg_try_advisory_xact_lock(160012)"))
            if mode == "hold":
                assert acquired and write
                result = subprocess.run(
                    [sys.executable, __file__, "--child", "blocked"],
                    cwd=ROOT,
                    env={
                        key: os.environ[key]
                        for key in ("PATH", "SYSTEMROOT")
                        if key in os.environ
                    },
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                assert result.returncode == 0, result.stderr
                assert result.stdout.strip() == "blocked"
                print("READY", flush=True)
                assert sys.stdin.readline().strip() == "release"
            else:
                expected = mode == "free"
                assert acquired is expected and write is expected, (
                    mode,
                    acquired,
                    write,
                )
                print(mode, flush=True)
            if acquired:
                assert conn.scalar(
                    sa.text("SELECT pg_advisory_unlock(:key)"), {"key": 160022}
                )
    finally:
        store.close()


def main():
    namespace = lock_namespace("gw0", "a" * 32)
    assert namespace == lock_namespace("gw0", "a" * 32)
    assert namespace != lock_namespace("gw1", "a" * 32)
    assert namespace != lock_namespace("gw0", "b" * 32)
    assert lock_namespace(None, None) is None
    for sql in (
        "SELECT pg_advisory_xact_lock(160012)",
        "SELECT pg_try_advisory_lock(%(key)s)",
        "SELECT pg_advisory_unlock(%(key)s)",
        "SELECT pg_advisory_xact_lock(%(key)s::INTEGER)",
    ):
        assert rewrite_locks(sql, None) == sql
        assert f"({namespace}, " in rewrite_locks(sql, namespace)
    assert rewrite_locks("SELECT 1", namespace) == "SELECT 1"
    try:
        lock_namespace("gw0", None)
    except AssertionError:
        pass
    else:
        raise AssertionError("Missing worker metadata must fail closed")

    run_uid = "c" * 32
    environment = {
        **os.environ,
        "PYTEST_XDIST_WORKER": "gw0",
        "PYTEST_XDIST_TESTRUNUID": run_uid,
    }
    holder = subprocess.Popen(
        [sys.executable, __file__, "--child", "hold"],
        cwd=ROOT,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "READY", holder.stderr.read()
        for worker, expected in (("gw0", "blocked"), ("gw1", "free")):
            result = subprocess.run(
                [sys.executable, __file__, "--child", expected],
                cwd=ROOT,
                env={**environment, "PYTEST_XDIST_WORKER": worker},
                capture_output=True,
                text=True,
                timeout=45,
            )
            assert result.returncode == 0, result.stderr
            assert result.stdout.strip() == expected
        # A normal, non-worker connection still uses the original bigint key.
        child("free")
    finally:
        _, errors = holder.communicate("release\n", timeout=45)
    assert holder.returncode == 0, errors
    print(
        json.dumps(
            {
                "same_worker_contention": True,
                "different_workers_independent": True,
                "custom_child_env_retains_identity": True,
                "serial_sql_unchanged": True,
                "database": "maple_test",
            }
        )
    )


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        main()
