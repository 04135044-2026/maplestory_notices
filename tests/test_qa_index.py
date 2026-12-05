"""Pinned cache-only loading and resumable indexing with fake embeddings."""

import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from test_retrieval import FakeEmbeddings
from test_summary_apply import HTML, reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import qa_index, site_embeddings
from app.config import Settings
from app.embedding_models import DEFAULT_E5_REVISION, MODEL_NAMES, ModelSpec
from app.retrieval import rank


def test_pinned_offline_cache_load_never_queries_remote_version(tmp_path, monkeypatch):
    import huggingface_hub

    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "model.safetensors").write_bytes(b"fake")
    calls, constructors = [], []

    def snapshot(name, **kwargs):
        calls.append((name, kwargs))
        return str(tmp_path)

    def construct(**kwargs):
        constructors.append(kwargs)
        return SimpleNamespace(_client=SimpleNamespace(max_seq_length=None))

    monkeypatch.setattr(huggingface_hub, "snapshot_download", snapshot)
    monkeypatch.setattr(
        huggingface_hub.HfApi,
        "model_info",
        lambda *args, **kwargs: pytest.fail("Remote version lookup forbidden"),
    )
    monkeypatch.setitem(
        sys.modules, "torch", SimpleNamespace(set_num_threads=lambda value: None)
    )
    monkeypatch.setitem(
        sys.modules,
        "langchain_huggingface",
        SimpleNamespace(HuggingFaceEmbeddings=construct),
    )
    embedding, spec = site_embeddings.load_site_embeddings(DEFAULT_E5_REVISION)
    assert calls == [
        (
            MODEL_NAMES["e5-small"],
            {"revision": DEFAULT_E5_REVISION, "local_files_only": True},
        )
    ]
    assert constructors[0]["model_name"] == str(tmp_path)
    assert constructors[0]["model_kwargs"]["local_files_only"]
    assert (
        spec.revision == DEFAULT_E5_REVISION and embedding._client.max_seq_length == 512
    )
    monkeypatch.setenv("QA_EMBEDDING_REVISION", "a" * 40)
    assert Settings(_env_file=None).qa_embedding_revision == "a" * 40


def test_missing_cache_is_clear_and_never_downloads(monkeypatch):
    import huggingface_hub

    observed = []

    def missing(*args, **kwargs):
        observed.append(kwargs)
        raise FileNotFoundError()

    monkeypatch.setattr(huggingface_hub, "snapshot_download", missing)
    with pytest.raises(ValueError, match="不會自動下載"):
        site_embeddings.load_site_embeddings(DEFAULT_E5_REVISION)
    assert observed == [{"revision": DEFAULT_E5_REVISION, "local_files_only": True}]
    with pytest.raises(ValueError, match="full commit SHA"):
        site_embeddings.cached_snapshot("main")


def test_index_plan_idempotence_retains_history_and_uses_only_current_versions(
    summary_db,
):
    conn, *_ = summary_db

    @contextmanager
    def transaction():
        with conn.begin_nested():
            yield conn

    before = qa_index.index_plan(conn, DEFAULT_E5_REVISION)
    assert before["new"] > 0 and before["existing"] == before["remove"] == 0
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.retrieval_vectors)) == 0
    embedding = FakeEmbeddings()
    result = qa_index.build_index(
        transaction, embedding, DEFAULT_E5_REVISION, batch_size=1
    )
    assert result["new"] == 0 and result["embedded"] == before["new"]
    calls = len(embedding.calls)
    assert (
        qa_index.build_index(transaction, embedding, DEFAULT_E5_REVISION)["embedded"]
        == 0
    )
    assert len(embedding.calls) == calls
    old = set(conn.scalars(sa.select(m.retrieval_vectors.c.id)))
    reimport(conn, HTML.replace("測試幣十枚", "near 測試幣二十枚"))
    assert qa_index.index_plan(conn, DEFAULT_E5_REVISION)["new"] > 0
    qa_index.build_index(transaction, embedding, DEFAULT_E5_REVISION)
    assert old <= set(conn.scalars(sa.select(m.retrieval_vectors.c.id)))
    assert rank(conn, [1, 0], MODEL_NAMES["e5-small"], DEFAULT_E5_REVISION, "block")
    conn.execute(m.activity_versions.update().values(payload={"method_ids": []}))
    assert qa_index.index_plan(conn, DEFAULT_E5_REVISION)["documents"] == 0
    assert (
        rank(conn, [1, 0], MODEL_NAMES["e5-small"], DEFAULT_E5_REVISION, "block") == []
    )
    assert old <= set(conn.scalars(sa.select(m.retrieval_vectors.c.id)))


def test_cli_plan_and_apply_resume_without_loading_for_an_empty_plan(
    summary_db, tmp_path, monkeypatch, capsys
):
    conn, *_ = summary_db

    @contextmanager
    def transaction():
        with conn.begin_nested():
            yield conn

    monkeypatch.setattr(
        qa_index,
        "Settings",
        lambda: SimpleNamespace(
            maple_test_database_url="postgresql://localhost/maple_test",
            qa_embedding_revision=DEFAULT_E5_REVISION,
        ),
    )
    monkeypatch.setattr(
        qa_index,
        "create_database",
        lambda _: SimpleNamespace(
            engine=SimpleNamespace(begin=transaction), close=lambda: None
        ),
    )
    commands = []
    original = conn.exec_driver_sql
    monkeypatch.setattr(
        conn,
        "exec_driver_sql",
        lambda sql, *args, **kwargs: (
            commands.append(sql)
            if sql == "SET TRANSACTION READ ONLY"
            else original(sql, *args, **kwargs)
        ),
    )
    embedding, loads = FakeEmbeddings(), []

    def load(revision):
        loads.append(True)
        return embedding, ModelSpec(MODEL_NAMES["e5-small"], revision)

    monkeypatch.setattr(qa_index, "load_site_embeddings", load)
    args = ["--database", "maple_test", "--output", str(tmp_path / "progress.jsonl")]
    qa_index.main(args)
    assert not loads and commands
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.retrieval_vectors)) == 0
    qa_index.main(args + ["--apply"])
    assert len(loads) == 1
    qa_index.main(args + ["--apply"])
    assert len(loads) == 1
    assert '"new": 0' in capsys.readouterr().out
    assert (tmp_path / "progress.jsonl").is_file()
