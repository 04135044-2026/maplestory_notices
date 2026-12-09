"""Real write boundary, backfill, version history, shared reports and Node safety."""

import pytest
import sqlalchemy as sa
from test_summary_apply import HTML, URL
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.discovery import prepare_notice
from app.periods import FIXED_NOW
from app.reward_table_backfill import backfill
from app.reward_table_rows import enrich_rows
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
    assert all(r["condition"] == "階段：10次" and r["source_id"] for r in added)
    assert any(e["rows"] for e in report["methods"])
    contexts = conn.scalars(sa.select(m.activity_versions.c.watch_context)).all()
    assert any(
        w["label"] == "測試椅子(永久)" for context in contexts for w in context or []
    )
    before = len(rewards(conn))
    write_rows(conn, rows)
    assert len(rewards(conn)) == before


def test_multiline_rewards_keep_line_identity_and_backfill_is_repeatable(summary_db):
    conn, *_ = summary_db
    rows = prepared(
        "<table><tr><th>任務</th><th>獎勵</th><th>發放數量</th>"
        "<th>追加獎勵</th><th>數量</th></tr>"
        "<tr><td>創建  \t角色</td><td>測試椅子<br>測試椅子</td><td>1<br>1</td>"
        "<td>—</td><td>—</td></tr></table>"
    )
    rows["rewards"] = {}
    rows["periods"] = {
        k: r for k, r in rows["periods"].items() if r["reward_id"] is None
    }
    write_rows(conn, rows, table_rewards=False)
    report = backfill(conn)
    assert report["new_rewards"] == 2
    assert sum(e["skipped_placeholder_cells"] for e in report["methods"]) == 1
    assert backfill(conn, apply=True)["new_rewards"] == 2
    added = rewards(conn)
    assert len(added) == 2 and len({r["id"] for r in added}) == 2
    assert all(
        (r["name"], r["quantity"], r["condition"])
        == ("測試椅子", "1", "任務：創建 角色")
        for r in added
    )
    assert backfill(conn, apply=True)["new_rewards"] == 0
    contexts = conn.scalars(sa.select(m.activity_versions.c.watch_context)).all()
    assert (
        sum(
            w["kind"] == "reward" and w["label"] == "測試椅子"
            for context in contexts
            for w in context or []
        )
        == 1
    )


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


@pytest.mark.parametrize("role", ["own", "shared"])
def test_existing_legacy_rewards_are_untouched_in_all_versions(summary_db, role):
    conn, *_ = summary_db
    rows = prepared()
    for link in rows["method_blocks"].values():
        link["role"] = role
    write_rows(conn, rows)
    conn.execute(m.rewards.update().values(search_context={}))
    before = rewards(conn)
    assert before
    report = write_rows(conn, rows)
    assert rewards(conn) == before
    assert any(e["reason"] == "existing_legacy_rewards" for e in report["methods"])


@pytest.mark.parametrize("method_count", [1, 2])
def test_shared_tables_write_only_for_one_method(summary_db, method_count):
    conn, *_ = summary_db
    rows = prepared()
    for link in rows["method_blocks"].values():
        link["role"] = "shared"
    if method_count == 2:
        link = next(
            r
            for r in rows["method_blocks"].values()
            if r["source_id"]
            in {
                b["source_id"]
                for b in rows["original_blocks"].values()
                if b["kind"] == "table"
            }
        )
        method = rows["methods"][(link["method_id"],)]
        rows["methods"][("shared-peer",)] = {**method, "id": "shared-peer"}
        peer = {**link, "method_id": "shared-peer"}
        key = tuple(peer[c.name] for c in m.method_blocks.primary_key.columns)
        rows["method_blocks"][key] = peer
    rows["rewards"] = {}
    rows["periods"] = {
        k: r for k, r in rows["periods"].items() if r["reward_id"] is None
    }
    report = write_rows(conn, rows)
    assert len(rewards(conn)) == (2 if method_count == 1 else 0)
    assert any(
        g["row_count"] == 2
        and g["method_count"] == method_count
        and len(g["examples"]) == 2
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


def test_shared_count_includes_current_own_method_outside_partial_projection(
    summary_db,
):
    conn, *_ = summary_db
    rows = prepared()
    block = next(
        b
        for b in rows["original_blocks"].values()
        if b["kind"] == "table"
        and any(
            r["source_id"] == b["source_id"] for r in rows["method_blocks"].values()
        )
    )
    own = next(
        r
        for r in rows["method_blocks"].values()
        if r["source_id"] == block["source_id"]
    )
    peer = next(
        r
        for r in rows["method_blocks"].values()
        if r["activity_id"] != own["activity_id"]
    )
    source_link = next(
        r for r in rows["activity_blocks"].values() if r["block_id"] == block["id"]
    )
    peer_source = {
        **source_link,
        **{k: peer[k] for k in ("activity_id", "activity_version_id")},
    }
    rows["activity_blocks"][
        tuple(peer_source[c.name] for c in m.activity_blocks.primary_key.columns)
    ] = peer_source
    peer_link = {**peer, "source_id": own["source_id"], "role": "own"}
    rows["method_blocks"][
        tuple(peer_link[c.name] for c in m.method_blocks.primary_key.columns)
    ] = peer_link
    own["role"] = "shared"
    write_rows(conn, rows, table_rewards=False)
    # Only the first activity is projected again; the other activity remains current.
    rows["activity_versions"] = {
        k: v
        for k, v in rows["activity_versions"].items()
        if v["activity_id"] == own["activity_id"]
    }
    rows["method_blocks"] = {
        k: v
        for k, v in rows["method_blocks"].items()
        if v["activity_id"] == own["activity_id"]
    }
    rows["rewards"] = {}
    _, report = enrich_rows(conn, rows)
    table = next(g for g in report["shared"] if g["block_id"] == block["id"])
    assert table["method_count"] == 2 and table["treatment"] == "report_only"
    assert not any(e["source_id"] == own["source_id"] for e in report["methods"])


def test_parallel_rewards_write_distinct_groups_and_idempotent_watch_targets(
    summary_db,
):
    conn, *_ = summary_db
    rows = prepared(
        "<table><tr><th>階段</th><th>一般獎勵</th><th>數量</th>"
        "<th>進階獎勵</th><th>數量</th></tr>"
        "<tr><td>10</td><td>測試幣</td><td>1</td><td>測試幣</td><td>5</td></tr></table>"
    )
    write_rows(conn, rows)
    write_rows(conn, rows)
    assert {
        (r["group_name"], r["quantity"], r["condition"]) for r in rewards(conn)
    } == {
        ("一般獎勵", "1", "階段：10"),
        ("進階獎勵", "5", "階段：10"),
    }
    targets = [
        w
        for c in conn.scalars(sa.select(m.activity_versions.c.watch_context))
        for w in c or []
        if w["kind"] == "reward"
    ]
    assert len({w["id"] for w in targets}) == len(targets) == 2
