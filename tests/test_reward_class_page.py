"""Protected classification forms, one background job and visible review names."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_player_qa import FakeChat
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app import reward_class_routes as routes
from app.db import Database
from app.main import create_app, search_connection
from app.periods import FIXED_NOW
from app.player_qa import Generator, RateLimiter
from app.qa_keys import KeySource
from app.qa_models import ModelError
from app.reward_class_page import inventory, view
from app.reward_class_store import apply_models
from app.reward_class_worker import ClassWorker
from app.reward_classify import PROMPT, PROMPT_VERSION
from app.search_terms import normalize_name
from app.term_store import load_terms


@pytest.fixture
def classes(summary_db, settings, monkeypatch):
    conn, *_ = summary_db
    active = []

    @contextmanager
    def transaction():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    @contextmanager
    def gate():
        yield True

    class Chat(FakeChat):
        def _generate(self, *args, **kwargs):
            assert not active, "No application transaction may span model calls"
            return super()._generate(*args, **kwargs)

    model = Chat(outputs=[], calls=[])
    source = KeySource("網站", "class-test-secret")
    monkeypatch.setattr(routes, "site_key_source", lambda: source)
    worker = ClassWorker(
        SimpleNamespace(),
        transactions=transaction,
        gate=gate,
        clock=lambda: FIXED_NOW,
        autostart=False,
        key_loader=lambda: source,
        generator_factory=lambda key, observer: Generator(
            [("fake", "fake", model)],
            limiter=RateLimiter(0),
            sleep=lambda _: None,
            redaction_secrets=(key.secret(),),
            on_attempt=observer,
        ),
    )
    app = create_app(settings, database=Database(), class_worker=worker)
    app.dependency_overrides[search_connection] = lambda: conn
    app.dependency_overrides[routes.class_transactions] = lambda: transaction
    with TestClient(app) as client:
        client.headers["content-type"] = "application/x-www-form-urlencoded"
        yield SimpleNamespace(
            conn=conn,
            client=client,
            app=app,
            model=model,
            worker=worker,
            transaction=transaction,
            gate=gate,
        )


def job(classes):
    return dict(classes.conn.execute(sa.select(m.reward_class_jobs)).mappings().one())


def output(rows, *, fine="家具", **kwargs):
    return dict(
        items=[
            dict(id=row["id"], fine=fine, not_item=False, uncertain=False, **kwargs)
            for row in rows
        ]
    )


def test_paging_filters_normalization_method_counts_and_escaping(classes):
    insert_rewards(
        classes.conn,
        [
            "壁爐(1個)",
            "壁爐(30日)",
            "<script>alert(1)</script>",
            *[f"T{i:03}" for i in range(54)],
        ],
    )
    apply_models(
        classes.conn,
        [
            dict(name="壁爐", fine="家具", uncertain=True),
            dict(name="T001", fine="其他", not_item=True, uncertain=True),
        ],
        model="fake",
        prompt_version="test",
    )
    page = classes.client.get("/rewards/classes")
    soup = BeautifulSoup(page.text, "html.parser")
    assert (
        page.status_code == 200 and len(soup.select("tbody tr[data-reward-key]")) == 50
    )
    assert len(inventory(classes.conn)) == 56
    assert "&lt;script&gt;" in page.text and "<script>alert" not in page.text
    row = soup.select_one('[data-reward-key="壁爐"]')
    assert row and row.find_all("td")[5].text == "1"
    origin = row.select_one(".reward-class-origins a")
    assert origin and origin["href"].startswith("/activities/")
    assert origin.text == classes.conn.scalar(
        sa.select(m.activities.c.title).where(
            m.activities.c.id == origin["href"].removeprefix("/activities/")
        )
    )
    assert soup.select_one('a[rel="next"]')
    filtered = classes.client.get("/rewards/classes?uncertain=1")
    assert (
        len(
            BeautifulSoup(filtered.text, "html.parser").select(
                "tbody tr[data-reward-key]"
            )
        )
        == 2
    )
    assert "T001" in classes.client.get("/rewards/classes?source=not-item").text
    assert "壁爐" in classes.client.get("/rewards/classes?big=外觀與收藏&q=壁爐").text
    assert classes.client.get("/rewards/classes?page=0").status_code == 422
    assert classes.client.get("/rewards/classes?source=invalid").status_code == 422
    assert (
        classes.conn.scalar(sa.select(sa.func.count()).select_from(m.reward_class_jobs))
        == 0
    )


def test_corrections_clear_restore_versions_and_next_request(classes):
    insert_rewards(classes.conn, ["測試名稱"])
    apply_models(
        classes.conn,
        [dict(name="測試名稱", fine="家具", uncertain=True)],
        model="fake",
        prompt_version="test",
    )
    key = normalize_name("測試名稱")
    url = "/rewards/classes/correct"
    response = classes.client.post(
        url,
        data=dict(
            key=key, fine="活動貨幣", action="save", query="q=測試名稱&uncertain=1"
        ),
        follow_redirects=False,
    )
    assert response.status_code == 303 and "uncertain=1" in response.headers["location"]
    assert load_terms(classes.conn).classify("測試名稱")["source"] == "逐名稱修正"
    assert load_terms(classes.conn).classify("測試名稱")["big"] == "貨幣與點數"
    classes.client.post(url, data=dict(key=key, action="clear"))
    assert load_terms(classes.conn).classify("測試名稱")["fine"] == "家具"
    classes.client.post(url, data=dict(key=key, action="restore", version="1"))
    assert load_terms(classes.conn).classify("測試名稱")["fine"] == "活動貨幣"
    assert (
        classes.conn.scalar(
            sa.select(sa.func.count()).select_from(m.reward_class_corrections)
        )
        == 3
    )
    assert "還原此版" in classes.client.get("/rewards/classes").text
    assert (
        classes.client.post(
            url, data=dict(key=key, action="restore", version="999")
        ).status_code
        == 422
    )
    assert (
        classes.client.post(url, data=dict(key=key, fine="not-a-class")).status_code
        == 422
    )
    assert (
        classes.client.post(url, data=dict(key="missing", fine="其他")).status_code
        == 422
    )


def test_single_job_batches_waiting_and_immediate_results(classes):
    insert_rewards(classes.conn, [f"待分類{i:03}" for i in range(27)])
    initial = classes.client.post(
        "/rewards/classes/classify", data={}, follow_redirects=False
    )
    duplicate = classes.client.post(
        "/rewards/classes/classify", data={}, follow_redirects=False
    )
    assert (
        initial.status_code == 303
        and duplicate.headers["location"] == initial.headers["location"]
    )
    saved = job(classes)
    classes.model.outputs.extend(
        [output(saved["inputs"][:25]), output(saved["inputs"][25:])]
    )
    assert len(classes.model.calls) == 0
    waiting = classes.client.get(initial.headers["location"])
    assert 'http-equiv="refresh" content="2"' in waiting.text
    assert (
        classes.client.get(initial.headers["location"] + "/status").json()["status"]
        == "queued"
    )
    assert classes.worker.run_once()
    assert job(classes)["processed"] == 25 and job(classes)["status"] == "running"
    assert (
        classes.conn.scalar(
            sa.select(sa.func.count()).select_from(m.reward_class_models)
        )
        == 25
    )
    assert classes.worker.run_once()
    assert job(classes)["status"] == "done" and len(classes.model.calls) == 2
    assert classes.model.calls[0][0][0].content == PROMPT
    assert set(
        classes.conn.scalars(sa.select(m.reward_class_models.c.prompt_version))
    ) == {PROMPT_VERSION}
    assert not classes.worker.run_once()
    done = classes.client.get(initial.headers["location"])
    assert "分類完成" in done.text and 'http-equiv="refresh"' not in done.text
    assert not BeautifulSoup(
        classes.client.get("/rewards/classes").text, "html.parser"
    ).select(".reward-class-banner")
    assert {
        r.purpose for r in classes.conn.execute(sa.select(m.model_calls.c.purpose))
    } == {"獎勵分類"}
    assert all(
        r.startswith("reward-class:")
        for r in classes.conn.scalars(sa.select(m.model_calls.c.run_id))
    )


def test_failure_is_sanitized_and_unclassified_names_remain(classes):
    insert_rewards(classes.conn, ["失敗名稱"])
    classes.model.outputs.append(ModelError(400, "class-test-secret"))
    result = classes.client.post(
        "/rewards/classes/classify", data={}, follow_redirects=False
    )
    assert classes.worker.run_once() and job(classes)["status"] == "failed"
    assert (
        classes.conn.scalar(
            sa.select(sa.func.count()).select_from(m.reward_class_models)
        )
        == 0
    )
    assert (
        "class-test-secret" not in classes.client.get(result.headers["location"]).text
    )
    assert "複製給 Claude" in classes.client.get(result.headers["location"]).text
    assert "class-test-secret" not in str(
        classes.conn.execute(sa.select(m.model_calls)).mappings().all()
    )


def test_restart_does_not_repeat_uncertain_inflight_call(classes):
    insert_rewards(classes.conn, ["中斷名稱"])
    classes.client.post("/rewards/classes/classify", data={})
    classes.conn.execute(
        m.reward_class_jobs.update().values(status="running", step="thinking")
    )
    assert not classes.worker.run_once()
    assert job(classes)["status"] == "failed" and len(classes.model.calls) == 0
    assert (
        "分類已中斷"
        in classes.client.get(f"/rewards/classes/runs/{job(classes)['id']}").text
    )


def test_restart_preserves_completed_batch_and_invalid_output_is_reviewable(classes):
    insert_rewards(classes.conn, [f"新道具{i:02}" for i in range(26)])
    classes.client.post("/rewards/classes/classify", data={})
    saved = job(classes)
    classes.model.outputs.append(output(saved["inputs"][:25]))
    assert classes.worker.run_once()
    classes.worker._recovered = False
    assert not classes.worker.run_once()
    assert job(classes)["processed"] == 25 and job(classes)["status"] == "failed"
    assert (
        classes.conn.scalar(
            sa.select(sa.func.count()).select_from(m.reward_class_models)
        )
        == 25
    )
    assert len(classes.model.calls) == 1


def test_invalid_model_output_is_flagged_and_manual_edits_take_precedence(classes):
    insert_rewards(classes.conn, ["不合法輸出名稱"])
    classes.client.post("/rewards/classes/classify", data={})
    saved = job(classes)
    classes.model.outputs.append(output(saved["inputs"], fine="invalid"))
    assert classes.worker.run_once() and job(classes)["status"] == "done"
    resolved = load_terms(classes.conn).classify("不合法輸出名稱")
    assert (
        resolved["uncertain"] and resolved["fine"] is None and not resolved["not_item"]
    )
    classes.client.post(
        "/rewards/classes/correct",
        data=dict(key=normalize_name("不合法輸出名稱"), fine="家具", action="save"),
    )
    assert load_terms(classes.conn).classify("不合法輸出名稱")["fine"] == "家具"
    assert view(classes.conn, {})["uncertain_count"] == 0


def test_missing_key_cross_site_and_read_only_protection(classes, monkeypatch):
    insert_rewards(classes.conn, ["新名稱"])
    monkeypatch.setattr(routes, "site_key_source", lambda: None)
    soup = BeautifulSoup(classes.client.get("/rewards/classes").text, "html.parser")
    assert soup.select_one('form[action$="/classify"] button').has_attr("disabled")
    assert classes.client.post("/rewards/classes/classify", data={}).status_code == 422
    for path in ("/rewards/classes/classify", "/rewards/classes/correct"):
        assert (
            classes.client.post(
                path, data={}, headers={"sec-fetch-site": "cross-site"}
            ).status_code
            == 403
        )
    classes.app.state.read_only = True
    assert '/rewards/classes"' not in classes.client.get("/").text
    for path in (
        "/rewards/classes",
        "/rewards/classes/progress.js",
        "/rewards/classes/runs/" + "a" * 32,
    ):
        assert classes.client.get(path).status_code == 404
    assert classes.client.post("/rewards/classes/classify", data={}).status_code == 404


def test_leakage_recalculation_is_documented_without_new_model_runs():
    import json

    from app.config import ROOT

    versions = json.loads(
        (ROOT / "eval/reward-classes-prompts.json").read_text(encoding="utf-8")
    )["versions"]
    result = next(
        r for r in versions if r["version"] == "reward-class-v2-b038aeb7adea"
    )["test_result"]
    leakage = result["principles_example_leakage"]
    assert result["runs"] == 1 and len(leakage["test_ids"]) == 11
    assert (
        leakage["remaining_count"],
        leakage["remaining_big_correct"],
        leakage["remaining_fine_correct"],
    ) == (68, 67, 62)


def test_maintenance_job_preserves_existing_v2_labels(classes):
    insert_rewards(classes.conn, ["舊名稱", "新名稱"])
    apply_models(
        classes.conn,
        [dict(name="舊名稱", fine="家具", uncertain=False)],
        model="old-model",
        prompt_version="reward-class-v2-b038aeb7adea",
    )
    before = dict(
        classes.conn.execute(sa.select(m.reward_class_models)).mappings().one()
    )
    response = classes.client.post(
        "/rewards/classes/classify", data={}, follow_redirects=False
    )
    assert response.status_code == 303
    inputs = job(classes)["inputs"]
    assert [r["name"] for r in inputs] == ["新名稱"]
    classes.model.outputs.append(output(inputs))
    assert classes.worker.run_once()
    saved = {
        r["normalized_name"]: dict(r)
        for r in classes.conn.execute(sa.select(m.reward_class_models)).mappings()
    }
    assert saved[normalize_name("舊名稱")] == before
    assert saved[normalize_name("新名稱")]["prompt_version"] == PROMPT_VERSION
