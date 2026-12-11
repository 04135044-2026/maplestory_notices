"""Drain durable notice jobs one at a time; no transaction spans HTTP."""

import logging
import threading
from datetime import UTC, datetime

import sqlalchemy as sa

from app.notice_jobs import DiscoveryBusy, batch_gate, process_batch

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
        while not self._stop.is_set():
            try:
                if self.run_once():
                    continue
            except Exception:
                logger.exception("Notice processing unavailable; pending jobs retained")
            self._wake.wait(1)
            self._wake.clear()

    def run_once(self):
        if self._stop.is_set():
            return False
        try:
            result = process_batch(
                self.transactions,
                self.http,
                self.clock,
                self.gate,
                limit=1,
                on_current=lambda current: setattr(self, "current", current),
                **({"wait": self.wait} if self.wait is not None else {}),
            )
            return bool(result["items"])
        except DiscoveryBusy:
            return False
        finally:
            self.current = None
