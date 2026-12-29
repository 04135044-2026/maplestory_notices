from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_image_review import image_engine, render_group_page, web  # noqa: F401
from test_summary_apply import summary_db  # noqa: F401

from app.config import Settings
from app.db import Database
from app.main import create_app, search_connection


@pytest.fixture
def site(summary_db):  # noqa: F811
    conn = summary_db[0]
    app = create_app(Settings(_env_file=None), database=Database())
    app.dependency_overrides[search_connection] = lambda: conn
    return TestClient(app), conn


def test_read_only(site):
    client, _ = site
    client.app.state.read_only = True
    for url in ("/admin", "/admin/counts"):
        assert client.get(url).status_code == 404


def test_dashboard_is_local(site, monkeypatch):
    import socket

    import httpx

    client, conn = site

    def guard(_, cursor, statement, *args):
        assert (
            statement.lstrip()
            .upper()
            .startswith(("SELECT", "WITH", "SHOW", "SAVEPOINT", "RELEASE", "ROLLBACK"))
        )

    def external(*args, **kwargs):
        pytest.fail("external I/O on dashboard")

    connect = socket.socket.connect

    def local_only(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in (
            "127.0.0.1",
            "::1",
        ):
            external()
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", external)
    sa.event.listen(conn, "before_cursor_execute", guard)
    try:
        page = client.get("/admin")
        assert page.status_code == 200
        soup = BeautifulSoup(page.text, "html.parser")
        assert len(soup.select(".admin-bar a")) == 7
        assert len(soup.select("[data-auto]")) == 4
        assert "暫時無法讀取" not in soup.text
        assert client.get("/admin/counts").json()["total"] == len(
            soup.select("[data-task]")
        )
    finally:
        sa.event.remove(conn, "before_cursor_execute", guard)


def test_rollover():
    from app.dashboard import TAIPEI, display_time

    before = datetime(2026, 12, 31, 23, 59, tzinfo=TAIPEI)
    after = before + timedelta(minutes=1)
    assert display_time(before, before) == "今天 23:59"
    assert display_time(after, before) == "明天 00:00"
    assert display_time(before, after) == "昨天 23:59"
    assert display_time(after, after) == "今天 00:00"
    assert display_time(None, after) == "尚無紀錄"


def test_kinds_and_actions(site, monkeypatch):
    from app import dashboard as d

    client, _ = site

    def summaries(c):
        return [
            dict(
                category=k,
                notice_id=i,
                notice_title=k,
                estimated_calls=0,
                draft_id=None,
                draft_job_id="review",
            )
            for i, k in enumerate(
                ["pending_review", "official_updated", "not_generated", "not_needed"]
            )
        ]

    monkeypatch.setattr(d.summary_jobs, "inventory", summaries)
    rewards = {
        "a": dict(name="披風", uncertain=True, unclassified=False),
        "b": dict(name="帽子", uncertain=False, unclassified=True),
    }
    monkeypatch.setattr(d.reward_class_page, "inventory", lambda c: rewards)
    monkeypatch.setattr(d, "unmatched_view", lambda c, **kw: [{"title": "公告甲"}])
    monkeypatch.setattr(
        d,
        "hidden_notice_view",
        lambda *a, **k: dict(navigation_candidates=[{"title": "公告乙"}]),
    )
    monkeypatch.setattr(
        d,
        "image_tasks",
        lambda *a: (
            [
                d.task(
                    "圖片",
                    "待核對",
                    ["清單"],
                    "張",
                    "核對前看不到文字",
                    "/image-text#review",
                    "核對",
                )
            ],
            ("圖片分類", "正常", "今天", "手動啟動"),
        ),
    )
    monkeypatch.setattr(
        d,
        "notice_work",
        lambda *a: (["公告丙"], ("處理公告內容", "失敗", "昨天", "手動重試")),
    )
    monkeypatch.setattr(d, "failed_summaries", lambda c, rows: ["公告丁"])
    page = BeautifulSoup(client.get("/admin").text, "html.parser")
    assert len(page.select("[data-task]")) == 9
    assert "not_needed" not in page.text
    assert "official_updated" in page.text and "not_generated" in page.text
    assert page.select_one(".admin-bar a[href='/summaries'] b").text == "3"
    assert page.select_one(".admin-entry b").text == "9"
    with monkeypatch.context() as links:
        links.setattr(d.reward_class_page, "inventory", lambda c: {})
        for link in page.select("[data-task] a"):
            target = link["href"]
            response = client.get(target)
            assert response.status_code == 200, target
            doc = BeautifulSoup(response.text, "html.parser")
            assert doc.find(id=target.split("#")[1]) or target.startswith(
                "/discover"
            ), target
    assert all(
        a.select_one("a[href]") and a.select_one("details")
        for a in page.select("[data-task]")
    )
    monkeypatch.setattr(d, "unmatched_view", lambda c, **kw: [])
    assert client.get("/admin/counts").json()["total"] == 8
    assert (
        len(
            BeautifulSoup(client.get("/admin").text, "html.parser").select(
                "[data-task]"
            )
        )
        == 8
    )

    def broken(c):
        raise ValueError("secret details")

    monkeypatch.setattr(d.summary_jobs, "inventory", broken)
    page = BeautifulSoup(client.get("/admin").text, "html.parser")
    assert "暫時無法讀取" in page.text and "secret details" not in page.text
    assert "披風" in page.text and "公告乙" in page.text
    assert "目前沒有需要你處理的事" not in page.text
    assert page.select_one(".admin-bar a[href='/summaries'] b").text == "?"
    assert page.select_one(".admin-entry b").text == "?"


@pytest.mark.parametrize("viewport", [390, 1350])
def test_admin_bar(site, tmp_path, viewport):
    client, _ = site
    html = client.get("/admin").text
    html += """<script>
    const bar = document.querySelector('.admin-bar');
    const links = [...bar.querySelectorAll('a')];
    bar.querySelectorAll('b').forEach(b=>b.textContent='6');
    document.body.style.minHeight='3000px';
    window.scrollTo(0,500);
    document.body.dataset.fits=String(bar.getBoundingClientRect().top===0 &&
        links.length===7 && links.every(a=>a.offsetTop===links[0].offsetTop &&
        a.getBoundingClientRect().right<=innerWidth && a.scrollWidth<=a.clientWidth));
    parent.document.body.replaceWith(document.body.cloneNode(true));
    </script>"""
    assert 'data-fits="true"' in render_group_page(html, tmp_path, viewport).stdout


def test_image_kinds_and_pending_resolution(web, image_engine, monkeypatch):  # noqa: F811
    from test_image_review import URL

    from app import dashboard as d
    from app.image_jobs import images, jobs
    from app.image_review import urls

    client, app, _ = web
    now = datetime(2026, 12, 31, 23, 59, tzinfo=d.TAIPEI)
    scope = {URL: "activity"}
    text_group = {"data": {"group": "text", "title": "獎勵表"}}
    appearance = {
        "pending": True,
        "data": {"group": "appearance", "title": "第一張", "useful": False},
    }
    with image_engine.begin() as c:
        c.execute(
            images.update().values(
                classification=appearance, selected=False, claude=None, codex=None
            )
        )
        for sha, values in {
            "b": dict(classification=text_group),
            "c": dict(classification=text_group, claude={"data": {"title": "表格"}}),
            "d": dict(
                classification={
                    "data": {"group": "unused"},
                    "conflict_open": True,
                    "applied_rule": {"id": "rule", "group": "text"},
                }
            ),
        }.items():
            url = URL + sha
            scope[url] = "activity"
            c.execute(urls.insert().values(url=url, sha256=sha))
            c.execute(images.insert().values(sha256=sha, **values))
        scope[URL + "e"] = "activity"
        c.execute(
            jobs.insert().values(
                id="test",
                operation="classify",
                status="paused",
                urls=[URL],
                results={URL: {"error": "quota"}},
            )
        )
        tasks, work = d.image_tasks(c, scope, now)
        assert work[1] == "失敗"
        assert len(tasks) == 6 and all(len(t["names"]) == 1 for t in tasks)
        assert len({t["href"] for t in tasks}) >= 5
        assert "quota" not in str(tasks)
        c.execute(jobs.update().values(status="completed", results={}))
        c.execute(
            images.update()
            .where(images.c.sha256 != "a")
            .values(classification={"data": {"group": "unused"}}, claude=None)
        )
    monkeypatch.setattr(d, "dashboard_activities", lambda c, now: [])
    monkeypatch.setattr(d.image_routes, "inventory", lambda *a, **k: {URL: "activity"})
    monkeypatch.setattr(d, "unmatched_view", lambda *a, **kw: [])
    monkeypatch.setattr(
        d, "hidden_notice_view", lambda *a, **kw: dict(navigation_candidates=[])
    )
    monkeypatch.setattr(
        d, "notice_work", lambda *a: ([], ("處理公告內容", "正常", "今天", "手動"))
    )
    monkeypatch.setattr(d, "summary_tasks", lambda c: [])
    monkeypatch.setattr(d, "reward_tasks", lambda c: [])
    monkeypatch.setattr(
        app.state.notice_schedule,
        "view",
        lambda *a: dict(
            enabled=False, failure=None, last_success=None, next_check_at=None
        ),
    )
    monkeypatch.setattr(
        app.state.notice_alerts,
        "view",
        lambda *a: dict(
            enabled=False,
            last_error=None,
            last_check_at=None,
            next_check_at=None,
            records=[],
        ),
    )

    def check(expected):
        soup = BeautifulSoup(client.get("/admin").text, "html.parser")
        assert len(soup.select("[data-task]")) == expected
        assert all(
            b.text == (str(expected) if expected else "")
            for b in soup.select(".admin-entry b,.admin-bar [href='/image-text'] b")
        )
        assert client.get("/admin/counts").json()["total"] == expected
        if not expected:
            assert "目前沒有需要你處理的事" in soup.text

    check(1)
    for data, n in [
        (
            {
                "action": "group",
                "group": "appearance",
                "title": "新名稱",
                "confirm_group": "true",
            },
            0,
        ),
        ({"action": "undo_group"}, 1),
    ]:
        assert (
            client.post(
                "/image-text/action",
                headers={"Accept": "application/json"},
                data=dict(sha="a", **data),
            ).status_code
            == 200
        )
        check(n)


def test_retry_and_schedule():
    from app import dashboard as d

    now = datetime(2026, 12, 31, 23, 59, tzinfo=d.TAIPEI)
    next_at = now + timedelta(minutes=1)
    auto = d.scheduled(
        dict(enabled=True, failure="timeout", last_success=now, next_check_at=next_at),
        now,
    )
    assert auto[1] == "失敗" and "明天 00:00" in auto[3] and "不用處理" in auto[3]
    alert = d.discord(
        dict(
            enabled=True,
            last_error="timeout",
            last_check_at=now,
            next_check_at=None,
            interval_minutes=30,
            records=[],
        ),
        now,
    )
    assert alert[1] == "失敗" and "明天 00:29" in alert[3] and "不用處理" in alert[3]
    assert "timeout" not in str((alert, auto))


def test_catalog_projection_and_private_pages(site):
    from app import dashboard as d

    client, conn = site
    now = datetime(2026, 12, 31, 23, 59, tzinfo=d.TAIPEI)
    from app.search import search_catalog

    full = search_catalog(conn, now=now, for_display=True, include_watches=False)
    assert d.dashboard_activities(conn, now) == [
        dict(activity_id=r["activity_id"], state=r["state"]) for r in full
    ]
    page = BeautifulSoup(client.get("/admin").text, "html.parser")
    paths = [a["href"] for a in page.select(".admin-bar a")]

    def clean(_, cursor, statement, *args):
        assert (
            statement.lstrip()
            .upper()
            .startswith(("SELECT", "WITH", "SHOW", "SAVEPOINT", "RELEASE", "ROLLBACK"))
        )

    sa.event.listen(conn, "before_cursor_execute", clean)
    try:
        for path in paths:
            response = client.get(path)
            assert response.status_code == 200, path
            doc = BeautifulSoup(response.text, "html.parser")
            assert [a["href"] for a in doc.select(".admin-bar a")] == paths
            assert doc.select_one(".admin-bar [aria-current=page]")["href"] == path
    finally:
        sa.event.remove(conn, "before_cursor_execute", clean)
    assert not BeautifulSoup(client.get("/").text, "html.parser").select(".admin-bar")
    client.app.state.read_only = True
    assert not BeautifulSoup(client.get("/").text, "html.parser").select(
        ".admin-entry,.admin-bar"
    )


def test_missing_images_and_other_sections(site, monkeypatch):
    from app import dashboard as d

    client, c = site
    monkeypatch.setattr(d.image_routes, "available", lambda c: False)
    monkeypatch.setattr(d, "unmatched_view", lambda *a, **kw: [{"title": "公告戊"}])
    page = BeautifulSoup(client.get("/admin").text, "html.parser")
    assert "公告戊" in page.text
    assert page.select_one('.admin-bar a[href="/image-text"] b').text == "?"
    assert len(page.select(".missing")) == 1
    assert "暫時無法讀取" in page.select_one(".missing").text
    assert "目前沒有需要你處理的事" not in page.text


def test_manual_and_automatic_work(site):
    from app import dashboard as d

    now = datetime(2026, 1, 1, tzinfo=d.TAIPEI)
    pending = dict(state="pending", last_error=None)
    failed = dict(state="failed", last_error="RuntimeError: secret")
    view = dict(
        enabled=True,
        last_error=None,
        last_check_at=now,
        next_check_at=now + timedelta(minutes=30),
        interval_minutes=30,
        records=[failed],
    )
    result = d.discord(view, now)
    assert result[1] == "失敗" and "不用處理" not in result[-1]
    assert "RuntimeError" not in str(result)
    assert d.discord(dict(view, records=[pending]), now)[1] == "處理中"
    assert d.discord(dict(view, records=[]), now)[1] == "正常"
    assert d.discord(dict(view, enabled=False), now)[1] == "未啟用"
    assert (
        d.scheduled(
            dict(enabled=False, failure=None, last_success=None, next_check_at=None),
            now,
        )[1]
        == "未啟用"
    )


@pytest.mark.parametrize("viewport", [390, 1350])
def test_sticky_offsets_and_image_links(site, tmp_path, viewport):
    from pathlib import Path

    html = site[0].get("/admin").text
    styles = Path("app/templates/summary_review.html").read_text(encoding="utf8")
    styles = styles[styles.index("<style>") : styles.index("</style>") + 8]
    script = Path("app/static/image-review.js").read_text(encoding="utf8")
    script = script[
        script.index("function showGroup(") : script.index("let groupMessage;")
    ]
    html = (
        html[: html.index("<main>")]
        + styles
        + """
    <style>html {scroll-behavior:auto!important}main{padding-bottom:1500px}</style>
    <main>
    <div style="height:1050px"></div>
    <h2 id="selection">圖片</h2>
    <button data-group-tab="text"></button>
    <section data-group-panel="text" hidden>
      <div class="is-pending" data-group-card data-group="text">
        <div data-rule-conflict></div>
      </div>
    </section>
    <section data-group-panel="appearance"></section>
    <details data-needs-review><summary>核對</summary></details>
    <a class="image-original"></a>
    <div class="image-table image-review-table"><table data-rows="test">
      <thead><tr><th>品名</th><th>操作</th></tr></thead>
      <tbody><tr><td>第一列</td><td>確認</td></tr></tbody></table></div>
    <details open class="summary-card">
      <summary>摘要</summary><div class="summary-evidence"></div>
    </details>
    <div class="manage-layout"><details class="method-evidence" open></details></div>
    <div class="split-sidebar"></div>
    </main><script>
    """
        + script
        + """
    const bar=document.querySelector('.admin-bar');
    const height=bar.getBoundingClientRect().height;
    const required=['.image-original','.summary-card>summary'];
    if (innerWidth>700) required.push(
      '.summary-evidence','.manage-layout .method-evidence','.split-sidebar');
    const good=required.every(sel=>{
      const node=document.querySelector(sel);
      const css=getComputedStyle(node);
      return css.position!=='sticky' || parseFloat(css.top)>=height-.1;
    });
    const box=document.querySelector('.image-review-table');
    const head=box.querySelector('th');
    const first=box.querySelector('td');
    const cellTop=node=>node.getBoundingClientRect().top;
    let aligned;
    if (innerWidth>700) {
      for(let i=0;i<40;i++) first.parentNode.after(first.parentNode.cloneNode(true));
      aligned=Math.abs(cellTop(head)-cellTop(box))<2 &&
        head.getBoundingClientRect().bottom<=cellTop(first)+1;
      box.scrollTop=160;
      aligned=aligned && box.scrollTop>0 && Math.abs(cellTop(head)-cellTop(box))<2;
    } else aligned=!head.offsetHeight && first.offsetHeight>0;
    document.body.dataset.aligned=String(aligned);
    const hashes=['#text','#pending','#conflict','#review'];
    const pass=hashes.every(hash=>{
      showGroup('appearance');
      followImageLink(hash);
      const selector = {
        '#review': '[data-needs-review]',
        '#conflict': '[data-group-card]'
      }[hash] || '#selection';
      const target = document.querySelector(selector);
      return target.getBoundingClientRect().top>=height-1 &&
        (hash==='#review'?target.open:
        document.querySelector('[data-group-tab]').getAttribute('aria-selected')==='true');
    });
    document.body.dataset.ok=String(good && pass);
    parent.document.body.replaceWith(document.body.cloneNode(true));
    </script>"""
    )
    out = render_group_page(html, tmp_path, viewport)
    assert 'data-ok="true"' in out.stdout, (out.stdout[:280], out.stderr[-200:])
    assert 'data-aligned="true"' in out.stdout
