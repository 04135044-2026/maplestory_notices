"""Only synthetic credentials; no provider requests or production database writes."""

import json

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from test_model_calls import artifact
from test_player_qa import FakeChat, generator
from test_summary_apply import summary_db as summary_db
from test_summary_generate import inputs

from app import error_redaction
from app import model_call_import as importer
from app import models as m
from app.db import Database
from app.main import create_app, search_connection
from app.qa_models import ModelError
from app.summary_generate import SummaryRun, run_identity

CONFIGURED = "configured-test-secret-123"
ENV_SECRET = "environment-test-secret-456"
SECRETS = [
    CONFIGURED,
    ENV_SECRET,
    "url-secret",
    "api-secret",
    "AIzaSynthetic_google-key",
    "bearer-secret",
    "basic-secret",
]
MESSAGE = (
    f"status=503 configured={CONFIGURED} env={ENV_SECRET} "
    "https://example.invalid/request?key=url-secret&mode=test "
    '"api_key": "api-secret" google=AIzaSynthetic_google-key '
    "Authorization: Bearer bearer-secret\nAuthorization: Basic basic-secret"
)


@pytest.fixture(autouse=True)
def fake_credentials(monkeypatch):
    monkeypatch.setattr(
        error_redaction,
        "dotenv_values",
        lambda _: {
            "GEMINI_API_KEY": CONFIGURED,
            "OTHER_API_KEY": "another-test-secret",
            "PREFIX_API_KEY": "configured-test-secret",
            "EMPTY_KEY": "",
            "GEMINI_MODEL": "safe-model",
        },
    )
    monkeypatch.setenv("OTHER_AUTH_TOKEN", ENV_SECRET)


@pytest.mark.parametrize(
    "message,secrets",
    [
        (MESSAGE, SECRETS),
        (
            "api_key='quoted-secret' API-KEY=hyphen-secret KEY: plain-secret",
            ["quoted-secret", "hyphen-secret", "plain-secret"],
        ),
        (
            '{"Authorization": "Bearer json-secret"} bearer standalone-secret',
            ["json-secret", "standalone-secret"],
        ),
        ("another-test-secret safe-model status=503", ["another-test-secret"]),
        (
            "金鑰AIzaAdjacentChinese-key 網址key=url-secret 標頭Bearer bearer-secret",
            ["AIzaAdjacentChinese-key", "url-secret", "bearer-secret"],
        ),
    ],
)
def test_configured_values_and_http_credentials_are_redacted_and_idempotent(
    message, secrets
):
    result = error_redaction.redact_error_message(message)
    assert all(secret not in result for secret in secrets)
    assert error_redaction.MASK in result
    assert error_redaction.redact_error_message(result) == result
    if "status=503" in message:
        assert "status=503" in result


@pytest.mark.parametrize(
    "tail,expected",
    [
        (CONFIGURED, "[已遮蔽]"),
        ("?key=" + "url-secret" * 8, "?key=[已遮蔽]"),
        ("Bearer " + "bearer-secret" * 8, "Bearer [已遮蔽]"),
        ("AIzaSynthetic_google-key", "[已遮蔽]"),
    ],
)
def test_redaction_precedes_the_five_hundred_character_limit(tail, expected):
    prefix = "x" * 490 + " "
    result = error_redaction.redact_error_message(prefix + tail + " trailing " * 100)
    assert result == (prefix + expected + " trailing " * 100)[:500]
    assert len(result) == 500
    assert error_redaction.redact_error_message(result) == result
    assert all(
        secret[:8] not in result
        for secret in (
            CONFIGURED,
            "url-secret",
            "bearer-secret",
            "AIzaSynthetic_google-key",
        )
    )


def test_plain_errors_unchanged_and_unreadable_configuration_fails_closed(monkeypatch):
    assert (
        error_redaction.redact_error_message("Model request failed")
        == "Model request failed"
    )

    def unreadable(_):
        raise OSError("not readable")

    monkeypatch.setattr(error_redaction, "dotenv_values", unreadable)
    assert error_redaction.redact_error_message(MESSAGE) == error_redaction.MASK


def test_generated_jsonl_and_imported_legacy_errors_never_reach_database_or_page(
    summary_db, settings, tmp_path
):
    conn, *_ = summary_db
    contexts = inputs()
    failure = ModelError(400)
    failure.args = (MESSAGE,)
    path = tmp_path / "generated"
    run = SummaryRun(
        path,
        run_identity(contexts, [["fake", "fake-0"]], 0),
        prompt_reason="Offline redaction test",
    )
    assert (
        run.generate(contexts, generator(FakeChat(outputs=[failure], calls=[])))
        == "complete"
    )
    raw = (path / "methods.jsonl").read_text(encoding="utf-8")
    assert all(secret not in raw for secret in SECRETS)
    assert "[已遮蔽]" in raw and "status=503" in raw
    # The independent import boundary must also sanitize older/untrusted JSONL.
    legacy = tmp_path / "legacy"
    row = json.loads(raw)
    row["trace"]["generation_attempts"][0]["error_message"] = MESSAGE
    artifact(legacy, attempts=row["trace"]["generation_attempts"])
    runs = [(path, "摘要產生"), (legacy, "摘要試跑")]
    assert importer.import_runs(conn, runs, apply=True)["new"] == 2
    assert importer.import_runs(conn, runs, apply=True)["existing"] == 2
    stored = list(conn.scalars(sa.select(m.model_calls.c.error_message)))
    assert all(all(secret not in message for secret in SECRETS) for message in stored)
    assert stored[0] == stored[1] == error_redaction.redact_error_message(MESSAGE)
    app = create_app(settings, database=Database())
    app.dependency_overrides[search_connection] = lambda: conn
    with TestClient(app) as client:
        page = client.get("/stats/models?period=all")
    assert page.status_code == 200
    assert all(secret not in page.text for secret in SECRETS)
    assert "[已遮蔽]" not in page.text and "status=503" not in page.text
    assert (
        "example.invalid" not in page.text and "Authorization: Bearer" not in page.text
    )
    assert "複製給 Claude" in page.text
