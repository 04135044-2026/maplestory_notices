"""One background summary job at a time, checkpointing every generation."""

import logging
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.notice_jobs import write_lock
from app.organization_recovery import payment_pause
from app.player_qa import GenerationInterrupted
from app.qa_call_store import QuestionCalls
from app.qa_keys import protect_payload, question_generator, site_key_source
from app.summary_checks import check_draft
from app.summary_content import PROMPT_FROZEN_SHA256, prepare_input, summarize_method
from app.summary_generate import failure_row
from app.summary_jobs import (
    available,
    completed,
    context_key,
    inventory,
    matches,
    pending_drafts,
)
from eval.qa_recovery import quota_failure, service_failure


@contextmanager
def summary_gate(engine):
    with engine.connect() as connection:
        acquired = connection.scalar(sa.text("SELECT pg_try_advisory_lock(160067)"))
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(sa.text("SELECT pg_advisory_unlock(160067)"))
                connection.commit()


class SummaryWorker:
    def __init__(
        self,
        engine,
        *,
        transactions=None,
        gate=None,
        generator_factory=question_generator,
        key_loader=site_key_source,
        clock=None,
        read_only=False,
        autostart=True,
    ):
        self.engine = engine
        self.transactions = transactions or engine.begin
        self.gate = gate or (lambda: summary_gate(engine))
        self.generator_factory, self.key_loader = generator_factory, key_loader
        self.clock = clock or (lambda: datetime.now(UTC))
        self.read_only, self.autostart = read_only, autostart
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = None
        self._recovered = False

    def recover(self):
        """Startup only: interrupt even queued jobs; never resume automatically."""
        if self.read_only:
            return
        with self.gate() as acquired:
            if not acquired:
                return
            with self.transactions() as connection:
                if available(connection):
                    self._recover(connection)

    def _recover(self, connection):
        write_lock(connection)
        connection.execute(
            m.summary_jobs.update()
            .where(m.summary_jobs.c.status.in_(["queued", "running"]))
            .values(
                status="interrupted",
                message="網站重新啟動，工作已中斷；請按繼續。",
                updated_at=self.clock(),
            )
        )
        self._recovered = True

    def start(self):
        if self.read_only or not self.autostart or self._thread is not None:
            return
        try:
            self.recover()
        except sa.exc.SQLAlchemyError:
            logging.getLogger(__name__).warning(
                "Summary generation requires database setup"
            )
            return
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="site-summaries"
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
                    "Summary processing temporarily unavailable"
                )
            self._wake.wait(1)
            self._wake.clear()

    def _control(self, job_id):
        waited = False
        while True:
            with self.transactions() as connection:
                stopped = connection.scalar(
                    sa.select(m.summary_jobs.c.stop_requested).where(
                        m.summary_jobs.c.id == job_id
                    )
                )
                questions = connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(m.qa_questions)
                    .where(m.qa_questions.c.status.in_(["pending", "running"]))
                )
            if self._stop.is_set() or stopped:
                raise GenerationInterrupted()
            if not questions:
                return waited
            waited = True
            self._stop.wait(0.1)

    def _state(self, job_id, status, message="", **values):
        with self.transactions() as connection:
            write_lock(connection)
            connection.execute(
                m.summary_jobs.update()
                .where(m.summary_jobs.c.id == job_id)
                .values(
                    status=status, message=message, updated_at=self.clock(), **values
                )
            )

    def run_once(self):
        if self.read_only or self._stop.is_set():
            return False
        with self.gate() as acquired:
            if not acquired:
                return False
            with self.transactions() as connection:
                if not available(connection):
                    return False
                write_lock(connection)
                if not self._recovered:
                    self._recover(connection)
                job = (
                    connection.execute(
                        sa.select(m.summary_jobs)
                        .where(m.summary_jobs.c.status == "queued")
                        .order_by(m.summary_jobs.c.created_at, m.summary_jobs.c.id)
                        .limit(1)
                    )
                    .mappings()
                    .first()
                )
                if job is None:
                    return False
                job = dict(job)
                saved = completed(connection, job["id"])
                saved.update(pending_drafts(connection))
                history = [
                    r["record"]
                    for r in connection.execute(
                        sa.select(m.summary_drafts).where(
                            m.summary_drafts.c.job_id == job["id"]
                        )
                    ).mappings()
                ]
            self._state(job["id"], "running")
            try:
                # The queue may outlive an import or another summary application.
                with self.transactions() as connection:
                    scope = {c["method_id"] for c in job["contexts"]}
                    targets = {
                        c["method_id"] for c in job["contexts"] if c.get("regenerate")
                    }
                    job["contexts"] = [
                        {**c, "regenerate": c["method_id"] in targets}
                        for c in inventory(connection, [job["notice_id"]])
                        if c["category"] != "not_needed"
                        and c["method_id"] in scope
                        and (not targets or c["method_id"] in targets)
                    ]
                self._state(job["id"], "running", contexts=job["contexts"])
                self._generate(job, saved, history)
            except GenerationInterrupted:
                self._state(
                    job["id"],
                    "interrupted" if self._stop.is_set() else "stopped",
                    "已停止，已完成的草稿已保存；請按繼續補做未完成的方法。",
                )
            except Exception:
                self._state(
                    job["id"],
                    "failed",
                    "產生暫時無法完成；已保存的草稿保留，請稍後繼續。",
                )
            return True

    def _generate(self, job, saved, history):
        processed, tail = 0, job["quota_tail"]
        source = None
        for context in job["contexts"]:
            if not context.get("regenerate") and matches(
                saved.get(context_key(context)), context
            ):
                processed += 1
                continue
            # Recheck cancellation even for no-text drafts, without waiting for QA.
            self._cancelled(job["id"])
            previous = [
                r
                for r in history
                if r["method_id"] == context["method_id"]
                and r["input_hash"] == prepare_input(context)["input_hash"]
                and r["split_hash"] == context["split_hash"]
            ]
            service_tries = sum(
                r["status"] == "failed"
                and service_failure(failure_row(r))
                and r.get("quota_epoch", 0) == job["quota_epoch"]
                for r in previous
            )
            while True:
                recording_failed = []
                generator = None
                if not prepare_input(context)["no_text"]:
                    source = source or self.key_loader()
                    if source is None or source.kind != "網站":
                        raise ValueError("Website key unavailable")
                    calls = QuestionCalls(
                        self.transactions,
                        uuid4().hex,
                        source,
                        purpose="摘要產生",
                        run_id_prefix="summary:",
                    )

                    def record(attempt, calls=calls, recording_failed=recording_failed):
                        try:
                            calls(attempt)
                        except Exception:
                            recording_failed.append(True)

                    generator = self.generator_factory(source, record)

                    def before_request(recording_failed=recording_failed):
                        if recording_failed:
                            raise RuntimeError("Call recording failed")
                        return self._control(job["id"])

                    generator.before_request = before_request
                result = summarize_method(generator, context)
                if recording_failed:
                    raise RuntimeError("Call recording failed")
                if result["status"] == "failed":
                    self._cancelled(job["id"])
                wrapped = failure_row(result)
                is_failed = result["status"] == "failed"
                payment = is_failed and payment_pause(wrapped)
                quota = is_failed and quota_failure(wrapped)
                parse = is_failed and any(
                    a.get("output_received")
                    for a in result["trace"]["generation_attempts"]
                )
                parse_tries = sum(
                    r["status"] == "failed"
                    and any(
                        a.get("output_received")
                        for a in r["trace"]["generation_attempts"]
                    )
                    for r in previous
                )
                service = is_failed and service_failure(wrapped)
                retry = (parse and parse_tries < 1) or (service and service_tries < 2)
                service_tries += int(service)
                tail = tail + 1 if quota else 0
                terminal = not (retry or quota or payment)
                result.update(
                    {
                        k: context[k]
                        for k in (
                            "notice_id",
                            "activity_id",
                            "rule_version",
                            "split_hash",
                        )
                    }
                )
                result.update(
                    terminal=terminal,
                    quota_epoch=job["quota_epoch"],
                    prompt_hash=PROMPT_FROZEN_SHA256,
                    generated_at=self.clock().isoformat(),
                )
                if source:
                    result = protect_payload(result, source)
                checks = check_draft(result)
                with self.transactions() as connection:
                    write_lock(connection)
                    connection.execute(
                        m.summary_drafts.update()
                        .where(
                            m.summary_drafts.c.method_id == context["method_id"],
                            m.summary_drafts.c.status.in_(
                                ["ready", "failed", "rejected"]
                            ),
                        )
                        .values(status="superseded")
                    ) if not is_failed else None
                    connection.execute(
                        m.summary_drafts.insert().values(
                            id=uuid4().hex,
                            job_id=job["id"],
                            method_id=context["method_id"],
                            context=protect_payload(context, source)
                            if source
                            else context,
                            record=result,
                            checks=checks,
                            status=("failed" if is_failed else "ready")
                            if terminal
                            else "attempt",
                            created_at=self.clock(),
                        )
                    )
                    connection.execute(
                        m.summary_jobs.update()
                        .where(m.summary_jobs.c.id == job["id"])
                        .values(
                            processed=processed + int(terminal),
                            updated_at=self.clock(),
                            quota_tail=0 if payment or tail >= 3 else tail,
                            quota_epoch=job["quota_epoch"] + int(payment or tail >= 3),
                        )
                    )
                previous.append(result)
                if payment or tail >= 3:
                    self._state(
                        job["id"],
                        "stopped",
                        "額度不足（402），請確認後繼續。"
                        if payment
                        else "連續三次完整生成遇到流量限制（429），請稍後繼續。",
                    )
                    return
                self._cancelled(job["id"])
                if not retry:
                    processed += int(terminal)
                    break
        self._state(
            job["id"],
            "done" if processed == len(job["contexts"]) else "stopped",
            ""
            if processed == len(job["contexts"])
            else "仍有未完成的方法，請稍後繼續。",
            processed=processed,
        )

    def _cancelled(self, job_id):
        with self.transactions() as connection:
            stopped = connection.scalar(
                sa.select(m.summary_jobs.c.stop_requested).where(
                    m.summary_jobs.c.id == job_id
                )
            )
        if self._stop.is_set() or stopped:
            raise GenerationInterrupted()
