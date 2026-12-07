"""Exercise the exact production predicate and rollback using maple_test only."""

import json

import pytest
import sqlalchemy as sa
from test_model_stats import call
from test_summary_apply import summary_db as summary_db

from app import models as m
from maintenance import cleanup_issue45_fake_calls as clean


def seed(conn, *, missing=False):
    rows = [
        call(1, run_id=run, target_key=target, configured_model="fake-0")
        for run in clean.RUN_IDS
        for target in ("m0", "m2")
    ]
    conn.execute(m.model_calls.insert(), rows[:-1] if missing else rows)


def test_only_approved_fake_rows_are_deleted_and_backup_is_complete(
    summary_db, tmp_path
):
    conn, _, _, schema = summary_db
    seed(conn)
    conn.execute(
        m.model_calls.insert(),
        [
            call(1, run_id=clean.RUN_IDS[0], target_key="real", provider="real"),
            call(1, run_id="unrelated-fake", target_key="m0"),
        ],
    )
    before = clean.snapshot(conn, schema)
    with conn.begin_nested():
        result = clean.cleanup(conn, tmp_path, schema=schema)
    assert (
        result["deleted"] == 4 and result["other_tables_unchanged"] == len(before) - 1
    )
    backup = json.loads(
        (tmp_path / "fake-model-calls-backup.json").read_text(encoding="utf-8")
    )
    assert len(backup["rows"]) == 4
    assert all(
        r["provider"] == "fake" and r["run_id"] in clean.RUN_IDS for r in backup["rows"]
    )
    assert set(backup["rows"][0]) == set(m.model_calls.c.keys())
    remaining = conn.execute(
        sa.select(m.model_calls.c.provider, m.model_calls.c.target_key)
    ).all()
    assert set(remaining) == {("real", "real"), ("fake", "m0")}
    after = clean.snapshot(conn, schema)
    assert all(before[k] == after[k] for k in before if k != "model_calls")


def test_wrong_count_does_not_back_up_or_delete(summary_db, tmp_path):
    conn, _, _, schema = summary_db
    seed(conn, missing=True)
    before = clean.snapshot(conn, schema)
    with pytest.raises(ValueError, match="exactly 4"), conn.begin_nested():
        clean.cleanup(conn, tmp_path, schema=schema)
    assert clean.snapshot(conn, schema) == before
    assert not list(tmp_path.iterdir())


def test_existing_backup_is_never_overwritten(summary_db, tmp_path):
    conn, _, _, schema = summary_db
    seed(conn)
    backup = tmp_path / "fake-model-calls-backup.json"
    backup.write_text("preserved", encoding="utf-8")
    with pytest.raises(FileExistsError), conn.begin_nested():
        clean.cleanup(conn, tmp_path, schema=schema)
    assert len(clean.selected(conn, schema)) == 4
    assert backup.read_text(encoding="utf-8") == "preserved"


def test_verification_failure_rolls_back_all_deletions(
    summary_db, tmp_path, monkeypatch
):
    conn, _, _, schema = summary_db
    seed(conn)
    original = clean.snapshot
    calls = []

    def changed(connection, schema):
        value = original(connection, schema)
        calls.append(True)
        if len(calls) == 2:
            value["activities"] = {"rows": -1, "sha256": "changed"}
        return value

    monkeypatch.setattr(clean, "snapshot", changed)
    with (
        pytest.raises(RuntimeError, match="Another table changed"),
        conn.begin_nested(),
    ):
        clean.cleanup(conn, tmp_path, schema=schema)
    assert len(clean.selected(conn, schema)) == 4
    assert (
        len(
            json.loads(
                (tmp_path / "fake-model-calls-backup.json").read_text(encoding="utf-8")
            )["rows"]
        )
        == 4
    )
