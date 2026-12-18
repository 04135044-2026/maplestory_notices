"""Synthetic source histories, Taipei date boundaries and read-only page state."""

import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import sqlalchemy as sa
from test_discovery_worker import background as background
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.notice_changes import recent_changes
from app.notice_schedule import TAIPEI, NoticeSchedule

NOW = datetime(2027, 2, 10, 18, tzinfo=TAIPEI)


def notice(conn, nid, events, *, kind="version", ignored=False, title=None):
    conn.execute(
        m.notices.insert().values(
            id=nid,
            url=f"https://maplestory-event.beanfun.com/{nid}",
            title=title or nid,
            kind=kind,
        )
    )
    # All IDs/URLs must be unique; use an event URL for version sources.
    for number, (when, snapshot, outcome) in enumerate(events, 1):
        sid = nid + "-" + snapshot if snapshot else None
        if sid and not conn.scalar(
            sa.select(sa.exists().where(m.source_snapshots.c.id == sid))
        ):
            conn.execute(
                m.source_snapshots.insert().values(
                    id=sid,
                    notice_id=nid,
                    filename=sid,
                    sha256=(str(number) * 64)[:64],
                    html=b"<p>source</p>",
                    captured_at=when,
                )
            )
        result = {"outcome": outcome, "activities": [], "matches": []}
        conn.execute(
            m.notice_imports.insert().values(
                notice_id=nid,
                attempt=number,
                checked_at=when,
                snapshot_id=sid,
                result=result,
            )
        )
    when, snapshot, outcome = events[-1]
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            checked_at=when,
            snapshot_id=nid + "-" + snapshot if snapshot else None,
            attempts=len(events),
            result={"outcome": outcome, "ignored": ignored},
        )
    )


def test_changes_ignore_rechecks_splits_failures_and_keep_latest_source_change(
    summary_db,
):
    conn, *_ = summary_db
    old = NOW - timedelta(days=9)
    notice(
        conn,
        "updated",
        [
            (old, "a", "split"),
            (NOW - timedelta(days=2), "b", "split"),
            (NOW - timedelta(days=1), "b", "split"),
            (NOW, "b", "unchanged"),
        ],
    )
    notice(
        conn,
        "brand-new",
        [(NOW - timedelta(days=3), "a", "split"), (NOW, "b", "split")],
    )
    notice(conn, "recheck-only", [(old, "a", "split"), (NOW, "a", "unchanged")])
    notice(
        conn,
        "rematch-only",
        [(old, "a", "related"), (NOW, "a", "related")],
        kind="related",
    )
    notice(conn, "failure-only", [(NOW, "a", "failed")])
    view = recent_changes(conn, NOW)
    assert {r["notice_id"] for r in view["entries"]} == {"updated", "brand-new"}
    rows = {r["notice_id"]: r for r in view["entries"]}
    assert not rows["updated"]["is_new"]
    assert rows["updated"]["checked_at"] == NOW - timedelta(days=2)
    assert rows["brand-new"]["is_new"] and rows["brand-new"]["checked_at"] == NOW


def test_taipei_seven_dates_exclude_future_and_include_midnight(summary_db):
    conn, *_ = summary_db
    start = NOW.replace(hour=0) - timedelta(days=6)
    notice(conn, "edge-in", [(start, "a", "related")], kind="related")
    notice(
        conn,
        "edge-out",
        [(start - timedelta(microseconds=1), "a", "related")],
        kind="related",
    )
    notice(
        conn, "future", [(NOW + timedelta(seconds=1), "a", "related")], kind="related"
    )
    assert [r["notice_id"] for r in recent_changes(conn, NOW)["entries"]] == ["edge-in"]


def test_new_label_uses_first_success_even_without_snapshot(summary_db):
    conn, *_ = summary_db
    old = NOW - timedelta(days=9)
    first_snapshot = NOW - timedelta(days=2)
    notice(
        conn,
        "old-no-source",
        [
            (old, None, "unmatched"),
            (first_snapshot, "a", "related"),
            (NOW, "a", "related"),
        ],
        kind="related",
    )
    notice(
        conn,
        "new-no-source",
        [
            (NOW - timedelta(days=3), None, "unmatched"),
            (first_snapshot, "a", "related"),
        ],
        kind="related",
    )
    notice(
        conn,
        "failed-before",
        [(old, None, "failed"), (first_snapshot, "a", "related")],
        kind="related",
    )
    notice(conn, "no-source-only", [(NOW, None, "unmatched")], kind="related")
    queries = []

    def capture(conn, cursor, statement, *args):
        queries.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        rows = {r["notice_id"]: r for r in recent_changes(conn, NOW)["entries"]}
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)
    assert len(queries) == 1
    assert set(rows) == {"old-no-source", "new-no-source", "failed-before"}
    assert not rows["old-no-source"]["is_new"]
    assert rows["new-no-source"]["is_new"]
    assert rows["failed-before"]["is_new"]
    assert all(r["checked_at"] == first_snapshot for r in rows.values())


def test_new_unrecognized_source_does_not_count_activities_from_old_snapshot(
    summary_db,
):
    from test_summary_apply import HTML, URL

    from app.discovery import record_import

    conn, nid, *_ = summary_db
    record_import(
        conn,
        URL,
        NOW - timedelta(days=1),
        {"title": "Summary", "html": HTML},
        None,
        None,
    )
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.activities)
            .where(m.activities.c.notice_id == nid)
        )
        > 0
    )
    record_import(
        conn,
        URL,
        NOW,
        {
            "title": "Summary",
            "html": "<p>全新的未知版型原文，仍保留舊版活動供查閱。</p>",
        },
        None,
        None,
    )
    row = next(r for r in recent_changes(conn, NOW)["entries"] if r["notice_id"] == nid)
    assert row["activity_count"] == 0
    assert row["label"] == "需要人工拆分" and row["needs_action"]


def test_labels_ignored_and_action_priority_with_fixed_query_count(summary_db):
    conn, *_ = summary_db
    notice(conn, "needs-split", [(NOW - timedelta(days=2), "a", "unrecognized")])
    notice(
        conn, "unmatched", [(NOW - timedelta(days=1), "a", "unmatched")], kind="related"
    )
    notice(conn, "compared", [(NOW, "a", "related")], kind="related")
    notice(conn, "ignored", [(NOW, "a", "unmatched")], kind="related", ignored=True)
    queries = []

    def capture(conn, cursor, statement, *args):
        queries.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        view = recent_changes(conn, NOW)
        assert len(queries) == 1 and queries[0].lstrip().startswith("WITH")
        assert [r["notice_id"] for r in view["entries"]] == [
            "unmatched",
            "needs-split",
            "compared",
        ]
        assert [r["label"] for r in view["entries"]] == [
            "未找到對應活動",
            "需要人工拆分",
            "已比對異動",
        ]
        assert view["ignored"] == 1
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)
    for i in range(20):
        notice(conn, f"many-{i}", [(NOW, "a", "related")], kind="related")
    queries.clear()
    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        assert len(recent_changes(conn, NOW)["entries"]) == 23
        assert len(queries) == 1
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)


def add_run(conn, when, *, pages=1, error=None):
    conn.execute(
        m.discovery_runs.insert().values(
            checked_at=when,
            start_date=when.date(),
            end_date=when.date(),
            pages=pages,
            candidate_count=0,
            selected_count=0,
            changed_count=0,
            saved_count=0,
            error_type=error,
        )
    )


def schedule(conn):
    service = NoticeSchedule(
        conn.engine,
        Mock(),
        None,
        check_time="14:10",
        clock=lambda: NOW,
        autostart=False,
    )
    service.ready_at = NOW - timedelta(minutes=10)
    return service


def test_status_uses_successful_list_not_navigation_and_shows_retry_exhaustion(
    summary_db,
):
    conn, *_ = summary_db
    service = schedule(conn)
    yesterday = NOW - timedelta(days=1)
    add_run(conn, yesterday)
    add_run(conn, NOW, pages=0)
    failure = NOW - timedelta(minutes=10)
    add_run(conn, failure, pages=0, error="TimeoutError")
    view = service.view(conn)
    assert view["last_success"] == yesterday
    assert view["next_check_at"] == failure + timedelta(minutes=30)
    assert view["enabled"] and view["failure"]
    add_run(conn, NOW - timedelta(minutes=70), pages=1, error="PartialList")
    add_run(conn, NOW - timedelta(minutes=40), pages=0, error="TimeoutError")
    view = service.view(conn)
    assert view["next_check_at"] == (NOW + timedelta(days=1)).replace(
        hour=14, minute=10
    )
    assert "3 次" in view["failure"]
    add_run(conn, NOW)
    assert service.view(conn)["failure"] is None


def test_status_reports_unrecorded_failure_startup_problem_and_grace(summary_db):
    conn, *_ = summary_db
    service = schedule(conn)
    service.ready_at = NOW + timedelta(minutes=5)
    assert service.view(conn)["next_check_at"] == service.ready_at
    service.last_error = "背景檢查未完成，將在至少 30 分鐘後重試。"
    service.retry_at = NOW + timedelta(minutes=30)
    assert service.view(conn)["next_check_at"] == service.retry_at
    assert "30 分鐘" in service.view(conn)["failure"]
    service.start_error = "資料表尚未升級"
    assert not service.view(conn)["enabled"]
    assert service.view(conn)["reason"] == service.start_error
    assert service.view(conn)["next_check_at"] is None
    service.check_time = ""
    assert "尚未設定" in service.view(conn)["reason"]


def test_page_empty_state_and_populated_cards_are_read_only(background):
    b = background
    # The route clock is fixed by the fixture; seed relative to that actual clock.
    from app.periods import FIXED_NOW

    before = b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports))
    empty = b.client.get("/discover")
    assert "最近 7 天沒有新增或變更的公告。" in empty.text
    assert (
        b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports))
        == before
    )
    notice(
        b.conn,
        "card-needs-split",
        [(FIXED_NOW, "a", "unrecognized")],
        title="測試新增公告的完整長標題" * 4,
    )
    notice(
        b.conn,
        "card-ignored",
        [(FIXED_NOW, "a", "unmatched")],
        kind="related",
        ignored=True,
    )
    notice(
        b.conn,
        "card-compared",
        [
            (FIXED_NOW - timedelta(days=10), "a", "related"),
            (FIXED_NOW, "b", "related"),
        ],
        kind="related",
    )
    from test_summary_apply import HTML, URL

    from app.discovery import record_import

    record_import(
        b.conn, URL, FIXED_NOW, {"title": "Summary", "html": HTML}, None, None
    )
    page = b.client.get("/discover")
    assert "另有 1 篇已忽略" in page.text and "需要人工拆分" in page.text
    assert "自動檢查" in page.text and "尚未設定每日檢查時間" in page.text
    assert "新公告" in page.text
    assert "有更新" in page.text and "2 個活動" in page.text
    if os.environ.get("NOTICE_PREVIEW_DIR"):
        folder = Path(os.environ["NOTICE_PREVIEW_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "empty.html").write_text(empty.text, encoding="utf-8")
        (folder / "populated.html").write_text(page.text, encoding="utf-8")
        (folder / "ignored.html").write_text(
            b.client.get("/discover?kind=related&ignored=1").text, encoding="utf-8"
        )
