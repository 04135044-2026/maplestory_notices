"""Rollout preconditions stop drift, and saved classification calls import once."""

import json

import pytest
import sqlalchemy as sa
from test_model_calls import artifact
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import model_call_import as importer
from app import models as m
from app import reward_class_rollout as rollout
from app.periods import FIXED_NOW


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


def test_preflight_checks_revision_reward_hash_terms_and_source_without_writes(
    summary_db,
    monkeypatch,
):
    conn, _, _, schema = summary_db
    insert_rewards(conn, [f"R{i}" for i in range(452)])
    for term in ("床", "壁爐"):
        conn.execute(
            m.search_category_terms.insert().values(
                id=term,
                term=term,
                normalized_term=term,
                category="家具",
                enabled=True,
                builtin=False,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
    source = {
        name: [
            dict(r) for r in conn.execute(sa.select(m.metadata.tables[name])).mappings()
        ]
        for name in ("rewards", "activities")
    }
    assert (
        rollout.baseline(conn, source, schema=schema, revision=rollout.HEAD)["rewards"]
        == 452
    )
    before = rollout.rows_sha(source["rewards"])
    with pytest.raises(ValueError, match="revision differs"):
        rollout.baseline(conn, source, schema=schema)
    for table, values, message in (
        (m.rewards, {"name": "drift"}, "checksum differs"),
        (m.search_category_terms, {"category": "其他"}, "terms differ"),
        (m.activities, {"title": "drift"}, "Source table differs"),
    ):
        with conn.begin_nested() as transaction:
            conn.execute(table.update().values(**values))
            with pytest.raises(ValueError, match=message):
                rollout.baseline(conn, source, schema=schema, revision=rollout.HEAD)
            transaction.rollback()
    assert rollout.rows_sha(conn.execute(sa.select(m.rewards)).mappings()) == before
    nid = conn.scalar(sa.select(m.notices.c.id))
    sid = conn.scalar(
        sa.select(m.source_snapshots.c.id).where(m.source_snapshots.c.notice_id == nid)
    )
    # This fixture is pinned to v2; exercise report aggregation without mutating
    # its immutable rule choice. The full clone rehearsal covers real Node rules.
    monkeypatch.setattr(rollout, "effective_rule", lambda: sa.literal("node"))
    conn.execute(
        m.imported_split_reviews.insert().values(
            notice_id=nid, snapshot_id=sid, entries=[]
        )
    )
    reported = rollout.split_plan(conn)
    assert reported and sum(r["rewards_before"] for r in reported) == 452
    assert all(r["rewards_after"] >= r["rewards_before"] for r in reported)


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
