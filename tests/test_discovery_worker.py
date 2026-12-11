"""Durable background notice processing with fake HTTP and isolated transactions."""

from contextlib import contextmanager
from threading import Event, Thread
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_notice_jobs import ListHTTP, event_row
from test_official_http import reply
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.db import Database
from app.discover_routes import discover_gate, discover_transactions
from app.discovery_worker import DiscoveryWorker
from app.main import create_app, search_connection
from app.notice_jobs import batch_gate, discovery_progress
from app.periods import FIXED_NOW


@pytest.fixture
def background(summary_db, settings, monkeypatch):
    conn, *_ = summary_db
    active = []

    @contextmanager
    def transactions():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    http = ListHTTP([event_row(i) for i in range(1, 8)])

    def outside():
        assert not active, "No transaction may span HTTP"

    http.before_request = outside

    def gate():
        return batch_gate(conn.engine)

    worker = DiscoveryWorker(
        conn.engine,
        http,
        clock=lambda: FIXED_NOW,
        transactions=transactions,
        gate=gate,
        wait=lambda _: None,
        autostart=False,
    )
    import app.notice_jobs as jobs

    monkeypatch.setattr(jobs, "database_tracking", lambda *a: ({}, {}))
    app = create_app(
        settings,
        database=Database(),
        clock=lambda: FIXED_NOW,
        official_http=http,
        discovery_worker=worker,
    )
    app.dependency_overrides[search_connection] = lambda: conn
    app.dependency_overrides[discover_transactions] = lambda: transactions
    app.dependency_overrides[discover_gate] = lambda: gate
    with TestClient(app) as client:
        yield SimpleNamespace(
            conn=conn,
            client=client,
            http=http,
            worker=worker,
            app=app,
            transactions=transactions,
            gate=gate,
        )


def submit(b):
    return b.client.post(
        "/discover/check", data={"action": "check"}, follow_redirects=False
    )


def test_check_returns_before_fetching_sources_and_background_drains_without_polling(
    background,
):
    b = background
    assert submit(b).status_code == 303
    assert (
        len(b.http.calls) == 2
        and b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports)) == 0
    )
    status = b.client.get("/discover/status.json")
    assert status.json()["total"] == 7 and status.json()["processed"] == 0
    assert status.headers["cache-control"] == "no-store"
    soup = BeautifulSoup(b.client.get("/discover").text, "html.parser")
    assert soup.select_one('form[action="/discover/check"] button[disabled]')
    assert soup.select_one('meta[http-equiv="refresh"]')
    assert soup.select_one('progress[max="7"][value="0"]')
    assert not soup.select(
        '#process-all,#stop-processing,form[action="/discover/continue"]'
    )
    done = Event()

    def work():
        try:
            while b.worker.run_once():
                pass
        finally:
            done.set()

    thread = Thread(target=work)
    thread.start()
    assert done.wait(15)
    thread.join()
    data = b.client.get("/discover/status.json").json()
    assert (
        not data["active"]
        and data["processed"] == data["total"] == 7
        and len(data["recent"]) == 7
    )
    assert b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports)) == 7
    assert not BeautifulSoup(b.client.get("/discover").text, "html.parser").select(
        'meta[http-equiv="refresh"]'
    )


def test_restart_resumes_pending_and_gate_prevents_a_second_processor(background):
    b = background
    submit(b)
    assert b.worker.run_once()
    assert b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports)) == 1
    replacement = DiscoveryWorker(
        b.conn.engine,
        b.http,
        clock=lambda: FIXED_NOW,
        transactions=b.transactions,
        gate=b.gate,
        wait=lambda _: None,
        autostart=False,
    )
    with batch_gate(b.conn.engine):
        assert replacement.run_once() is False
        assert (
            b.client.post(
                "/discover", data={"url": event_row(1)["urlLink"]}
            ).status_code
            == 409
        )
    assert replacement.run_once()
    assert b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports)) == 2


def test_retry_once_and_failure_api_contains_no_error_details(background):
    b = background
    b.http.candidates = [event_row(1), event_row(2)]
    b.http.responses[event_row(1)["urlLink"]] = [
        reply("unavailable", 503),
        reply("<p>Recovered source</p>"),
    ]
    b.http.responses[event_row(2)["urlLink"]] = [TimeoutError("private-error-detail")]
    submit(b)
    assert b.worker.run_once() and b.worker.run_once()
    data = b.client.get("/discover/status.json").json()
    assert data["failed"] == 1 and not data["active"]
    assert "private-error-detail" not in str(data)
    assert b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports)) == 3
    assert "失敗（1）" in b.client.get("/discover").text


def test_current_title_busy_requests_and_read_only_protection(background):
    b = background
    submit(b)
    b.http.started, b.http.release = Event(), Event()
    thread = Thread(target=b.worker.run_once)
    thread.start()
    try:
        assert b.http.started.wait(10)
        data = b.client.get("/discover/status.json").json()
        assert data["current_title"] == "活動 1"
        assert submit(b).status_code == 409
    finally:
        b.http.release.set()
        thread.join(10)
    b.app.state.read_only = True
    assert b.client.get("/discover/status.json").status_code == 404
    assert b.client.post("/discover/check", data={"action": "check"}).status_code == 404
    assert b.client.get("/discover.js").status_code == 404


def test_recent_results_cap_and_jobs_from_older_runs_remain_in_progress_scope(
    background,
):
    b = background
    b.http.candidates = [event_row(i) for i in range(1, 13)]
    submit(b)
    while b.worker.run_once():
        pass
    data = discovery_progress(b.conn)
    assert data["processed"] == 12 and len(data["recent"]) == 10
    assert [r["id"] for r in data["recent"]] == sorted(
        [r["id"] for r in data["recent"]], reverse=True
    )


def test_import_and_job_completion_rollback_together(background, monkeypatch):
    b = background
    submit(b)
    from app import discovery

    original = discovery.record_import

    def record(*a, **kw):
        original(*a, **kw)
        raise RuntimeError("forced rollback")

    monkeypatch.setattr(discovery, "record_import", record)
    with pytest.raises(RuntimeError, match="forced rollback"):
        b.worker.run_once()
    assert b.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_imports)) == 0
    assert set(b.conn.scalars(sa.select(m.notice_jobs.c.state))) == {"pending"}


@pytest.mark.parametrize("fetch_fails", [False, True])
def test_persistent_import_errors_back_off_fail_job_and_continue(
    background, monkeypatch, fetch_fails
):
    b = background
    b.http.candidates = [event_row(1), event_row(2)]
    submit(b)
    from app import discovery

    broken_url = event_row(1)["urlLink"]
    if fetch_fails:
        b.http.responses[broken_url] = [TimeoutError("private-fetch-error")] * 5
    original = discovery.record_import

    def record(connection, url, *args, **kwargs):
        if url == broken_url:
            raise RuntimeError("private-persistence-error")
        return original(connection, url, *args, **kwargs)

    monkeypatch.setattr(discovery, "record_import", record)
    delays = []

    def wait(seconds):
        delays.append(seconds)
        if len(delays) == 4:
            b.worker._stop.set()

    monkeypatch.setattr(b.worker._wake, "wait", wait)
    b.worker._loop()
    assert sum(url == broken_url for _, url, _ in b.http.calls) == 3
    assert delays == [30, 60, 120, 5]
    jobs = list(b.conn.execute(sa.select(m.notice_jobs)).mappings())
    failed = next(j for j in jobs if j["state"] == "failed")
    assert failed["attempts"] == 3
    assert "private-" not in failed["public_message"]
    assert any(j["state"] == "done" for j in jobs)
    page = BeautifulSoup(b.client.get("/discover").text, "html.parser")
    assert page.select_one(".notice-failure form[action$='/retry']")
    assert page.select_one(".notice-failure form[action$='/removed']")
    assert "。 · 嘗試" not in page.select_one(".notice-failure").get_text()


def test_recovery_write_failure_does_not_fetch_the_source_again(
    background, monkeypatch
):
    b = background
    b.http.candidates = [event_row(1), event_row(2)]
    submit(b)
    from app import discovery

    original = discovery.record_import
    broken_url = event_row(1)["urlLink"]

    def record(connection, url, *args, **kwargs):
        if url == broken_url:
            raise RuntimeError("broken import")
        return original(connection, url, *args, **kwargs)

    monkeypatch.setattr(discovery, "record_import", record)
    mark_failed = b.worker._mark_failed
    recovery_attempts = []

    def recover():
        recovery_attempts.append(True)
        if len(recovery_attempts) <= 2:
            raise RuntimeError("database unavailable during recovery")
        mark_failed()

    monkeypatch.setattr(b.worker, "_mark_failed", recover)
    for _ in range(4):
        with pytest.raises(RuntimeError):
            b.worker.run_once()
    assert b.worker.run_once()
    assert len(recovery_attempts) == 3
    assert sum(url == broken_url for _, url, _ in b.http.calls) == 3
    assert b.worker.run_once()
    assert sorted(b.conn.scalars(sa.select(m.notice_jobs.c.state))) == [
        "done",
        "failed",
    ]


def test_worker_backoff_is_capped_and_enqueue_wakes_it(monkeypatch):
    worker = DiscoveryWorker(SimpleNamespace(begin=lambda: None), None, autostart=False)
    delays = []

    def broken():
        raise RuntimeError("database unavailable before selecting a job")

    def wait(seconds):
        delays.append(seconds)
        worker.enqueue()
        assert worker._wake.is_set()
        if len(delays) == 9:
            worker._stop.set()
        return worker._wake.is_set()

    monkeypatch.setattr(worker, "run_once", broken)
    monkeypatch.setattr(worker._wake, "wait", wait)
    worker._loop()
    assert delays == [30, 60, 120, 240, 480, 960, 1800, 1800, 1800]


def test_gate_busy_does_not_count_as_an_import_failure(background):
    b = background
    submit(b)
    with b.gate():
        assert b.worker.run_once() is False
    assert b.worker._failures == 0
    assert b.worker.run_once()


def test_pending_from_previous_run_remains_counted_after_it_completes(background):
    b = background
    submit(b)
    b.http.candidates = [event_row(8)]
    submit(b)
    assert discovery_progress(b.conn)["total"] == 8
    assert b.worker.run_once()
    data = discovery_progress(b.conn)
    assert data["total"] == 8 and data["processed"] == 1


@pytest.mark.parametrize("read_only", [False, True])
def test_worker_lifecycle_respects_read_only_mode(settings, read_only):
    events = []
    worker = SimpleNamespace(
        start=lambda: events.append("start"),
        close=lambda: events.append("close"),
        current=None,
    )
    app = create_app(
        settings.model_copy(update={"maple_py_read_only": read_only}),
        database=Database(),
        discovery_worker=worker,
    )
    with TestClient(app):
        assert events == ([] if read_only else ["start"])
    assert events == (["close"] if read_only else ["start", "close"])


@pytest.mark.parametrize("has_run", [False, True])
@pytest.mark.parametrize("selected_count", [0, 3])
def test_legacy_template_context_still_works_before_worker_deployment(
    has_run, selected_count
):
    from app.discovery import OUTCOMES, category
    from app.main import templates
    from app.notice_list import discovery_window

    run = (
        dict(
            pages=1,
            error_type=None,
            checked_at=FIXED_NOW,
            candidate_count=3,
            changed_count=0,
            saved_count=0,
            selected_count=selected_count,
        )
        if has_run
        else None
    )
    html = templates.get_template("discover.html").render(
        read_only=False,
        window=discovery_window(FIXED_NOW),
        run=run,
        pending_count=3,
        failures=[],
        entries=[],
        counts={},
        kind="version",
        page=1,
        pages=1,
        navigation_candidates=[],
        navigation_skipped=[],
        category=category,
        outcomes=OUTCOMES,
    )
    soup = BeautifulSoup(html, "html.parser")
    assert soup.select_one('form[action="/discover/continue"]')
    assert not soup.select_one("#discovery-progress")
    assert not soup.select_one('meta[http-equiv="refresh"]')
    if has_run:
        expected = (
            "沒有需要處理的公告：沒有新公告，追蹤中的公告 6 小時內都檢查過。"
            if selected_count == 0
            else "排入 3 篇處理。"
        )
        assert expected in soup.get_text()
        assert "6 小時內成功檢查過的已略過" not in soup.get_text()
