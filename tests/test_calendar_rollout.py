"""The additive migration preserves content; production backup precedes DDL."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from alembic import command
from test_summary_apply import summary_db as summary_db

from app import models as m
from maintenance import calendar_rollout as rollout


def test_calendar_migration_preserves_every_existing_table(summary_db):
    conn, _, config, _ = summary_db
    protected = [
        t
        for t in m.metadata.sorted_tables
        if t.name
        not in {
            "calendar_exports",
            "summary_jobs",
            "summary_drafts",
            "recurrence_anchors",
        }
    ]
    # Inspect the 0027 tables only; later migrations are outside this rollout.
    command.downgrade(config, rollout.HEAD)
    before = rollout.inventory(conn, protected)
    command.downgrade(config, rollout.OLD)
    assert rollout.inventory(conn, protected) == before
    command.upgrade(config, rollout.HEAD)
    assert rollout.inventory(conn, protected) == before


def test_failed_backup_does_not_attempt_production_migration(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        rollout,
        "Settings",
        lambda: SimpleNamespace(
            maple_py_database_url="postgresql+psycopg://localhost/maple_py"
        ),
    )

    class Connection:
        def execute(self, *args):
            calls.append("lock")

        def scalar(self, *args):
            return rollout.OLD

        def commit(self):
            pass

        def rollback(self):
            pass

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(
        rollout,
        "create_database",
        lambda url: SimpleNamespace(
            engine=SimpleNamespace(connect=connect, url="unused"), close=lambda: None
        ),
    )
    monkeypatch.setattr(
        rollout.command,
        "upgrade",
        lambda *args: pytest.fail("Migration must not run after a failed backup"),
    )

    def fail(*args):
        calls.append("backup")
        raise RuntimeError("Backup failure")

    monkeypatch.setattr(rollout, "backup", fail)
    with pytest.raises(RuntimeError, match="Backup failure"):
        rollout.apply(tmp_path / "apply")
    assert calls == ["lock", "backup", "lock"]
