"""A single background question at a time; no transaction spans model calls."""

import logging
import threading
from contextlib import contextmanager
from datetime import UTC, datetime

import sqlalchemy as sa

from app import models as m
from app.error_redaction import redact_error_message
from app.idle_preload import IdleActivity
from app.notice_jobs import write_lock
from app.player_qa import GenerationFailed, MethodRetriever, PlayerQA
from app.qa_call_store import QuestionCalls
from app.qa_index_worker import IndexUpdater
from app.qa_keys import protect_payload, question_generator, site_key_source
from app.qa_store import available, candidate_links
from app.site_embeddings import (
    SharedEmbeddings,
    load_site_embeddings,
    preload_embeddings,
)

logger = logging.getLogger(__name__)
QA_GATE = 160039


@contextmanager
def question_gate(engine):
    with engine.connect() as connection:
        acquired = connection.scalar(
            sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": QA_GATE}
        )
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(
                    sa.text("SELECT pg_advisory_unlock(:key)"), {"key": QA_GATE}
                )
                connection.commit()


class QAWorker:
    def __init__(
        self,
        engine,
        revision,
        *,
        clock=None,
        transactions=None,
        gate=None,
        generator_factory=question_generator,
        embedding_loader=load_site_embeddings,
        service_factory=None,
        key_loader=site_key_source,
        autostart=True,
    ):
        self.engine, self.revision = engine, revision
        self.clock = clock or (lambda: datetime.now(UTC))
        self.transactions = transactions or engine.begin
        self.gate = gate or (lambda: question_gate(engine))
        self.generator_factory, self.embedding_loader = (
            generator_factory,
            embedding_loader,
        )
        self.service_factory, self.key_loader = service_factory, key_loader
        self.autostart = autostart
        self._sources, self._lock = {}, threading.Lock()
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread, self._recovered = None, False
        self._preload_thread = None
        self.idle_activity = IdleActivity()
        self.embeddings = SharedEmbeddings(
            lambda revision: self.embedding_loader(revision)
        )
        self.indexer = IndexUpdater(
            self.transactions,
            self.embeddings.load,
            revision,
            self.gate,
            clock=self.clock,
            stop=self._stop,
        )

    def enqueue(self, question_id, source):
        with self._lock:
            self._sources[question_id] = source
        self._wake.set()

    def forget(self, question_id):
        with self._lock:
            self._sources.pop(question_id, None)

    def start(self):
        if not self.autostart or self._thread is not None:
            return
        try:
            with self.engine.connect() as connection:
                if not available(connection):
                    return
        except sa.exc.SQLAlchemyError:
            logger.warning("Question worker unavailable; database setup is required")
            return
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="player-qa"
        )
        self._thread.start()
        self._preload_thread = threading.Thread(
            target=self._wait_preload,
            daemon=True,
            name="qa-preload",
        )
        self._preload_thread.start()

    @property
    def preparing(self):
        return (
            self._preload_thread is not None
            and self._preload_thread.is_alive()
            and not self._stop.is_set()
            and self.embeddings.loaded is None
        )

    def _wait_preload(self):
        logger.info("QA preload waiting for idle (30 seconds; maximum 15 minutes)")
        while not self._stop.is_set():
            if self.embeddings.loaded is not None:
                return
            reason = self.idle_activity.reason()
            if reason:
                logger.info("QA preload triggered: %s", reason)
                preload_embeddings(self.embeddings, self.revision)
                return
            self._stop.wait(0.25)

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=1)
        with self._lock:
            self._sources.clear()

    def _loop(self):
        while not self._stop.is_set():
            try:
                if self.run_once():
                    continue
                self.indexer.run_once()
            except Exception:
                logger.warning("Question processing unavailable; waiting to retry")
            self._wake.wait(1)
            self._wake.clear()

    def run_once(self):
        with self.gate() as acquired:
            if not acquired:
                return False
            with self.transactions() as connection:
                if not available(connection):
                    return False
                write_lock(connection)
                if not self._recovered:
                    connection.execute(
                        m.qa_questions.update()
                        .where(m.qa_questions.c.status == "running")
                        .values(
                            status="failed",
                            step="failed",
                            completed_at=self.clock(),
                            error_type="Interrupted",
                            error_message="網站重新啟動，請重試。",
                        )
                    )
                    self._recovered = True
                row = (
                    connection.execute(
                        sa.select(m.qa_questions)
                        .where(m.qa_questions.c.status == "pending")
                        .order_by(m.qa_questions.c.asked_at, m.qa_questions.c.id)
                        .limit(1)
                        .with_for_update()
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is None:
                    return False
                row = dict(row)
                connection.execute(
                    m.qa_questions.update()
                    .where(m.qa_questions.c.id == row["id"])
                    .values(status="running", step="searching")
                )
            with self._lock:
                source = self._sources.pop(row["id"], None)
            try:

                def report_step(step):
                    with self.transactions() as connection:
                        write_lock(connection)
                        connection.execute(
                            m.qa_questions.update()
                            .where(
                                m.qa_questions.c.id == row["id"],
                                m.qa_questions.c.status == "running",
                            )
                            .values(step=step)
                        )

                source = source or (
                    self.key_loader() if row["key_source"] == "網站" else None
                )
                if source is None:
                    raise ValueError("尚未設定 Gemini 金鑰，請重試並指定金鑰來源。")
                embeddings, spec = self.embeddings.load(self.revision)
                generator = self.generator_factory(
                    source, QuestionCalls(self.transactions, row["id"], source)
                )
                if self.service_factory:
                    service = self.service_factory(generator, row["now"])
                    report_step("thinking")
                else:
                    retriever = MethodRetriever(
                        engine=self.engine,
                        embeddings=embeddings,
                        model_name=spec.name,
                        revision=spec.revision,
                        now=row["now"],
                        site_options={"include_all": row["include_all"]},
                    )
                    service = PlayerQA(
                        self.engine,
                        retriever,
                        generator,
                        row["now"],
                        on_step=report_step,
                        category_lists=True,
                        qa_v3=True,
                    )
                result = protect_payload(
                    service.answer(row["question"], row["activity_id"]), source
                )
                trace = result.get("trace", {})
                candidates = trace.get("activities") or [
                    r["activity_id"] for r in trace.get("methods", [])
                ]
                if row["activity_id"] and not candidates:
                    candidates = [row["activity_id"]]
                with self.transactions() as connection:
                    write_lock(connection)
                    links = candidate_links(connection, candidates)
                    connection.execute(
                        m.qa_questions.update()
                        .where(
                            m.qa_questions.c.id == row["id"],
                            m.qa_questions.c.status == "running",
                        )
                        .values(
                            status="done",
                            step="done",
                            completed_at=self.clock(),
                            answer={
                                "facts": result["facts"],
                                **(
                                    {"table_category": result["table_category"]}
                                    if "table_category" in result
                                    else {}
                                ),
                                **(
                                    {"table_rows": result["table_rows"]}
                                    if "table_rows" in result
                                    else {}
                                ),
                                "context_truncated": trace.get(
                                    "context_truncated", False
                                ),
                                **(
                                    {"methods_truncated": trace["methods_truncated"]}
                                    if "methods_truncated" in trace
                                    else {}
                                ),
                                "citations": result["citations"],
                                "invalid_fact_count": trace.get(
                                    "invalid_fact_count", 0
                                ),
                            },
                            incomplete=result["incomplete"],
                            refused=result["refused"],
                            reason=result["reason"],
                            candidates=protect_payload(links, source),
                        )
                    )
            except Exception as error:
                secrets = (source.secret(),) if source else ()
                message = redact_error_message(error, secrets)
                if isinstance(error, GenerationFailed) and error.attempts:
                    message = redact_error_message(
                        error.attempts[-1].get("error_message")
                        or "模型暫時無法回答，請重試。",
                        secrets,
                    )
                with self.transactions() as connection:
                    write_lock(connection)
                    connection.execute(
                        m.qa_questions.update()
                        .where(
                            m.qa_questions.c.id == row["id"],
                            m.qa_questions.c.status == "running",
                        )
                        .values(
                            status="failed",
                            step="failed",
                            completed_at=self.clock(),
                            error_type=redact_error_message(
                                type(error).__name__, secrets
                            ),
                            error_message=message,
                        )
                    )
            return True
