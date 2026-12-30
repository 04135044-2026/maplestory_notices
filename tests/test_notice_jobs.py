"""Manual discovery batches, persistent jobs, concurrency and private views."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_discovery import web as web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_notice_list import page, row
from test_official_http import bulletin, reply

from app import models as m
from app.config import ROOT
from app.discover_routes import discover_transactions
from app.discovery import current_activities, related_matches
from app.discovery_worker import DiscoveryWorker
from app.node_backup.html import OFFICIAL, fingerprint
from app.notice_jobs import DiscoveryBusy, batch_gate, select_candidates
from app.periods import FIXED_NOW


class ListHTTP:
    def __init__(self, candidates):
        self.candidates = candidates
        self.calls = []
        self.before_request = lambda: None
        self.responses = {}
        self.list_pages = None
        self.started = self.release = None

    def request(self, method, url, **kwargs):
        self.before_request()
        self.calls.append((method, url, kwargs))
        path = urlsplit(url)
        if path.path == "/main":
            if method == "GET":
                return bulletin()[0]
            if self.list_pages:
                return self.list_pages[
                    int(parse_qs(kwargs["data"].decode())["Page"][0])
                ]
            return page(self.candidates)
        if self.started and not self.started.is_set():
            self.started.set()
            assert self.release.wait(10)
        configured = self.responses.get(url)
        if configured:
            value = configured.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        if path.hostname == "maplestory.beanfun.com":
            if method == "GET":
                return bulletin()[0]
            return bulletin("例行維護")[1]
        return reply(
            "<html><title>活動</title><body><p>Official source</p></body></html>"
        )


def event_row(index, title=None, date="2026/10/22"):
    return {
        **row(index, date, title or "活動 " + str(index)),
        "urlLink": f"https://maplestory-event.beanfun.com/Event/E{index:08}/Index",
    }


@pytest.fixture
def queue_web(web, monkeypatch):
    import app.notice_jobs as jobs

    client, connection, backup, old_http, app = web
    monkeypatch.setattr(jobs, "database_tracking", lambda *args: ({}, {}))
    http = ListHTTP([])
    http.before_request = old_http.before_request
    app.state.official_http = http
    app.state.discovery_worker = DiscoveryWorker(
        connection.engine,
        http,
        clock=lambda: FIXED_NOW,
        transactions=app.dependency_overrides[discover_transactions](),
        gate=lambda: batch_gate(connection.engine),
        autostart=False,
        wait=lambda _: None,
    )
    return client, connection, backup, http, app


def saved_notice(connection, index, kind="related", **result):
    url = f"https://maplestory.beanfun.com/bulletin?bid={90000 + index}"
    nid = fingerprint(url)[:24]
    connection.execute(
        m.notices.insert().values(
            id=nid,
            url=url,
            title=f"Saved notice {index}",
            kind=kind,
        )
    )
    connection.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            checked_at=FIXED_NOW,
            published_date=(FIXED_NOW - timedelta(days=index)).date(),
            attempts=1,
            result={"outcome": "unmatched", **result},
        )
    )
    return nid


@pytest.mark.database
def test_related_default_hides_ignored_notices_and_excludes_them_from_counts(queue_web):
    from app.notice_jobs import discovery_view

    client, connection, *_ = queue_web
    visible = saved_notice(connection, 0)
    hidden = saved_notice(connection, 1, ignored=True)
    view = discovery_view(connection, "related")
    assert hidden not in {entry["id"] for entry in view["entries"]}
    assert visible in {entry["id"] for entry in view["entries"]}
    assert view["counts"]["related"] == 1
    soup = BeautifulSoup(client.get("/discover?kind=related").text, "html.parser")
    assert (
        soup.select_one('.notice-filters [aria-current="page"]').get_text(strip=True)
        == "相關異動 1"
    )
    assert "共 1 篇" in soup.select_one(".saved-notice-group").get_text(" ", strip=True)
    assert not soup.select_one(f'.notice-entry a[href="/discover/{hidden}"]')


def action(client, path="check"):
    response = client.post(
        "/discover/" + path, data={"action": path}, follow_redirects=False
    )
    # Legacy batch assertions drive five background steps after the HTTP return.
    if path == "check" and response.status_code == 303:
        for _ in range(5):
            if not client.app.state.discovery_worker.run_once():
                break
    return response


def jobs(connection):
    return list(
        connection.execute(
            sa.select(m.notice_jobs).order_by(m.notice_jobs.c.notice_id)
        ).mappings()
    )


def test_candidate_selection_new_tracked_expired_and_outside_window():
    candidates = [
        {
            "url": f"https://maplestory.beanfun.com/bulletin?bid={i}",
            "kind": "version" if i == 1 else "related",
        }
        for i in range(1, 5)
    ]
    tracking = {
        candidates[1]["url"]: [{"track": True}],
        candidates[2]["url"]: [{"track": False}],
        OFFICIAL: [{"track": True}],
    }
    result = select_candidates(
        candidates, tracking, [{"url": OFFICIAL, "kind": "version"}]
    )
    assert {c["url"] for c in result} == {candidates[i]["url"] for i in (0, 1, 3)} | {
        OFFICIAL
    }
    assert result[0]["kind"] == result[1]["kind"] == "version"


@pytest.mark.database
def test_batch_of_five_then_continue_and_summary(queue_web):
    client, connection, _, http, _ = queue_web
    http.candidates = [event_row(i) for i in range(1, 8)]
    result = action(client)
    assert result.status_code == 303 and result.headers["location"] == "/discover"
    states = [j["state"] for j in jobs(connection)]
    assert states.count("done") == 5 and states.count("pending") == 2
    assert len(http.calls) == 7
    page_html = client.get("/discover").text
    assert "背景處理中：5 / 7 篇" in page_html and "繼續處理下一批" not in page_html
    assert action(client, "continue").status_code == 303
    assert all(j["state"] == "done" for j in jobs(connection))
    run = connection.execute(sa.select(m.discovery_runs)).mappings().one()
    assert (
        run["pages"] == 1
        and run["candidate_count"] == 7
        and run["saved_count"] == run["changed_count"] == 7
    )
    assert BeautifulSoup(client.get("/discover").text, "html.parser").select_one(
        '#discovery-progress[data-active="false"]'
    )


@pytest.mark.database
def test_incomplete_list_still_processes_valid_candidates_and_displays_reason(
    queue_web,
):
    client, connection, _, http, _ = queue_web
    http.list_pages = {
        1: page([event_row(1)], 2),
        2: page([event_row(2, date=None)], 2),
    }
    assert action(client).status_code == 303
    run = connection.execute(sa.select(m.discovery_runs)).mappings().one()
    assert run["pages"] == 1 and run["candidate_count"] == 1 and run["saved_count"] == 1
    assert (
        run["error_type"] == "OfficialFormatError" and "Traceback" in run["traceback"]
    )
    listing = client.get("/discover").text
    assert "列表檢查未完成" in listing and "複製給 Claude" in listing
    assert "OfficialFormatError" not in listing and "技術細節" not in listing
    assert jobs(connection)[0]["state"] == "done"


@pytest.mark.database
def test_timeout_is_not_retried_and_failed_work_waits_for_explicit_retry(queue_web):
    client, connection, _, http, _ = queue_web
    candidate = event_row(1)
    http.candidates = [candidate]
    http.responses[candidate["urlLink"]] = [TimeoutError("raw timeout")]
    assert action(client).status_code == 303
    job = jobs(connection)[0]
    assert job["state"] == "failed" and job["attempts"] == 1
    assert job["error_type"] == "TimeoutError" and job["error_message"] == "raw timeout"
    page = client.get("/discover").text
    assert "複製給 Claude" in page and "逾時" in page
    assert "raw timeout" not in page and "TimeoutError" not in page
    prior = len([c for c in http.calls if urlsplit(c[1]).path != "/main"])
    assert action(client).status_code == 303
    assert len([c for c in http.calls if urlsplit(c[1]).path != "/main"]) == prior


@pytest.mark.database
def test_unmatched_related_job_saves_source_without_requeuing(queue_web):
    client, connection, _, http, _ = queue_web
    candidate = row(999993, title="黃金蘋果")
    url = "https://maplestory.beanfun.com/bulletin?bid=999993"
    nid = fingerprint(url)[:24]
    http.candidates = [candidate]
    http.responses[url] = list(bulletin("黃金蘋果", "<p>No matching activity</p>"))
    assert action(client).status_code == 303
    job = jobs(connection)[0]
    assert job["state"] == "done" and job["attempts"] == 1 and job["saved"]
    for table in (m.source_snapshots, m.notice_registry):
        assert connection.scalar(
            sa.select(sa.func.count())
            .select_from(table)
            .where(table.c.notice_id == nid)
        )
    history = (
        connection.execute(
            sa.select(m.notice_imports).where(m.notice_imports.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert (
        history["result"]["outcome"] == "unmatched"
        and history["snapshot_id"] is not None
    )
    assert not BeautifulSoup(
        client.get("/discover?kind=related").text, "html.parser"
    ).select(".notice-entry")
    assert BeautifulSoup(
        client.get("/discover?kind=related&ignored=1").text, "html.parser"
    ).select(".notice-entry")
    before = [c for c in http.calls if urlsplit(c[1]).path != "/main"]
    assert action(client).status_code == 303
    assert [c for c in http.calls if urlsplit(c[1]).path != "/main"] == before
    assert action(client, "continue.json").json() == {"items": [], "remaining": 0}


@pytest.mark.database
@pytest.mark.parametrize(
    ("statuses", "state", "attempts"),
    [
        ([502, 200], "done", 2),
        ([502, 502], "failed", 2),
        ([503, 504], "failed", 2),
        ([404], "failed", 1),
        ([500], "failed", 1),
    ],
)
def test_retry_once_only_for_gateway_statuses(queue_web, statuses, state, attempts):
    client, connection, _, http, _ = queue_web
    candidate = event_row(1)
    http.candidates = [candidate]
    http.responses[candidate["urlLink"]] = [
        reply("<p>Official content</p>", status) for status in statuses
    ]
    assert action(client).status_code == 303
    job = jobs(connection)[0]
    assert job["state"] == state and job["attempts"] == attempts
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.notice_imports))
        == attempts
    )
    if state == "failed":
        assert (
            job["error_type"] == "OfficialHTTPError" and "Traceback" in job["traceback"]
        )
        assert str(statuses[-1]) in job["error_message"]
        listing = BeautifulSoup(client.get("/discover").text, "html.parser")
        detail = BeautifulSoup(
            client.get(f"/discover/{job['notice_id']}").text, "html.parser"
        )
        explanation = detail.select_one(".notice-result [role=alert]").get_text()
        assert explanation.endswith("。")
        assert listing.select_one(".notice-failure p").get_text() == (
            f"{explanation.removesuffix('。')} · 嘗試 {attempts} 次"
        )
        assert "原因不明" not in explanation and "HTTP" not in explanation
        assert str(statuses[-1]) not in explanation
        if statuses[-1] == 404:
            assert "可能已下架" in explanation


@pytest.mark.parametrize(
    "kind,message,expected",
    [
        ("OfficialHTTPError", "官網回應超過 5 MB 上限。", "5 MB"),
        ("RemoteDisconnected", "secret", "連線中斷"),
        ("OfficialFormatError", "已達本次列表檢查上限（60 頁）。", "60 頁"),
        ("OfficialHTTPError", "官網回應 HTTP 503。", "服務暫時無法回應"),
        ("RuntimeError", "https://example.org/?key=secret", "原因不明"),
    ],
)
def test_notice_failure_uses_only_known_messages(kind, message, expected):
    from app.admin_failures import notice_issue

    issue = notice_issue(kind, message, listing=True)
    assert expected in issue
    assert "secret" not in issue and "HTTP" not in issue


@pytest.mark.database
def test_retry_remove_preserves_sources_and_suppresses_later_checks(queue_web):
    client, connection, _, http, _ = queue_web
    one, two = event_row(1), event_row(2)
    http.candidates = [one, two]
    http.responses = {
        one["urlLink"]: [reply("gone", 404)],
        two["urlLink"]: [reply("gone", 404)],
    }
    action(client)
    rows = jobs(connection)
    assert all(j["state"] == "failed" for j in rows)
    assert (
        "找不到指定頁面，公告可能已下架，請先開啟官方網址確認 · 嘗試 1 次"
        in client.get("/discover").text
    )
    first = fingerprint(one["urlLink"])[:24]
    second = fingerprint(two["urlLink"])[:24]
    assert action(client, "jobs/" + first + "/retry").status_code == 303
    assert (
        connection.scalar(
            sa.select(m.notice_jobs.c.state).where(m.notice_jobs.c.notice_id == first)
        )
        == "done"
    )
    before = connection.scalar(
        sa.select(sa.func.count()).select_from(m.source_snapshots)
    )
    assert action(client, "jobs/" + second + "/removed").status_code == 303
    assert (
        connection.scalar(
            sa.select(m.notice_jobs.c.state).where(m.notice_jobs.c.notice_id == second)
        )
        == "removed"
    )
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.source_snapshots))
        == before
    )
    source_calls = [c for c in http.calls if urlsplit(c[1]).path != "/main"]
    assert action(client).status_code == 303
    assert [c for c in http.calls if urlsplit(c[1]).path != "/main"] == source_calls
    assert action(client, "jobs/" + second + "/retry").status_code == 404


@pytest.mark.database
def test_done_tracked_source_requeues_outside_window_and_versions_are_first(
    queue_web, monkeypatch
):
    import app.notice_jobs as module

    client, connection, _, http, _ = queue_web
    tracked = event_row(10)
    http.candidates = [tracked]
    action(client)
    monkeypatch.setattr(
        module,
        "database_tracking",
        lambda *args: ({}, {tracked["urlLink"]: [{"track": True}]}),
    )
    http.candidates = [row(123, title="例行維護")]
    connection.execute(
        m.notice_imports.update()
        .where(m.notice_imports.c.notice_id == fingerprint(tracked["urlLink"])[:24])
        .values(checked_at=FIXED_NOW - timedelta(hours=6))
    )
    prior = len(http.calls)
    action(client)
    source = [call for call in http.calls[prior:] if urlsplit(call[1]).path != "/main"]
    assert source[0][1] == tracked["urlLink"]
    job = (
        connection.execute(
            sa.select(m.notice_jobs).where(
                m.notice_jobs.c.notice_id == fingerprint(tracked["urlLink"])[:24]
            )
        )
        .mappings()
        .one()
    )
    assert job["attempts"] == 2 and job["state"] == "done"


@pytest.mark.database
def test_removed_source_retains_its_previously_saved_snapshot(queue_web, monkeypatch):
    import app.notice_jobs as module

    client, connection, _, http, _ = queue_web
    candidate = event_row(1)
    http.candidates = [candidate]
    assert action(client).status_code == 303
    nid = fingerprint(candidate["urlLink"])[:24]
    snapshot = connection.scalar(
        sa.select(m.notice_registry.c.snapshot_id).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    assert snapshot is not None
    connection.execute(
        m.notice_imports.update()
        .where(m.notice_imports.c.notice_id == nid)
        .values(checked_at=FIXED_NOW - timedelta(hours=6))
    )
    activities = list(connection.execute(sa.select(m.activities)).mappings())
    monkeypatch.setattr(
        module,
        "database_tracking",
        lambda *args: ({}, {candidate["urlLink"]: [{"track": True}]}),
    )
    http.responses[candidate["urlLink"]] = [reply("gone", 404)]
    assert action(client).status_code == 303
    assert action(client, "jobs/" + nid + "/removed").status_code == 303
    assert (
        connection.scalar(
            sa.select(m.source_snapshots.c.id).where(
                m.source_snapshots.c.id == snapshot
            )
        )
        == snapshot
    )
    assert list(connection.execute(sa.select(m.activities)).mappings()) == activities
    prior = len(http.calls)
    assert action(client).status_code == 303
    assert all(urlsplit(c[1]).path == "/main" for c in http.calls[prior:])


@pytest.mark.database
def test_overlapping_checks_only_one_fetches_and_gate_releases(queue_web):
    client, _, _, http, _ = queue_web
    http.candidates = [event_row(1)]
    http.started, http.release = Event(), Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(action, client)
        try:
            assert http.started.wait(10)
            count = len(http.calls)
            other = action(client)
            assert other.status_code == 409 and "正在處理中" in other.text
            assert len(http.calls) == count
        finally:
            http.release.set()
        assert first.result(timeout=10).status_code == 303
    assert action(client, "continue").status_code == 303


@pytest.mark.database
def test_gate_does_not_hold_a_transaction_and_unwinds_on_exception(imported):
    connection, _, _ = imported
    with pytest.raises(RuntimeError, match="test body"):
        with batch_gate(connection.engine) as owner:
            assert not owner.in_transaction()
            with pytest.raises(DiscoveryBusy):
                with batch_gate(connection.engine):
                    pass
            raise RuntimeError("test body")
    with batch_gate(connection.engine) as owner:
        assert not owner.in_transaction()


@pytest.mark.database
def test_snapshot_related_comparison_matches_node_oracle(imported):
    connection, backup, _ = imported
    expected = json.loads(
        (ROOT / "tests/fixtures/node_related_matches.json").read_text(encoding="utf-8")
    )
    entry = backup.json("discovery.json")["entries"][expected["notice_id"]]
    matches = related_matches(
        backup.text(entry["snapshot"]), current_activities(connection)
    )
    actual = [
        {
            "id": b["id"],
            "text_sha256": hashlib.sha256(b["text"].encode()).hexdigest(),
            "activities": [a["id"] for a in b["activities"]],
        }
        for b in matches
    ]
    assert actual == expected["matches"]


@pytest.mark.database
def test_filter_pagination_fixed_queries_private_data_and_read_only(queue_web):
    client, connection, _, http, app = queue_web
    http.candidates = [event_row(1)]
    # Existing private records must remain byte-for-byte unchanged.
    aid = connection.scalar(sa.select(m.activities.c.id))
    mid = connection.scalar(
        sa.select(m.methods.c.id).where(m.methods.c.activity_id == aid)
    )
    from app.corrections import append_version

    connection.execute(
        m.watches.insert().values(
            id=aid, kind="activity", label="Saved", version="v", seen_version="v"
        )
    )
    append_version(connection, aid, mid, "steps", "save", "Saved", {}, "Method")
    private_before = [
        list(connection.execute(sa.select(t)).mappings())
        for t in (m.watches, m.correction_versions)
    ]
    action(client)
    assert [
        list(connection.execute(sa.select(t)).mappings())
        for t in (m.watches, m.correction_versions)
    ] == private_before
    # Issue 67: fixed summary inventory reads, independent of row count.
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        for count in (0, 65):
            if count:
                for index in range(count):
                    url = f"https://maplestory.beanfun.com/bulletin?bid={1000 + index}"
                    nid = fingerprint(url)[:24]
                    connection.execute(
                        m.notices.insert().values(
                            id=nid,
                            url=url,
                            title="<script>Unsafe</script>",
                            kind="routine" if index % 2 else "version",
                        )
                    )
                    connection.execute(
                        m.notice_registry.insert().values(
                            notice_id=nid,
                            checked_at=FIXED_NOW,
                            published_date=(FIXED_NOW - timedelta(days=index)).date(),
                            attempts=1,
                            result={"outcome": "unmatched"},
                        )
                    )
                    connection.execute(
                        m.notice_jobs.insert().values(
                            notice_id=nid,
                            run_id=connection.scalar(sa.select(m.discovery_runs.c.id)),
                            state="failed",
                            priority=1,
                            queued_at=FIXED_NOW,
                            updated_at=FIXED_NOW,
                            attempts=1,
                            saved=False,
                            public_message="<script>Failure</script>",
                            traceback="<script>Trace</script>",
                        )
                    )
            statements.clear()
            result = client.get("/discover")
            # Existing page reads plus one fixed changes query and one schedule read.
            assert result.status_code == 200 and len(statements) == 47
            assert all(
                s.lstrip().upper().startswith(("SELECT", "WITH")) for s in statements
            )
            soup = BeautifulSoup(result.text, "html.parser")
            assert (
                soup.select_one('.notice-filters [aria-current="page"]')["href"]
                == "/discover?kind=version"
            )
            if count:
                assert len(soup.select(".notice-entry")) == 30
                assert not soup.select("script:not([src])")
                assert "&lt;script&gt;" in result.text
                second = client.get("/discover?kind=version&page=2")
                assert (
                    len(
                        BeautifulSoup(second.text, "html.parser").select(
                            ".notice-entry"
                        )
                    )
                    == 4
                )
                related = client.get("/discover?kind=routine")
                assert (
                    len(
                        BeautifulSoup(related.text, "html.parser").select(
                            ".notice-entry"
                        )
                    )
                    == 30
                )
        for path in (
            "check",
            "continue",
            "jobs/" + "a" * 24 + "/retry",
            "jobs/" + "a" * 24 + "/removed",
        ):
            assert (
                client.post(
                    "/discover/" + path,
                    data={"action": "x"},
                    headers={"Sec-Fetch-Site": "cross-site"},
                ).status_code
                == 403
            )
        app.state.read_only = True
        statements.clear()
        assert client.get("/discover").status_code == 404 and statements == []
        assert action(client).status_code == 404
        assert action(client, "continue").status_code == 404
        assert action(client, "jobs/" + "a" * 24 + "/retry").status_code == 404
        assert action(client, "jobs/" + "a" * 24 + "/removed").status_code == 404
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


@pytest.mark.database
def test_json_batches_return_only_current_results_and_remaining(queue_web):
    client, connection, _, http, app = queue_web
    http.candidates = [event_row(i) for i in range(1, 13)]
    assert action(client).status_code == 303
    pending = connection.execute(
        sa.select(m.notice_jobs.c.notice_id, m.notices.c.url)
        .join(m.notices, m.notices.c.id == m.notice_jobs.c.notice_id)
        .where(m.notice_jobs.c.state == "pending")
        .order_by(m.notice_jobs.c.notice_id)
    ).all()
    failed_id, failed_url = pending[0]
    http.responses[failed_url] = [reply("gone", 404)]
    response = action(client, "continue.json")
    assert response.status_code == 200
    report = response.json()
    assert set(report) == {"items", "remaining"}
    assert report["remaining"] == 2 and len(report["items"]) == 5
    assert [i["id"] for i in report["items"]] == [r[0] for r in pending[:5]]
    assert all(set(i) == {"id", "title", "result"} for i in report["items"])
    assert all(isinstance(i["result"], str) for i in report["items"])
    assert "404" in report["items"][0]["result"]
    assert (
        connection.scalar(
            sa.select(m.notice_jobs.c.state).where(
                m.notice_jobs.c.notice_id == failed_id
            )
        )
        == "failed"
    )
    assert action(client, "continue.json").json()["remaining"] == 0
    assert action(client, "continue.json").json() == {"items": [], "remaining": 0}
    for headers in (
        {"Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://evil.example"},
    ):
        assert (
            client.post(
                "/discover/continue.json", data={"action": "continue"}, headers=headers
            ).status_code
            == 403
        )
    assert client.post("/discover/continue.json", json={}).status_code == 415
    assert client.get("/discover/continue.json").status_code == 404
    calls = len(http.calls)
    with batch_gate(connection.engine):
        busy = action(client, "continue.json")
        assert busy.status_code == 409 and "正在處理中" in busy.text
    assert len(http.calls) == calls
    app.state.read_only = True
    assert action(client, "continue.json").status_code == 404


@pytest.mark.database
def test_unknown_publication_taipei_times_and_fill_without_overwriting(queue_web):
    client, connection, _, http, _ = queue_web
    candidate = event_row(1)
    nid = fingerprint(candidate["urlLink"])[:24]
    # A prior single import has no list-provided publication date.
    assert (
        client.post(
            "/discover", data={"url": candidate["urlLink"]}, follow_redirects=False
        ).status_code
        == 303
    )
    assert (
        connection.scalar(
            sa.select(m.notice_registry.c.published_date).where(
                m.notice_registry.c.notice_id == nid
            )
        )
        is None
    )
    html = client.get("/discover").text
    assert "發布日未載明" in html and "2026/10/22 12:00" in html
    detail = client.get("/discover/" + nid).text
    assert "發布日：發布日未載明" in detail
    assert "2026/10/22 12:00" in detail and "+00:00" not in detail
    http.candidates = [candidate, event_row(2, date="2026/10/21")]
    assert action(client).status_code == 303
    assert connection.scalar(
        sa.select(m.notice_registry.c.published_date).where(
            m.notice_registry.c.notice_id == nid
        )
    ) == date(2026, 10, 22)
    # Rechecking with a different list date must preserve the known date.
    connection.execute(m.notice_jobs.delete().where(m.notice_jobs.c.notice_id == nid))
    http.candidates = [event_row(1, date="2026/10/20")]
    assert action(client).status_code == 303
    assert connection.scalar(
        sa.select(m.notice_registry.c.published_date).where(
            m.notice_registry.c.notice_id == nid
        )
    ) == date(2026, 10, 22)
    connection.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(published_date=None)
    )
    soup = BeautifulSoup(client.get("/discover").text, "html.parser")
    entries = soup.select(".notice-entry")
    assert "2026/10/21" in entries[0].get_text()
    assert "2026-10-21" not in entries[0].get_text()
    published_detail = client.get(
        "/discover/" + fingerprint(event_row(2)["urlLink"])[:24]
    ).text
    assert "發布日：2026/10/21" in published_detail
    assert "發布日：2026-10-21" not in published_detail
    assert "發布日未載明" in entries[-1].get_text()
    assert "上次檢查：2026/10/22 12:00" in soup.get_text()


@pytest.mark.database
def test_progressive_all_button_and_local_script(queue_web):
    client, _, _, http, _ = queue_web
    http.candidates = [event_row(i) for i in range(1, 7)]
    action(client)
    soup = BeautifulSoup(client.get("/discover").text, "html.parser")
    assert not soup.select_one("#process-all")
    assert soup.select_one('progress[max="6"][value="5"]')
    assert not soup.select_one('form[action="/discover/continue"]')
    assert soup.select_one('meta[http-equiv="refresh"]')
    assert [s["src"] for s in soup.select("script")] == [
        "/partial.js",
        "/discover.js",
        "/admin.js",
    ]
    script = client.get("/discover.js")
    assert (
        script.status_code == 200
        and "text/javascript" in script.headers["content-type"]
    )
    assert "fetch('/discover/status.json'" in script.text
    assert "/discover/continue.json" not in script.text and "POST" not in script.text


@pytest.mark.database
def test_related_expand_labels_pagination_and_read_only_fixed_queries(queue_web):
    from app.notice_jobs import discovery_view
    from app.unmatched_notices import unmatched_view

    client, connection, _, http, _ = queue_web
    visible = [
        saved_notice(connection, 100),
        saved_notice(
            connection, 101, ignored=False, ignored_by="maintainer", outcome="related"
        ),
    ]
    hidden = [
        saved_notice(
            connection,
            i,
            ignored=True,
            outcome="related" if i % 2 else "unmatched",
            **({"ignored_by": "title_rule"} if i % 2 else {}),
        )
        for i in range(35)
    ]
    unmatched_before = unmatched_view(connection)
    before = [
        list(connection.execute(sa.select(table)).mappings())
        for table in m.metadata.sorted_tables
    ]
    calls = list(http.calls)
    # Issue 67: fixed summary inventory reads, independent of row count.
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        for mode, expected_total in ((None, 2), ("1", 37), ("abc", 2), ("true", 2)):
            statements.clear()
            view = discovery_view(connection, "related", 999, mode)
            assert len(statements) == 4
            assert all(sql.lstrip().upper().startswith("SELECT") for sql in statements)
            assert view["total"] == expected_total
            assert view["counts"]["related"] == 2
            assert view["page"] == view["pages"] == (2 if mode == "1" else 1)
        for mode in ("", "&ignored=abc", "&ignored=0"):
            soup = BeautifulSoup(
                client.get("/discover?kind=related" + mode).text, "html.parser"
            )
            assert {a["href"] for a in soup.select(".notice-entry h3 a")} == {
                "/discover/" + nid for nid in visible
            }
            assert "顯示已忽略的 35 篇 ▸" in soup.get_text()
            assert soup.select_one('a[href="/discover?kind=related&ignored=1"]')
            assert [
                b.get_text(strip=True) for b in soup.select(".notice-entry .rule-split")
            ] == ["未找到對應異動", "已保存異動比對"]
        for page_number in (1, 2):
            soup = BeautifulSoup(
                client.get(f"/discover?kind=related&ignored=1&page={page_number}").text,
                "html.parser",
            )
            assert "共 37 篇（含已忽略 35 篇）" in soup.get_text()
            assert (
                soup.select_one('.notice-filters [aria-current="page"]').get_text(
                    strip=True
                )
                == "相關異動 2"
            )
            assert (
                "隱藏已忽略的公告 ▴"
                in soup.select('a[href="/discover?kind=related"]')[-1].get_text()
            )
            for link in soup.select('[aria-label="公告分頁"] a'):
                assert parse_qs(urlsplit(link["href"]).query)["ignored"] == ["1"]
            for card in soup.select(".notice-entry"):
                nid = card.select_one("h3 a")["href"].split("/")[-1]
                if nid in hidden:
                    index = hidden.index(nid)
                    assert card.select_one(".rule-split").get_text(strip=True) == (
                        "已忽略（商城／維護）" if index % 2 else "已忽略"
                    )
        all_ids = []
        for page_number in (1, 2):
            soup = BeautifulSoup(
                client.get(f"/discover?kind=all&ignored=1&page={page_number}").text,
                "html.parser",
            )
            assert (
                soup.select_one('a[href="/discover?kind=related"]').get_text(strip=True)
                == "相關異動 2"
            )
            for card in soup.select(".notice-entry"):
                nid = card.select_one("h3 a")["href"].split("/")[-1]
                all_ids.append(nid)
                if nid in hidden:
                    assert "已忽略" in card.select_one(".rule-split").get_text()
        assert set(hidden + visible) <= set(all_ids)
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)
    assert unmatched_view(connection) == unmatched_before
    assert [
        list(connection.execute(sa.select(table)).mappings())
        for table in m.metadata.sorted_tables
    ] == before
    assert http.calls == calls


@pytest.mark.database
@pytest.mark.parametrize("kind", ["version", "routine"])
def test_related_ignore_does_not_change_other_categories(queue_web, kind):
    from app.notice_jobs import discovery_view

    client, connection, *_ = queue_web
    saved_notice(connection, 200, ignored=True)
    expected = [
        saved_notice(connection, 300 + i, kind, ignored=True) for i in range(33)
    ]
    for page_number, ids in ((1, expected[:30]), (2, expected[30:])):
        ordinary = discovery_view(connection, kind, page_number)
        assert discovery_view(connection, kind, page_number, "1") == ordinary
        assert ordinary["counts"][kind] >= 33
        assert ordinary["pages"] == 2
        assert [
            row["id"] for row in ordinary["entries"] if row["id"] in expected
        ] == ids
        normal = client.get(f"/discover?kind={kind}&page={page_number}").text
        assert (
            client.get(f"/discover?kind={kind}&page={page_number}&ignored=1").text
            == normal
        )
        assert "顯示已忽略" not in normal


@pytest.mark.database
def test_related_without_ignored_has_no_toggle(queue_web):
    client, connection, *_ = queue_web
    for path in ("/discover?kind=related", "/discover?kind=related&ignored=1"):
        assert "隱藏已忽略" not in client.get(path).text
    saved_notice(connection, 0, ignored=False)
    assert "顯示已忽略" not in client.get("/discover?kind=related").text
