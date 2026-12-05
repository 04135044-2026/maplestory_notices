"""Attempt accounting uses fake models and isolated maple_test schemas only."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from langchain_core.messages import HumanMessage, SystemMessage
from test_player_qa import FakeChat, answer, generator
from test_summary_apply import summary_db as summary_db
from test_summary_generate import inputs, output

from app import model_call_import as importer
from app import models as m
from app.config import ROOT
from app.player_qa import GenerationFailed
from app.qa_models import ModelError
from app.row_writer import write_rows
from app.summary_generate import append


def artifact(tmp_path, *, attempts=None, method="m", time="2026-12-04T06:00:00+00:00"):
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "identity.json").write_text('{"inputs": []}', encoding="utf-8")
    row = {
        "method_id": method,
        "generated_at": time,
        "input_hash": "safe-hash",
        "input": {"text": "private original"},
        "output": {"text": "private answer"},
        "prompt": "private prompt",
        "trace": {
            "generation_attempts": attempts
            if attempts is not None
            else [
                {
                    "provider": "fake",
                    "configured_model": "test",
                    "actual_model": "actual",
                    "fallback": False,
                    "retry": 0,
                    "success": True,
                    "duration_seconds": 1.25,
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 20,
                        "total_tokens": 30,
                        "output_token_details": {"reasoning": 7},
                    },
                }
            ]
        },
    }
    append(tmp_path / "methods.jsonl", row)
    return row


@pytest.mark.parametrize("failure", [None, 503, 402])
def test_generator_attempt_start_success_retry_fallback_and_terminal_failure(failure):
    primary = FakeChat(
        outputs=[answer(["b"])] if failure is None else [ModelError(failure)] * 3,
        calls=[],
    )
    backup = FakeChat(outputs=[answer(["b"])], calls=[])
    before = datetime.now(UTC)
    if failure == 402:
        with pytest.raises(GenerationFailed) as caught:
            generator(primary, backup).generate([])
        attempts = caught.value.attempts
        assert len(attempts) == 1 and not backup.calls
    else:
        _, trace = generator(primary, backup).generate([])
        attempts = trace["generation_attempts"]
        assert len(attempts) == (4 if failure else 1)
        if failure:
            assert [a["retry"] for a in attempts] == [0, 1, 2, 0]
            assert attempts[-1]["fallback"] and attempts[-1]["success"]
    after = datetime.now(UTC)
    for attempt in attempts:
        started = datetime.fromisoformat(attempt["started_at"])
        assert started.utcoffset().total_seconds() == 0 and before <= started <= after
        assert attempt["duration_seconds"] >= 0
        assert attempt["provider"] == "fake"
        if not attempt["success"]:
            assert attempt["http_status"] == failure
            assert attempt["error_type"] == "ModelError"
            assert attempt["error_message"] == "Model request failed"


def test_plan_apply_idempotence_null_tokens_privacy_and_stop_dedup(
    summary_db, tmp_path
):
    conn, *_ = summary_db
    row = artifact(tmp_path)
    append(tmp_path / "quota-stops.jsonl", {"reason": "HTTP_402_NO_OUTPUT", "row": row})
    append(
        tmp_path / "quota-stops.jsonl",
        {"reason": "HTTP_429_CONSECUTIVE", "row_hashes": ["x"]},
    )
    runs = [(tmp_path, "摘要產生")]
    assert importer.import_runs(conn, runs) == {
        "new": 1,
        "existing": 0,
        "invalid": [],
        "applied": False,
    }
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls)) == 0
    assert importer.import_runs(conn, runs, apply=True)["new"] == 1
    assert importer.import_runs(conn, runs, apply=True)["existing"] == 1
    saved = conn.execute(sa.select(m.model_calls)).mappings().one()
    assert saved["input_tokens"] == 10 and saved["reasoning_tokens"] == 7
    assert (
        saved["duration_ms"] == 1250 and saved["time_precision"] == "method_completed"
    )
    assert saved["input_chars"] == len(json.dumps(row["input"], ensure_ascii=False))
    assert all(
        secret not in str(dict(saved))
        for secret in ["private original", "private answer", "private prompt"]
    )
    attempt = {
        **row["trace"]["generation_attempts"][0],
        "usage": None,
        "success": False,
        "http_status": 402,
        "error_message": "x" * 700,
        "started_at": "2026-12-05T00:00:00+00:00",
    }
    stop = {
        **row,
        "generated_at": "2026-12-05T00:01:00+00:00",
        "trace": {"generation_attempts": [attempt]},
    }
    append(tmp_path / "quota-stops.jsonl", {"row": stop})
    assert importer.import_runs(conn, runs, apply=True)["new"] == 1
    saved = (
        conn.execute(
            sa.select(m.model_calls).where(m.model_calls.c.attempt_number == 2)
        )
        .mappings()
        .one()
    )
    assert all(
        saved[k] is None
        for k in ["input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"]
    )
    assert (
        len(saved["error_message"]) == 500
        and saved["time_precision"] == "attempt_start"
    )
    # A resumed methods file can repeat a previously stop-only row without renumbering.
    append(tmp_path / "methods.jsonl", stop)
    assert importer.import_runs(conn, runs, apply=True)["new"] == 0
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls)) == 2


@pytest.mark.parametrize(
    "bad", ['{"trace":', '{"trace":{"generation_attempts":[{}]}}', "null"]
)
def test_bad_rows_reject_entire_batch_and_report_location(summary_db, tmp_path, bad):
    conn, *_ = summary_db
    artifact(tmp_path)
    with (tmp_path / "methods.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(bad + "\n")
    runs = [(tmp_path, "摘要產生")]
    plan = importer.import_runs(conn, runs)
    assert plan["invalid"] and plan["invalid"][0]["line"] == 2
    with pytest.raises(ValueError, match="entire import rejected"):
        importer.import_runs(conn, runs, apply=True)
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls)) == 0


def test_migration_empty_downgrade_guard_and_source_write_refusal(summary_db, tmp_path):
    conn, _, config, schema = summary_db
    command.downgrade(config, "0017_hidden_notice_skips")
    assert not importer.available(conn)
    command.upgrade(config, "head")
    artifact(tmp_path, method=None)
    importer.import_runs(conn, [(tmp_path, "評估")], apply=True)
    assert importer.import_runs(conn, [(tmp_path, "評估")], apply=True)["existing"] == 1
    assert conn.scalar(sa.select(m.model_calls.c.method_id)) is None
    with pytest.raises(ValueError, match="Cannot remove saved model calls"):
        command.downgrade(config, "0017_hidden_notice_skips")
    with pytest.raises(ValueError, match="personal data"):
        write_rows(conn, {"model_calls": {("r",): {"run_id": "r"}}})
    assert (
        conn.scalar(sa.text(f'SELECT version_num FROM "{schema}".alembic_version'))
        == "0018_model_calls"
    )


def test_original_four_runs_match_file_attempt_and_token_totals(summary_db):
    conn, *_ = summary_db
    names = [
        "37-official-org-v2-2026-12-04",
        "37-trial-org-v2",
        "37-trial-org-v2-r2",
        "37-trial-org-v2-r3",
    ]
    runs = [
        (ROOT / ".scratch/python-rewrite" / name, "摘要產生" if i == 0 else "摘要試跑")
        for i, name in enumerate(names)
    ]
    if not all((path / "methods.jsonl").exists() for path, _ in runs):
        pytest.skip("Local issue37 artifacts are unavailable")
    original = [
        json.loads(line)
        for path, _ in runs
        for line in (path / "methods.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    attempts = [
        attempt for row in original for attempt in row["trace"]["generation_attempts"]
    ]
    assert len(attempts) == 111
    assert importer.import_runs(conn, runs)["new"] == 111
    assert importer.import_runs(conn, runs, apply=True)["new"] == 111
    assert importer.import_runs(conn, runs, apply=True)["existing"] == 111
    for field in ("input_tokens", "output_tokens", "total_tokens"):
        assert conn.scalar(sa.select(sa.func.sum(m.model_calls.c[field]))) == sum(
            (a.get("usage") or {}).get(field, 0) for a in attempts
        )


def test_cli_defaults_to_plan_and_apply_is_explicit(
    summary_db, tmp_path, monkeypatch, capsys
):
    conn, *_ = summary_db
    artifact(tmp_path)

    @contextmanager
    def transaction():
        with conn.begin_nested():
            yield conn

    monkeypatch.setattr(
        importer,
        "Settings",
        lambda: SimpleNamespace(
            maple_test_database_url="postgresql://localhost/maple_test"
        ),
    )
    monkeypatch.setattr(
        importer,
        "create_database",
        lambda url: SimpleNamespace(
            engine=SimpleNamespace(begin=transaction), close=lambda: None
        ),
    )
    # The savepoint isolates writes; inspect the READ ONLY command separately.
    commands = []
    monkeypatch.setattr(
        conn, "exec_driver_sql", lambda statement: commands.append(statement)
    )
    args = [
        "--input",
        str(tmp_path),
        "--purpose",
        "摘要試跑",
        "--database",
        "maple_test",
    ]
    importer.main(args)
    assert "SET TRANSACTION READ ONLY" in commands
    assert json.loads(capsys.readouterr().out)["applied"] is False
    importer.main(args + ["--apply"])
    assert json.loads(capsys.readouterr().out)["new"] == 1
    importer.main(args + ["--apply"])
    assert json.loads(capsys.readouterr().out)["existing"] == 1


@pytest.mark.parametrize(
    "module_name,purpose",
    [("summary_generate", "摘要產生"), ("summary_trial", "摘要試跑")],
)
@pytest.mark.parametrize("quota", [False, True])
def test_summary_entrypoints_import_after_fake_generation_and_preserve_exit(
    module_name, purpose, quota, tmp_path, monkeypatch, capsys
):
    from importlib import import_module

    from app import config, db, player_qa, qa_models, summary_sources

    module = import_module("app." + module_name)
    contexts = inputs()
    fake = generator(
        FakeChat(outputs=[ModelError(402)] if quota else [output()], calls=[])
    )
    monkeypatch.setattr(player_qa, "Generator", lambda *args, **kwargs: fake)
    monkeypatch.setattr(
        qa_models, "configured_models", lambda *args: ([("fake", "name", None)], 0)
    )
    if module_name == "summary_trial":
        monkeypatch.setattr(module, "trial_pool", lambda: [])
        monkeypatch.setattr(
            module, "choose_trial", lambda *args, **kwargs: (contexts, {})
        )
        args = []
    else:

        @contextmanager
        def readonly():
            yield SimpleNamespace(exec_driver_sql=lambda *args: None)

        monkeypatch.setattr(
            config,
            "Settings",
            lambda: SimpleNamespace(
                maple_py_database_url="postgresql://localhost/maple_py"
            ),
        )
        monkeypatch.setattr(
            db,
            "create_database",
            lambda *args: SimpleNamespace(
                engine=SimpleNamespace(begin=readonly), close=lambda: None
            ),
        )
        monkeypatch.setattr(summary_sources, "load_contexts", lambda *args: contexts)
        args = ["--notice-id", "n"]

    # Exercise a database failure after JSONL is durable.
    def unavailable():
        assert (tmp_path / ("quota-stops.jsonl" if quota else "methods.jsonl")).exists()
        raise ValueError("offline database")

    monkeypatch.setattr(importer, "Settings", unavailable)
    args += ["--output", str(tmp_path), "--execute", "--prompt-reason", "Offline test"]
    if quota:
        with pytest.raises(SystemExit) as caught:
            module.main(args)
        assert caught.value.code == 2
    else:
        module.main(args)
    captured = capsys.readouterr()
    assert ("quota_stopped" if quota else "complete") in captured.out
    assert "補匯入" in captured.err and purpose in captured.err


def test_auto_import_success_uses_one_transaction_after_artifacts(
    summary_db, tmp_path, monkeypatch, capsys
):
    conn, *_ = summary_db
    artifact(tmp_path)
    transactions = []

    @contextmanager
    def transaction():
        transactions.append(True)
        with conn.begin_nested():
            yield conn

    monkeypatch.setattr(
        importer,
        "Settings",
        lambda: SimpleNamespace(
            maple_py_database_url="postgresql://localhost/maple_py"
        ),
    )
    monkeypatch.setattr(
        importer,
        "create_database",
        lambda url: SimpleNamespace(
            engine=SimpleNamespace(begin=transaction), close=lambda: None
        ),
    )
    importer.auto_import(tmp_path, "摘要產生")
    assert len(transactions) == 1
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls)) == 1
    assert capsys.readouterr().err == ""


def test_evaluation_nested_details_stops_and_attempt_archive(summary_db, tmp_path):
    conn, *_ = summary_db
    original = artifact(tmp_path)
    (tmp_path / "methods.jsonl").unlink()
    (tmp_path / "identity.json").unlink()
    (tmp_path / "state.json").write_text(
        '{"schema":"ignored", "identity":{"models":["fake"]}}', encoding="utf-8"
    )
    original["trace"]["generation_attempts"][0]["started_at"] = (
        "2026-12-04T06:00:00+00:00"
    )
    response = {"trace": original["trace"], "answer": "private evaluation answer"}
    wrapped = {"id": "question", "mode": "pipeline", "response": response}
    append(tmp_path / "answer/details.jsonl", wrapped)
    append(
        tmp_path / "answer/quota-stops.jsonl",
        {"time": "ignored", "questions": [wrapped]},
    )
    append(
        tmp_path / "methods/attempts.jsonl", {"method_id": "m", "response": original}
    )
    append(tmp_path / "methods/details.jsonl", {"id": "m", "response": original})
    append(
        tmp_path / "methods/quota-stops.jsonl",
        {"row": {"method_id": "m", "response": original}},
    )
    assert importer.import_runs(conn, [(tmp_path, "評估")], apply=True)["new"] == 2
    assert importer.import_runs(conn, [(tmp_path, "評估")], apply=True)["existing"] == 2
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.model_calls)
            .where(m.model_calls.c.method_id.is_(None))
        )
        == 1
    )
    assert "private evaluation answer" not in str(
        conn.execute(sa.select(m.model_calls)).all()
    )


def test_generator_records_input_identity_without_prompt_or_input_text():
    model = FakeChat(outputs=[answer(["b"])], calls=[])
    _, trace = generator(model).generate(
        [SystemMessage("private prompt"), HumanMessage("private input")]
    )
    attempt = trace["generation_attempts"][0]
    assert len(attempt["input_hash"]) == 64 and attempt["input_chars"] > 0
    assert "private prompt" not in str(attempt) and "private input" not in str(attempt)
