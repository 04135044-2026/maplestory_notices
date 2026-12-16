"""Saved EventAD navigation candidates never fetch the official website."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.discovery import prepare_notice
from app.hidden_notices import eventad_url, find_hidden_notices, navigation_candidates
from app.node_backup.html import fingerprint
from app.notice_jobs import enqueue
from app.notice_rules import pin_rules
from app.row_writer import write_rows

NOW = datetime(2026, 12, 4, 4, tzinfo=UTC)
BASE = "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId="


def source(nid, html, url=None):
    return {
        "id": str(nid),
        "url": url or BASE + str(nid),
        "title": "來源 " + str(nid),
        "html": html,
    }


def test_navigation_only_canonical_urls_dedup_and_provenance():
    html = (
        '<div class="nav"><div class="nav">'
        '<a href="?EVENTADID=2">&lt;script&gt;標籤</a>'
        '<a href="https://maplestory-event.beanfun.com/eventad/eventad?eventadid=2#x">重複</a>'
        '<a href="/EventAD_Mobile/EventAD?eventAdId=3">已保存</a>'
        '<a href="?eventAdId=1">自己</a>'
        '<a href="https://evil.test/EventAD_Mobile/EventAD?eventAdId=4">外站</a>'
        '<a href="https://maplestory.beanfun.com/bulletin?bid=4">非 EventAD</a>'
        '<a href="javascript:alert(1)">指令</a></div></div>'
        '<p><a href="?eventAdId=5">內文</a></p>'
    )
    result = navigation_candidates(
        [
            source(1, html),
            source(6, '<div class="nav"><a href="?eventadid=2">二</a></div>'),
        ],
        [BASE + "3"],
    )
    assert result == [
        {
            "url": BASE + "2",
            "title": "<script>標籤",
            "sources": [{"id": "1", "title": "來源 1"}, {"id": "6", "title": "來源 6"}],
        }
    ]
    assert (
        navigation_candidates([source(1, '<a href="?eventAdId=8">沒有導覽列</a>')])
        == []
    )
    assert navigation_candidates([source(1, html, "https://evil.test/")]) == []


@pytest.mark.parametrize(
    "value",
    [
        "http://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=2",
        "https://evil.test/?eventAdId=2",
        "https://user@beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=2",
        "https://beanfun-event.beanfun.com:444/EventAD_Mobile/EventAD?eventAdId=2",
        "https://maplestory-event.beanfun.com/Event/E99999999/Index",
        "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=abc",
    ],
)
def test_only_checked_eventad_pages_are_accepted(value):
    assert eventad_url(value) is None


def save_source(conn, index=1, dates="2026/12/01 ~ 2027/01/31", nav=None):
    url = BASE + str(index)
    html = (
        '<div class="nav">'
        + (
            nav
            if nav is not None
            else f'<a href="?eventadid={index + 100}">候選 {index}</a>'
        )
        + "</div>"
        '<div class="content"><h1>活動</h1><div><h3>活動時間：</h3>'
        "<p>2026/01/01 ~ 2027/12/31</p></div>"
        "<div><h3>活動</h3><h2>參加</h2><p>活動日期："
        + dates
        + "</p><p>完成任務</p></div></div>"
    )
    nid = fingerprint(url)[:24]
    rows, _ = prepare_notice(
        url, {"title": "來源 " + str(index), "html": html}, NOW, rule_version="v2"
    )
    if conn.scalar(sa.select(m.notices.c.id).where(m.notices.c.id == nid)) is None:
        conn.execute(
            m.notices.insert().values(
                id=nid, url=url, title="來源 " + str(index), kind="version"
            )
        )
        pin_rules(conn, [nid], "v2")
    write_rows(conn, rows)
    return nid


@pytest.mark.database
def test_live_scope_saved_and_queued_exclusions_with_fixed_selects(summary_db):
    conn, *_ = summary_db
    live = save_source(
        conn,
        nav=(
            '<a href="?eventadid=101">候選</a><a href="?eventadid=2">已保存</a>'
            '<a href="?eventadid=103">佇列中</a>'
        ),
    )
    save_source(conn, 2, "2026/01/01 ~ 2026/02/01")
    save_source(conn, 3, "未定")
    save_source(conn, 4, "2027/01/01 ~ 2027/02/01")
    run_id = conn.scalar(
        m.discovery_runs.insert()
        .values(
            checked_at=NOW,
            start_date=NOW.date(),
            end_date=NOW.date(),
            pages=0,
            candidate_count=1,
            selected_count=1,
            saved_count=0,
            changed_count=0,
        )
        .returning(m.discovery_runs.c.id)
    )
    enqueue(
        conn,
        [{"url": BASE + "103", "title": "佇列中", "kind": "version"}],
        {},
        run_id,
        NOW,
    )
    statements = []

    def capture(c, cursor, statement, *args):
        assert statement.lstrip().startswith("SELECT")
        statements.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        result = find_hidden_notices(conn, NOW)
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)
    assert {r["url"] for r in result} == {BASE + "101", BASE + "104"}
    assert (
        next(r for r in result if r["url"] == BASE + "101")["sources"][0]["id"] == live
    )
    assert len(statements) == 16  # Terminology, classification and slot snapshots.


@pytest.mark.database
@pytest.mark.parametrize(
    "state", ["進行中", "尚未開始", "仍可領獎", "尚未開領", "時間待確認", "已結束"]
)
def test_notice_scope_uses_activity_state_and_ignores_unrelated_method_state(
    summary_db, monkeypatch, state
):
    conn, *_ = summary_db
    nid = save_source(conn)
    aid = conn.scalar(
        sa.select(m.activities.c.id).where(m.activities.c.notice_id == nid)
    )
    monkeypatch.setattr(
        "app.hidden_notices.search_catalog",
        lambda *a, **kw: [
            {
                "activity_id": aid,
                "state": state,
                "overview_methods": [{"state": "進行中"}],
            }
        ],
    )
    result = find_hidden_notices(conn, NOW)
    assert bool(result) == (state not in {"時間待確認", "已結束"})
