"""Single-notice UI and offline import parity; only maple_test is used."""

import hashlib
import json
from contextlib import contextmanager
from datetime import timedelta

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import changed_backup
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_official_http import FakeHTTP, bulletin, reply

from app import models as m
from app.corrections import append_version
from app.db import Database
from app.discover_routes import discover_gate, discover_transactions
from app.discovery import prepare_notice
from app.import_node import import_backup
from app.main import create_app, search_connection
from app.node_backup.catalog import load_catalog
from app.node_backup.html import OFFICIAL, fingerprint
from app.notice_jobs import batch_gate
from app.periods import FIXED_NOW
from app.watch import current_targets, saved_watches, watch_view

URL = "https://maplestory-event.beanfun.com/Event/E99999999/Index"
HTML = (
    '<div class="content"><h1>測試活動</h1>'
    "<div><h3>活動時間：</h3><p>2026/11/01 ～ 2026/12/31</p></div>"
    "<div><h3>測試活動</h3><p>活動資格：101級以上</p><p>【簽到】</p>"
    "<p>每天登入可獲得「測試硬幣」。</p></div>"
    "<div><h3>注意事項</h3><p>每帳號一次</p></div></div>"
)


@pytest.fixture
def web(imported, settings):
    connection, backup, _ = imported
    active = []

    @contextmanager
    def transaction():
        with connection.begin_nested():
            active.append(True)
            try:
                yield connection
            finally:
                active.pop()

    fake = FakeHTTP()

    def no_transaction():
        assert not active, "HTTP must run outside the application transaction"

    fake.before_request = no_transaction
    app = create_app(
        settings, database=Database(), clock=lambda: FIXED_NOW, official_http=fake
    )
    app.dependency_overrides[search_connection] = lambda: connection
    app.dependency_overrides[discover_transactions] = lambda: transaction
    app.dependency_overrides[discover_gate] = lambda: (
        lambda: batch_gate(connection.engine)
    )
    with TestClient(app) as client:
        yield client, connection, backup, fake, app


def post(client, url=URL):
    return client.post("/discover", data={"url": url}, follow_redirects=False)


def latest(connection, url=URL):
    return (
        connection.execute(
            sa.select(m.notice_registry).where(
                m.notice_registry.c.notice_id == fingerprint(url)[:24]
            )
        )
        .mappings()
        .one()
    )


def records(connection, table, condition):
    return [
        dict(r)
        for r in connection.execute(
            sa.select(table).where(condition).order_by(*table.primary_key.columns)
        ).mappings()
    ]


@pytest.mark.database
def test_split_update_unchanged_history_and_private_data(web):
    client, connection, _, fake, _ = web
    fake.responses = [reply(HTML), reply(HTML), reply(HTML.replace("101級", "102級"))]
    response = post(client)
    assert (
        response.status_code == 303
        and response.headers["location"] == "/discover/" + fingerprint(URL)[:24]
    )
    first = latest(connection)
    assert first["result"]["outcome"] == "split"
    assert {a["change"] for a in first["result"]["activities"]} == {"new"}
    aid = first["result"]["activities"][0]["id"]
    target = current_targets(connection)[aid]
    connection.execute(
        m.watches.insert().values(
            **{k: target[k] for k in ("id", "kind", "label", "version")},
            seen_version=target["version"],
        )
    )
    mid = connection.scalar(
        sa.select(m.methods.c.id).where(m.methods.c.activity_id == aid)
    )
    append_version(
        connection, aid, mid, "steps", "save", "Private correction", {}, "Method"
    )
    private = records(connection, m.correction_versions, sa.true())
    watch = records(connection, m.watches, sa.true())
    assert post(client).status_code == 303
    second = latest(connection)
    assert second["snapshot_id"] == first["snapshot_id"] and second["attempts"] == 2
    assert second["result"] == first["result"]
    assert not watch_view(current_targets(connection)[aid], saved_watches(connection))[
        "changed"
    ]
    assert post(client).status_code == 303
    third = latest(connection)
    assert third["snapshot_id"] != first["snapshot_id"]
    assert {a["change"] for a in third["result"]["activities"]} == {"updated"}
    assert watch_view(current_targets(connection)[aid], saved_watches(connection))[
        "changed"
    ]
    assert records(connection, m.watches, sa.true()) == watch
    assert records(connection, m.correction_versions, sa.true()) == private
    assert (
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.source_snapshots)
            .where(m.source_snapshots.c.notice_id == fingerprint(URL)[:24])
        )
        == 2
    )
    page = BeautifulSoup(client.get(response.headers["location"]).text, "html.parser")
    links = page.select('a[href*="/original?snapshot="]')
    assert len(links) == 2 and "目前" in links[0].parent.get_text()
    assert client.get(links[1]["href"]).status_code == 200


@pytest.mark.database
def test_two_frozen_beanfun_pages_match_every_required_node_row(web):
    client, connection, backup, fake, _ = web
    items = load_catalog(backup)
    urls = list(
        dict.fromkeys(
            i["officialUrl"] for i in items if i["id"].startswith("beanfun-event-")
        )
    )
    assert len(urls) == 2
    total = 0
    for url in urls:
        entry = backup.json("discovery.json")["entries"][fingerprint(url)[:24]]
        scoped = [i for i in items if i.get("officialUrl") == url]
        aids = [i["id"] for i in scoped]
        sid = connection.scalar(
            sa.select(m.activities.c.snapshot_id).where(m.activities.c.id == aids[0])
        )
        tables = {
            m.activities: m.activities.c.id.in_(aids),
            m.methods: m.methods.c.activity_id.in_(aids),
            m.original_blocks: m.original_blocks.c.snapshot_id == sid,
            m.periods: m.periods.c.activity_id.in_(aids),
            m.rewards: m.rewards.c.activity_id.in_(aids),
        }
        before = {t.name: records(connection, t, cond) for t, cond in tables.items()}
        html = backup.text(entry["snapshot"])
        prepared, _ = prepare_notice(
            url, {"title": entry["title"], "html": html}, FIXED_NOW
        )
        for table in tables:
            actual = list(prepared[table.name].values())
            if table is m.activities:
                orders = {a["id"]: a["catalog_order"] for a in before[table.name]}
                for row in actual:
                    row["catalog_order"] = orders[row["id"]]
            keys = [c.name for c in table.primary_key.columns]
            assert sorted(actual, key=lambda r: str([r[k] for k in keys])) == sorted(
                before[table.name], key=lambda r: str([r[k] for k in keys])
            ), table.name
        fake.responses = [reply(html)]
        response = post(client, url)
        assert response.status_code == 303
        assert latest(connection, url)["result"]["outcome"] == "split"
        for table, cond in tables.items():
            assert records(connection, table, cond) == before[table.name]
        total += len(scoped)
    assert total == 15


@pytest.mark.database
@pytest.mark.parametrize(
    ("title", "content", "outcome"),
    [
        ("版本更新內容", "<p>New version</p>", "pending"),
        ("例行維護", "<p>No matching title</p>", "unmatched"),
        ("商城公告", "<p>No matching title</p>", "unmatched"),
    ],
)
def test_bulletin_outcomes(web, title, content, outcome):
    client, connection, _, fake, _ = web
    fake.responses = bulletin(title, content)
    url = "https://maplestory.beanfun.com/bulletin?bid=999999"
    response = post(client, url)
    assert response.status_code == 303
    assert latest(connection, url)["result"]["outcome"] == outcome
    assert client.get(response.headers["location"]).status_code == 200


@pytest.mark.database
def test_unmatched_related_attempts_save_sources_and_remain_available_when_expanded(
    web,
):
    client, connection, _, fake, _ = web
    url = "https://maplestory.beanfun.com/bulletin?bid=999995"
    nid = fingerprint(url)[:24]
    for attempt in (1, 2):
        fake.responses = bulletin("皇家美容院", "<p>No matching activity</p>")
        response = post(client, url)
        assert response.status_code == 303
        history = records(
            connection, m.notice_imports, m.notice_imports.c.notice_id == nid
        )
        assert len(history) == attempt and history[-1]["attempt"] == attempt
        assert all(h["snapshot_id"] is not None for h in history)
        assert history[0]["result"]["outcome"] == "unmatched"
        if attempt == 2:
            assert history[-1]["result"]["outcome"] == "unchanged"
    for table in (m.source_snapshots, m.notice_registry):
        assert connection.scalar(
            sa.select(sa.func.count())
            .select_from(table)
            .where(table.c.notice_id == nid)
        )
    from app.notice_jobs import discovery_view

    view = discovery_view(connection, "related")
    assert not view["entries"] and view["counts"].get("related", 0) == 0
    assert discovery_view(connection, "related", ignored="1")["entries"]
    assert "皇家美容院" in client.get("/discover?kind=related&ignored=1").text
    assert client.get("/discover/" + nid).status_code == 200


@pytest.mark.database
def test_matching_related_retains_history_after_a_later_unmatched_source(web):
    client, connection, _, fake, _ = web
    activity = connection.execute(sa.select(m.activities)).mappings().first()
    url = "https://maplestory.beanfun.com/bulletin?bid=999994"
    nid = fingerprint(url)[:24]
    content = "<p>【" + activity["title"] + "】</p><p>活動期間延長。</p>"
    fake.responses = bulletin("皇家美容院", content)
    first = post(client, url)
    assert first.status_code == 303
    accepted = dict(latest(connection, url))
    assert accepted["result"]["outcome"] == "related"
    assert accepted["snapshot_id"] and accepted["result"]["matches"]
    sources = records(
        connection, m.source_snapshots, m.source_snapshots.c.notice_id == nid
    )
    fake.responses = bulletin("皇家美容院", "<p>No matching activity</p>")
    response = post(client, url)
    assert response.status_code == 303
    assert latest(connection, url)["result"]["outcome"] == "unmatched"
    current_sources = records(
        connection, m.source_snapshots, m.source_snapshots.c.notice_id == nid
    )
    assert len(current_sources) == len(sources) + 1
    assert all(row in current_sources for row in sources)
    history = records(connection, m.notice_imports, m.notice_imports.c.notice_id == nid)
    assert [h["attempt"] for h in history] == [1, 2]
    assert history[-1]["snapshot_id"] is not None
    assert history[-1]["result"]["outcome"] == "unmatched"
    assert client.get(first.headers["location"]).status_code == 200
    fake.responses = bulletin("皇家美容院", content)
    assert post(client, url).status_code == 303
    assert latest(connection, url)["attempts"] == 3
    assert latest(connection, url)["snapshot_id"] == accepted["snapshot_id"]


@pytest.mark.database
def test_other_notice_matches_change_words_and_heading_scope(web):
    client, connection, _, fake, _ = web
    activity = connection.execute(sa.select(m.activities)).mappings().first()
    url = "https://maplestory.beanfun.com/bulletin?bid=999998"
    fake.responses = bulletin(
        "例行維護",
        "<p>【"
        + activity["title"]
        + "】</p><p>活動期間延長。</p><p>【其他】</p><p>內容</p>",
    )
    response = post(client, url)
    assert response.status_code == 303
    assert latest(connection, url)["result"]["outcome"] == "related"
    assert activity["id"] in [
        a["id"]
        for match in latest(connection, url)["result"]["matches"]
        for a in match["activities"]
    ]
    assert activity["title"] in client.get(response.headers["location"]).text


@pytest.mark.database
def test_unknown_event_layout_and_primary_template(web):
    client, connection, backup, fake, _ = web
    fake.responses = [
        reply("<html><title>New layout</title><body><p>Content</p></body></html>")
    ]
    response = post(client)
    assert latest(connection)["result"]["outcome"] == "unrecognized"
    assert "無法依規則拆分，來源已保存" in client.get(response.headers["location"]).text
    source = backup.json("activity-source.json") or backup.json("summary.json")
    fake.responses = [reply(backup.files[source["snapshot"]])]
    before = connection.scalar(
        sa.select(sa.func.count()).select_from(m.source_snapshots)
    )
    assert post(client, OFFICIAL).status_code == 303
    assert latest(connection, OFFICIAL)["result"]["outcome"] == "split"
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.source_snapshots))
        == before
    )


@pytest.mark.database
def test_pending_bulletin_keeps_existing_node_activities(web):
    client, connection, backup, fake, _ = web
    url = "https://maplestory.beanfun.com/bulletin?bid=999997"
    nid = fingerprint(url)[:24]
    analysis = backup.json("notice-analysis.json")
    saved = json.loads(
        json.dumps(next(e for e in analysis.values() if e.get("published")))
    )
    content = backup.files[saved["published"]["snapshot"]]
    name = "discovered-" + fingerprint([url, content.decode()]) + ".html"
    saved.update(url=url, title="版本更新內容", history=[])
    saved["published"]["snapshot"] = name
    saved = {
        "url": url,
        "title": "版本更新內容",
        "snapshot": name,
        "published": saved["published"],
        "settings": saved.get("settings", {}),
    }
    analysis[nid] = saved
    registry = backup.json("discovery.json")
    notice = {
        "id": nid,
        "url": url,
        "title": "版本更新內容",
        "kind": "version",
        "snapshot": name,
    }
    registry["entries"][nid] = notice
    altered = changed_backup(
        {
            name: content,
            "discovery.json": json.dumps(registry).encode(),
            "notice-analysis.json": json.dumps(analysis).encode(),
        }
    )
    import_backup(connection, altered)
    previous = records(
        connection, m.activities, m.activities.c.notice_id == notice["id"]
    )
    assert previous
    fake.responses = bulletin(
        notice["title"], "<p>New source awaiting model analysis.</p>"
    )
    response = post(client, notice["url"])
    assert response.status_code == 303
    assert latest(connection, notice["url"])["result"]["outcome"] == "pending"
    page = client.get(response.headers["location"])
    assert "來源已保存，待整理" in page.text
    assert all("/activities/" + a["id"] in page.text for a in previous)
    assert (
        records(connection, m.activities, m.activities.c.notice_id == notice["id"])
        == previous
    )


@pytest.mark.database
def test_persistence_error_rolls_back_then_records_original_failure(web, monkeypatch):
    import app.discovery as module

    client, connection, _, fake, _ = web

    def failed(*args):
        raise RuntimeError("Original persistence failure")

    monkeypatch.setattr(module, "write_rows", failed)
    fake.responses = [reply(HTML)]
    response = post(client)
    assert response.status_code == 303
    assert latest(connection)["result"]["outcome"] == "failed"
    assert not connection.scalar(
        sa.select(sa.func.count())
        .select_from(m.activities)
        .where(m.activities.c.notice_id == fingerprint(URL)[:24])
    )
    attempt = connection.execute(sa.select(m.notice_imports)).mappings().one()
    assert attempt["error_type"] == "RuntimeError"
    assert attempt["error_message"] == "Original persistence failure"
    assert (
        "test_persistence_error" in attempt["traceback"]
        or "Original persistence failure" in attempt["traceback"]
    )
    assert attempt["attempt"] == 1


@pytest.mark.database
@pytest.mark.parametrize(
    "response",
    [
        TimeoutError(
            "key=secret_api password=secret_pass https://example.org/?q=secret_q"
        ),
        reply("Server error", 503),
        reply("<html></html>"),
    ],
)
def test_failures_log_raw_traceback_and_retry_succeeds(web, response, caplog):
    client, connection, _, fake, _ = web
    fake.responses = [response]
    posted = post(client)
    assert posted.status_code == 303
    assert latest(connection)["result"]["outcome"] == "failed"
    attempt = connection.execute(sa.select(m.notice_imports)).mappings().one()
    assert (
        attempt["error_type"]
        and attempt["error_message"]
        and "Traceback" in attempt["traceback"]
    )
    assert any(record.exc_info for record in caplog.records)
    detail = client.get(posted.headers["location"])
    assert (
        detail.status_code == 200
        and "技術細節" not in detail.text
        and "複製給 Claude" in detail.text
        and attempt["error_type"] not in detail.text
        and "Traceback" not in detail.text
        and "重試" in detail.text
    )
    if isinstance(response, TimeoutError):
        assert (
            str(response) in attempt["error_message"] and str(response) in caplog.text
        )
        for secret in ("secret_api", "secret_pass", "secret_q"):
            assert secret not in detail.text
    fake.responses = [reply(HTML)]
    retry = client.post(
        posted.headers["location"] + "/retry",
        data={"action": "retry"},
        follow_redirects=False,
    )
    assert retry.status_code == 303
    assert (
        latest(connection)["attempts"] == 2
        and latest(connection)["result"]["outcome"] == "split"
    )


@pytest.mark.database
@pytest.mark.parametrize(
    ("url", "message"),
    [
        (
            "https://tw.hicdn.beanfun.com/beanfun/MapleStory/Event/index.html",
            "這是活動入口頁，不是單篇公告。請改貼頁面中各公告的連結"
            "（例如 beanfun-event 或 maplestory-event 開頭的網址）。",
        ),
        (
            "https://TW.HICDN.BEANFUN.COM/index.html",
            "這是活動入口頁，不是單篇公告。請改貼頁面中各公告的連結"
            "（例如 beanfun-event 或 maplestory-event 開頭的網址）。",
        ),
        ("https://evil.example/index.html", "請提供新楓之谷官方公告或活動專頁網址。"),
        (
            "https://maplestory.beanfun.com/bulletin?bid=invalid",
            "請提供新楓之谷官方公告或活動專頁網址。",
        ),
    ],
)
def test_invalid_url_guidance_never_fetches_or_creates_records(web, url, message):
    client, connection, _, fake, _ = web
    tables = (m.notices, m.source_snapshots, m.notice_registry, m.notice_imports)
    before = [
        connection.scalar(sa.select(sa.func.count()).select_from(t)) for t in tables
    ]
    response = post(client, url)
    assert response.status_code == 422 and response.request.url.path == "/discover"
    assert message in response.text
    assert fake.calls == []
    assert [
        connection.scalar(sa.select(sa.func.count()).select_from(t)) for t in tables
    ] == before


@pytest.mark.database
def test_invalid_urls_private_pages_cross_site_and_escaped_content(web):
    client, connection, _, fake, app = web
    before = connection.scalar(
        sa.select(sa.func.count()).select_from(m.notice_registry)
    )
    result = post(client, "https://evil.example/?x=<script>")
    assert result.status_code == 422 and "官方" in result.text
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.notice_registry))
        == before
    )
    assert fake.calls == []
    for path in ("/discover/import", "/discover/" + "a" * 24 + "/retry"):
        result = client.post(
            path, data={"url": URL}, headers={"Sec-Fetch-Site": "cross-site"}
        )
        assert result.status_code == 403
    fake.responses = [
        reply(
            "<title>&lt;script&gt;alert(1)&lt;/script&gt;</title>"
            "<p>Source &lt;b&gt;</p>"
        )
    ]
    result = post(client)
    page = client.get(result.headers["location"])
    assert "&lt;script&gt;" in page.text
    assert not BeautifulSoup(page.text, "html.parser").select("script:not([src])")
    source = client.get(result.headers["location"] + "/original")
    assert "&lt;title&gt;" in source.text
    scripts = BeautifulSoup(source.text, "html.parser").select("script")
    assert [s.get("src") for s in scripts] == ["/admin.js"]
    assert not scripts[0].text
    app.state.read_only = True
    for path in (
        "/discover",
        result.headers["location"],
        result.headers["location"] + "/original",
    ):
        assert client.get(path).status_code == 404
    assert client.post("/discover/import", data={"url": URL}).status_code == 404
    assert (
        client.post(
            result.headers["location"] + "/retry", data={"action": "retry"}
        ).status_code
        == 404
    )
    assert not BeautifulSoup(client.get("/").text, "html.parser").select(
        'a[href="/discover"]'
    )


@pytest.mark.database
def test_fixed_select_counts_and_recent_limit(web):
    client, connection, _, fake, app = web
    fake.responses = [reply(HTML)]
    response = post(client)
    entry = latest(connection)
    # Issue 67: fixed summary inventory reads, independent of row count.
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        for count in (0, 80):
            if count:
                for index in range(count):
                    nid = fingerprint("notice-" + str(index))[:24]
                    connection.execute(
                        m.notices.insert().values(
                            id=nid,
                            title="Notice",
                            url="https://example.test/" + str(index),
                            kind="related",
                        )
                    )
                    connection.execute(
                        m.notice_registry.insert().values(
                            notice_id=nid,
                            checked_at=FIXED_NOW + timedelta(seconds=index),
                            attempts=1,
                            result={"outcome": "unmatched"},
                        )
                    )
                    content = ("Snapshot " + str(index)).encode()
                    snapshot_id = fingerprint(["snapshot", index])
                    connection.execute(
                        m.source_snapshots.insert().values(
                            id=snapshot_id,
                            notice_id=entry["notice_id"],
                            filename=str(index) + ".html",
                            sha256=hashlib.sha256(content).hexdigest(),
                            html=content,
                            captured_at=FIXED_NOW,
                        )
                    )
                    connection.execute(
                        m.notice_imports.insert().values(
                            notice_id=entry["notice_id"],
                            attempt=index + 2,
                            checked_at=FIXED_NOW,
                            snapshot_id=snapshot_id,
                            result=entry["result"],
                        )
                    )
            for path, expected in (
                (
                    "/discover?kind=all",
                    49 if count else 48,
                ),  # At most two unmatched/source reads.
                (response.headers["location"], 3),
                (response.headers["location"] + "/original", 1),
            ):
                statements.clear()
                page = client.get(path)
                assert page.status_code == 200
                assert len(statements) == expected and all(
                    s.lstrip().upper().startswith(("SELECT", "WITH"))
                    for s in statements
                )
                if path == "/discover?kind=all":
                    entries = BeautifulSoup(page.text, "html.parser").select(
                        ".notice-entry"
                    )
                    assert len(entries) == (30 if count else 1)
                    if count:
                        assert (
                            entries[0].select_one("a")["href"]
                            == "/discover/" + fingerprint("notice-79")[:24]
                        )
                elif path == response.headers["location"]:
                    assert len(
                        BeautifulSoup(page.text, "html.parser").select(
                            'a[href*="/original?snapshot="]'
                        )
                    ) == (81 if count else 1)
        app.state.read_only = True
        for path in (
            "/discover",
            response.headers["location"],
            response.headers["location"] + "/original",
        ):
            statements.clear()
            assert client.get(path).status_code == 404
            assert statements == []
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


@pytest.mark.database
@pytest.mark.parametrize(
    "headers", [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "same-site"}]
)
def test_other_cross_site_guards_reject_before_http(web, headers):
    client, connection, _, fake, _ = web
    assert (
        client.post("/discover", data={"url": URL}, headers=headers).status_code == 403
    )
    assert fake.calls == []
    assert not connection.scalar(
        sa.select(sa.func.count()).select_from(m.notice_imports)
    )


@pytest.mark.database
def test_related_title_without_change_is_not_a_match_and_sources_are_scoped(web):
    client, connection, _, fake, _ = web
    activity = connection.execute(sa.select(m.activities)).mappings().first()
    url = "https://maplestory.beanfun.com/bulletin?bid=999996"
    fake.responses = bulletin(
        "例行維護", "<p>" + activity["title"] + "</p><p>歡迎參加。</p>"
    )
    result = post(client, url)
    assert latest(connection, url)["result"]["outcome"] == "unmatched"
    other_snapshot = connection.scalar(
        sa.select(m.source_snapshots.c.id).where(
            m.source_snapshots.c.notice_id != fingerprint(url)[:24]
        )
    )
    assert (
        client.get(
            result.headers["location"] + "/original",
            params={"snapshot": other_snapshot},
        ).status_code
        == 404
    )


@pytest.mark.database
def test_bad_bulletin_json_preserves_root_error_and_chinese_explanation(web):
    client, connection, _, fake, _ = web
    fake.responses = [bulletin()[0], reply("not JSON")]
    url = "https://maplestory.beanfun.com/bulletin?bid=999995"
    result = post(client, url)
    assert result.status_code == 303
    attempt = connection.execute(sa.select(m.notice_imports)).mappings().one()
    assert attempt["error_type"] == "JSONDecodeError"
    assert "Expecting value" in attempt["error_message"]
    assert (
        "JSONDecodeError" in attempt["traceback"]
        and "OfficialFormatError" in attempt["traceback"]
    )
    assert "官網公告回應格式已變更" in client.get(result.headers["location"]).text
    assert client.get("/discover/" + "f" * 24).status_code == 404
    assert (
        client.post(
            "/discover/" + "f" * 24 + "/retry", data={"action": "retry"}
        ).status_code
        == 404
    )
