"""Request credentials remain in memory; only their source is persisted."""

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic import command
from fastapi.testclient import TestClient
from test_model_calls import artifact
from test_player_qa import FakeChat, answer
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import qa_models
from app.db import Database
from app.error_redaction import redact_error_message
from app.main import create_app, search_connection
from app.model_call_import import import_runs
from app.player_qa import GenerationFailed, Generator, RateLimiter
from app.qa_call_store import QuestionCalls
from app.qa_keys import KeyRateLimiters, KeySource
from app.qa_models import ModelError
from app.row_writer import write_rows


def test_two_credentials_have_independent_limiters_and_private_repr():
    tick = [0.0]

    def sleep(seconds):
        tick[0] += seconds

    limits = KeyRateLimiters(
        lambda interval: RateLimiter(interval, sleep=sleep, clock=lambda: tick[0])
    )
    first, second = KeySource("網站", "key-one-test"), KeySource("自備", "key-two-test")
    observed = []
    for source in (first, second, first, second):
        limits.get(source, 15).wait()
        observed.append(tick[0])
    assert observed == [0, 0, 15, 15]
    assert limits.get(first, 15) is limits.get(KeySource("自備", first.secret()), 15)
    assert first.secret() not in repr(first) and second.secret() not in repr(second)


def test_model_construction_uses_this_request_key(monkeypatch):
    import langchain_google_genai

    captured = []
    monkeypatch.setattr(
        qa_models,
        "dotenv_values",
        lambda _: {
            "GEMINI_API_KEY": "site-key-test",
            "GEMINI_MODEL": "gemini-test",
            "GEMINI_FALLBACK_MODELS": "gemini-backup",
        },
    )
    monkeypatch.setattr(
        langchain_google_genai,
        "ChatGoogleGenerativeAI",
        lambda **values: captured.append(values) or object(),
    )
    for value in ("request-one-test", "request-two-test"):
        source = KeySource("自備", value)
        models, interval = qa_models.configured_models("gemini", key_source=source)
        assert len(models) == 2 and interval == 15
        assert all(row["api_key"] == value for row in captured[-2:])


def test_attempts_immediately_persist_sanitized_source_and_survive_recording_failure(
    summary_db, settings, tmp_path, caplog
):
    conn, *_ = summary_db
    secret = "custom-supplied-credential-test"
    source = KeySource("自備", secret)
    assert secret not in redact_error_message("provider echoed " + secret, (secret,))
    active = []

    @contextmanager
    def transaction():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    observer = QuestionCalls(transaction, "question-one", source)
    seen = []

    class RequestModel(FakeChat):
        def _generate(self, *args, **kwargs):
            assert not active
            seen.append(
                conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
            )
            return super()._generate(*args, **kwargs)

    error = ModelError(503)
    error.args = ("credential " + secret,)
    model = RequestModel(outputs=[error, answer(["b"])], calls=[])
    gen = Generator(
        [("fake", "fake", model)],
        limiter=RateLimiter(0),
        sleep=lambda _: None,
        redaction_secrets=(secret,),
        on_attempt=observer,
    )
    _, trace = gen.generate([])
    assert seen == [0, 1]
    rows = [dict(row) for row in conn.execute(sa.select(m.model_calls)).mappings()]
    assert len(rows) == 2 and all(
        row["key_source"] == "自備" and row["purpose"] == "玩家問答" for row in rows
    )
    assert all(row["run_id"] == "qa:question-one" for row in rows)
    assert secret not in str(rows) and secret not in json.dumps(trace)
    assert hashlib.sha256(secret.encode()).hexdigest() not in str(rows) + json.dumps(
        trace
    )
    (tmp_path / "trace.jsonl").write_text(json.dumps(trace), encoding="utf-8")
    assert secret not in (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
    app = create_app(settings, database=Database())
    app.dependency_overrides[search_connection] = lambda: conn
    with TestClient(app) as client:
        page = client.get("/stats/models?period=all")
    assert page.status_code == 200 and "自備" in page.text and secret not in page.text

    def broken(attempt):
        raise RuntimeError(secret)

    gen = Generator(
        [("fake", "fake", FakeChat(outputs=[answer(["b"])], calls=[]))],
        limiter=RateLimiter(0),
        redaction_secrets=(secret,),
        on_attempt=broken,
    )
    gen.generate([])
    assert "Model call recording failed" in caplog.text and secret not in caplog.text


def test_fatal_error_trace_and_failed_record_hide_current_key(summary_db):
    conn, *_ = summary_db
    source = KeySource("自備", "fatal-key-test")

    @contextmanager
    def transaction():
        with conn.begin_nested():
            yield conn

    error = ModelError(400)
    error.args = (source.secret(),)
    gen = Generator(
        [("fake", "fake", FakeChat(outputs=[error], calls=[]))],
        limiter=RateLimiter(0),
        redaction_secrets=(source.secret(),),
        on_attempt=QuestionCalls(transaction, "failed", source),
    )
    with pytest.raises(GenerationFailed) as caught:
        gen.generate([])
    assert source.secret() not in str(caught.value) + str(caught.value.attempts)
    assert conn.scalar(sa.select(m.model_calls.c.error_message)) == "[已遮蔽]"


def test_migration_backfills_website_source_and_protects_question_history(
    summary_db, tmp_path
):
    conn, _, config, schema = summary_db
    command.downgrade(config, "0018_model_calls")
    artifact(tmp_path)
    # Insert through the old layout before adding the new source column.
    conn.exec_driver_sql(
        f'INSERT INTO "{schema}".model_calls '
        "(run_id,target_key,attempt_number,purpose,provider,configured_model,"
        "fallback,retry,success,occurred_at,time_precision) "
        "VALUES ('legacy','',1,'摘要產生','fake','fake',false,0,true,now(),"
        "'method_completed')"
    )
    command.upgrade(config, "head")
    assert conn.scalar(sa.select(m.model_calls.c.key_source)) == "網站"
    import_runs(conn, [(tmp_path, "摘要產生")], apply=True)
    conn.execute(
        m.qa_questions.insert().values(
            id="q",
            question="test",
            status="pending",
            asked_at=datetime.now(UTC),
            now=datetime.now(UTC),
            key_source="網站",
        )
    )
    with pytest.raises(ValueError, match="Cannot remove saved QA"):
        command.downgrade(config, "0018_model_calls")
    with pytest.raises(ValueError, match="personal data"):
        write_rows(conn, {"qa_questions": {("q",): {"id": "q"}}})
