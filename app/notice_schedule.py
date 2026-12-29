"""Daily Taipei notice checks using durable discovery history and the shared gate."""

import logging
import threading
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from app import models as m
from app.admin_failures import service_reason
from app.notice_jobs import ERROR_FIELDS, DiscoveryBusy, batch_gate, check_notices

logger = logging.getLogger(__name__)
TAIPEI = ZoneInfo("Asia/Taipei")
RETRY_DELAY = timedelta(minutes=30)
STARTUP_DELAY = timedelta(minutes=5)


class ScheduleStopped(Exception):
    pass


class ScheduledHTTP:
    """Stop between bounded HTTP requests without changing the import operation."""

    def __init__(self, http, stop_event):
        self.http, self.stop_event = http, stop_event

    def request(self, *args, **kwargs):
        if self.stop_event.is_set():
            raise ScheduleStopped()
        result = self.http.request(*args, **kwargs)
        if self.stop_event.is_set():
            raise ScheduleStopped()
        return result


def latest_slot(now, check_time):
    """Return the latest elapsed daily checkpoint, including today at equality."""
    local = now.astimezone(TAIPEI)
    slot = datetime.combine(local.date(), time.fromisoformat(check_time), TAIPEI)
    return slot if local >= slot else slot - timedelta(days=1)


def check_due(now, check_time, runs):
    """Pure due decision; navigation imports (zero pages, no error) never count."""
    if not check_time:
        return False
    slot = latest_slot(now, check_time)
    recent = [r for r in runs if slot <= r["checked_at"] <= now]
    failures = [r for r in recent if any(r.get(k) for k in ERROR_FIELDS)]
    if any(r["pages"] > 0 and not any(r.get(k) for k in ERROR_FIELDS) for r in recent):
        return False
    return len(failures) < 3 and (
        not failures or now >= max(r["checked_at"] for r in failures) + RETRY_DELAY
    )


class NoticeSchedule:
    def __init__(
        self,
        engine,
        http,
        worker,
        *,
        check_time="",
        read_only=False,
        recheck_hours=6,
        clock=None,
        transactions=None,
        gate=None,
        autostart=True,
    ):
        self.engine, self.http, self.worker = engine, http, worker
        self.check_time, self.read_only = check_time, read_only
        self.recheck_hours = recheck_hours
        self.clock = clock or (lambda: datetime.now(UTC))
        self.transactions = transactions or (
            engine.begin if engine is not None else None
        )
        self.gate = gate or (lambda: batch_gate(engine))
        self.autostart = autostart
        self.stop_event = threading.Event()
        self.thread = None
        self.ready_at = None
        self.retry_at = None
        self.start_error = None
        self.last_error = None

    def start(self):
        if self.thread or not self.check_time or self.read_only or self.engine is None:
            return
        try:
            with self.engine.connect() as connection:
                # Do not start imports against a partially upgraded schema.
                schema = (
                    connection.get_execution_options()
                    .get("schema_translate_map", {})
                    .get(None)
                )
                columns = sa.inspect(connection).get_multi_columns(schema=schema)
                for table in m.metadata.tables.values():
                    actual = {c["name"] for c in columns.get((schema, table.name), [])}
                    if not set(table.c.keys()) <= actual:
                        self.start_error = (
                            "資料表尚未升級，請先完成資料庫升級後重新啟動網站。"
                        )
                        logger.warning(
                            "Daily notice check disabled; database upgrade required"
                        )
                        return
        except Exception:
            self.start_error = (
                "資料庫暫時無法使用，背景檢查未啟動，請恢復連線後重新啟動網站。"
            )
            logger.exception("Daily notice check unavailable at startup")
            return
        self.ready_at = self.clock() + STARTUP_DELAY
        self.start_error = None
        if self.autostart:
            self.thread = threading.Thread(
                target=self._loop, name="notice-schedule", daemon=True
            )
            self.thread.start()

    @contextmanager
    def checked_transaction(self):
        # An in-flight HTTP response may return after close(); do not commit it.
        if self.stop_event.is_set():
            raise ScheduleStopped()
        with self.transactions() as connection:
            yield connection
            if self.stop_event.is_set():
                raise ScheduleStopped()

    def run_once(self):
        now = self.clock()
        if (
            self.stop_event.is_set()
            or self.read_only
            or not self.check_time
            or self.ready_at is None
            or now < self.ready_at
            or (self.retry_at is not None and now < self.retry_at)
        ):
            return False
        try:
            # Read history while holding the same lock as manual checks and imports.
            # Recheck after acquisition so two site processes cannot both check.
            with self.gate():
                with self.transactions() as connection:
                    runs = list(
                        connection.execute(
                            sa.select(m.discovery_runs).where(
                                m.discovery_runs.c.checked_at
                                >= latest_slot(now, self.check_time),
                                m.discovery_runs.c.checked_at <= now,
                            )
                        ).mappings()
                    )
                if (
                    not check_due(now, self.check_time, runs)
                    or self.stop_event.is_set()
                ):
                    return False
                check_notices(
                    self.checked_transaction,
                    ScheduledHTTP(self.http, self.stop_event),
                    self.clock,
                    nullcontext,
                    recheck_hours=self.recheck_hours,
                )
                self.last_error = None
                self.retry_at = None
            if self.worker:
                self.worker.enqueue()
            return True
        except (DiscoveryBusy, ScheduleStopped):
            return False
        except Exception:
            # Covers failures that could not even save a discovery_runs record.
            self.retry_at = self.clock() + RETRY_DELAY
            self.last_error = "背景檢查未完成，將在至少 30 分鐘後重試。"
            logger.exception("Daily notice check failed; retry delayed for 30 minutes")
            return False

    def _loop(self):
        while not self.stop_event.is_set():
            self.run_once()
            self.stop_event.wait(5)

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=1)

    def view(self, connection, now=None):
        """Read-only display; never start work while rendering a page."""
        now = now or self.clock()
        runs = (
            list(
                connection.execute(
                    sa.select(m.discovery_runs).where(
                        m.discovery_runs.c.checked_at <= now
                    )
                ).mappings()
            )
            if connection is not None
            else []
        )
        success = [
            r for r in runs if r["pages"] > 0 and not any(r[k] for k in ERROR_FIELDS)
        ]
        reason = (
            "唯讀模式不啟用自動檢查。"
            if self.read_only
            else "尚未設定每日檢查時間。"
            if not self.check_time
            else "尚未設定公告資料庫。"
            if self.engine is None
            else self.start_error
            or ("背景檢查尚未啟動。" if self.ready_at is None else None)
        )
        enabled = reason is None and not self.stop_event.is_set()
        next_at, failure = None, self.last_error
        failure_reason = "背景檢查中斷，至少 30 分鐘後再試" if failure else None
        failed_at = now
        if self.check_time:
            slot = latest_slot(now, self.check_time)
            recent = [r for r in runs if r["checked_at"] >= slot]
            errors = [r for r in recent if any(r[k] for k in ERROR_FIELDS)]
            if errors and not any(r["checked_at"] >= slot for r in success):
                latest_error = max(errors, key=lambda r: r["checked_at"])
                failed_at = latest_error["checked_at"]
                if not failure:
                    failure_reason = service_reason(
                        latest_error["error_message"], latest_error["error_type"]
                    )
                failure = (
                    failure
                    or latest_error.get("public_message")
                    or "官網列表檢查未完成。"
                )
                if len(errors) >= 3:
                    failure += "本次已嘗試 3 次，等下一個每日檢查時點。"
            if enabled:
                if any(r["checked_at"] >= slot for r in success) or len(errors) >= 3:
                    next_at = slot + timedelta(days=1)
                else:
                    next_at = max(
                        [now, slot] + [r["checked_at"] + RETRY_DELAY for r in errors]
                    )
                next_at = max(
                    t for t in (next_at, self.ready_at, self.retry_at) if t is not None
                )
        return dict(
            enabled=enabled,
            check_time=self.check_time,
            reason=reason,
            last_success=max((r["checked_at"] for r in success), default=None),
            next_check_at=next_at,
            failure=failure,
            failure_reason=failure_reason,
            failed_at=failed_at,
        )
