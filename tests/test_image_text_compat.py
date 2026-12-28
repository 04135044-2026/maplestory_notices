"""Stage one preserves imports, old public readers and private edits."""

import json

import sqlalchemy as sa
from alembic import command
from fastapi.testclient import TestClient
from test_discovery import web as web
from test_discovery_worker import background as background
from test_manual_splits import save
from test_manual_splits import split_web as split_web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.db import Database
from app.image_jobs import images
from app.image_review import append, urls, versions
from app.import_node import import_backup
from app.main import create_app, search_connection
from app.periods import FIXED_NOW


def snapshot(connection, table):
    return sorted(
        json.dumps(dict(row), sort_keys=True, default=str)
        for row in connection.execute(sa.select(table)).mappings()
    )


def test_reimport_and_split_preserve_drafts_and_legacy(split_web, monkeypatch):
    client, conn, backup, _, _, nid = split_web
    from app import image_cli

    monkeypatch.setattr(
        image_cli.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("No CLI during import")),
    )
    conn.execute(
        images.insert().values(
            sha256="a" * 64,
            classification={"data": {}},
            claude={"data": {"text": "draft"}},
        )
    )
    drafts = snapshot(conn, images)
    append(
        conn,
        "a" * 64,
        {
            "kind": "tasks",
            "title": None,
            "text": "reviewed",
            "rows": [],
            "unreadable": [],
        },
    )
    conn.execute(
        urls.insert().values(
            url="https://tw.hicdn.beanfun.com/review.png", sha256="a" * 64
        )
    )
    reviews = snapshot(conn, versions)
    mappings = snapshot(conn, urls)
    verified = snapshot(conn, m.image_records)
    protected = {
        t.name: snapshot(conn, t)
        for t in [m.activities, m.rewards, m.original_blocks, m.correction_versions]
    }
    import_backup(conn, backup)
    assert snapshot(conn, images) == drafts
    assert snapshot(conn, versions) == reviews
    assert snapshot(conn, urls) == mappings
    assert snapshot(conn, m.image_records) == verified
    assert all(
        snapshot(conn, m.metadata.tables[name]) == value
        for name, value in protected.items()
    )
    assert save(client, nid).status_code == 303
    assert snapshot(conn, versions) == reviews
    assert snapshot(conn, urls) == mappings
    assert snapshot(conn, images) == drafts
    assert snapshot(conn, m.image_records) == verified


def test_public_readers_on_both_schema_versions(summary_db, settings, monkeypatch):
    conn, _, config, _ = summary_db
    from app import image_cli

    monkeypatch.setattr(
        image_cli.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("No automatic CLI")),
    )
    aid = conn.scalar(sa.select(m.activities.c.id).limit(1))
    app = create_app(settings, database=Database(), clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    paths = ["/", f"/activities/{aid}", "/?q=test", "/calendar?month=2026-12", "/qa"]
    with TestClient(app) as client:
        from app.mcp_data import get_activity
        from app.qa_evidence import evidence

        old_evidence = evidence(conn, activity_id=aid)
        old_mcp = get_activity(conn, aid, now=FIXED_NOW)
        newer = [client.get(path) for path in paths]
        assert all(r.status_code == 200 for r in newer)
        command.downgrade(config, "0030_recurrence_anchors")
        try:
            older = [client.get(path) for path in paths]
            assert [r.status_code for r in older] == [200] * len(paths)
            assert evidence(conn, activity_id=aid) == old_evidence
            assert get_activity(conn, aid, now=FIXED_NOW) == old_mcp
        finally:
            command.upgrade(config, "head")


def test_official_update_preserves_saved_drafts(summary_db):
    from test_summary_apply import HTML, reimport

    conn, _, _, _ = summary_db
    conn.execute(
        images.insert().values(
            sha256="b" * 64, claude={"data": {"text": "saved draft"}}
        )
    )
    before = snapshot(conn, images)
    append(
        conn,
        "b" * 64,
        {
            "kind": "tasks",
            "title": None,
            "text": "reviewed",
            "rows": [],
            "unreadable": [],
        },
    )
    reviews = snapshot(conn, versions)
    reimport(conn, HTML.replace("完成任務可領取測試幣十枚", "更新後的官方內容"))
    assert snapshot(conn, images) == before
    assert snapshot(conn, versions) == reviews


def test_schedule_never_invokes_image_cli(background, monkeypatch):
    from test_notice_schedule import (
        test_missed_days_startup_grace_manual_check_and_sleep_resume,
    )

    from app import image_cli

    def forbidden(*args, **kwargs):
        raise AssertionError("Scheduling must never invoke image CLI")

    monkeypatch.setattr(image_cli.subprocess, "run", forbidden)
    test_missed_days_startup_grace_manual_check_and_sleep_resume(background)
