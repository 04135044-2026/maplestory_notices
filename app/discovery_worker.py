"""Drain durable notice jobs one at a time; no transaction spans HTTP."""

import logging
import threading
from contextlib import nullcontext
from datetime import UTC, datetime

import sqlalchemy as sa

from app import models as m
from app.discovery import capture_failure
from app.notice_jobs import DiscoveryBusy, batch_gate, process_batch, write_lock

logger = logging.getLogger(__name__)


class DiscoveryWorker:
    def __init__(
        self,
        engine,
        http,
        *,
        clock=None,
        transactions=None,
        gate=None,
        wait=None,
        autostart=True,
    ):
        self.engine, self.http = engine, http
        self.clock = clock or (lambda: datetime.now(UTC))
        self.transactions = transactions or engine.begin
        self.gate = gate or (lambda: batch_gate(engine))
        self.wait = wait
        self.autostart = autostart
        self.current = None
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = None
        self._failed_id = None
        self._failures = 0
        self._pending_failure = None

    def start(self):
        if not self.autostart or self._thread:
            return
        try:
            with self.engine.connect() as connection:
                if not sa.inspect(connection).has_table("notice_jobs"):
                    return
        except sa.exc.SQLAlchemyError:
            logger.warning("Discovery worker unavailable; database setup is required")
            return
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="notice-discovery"
        )
        self._thread.start()

    def enqueue(self):
        self._wake.set()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=1)

    def _loop(self):
        delay = 30
        while not self._stop.is_set():
            timeout = 5
            try:
                if self.run_once():
                    delay = 30
                    continue
                delay = 30
            except Exception:
                logger.exception("Notice processing unavailable; pending jobs retained")
                timeout = delay
                delay = min(delay * 2, 1800)
            self._wake.wait(timeout)
            self._wake.clear()

    def _mark_failed(self):
        job, failure = self._pending_failure
        # This transaction is independent of the rolled-back import transaction.
        with self.transactions() as connection:
            write_lock(connection)
            connection.execute(
                sa.update(m.notice_jobs)
                .where(
                    m.notice_jobs.c.notice_id == job["id"],
                    m.notice_jobs.c.state == "pending",
                    m.notice_jobs.c.queued_at == job["queued_at"],
                )
                .values(
                    state="failed",
                    saved=False,
                    updated_at=self.clock(),
                    attempts=m.notice_jobs.c.attempts + self._failures,
                    public_message="公告處理連續失敗，已暫停此篇，請重試或移除。",
                    error_type=failure["error_type"],
                    error_message=failure["error_message"],
                    traceback=failure["traceback"],
                )
            )
        self._pending_failure = None
        self._failed_id, self._failures = None, 0

    def run_once(self):
        if self._stop.is_set():
            return False
        try:
            with self.gate():
                # If even the recovery write fails, retry only that write, not HTTP.
                if self._pending_failure:
                    self._mark_failed()
                    return True
                try:
                    result = process_batch(
                        self.transactions,
                        self.http,
                        self.clock,
                        nullcontext,
                        limit=1,
                        on_current=lambda current: setattr(self, "current", current),
                        **({"wait": self.wait} if self.wait is not None else {}),
                    )
                except Exception as cause:
                    if self.current:
                        identity = (self.current["id"], self.current["queued_at"])
                        if self._failed_id != identity:
                            self._failed_id, self._failures = identity, 0
                        self._failures += 1
                        if self._failures >= 3:
                            self._pending_failure = (
                                dict(self.current),
                                capture_failure(cause),
                            )
                            self._mark_failed()
                    raise
                self._failed_id, self._failures = None, 0
                return bool(result["items"])
        except DiscoveryBusy:
            return False
        finally:
            self.current = None
