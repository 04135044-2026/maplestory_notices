"""Lifecycle-managed, cancellable alert checks and private notification status."""

import logging
import threading
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from fastapi import HTTPException

from app import models as m
from app.discord_webhook import DiscordWebhook, RateLimited
from app.error_redaction import redact_error_message
from app.notice_alerts import alert_gate, available, check_once, set_state
from app.official_http import ORIGIN
from app.periods import TAIPEI

logger = logging.getLogger(__name__)
LABELS = {"skipped": "略過", "pending": "待發送", "sent": "已發送", "failed": "失敗"}


class NoticeAlerts:
    def __init__(
        self,
        engine,
        settings,
        official_http,
        *,
        discord_http=None,
        clock=lambda: datetime.now(UTC),
        transactions=None,
        gate=None,
        autostart=True,
    ):
        self.engine, self.settings, self.official_http = engine, settings, official_http
        self.clock = clock
        self.transactions = transactions or (
            engine.begin if engine is not None else None
        )
        self.gate = gate or (lambda: alert_gate(engine))
        self.sender = (
            DiscordWebhook(
                settings.discord_webhook_url.get_secret_value(), discord_http
            )
            if settings.discord_webhook_url
            else None
        )
        self.interval = timedelta(minutes=settings.notice_alert_interval_minutes)
        self.autostart = autostart
        self.stop_event = threading.Event()
        self.thread = None
        self.next_check_at = self.last_check_at = self.last_error = None
        self.start_error = None

    def reason(self, connection=None):
        if self.settings.maple_py_read_only:
            return "唯讀模式不啟用通知。"
        if self.sender is None:
            return "尚未設定 Discord Webhook。"
        if self.transactions is None:
            return "尚未設定通知資料庫。"
        if connection is not None and not available(connection):
            return "通知尚未啟用，請先升級至 0021_notice_alerts。"
        return self.start_error

    def start(self):
        if self.thread is not None or self.reason():
            return
        try:
            with self.transactions() as connection:
                if self.reason(connection):
                    return
            self.next_check_at = self.clock()
            if self.autostart:
                self.thread = threading.Thread(
                    target=self._loop, name="notice-alerts", daemon=True
                )
                self.thread.start()
        except Exception as error:
            self.start_error = "通知背景服務未啟動，請檢查資料庫後重新啟動網站。"
            logger.warning("Notice alert startup failed: %s", self.safe(error))

    def safe(self, value):
        return redact_error_message(
            value, getattr(self.sender, "redaction_secrets", ())
        )

    def run_once(self):
        try:
            result = check_once(
                self.transactions,
                self.official_http,
                self.sender,
                gate=self.gate,
                apply=True,
                clock=self.clock,
                cancelled=self.stop_event.is_set,
            )
            self.last_error = result.get("error")
            if not result.get("busy") and not result.get("cancelled"):
                self.last_check_at = self.clock()
            return result
        except Exception as error:
            self.last_error = self.safe(error)
            logger.warning("Notice alert background check failed: %s", self.last_error)
            return {"error": self.last_error}
        finally:
            self.next_check_at = self.clock() + self.interval

    def _loop(self):
        while not self.stop_event.is_set():
            self.run_once()
            if self.stop_event.wait(self.interval.total_seconds()):
                break

    def close(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=30)
        self.next_check_at = None

    def view(self, connection):
        ready = connection is not None and available(connection)
        reason = self.reason(connection)
        if not ready and not reason:
            reason = "通知尚未啟用，請先升級至 0021_notice_alerts。"
        state, records = {}, []
        if ready:
            state = dict(
                connection.execute(
                    sa.select(m.notice_alert_state).where(
                        m.notice_alert_state.c.id == 1
                    )
                )
                .mappings()
                .first()
                or {}
            )
            records = [
                dict(r)
                for r in connection.execute(
                    sa.select(m.notice_alerts)
                    .order_by(
                        sa.func.coalesce(
                            m.notice_alerts.c.last_sent_at,
                            m.notice_alerts.c.first_seen_at,
                        ).desc(),
                        m.notice_alerts.c.url,
                    )
                    .limit(10)
                ).mappings()
            ]
            for row in records:
                row["current_title"] = self.safe(row["current_title"])
                row["last_error"] = (
                    self.safe(row["last_error"]) if row["last_error"] else None
                )
        return {
            "enabled": reason is None and ready,
            "reason": reason,
            "interval_minutes": self.settings.notice_alert_interval_minutes,
            "last_check_at": state.get("last_checked_at") or self.last_check_at,
            "next_check_at": self.next_check_at if reason is None else None,
            "last_error": self.safe(state.get("last_error") or self.last_error)
            if state.get("last_error") or self.last_error
            else None,
            "records": records,
            "labels": LABELS,
        }

    def send_test(self):
        if self.reason():
            raise HTTPException(409, self.reason())
        with self.gate() as acquired:
            if not acquired:
                raise HTTPException(409, "通知正在檢查中，請稍後再試。")
            with self.transactions() as connection:
                if reason := self.reason(connection):
                    raise HTTPException(409, reason)
                state = (
                    connection.execute(sa.select(m.notice_alert_state))
                    .mappings()
                    .first()
                )
                if (
                    state
                    and state["retry_until"]
                    and state["retry_until"] > self.clock()
                ):
                    raise HTTPException(429, "Discord 暫時限速，請稍後再試。")
            try:
                self.sender.send(
                    title="Discord 通知測試",
                    times=[],
                    published_date=self.clock().astimezone(TAIPEI).date(),
                    url=ORIGIN + "/main",
                    is_update=False,
                )
            except Exception as error:
                logger.warning("Notice alert test failed: %s", self.safe(error))
                if isinstance(error, RateLimited):
                    try:
                        until = self.clock() + timedelta(seconds=error.retry_after)
                    except OverflowError:
                        until = datetime.max.replace(tzinfo=UTC)
                    with self.transactions() as connection:
                        set_state(connection, retry_until=until)
                    raise HTTPException(429, "Discord 暫時限速，請稍後再試。") from None
                raise HTTPException(502, "測試訊息發送失敗，請稍後再試。") from None
