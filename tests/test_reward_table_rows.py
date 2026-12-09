"""Real write boundary, backfill, version history, shared reports and Node safety."""

import sqlalchemy as sa
from test_summary_apply import HTML, URL
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.discovery import prepare_notice
from app.periods import FIXED_NOW
from app.reward_table_backfill import backfill
from app.row_writer import write_rows

TABLE = (
    "<table><tr><th>階段</th><th>道具</th><th>數量</th></tr>"
    '<tr><td rowspan="2">10次</td><td>測試椅子(永久)</td><td>1</td></tr>'
    "<tr><td>測試幣</td><td>5</td></tr></table>"
)


def prepared(html=TABLE):
    return prepare_notice(
        URL,
        {
            "title": "Summary",
            "html": HTML.replace("<p>完成任務可領取測試幣十枚</p>", html),
        },
        FIXED_NOW,
        rule_version="v2",
    )[0]


def rewards(conn):
    return list(conn.execute(sa.select(m.rewards)).mappings())


def test_common_writer_adds_rows_with_periods_and_watch_context(summary_db):
    conn, *_ = summary_db
    rows = prepared()
    report = write_rows(conn, rows)
    assert report["methods"][0]["reason"] is None
    added = [r for r in rewards(conn) if (r["search_context"] or {}).get("table_rule")]
    assert {r["name"] for r in added} == {"測試椅子(永久)", "測試幣"}, report
    assert all(r["condition"] == "10次" and r["source_id"] for r in added)
    assert any(e["rows"] for e in report["methods"])
    contexts = conn.scalars(sa.select(m.activity_versions.c.watch_context)).all()
    assert any(
        w["label"] == "測試椅子(永久)" for context in contexts for w in context or []
    )
    before = len(rewards(conn))
    write_rows(conn, rows)
    assert len(rewards(conn)) == before


def test_default_backfill_is_read_only_apply_idempotent_and_preserves_existing(
    summary_db,
):
    conn, *_ = summary_db
    rows = prepared()
    # Store exactly the source/version rows that existed before this feature.
    rows["rewards"] = {}
    rows["periods"] = {
        k: r for k, r in rows["periods"].items() if r["reward_id"] is None
    }
    write_rows(conn, rows, table_rewards=False)
    before = rewards(conn)
    plan = backfill(conn)
    assert plan["new_rewards"] == 2 and rewards(conn) == before
    assert {n["name"] for n in plan["candidates"]} >= {"測試椅子(永久)", "測試幣"}
    assert backfill(conn, apply=True)["new_rewards"] == 2
    assert backfill(conn, apply=True)["new_rewards"] == 0
    assert len(rewards(conn)) == len(before) + 2


def test_existing_legacy_rewards_are_untouched_in_all_versions(summary_db):
    conn, *_ = summary_db
    rows = prepared()
    write_rows(conn, rows)
    conn.execute(m.rewards.update().values(search_context={}))
    before = rewards(conn)
    assert before
    report = write_rows(conn, rows)
    assert rewards(conn) == before
    assert any(e["reason"] == "existing_legacy_rewards" for e in report["methods"])


def test_shared_tables_report_counts_and_examples_without_inserting(summary_db):
    conn, *_ = summary_db
    rows = prepared()
    for link in rows["method_blocks"].values():
        link["role"] = "shared"
    rows["rewards"] = {}
    rows["periods"] = {
        k: r for k, r in rows["periods"].items() if r["reward_id"] is None
    }
    report = write_rows(conn, rows)
    assert not rewards(conn)
    assert any(
        g["row_count"] == 2 and g["method_count"] >= 1 and len(g["examples"]) == 2
        for g in report["shared"]
    )


def test_image_table_never_leaves_legacy_heuristic_rewards(summary_db):
    conn, *_ = summary_db
    rows = prepared(
        TABLE.replace("測試幣", '<img src="https://other.invalid/a.png">測試幣')
    )
    report = write_rows(conn, rows)
    assert not rewards(conn)
    assert any(e["reason"] == "image_cell" for e in report["methods"])


def test_new_source_version_keeps_old_rows_and_refreshes_watch_targets(summary_db):
    conn, *_ = summary_db
    write_rows(conn, prepared())
    old = {r["id"]: dict(r) for r in rewards(conn)}
    write_rows(conn, prepared(TABLE.replace("測試幣", "新版勳章")))
    current = rewards(conn)
    assert all(dict(r) == old[r["id"]] for r in current if r["id"] in old)
    assert len(current) == len(old) + 2
    version = next(r["activity_version_id"] for r in current if r["name"] == "新版勳章")
    context = conn.scalar(
        sa.select(m.activity_versions.c.watch_context).where(
            m.activity_versions.c.id == version
        )
    )
    labels = {w["label"] for w in context if w["kind"] == "reward"}
    assert "新版勳章" in labels and "測試幣" not in labels


def test_same_reward_in_different_rows_has_one_watch_target(summary_db):
    conn, *_ = summary_db
    write_rows(conn, prepared(TABLE.replace("測試幣", "測試椅子(永久)")))
    assert len(rewards(conn)) == 2
    contexts = conn.scalars(sa.select(m.activity_versions.c.watch_context)).all()
    targets = [w for c in contexts for w in c or [] if w["kind"] == "reward"]
    assert len({w["id"] for w in targets}) == len(targets) == 1
