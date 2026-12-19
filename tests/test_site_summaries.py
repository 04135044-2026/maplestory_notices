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
        lambda *_: {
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
        == sum(c["estimated_calls"] for c in jobs.inventory(conn, [nid]))
    )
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
    previous = table_rows(conn, m.summary_drafts)
    jobs.resume(conn, ident, FIXED_NOW)
    resumed, _, _ = create_worker(store, outputs_for(conn, nid))
    resumed.run_once()
    assert jobs.progress(conn, ident)["status"] == "done"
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
