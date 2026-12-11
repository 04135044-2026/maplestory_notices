"""Successful-check cooldowns and source/rule equality without source rewrites."""

from copy import deepcopy
from datetime import timedelta

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from pydantic import ValidationError
from test_summary_apply import HTML
from test_summary_apply import summary_db as summary_db

from app import discovery
from app import models as m
from app.config import Settings
from app.node_backup.html import fingerprint
from app.notice_jobs import enqueue
from app.notice_rules import pin_rules, record_upgrade
from app.periods import FIXED_NOW

URL = "https://maplestory-event.beanfun.com/Event/E55555555/Index"


def save(conn, now=FIXED_NOW, html=HTML, error=None):
    return discovery.record_import(
        conn, URL, now, dict(title="測試活動", html=html), None, error
    )


@pytest.mark.parametrize("hours,expected", [(5.99, 0), (6, 1), (7, 1)])
def test_tracked_done_cooldown_uses_latest_success_including_unchanged(
    summary_db, hours, expected
):
    conn, *_ = summary_db
    nid = save(conn)
    save(conn, FIXED_NOW + timedelta(hours=1))
    run = conn.scalar(
        m.discovery_runs.insert()
        .values(
            checked_at=FIXED_NOW,
            start_date=FIXED_NOW.date(),
            end_date=FIXED_NOW.date(),
            pages=1,
            candidate_count=1,
            selected_count=0,
            saved_count=0,
            changed_count=0,
        )
        .returning(m.discovery_runs.c.id)
    )
    candidate = dict(url=URL, title="測試活動", kind="version")
    assert enqueue(conn, [candidate], {}, run, FIXED_NOW) == 1
    conn.execute(
        m.notice_jobs.update()
        .where(m.notice_jobs.c.notice_id == nid)
        .values(state="done")
    )
    # Failed attempts after the success must not restart the success cooldown.
    error = dict(
        error_type="TimeoutError",
        error_message="timeout",
        traceback="trace",
        public_message="timeout",
    )
    save(conn, FIXED_NOW + timedelta(hours=2), error=error)
    assert (
        enqueue(
            conn,
            [candidate],
            {URL: [dict(track=True)]},
            run,
            FIXED_NOW + timedelta(hours=1 + hours),
        )
        == expected
    )


def test_cooldown_setting_and_new_jobs(summary_db):
    conn, *_ = summary_db
    nid = save(conn)
    candidate = dict(url=URL, title="測試活動", kind="version")
    run = conn.scalar(
        m.discovery_runs.insert()
        .values(
            checked_at=FIXED_NOW,
            start_date=FIXED_NOW.date(),
            end_date=FIXED_NOW.date(),
            pages=1,
            candidate_count=1,
            selected_count=0,
            saved_count=0,
            changed_count=0,
        )
        .returning(m.discovery_runs.c.id)
    )
    assert enqueue(conn, [candidate], {URL: [dict(track=True)]}, run, FIXED_NOW) == 1
    conn.execute(
        m.notice_jobs.update()
        .where(m.notice_jobs.c.notice_id == nid)
        .values(state="done")
    )
    assert (
        enqueue(
            conn,
            [candidate],
            {URL: [dict(track=True)]},
            run,
            FIXED_NOW + timedelta(hours=2),
            recheck_hours=3,
        )
        == 0
    )
    assert (
        enqueue(
            conn,
            [candidate],
            {URL: [dict(track=True)]},
            run,
            FIXED_NOW + timedelta(hours=3),
            recheck_hours=3,
        )
        == 1
    )
    assert Settings(_env_file=None).notice_recheck_hours == 6
    with pytest.raises(ValidationError):
        Settings(_env_file=None, notice_recheck_hours=0)


def test_unchanged_only_updates_check_metadata_and_never_splits(
    summary_db, monkeypatch
):
    conn, *_ = summary_db
    nid = save(conn)
    writes = []

    def track(c, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    monkeypatch.setattr(
        discovery, "prepare_notice", lambda *a, **kw: pytest.fail("No split expected")
    )
    import app.manual_splits as splits

    monkeypatch.setattr(
        splits, "reapply_splits", lambda *a: pytest.fail("No replay expected")
    )
    sa.event.listen(conn, "before_cursor_execute", track)
    try:
        assert save(conn, FIXED_NOW + timedelta(hours=6)) == nid
    finally:
        sa.event.remove(conn, "before_cursor_execute", track)
    assert len(writes) == 2 and all(
        "notice_registry" in s or "notice_imports" in s for s in writes
    )
    latest = (
        conn.execute(
            sa.select(m.notice_imports)
            .where(m.notice_imports.c.notice_id == nid)
            .order_by(m.notice_imports.c.attempt.desc())
        )
        .mappings()
        .first()
    )
    assert (
        latest["result"]["outcome"] == "unchanged"
        and latest["result"]["rule_version"] == "v2"
    )


def test_same_html_with_different_rule_still_rebuilds(summary_db, monkeypatch):
    conn, *_ = summary_db
    nid = fingerprint(URL)[:24]
    conn.execute(
        m.notices.insert().values(id=nid, url=URL, title="測試活動", kind="version")
    )
    pin_rules(conn, [nid], "v1")
    save(conn)
    record_upgrade(conn, nid, FIXED_NOW + timedelta(hours=1))
    original = discovery.prepare_notice
    calls = []

    def prepare(*a, **kw):
        calls.append(kw["rule_version"])
        return original(*a, **kw)

    monkeypatch.setattr(discovery, "prepare_notice", prepare)
    save(conn, FIXED_NOW + timedelta(hours=2))
    assert calls and set(calls) == {"v2"}
    assert (
        conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == nid
            )
        )["outcome"]
        != "unchanged"
    )


@pytest.mark.parametrize("outcome", ["related", "unrecognized", "split"])
def test_unchanged_preserves_accepted_result_and_detail_actions(
    summary_db, outcome, settings
):
    from app.main import create_app, templates

    create_app(settings)

    conn, *_ = summary_db
    nid = save(conn)
    original = deepcopy(
        conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == nid
            )
        )
    )
    original["outcome"] = outcome
    if outcome == "related":
        original["matches"] = [
            {
                "text": "保留異動比對內容",
                "activities": [{"id": "matched-activity", "title": "保留比對活動"}],
            }
        ]
    conn.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(result=original)
    )
    save(conn, FIXED_NOW + timedelta(hours=6))
    detail = discovery.notice_detail(conn, nid)
    assert detail["entry"]["result"] == original
    assert len(detail["imports"]) == 2
    assert detail["latest"]["result"]["outcome"] == "unchanged"
    html = templates.get_template("discover_detail.html").render(
        **detail,
        read_only=False,
        category=discovery.category,
        changes=discovery.CHANGES,
        outcomes=discovery.OUTCOMES,
        error_message=discovery.error_message,
    )
    soup = BeautifulSoup(html, "html.parser")
    assert "最近一次檢查：" in soup.get_text() and "未變更" in soup.get_text()
    if outcome in {"unrecognized", "split"}:
        assert soup.select_one(f'a[href="/discover/{nid}/split"]')
    if outcome == "related":
        assert "保留異動比對內容" in soup.get_text()
        assert soup.select_one('a[href="/activities/matched-activity"]')
