"""Private navigation controls persist preferences and only enqueue reviewed URLs."""

from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_hidden_notices import BASE, NOW, save_source
from test_notice_jobs import ListHTTP
from test_official_http import FakeHTTP, reply
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.db import Database
from app.discover_routes import discover_gate, discover_transactions
from app.hidden_notice_actions import hidden_notice_view
from app.main import create_app, search_connection, templates
from app.node_backup.html import fingerprint
from app.notice_jobs import batch_gate, discovery_view
from app.notice_list import discovery_window
from app.row_writer import write_rows


@pytest.fixture
def hidden_web(summary_db, settings):
    conn, *_ = summary_db
    active = []

    @contextmanager
    def transaction():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    fake = FakeHTTP()

    def offline_request():
        assert not active

    fake.before_request = offline_request
    app = create_app(
        settings, database=Database(), clock=lambda: NOW, official_http=fake
    )
    app.dependency_overrides[search_connection] = lambda: conn
    app.dependency_overrides[discover_transactions] = lambda: transaction
    app.dependency_overrides[discover_gate] = lambda: lambda: batch_gate(conn.engine)
    with TestClient(app) as client:
        yield client, conn, fake, app


def action(client, name, values=None, **kwargs):
    return client.post(
        "/discover/navigation/" + name,
        data=values or {"action": name},
        follow_redirects=False,
        **kwargs,
    )


def counts(conn):
    return {
        name: conn.scalar(
            sa.select(sa.func.count()).select_from(m.metadata.tables[name])
        )
        for name in [
            "notices",
            "notice_jobs",
            "discovery_runs",
            "hidden_notice_skips",
            "notice_rule_versions",
        ]
    }


def test_source_import_cannot_write_skip_preferences():
    with pytest.raises(ValueError, match="personal data"):
        write_rows(object(), {"hidden_notice_skips": {"url": {"skipped": True}}})


@pytest.mark.database
def test_unchecked_html_escaped_sources_and_independent_skip_forms(hidden_web):
    client, conn, http, _ = hidden_web
    nid = save_source(
        conn, nav='<a href="?eventadid=101">&lt;script&gt;候選&lt;/script&gt;</a>'
    )
    conn.execute(
        m.notices.update()
        .where(m.notices.c.id == nid)
        .values(title="<img src=x onerror=bad>")
    )
    before = counts(conn)
    text = client.get("/discover").text
    soup = BeautifulSoup(text, "html.parser")
    section = soup.select_one(".hidden-notices")
    checkbox = section.select_one("input[type=checkbox]")
    assert checkbox["name"] == "urls" and checkbox["value"] == BASE + "101"
    assert not checkbox.has_attr("checked") and checkbox["form"] == "navigation-import"
    assert (
        soup.select_one("#navigation-import")["action"] == "/discover/navigation/queue"
    )
    assert section.select_one("a")["href"] == "/discover/" + nid
    assert (
        not section.select("script,img")
        and "&lt;script&gt;" in text
        and "&lt;img" in text
    )
    assert not soup.select("form form")
    assert action(client, "queue").status_code == 303
    assert counts(conn) == before and http.calls == []


@pytest.mark.database
def test_selected_only_queue_v2_no_network_then_existing_failure_retry(hidden_web):
    client, conn, http, _ = hidden_web
    save_source(
        conn, nav='<a href="?eventadid=101">選取</a><a href="?eventadid=102">未選</a>'
    )
    assert (
        action(
            client,
            "queue",
            {
                "urls": [
                    BASE + "101",
                    "https://maplestory-event.beanfun.com/eventad/eventad?EVENTADID=101",
                ]
            },
        ).status_code
        == 303
    )
    nid = fingerprint(BASE + "101")[:24]
    jobs = list(conn.execute(sa.select(m.notice_jobs)).mappings())
    assert (
        len(jobs) == 1 and jobs[0]["notice_id"] == nid and jobs[0]["state"] == "pending"
    )
    assert http.calls == []
    assert (
        conn.scalar(
            sa.select(m.notice_rule_versions.c.rule_version).where(
                m.notice_rule_versions.c.notice_id == nid
            )
        )
        == "v2"
    )
    assert (
        conn.scalar(sa.select(m.notices.c.id).where(m.notices.c.url == BASE + "102"))
        is None
    )
    html = client.get("/discover").text
    assert "上次排入導覽列公告" in html and "背景處理中：0 / 1 篇" in html
    assert (
        len(
            BeautifulSoup(html, "html.parser").select(
                '.navigation-candidates input[type="checkbox"]'
            )
        )
        == 1
    )
    assert action(client, "queue", {"urls": BASE + "101"}).status_code == 422
    http.responses = [reply("not found", 404)]
    assert (
        client.post(
            "/discover/continue", data={"action": "continue"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert (
        conn.scalar(
            sa.select(m.notice_jobs.c.state).where(m.notice_jobs.c.notice_id == nid)
        )
        == "failed"
    )
    assert "/discover/jobs/" + nid + "/retry" in client.get("/discover").text
    http.responses = [
        reply(
            '<div class="content"><h1>匯入</h1><div><h3>活動時間：</h3>'
            "<p>2026/12/01 ~ 2027/01/31</p></div><div><h3>匯入</h3>"
            "<h2>測試</h2><p>完成任務</p></div></div>"
        )
    ]
    assert (
        client.post(
            "/discover/jobs/" + nid + "/retry",
            data={"action": "retry"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        conn.scalar(
            sa.select(m.notice_jobs.c.state).where(m.notice_jobs.c.notice_id == nid)
        )
        == "done"
    )
    assert conn.scalar(
        sa.select(m.notice_registry.c.snapshot_id).where(
            m.notice_registry.c.notice_id == nid
        )
    )


@pytest.mark.database
def test_skip_unskip_persist_across_recheck_and_reimport(hidden_web, monkeypatch):
    client, conn, http, app = hidden_web
    save_source(conn)
    assert action(client, "skip", {"url": BASE + "101"}).status_code == 303
    row = conn.execute(sa.select(m.hidden_notice_skips)).mappings().one()
    assert row["skipped"] and row["sources"] and row["title"] == "候選 1"
    page = BeautifulSoup(client.get("/discover").text, "html.parser")
    assert not page.select(".navigation-candidates")
    assert page.select_one(".navigation-skipped summary").text == "已略過（1）"
    assert not page.select_one(".navigation-skipped").has_attr("open")
    save_source(conn)
    monkeypatch.setattr("app.notice_jobs.database_tracking", lambda *args: ({}, {}))
    app.state.official_http = ListHTTP([])
    assert (
        client.post(
            "/discover/check", data={"action": "check"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert conn.execute(sa.select(m.hidden_notice_skips)).mappings().one() == row
    assert action(client, "queue", {"urls": BASE + "101"}).status_code == 422
    save_source(conn, dates="2026/01/01 ~ 2026/02/01")
    assert hidden_notice_view(conn, NOW)["navigation_skipped"]
    assert action(client, "unskip", {"url": BASE + "101"}).status_code == 303
    assert conn.scalar(sa.select(m.hidden_notice_skips.c.skipped)) is False
    save_source(conn)
    assert (
        BASE + "101" in hidden_notice_view(conn, NOW)["navigation_candidates"][0]["url"]
    )
    assert http.calls == []


@pytest.mark.database
@pytest.mark.parametrize(
    "url",
    [
        "https://evil.test/",
        BASE + "999",
        "https://maplestory.beanfun.com/bulletin?bid=123",
        "javascript:alert(1)",
    ],
)
def test_forged_or_stale_selection_is_rejected_atomically(hidden_web, url):
    client, conn, http, _ = hidden_web
    save_source(conn)
    before = counts(conn)
    assert action(client, "queue", {"urls": [BASE + "101", url]}).status_code == 422
    assert action(client, "skip", {"url": url}).status_code == 422
    assert counts(conn) == before and http.calls == []


@pytest.mark.database
def test_expired_and_legacy_pinned_candidates_cannot_be_queued(hidden_web):
    client, conn, _, _ = hidden_web
    save_source(conn)
    save_source(conn, dates="2026/01/01 ~ 2026/02/01")
    assert action(client, "queue", {"urls": BASE + "101"}).status_code == 422
    save_source(conn)
    nid = fingerprint(BASE + "101")[:24]
    conn.execute(
        m.notices.insert().values(
            id=nid, url=BASE + "101", title="Prior", kind="version"
        )
    )
    conn.execute(
        m.notice_rule_versions.insert().values(notice_id=nid, rule_version="v1")
    )
    before = counts(conn)
    assert action(client, "queue", {"urls": BASE + "101"}).status_code == 409
    assert counts(conn) == before
    assert (
        conn.scalar(
            sa.select(m.notice_rule_versions.c.rule_version).where(
                m.notice_rule_versions.c.notice_id == nid
            )
        )
        == "v1"
    )


@pytest.mark.database
def test_posts_same_origin_read_only_and_body_policy(hidden_web):
    client, conn, http, app = hidden_web
    save_source(conn)
    before = counts(conn)
    for route in ["queue", "skip", "unskip"]:
        data = {"urls": BASE + "101"} if route == "queue" else {"url": BASE + "101"}
        assert client.get("/discover/navigation/" + route).status_code == 405
        for headers in [
            {"sec-fetch-site": "cross-site"},
            {"origin": "https://evil.test"},
        ]:
            assert action(client, route, data, headers=headers).status_code == 403
        assert (
            client.post("/discover/navigation/" + route, json=data).status_code == 415
        )
        app.state.read_only = True
        assert action(client, route, data).status_code == 404
        assert client.get("/discover").status_code == 404
        app.state.read_only = False
    assert counts(conn) == before and http.calls == []


@pytest.mark.database
def test_fixed_select_count_zero_one_many_candidates_and_readonly_template(hidden_web):
    client, conn, http, _ = hidden_web
    counts_seen = []
    for count in [0, 1, 30]:
        nav = "".join(
            f'<a href="?eventadid={i + 100}">候選{i}</a>' for i in range(count)
        )
        save_source(conn, nav=nav)
        # Issue 67: fixed summary inventory reads, independent of row count.
        statements = []

        def capture(c, cursor, statement, *args, statements=statements):
            assert statement.lstrip().upper().startswith(("SELECT", "WITH"))
            statements.append(statement)

        sa.event.listen(conn, "before_cursor_execute", capture)
        try:
            response = client.get("/discover")
        finally:
            sa.event.remove(conn, "before_cursor_execute", capture)
        assert response.status_code == 200
        page = BeautifulSoup(response.text, "html.parser")
        assert (
            len(page.select('.navigation-candidates input[type="checkbox"]')) == count
        )
        assert bool(page.select(".hidden-notices")) == bool(count)
        counts_seen.append(len(statements))
    assert counts_seen == [47, 47, 47]  # Includes the two fixed schedule/change reads.
    context = hidden_notice_view(conn, NOW)
    html = templates.get_template("discover.html").render(
        **discovery_view(conn),
        **context,
        read_only=True,
        window=discovery_window(NOW),
        progress=dict(active=False, total=0, new_count=0, tracked_count=0),
        recheck_hours=6,
    )
    section = BeautifulSoup(html, "html.parser").select_one(".hidden-notices")
    assert not section.select("button,input,form")
    assert http.calls == []


@pytest.mark.database
def test_migration_preserves_preferences_and_unmigrated_view_is_safe(summary_db):
    conn, _, config, schema = summary_db
    command.downgrade(config, "0016_method_summaries")
    assert hidden_notice_view(conn, NOW) == {
        "navigation_candidates": [],
        "navigation_skipped": [],
        "navigation_available": False,
    }
    command.upgrade(config, "head")
    conn.execute(
        m.hidden_notice_skips.insert().values(
            url=BASE + "101", title="Saved", sources=[], skipped=False, updated_at=NOW
        )
    )
    with pytest.raises(ValueError, match="saved navigation preferences"):
        command.downgrade(config, "0016_method_summaries")
    assert conn.scalar(sa.select(m.hidden_notice_skips.c.title)) == "Saved"
