"""Optional AI failures remain bounded without a database or network."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.discovery_worker import DiscoveryWorker
from app.qa_index_worker import IndexUpdater


def test_missing_ai_index_waits_thirty_minutes(monkeypatch):
    connection = Mock()
    connection.scalar.return_value = False
    loader = Mock(side_effect=ModuleNotFoundError("sentence_transformers"))
    now = datetime.now(UTC)
    monkeypatch.setattr("app.qa_index_worker.index_plan", lambda *a: {"new": [1]})
    updater = IndexUpdater(
        lambda: nullcontext(connection),
        loader,
        "revision",
        lambda: nullcontext(True),
        clock=lambda: now,
    )
    assert updater.run_once() is False
    assert updater.next_check_at == now + timedelta(minutes=30)
    for _ in range(20):
        assert updater.run_once() is False
    assert loader.call_count == 1


def test_import_missing_ai_stops_after_three_failures(monkeypatch):
    connection = Mock()
    worker = DiscoveryWorker(
        Mock(),
        Mock(),
        transactions=lambda: nullcontext(connection),
        gate=lambda: nullcontext(),
        autostart=False,
    )
    job = {"id": "test", "queued_at": datetime.now(UTC)}

    def fail(*args, **kwargs):
        kwargs["on_current"](job)
        raise ModuleNotFoundError("langchain_huggingface")

    monkeypatch.setattr("app.discovery_worker.process_batch", fail)
    monkeypatch.setattr("app.discovery_worker.write_lock", lambda *a: None)
    for _ in range(3):
        with pytest.raises(ModuleNotFoundError):
            worker.run_once()
    update = connection.execute.call_args.args[0].compile().params
    assert update["state"] == "failed"
    assert worker._pending_failure is None


def test_docker_local_boundaries():
    compose = Path("compose.yml").read_text(encoding="utf-8-sig")
    assert "127.0.0.1:${MAPLE_DOCKER_PORT:-3222}:8000" in compose
    assert "5432:5432" not in compose
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8-sig")
    assert "USER 10001" in dockerfile
    assert "uv sync --locked --no-dev" in dockerfile
    assert "--all-extras" not in dockerfile
    ignore = Path(".dockerignore").read_text(encoding="utf-8-sig")
    assert ignore.startswith("**\n")
    for private in (".env", "data", ".scratch", "docs"):
        assert f"!{private}" not in ignore
