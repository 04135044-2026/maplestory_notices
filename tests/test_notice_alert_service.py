"""Background lifecycle and notification UI: maple_test, fake HTTP, no models."""

import json
from datetime import timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from test_discord_webhook import WEBHOOK
from test_notice_alerts import core as core
from test_notice_list import page, row
from test_official_http import FakeHTTP, bulletin, reply
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import notice_alert_service as service
from app.config import Settings
from app.db import Database
from app.main import create_app, search_connection
from maintenance.cleanup_issue45_fake_calls import snapshot


@pytest.fixture
def runner(core, settings):
    configured = settings.model_copy(update={"discord_webhook_url": SecretStr(WEBHOOK)})
    return service.NoticeAlerts(
        core.conn.engine,
        configured,
        FakeHTTP(),
        discord_http=core.discord,
        transactions=core.transactions,
        clock=lambda: core.tick[0],
        autostart=False,
    )


@pytest.mark.parametrize("condition", ["read_only", "no_webhook", "no_tables"])
def test_disabled_conditions_do_not_start_or_fetch(core, runner, condition):
    if condition == "read_only":
        runner.settings.maple_py_read_only = True
    elif condition == "no_webhook":
        runner.sender = None
    else:
        command.downgrade(core.config, "0020_qa_scope_and_progress")
    runner.start()
    view = runner.view(core.conn)
    assert not view["enabled"] and view["reason"] and runner.thread is None
    assert not runner.official_http.calls and not core.discord.calls
    assert runner.next_check_at is None


def test_loop_checks_immediately_and_keeps_scheduling_after_failure(
    core, runner, caplog
):
    runner.official_http.responses.extend(
        [RuntimeError("fail " + WEBHOOK), bulletin()[0], page([])]
    )
    waits = []

    class Stop:
        def is_set(self):
            return False

        def wait(self, seconds):
            waits.append(seconds)
            if len(waits) == 2:
                return True
            core.tick[0] += timedelta(seconds=seconds)
            return False

    runner.stop_event = Stop()
    runner._loop()
    assert waits == [1800, 1800] and len(runner.official_http.calls) == 3
    assert runner.next_check_at == core.tick[0] + timedelta(minutes=30)
    assert runner.last_error is None
    assert (
        core.conn.scalar(sa.select(m.notice_alert_state.c.initialized_at))
        == core.tick[0]
    )
    assert WEBHOOK not in caplog.text and not core.discord.calls


def test_unexpected_check_error_is_masked_and_next_check_remains_scheduled(
    core, runner, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError(WEBHOOK)

    monkeypatch.setattr(service, "check_once", broken)
    result = runner.run_once()
    assert WEBHOOK not in result["error"] and result["error"]
    assert runner.next_check_at == core.tick[0] + timedelta(minutes=30)


def test_startup_failure_does_not_stop_app(core, runner, monkeypatch, caplog):
    def broken(_):
        raise RuntimeError(WEBHOOK)

    monkeypatch.setattr(service, "available", broken)
    runner.start()
    assert runner.start_error and runner.thread is None and runner.next_check_at is None
    assert WEBHOOK not in caplog.text


def test_start_creates_only_one_background_thread_and_close_cancels(
    core, runner, monkeypatch
):
    calls = []

    class Thread:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def start(self):
            calls.append("start")

        def join(self, **kwargs):
            calls.append("join")

    monkeypatch.setattr(service.threading, "Thread", Thread)
    runner.autostart = True
    runner.start()
    runner.start()
    assert calls.count("start") == 1 and callable(calls[0]["target"])
    runner.close()
    assert (
        runner.stop_event.is_set()
        and calls[-1] == "join"
        and runner.next_check_at is None
    )


def test_shutdown_cancels_before_send_and_keeps_pending_for_restart(core, runner):
    core.run()
    runner.official_http.responses.extend(
        [bulletin()[0], page([row(1, title="臨時維護")]), *bulletin()]
    )

    def after_detail():
        if len(runner.official_http.calls) == 3:
            runner.stop_event.set()

    runner.official_http.before_request = after_detail
    result = runner.run_once()
    assert result["cancelled"] and not core.discord.calls
    assert core.conn.scalar(sa.select(m.notice_alerts.c.state)) == "pending"


def client_app(core, runner):
    app = create_app(
        runner.settings,
        database=Database(),
        clock=lambda: core.tick[0],
        notice_alerts=runner,
    )
    app.dependency_overrides[search_connection] = lambda: core.conn
    return app


def test_successful_partial_list_clears_previous_error_from_notice_page(core, runner):
    core.run()
    bad = dict(row(20), urlLink="https://example.invalid/promo")
    runner.official_http.responses.extend([bulletin()[0], page([bad])])
    assert runner.run_once()["error"]
    assert runner.last_error
    with TestClient(client_app(core, runner)) as client:
        assert "官網公告列表連結格式已變更。" in client.get("/discover").text
        runner.official_http.responses.extend([bulletin()[0], page([bad, row(21)])])
        assert not runner.run_once()["error"]
        assert runner.last_error is None
        assert core.conn.scalar(sa.select(m.notice_alert_state.c.last_error)) is None
        assert "官網公告列表連結格式已變更。" not in client.get("/discover").text
    assert not core.discord.calls


def test_notice_page_status_recent_ten_and_successful_test_without_baseline_write(
    core, runner
):
    core.run([row(n, title=f"維護公告 {n} <img>") for n in range(12)])
    core.conn.execute(m.notice_alerts.update().values(state="sent"))
    app = client_app(core, runner)
    with TestClient(app) as client:
        before = snapshot(core.conn, core.schema)
        response = client.get("/discover")
        soup = BeautifulSoup(response.text, "html.parser")
        panel = soup.select_one(".notice-alerts")
        assert "已啟用" in panel.get_text() and "每 30 分鐘" in panel.get_text()
        assert len(panel.select(".notice-alert-row")) == 10 and not panel.select("img")
        assert panel.select_one("form")["method"] == "post"
        assert not panel.select_one("button").has_attr("disabled")
        assert (
            WEBHOOK not in response.text and "synthetic-fake-token" not in response.text
        )
        core.discord.responses.append(reply(b"", 204))
        result = client.post(
            "/discover/alerts/test", data={"action": "test"}, follow_redirects=False
        )
        assert result.status_code == 303
        assert "測試訊息已傳送" in client.get(result.headers["location"]).text
        assert (
            json.loads(core.discord.calls[0][2]["data"])["content"]
            == "🧪 測試訊息：Discord 通知設定成功"
        )
        assert snapshot(core.conn, core.schema) == before
    assert runner.stop_event.is_set()


@pytest.mark.parametrize("state", ["pending", "sent", "failed"])
def test_recent_notifications_exclude_newer_skipped_rows_before_limit(
    core, runner, state
):
    core.run([row(n, title=f"公告 {n}") for n in range(11)])
    core.conn.execute(
        m.notice_alerts.update()
        .where(m.notice_alerts.c.url.endswith("bid=0"))
        .values(
            state=state,
            current_title="應顯示的通知",
            last_error="官網回應 HTTP 503。"
            if state == "sent"
            else "Discord 回應 HTTP 403。",
            first_seen_at=core.tick[0] - timedelta(days=2),
        )
    )
    with TestClient(client_app(core, runner)) as client:
        panel = BeautifulSoup(client.get("/discover").text, "html.parser").select_one(
            ".notice-alerts"
        )
        rows = panel.select(".notice-alert-row")
        assert len(rows) == 1 and rows[0].a.get_text() == "應顯示的通知"
        assert rows[0].select_one(".state-badge").get_text() == service.LABELS[state]
        explanation = rows[0].select_one(".notice-alert-error").get_text()
        assert "HTTP" not in str(rows[0])
        if state == "sent":
            assert "已送出" in explanation and "公告內文" in explanation
            assert "未送達" not in explanation and "重試" not in explanation
            assert "服務暫時無法回應" in explanation
        else:
            assert "服務未允許存取" in explanation
            assert ("系統會自動重試" in explanation) == (state == "pending")
            assert ("請檢查通知設定" in explanation) == (state == "failed")
        assert (
            core.conn.scalar(
                sa.select(sa.func.count())
                .select_from(m.notice_alerts)
                .where(m.notice_alerts.c.state == "skipped")
            )
            == 10
        )
        core.conn.execute(m.notice_alerts.update().values(state="skipped"))
        panel = BeautifulSoup(client.get("/discover").text, "html.parser").select_one(
            ".notice-alerts"
        )
        assert (
            not panel.select(".notice-alert-row")
            and "尚無通知紀錄。" in panel.get_text()
        )


def test_test_notification_does_not_initialize_first_check(core, runner):
    with TestClient(client_app(core, runner)) as client:
        core.discord.responses.append(reply(b"", 204))
        assert (
            client.post("/discover/alerts/test", data={"action": "test"}).status_code
            == 200
        )
        assert (
            core.conn.scalar(
                sa.select(sa.func.count()).select_from(m.notice_alert_state)
            )
            == 0
        )
        assert (
            core.conn.scalar(sa.select(sa.func.count()).select_from(m.notice_alerts))
            == 0
        )


def test_post_permissions_and_disabled_webhook_prevent_http(core, runner):
    app = client_app(core, runner)
    with TestClient(app) as client:
        assert (
            client.post(
                "/discover/alerts/test",
                data={"action": "test"},
                headers={"sec-fetch-site": "cross-site"},
            ).status_code
            == 403
        )
        assert (
            client.post("/discover/alerts/test", data={"action": "bad"}).status_code
            == 422
        )
        runner.sender = None
        assert (
            client.post("/discover/alerts/test", data={"action": "test"}).status_code
            == 409
        )
        panel = BeautifulSoup(client.get("/discover").text, "html.parser").select_one(
            ".notice-alerts"
        )
        assert "尚未設定 Discord Webhook" in panel.get_text() and panel.button.has_attr(
            "disabled"
        )
        app.state.read_only = True
        assert client.get("/discover").status_code == 404
        assert (
            client.post("/discover/alerts/test", data={"action": "test"}).status_code
            == 404
        )
        assert not core.discord.calls


def test_test_message_429_sets_deadline_without_initializing(core, runner):
    with TestClient(client_app(core, runner)) as client:
        core.discord.responses.append(reply('{"retry_after":1800}', 429))
        assert (
            client.post("/discover/alerts/test", data={"action": "test"}).status_code
            == 429
        )
        assert (
            client.post("/discover/alerts/test", data={"action": "test"}).status_code
            == 429
        )
        assert len(core.discord.calls) == 1
        state = core.conn.execute(sa.select(m.notice_alert_state)).mappings().one()
        assert state["initialized_at"] is None
        assert state["retry_until"] == core.tick[0] + timedelta(minutes=30)


def test_test_error_never_exposes_webhook(core, runner, caplog):
    with TestClient(client_app(core, runner)) as client:
        core.discord.responses.append(RuntimeError(WEBHOOK))
        response = client.post("/discover/alerts/test", data={"action": "test"})
        assert (
            response.status_code == 502 and WEBHOOK not in response.text + caplog.text
        )


def test_interval_defaults_and_minimum(settings):
    assert settings.notice_alert_interval_minutes == 30
    assert (
        Settings(
            _env_file=None, maple_py_database_url=None, notice_alert_interval_minutes=10
        ).notice_alert_interval_minutes
        == 10
    )
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None, maple_py_database_url=None, notice_alert_interval_minutes=9
        )
