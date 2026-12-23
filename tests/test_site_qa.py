"""Offline site QA through real routes, queue, citations and fake model attempts."""

import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_player_qa import FakeChat, answer
from test_retrieval import FakeEmbeddings
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import qa_routes
from app.db import Database
from app.embedding_models import DEFAULT_E5_REVISION, MODEL_NAMES, ModelSpec
from app.main import create_app, search_connection
from app.player_qa import Generator, RateLimiter
from app.qa_evidence import evidence
from app.qa_index import build_index
from app.qa_keys import KeySource
from app.qa_models import ModelError
from app.qa_routes import qa_transactions
from app.qa_store import question, used_today
from app.qa_worker import QAWorker, question_gate

NOW = datetime(2026, 12, 5, 6, tzinfo=UTC)
SECRET = "site-qa-fake-credential"


@pytest.fixture
def web(summary_db, settings, monkeypatch):
    conn, _, config, _ = summary_db
    tick, active = [NOW], []

    @contextmanager
    def transaction():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    embedding = FakeEmbeddings()
    build_index(transaction, embedding, DEFAULT_E5_REVISION)

    class CheckedChat(FakeChat):
        def _generate(self, *args, **kwargs):
            assert not active, "No database transaction may span a model call"
            return super()._generate(*args, **kwargs)

    model = CheckedChat(outputs=[], calls=[])
    source = KeySource("網站", SECRET)
    monkeypatch.setattr(qa_routes, "site_key_source", lambda: source)

    def generator_factory(selected, observer):
        return Generator(
            [("fake", "fake", model)],
            limiter=RateLimiter(0),
            sleep=lambda _: None,
            redaction_secrets=(selected.secret(),),
            on_attempt=observer,
        )

    worker = QAWorker(
        SimpleNamespace(connect=transaction),
        DEFAULT_E5_REVISION,
        clock=lambda: tick[0],
        transactions=transaction,
        gate=lambda: question_gate(conn.engine),
        generator_factory=generator_factory,
        embedding_loader=lambda revision: (
            embedding,
            ModelSpec(MODEL_NAMES["e5-small"], revision),
        ),
        key_loader=lambda: source,
        autostart=False,
    )
    app = create_app(
        settings, database=Database(), clock=lambda: tick[0], qa_worker=worker
    )
    app.dependency_overrides[search_connection] = lambda: conn
    app.dependency_overrides[qa_transactions] = lambda: transaction
    context = next(
        c
        for c in evidence(
            conn,
            methods=[
                dict(r)
                for r in conn.execute(
                    sa.select(
                        m.methods.c.activity_id, m.methods.c.id.label("method_id")
                    )
                ).mappings()
            ],
        )
        if c["blocks"]
    )
    block = context["blocks"][0]["id"]
    with TestClient(app) as client:
        yield SimpleNamespace(
            conn=conn,
            client=client,
            app=app,
            settings=settings,
            worker=worker,
            model=model,
            source=source,
            tick=tick,
            context=context,
            block=block,
            config=config,
        )


def post(web, text="Alpha 有哪些獎勵？", **values):
    return web.client.post(
        "/qa", data={"question": text, **values}, follow_redirects=False
    )


def test_pipeline_scoped_answers_citations_invalid_facts_and_refresh(web, caplog):
    web.model.outputs.append(
        answer(
            [web.block],
            facts=[
                {"text": "測試獎勵 " + SECRET, "block_ids": [web.block]},
                {"text": "bad invented fact", "block_ids": ["not-official"]},
            ],
        )
    )
    response = post(web, "<script>問 Alpha</script>")
    assert response.status_code == 303 and len(web.model.calls) == 0
    url = response.headers["location"]
    pending = web.client.get(url)
    assert (
        'http-equiv="refresh" content="2"' in pending.text and "等待中" in pending.text
    )
    assert "&lt;script&gt;" in pending.text and "<script>問" not in pending.text
    assert web.worker.run_once()
    page = web.client.get(url)
    assert page.status_code == 200 and 'http-equiv="refresh"' not in page.text
    assert "測試獎勵 [已遮蔽]" in page.text and "bad invented fact" not in page.text
    assert "已略過 1 條" in page.text and "資料可能不完整" in page.text
    soup = BeautifulSoup(page.text, "html.parser")
    assert soup.select_one('.qa-citation a[href^="/activities/"]')
    assert (
        web.context["blocks"][0]["text"] in soup.select_one(".qa-original").get_text()
    )
    assert SECRET not in page.text + caplog.text + str(
        web.conn.execute(sa.select(m.qa_questions)).all()
    ) + str(web.conn.execute(sa.select(m.model_calls)).all())
    assert web.conn.scalar(sa.select(m.model_calls.c.purpose)) == "玩家問答"
    web.model.outputs.append(answer([web.block]))
    scoped = post(web, "這個活動的獎勵？", activity_id=web.context["activity_id"])
    assert scoped.status_code == 303 and web.worker.run_once()
    assert "同一篇公告" in web.client.get(scoped.headers["location"]).text
    payload = json.loads(web.model.calls[-1][0][1].content)
    assert (
        len(payload["contexts"]) >= 2
        and payload["contexts"][0]["activity_id"] == web.context["activity_id"]
    )


def test_refusal_lists_related_activities_and_missing_index_still_accepts(web):
    web.conn.execute(m.retrieval_vectors.delete())
    home = web.client.get("/qa")
    assert "搜尋索引更新中，還有" in home.text and "仍可提問" in home.text
    web.model.outputs.append(answer(None))
    response = post(web, "Alpha")
    assert response.status_code == 303 and web.worker.run_once()
    page = web.client.get(response.headers["location"])
    assert "官方公告中找不到答案" in page.text
    links = BeautifulSoup(page.text, "html.parser").select("ol a")
    assert 1 <= len(links) <= 5 and all(
        link["href"].startswith("/activities/") for link in links
    )


def test_failed_retry_delete_keeps_calls_and_quota(web):
    failure = ModelError(400)
    failure.args = ("provider " + SECRET,)
    web.model.outputs.append(failure)
    response = post(web)
    assert web.worker.run_once()
    url = response.headers["location"]
    failed = web.client.get(url)
    assert (
        "回答失敗" in failed.text
        and SECRET not in failed.text
        and "[已遮蔽]" in failed.text
    )
    assert 'http-equiv="refresh"' not in failed.text
    web.model.outputs.append(answer([web.block]))
    retried = web.client.post(
        url + "/retry", data={"action": "retry"}, follow_redirects=False
    )
    assert (
        retried.status_code == 303
        and retried.headers["location"] != url
        and web.worker.run_once()
    )
    assert used_today(web.conn, NOW) == 2
    count = web.conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
    assert (
        web.client.post(url + "/delete", data={"action": "delete"}).status_code == 200
    )
    assert web.client.get(url).status_code == 404
    assert (
        used_today(web.conn, NOW) == 2
        and web.conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
        == count
    )


def test_limit_taipei_day_length_missing_key_and_private_write_guards(web, monkeypatch):
    assert post(web, "x" * 301).status_code == 422
    assert post(web, " ").status_code == 422
    assert post(web, activity_id="missing").status_code == 404
    assert web.conn.scalar(sa.select(sa.func.count()).select_from(m.qa_questions)) == 0
    monkeypatch.setattr(qa_routes, "site_key_source", lambda: None)
    assert "尚未設定 Gemini 金鑰" in web.client.get("/qa").text
    assert post(web).status_code == 422 and not web.model.calls
    monkeypatch.setattr(qa_routes, "site_key_source", lambda: web.source)
    assert (
        web.client.post(
            "/qa", data={"question": "Alpha"}, headers={"sec-fetch-site": "cross-site"}
        ).status_code
        == 403
    )
    assert web.client.post("/qa", json={"question": "Alpha"}).status_code == 415
    web.settings.qa_daily_limit = 1
    web.tick[0] = datetime(2026, 12, 5, 15, 59, 59, tzinfo=UTC)
    first = post(web)
    assert first.status_code == 303 and post(web).status_code == 429
    web.client.post(first.headers["location"] + "/delete", data={"action": "delete"})
    assert post(web).status_code == 429
    web.tick[0] = datetime(2026, 12, 5, 16, 0, tzinfo=UTC)
    assert post(web).status_code == 303
    web.app.state.read_only = True
    for path in [
        "/qa",
        first.headers["location"],
        first.headers["location"] + "/retry",
        first.headers["location"] + "/delete",
    ]:
        assert web.client.get(path).status_code == 404
        assert (
            web.client.post(
                path, data={"question": "Alpha", "action": "test"}
            ).status_code
            == 404
        )
    assert 'href="/qa"' not in web.client.get("/").text
    assert (
        "問這個活動"
        not in web.client.get("/activities/" + web.context["activity_id"]).text
    )


def test_restart_marks_running_failed_then_retry_is_a_new_question(web):
    response = post(web)
    qid = response.headers["location"].split("/")[-1]
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == qid)
        .values(status="running")
    )
    assert not web.worker.run_once()
    assert question(web.conn, qid)["status"] == "failed"
    assert "網站重新啟動" in web.client.get(response.headers["location"]).text
    assert not web.model.calls


def test_two_workers_cannot_run_simultaneously_and_running_page_refreshes(web):
    entered, released = threading.Event(), threading.Event()

    class BlockingService:
        def answer(self, *args):
            entered.set()
            assert released.wait(10)
            return {
                "facts": [],
                "citations": [],
                "incomplete": True,
                "refused": True,
                "reason": "none",
                "trace": {},
            }

    web.worker.service_factory = lambda *args: BlockingService()
    response = post(web)
    other = QAWorker(
        web.worker.engine,
        DEFAULT_E5_REVISION,
        transactions=web.worker.transactions,
        gate=web.worker.gate,
        autostart=False,
    )
    results = []
    thread = threading.Thread(target=lambda: results.append(web.worker.run_once()))
    thread.start()
    try:
        assert entered.wait(10)
        assert not other.run_once()
        page = web.client.get(response.headers["location"])
        assert "思考中（通常約 10～30 秒）" in page.text and 'content="2"' in page.text
    finally:
        released.set()
        thread.join(10)
    assert results == [True] and not thread.is_alive()


def test_activity_question_form_and_unmigrated_page(web):
    page = web.client.get("/activities/" + web.context["activity_id"])
    soup = BeautifulSoup(page.text, "html.parser")
    assert not soup.select(".qa-purpose, [data-qa-example]")
    assert (
        "問這個活動" in page.text
        and soup.select_one('form[action="/qa"] input[name=activity_id]')["value"]
        == web.context["activity_id"]
    )
    command.downgrade(web.config, "0018_model_calls")
    assert "請先升級至 0020_qa_scope_and_progress" in web.client.get("/qa").text
    assert not BeautifulSoup(web.client.get("/qa").text, "html.parser").select(
        ".qa-purpose, [data-qa-example]"
    )
    assert post(web).status_code == 503


def test_examples_remain_available_without_key_or_daily_allowance(web, monkeypatch):
    for missing_key in (False, True):
        monkeypatch.setattr(
            qa_routes,
            "site_key_source",
            lambda missing_key=missing_key: None if missing_key else web.source,
        )
        web.settings.qa_daily_limit = 0 if not missing_key else 50
        page = web.client.get("/qa")
        soup = BeautifulSoup(page.text, "html.parser")
        examples = soup.select('[data-qa-example][type="button"]')
        assert [button.text for button in examples] == [
            "椅子要從哪些活動取得？",
            "達到超級挑戰者的條件？",
        ]
        assert all(not button.has_attr("disabled") for button in examples)
        assert soup.select_one("#qa-question")["placeholder"] == examples[0].text
        assert not soup.select_one("#qa-question").has_attr("disabled")
        assert soup.select_one(".qa-form button").has_attr("disabled")
        from test_partial_pages import export

        export("qa-no-key" if missing_key else "qa-exhausted", [("/qa", page.text)])
    assert used_today(web.conn, NOW) == 0
    assert web.conn.scalar(sa.select(sa.func.count()).select_from(m.qa_questions)) == 0
    assert not web.model.calls


def test_background_loop_completes_pending_question(web, monkeypatch):
    web.model.outputs.append(answer([web.block]))
    response = post(web)
    completed = threading.Event()
    original = web.worker.run_once

    def run_once():
        result = original()
        if result:
            completed.set()
        return result

    monkeypatch.setattr(web.worker, "run_once", run_once)
    web.worker.autostart = True
    web.worker.start()
    try:
        assert completed.wait(10)
    finally:
        web.worker.close()
    assert not web.worker._thread.is_alive()
    assert (
        question(web.conn, response.headers["location"].split("/")[-1])["status"]
        == "done"
    )


def test_missing_restart_credential_fails_instead_of_remaining_running(web):
    response = post(web)
    qid = response.headers["location"].split("/")[-1]
    web.worker.forget(qid)

    def unreadable():
        raise OSError("Credential configuration unavailable")

    web.worker.key_loader = unreadable
    assert web.worker.run_once()
    assert question(web.conn, qid)["status"] == "failed"
    assert not web.model.calls


@pytest.mark.parametrize("failure", ["loader", "provider", None])
def test_preload_preserves_pages_and_question(web, monkeypatch, caplog, failure):
    from app.site_embeddings import preload_embeddings

    original = web.worker.embedding_loader
    calls = []

    def load(revision):
        calls.append(revision)
        if failure == "loader" and len(calls) == 1:
            raise ValueError(SECRET)
        return original(revision)

    def provider(name):
        assert name == "langchain_google_genai"
        if failure == "provider":
            raise ValueError(SECRET)

    monkeypatch.setattr(web.worker, "embedding_loader", load)
    monkeypatch.setattr("app.site_embeddings.importlib.import_module", provider)
    result = preload_embeddings(web.worker.embeddings, web.worker.revision)
    assert result["success"] == (failure is None)
    assert SECRET not in caplog.text
    for page in ("/", "/qa", "/calendar"):
        assert web.client.get(page).status_code == 200
    web.model.outputs.append(answer([web.block]))
    response = post(web)
    assert web.worker.run_once()
    row = question(web.conn, response.headers["location"].split("/")[-1])
    assert row["status"] == "done" and row["step"] == "done"
    assert len(calls) == (2 if failure == "loader" else 1)


def test_question_during_preload_shares_index_loader(web, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.site_embeddings import preload_embeddings

    entered, release = threading.Event(), threading.Event()
    original = web.worker.embedding_loader
    calls = []

    def load(revision):
        calls.append(revision)
        entered.set()
        assert release.wait(5)
        return original(revision)

    monkeypatch.setattr(web.worker, "embedding_loader", load)
    monkeypatch.setattr("app.site_embeddings.importlib.import_module", lambda _: None)
    web.model.outputs.append(answer([web.block]))
    with ThreadPoolExecutor(2) as pool:
        warm = pool.submit(
            preload_embeddings, web.worker.embeddings, web.worker.revision
        )
        assert entered.wait(5)
        response = post(web)
        index = pool.submit(web.worker.indexer.loader, web.worker.revision)
        release.set()
        assert web.worker.run_once()
        assert warm.result()["success"]
        assert index.result()[0] is web.worker.embeddings.load(web.worker.revision)[0]
    assert len(calls) == 1
    assert (
        question(web.conn, response.headers["location"].split("/")[-1])["status"]
        == "done"
    )


def test_preparing_box_follows_loaded_state(web):
    web.worker._preload_thread = Mock(is_alive=lambda: True)
    page = web.client.get("/qa")
    assert 'class="qa-preparing"' in page.text
    assert page.text.index('class="qa-preparing"') < page.text.index('class="qa-form"')
    web.worker.embeddings.load(web.worker.revision)
    assert 'class="qa-preparing"' not in web.client.get("/qa").text
    web.worker.embeddings.loaded = None
    web.app.state.read_only = True
    assert 'class="qa-preparing"' not in web.client.get("/qa").text


@pytest.mark.parametrize("state", ["disabled", "finished", "stopped"])
def test_preparing_box_hidden_without_pending_preload(web, state):
    if state == "finished":
        web.worker._preload_thread = Mock(is_alive=lambda: False)
    elif state == "stopped":
        web.worker._preload_thread = Mock(is_alive=lambda: True)
        web.worker.close()
    assert not web.worker.preparing
    assert 'class="qa-preparing"' not in web.client.get("/qa").text
