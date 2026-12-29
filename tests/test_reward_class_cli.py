"""Checkpointed batches, sanitized attempt storage and input-bound resumability."""

import json
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from test_player_qa import FakeChat
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import reward_class_cli as cli
from app.player_qa import Generator, RateLimiter
from app.qa_keys import KeySource
from app.reward_classify import PROMPT, PROMPT_VERSION


def test_check_revision_accepts_latest_migration(summary_db):
    connection, _, _, schema = summary_db
    cli.check_revision(connection, schema)


def test_batches_resume_without_duplicate_calls_or_prompt_storage(
    summary_db, tmp_path, monkeypatch
):
    conn, *_ = summary_db
    model = FakeChat(
        outputs=[
            dict(items=[dict(id="x", fine="家具", not_item=False, uncertain=False)])
        ],
        calls=[],
    )
    monkeypatch.setattr(cli, "site_key_source", lambda: KeySource("網站", "test-key"))
    monkeypatch.setattr(
        cli,
        "question_generator",
        lambda source, record: Generator(
            [("fake", "fake", model)], limiter=RateLimiter(0), on_attempt=record
        ),
    )

    @contextmanager
    def transactions():
        yield conn

    rows = [dict(id="x", name="壁爐")]
    cli.generate(rows, tmp_path, transactions)
    cli.generate(rows, tmp_path, transactions)
    assert len(model.calls) == 1
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["prompt_version"] == PROMPT_VERSION
    assert model.calls[0][0][0].content == PROMPT
    batches = cli.read_batches(tmp_path / "batches.jsonl")
    assert batches[0]["labels"][0]["fine"] == "家具"
    call = conn.execute(sa.select(m.model_calls)).mappings().one()
    assert call["purpose"] == "獎勵分類" and call["success"]
    assert call["run_id"].startswith("reward-class:")
    assert "壁爐" not in json.dumps(dict(call), default=str, ensure_ascii=False)
    with pytest.raises(ValueError, match="inputs or prompt changed"):
        cli.generate([dict(id="y", name="床")], tmp_path, transactions)


def test_invalid_structured_class_is_checkpointed_for_confirmation(
    summary_db, tmp_path, monkeypatch
):
    conn, *_ = summary_db
    model = FakeChat(
        outputs=[
            dict(
                items=[dict(id="x", fine="not-a-class", not_item=True, uncertain=False)]
            )
        ],
        calls=[],
    )
    monkeypatch.setattr(cli, "site_key_source", lambda: KeySource("網站", "test-key"))
    monkeypatch.setattr(
        cli,
        "question_generator",
        lambda source, record: Generator(
            [("fake", "fake", model)], limiter=RateLimiter(0), on_attempt=record
        ),
    )

    @contextmanager
    def transactions():
        yield conn

    cli.generate([dict(id="x", name="壁爐")], tmp_path, transactions)
    batch = cli.read_batches(tmp_path / "batches.jsonl")[0]
    assert batch["labels"][0]["uncertain"] and batch["labels"][0]["fine"] is None
    assert not batch["labels"][0]["not_item"]
    with pytest.raises(ValueError, match="service failures"):
        cli.generate(
            [dict(id="x", name="壁爐")], tmp_path, transactions, retry_service=True
        )


def test_unfinished_batch_is_not_silently_reissued(tmp_path, monkeypatch):
    model = FakeChat(outputs=[], calls=[])
    monkeypatch.setattr(cli, "site_key_source", lambda: KeySource("網站", "test-key"))
    monkeypatch.setattr(
        cli,
        "question_generator",
        lambda source, record: Generator(
            [("fake", "fake", model)], limiter=RateLimiter(0), on_attempt=record
        ),
    )
    cli.write(tmp_path / "started-0000.json", dict(batch=0, ids=["x"]))
    with pytest.raises(ValueError, match="Unfinished batch"):
        cli.generate([dict(id="x", name="壁爐")], tmp_path, None)
    assert model.calls == []


def test_old_prompt_manifest_cannot_resume_with_maintenance_prompt(
    tmp_path, monkeypatch
):
    rows = [dict(id="x", name="壁爐")]
    cli.write(
        tmp_path / "manifest.json",
        dict(
            input_sha256=cli.digest(rows),
            prompt_version="reward-class-v2-b038aeb7adea",
            prompt_sha256="b038aeb7adeaeceba06079b6283be31f8ee66732fe2b478fafb4edff1ed93f56",
            principles_sha256="1097eca309b035d499d9157a5ad652e6182a0fb63e3d1b7d87a6beef16a876d2",
            batch_size=25,
            split=None,
        ),
    )
    before = (tmp_path / "manifest.json").read_bytes()
    monkeypatch.setattr(
        cli, "site_key_source", lambda: pytest.fail("No model key may load")
    )
    with pytest.raises(ValueError, match="inputs or prompt changed"):
        cli.generate(rows, tmp_path, None)
    assert (tmp_path / "manifest.json").read_bytes() == before
