"""Versioned retrieval documents and exact pgvector cosine ranking."""

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass

import sqlalchemy as sa
from langchain_core.embeddings import Embeddings
from sqlalchemy.dialects.postgresql import insert

from app import models as m


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Document:
    method_id: str
    activity_id: str
    version_id: str
    block_id: str | None
    text: str
    fallback: bool
    order: int


def documents(connection, composition, fallback_sources=None):
    """Read only current own blocks, in saved source order; never filter by dates."""
    if composition not in {"method", "block"}:
        raise ValueError("Unsupported document composition")
    fallback_sources = fallback_sources or {}
    activities = (
        connection.execute(
            sa.select(
                m.activities,
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.payload,
                m.activity_versions.c.note_context,
            )
            .join(
                m.activity_versions,
                sa.and_(
                    m.activities.c.id == m.activity_versions.c.activity_id,
                    m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint,
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint,
                ),
            )
            .where(m.activity_versions.c.payload["method_ids"] != [])
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        )
        .mappings()
        .all()
    )
    methods = {r["id"]: r for r in connection.execute(sa.select(m.methods)).mappings()}
    own = defaultdict(dict)
    blocks = m.method_blocks.join(
        m.activity_blocks,
        sa.and_(
            m.method_blocks.c.activity_id == m.activity_blocks.c.activity_id,
            m.method_blocks.c.activity_version_id
            == m.activity_blocks.c.activity_version_id,
            m.method_blocks.c.snapshot_id == m.activity_blocks.c.snapshot_id,
            m.method_blocks.c.source_id == m.activity_blocks.c.source_id,
        ),
    ).join(m.original_blocks, m.original_blocks.c.id == m.activity_blocks.c.block_id)
    for row in connection.execute(
        sa.select(
            m.method_blocks.c.method_id,
            m.method_blocks.c.activity_version_id,
            m.original_blocks,
        )
        .select_from(blocks)
        .where(m.method_blocks.c.role == "own")
    ).mappings():
        own[(row["method_id"], row["activity_version_id"])][row["id"]] = row
    result, skipped = [], []
    for activity in activities:
        source_order = (activity["note_context"] or {}).get("source_order", [])
        for mid in dict.fromkeys(activity["payload"]["method_ids"]):
            if mid not in methods:
                continue
            method = methods[mid]
            if method["activity_id"] != activity["id"]:
                continue
            values = list(own[(mid, activity["version_id"])].values())
            values.sort(
                key=lambda b: (
                    source_order.index(b["source_id"])
                    if b["source_id"] in source_order
                    else len(source_order),
                    b["id"],
                )
            )
            content = [(b["id"], b["text"]) for b in values if b["text"].strip()]
            fallback = not content and mid.startswith("agent-")
            if fallback:
                content = [
                    (None, value)
                    for value in fallback_sources.get(mid, [])
                    if value.strip()
                ]
            if not content:
                skipped.append(mid)
                content = [(None, "")]
                fallback = False
            chunks = (
                [(None, "\n".join(v for _, v in content))]
                if composition == "method"
                else content
            )
            for bid, value in chunks:
                text = "\n".join([activity["title"], method["title"], value])
                if fallback:
                    text = "[existing agent source; not official original]\n" + text
                result.append(
                    Document(
                        mid,
                        activity["id"],
                        activity["version_id"],
                        bid,
                        text,
                        fallback,
                        len(result),
                    )
                )
    return result, skipped


def vector(value):
    value = [float(v) for v in value]
    if not value or not all(math.isfinite(v) for v in value) or not any(value):
        raise ValueError("Embedding must be finite and nonzero")
    return value


def document_identity(doc, model_name, revision, composition):
    return sha(
        json.dumps(
            [
                doc.method_id,
                doc.version_id,
                doc.block_id,
                model_name,
                revision,
                composition,
                sha(doc.text),
            ]
        )
    )


def build_vectors(
    connection,
    docs,
    embeddings: Embeddings,
    model_name,
    revision,
    composition,
    batch_size=8,
    *,
    retain_history=False,
):
    table = m.retrieval_vectors
    scope = sa.and_(
        table.c.model_name == model_name,
        table.c.model_revision == revision,
        table.c.composition == composition,
    )
    existing = set(connection.scalars(sa.select(table.c.id).where(scope)))
    records, seen = [], set()
    for doc in docs:
        text_hash = sha(doc.text)
        identity = document_identity(doc, model_name, revision, composition)
        if identity not in seen:
            records.append((identity, doc, text_hash))
            seen.add(identity)
        if identity in existing:
            connection.execute(
                table.update()
                .where(table.c.id == identity)
                .values(document_order=doc.order)
            )
    expected = {r[0] for r in records}
    if not retain_history:
        connection.execute(table.delete().where(scope, table.c.id.not_in(expected)))
    pending = [r for r in records if r[0] not in existing]
    dimension = None
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset : offset + batch_size]
        values = embeddings.embed_documents([doc.text for _, doc, _ in batch])
        if len(values) != len(batch):
            raise ValueError("Embedding response count differs from input")
        for (identity, doc, text_hash), value in zip(batch, values, strict=True):
            value = vector(value)
            dimension = dimension or len(value)
            if len(value) != dimension:
                raise ValueError("Embedding dimensions differ")
            connection.execute(
                insert(table)
                .values(
                    id=identity,
                    method_id=doc.method_id,
                    activity_id=doc.activity_id,
                    activity_version_id=doc.version_id,
                    block_id=doc.block_id,
                    model_name=model_name,
                    model_revision=revision,
                    composition=composition,
                    text_hash=text_hash,
                    fallback=doc.fallback,
                    document_order=doc.order,
                    embedding=value,
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
    return {
        "documents": len(records),
        "embedded": len(pending),
        "reused": len(records) - len(pending),
        "skipped": [],
    }


def rank(connection, query_vector, model_name, revision, composition):
    """Minimum block distance per method; exact scan, stable ties, no threshold."""
    table = m.retrieval_vectors
    distance = sa.func.min(table.c.embedding.cosine_distance(vector(query_vector)))
    statement = (
        sa.select(
            table.c.activity_id,
            table.c.method_id,
            distance.label("distance"),
            sa.func.bool_or(table.c.fallback).label("fallback"),
        )
        .join(
            m.activity_versions, table.c.activity_version_id == m.activity_versions.c.id
        )
        .join(
            m.activities,
            sa.and_(
                table.c.activity_id == m.activities.c.id,
                m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                m.activities.c.source_fingerprint
                == m.activity_versions.c.source_fingerprint,
                m.activities.c.result_fingerprint
                == m.activity_versions.c.result_fingerprint,
            ),
        )
        .where(
            table.c.model_name == model_name,
            table.c.model_revision == revision,
            table.c.composition == composition,
            m.activity_versions.c.payload["method_ids"] != [],
        )
        .group_by(table.c.activity_id, table.c.method_id)
    )
    statement = statement.order_by(
        distance, sa.func.min(table.c.document_order), table.c.method_id
    )
    return [dict(r) for r in connection.execute(statement).mappings()]
