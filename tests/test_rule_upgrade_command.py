"""Offline, locked rule upgrades skip personal data and retain historical rows."""

import json
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app import rule_upgrade as upgrade
from app.corrections import append_version
from app.discovery import prepare_notice
from app.node_backup.html import fingerprint
from app.notice_rules import pin_rules
from app.periods import FIXED_NOW
from app.row_writer import write_rows
from app.search import search_catalog
from app.split_projection import current_rows

URL = "https://maplestory-event.beanfun.com/Event/E88888888/Index"
HTML = (
    '<div class="content"><h1>Upgrade</h1><div><h3>活動時間：</h3>'
    "<p>2026/01/01 ~ 2026/12/31</p></div><div><h3>Upgrade</h3>"
    "<h2>Normal</h2><p>活動日期：2026/01/01 ~ 2026/03/01</p><p>獎勵甲</p>"
    "<h2>Encore</h2><p>活動日期：2026/04/01 ~ 2026/05/01</p><p>獎勵乙</p>"
    "<hr><h2>Other</h2><p>活動日期：2026/06/01 ~ 2026/07/01</p></div></div>"
)


def seed(conn, html=HTML, version="v1"):
    nid = fingerprint(URL)[:24]
    conn.execute(
        m.notices.insert().values(id=nid, url=URL, title="Upgrade", kind="version")
    )
    pin_rules(conn, [nid], version)
    rows, _ = prepare_notice(
        URL, {"title": "Upgrade", "html": html}, FIXED_NOW, rule_version="v1"
    )
    write_rows(conn, rows)
    return nid


def audit(conn):
    return {
        table.name: [
            dict(row)
            for row in conn.execute(
                sa.select(table).order_by(*table.primary_key.columns)
            ).mappings()
        ]
        for table in [
            m.activities,
            m.activity_versions,
            m.method_versions,
            m.methods,
            m.periods,
            m.notice_rule_upgrades,
        ]
    }


def personal(conn, nid, kind):
    activity = current_rows(conn, nid)[0]
    aid, vid, sid = activity["id"], activity["version_id"], activity["snapshot_id"]
    mid = activity["payload"]["method_ids"][0]
    if kind == "manual_split":
        conn.execute(
            m.split_versions.insert().values(
                notice_id=nid,
                snapshot_id=sid,
                fingerprint="test",
                entries=[],
                action="add",
                created_at=FIXED_NOW,
            )
        )
    elif kind == "imported_manual_split":
        conn.execute(
            m.imported_split_reviews.insert().values(
                notice_id=nid, snapshot_id=sid, entries=[{"id": "manual"}]
            )
        )
    elif kind == "corrections":
        append_version(conn, aid, mid, "steps", "save", "Personal", {}, "Method")
    elif kind in {"watches", "historical_watch"}:
        wid = aid if kind == "watches" else "historical-reward"
        conn.execute(
            m.watches.insert().values(
                id=wid, kind="activity", label="Saved", version="v", seen_version="v"
            )
        )
        if kind == "historical_watch":
            conn.execute(
                m.watch_sources.insert().values(
                    watch_id=wid, activity_id=aid, method_id=mid
                )
            )
    elif kind == "facts":
        block = (
            conn.execute(
                sa.select(m.method_blocks).where(
                    m.method_blocks.c.activity_version_id == vid,
                    m.method_blocks.c.method_id == mid,
                )
            )
            .mappings()
            .first()
        )
        conn.execute(
            m.processing_runs.insert().values(
                id="synthetic-run",
                snapshot_id=sid,
                provider="fake",
                model="fake",
                processed_at=FIXED_NOW,
                input_version="x",
                output_fingerprint="x",
                outcome="complete",
            )
        )
        conn.execute(
            m.facts.insert().values(
                id="synthetic-fact",
                run_id="synthetic-run",
                activity_version_id=vid,
                activity_id=aid,
                method_id=mid,
                snapshot_id=sid,
                source_id=block["source_id"],
                kind="steps",
                text="Summary",
            )
        )


@pytest.mark.parametrize(
    "kind",
    [
        "manual_split",
        "imported_manual_split",
        "corrections",
        "watches",
        "historical_watch",
        "facts",
    ],
)
def test_each_personal_data_condition_skips_without_mutation(imported, kind):
    conn, *_ = imported
    nid = seed(conn)
    personal(conn, nid, kind)
    before = audit(conn)
    result = upgrade.apply_notice(conn, nid, FIXED_NOW)
    expected = {
        "imported_manual_split": "manual_split",
        "historical_watch": "watches",
    }.get(kind, kind)
    assert not result["applied"] and expected in result["skip_reasons"]
    assert audit(conn) == before


def test_upgrade_hides_retired_activity_but_keeps_history_and_is_idempotent(imported):
    conn, *_ = imported
    nid = seed(conn)
    before = current_rows(conn, nid)
    old_ids = {a["id"] for a in before}
    old_vids = {a["version_id"] for a in before}
    assert len(before) == 3
    result = upgrade.apply_notice(conn, nid, FIXED_NOW)
    assert result["applied"] and result["content_changed"]
    current = current_rows(conn, nid)
    assert {a["id"] for a in current} == old_ids
    retired = [a for a in current if not a["payload"]["method_ids"]]
    assert len(retired) == 1 and retired[0]["title"] == "Encore"
    assert retired[0]["watch_context"] == []
    assert old_vids <= set(conn.scalars(sa.select(m.activity_versions.c.id)).all())
    assert all(
        r["activity_id"] != retired[0]["id"]
        for r in search_catalog(conn, "Encore", now=FIXED_NOW)
    )
    assert {
        r["activity_id"] for r in search_catalog(conn, now=FIXED_NOW)
    } & old_ids == old_ids - {retired[0]["id"]}
    snapshot = deepcopy(audit(conn))
    assert not upgrade.apply_notice(conn, nid, FIXED_NOW)["applied"]
    assert audit(conn) == snapshot


def test_unchanged_content_only_appends_version_record(imported):
    conn, *_ = imported
    nid = seed(conn, HTML.replace("<hr>", ""))
    before = audit(conn)
    result = upgrade.apply_notice(conn, nid, FIXED_NOW)
    assert result["applied"] and not result["content_changed"]
    after = audit(conn)
    assert {k: v for k, v in before.items() if k != "notice_rule_upgrades"} == {
        k: v for k, v in after.items() if k != "notice_rule_upgrades"
    }


def test_failure_after_projection_and_version_insert_rolls_back_everything(
    imported, monkeypatch
):
    conn, *_ = imported
    nid = seed(conn)
    before = audit(conn)
    original = upgrade.record_upgrade

    def fail(*args):
        original(*args)
        raise RuntimeError("Injected after all writes")

    monkeypatch.setattr(upgrade, "record_upgrade", fail)
    with pytest.raises(RuntimeError, match="Injected"):
        upgrade.apply_notice(conn, nid, FIXED_NOW)
    assert audit(conn) == before


def test_personal_data_is_rechecked_after_write_lock(imported, monkeypatch):
    conn, *_ = imported
    nid = seed(conn)
    assert upgrade.plan_notice(conn, nid)["eligible"]
    original = upgrade.write_lock

    def locked(connection):
        original(connection)
        personal(connection, nid, "watches")

    monkeypatch.setattr(upgrade, "write_lock", locked)
    result = upgrade.apply_notice(conn, nid, FIXED_NOW)
    assert result["skip_reasons"] == ["watches"] and not result["applied"]
    assert not conn.scalar(
        sa.select(sa.func.count()).select_from(m.notice_rule_upgrades)
    )


def test_no_saved_source_and_non_v1_are_not_eligible(imported):
    conn, *_ = imported
    nid = seed(conn, version="node")
    assert "not_v1" in upgrade.plan_notice(conn, nid)["skip_reasons"]
    conn.execute(
        m.notices.insert().values(
            id="missing",
            url="https://example.invalid/missing",
            title="Missing",
            kind="version",
        )
    )
    pin_rules(conn, ["missing"], "v1")
    assert upgrade.plan_notice(conn, "missing")["skip_reasons"] == ["no_saved_source"]


def test_command_defaults_to_readonly_dry_run_and_records_each_notice(
    imported, monkeypatch, tmp_path
):
    conn, *_ = imported
    nid = seed(conn)
    before = audit(conn)
    modes = []

    @contextmanager
    def begin():
        yield conn

    original = conn.exec_driver_sql

    def sql(statement, *args, **kwargs):
        if statement == "SET TRANSACTION READ ONLY":
            modes.append(statement)
            return None
        return original(statement, *args, **kwargs)

    monkeypatch.setattr(conn, "exec_driver_sql", sql)
    settings = SimpleNamespace(
        maple_py_read_only=False,
        maple_test_database_url="postgresql://unused/maple_test",
    )
    monkeypatch.setattr(upgrade, "Settings", lambda: settings)
    monkeypatch.setattr(
        upgrade,
        "create_database",
        lambda url: SimpleNamespace(
            engine=SimpleNamespace(begin=begin), close=lambda: None
        ),
    )
    path = tmp_path / "plan.jsonl"
    upgrade.main(
        ["--database", "maple_test", "--notice-id", nid, "--output", str(path)]
    )
    assert len(modes) == 2
    result = json.loads(path.read_text(encoding="utf-8"))
    assert (
        result["eligible"] and result["mode"] == "dry-run" and "applied" not in result
    )
    assert audit(conn) == before
    with pytest.raises(PermissionError):
        upgrade.apply_notice(conn, nid, FIXED_NOW, read_only=True)
    # Website read-only mode does not block explicit maintenance CLI commands.
    settings.maple_py_read_only = True
    upgrade.main(
        [
            "--database",
            "maple_test",
            "--notice-id",
            nid,
            "--output",
            str(path),
            "--apply",
        ]
    )
    events = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(events) == 2 and events[-1]["applied"] and events[-1]["mode"] == "apply"
