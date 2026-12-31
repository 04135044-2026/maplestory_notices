"""Stage-one website summaries: fake models and isolated maple_test only."""

from contextlib import contextmanager
from copy import deepcopy

import pytest
import sqlalchemy as sa
from alembic import command
from langchain_core.messages import HumanMessage
from test_player_qa import FakeChat, answer, generator
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import summary_jobs as jobs
from app import summary_worker as worker
from app.periods import FIXED_NOW
from app.player_qa import GenerationInterrupted
from app.qa_keys import KeySource
from app.qa_models import ModelError
from app.summary_checks import check_draft
from app.summary_content import PROMPT, PROMPT_FROZEN_SHA256, prepare_input
from app.summary_sources import load_contexts


@pytest.fixture
def store(summary_db):
    conn, nid, config, schema = summary_db

    @contextmanager
    def transactions():
        with conn.begin_nested():
            yield conn

    @contextmanager
    def gate():
        yield True

    return conn, nid, config, schema, transactions, gate


def create_worker(store, outputs=None, *, models=None, after_attempt=None):
    conn, _, _, _, transactions, gate = store
    if models is None:
        models = [FakeChat(outputs=outputs or [], calls=[])]
    seen = []

    def factory(source, on_attempt):
        gen = generator(*models)
        gen.redaction_secrets = (source.secret(),)

        def record(attempt):
            seen.append(dict(attempt))
            on_attempt(attempt)
            if after_attempt:
                after_attempt(attempt)

        gen.on_attempt = record
        return gen

    service = worker.SummaryWorker(
        conn.engine,
        transactions=transactions,
        gate=gate,
        generator_factory=factory,
        key_loader=lambda: KeySource("網站", "site-secret-test"),
        clock=lambda: FIXED_NOW,
        autostart=False,
    )
    service._recovered = True
    return service, models, seen


def outputs_for(conn, nid):
    return [
        {
            "facts": [
                {
                    "kind": "overview",
                    "text": "完成任務",
                    "block_ids": [prepare_input(c)["input"]["blocks"][-1]["id"]],
                }
            ],
            "missing_information": "",
        }
        for c in load_contexts(conn, [nid])
        if not prepare_input(c)["no_text"]
    ]


def test_pending_drafts_survive_partial_inventory_change(store, monkeypatch):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    contexts = load_contexts(conn, [nid])
    remaining = [c for c in contexts if not prepare_input(c)["no_text"]][-1:]
    monkeypatch.setattr(jobs, "load_contexts", lambda *_: remaining)
    items = jobs.inventory(conn, [nid])
    assert all(c["category"] == "pending_review" for c in items)
    assert sum(c["estimated_calls"] for c in items) == 0
    assert jobs.submit(conn, nid, FIXED_NOW) == ident
    assert not service.run_once()


def test_only_changed_method_is_generated_again(store, monkeypatch):
    conn, nid, *_ = store
    first = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    contexts = deepcopy(load_contexts(conn, [nid]))
    changed = next(c for c in contexts if not prepare_input(c)["no_text"])
    changed["blocks"][-1]["text"] += " 新增限制"
    monkeypatch.setattr(jobs, "load_contexts", lambda *_: contexts)
    items = jobs.inventory(conn, [nid])
    assert sum(c["estimated_calls"] for c in items) == 1
    ident = jobs.submit(conn, nid, FIXED_NOW)
    assert ident != first
    resumed, models, _ = create_worker(store, outputs_for(conn, nid))
    resumed.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
    assert len(models[0].calls) == 1


def table_rows(conn, table):
    return [
        dict(r)
        for r in conn.execute(sa.select(table).order_by(*table.primary_key)).mappings()
    ]


def test_checks_normalization_citations_and_preserve_draft():
    record = {
        "input": {
            "blocks": [
                {"id": "a", "text": "周六完成可得１，２００點，星星（特殊）！"},
                {"id": "b", "text": "每人僅限一次，無法交易"},
            ]
        },
        "facts": [
            {"kind": "reward", "text": "星星 特殊", "block_ids": ["a"]},
            {
                "kind": "limits",
                "text": "星期六可得1200點，一週一次",
                "block_ids": ["a"],
            },
        ],
        "missing_information": "",
        "rejected_facts": [],
    }
    before = deepcopy(record)
    assert check_draft(record) == [
        {"code": "restriction", "block_id": "b", "label": "可能漏掉限制"}
    ]
    assert record == before
    record["facts"][1]["text"] = "週二可得1201點"
    record["facts"].append({"kind": "uncertain", "text": "待確認", "block_ids": ["a"]})
    record["facts"].append({"kind": "reward", "text": "另種獎勵", "block_ids": ["a"]})
    record["rejected_facts"] = [
        {"kind": "steps", "text": "壞引用", "block_ids": ["missing"]}
    ]
    codes = {r["code"] for r in check_draft(record)}
    assert codes == {
        "restriction",
        "number",
        "weekday",
        "uncertain",
        "reward",
        "citation",
    }
    record["facts"] = []
    record["missing_information"] = "語意不清"
    assert "uncertain" in {r["code"] for r in check_draft(record)}


def test_checks_numbers_are_tokens_and_only_cited_sources_count():
    record = {
        "input": {
            "blocks": [{"id": "a", "text": "150次"}, {"id": "b", "text": "50次"}]
        },
        "facts": [{"kind": "limits", "text": "50次", "block_ids": ["a"]}],
    }
    assert any(
        r["code"] == "number" and r["values"] == ["50"] for r in check_draft(record)
    )


def test_generator_hook_covers_retries_fallbacks_and_default_is_unchanged():
    primary = FakeChat(outputs=[ModelError(429)] * 3, calls=[])
    fallback = FakeChat(outputs=[answer(["a"])], calls=[])
    gen = generator(primary, fallback)
    checks = []
    gen.before_request = lambda: checks.append(len(primary.calls) + len(fallback.calls))
    gen.generate([HumanMessage("test")])
    assert checks == [0, 1, 2, 3]
    plain = generator(FakeChat(outputs=[answer(["a"])], calls=[]))
    assert plain.before_request is None
    assert plain.generate([])[0].facts[0].block_ids == ["a"]


@pytest.mark.parametrize("cancel_at", [1, 3])
def test_generator_hook_cancellation_prevents_retry_or_fallback(cancel_at):
    models = [
        FakeChat(outputs=[ModelError(429)] * 3, calls=[]),
        FakeChat(outputs=[answer(["a"])], calls=[]),
    ]
    gen = generator(*models)
    recorded = []
    gen.on_attempt = recorded.append

    def control():
        if len(recorded) == cancel_at:
            raise GenerationInterrupted()

    gen.before_request = control
    with pytest.raises(GenerationInterrupted):
        gen.generate([])
    assert len(recorded) == cancel_at
    assert not models[1].calls


def test_inventory_constant_queries_read_only_and_no_writes(store):
    conn, nid, *_ = store
    seen = []

    def count(*args):
        seen.append(args[2])

    sa.event.listen(conn, "before_cursor_execute", count)
    try:
        before = {name: table_rows(conn, t) for name, t in m.metadata.tables.items()}
        seen.clear()
        items = jobs.inventory(conn, [nid])
        first = len(seen)
        seen.clear()
        assert jobs.inventory(conn, [nid, nid]) == items
        assert len(seen) == first
        assert all(s.lstrip().upper().startswith("SELECT") for s in seen)
        assert items and all(c["category"] == "not_generated" for c in items)
        assert sum(c["estimated_calls"] for c in items) == len(outputs_for(conn, nid))
        assert jobs.inventory(conn, [nid], read_only=True) == []
        assert {
            name: table_rows(conn, t) for name, t in m.metadata.tables.items()
        } == before
    finally:
        sa.event.remove(conn, "before_cursor_execute", count)


def test_inventory_excludes_date_groups_using_own_sources(store, monkeypatch):
    conn, nid, *_ = store
    contexts = load_contexts(conn, [nid])
    c = contexts[0]
    c.update(
        has_summary=False,
        blocks=[
            {"id": "shared", "text": "不含日期的共用文字"},
            {"id": "own", "text": "2/1\n獎勵甲\n2/2\n獎勵乙"},
        ],
        own_source_ids=["own"],
    )
    monkeypatch.setattr(jobs, "load_contexts", lambda *_: [c])
    monkeypatch.setattr(
        jobs,
        "database_timelines",
        lambda *_, official_only: {
            (c["activity_id"], c["method_id"]): {
                "participation": {
                    "start": {"date": "2026-02-01"},
                    "end": {"date": "2026-02-02"},
                }
            }
        },
    )
    item = jobs.inventory(conn, [nid])[0]
    assert item["category"] == "not_needed" and item["estimated_calls"] == 0
    with pytest.raises(ValueError):
        jobs.submit(conn, nid, FIXED_NOW)


def test_generation_checkpoints_and_never_changes_activity_content(store):
    from app.notes import activity_note

    conn, nid, *_ = store
    contexts = load_contexts(conn, [nid])
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.activities)) > 0
    before = {
        name: table_rows(conn, t)
        for name, t in m.metadata.tables.items()
        if name not in {"summary_jobs", "summary_drafts", "model_calls"}
    }
    notes = {
        c["activity_id"]: activity_note(conn, c["activity_id"], now=FIXED_NOW)
        for c in contexts
    }
    ident = jobs.submit(conn, nid, FIXED_NOW)
    assert jobs.submit(conn, nid, FIXED_NOW) == ident
    service, models, seen = create_worker(store, outputs_for(conn, nid))
    assert service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "done" and state["processed"] == state["total"]
    assert len(state["drafts"]) == len(contexts)
    assert any(d["record"]["status"] == "no_text" for d in state["drafts"])
    assert all(
        d["record"]["prompt_hash"] == PROMPT_FROZEN_SHA256 for d in state["drafts"]
    )
    assert (
        len(seen)
        == len(models[0].calls)
        == sum(not prepare_input(c)["no_text"] for c in contexts)
    )
    assert sum(c["estimated_calls"] for c in jobs.inventory(conn, [nid])) == 0
    calls = table_rows(conn, m.model_calls)
    assert len(calls) == len(seen) and all(c["purpose"] == "摘要產生" for c in calls)
    assert all(c["key_source"] == "網站" for c in calls)
    assert "site-secret-test" not in str(calls) + str(state)
    assert {
        name: table_rows(conn, m.metadata.tables[name]) for name in before
    } == before
    assert {aid: activity_note(conn, aid, now=FIXED_NOW) for aid in notes} == notes
    assert not service.run_once()
    assert jobs.submit(conn, nid, FIXED_NOW) == ident
    assert jobs.resume(conn, ident, FIXED_NOW) == ident
    assert not service.run_once()
    assert PROMPT and PROMPT_FROZEN_SHA256


@pytest.mark.parametrize("last", [{"bad": "invalid"}, None])
def test_parse_failure_only_retries_once(store, last):
    conn, nid, *_ = store
    values = outputs_for(conn, nid)
    outputs = [{"bad": "invalid"}, last or values[0], *values[1:]]
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store, outputs)
    service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "done"
    drafts = [d for d in state["drafts"] if d["record"]["status"] == "failed"]
    assert len(drafts) == (2 if last else 1)
    assert len(models[0].calls) == len(values) + 1


@pytest.mark.parametrize("status,requests", [(402, 1), (429, 18)])
def test_quota_semantics_full_generation_and_resume(store, status, requests):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    models = [
        FakeChat(outputs=[ModelError(status)] * 9, calls=[]),
        FakeChat(outputs=[ModelError(status)] * 9, calls=[]),
    ]
    service, models, seen = create_worker(store, models=models)
    service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "stopped" and str(status) in state["message"]
    assert len(seen) == requests
    assert all(
        not d["record"]["terminal"]
        for d in state["drafts"]
        if d["record"]["status"] == "failed"
    )
    from app.dashboard import failed_summaries

    assert failed_summaries(conn, jobs.inventory(conn))
    previous = table_rows(conn, m.summary_drafts)
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.db import Database
    from app.main import create_app, search_connection

    app = create_app(Settings(_env_file=None), database=Database())
    app.dependency_overrides[search_connection] = lambda: conn
    client = TestClient(app)
    for path in ("/summaries", f"/summaries/{ident}"):
        html = client.get(path).text
        assert f"（{status}）" not in html and "複製給 Claude" in html
        assert ("額度不足" if status == 402 else "流量限制") in html
    jobs.resume(conn, ident, FIXED_NOW)
    resumed, _, _ = create_worker(store, outputs_for(conn, nid))
    resumed.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
    assert not failed_summaries(conn, jobs.inventory(conn))
    assert all(r in table_rows(conn, m.summary_drafts) for r in previous)


def test_stop_after_request_prevents_parse_retry_and_resume_only_missing(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    values = outputs_for(conn, nid)
    stopped = []

    def stop_after(attempt):
        if not stopped:
            stopped.append(True)
            jobs.stop(conn, ident, FIXED_NOW)

    service, models, _ = create_worker(
        store, [values[0], *values[1:]], after_attempt=stop_after
    )
    service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "stopped"
    assert state["processed"] == len(state["drafts"]) >= 1
    assert len(models[0].calls) == 1
    saved = table_rows(conn, m.summary_drafts)
    jobs.resume(conn, ident, FIXED_NOW)
    resumed, models, _ = create_worker(store, values[1:])
    resumed.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
    assert len(models[0].calls) == len(values) - 1
    assert all(r in table_rows(conn, m.summary_drafts) for r in saved)


@pytest.mark.parametrize("error", [ModelError(429), {"bad": "invalid"}])
def test_stop_during_failure_leaves_method_unfinished_and_not_counted(store, error):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, seen = create_worker(
        store, [error], after_attempt=lambda _: jobs.stop(conn, ident, FIXED_NOW)
    )
    service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "stopped"
    assert state["processed"] == len(state["drafts"])
    assert len(seen) == len(models[0].calls) == 1
    assert all(d["record"]["status"] == "no_text" for d in state["drafts"])
    jobs.resume(conn, ident, FIXED_NOW)
    resumed, _, _ = create_worker(store, outputs_for(conn, nid))
    resumed.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"


def test_restart_interrupts_queued_and_running_without_models(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store)
    service.recover()
    assert jobs.progress(conn, ident)["status"] == "interrupted"
    assert not service.run_once() and not models[0].calls
    jobs.resume(conn, ident, FIXED_NOW)
    conn.execute(
        m.summary_jobs.update()
        .where(m.summary_jobs.c.id == ident)
        .values(status="running")
    )
    service.recover()
    assert jobs.progress(conn, ident)["status"] == "interrupted"
    assert not service.run_once() and not models[0].calls


def test_readonly_commands_and_worker_do_nothing(store):
    conn, nid, *_ = store
    for operation, ident in (
        (jobs.submit, nid),
        (jobs.resume, "missing"),
        (jobs.stop, "missing"),
    ):
        with pytest.raises(PermissionError):
            operation(conn, ident, FIXED_NOW, read_only=True)
    assert jobs.progress(conn, "missing", read_only=True) is None
    service, models, _ = create_worker(store)
    service.read_only = True
    service.start()
    service.recover()
    assert not service.run_once() and not models[0].calls and service._thread is None


def test_gate_prevents_second_worker(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store)

    @contextmanager
    def unavailable():
        yield False

    service.gate = unavailable
    assert not service.run_once() and not models[0].calls
    assert jobs.progress(conn, ident)["status"] == "queued"


def test_0029_downgrade_upgrade_and_nonempty_guard(store):
    conn, nid, config, schema, *_ = store
    command.downgrade(config, "0028_calendar_exports")
    assert not jobs.available(conn)
    command.upgrade(config, "head")
    assert jobs.available(conn)
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    before = jobs.progress(conn, ident)
    with conn.begin_nested():
        with pytest.raises(ValueError, match="preserved"):
            command.downgrade(config, "0028_calendar_exports")
    assert jobs.progress(conn, ident) == before
    assert sa.inspect(conn).has_table("summary_drafts", schema=schema)


def test_questions_finish_before_initial_retry_and_fallback_requests(
    store, monkeypatch
):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    values = outputs_for(conn, nid)
    conn.execute(
        m.qa_questions.insert().values(
            id="priority",
            question="先處理問題",
            status="pending",
            asked_at=FIXED_NOW,
            now=FIXED_NOW,
            key_source="網站",
        )
    )
    events = []

    def queue_again(attempt):
        # Each completed request lets a new player question join the queue.
        assert conn.scalar(sa.select(m.qa_questions.c.status)) == "done"
        events.append("summary")
        conn.execute(m.qa_questions.update().values(status="pending"))

    models = [
        FakeChat(outputs=[ModelError(429)] * (3 * len(values)), calls=[]),
        FakeChat(outputs=values, calls=[]),
    ]
    service, models, seen = create_worker(
        store, models=models, after_attempt=queue_again
    )

    def finish_question(_):
        status = conn.scalar(sa.select(m.qa_questions.c.status))
        if status == "pending":
            conn.execute(m.qa_questions.update().values(status="running"))
        elif status == "running":
            conn.execute(m.qa_questions.update().values(status="done"))
            events.append("question")
        else:
            pytest.fail("Unexpected wait with no pending question")
        return False

    monkeypatch.setattr(service._stop, "wait", finish_question)
    service.run_once()
    # The primary exhausts its retries; each following method also falls back.
    assert len(models[0].calls) >= 3 and models[1].calls
    assert len(seen) == len(events) // 2
    assert events == [item for _ in seen for item in ("question", "summary")]
    assert jobs.progress(conn, ident)["status"] == "done"


def test_no_text_needs_no_key_or_model(store):
    conn, nid, *_ = store
    from test_summary_apply import records

    from app.summary_apply import apply_activity

    contexts, rows = records(conn, nid)
    for aid in {c["activity_id"] for c in contexts}:
        selected = [r for r in rows if r["activity_id"] == aid]
        if any(r["status"] != "no_text" for r in selected):
            apply_activity(conn, aid, selected, FIXED_NOW)
    pending = jobs.inventory(conn, [nid])
    assert pending and all(c["estimated_calls"] == 0 for c in pending)
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store)
    service.key_loader = lambda: pytest.fail("No key needed for no_text")
    service.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
    assert not models[0].calls


def test_valid_summaries_added_while_queued_are_not_regenerated(store):
    from test_summary_apply import records

    from app.summary_apply import apply_activity

    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    contexts, rows = records(conn, nid)
    for aid in {c["activity_id"] for c in contexts}:
        apply_activity(
            conn, aid, [r for r in rows if r["activity_id"] == aid], FIXED_NOW
        )
    summaries = table_rows(conn, m.method_summaries)
    facts = table_rows(conn, m.facts)
    assert summaries and facts
    assert jobs.inventory(conn, [nid]) == []
    service, models, _ = create_worker(store)
    service.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
    assert not models[0].calls
    assert table_rows(conn, m.method_summaries) == summaries
    assert table_rows(conn, m.facts) == facts


def test_old_summaries_classified_updated_and_preserved_until_apply(store):
    from test_summary_apply import HTML, records, reimport

    from app.summary_apply import apply_activity

    conn, nid, *_ = store
    contexts, rows = records(conn, nid)
    for aid in {c["activity_id"] for c in contexts}:
        apply_activity(
            conn, aid, [r for r in rows if r["activity_id"] == aid], FIXED_NOW
        )
    before = table_rows(conn, m.method_summaries)
    assert before
    reimport(conn, HTML.replace("測試幣十枚", "測試幣二十枚"))
    pending = jobs.inventory(conn, [nid])
    assert pending and all(c["category"] == "official_updated" for c in pending)
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
    assert models[0].calls
    assert table_rows(conn, m.method_summaries) == before


def test_quota_count_survives_interruption_and_releases_after_logged_stop(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, seen = create_worker(
        store,
        models=[
            FakeChat(outputs=[ModelError(429)] * 3, calls=[]),
            FakeChat(outputs=[ModelError(429)] * 3, calls=[]),
        ],
    )
    original = service._cancelled

    def stop_after_checkpoint(job_id):
        state = jobs.progress(conn, job_id)
        if state["quota_tail"] == 1:
            jobs.stop(conn, job_id, FIXED_NOW)
        original(job_id)

    service._cancelled = stop_after_checkpoint
    service.run_once()
    assert len(seen) == 6 and jobs.progress(conn, ident)["quota_tail"] == 1
    jobs.resume(conn, ident, FIXED_NOW)
    resumed, _, seen = create_worker(
        store,
        models=[
            FakeChat(outputs=[ModelError(429)] * 6, calls=[]),
            FakeChat(outputs=[ModelError(429)] * 6, calls=[]),
        ],
    )
    resumed.run_once()
    state = jobs.progress(conn, ident)
    assert len(seen) == 12 and state["status"] == "stopped"
    assert state["quota_tail"] == 0 and state["quota_epoch"] == 1
    jobs.resume(conn, ident, FIXED_NOW)
    values = outputs_for(conn, nid)
    released, _, seen = create_worker(store, [ModelError(503)] * 3 + values)
    released.run_once()
    assert len(seen) == 3 + len(values)
    assert jobs.progress(conn, ident)["status"] == "done"


def test_key_is_redacted_in_failed_and_successful_drafts(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    values = outputs_for(conn, nid)
    error = ModelError(503)
    error.args = ("echo site-secret-test",)
    for value in values:
        value["facts"][0]["text"] += " site-secret-test"
    service, _, _ = create_worker(store, [error, *values])
    service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "done"
    assert "site-secret-test" not in str(state) + str(table_rows(conn, m.model_calls))
    assert "[已遮蔽]" in str(state)


def test_call_record_failure_stops_before_next_request(store, monkeypatch):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)

    class BrokenRecorder:
        def __init__(self, *args, **kwargs):
            pass

        def __call__(self, attempt):
            raise RuntimeError("Storage unavailable")

    monkeypatch.setattr(worker, "QuestionCalls", BrokenRecorder)
    service, models, seen = create_worker(store, [ModelError(429)] * 3)
    service.run_once()
    assert len(seen) == len(models[0].calls) == 1
    assert jobs.progress(conn, ident)["status"] == "failed"


def test_site_worker_rejects_visitor_key(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store)
    service.key_loader = lambda: KeySource("自備", "visitor-secret")
    service.run_once()
    state = jobs.progress(conn, ident)
    assert state["status"] == "failed" and not models[0].calls
    assert "visitor-secret" not in str(state)


def test_real_session_gate_serializes_workers(store):
    conn, *_ = store
    with worker.summary_gate(conn.engine) as first:
        assert first
        with worker.summary_gate(conn.engine) as second:
            assert not second
    with worker.summary_gate(conn.engine) as released:
        assert released


def test_resume_uses_other_active_job_for_same_notice(store):
    from test_summary_apply import HTML, reimport

    conn, nid, *_ = store
    old = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store)
    service.recover()
    reimport(conn, HTML.replace("測試幣十枚", "測試幣二十枚"))
    new = jobs.submit(conn, nid, FIXED_NOW)
    assert new != old
    assert jobs.resume(conn, old, FIXED_NOW) == new
    assert jobs.progress(conn, old)["status"] == "interrupted"


def test_inventory_query_count_stays_fixed_with_more_notices_and_methods(store):
    from test_summary_apply import HTML, URL

    from app.discovery import prepare_notice
    from app.node_backup.html import fingerprint
    from app.notice_rules import pin_rules
    from app.row_writer import write_rows

    conn, nid, *_ = store
    queries = []

    def count(*args):
        queries.append(args[2])

    sa.event.listen(conn, "before_cursor_execute", count)
    try:
        initial = jobs.inventory(conn)
        first = len(queries)
        url = URL.replace("E99991111", "E99991112")
        extra = fingerprint(url)[:24]
        conn.execute(
            m.notices.insert().values(id=extra, url=url, title="More", kind="version")
        )
        pin_rules(conn, [extra], "v2")
        html = HTML.replace("<h3>Beta</h3>", "<h3>Extra</h3><p>新獎勵</p><h3>Beta</h3>")
        rows, _ = prepare_notice(
            url, {"title": "More", "html": html}, FIXED_NOW, rule_version="v2"
        )
        write_rows(conn, rows)
        queries.clear()
        expanded = jobs.inventory(conn)
        assert len(expanded) > len(initial)
        assert {c["notice_id"] for c in expanded} == {nid, extra}
        assert len(queries) == first
        jobs.submit(conn, nid, FIXED_NOW)
        service, _, _ = create_worker(store, outputs_for(conn, nid))
        service.run_once()
        assert conn.scalar(sa.select(sa.func.count()).select_from(m.summary_drafts))
        queries.clear()
        jobs.inventory(conn)
        assert len(queries) == first
    finally:
        sa.event.remove(conn, "before_cursor_execute", count)


def test_agent_activity_with_current_methods_is_excluded(store):
    from app.summary_sources import contexts_from_rows

    conn, nid, *_ = store
    original = load_contexts(conn, [nid])[0]
    aid = original["activity_id"]
    activity = dict(
        conn.execute(sa.select(m.activities).where(m.activities.c.id == aid))
        .mappings()
        .one()
    )
    version = dict(
        conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.id == original["activity_version_id"]
            )
        )
        .mappings()
        .one()
    )
    methods = table_rows(conn, m.methods)
    links = table_rows(conn, m.method_blocks)
    blocks = table_rows(conn, m.original_blocks)
    notices = table_rows(conn, m.notices)
    assert methods and links and blocks and notices
    assert contexts_from_rows(notices, [activity], [version], methods, links, blocks)
    activity["id"] = "agent-" + aid
    version["activity_id"] = activity["id"]
    # A current source-backed method is excluded solely by the activity prefix.
    assert (
        contexts_from_rows(notices, [activity], [version], methods, links, blocks) == []
    )


@pytest.mark.parametrize("initial_failure", [False, True])
def test_regenerate_one_method_preserves_old_until_success(store, initial_failure):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(
        store, [{"bad": "invalid"}] * 20 if initial_failure else outputs_for(conn, nid)
    )
    service.run_once()
    old = next(
        d
        for d in jobs.progress(conn, ident)["drafts"]
        if d["status"] == ("failed" if initial_failure else "ready")
        and d["record"]["status"] != "no_text"
    )
    retry = jobs.regenerate(conn, old["id"], FIXED_NOW)
    assert retry != ident
    failed, _, _ = create_worker(store, [{"bad": "invalid"}] * 2)
    failed.run_once()
    assert (
        conn.scalar(
            sa.select(m.summary_drafts.c.status).where(
                m.summary_drafts.c.id == old["id"]
            )
        )
        == old["status"]
    )
    new_failed = next(
        d for d in jobs.progress(conn, retry)["drafts"] if d["status"] == "failed"
    )
    retry2 = jobs.regenerate(conn, new_failed["id"], FIXED_NOW)
    success, models, _ = create_worker(store, outputs_for(conn, nid))
    success.run_once()
    assert len(models[0].calls) == 1
    assert (
        conn.scalar(
            sa.select(m.summary_drafts.c.status).where(
                m.summary_drafts.c.id == old["id"]
            )
        )
        == "superseded"
    )
    assert jobs.progress(conn, retry2)["status"] == "done"
    from app.dashboard import failed_summaries

    remaining = [
        r
        for r in jobs.inventory(conn)
        if r["category"] in {"not_generated", "official_updated"}
    ]
    assert bool(failed_summaries(conn, jobs.inventory(conn))) == bool(remaining)


def test_regeneration_resume_preserves_scope_and_marker(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    drafts = jobs.progress(conn, ident)["drafts"]
    old = next(d for d in drafts if d["record"]["status"] == "generated")
    retry = jobs.regenerate(conn, old["id"], FIXED_NOW)
    expected = conn.scalar(
        sa.select(m.summary_jobs.c.contexts).where(m.summary_jobs.c.id == retry)
    )
    jobs.stop(conn, retry, FIXED_NOW)
    jobs.resume(conn, retry, FIXED_NOW)
    actual = conn.scalar(
        sa.select(m.summary_jobs.c.contexts).where(m.summary_jobs.c.id == retry)
    )
    assert actual == expected
    service, models, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    assert len(models[0].calls) == 1


def test_apply_failure_isolated_to_activity(store, monkeypatch, caplog):
    from app import summary_review

    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    drafts = jobs.progress(conn, ident)["drafts"]
    aids = {d["record"]["activity_id"] for d in drafts}
    assert len(aids) > 1
    failed = sorted(aids)[0]
    original = summary_review.apply_activity

    def apply(connection, aid, records, now):
        result = original(connection, aid, records, now)
        if aid == failed:
            raise RuntimeError("database failure api_key=secret-test-key")
        return result

    monkeypatch.setattr(summary_review, "apply_activity", apply)
    results = summary_review.apply_selected(conn, [d["id"] for d in drafts], FIXED_NOW)
    assert any(r["applied"] for r in results)
    assert any(r["reason"] == "failed" for r in results)
    assert "Summary activity" in caplog.text and failed in caplog.text
    assert "database failure" in caplog.text
    assert "secret-test-key" not in caplog.text
    assert not conn.scalar(
        sa.select(sa.func.count())
        .select_from(m.method_summaries)
        .where(m.method_summaries.c.activity_id == failed)
    )
    assert all(
        conn.scalar(
            sa.select(m.summary_drafts.c.status).where(m.summary_drafts.c.id == d["id"])
        )
        == "ready"
        for d in drafts
        if d["record"]["activity_id"] == failed
    )


def test_control_rechecks_interval_after_question_wait():
    events = []
    model = FakeChat(outputs=[answer()], calls=[])
    gen = generator(model)

    class Limiter:
        def wait(self):
            events.append("interval")

    gen.limiter = Limiter()

    def control():
        events.append("control")
        return len(events) == 2

    gen.before_request = control
    gen.generate([HumanMessage(content="test")])
    assert events == ["interval", "control", "interval", "control"]


def test_first_acquired_gate_recovers_jobs_after_startup_contention(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, models, _ = create_worker(store, outputs_for(conn, nid))
    original = service.gate

    @contextmanager
    def busy():
        yield False

    service.gate = busy
    service._recovered = False
    service.recover()
    assert jobs.progress(conn, ident)["status"] == "queued"
    service.gate = original
    assert not service.run_once()
    assert jobs.progress(conn, ident)["status"] == "interrupted"
    assert not models[0].calls


def test_queued_stop_is_immediate_and_resume_clears_request(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    jobs.stop(conn, ident, FIXED_NOW)
    assert jobs.progress(conn, ident)["status"] == "stopped"
    assert jobs.resume(conn, ident, FIXED_NOW) == ident
    state = jobs.progress(conn, ident)
    assert state["status"] == "queued" and not state["stop_requested"]


def test_review_apply_and_stale_results(store):
    from test_summary_apply import HTML, reimport

    from app.summary_review import apply_selected, reject

    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    drafts = jobs.progress(conn, ident)["drafts"]
    chosen = next(d for d in drafts if d["context"]["method_name"] == "Alpha")
    result = apply_selected(conn, [chosen["id"]], FIXED_NOW)
    assert result[0]["applied"]
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.method_summaries)) > 0
    assert (
        conn.scalar(
            sa.select(m.summary_drafts.c.status).where(
                m.summary_drafts.c.id == chosen["id"]
            )
        )
        == "applied"
    )
    remaining = next(d for d in drafts if d["context"]["method_name"] == "Beta")
    reimport(conn, HTML.replace("每週領取一次", "每週領取兩次"))
    result = apply_selected(conn, [remaining["id"]], FIXED_NOW)
    assert not result[0]["applied"]
    reject(conn, remaining["id"])
    with pytest.raises(ValueError):
        apply_selected(conn, [remaining["id"]], FIXED_NOW)


def test_summary_pages_get_is_free_and_private(store, settings, tmp_path):
    from fastapi.testclient import TestClient

    from app.db import Database
    from app.main import create_app, search_connection
    from app.summary_routes import summary_transactions

    conn, nid, _, _, transactions, _ = store
    service, models, _ = create_worker(store, outputs_for(conn, nid))
    app = create_app(settings, database=Database(), summary_worker=service)
    app.dependency_overrides[search_connection] = lambda: conn
    app.dependency_overrides[summary_transactions] = lambda: transactions
    with TestClient(app) as client:
        initial = client.get("/summaries")
        assert initial.status_code == 200
        response = client.post(
            "/summaries/action", data={"action": "submit", "id": nid}
        )
        assert response.status_code == 200
        assert not models[0].calls
        service.run_once()
        page = client.get(response.url).text
        assert "summary-columns" in page and "apply-summary" in page
        from bs4 import BeautifulSoup

        rendered = BeautifulSoup(page, "html.parser")
        for draft in jobs.progress(conn, str(response.url).rsplit("/", 1)[-1])[
            "drafts"
        ]:
            own = draft["context"]["own_source_ids"]
            first = next(
                (b["id"] for b in draft["context"]["blocks"] if b["id"] in own), ""
            )
            assert (
                rendered.find(id=f"method-{draft['id']}")["data-start-source"]
                == f"source-{draft['id']}-{first}"
            )
        import os
        from pathlib import Path

        browser_output = Path(os.environ.get("SITE_SUMMARY_PREVIEW_DIR", str(tmp_path)))
        browser_output.mkdir(parents=True, exist_ok=True)
        (browser_output / "review.html").write_text(page, encoding="utf-8")
        (browser_output / "home.html").write_text(initial.text, encoding="utf-8")
        (browser_output / "pending.html").write_text(
            client.get("/summaries").text, encoding="utf-8"
        )
        assert "更新進度" in page and "個要注意" in page
        assert client.get("/summary-review.js").status_code == 200
        for status, label in [
            ("running", "停止"),
            ("stopped", "繼續"),
            ("interrupted", "繼續"),
            ("failed", "繼續"),
        ]:
            conn.execute(
                m.summary_jobs.update()
                .where(m.summary_jobs.c.id == str(response.url).rsplit("/", 1)[-1])
                .values(status=status)
            )
            state_page = client.get(response.url).text
            assert label in state_page
            (browser_output / (status + ".html")).write_text(
                state_page, encoding="utf8"
            )
        assert not models[0].calls or len(models[0].calls) == sum(
            not prepare_input(c)["no_text"] for c in load_contexts(conn, [nid])
        )
        assert "site-secret-test" not in page
        app.state.read_only = True
        assert client.get("/summaries").status_code == 404
        assert client.post(
            "/summaries/action", data={"action": "submit", "id": nid}
        ).status_code in {403, 404}


def test_review_layout_synthetic_page(tmp_path):
    import os
    from pathlib import Path

    from bs4 import BeautifulSoup

    from app.main import templates

    drafts = []
    for index in range(3):
        blocks = [
            {"id": "shared", "text": "共用條款\n" * 100},
            {"id": "own", "text": "方法自己的標題"},
            {"id": "body", "text": "方法限制\n" * 180},
        ]
        if index == 1:
            blocks = [{"id": "own", "text": "短原文"}]
        if index == 0:
            blocks.append(
                {
                    "id": "table",
                    "text": "表格",
                    "original_structure": {"rows": [["欄位" for _ in range(40)]]},
                }
            )
        name = f"方法 {index}"
        drafts.append(
            dict(
                id=str(index),
                status="ready",
                checks=[{}] if index == 0 else [],
                context=dict(
                    activity_name=name if index == 1 else "活動",
                    method_name=name,
                    blocks=blocks,
                    own_source_ids=["own", "body"] if index != 2 else [],
                ),
                start_source="own" if index != 2 else "",
                hints=[],
                diff="",
                record=dict(status="ok"),
                numbers={"body": 3},
                fact_groups=[
                    (
                        "limits",
                        [
                            dict(
                                text=f"草稿限制 {number}，逐項核對官方說明。",
                                block_ids=["own" if index == 1 else "body"],
                            )
                            for number in range(80)
                        ],
                    )
                ],
            )
        )
    page = templates.env.get_template("summary_review.html").render(
        notice_title="合成公告",
        attention=1,
        drafts=drafts,
        job=dict(id="synthetic", status="done", processed=3, total=3, message=""),
    )
    soup = BeautifulSoup(page, "html.parser")
    assert len(soup.select(".summary-methods a")) == 3
    assert len(soup.select(".summary-heading small")) == 2
    assert len(soup.select("input[name=draft]:checked")) == 2
    assert len(soup.select("details[open]")) == 1
    assert [
        b["id"] for b in soup.select(".summary-card")[0].select(".summary-original")
    ] == ["source-0-shared", "source-0-own", "source-0-body", "source-0-table"]
    assert soup.select_one(".summary-card")["data-start-source"] == "source-0-own"
    assert soup.select_one(".summary-columns a")["href"] == "#source-0-body"
    output = Path(os.environ.get("SITE_SUMMARY_PREVIEW_DIR", str(tmp_path)))
    output.mkdir(parents=True, exist_ok=True)
    (output / "layout.html").write_text(page, encoding="utf8")
    from copy import deepcopy

    short_drafts = deepcopy(drafts)
    short_drafts[0]["fact_groups"][0][1][:] = short_drafts[0]["fact_groups"][0][1][:1]
    (output / "layout-short.html").write_text(
        templates.env.get_template("summary_review.html").render(
            notice_title="短草稿尾端回歸",
            attention=1,
            drafts=short_drafts,
            job=dict(id="synthetic", status="done", processed=3, total=3, message=""),
        ),
        encoding="utf8",
    )
    (output / "layout-running.html").write_text(
        page.replace('data-summary-status="done"', 'data-summary-status="running"'),
        encoding="utf8",
    )
    single = templates.env.get_template("summary_review.html").render(
        notice_title="合成公告",
        attention=1,
        drafts=drafts[:1],
        job=dict(id="synthetic", status="done", processed=1, total=1, message=""),
    )
    assert not BeautifulSoup(single, "html.parser").select(".summary-methods")


def test_web_and_cli_write_identical_summary_tables(store):
    from app.summary_apply import apply_activity
    from app.summary_review import apply_selected

    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    drafts = jobs.progress(conn, ident)["drafts"]
    names = ["processing_runs", "facts", "fact_sources", "method_summaries"]
    with conn.begin_nested() as savepoint:
        for aid in {d["record"]["activity_id"] for d in drafts}:
            apply_activity(
                conn,
                aid,
                [d["record"] for d in drafts if d["record"]["activity_id"] == aid],
                FIXED_NOW,
            )
        expected = {n: table_rows(conn, m.metadata.tables[n]) for n in names}
        assert all(expected.values())
        savepoint.rollback()
    apply_selected(conn, [d["id"] for d in drafts], FIXED_NOW)
    assert {n: table_rows(conn, m.metadata.tables[n]) for n in names} == expected


def test_web_apply_preserves_populated_personal_and_official_data(store):
    from app.corrections import append_version
    from app.summary_review import apply_selected
    from app.watch import current_targets

    conn, nid, *_ = store
    context = load_contexts(conn, [nid])[0]
    aid, mid = context["activity_id"], context["method_id"]
    conn.execute(
        m.rewards.insert().values(
            id="preserved-rule-reward",
            activity_id=aid,
            method_id=mid,
            activity_version_id=context["activity_version_id"],
            snapshot_id=context["snapshot_id"],
            name="Rule reward",
        )
    )
    conn.execute(
        m.watches.insert().values(
            id=aid,
            kind="activity",
            label="Saved",
            version="official",
            seen_version="official",
        )
    )
    append_version(conn, aid, mid, "rewards", "save", "Personal reward", {}, "Alpha")
    conn.execute(
        m.infographic_versions.insert().values(
            activity_id=aid,
            big_number="1",
            number_label="test",
            advice="test",
            selected_rewards=[],
            selected_methods=[],
        )
    )
    conn.execute(
        m.split_versions.insert().values(
            notice_id=nid,
            snapshot_id=context["snapshot_id"],
            fingerprint="test",
            entries=[],
            action="remove",
            created_at=FIXED_NOW,
        )
    )
    names = [
        "periods",
        "activities",
        "rewards",
        "watches",
        "correction_versions",
        "split_versions",
        "infographic_versions",
    ]
    before = {n: table_rows(conn, m.metadata.tables[n]) for n in names}
    assert all(before.values())
    targets = current_targets(conn)
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    results = apply_selected(
        conn, [d["id"] for d in jobs.progress(conn, ident)["drafts"]], FIXED_NOW
    )
    assert any(r["applied"] for r in results)
    assert {n: table_rows(conn, m.metadata.tables[n]) for n in names} == before
    assert current_targets(conn) == targets


def test_regenerate_active_notice_explains_refusal(store):
    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    service, _, _ = create_worker(store, outputs_for(conn, nid))
    service.run_once()
    draft = next(
        d
        for d in jobs.progress(conn, ident)["drafts"]
        if d["context"]["method_name"] == "Alpha"
    )
    retry = jobs.regenerate(conn, draft["id"], FIXED_NOW)
    with pytest.raises(ValueError, match="這篇公告正在產生，完成後再重新產生"):
        jobs.regenerate(conn, draft["id"], FIXED_NOW)
    assert jobs.progress(conn, retry)["status"] == "queued"


def test_restriction_hints_ignore_only_whole_headings():
    record = {
        "input": {
            "method_name": "每週任務",
            "activity_name": "每月活動",
            "blocks": [
                {"id": "A", "text": "【每週任務】"},
                {"id": "B", "text": "每週任務"},
                {"id": "C", "text": "每月活動"},
                {"id": "D", "text": "【每週任務】每週限一次"},
            ],
        },
        "facts": [],
    }
    assert [h["block_id"] for h in check_draft(record)] == ["D"]


def test_dashboard_uses_latest_result_after_rejection(store):
    from datetime import timedelta

    from app.dashboard import failed_summaries
    from app.summary_review import reject

    conn, nid, *_ = store
    first = jobs.submit(conn, nid, FIXED_NOW)
    worker, _, _ = create_worker(store, [{"bad": "invalid"}] * 20)
    worker.run_once()
    failed = next(
        d for d in jobs.progress(conn, first)["drafts"] if d["status"] == "failed"
    )

    def failures():
        rows = [
            row
            for row in jobs.inventory(conn)
            if row["method_id"] == failed["method_id"]
        ]
        return failed_summaries(conn, rows)

    assert failures()
    retry = jobs.regenerate(conn, failed["id"], FIXED_NOW)
    success, _, _ = create_worker(store, outputs_for(conn, nid))
    success.run_once()
    ready = next(
        d for d in jobs.progress(conn, retry)["drafts"] if d["status"] == "ready"
    )
    reject(conn, ready["id"])
    assert not failures()
    # Older records can retain their failed status after a successful retry.
    conn.execute(
        m.summary_drafts.update()
        .where(m.summary_drafts.c.id == failed["id"])
        .values(status="failed", created_at=FIXED_NOW - timedelta(minutes=1))
    )
    assert not failures()
    jobs.regenerate(conn, ready["id"], FIXED_NOW)
    worker.clock = lambda: FIXED_NOW + timedelta(minutes=1)
    worker.run_once()
    assert failures()


def test_dashboard_counts_only_unresolved_stopped_methods(store, monkeypatch):
    from app.dashboard import failed_summaries

    conn, nid, *_ = store
    ident = jobs.submit(conn, nid, FIXED_NOW)
    conn.execute(
        m.summary_jobs.update()
        .where(m.summary_jobs.c.id == ident)
        .values(status="stopped")
    )
    rows = jobs.inventory(conn)
    assert failed_summaries(conn, jobs.inventory(conn))
    for current in (
        [],
        [dict(r, category="pending_review") for r in rows],
        [dict(r, category="not_needed") for r in rows],
    ):
        monkeypatch.setattr(jobs, "inventory", lambda c, current=current: current)
        assert not failed_summaries(conn, jobs.inventory(conn))
