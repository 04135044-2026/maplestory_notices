"""Offline preload lifecycle and concurrency checks."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.qa_worker import QAWorker
from app.site_embeddings import SharedEmbeddings, preload_embeddings


@pytest.mark.parametrize("trigger", ["direct", "idle", "limit"])
def test_preload_question_index_share_one_load(monkeypatch, trigger):
    entered, release = Event(), Event()
    embedding = Mock()

    def loader(revision):
        entered.set()
        assert release.wait(5)
        return embedding, SimpleNamespace(revision=revision)

    load = Mock(side_effect=loader)
    shared = SharedEmbeddings(load)
    monkeypatch.setattr("app.site_embeddings.importlib.import_module", Mock())
    with ThreadPoolExecutor(3) as pool:
        if trigger == "direct":
            warm = pool.submit(preload_embeddings, shared, "pinned")
        else:
            worker = QAWorker(None, "pinned", transactions=lambda: None)
            worker.embeddings = shared
            if trigger == "idle":
                worker.idle_activity.idle_seconds = 0
            else:
                worker.idle_activity.max_seconds = 0
            warm = pool.submit(worker._wait_preload)
        assert entered.wait(5)
        question = pool.submit(shared.load, "pinned")
        index = pool.submit(shared.load, "pinned")
        release.set()
        result = warm.result()
        assert result is None or result["success"]
        assert question.result()[0] is index.result()[0]
    assert load.call_count == 1
    embedding.embed_query.assert_called_once()
    with pytest.raises(ValueError, match="revision cannot change"):
        shared.load("different")


@pytest.mark.parametrize("mode", ["disabled", "unavailable", "readonly", "started"])
def test_start_and_shutdown_never_wait_for_preload(monkeypatch, mode):
    entered, release = Event(), Event()

    def preload(*args):
        entered.set()
        release.wait(5)

    monkeypatch.setattr("app.qa_worker.preload_embeddings", preload)
    monkeypatch.setattr("app.qa_worker.available", lambda _: mode != "unavailable")
    engine = SimpleNamespace(
        connect=lambda: nullcontext(None), begin=lambda: nullcontext(None)
    )
    worker = QAWorker(engine, "pinned", autostart=mode != "disabled")
    monkeypatch.setattr(worker, "_loop", lambda: None)
    worker.idle_activity.idle_seconds = 0
    try:
        if mode == "readonly":
            app = create_app(
                Settings(maple_py_read_only=True), database=Database(), qa_worker=worker
            )
            with TestClient(app):
                assert not entered.is_set()
        else:
            worker.start()
            if mode == "started":
                assert entered.wait(5)
                assert worker._preload_thread.daemon
            else:
                assert worker._preload_thread is None
            worker.close()
        assert entered.is_set() == (mode == "started")
    finally:
        release.set()
        if worker._preload_thread:
            worker._preload_thread.join(5)


def test_idle_activity_requests_workers_and_deadline():
    from app.idle_preload import IdleActivity

    now = [0]
    activity = IdleActivity(clock=lambda: now[0])
    now[0] = 29
    assert activity.reason() is None
    with activity.work(request=True):
        now[0] = 60
        assert activity.reason() is None
    now[0] = 89
    assert activity.reason() is None
    now[0] = 90
    with activity.work():
        assert activity.reason() is None
    assert activity.reason() == "idle"
    with activity.work(request=True):
        now[0] = 900
        assert activity.reason() == "15-minute limit"


def test_lazy_load_skips_deferred_preload(monkeypatch):
    worker = QAWorker(None, "pinned", transactions=lambda: None)
    worker.embeddings.loaded = (None, None)
    preload = Mock()
    monkeypatch.setattr("app.qa_worker.preload_embeddings", preload)
    worker._wait_preload()
    preload.assert_not_called()


def test_shutdown_cancels_idle_wait(monkeypatch):
    worker = QAWorker(None, "pinned", transactions=lambda: None)
    preload = Mock()
    monkeypatch.setattr("app.qa_worker.preload_embeddings", preload)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(worker._wait_preload)
        worker.close()
        waiting.result(timeout=1)
    preload.assert_not_called()
