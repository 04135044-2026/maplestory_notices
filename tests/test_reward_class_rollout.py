"""Rollout preconditions stop drift, and saved classification calls import once."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from test_model_calls import artifact
from test_reward_table_rows import prepared
from test_summary_apply import summary_db as summary_db

from app import model_call_import as importer
from app import models as m
from app import reward_class_rollout as rollout
from app.periods import FIXED_NOW
from app.row_writer import write_rows


def test_saved_classification_attempts_use_existing_importer_and_validate_all(
    summary_db, tmp_path
):
    conn, *_ = summary_db
    row = artifact(tmp_path)
    attempt = row["trace"]["generation_attempts"][0]
    attempt["started_at"] = "2026-12-09T12:00:00+00:00"
    (tmp_path / "attempts.jsonl").write_text(
        json.dumps(attempt) + "\n", encoding="utf-8"
    )
    runs = [(tmp_path, "獎勵分類")]
    assert importer.import_runs(conn, runs)["new"] == 1
    assert importer.import_runs(conn, runs, apply=True)["new"] == 1
    assert importer.import_runs(conn, runs, apply=True)["existing"] == 1
    saved = conn.execute(sa.select(m.model_calls)).mappings().one()
    assert saved["purpose"] == "獎勵分類" and saved["method_id"] is None
    assert saved["total_tokens"] == 30 and saved["input_hash"] is None
    assert "private original" not in str(dict(saved))
    (tmp_path / "attempts.jsonl").write_text(
        json.dumps(attempt) + "\n{}\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="entire import rejected"):
        importer.import_runs(conn, runs, apply=True)
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls)) == 1


@pytest.fixture
def planned(summary_db, tmp_path, monkeypatch):
    conn, _, config, schema = summary_db
    rows = prepared()
    rows["rewards"] = {}
    rows["periods"] = {
        k: r for k, r in rows["periods"].items() if r["reward_id"] is None
    }
    write_rows(conn, rows, table_rewards=False)
    command.downgrade(config, rollout.OLD)
    nid = conn.scalar(sa.select(m.notices.c.id))
    sid = conn.scalar(
        sa.select(m.source_snapshots.c.id).where(m.source_snapshots.c.notice_id == nid)
    )
    # Keep the fixture's immutable v2 rule and exercise Node report aggregation.
    monkeypatch.setattr(rollout, "effective_rule", lambda: sa.literal("node"))
    conn.execute(
        m.imported_split_reviews.insert().values(
            notice_id=nid, snapshot_id=sid, entries=[]
        )
    )
    directory = tmp_path / "calls"
    attempt = artifact(directory)["trace"]["generation_attempts"][0]
    attempt["started_at"] = FIXED_NOW.isoformat()
    (directory / "attempts.jsonl").write_text(
        json.dumps(attempt) + "\n", encoding="utf-8"
    )
    runs = [(directory, "獎勵分類")]
    calls, invalid = importer.read_run(directory, "獎勵分類")
    assert not invalid
    batches = {
        0: dict(
            labels=[
                dict(name=name, fine="椅子", not_item=False, uncertain=False)
                for name in ("測試椅子", "未出現的已審核名稱")
            ],
            trace=dict(actual_model="fake"),
        )
    }
    events = []

    @contextmanager
    def transactions(database, selected_schema, *, readonly=False):
        events.append("read" if readonly else "write")
        with conn.begin_nested():
            yield conn

    monkeypatch.setattr(rollout, "transaction", transactions)
    monkeypatch.setattr(rollout, "load_artifacts", lambda _: (batches, runs, calls))
    monkeypatch.setattr(
        rollout,
        "Settings",
        lambda: SimpleNamespace(
            maple_py_read_only=False,
            maple_py_database_url="postgresql://fake/maple_py",
            maple_test_database_url="postgresql://fake/maple_test",
        ),
    )
    monkeypatch.setattr(
        rollout,
        "create_database",
        lambda _: SimpleNamespace(close=lambda: events.append("close")),
    )
    monkeypatch.setattr(rollout, "site", lambda action, _: events.append(action))
    monkeypatch.setattr(rollout, "backup", lambda *_: pytest.fail("No backup expected"))
    plan = rollout.make_plan(conn, batches, calls, database="maple_py")
    path = tmp_path / "plan.json"
    rollout.write(path, plan)
    return SimpleNamespace(
        conn=conn,
        config=config,
        schema=schema,
        plan=plan,
        path=path,
        batches=batches,
        runs=runs,
        calls=calls,
        events=events,
    )


def test_read_only_plan_accepts_current_sources_and_reports_unseen_and_absent_names(
    planned, monkeypatch, tmp_path
):
    def only_reads(conn, cursor, statement, parameters, context, executemany):
        assert statement.lstrip().upper().startswith("SELECT"), statement

    sa.event.listen(planned.conn, "before_cursor_execute", only_reads)
    try:
        plan = rollout.make_plan(
            planned.conn, planned.batches, planned.calls, database="maple_py"
        )
        rollout.verify_plan(planned.conn, plan)
    finally:
        sa.event.remove(planned.conn, "before_cursor_execute", only_reads)
    assert (
        plan["rewards_before"] == 0
        and plan["new_rewards"] == plan["rewards_after"] == 2
    )
    assert plan["reviewed_classes"] == 2 and plan["reviewed_names_absent_count"] == 1
    assert plan["new_names_count"] == plan["unclassified_count"] == 1
    assert plan["new_names"][0]["name"] == "測試幣"
    assert sum(r["rewards_after"] for r in plan["node_manual_splits"]) == 2
    rollout.main(["--database", "maple_py", "--output", str(tmp_path / "readonly")])
    saved = json.loads((tmp_path / "readonly/plan.json").read_text(encoding="utf-8"))
    assert saved["fingerprint"] == plan["fingerprint"]
    assert planned.events == ["read", "close"]


@pytest.mark.parametrize(
    "table,values",
    [
        (m.original_blocks, {"text": "changed"}),
        (m.search_category_terms, None),
        (m.rewards, None),
        (m.activities, {"title": "changed"}),
    ],
)
def test_fingerprint_drift_stops_before_site_control(planned, tmp_path, table, values):
    if table is m.search_category_terms:
        planned.conn.execute(
            table.insert().values(
                id="床",
                term="床",
                normalized_term="床",
                category="家具",
                enabled=True,
                builtin=False,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
    elif table is m.rewards:
        rollout.backfill(planned.conn, apply=True)
    else:
        planned.conn.execute(table.update().values(**values))
    out = tmp_path / "stale"
    with pytest.raises(RuntimeError, match="Rollout stopped"):
        rollout.main(
            [
                "--database",
                "maple_py",
                "--apply",
                "--plan",
                str(planned.path),
                "--output",
                str(out),
            ]
        )
    assert planned.events == ["read", "close"]
    state = json.loads((out / "state.json").read_text(encoding="utf-8"))
    assert state["phase"] == "pre_stop_check" and state["site_state"] == "untouched"
    assert (
        "not stopped" in state["recovery"]
        and "Keep site offline" not in state["recovery"]
    )


def test_change_during_stop_is_checked_before_backup(planned, monkeypatch, tmp_path):
    def site(action, output):
        planned.events.append(action)
        planned.conn.execute(m.activities.update().values(title="changed during stop"))

    monkeypatch.setattr(rollout, "site", site)
    out = tmp_path / "race"
    with pytest.raises(RuntimeError):
        rollout.main(
            [
                "--database",
                "maple_py",
                "--apply",
                "--plan",
                str(planned.path),
                "--output",
                str(out),
            ]
        )
    assert planned.events == ["read", "stop", "read", "close"]
    state = json.loads((out / "state.json").read_text(encoding="utf-8"))
    assert (
        state["phase"] == "post_stop_check" and "Keep site offline" in state["recovery"]
    )


def test_planning_failure_does_not_claim_site_was_stopped(
    planned, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        rollout, "make_plan", lambda *a, **kw: rollout.require(False, "Cannot plan")
    )
    out = tmp_path / "failed-plan"
    with pytest.raises(RuntimeError):
        rollout.main(["--database", "maple_py", "--output", str(out)])
    assert planned.events == ["read", "close"]
    state = json.loads((out / "state.json").read_text(encoding="utf-8"))
    assert (
        "Read-only planning failed" in state["recovery"]
        and "Keep site offline" not in state["recovery"]
    )


def test_plan_counts_drive_apply_and_new_names_remain_for_manual_classification(
    planned,
):
    rollout.verify_plan(planned.conn, planned.plan)
    command.upgrade(planned.config, rollout.HEAD)
    rollout.verify_plan(planned.conn, planned.plan, migrated=True)
    report = rollout.apply_data(
        planned.conn, planned.batches, planned.runs, planned.calls, planned.plan
    )
    assert report["rewards_after"] == 2 and report["classes"] == 2
    assert (
        report["imported"]["new"] == 1 and report["calls_after"]["total_tokens"] == 30
    )
    assert report["unclassified_count"] == 1
    assert [r["name"] for r in rollout.unclassified_candidates(planned.conn)] == [
        "測試幣"
    ]
    assert (
        planned.conn.scalar(
            sa.select(sa.func.count()).select_from(m.reward_class_corrections)
        )
        == 0
    )


def test_missing_plan_or_modified_plan_is_rejected_before_database_open(
    planned, tmp_path
):
    with pytest.raises(ValueError, match="requires --apply --plan"):
        rollout.main(
            ["--database", "maple_py", "--apply", "--output", str(tmp_path / "no-plan")]
        )
    modified = {**planned.plan, "rewards_after": 9999}
    rollout.write(planned.path, modified)
    with pytest.raises(ValueError, match="Plan checksum differs"):
        rollout.main(
            [
                "--database",
                "maple_py",
                "--apply",
                "--plan",
                str(planned.path),
                "--output",
                str(tmp_path / "bad-plan"),
            ]
        )
    assert planned.events == []


def test_revision_drift_stops_before_site_control(planned, tmp_path):
    planned.conn.execute(
        sa.text(f'UPDATE "{planned.schema}".alembic_version SET version_num=:version'),
        {"version": "0021_rules_v2"},
    )
    with pytest.raises(RuntimeError):
        rollout.main(
            [
                "--database",
                "maple_py",
                "--apply",
                "--plan",
                str(planned.path),
                "--output",
                str(tmp_path / "revision-drift"),
            ]
        )
    assert planned.events == ["read", "close"]


def test_readonly_transaction_uses_postgres_enforcement_and_consistent_snapshot(
    test_database,
):
    with rollout.transaction(test_database, None, readonly=True) as conn:
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
        assert (
            conn.exec_driver_sql("SHOW transaction_isolation").scalar_one()
            == "repeatable read"
        )
        with pytest.raises(sa.exc.DBAPIError, match="read-only transaction"):
            conn.exec_driver_sql("CREATE SCHEMA py_test_forbidden_readonly")


def test_test_database_requires_private_schema_before_opening_connection(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        rollout, "create_database", lambda *_: pytest.fail("No database should open")
    )
    with pytest.raises(ValueError, match="private schema"):
        rollout.main(["--database", "maple_test", "--output", str(tmp_path)])
    with pytest.raises(ValueError, match="default schema"):
        rollout.main(
            ["--database", "maple_py", "--schema", "public", "--output", str(tmp_path)]
        )
