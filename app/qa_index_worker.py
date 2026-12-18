"""One resumable offline index batch in the question worker's idle time."""

import logging
import threading
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from app import models as m
from app.qa_index import IndexCancelled, build_index, index_plan

logger = logging.getLogger(__name__)


class IndexUpdater:
    def __init__(self, transactions, loader, revision, gate, *, clock=None, stop=None):
        self.transactions, self.loader = transactions, loader
        self.revision, self.gate = revision, gate
        self.clock = clock or (lambda: datetime.now(UTC))
        self.stop = stop if stop is not None else threading.Event()
        self.next_check_at = None
        self.error = None
        self.last_lock_seconds = []

    def run_once(self):
        if self.stop.is_set() or (
            self.next_check_at is not None and self.clock() < self.next_check_at
        ):
            return False
        self.next_check_at = self.clock() + timedelta(seconds=5)
        try:
            # The same gate covers an entire question, including generation.
            with self.gate() as acquired:
                if not acquired or self.stop.is_set():
                    return False
                with self.transactions() as connection:
                    if connection.scalar(
                        sa.select(
                            sa.exists().where(
                                m.qa_questions.c.status.in_(["pending", "running"])
                            )
                        )
                    ) or connection.scalar(
                        sa.select(sa.exists().where(m.notice_jobs.c.state == "pending"))
                    ):
                        return False
                    plan = index_plan(connection, self.revision)
                if not plan["new"]:
                    self.error = None
                    return False
                if self.stop.is_set():
                    return False
                embeddings, spec = self.loader(self.revision)
                result = build_index(
                    self.transactions,
                    embeddings,
                    spec.revision,
                    batch_size=8,
                    max_batches=1,
                    cancelled=self.stop.is_set,
                )
                self.last_lock_seconds = result["lock_seconds"]
                self.error = None
                logger.info(
                    "Search index batch added %s vectors; write lock seconds: %s",
                    result["embedded"],
                    self.last_lock_seconds,
                )
                return bool(result["embedded"])
        except IndexCancelled:
            return False
        except Exception as error:
            self.error = (
                "資料庫暫時無法使用"
                if isinstance(error, sa.exc.SQLAlchemyError)
                else "找不到本機模型"
                if isinstance(error, (FileNotFoundError, ValueError))
                and ("快取" in str(error) or "cache" in str(error).lower())
                else "更新未完成"
            )
            self.next_check_at = self.clock() + timedelta(minutes=30)
            logger.exception("Search index update failed; retry delayed for 30 minutes")
            return False

    def view(self):
        return {"error": self.error}
