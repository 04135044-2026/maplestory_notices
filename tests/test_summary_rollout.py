"""The rollout refuses unsafe inputs and preserves all preexisting data."""

import sys
from types import SimpleNamespace

import pytest
from alembic import command
from test_summary_apply import summary_db as summary_db

from maintenance import summary_rollout as rollout


def test_migration_preserves_all_tables(summary_db):
    conn, _, config, schema = summary_db
    command.downgrade(config, rollout.OLD)
    protected = rollout.tables(conn, schema)
    before = rollout.inventory(conn, protected)
    command.upgrade(config, rollout.HEAD)
    result = rollout.verify(conn, schema, protected, before, {})
    assert result["protected_tables_unchanged"]
    assert set(result["new_tables"]) == rollout.NEW
    conn.execute(protected[0].delete())
    if before[protected[0].name]["count"]:
        with pytest.raises(ValueError, match="Existing data changed"):
            rollout.verify(conn, schema, protected, before, {})


@pytest.mark.parametrize("action", [rollout.apply, rollout.trial])
def test_existing_output_refused_before_connecting(tmp_path, monkeypatch, action):
    def forbidden(*args):
        pytest.fail("Existing output must fail before opening any database")

    monkeypatch.setattr(rollout, "create_database", forbidden)
    monkeypatch.setattr(rollout, "isolated_database", forbidden)
    with pytest.raises(FileExistsError):
        action(tmp_path)


@pytest.mark.parametrize(
    "content",
    [
        "COPY public.activities (id) FROM stdin;\n1\n\\.\n",
        "COPY public.activities (id) FROM stdin;\n1\n",
    ],
)
def test_bad_backup_refused(tmp_path, monkeypatch, content):
    monkeypatch.setattr(rollout, "pg_tool", lambda name: name)
    monkeypatch.setattr(rollout.subprocess, "run", lambda *a, **k: None)
    (tmp_path / "backup-data.sql").write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        rollout.verify_backup(
            {"file": "unused"}, {"activities": {"count": 2}}, tmp_path
        )


def test_backup_counts_empty_tables_and_escaped_newlines(tmp_path, monkeypatch):
    monkeypatch.setattr(rollout, "pg_tool", lambda name: name)
    monkeypatch.setattr(rollout.subprocess, "run", lambda *a, **k: None)
    (tmp_path / "backup-data.sql").write_text(
        "COPY public.activities (id, text) FROM stdin;\n1\ta\\nb\n\\.\n"
        "COPY public.rewards (id) FROM stdin;\n\\.\n"
        "COPY public.alembic_version (version_num) FROM stdin;\n0028\n\\.\n",
        encoding="utf-8",
    )
    assert rollout.verify_backup(
        {"file": "unused"},
        {"activities": {"count": 1}, "rewards": {"count": 0}},
        tmp_path,
    ) == {"activities": 1, "rewards": 0, "alembic_version": 1}


@pytest.mark.parametrize("failure", ["version", "backup", "counts"])
def test_refusal_never_migrates(tmp_path, monkeypatch, failure):
    from contextlib import contextmanager

    calls = []

    class Connection:
        def execute(self, query):
            calls.append(str(query))

        def commit(self):
            pass

        def rollback(self):
            pass

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(
        rollout, "revision", lambda *a: "bad" if failure == "version" else rollout.OLD
    )
    monkeypatch.setattr(rollout, "tables", lambda *a: [])
    monkeypatch.setattr(rollout, "inventory", lambda *a: {})

    def fail(*args):
        raise ValueError("refused")

    monkeypatch.setattr(
        rollout, "backup", fail if failure == "backup" else lambda *a: {}
    )
    monkeypatch.setattr(rollout, "verify_backup", fail)
    monkeypatch.setattr(
        rollout.command, "upgrade", lambda *a: pytest.fail("Migration attempted")
    )
    db = SimpleNamespace(engine=SimpleNamespace(connect=connect, url="unused"))
    with pytest.raises(ValueError):
        rollout.upgrade_and_verify(db, tmp_path)
    assert calls == [
        "SELECT pg_advisory_lock(160012)",
        "SELECT pg_advisory_unlock(160012)",
    ]
    assert not (tmp_path / "state.json").exists()


def test_cli_errors_never_expose_credentials(tmp_path, monkeypatch, capsys):
    secret = "postgresql://user:secret@localhost/maple_py"

    def fail(*args):
        raise RuntimeError(secret)

    monkeypatch.setattr(rollout, "apply", fail)
    monkeypatch.setattr(sys, "argv", ["rollout", "apply", "--output", str(tmp_path)])
    with pytest.raises(SystemExit):
        rollout.main()
    captured = capsys.readouterr()
    assert secret not in captured.err + captured.out
    assert "secret" not in captured.err + captured.out
