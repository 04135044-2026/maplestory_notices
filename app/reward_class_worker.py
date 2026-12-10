"""Serialized website classification, with a checkpoint after each model batch."""

import logging
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.notice_jobs import write_lock
from app.qa_call_store import QuestionCalls
from app.qa_keys import question_generator, site_key_source
from app.reward_class_page import available, inventory, pending_inputs
from app.reward_class_store import apply_models
from app.reward_classify import PROMPT_VERSION, classify


@contextmanager
def class_gate(engine):
    with engine.connect() as connection:
        acquired = connection.scalar(sa.text("SELECT pg_try_advisory_lock(160049)"))
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(sa.text("SELECT pg_advisory_unlock(160049)"))
                connection.commit()


def submit(connection, now):
    write_lock(connection)
    table = m.reward_class_jobs
    active = connection.scalar(
        sa.select(table.c.id).where(table.c.status.in_(["queued", "running"]))
    )
    if active:
        return active
    inputs = pending_inputs(connection, inventory(connection))
    if not inputs:
        raise ValueError("目前沒有尚未分類的新名稱。")
    ident = uuid4().hex
    connection.execute(
        table.insert().values(
            id=ident,
            status="queued",
            step="queued",
            inputs=inputs,
            processed=0,
            created_at=now,
            updated_at=now,
        )
    )
    return ident


class ClassWorker:
    def __init__(
        self,
        engine,
        *,
        transactions=None,
        gate=None,
        generator_factory=question_generator,
        key_loader=site_key_source,
        clock=None,
        autostart=True,
    ):
        self.engine = engine
        self.transactions = transactions or engine.begin
        self.gate = gate or (lambda: class_gate(engine))
        self.generator_factory, self.key_loader = generator_factory, key_loader
        self.clock = clock or (lambda: datetime.now(UTC))
        self.autostart = autostart
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread, self._recovered = None, False

    def start(self):
        if not self.autostart or self._thread is not None:
            return
        try:
            with self.transactions() as connection:
                if not available(connection):
                    return
        except sa.exc.SQLAlchemyError:
            logging.getLogger(__name__).warning(
                "Reward classification requires database setup"
            )
            return
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="reward-classes"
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
                logging.getLogger(__name__).warning(
                    "Reward classification temporarily unavailable"
                )
            self._wake.wait(1)
            self._wake.clear()

    def run_once(self):
        table = m.reward_class_jobs
        with self.gate() as acquired:
            if not acquired:
                return False
            with self.transactions() as connection:
                if not available(connection):
                    return False
                write_lock(connection)
                if not self._recovered:
                    connection.execute(
                        table.update()
                        .where(table.c.status == "running")
                        .values(
                            status="failed",
                            step="failed",
                            error="分類已中斷；已完成的名稱已保存，未完成的名稱可重新分類。",
                            updated_at=self.clock(),
                        )
                    )
                    self._recovered = True
                job = (
                    connection.execute(
                        sa.select(table)
                        .where(table.c.status.in_(["queued", "running"]))
                        .order_by(table.c.created_at)
                        .limit(1)
                    )
                    .mappings()
                    .first()
                )
                if job is None:
                    return False
                job = dict(job)
                connection.execute(
                    table.update()
                    .where(table.c.id == job["id"])
                    .values(status="running", step="thinking", updated_at=self.clock())
                )
            try:
                source = self.key_loader()
                if source is None:
                    raise ValueError("Website key unavailable")
                batch = job["inputs"][job["processed"] : job["processed"] + 25]
                calls = QuestionCalls(
                    self.transactions,
                    f"{job['id']}:{job['processed']}",
                    source,
                    purpose="獎勵分類",
                    run_id_prefix="reward-class:",
                )
                recording_failed = []

                def record(attempt):
                    try:
                        calls(attempt)
                    except Exception:
                        recording_failed.append(True)

                generator = self.generator_factory(source, record)
                labels, trace = classify(generator, batch)
                if self._stop.is_set():
                    return False
                if recording_failed:
                    raise ValueError("Call recording failed")
                if trace.get("failed") and not any(
                    a.get("output_received")
                    for a in trace.get("generation_attempts", [])
                ):
                    raise ValueError("Classification service failed")
                with self.transactions() as connection:
                    write_lock(connection)
                    connection.execute(
                        table.update()
                        .where(table.c.id == job["id"])
                        .values(step="applying", updated_at=self.clock())
                    )
                with self.transactions() as connection:
                    apply_models(
                        connection,
                        labels,
                        model=trace.get("actual_model")
                        or next(
                            (
                                a.get("actual_model") or a.get("configured_model")
                                for a in reversed(trace.get("generation_attempts", []))
                            ),
                            "invalid",
                        ),
                        prompt_version=PROMPT_VERSION,
                    )
                    processed = job["processed"] + len(batch)
                    done = processed == len(job["inputs"])
                    connection.execute(
                        table.update()
                        .where(table.c.id == job["id"])
                        .values(
                            processed=processed,
                            status="done" if done else "running",
                            step="done" if done else "thinking",
                            updated_at=self.clock(),
                        )
                    )
            except Exception:
                with self.transactions() as connection:
                    write_lock(connection)
                    connection.execute(
                        table.update()
                        .where(table.c.id == job["id"])
                        .values(
                            status="failed",
                            step="failed",
                            error="分類暫時無法完成，已完成的名稱已保存；未完成的名稱可稍後再試。",
                            updated_at=self.clock(),
                        )
                    )
            return True
