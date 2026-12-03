"""Offline retrieval composition, owned vector storage and HTTP contracts."""

import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from langchain_core.embeddings import Embeddings
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import ROOT
from app.embedding_models import ModelSpec, load_embeddings
from app.retrieval import build_vectors, documents, rank, vector
from app.retrieval_adapter import create_adapter
from app.vector_eval import isolated_database


class FakeEmbeddings(Embeddings):
    def __init__(self):
        self.calls = []

    def embed_documents(self, texts):
        self.calls += texts
        return [[1.0, 0.0] if "near" in t else [0.0, 1.0] for t in texts]

    def embed_query(self, text):
        return [1.0, 0.0]


@pytest.mark.parametrize(
    "schema", ["public", "maple_py", "py_test_injection;DROP SCHEMA public"]
)
def test_evaluation_requires_private_test_schema(schema):
    with pytest.raises(ValueError, match="private maple_test"):
        isolated_database(schema)


@pytest.mark.parametrize("value", [[], [0, 0], [float("nan"), 1], [float("inf"), 0]])
def test_invalid_vectors_are_rejected(value):
    with pytest.raises(ValueError):
        vector(value)


def test_embedding_identity_includes_prompts_and_truncation():
    spec = ModelSpec("fake", "revision")
    assert spec.identity() != replace(spec, query_prefix="query: ").identity()
    assert spec.identity() != replace(spec, max_tokens=128).identity()


def test_ollama_factory_uses_integer_keep_alive_and_pins_digest(monkeypatch):
    calls = []

    def construct(**kwargs):
        assert isinstance(kwargs["keep_alive"], int)
        calls.append(kwargs)
        return FakeEmbeddings()

    client = SimpleNamespace(
        list=lambda: SimpleNamespace(
            models=[
                SimpleNamespace(model="embeddinggemma:latest", digest="frozen-digest")
            ]
        )
    )
    monkeypatch.setitem(
        sys.modules, "langchain_ollama", SimpleNamespace(OllamaEmbeddings=construct)
    )
    monkeypatch.setitem(
        sys.modules, "ollama", SimpleNamespace(Client=lambda **kwargs: client)
    )
    _, spec = load_embeddings("embeddinggemma", "frozen-digest")
    assert calls[0]["keep_alive"] == 300
    assert spec.revision == "frozen-digest"
    with pytest.raises(ValueError, match="digest changed"):
        load_embeddings("embeddinggemma", "different-digest")


@pytest.mark.database
def test_documents_keep_only_own_blocks_and_explicit_agent_fallback(imported):
    conn, *_ = imported
    methods, skipped = documents(conn, "method")
    blocks, _ = documents(conn, "block")
    assert methods and blocks
    assert len({d.method_id for d in methods}) == len(methods)
    assert {d.method_id for d in blocks} == {d.method_id for d in methods}
    assert all(d.block_id is None for d in methods)
    assert all(d.block_id or d.method_id in skipped for d in blocks)
    assert len(methods) == 207
    assert all(not d.fallback for d in blocks)
    # Frozen ended/agent methods remain candidates; no date/status filtering.
    assert any(d.method_id.startswith("agent-") for d in methods)
    assert len({d.activity_id for d in methods}) > 50
    original = {r.id: r.text for r in conn.execute(sa.select(m.original_blocks))}
    for doc in blocks:
        if doc.block_id:
            assert doc.text.split("\n", 2)[2] == original[doc.block_id]
    mid = next(d.method_id for d in methods if d.method_id.startswith("agent-"))
    conn.execute(m.method_blocks.delete().where(m.method_blocks.c.method_id == mid))
    fallback, _ = documents(conn, "block", {mid: ["existing agent wording"]})
    own = [d for d in fallback if d.method_id == mid]
    assert len(own) == 1 and own[0].block_id is None and own[0].fallback
    assert "[existing agent source; not official original]" in own[0].text
    assert mid not in skipped
    with pytest.raises(ValueError):
        documents(conn, "reward")


@pytest.mark.database
def test_storage_cache_minimum_block_ranking_and_adapter_contract(imported):
    conn, *_ = imported
    source, _ = documents(conn, "block")
    first = source[0]
    second = next(d for d in source if d.method_id != first.method_id)
    docs = [
        replace(first, text="far", order=0),
        replace(first, block_id=None, text="near", fallback=True, order=1),
        replace(second, text="far", order=2),
    ]
    embeddings = FakeEmbeddings()
    built = build_vectors(conn, docs, embeddings, "fake", "r1", "block")
    assert built["embedded"] == 3
    assert build_vectors(conn, docs, embeddings, "fake", "r1", "block")["embedded"] == 0
    assert len(embeddings.calls) == 3
    ranked = rank(conn, [1, 0], "fake", "r1", "block")
    assert [r["method_id"] for r in ranked] == [first.method_id, second.method_id]
    assert ranked[0]["distance"] == pytest.approx(0)
    assert ranked[1]["distance"] == pytest.approx(1)
    assert ranked[0]["fallback"] is True
    reordered = [replace(d, order=10 - d.order) for d in docs]
    assert (
        build_vectors(conn, reordered, embeddings, "fake", "r1", "block")["embedded"]
        == 0
    )
    changed = [replace(docs[0], text="near changed"), *docs[1:]]
    assert (
        build_vectors(conn, changed, embeddings, "fake", "r1", "block")["embedded"] == 1
    )
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.retrieval_vectors)) == 3
    assert build_vectors(conn, docs, embeddings, "fake", "r2", "block")["embedded"] == 3
    assert rank(conn, [1, 0], "fake", "absent", "block") == []
    info = {
        "mode": "vector:fake:block",
        "embedding_model": "fake",
        "fixed_now": "2026-10-22T04:00:00.000Z",
        "schema_version": 1,
    }

    # Use the test's transactional connection without opening any other database.
    class Engine:
        def connect(self):
            from contextlib import nullcontext

            return nullcontext(conn)

    app = create_adapter(Engine(), embeddings, info, "r1", "block")
    with TestClient(app) as client:
        assert client.get("/eval/info").json() == info
        result = client.post(
            "/eval/search", json={"question": "query", "mode": info["mode"]}
        )
        assert result.status_code == 200 and len(result.json()["results"]) == 2
        assert result.json()["results"][0]["method_id"] == first.method_id
        assert result.json()["not_found"] is False
        assert (
            client.post(
                "/eval/search", json={"question": "q", "mode": "unknown"}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/eval/search",
                json={"question": "q", "mode": info["mode"], "expected_method_ids": []},
            ).status_code
            == 422
        )
        assert client.post("/eval/answer", json={}).status_code == 501
        assert client.post("/eval/organize", json={}).status_code == 501
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == first.activity_id)
        .values(result_fingerprint="new-version")
    )
    assert all(
        r["activity_id"] != first.activity_id
        for r in rank(conn, [1, 0], "fake", "r1", "block")
    )


@pytest.mark.database
def test_adapter_caps_distinct_methods_but_retains_uncapped_distance_trace(imported):
    conn, *_ = imported
    candidates, _ = documents(conn, "method")
    candidates = [replace(d, text="near") for d in candidates[:15]]
    embeddings = FakeEmbeddings()
    build_vectors(conn, candidates, embeddings, "fake", "cap", "method")
    from contextlib import nullcontext
    from types import SimpleNamespace

    engine = SimpleNamespace(connect=lambda: nullcontext(conn))
    info = {
        "mode": "vector:fake:method",
        "embedding_model": "fake",
        "fixed_now": "2026-10-22T04:00:00.000Z",
    }
    with TestClient(
        create_adapter(engine, embeddings, info, "cap", "method")
    ) as client:
        response = client.post(
            "/eval/search", json={"question": "q", "mode": info["mode"]}
        ).json()
    assert len(response["results"]) == 12
    assert len(response["trace"]["ranking"]) == 15
    assert len({r["method_id"] for r in response["results"]}) == 12
    assert [r["method_id"] for r in response["trace"]["ranking"]] == [
        d.method_id for d in candidates
    ]


@pytest.mark.database
def test_vector_migration_only_adds_owned_table_and_downgrades(imported):
    conn, *_ = imported
    schema = conn.get_execution_options()["schema_translate_map"][None]
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes.update(connection=conn, version_table_schema=schema)
    command.downgrade(config, "0013_notice_rules")
    before = sa.inspect(conn).get_table_names(schema=schema)

    def audit():
        return {
            name: conn.execute(
                sa.text(f'''SELECT count(*) AS count,
            md5(coalesce(string_agg(h,'' ORDER BY h),'')) AS hash
            FROM (SELECT md5(to_jsonb(t)::text) h FROM "{schema}"."{name}" t) rows''')
            ).one()
            for name in before
            if name != "alembic_version"
        }

    counts = audit()
    command.upgrade(config, "0014_retrieval_vectors")
    assert set(sa.inspect(conn).get_table_names(schema=schema)) == set(before) | {
        "retrieval_vectors"
    }
    assert counts == audit()
    command.downgrade(config, "0013_notice_rules")
    assert sa.inspect(conn).get_table_names(schema=schema) == before
