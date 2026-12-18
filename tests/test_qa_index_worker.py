"""Idle-time indexing, shared model safety, short writes and resumable batches."""

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.schema import CreateSchema, DropSchema
from test_retrieval import FakeEmbeddings
from test_site_qa import post
from test_site_qa import web as web
from test_summary_apply import HTML, URL, reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.config import ROOT
from app.discovery import prepare_notice
from app.embedding_models import DEFAULT_E5_REVISION, MODEL_NAMES, ModelSpec
from app.node_backup.html import fingerprint
from app.notice_rules import pin_rules
from app.qa_index import IndexCancelled, build_index, index_plan
from app.qa_index_worker import IndexUpdater
from app.qa_worker import QAWorker, question_gate
from app.row_writer import write_rows
from app.site_embeddings import SharedEmbeddings


def stored(conn):
    return {
        r["id"]: repr(dict(r))
        for r in conn.execute(sa.select(m.retrieval_vectors)).mappings()
    }


@pytest.fixture
def indexing(summary_db):
    conn, *_ = summary_db
    active, now = [], [datetime.now(UTC)]

    @contextmanager
    def transaction():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    class CheckedEmbeddings(FakeEmbeddings):
        def embed_documents(self, texts):
            assert not active, "Inference must not hold a transaction or write lock"
            return super().embed_documents(texts)

    embedding = CheckedEmbeddings()
    loads = []

    def load(revision):
        assert not active
        loads.append(revision)
        return embedding, ModelSpec(MODEL_NAMES["e5-small"], revision)

    worker = QAWorker(
        conn.engine,
        DEFAULT_E5_REVISION,
        transactions=transaction,
        gate=lambda: question_gate(conn.engine),
        embedding_loader=load,
        clock=lambda: now[0],
        autostart=False,
    )
    return SimpleNamespace(
        conn=conn,
        worker=worker,
        updater=worker.indexer,
        now=now,
        transaction=transaction,
        embedding=embedding,
        loads=loads,
    )


def test_idle_update_startup_resume_retains_all_existing_vectors(indexing):
    b = indexing
    assert not stored(b.conn)
    before_calls = b.conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
    assert b.updater.run_once()
    old = stored(b.conn)
    assert old and b.loads == [DEFAULT_E5_REVISION]
    b.now[0] += timedelta(seconds=5)
    while b.updater.run_once():
        b.now[0] += timedelta(seconds=5)
    assert index_plan(b.conn, DEFAULT_E5_REVISION)["new"] == 0
    assert not b.updater.run_once()
    assert all(stored(b.conn)[key] == value for key, value in old.items())
    assert (
        b.conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
        == before_calls
    )
    assert max(b.updater.last_lock_seconds) > 0
    reimport(b.conn, HTML.replace("測試幣十枚", "測試幣二十枚"))
    b.now[0] += timedelta(seconds=5)
    # A replacement updater sees the durable vectors and fills only the new version.
    replacement = IndexUpdater(
        b.transaction,
        b.worker.embeddings.load,
        DEFAULT_E5_REVISION,
        b.worker.gate,
        clock=lambda: b.now[0],
    )
    assert replacement.run_once()
    assert all(stored(b.conn)[key] == value for key, value in old.items())
    assert b.loads == [DEFAULT_E5_REVISION]


def test_index_skips_pending_imports_and_questions_and_respects_gate(indexing):
    b = indexing
    with question_gate(b.conn.engine) as acquired:
        assert acquired
        assert not b.updater.run_once() and not b.loads
    b.now[0] += timedelta(seconds=5)
    nid = b.conn.scalar(sa.select(m.notices.c.id).limit(1))
    run_id = b.conn.scalar(
        m.discovery_runs.insert()
        .values(
            checked_at=b.now[0],
            start_date=b.now[0].date(),
            end_date=b.now[0].date(),
            pages=1,
            candidate_count=1,
            selected_count=1,
            saved_count=0,
            changed_count=0,
        )
        .returning(m.discovery_runs.c.id)
    )
    b.conn.execute(
        m.notice_jobs.insert().values(
            notice_id=nid,
            run_id=run_id,
            priority=0,
            queued_at=b.now[0],
            updated_at=b.now[0],
            state="pending",
            attempts=0,
            saved=False,
        )
    )
    assert not b.updater.run_once() and not b.loads
    b.conn.execute(m.notice_jobs.update().values(state="done"))
    b.now[0] += timedelta(seconds=5)
    assert b.updater.run_once()


def test_question_has_priority_and_shared_model_is_loaded_once(web):
    web.conn.execute(m.retrieval_vectors.delete())
    url = post(web).headers["location"]
    web.worker.embedding_loader = Mock(wraps=web.worker.embedding_loader)
    assert not web.worker.indexer.run_once()
    assert web.worker.embedding_loader.call_count == 0
    # Fake QA factory already supplied by web; the question finishes first.
    web.model.outputs.append(
        {"facts": [], "incomplete": True, "refused": True, "reason": "No evidence"}
    )
    assert web.worker.run_once()
    assert (
        web.conn.scalar(
            sa.select(m.qa_questions.c.status).where(
                m.qa_questions.c.id == url.rsplit("/", 1)[-1]
            )
        )
        == "done"
    )
    assert web.worker.embedding_loader.call_count == 1
    web.tick[0] += timedelta(seconds=5)
    assert web.worker.indexer.run_once()
    assert web.worker.embedding_loader.call_count == 1


def test_index_failure_delays_retry_and_recovers_without_touching_imports(
    indexing, caplog
):
    b = indexing
    before = list(b.conn.execute(sa.select(m.notices)).mappings())
    real = b.updater.loader
    b.updater.loader = Mock(side_effect=ValueError("local cache missing"))
    assert not b.updater.run_once()
    assert b.updater.error == "找不到本機模型"
    assert caplog.records[-1].exc_info
    b.now[0] += timedelta(minutes=29)
    assert not b.updater.run_once()
    assert b.updater.loader.call_count == 1
    b.now[0] += timedelta(minutes=1)
    b.updater.loader = real
    assert b.updater.run_once() and b.updater.error is None
    assert list(b.conn.execute(sa.select(m.notices)).mappings()) == before


def test_cancel_after_inference_discards_batch_and_resumes(indexing):
    b = indexing
    original = b.embedding.embed_documents

    def cancel(texts):
        values = original(texts)
        b.worker.close()
        return values

    b.embedding.embed_documents = cancel
    assert not b.updater.run_once()
    assert not stored(b.conn) and not b.updater.error
    assert not b.updater.run_once()
    b.embedding.embed_documents = original
    result = build_index(b.transaction, b.embedding, DEFAULT_E5_REVISION, batch_size=1)
    assert result["new"] == 0


def test_batch_commits_can_be_resumed_after_interruption_and_never_modify_existing(
    indexing,
):
    b = indexing
    stop = Event()
    checkpoints = []

    def progress(value):
        checkpoints.append(value)
        stop.set()

    with pytest.raises(IndexCancelled):
        build_index(
            b.transaction,
            b.embedding,
            DEFAULT_E5_REVISION,
            batch_size=1,
            progress=progress,
            cancelled=stop.is_set,
        )
    before = stored(b.conn)
    assert len(before) == 1
    # Change the stored order to detect accidental UPDATEs on existing vectors.
    b.conn.execute(m.retrieval_vectors.update().values(document_order=999))
    before = stored(b.conn)
    result = build_index(b.transaction, b.embedding, DEFAULT_E5_REVISION)
    assert result["new"] == 0
    assert all(stored(b.conn)[key] == value for key, value in before.items())
    assert len(b.embedding.calls) == len(stored(b.conn))


def test_lazy_model_load_is_serialized_and_both_callers_share_inference():
    entered, release = Event(), Event()
    calls, result = [], []
    embed = FakeEmbeddings()

    def load(revision):
        calls.append(revision)
        entered.set()
        assert release.wait(5)
        return embed, ModelSpec(MODEL_NAMES["e5-small"], revision)

    shared = SharedEmbeddings(load)

    def use():
        result.append(shared.load(DEFAULT_E5_REVISION))

    one, two = Thread(target=use), Thread(target=use)
    one.start()
    assert entered.wait(5)
    two.start()
    release.set()
    one.join(5)
    two.join(5)
    assert not one.is_alive() and not two.is_alive()
    assert len(calls) == 1 and result[0][0] is result[1][0]
    assert result[0][0].embed_query("query") == [1, 0]


def test_question_worker_idle_loop_updates_index_and_stops_between_batches(indexing):
    b = indexing
    b.worker.run_once = Mock(return_value=False)
    original = b.updater.run_once

    def once():
        result = original()
        b.worker.close()
        return result

    b.updater.run_once = once
    b.worker._loop()
    assert stored(b.conn)


def test_qa_get_only_reports_status_and_does_not_build_or_load(web):
    web.conn.execute(m.retrieval_vectors.delete())
    updater = web.worker.indexer
    updater.run_once = Mock(side_effect=AssertionError("GET cannot update index"))
    web.worker.embedding_loader = Mock(
        side_effect=AssertionError("GET cannot load model")
    )
    page = web.client.get("/qa")
    assert "搜尋索引更新中，還有" in page.text
    assert "app.qa_index --apply" not in page.text
    assert not stored(web.conn)
    updater.error = "找不到本機快取"
    page = web.client.get("/qa")
    assert "搜尋索引更新失敗：找不到本機快取" in page.text
    assert "app.qa_index --apply" in page.text
    assert not stored(web.conn)


def test_index_database_error_is_logged_but_never_rendered_as_sql(web, caplog):
    web.conn.execute(m.retrieval_vectors.delete())
    error = sa.exc.OperationalError(
        "SELECT private_table", {}, Exception("private database detail")
    )
    web.worker.indexer.loader = Mock(side_effect=error)
    assert not web.worker.indexer.run_once()
    page = web.client.get("/qa")
    assert "資料庫暫時無法使用" in page.text
    assert "SELECT private_table" not in page.text
    assert "private database detail" not in page.text
    assert "SELECT private_table" in caplog.text
    assert caplog.records[-1].exc_info


def test_manual_split_creates_missing_vectors_and_idle_worker_fills_them(indexing):
    from app.manual_splits import apply_split, split_view
    from app.split_rules import review_document

    b = indexing
    build_index(b.transaction, b.embedding, DEFAULT_E5_REVISION)
    before = stored(b.conn)
    assert before
    nid = fingerprint(URL)[:24]
    view = split_view(b.conn, nid)
    block = next(
        block
        for block in review_document(HTML)["blocks"]
        if "每週領取一次" in block["text"]
    )
    apply_split(
        b.conn,
        nid,
        {
            "fingerprint": [view["current_fingerprint"]],
            "title": ["人工索引活動"],
            "method": ["人工領獎"],
            "own": [block["id"]],
        },
        b.now[0],
    )
    assert index_plan(b.conn, DEFAULT_E5_REVISION)["new"] > 0
    while b.updater.run_once():
        b.now[0] += timedelta(seconds=5)
    assert index_plan(b.conn, DEFAULT_E5_REVISION)["new"] == 0
    assert all(stored(b.conn)[key] == value for key, value in before.items())


def test_shared_model_serializes_document_and_query_inference():
    entered, release, query_entered = Event(), Event(), Event()

    class BlockingEmbeddings(FakeEmbeddings):
        def embed_documents(self, texts):
            entered.set()
            assert release.wait(5)
            return super().embed_documents(texts)

        def embed_query(self, text):
            query_entered.set()
            return super().embed_query(text)

    shared = SharedEmbeddings(
        lambda revision: (
            BlockingEmbeddings(),
            ModelSpec(MODEL_NAMES["e5-small"], revision),
        )
    )
    embedding, _ = shared.load(DEFAULT_E5_REVISION)
    documents = Thread(target=lambda: embedding.embed_documents(["source"]))
    query = Thread(target=lambda: embedding.embed_query("question"))
    documents.start()
    assert entered.wait(5)
    query.start()
    assert not query_entered.wait(0.05)
    release.set()
    documents.join(5)
    query.join(5)
    assert not documents.is_alive() and not query.is_alive() and query_entered.is_set()


def test_write_lock_measurement_uses_committed_private_schema(test_database):
    schema = "py_test_" + uuid4().hex
    engine = test_database.engine.execution_options(schema_translate_map={None: schema})
    try:
        with engine.begin() as conn:
            assert conn.scalar(sa.text("SELECT current_database()")) == "maple_test"
            conn.execute(CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "head")
            nid = fingerprint(URL)[:24]
            conn.execute(
                m.notices.insert().values(
                    id=nid, url=URL, title="Summary", kind="version"
                )
            )
            pin_rules(conn, [nid], "v2")
            rows, _ = prepare_notice(
                URL,
                {"title": "Summary", "html": HTML},
                datetime.now(UTC),
                rule_version="v2",
            )
            write_rows(conn, rows)

        class WideEmbeddings:
            def embed_documents(self, texts):
                # A second transaction can obtain the write lock during inference.
                with engine.begin() as probe:
                    assert probe.scalar(
                        sa.text("SELECT pg_try_advisory_xact_lock(:key)"),
                        {"key": 160012},
                    )
                return [[1.0] + [0.0] * 383 for _ in texts]

        result = build_index(
            engine.begin, WideEmbeddings(), DEFAULT_E5_REVISION, batch_size=8
        )
        assert result["new"] == 0 and result["lock_seconds"]
        report = {
            "batch_size": 8,
            "dimension": 384,
            "vectors": result["embedded"],
            "lock_seconds": result["lock_seconds"],
            "committed_transactions": True,
            "synthetic_embeddings": True,
        }
        if os.environ.get("QA_INDEX_LOCK_REPORT"):
            Path(os.environ["QA_INDEX_LOCK_REPORT"]).write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True, if_exists=True))
