"""Plan or resume building the site's pinned, offline E5 block index."""

import argparse
import json
import re
import time
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.embedding_models import MODEL_NAMES
from app.notice_jobs import write_lock
from app.retrieval import document_identity, documents, sha, vector
from app.site_embeddings import load_site_embeddings


def index_plan(connection, revision):
    docs = [
        doc
        for doc in documents(connection, "block")[0]
        if doc.block_id is not None and not doc.fallback
    ]
    existing = set(
        connection.scalars(
            sa.select(m.retrieval_vectors.c.id).where(
                m.retrieval_vectors.c.model_name == MODEL_NAMES["e5-small"],
                m.retrieval_vectors.c.model_revision == revision,
                m.retrieval_vectors.c.composition == "block",
            )
        )
    )
    unique = {
        document_identity(doc, MODEL_NAMES["e5-small"], revision, "block"): doc
        for doc in docs
    }
    pending = [doc for identity, doc in unique.items() if identity not in existing]
    return {
        "new": len(pending),
        "existing": len(unique) - len(pending),
        "remove": 0,
        "retained_history": len(existing - unique.keys()),
        "documents": len(unique),
        "missing_blocks": len({(d.version_id, d.block_id) for d in pending}),
        "pending": pending,
        "model_revision": revision,
    }


def public_plan(plan):
    return {key: value for key, value in plan.items() if key != "pending"}


class IndexCancelled(Exception):
    """A batch was stopped before committing; completed batches remain usable."""


def build_index(
    transactions,
    embeddings,
    revision,
    *,
    batch_size=64,
    progress=None,
    cancelled=lambda: False,
    max_batches=None,
):
    if batch_size < 1 or (max_batches is not None and max_batches < 1):
        raise ValueError("Index batch limits must be positive")
    with transactions() as connection:
        plan = index_plan(connection, revision)
    embedded = 0
    lock_seconds = []
    for number, start in enumerate(range(0, plan["new"], batch_size)):
        if max_batches is not None and number >= max_batches:
            break
        if cancelled():
            raise IndexCancelled()
        batch = plan["pending"][start : start + batch_size]
        # All inference and validation happen outside the transaction/write lock.
        values = embeddings.embed_documents([doc.text for doc in batch])
        if len(values) != len(batch):
            raise ValueError("Embedding response count differs from input")
        vectors = [vector(value) for value in values]
        if len({len(value) for value in vectors}) != 1:
            raise ValueError("Embedding dimensions differ")
        records = [
            dict(
                id=document_identity(doc, MODEL_NAMES["e5-small"], revision, "block"),
                method_id=doc.method_id,
                activity_id=doc.activity_id,
                activity_version_id=doc.version_id,
                block_id=doc.block_id,
                model_name=MODEL_NAMES["e5-small"],
                model_revision=revision,
                composition="block",
                text_hash=sha(doc.text),
                fallback=doc.fallback,
                document_order=doc.order,
                embedding=value,
            )
            for doc, value in zip(batch, vectors, strict=True)
        ]
        if cancelled():
            raise IndexCancelled()
        with transactions() as connection:
            if (
                connection.engine.url.database not in {"maple_py", "maple_test"}
                or connection.scalar(sa.text("SELECT current_database()"))
                != connection.engine.url.database
            ):
                raise ValueError("Index writes require maple_py or maple_test")
            write_lock(connection)
            locked_at = time.perf_counter()
            result = connection.execute(
                insert(m.retrieval_vectors)
                .values(records)
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(m.retrieval_vectors.c.id)
            )
            added = len(result.scalars().all())
            if cancelled():
                raise IndexCancelled()
        lock_seconds.append(time.perf_counter() - locked_at)
        embedded += added
        if progress:
            progress(
                {
                    "embedded": embedded,
                    "planned": plan["new"],
                    "lock_seconds": lock_seconds[-1],
                }
            )
    with transactions() as connection:
        after = index_plan(connection, revision)
    return {**public_plan(after), "embedded": embedded, "lock_seconds": lock_seconds}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--schema")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.schema and (
        args.database != "maple_test"
        or not re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema)
    ):
        raise ValueError("Private index schemas require maple_test")
    settings = Settings()
    url = getattr(settings, args.database + "_database_url")
    if url is None:
        raise ValueError("Configure selected database URL")
    database = create_database(postgres_url(url, args.database))
    if args.schema:
        database.engine = database.engine.execution_options(
            schema_translate_map={None: args.schema}
        )

    def emit(value):
        print(json.dumps(value, ensure_ascii=False), flush=True)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(value, ensure_ascii=False) + "\n")
                stream.flush()

    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            plan = index_plan(connection, settings.qa_embedding_revision)
        emit({"phase": "plan", **public_plan(plan)})
        if args.apply and plan["new"]:
            started = time.perf_counter()
            embeddings, spec = load_site_embeddings(settings.qa_embedding_revision)
            result = build_index(
                database.engine.begin, embeddings, spec.revision, progress=emit
            )
            emit(
                {
                    "phase": "applied",
                    **result,
                    "duration_seconds": time.perf_counter() - started,
                }
            )
    finally:
        database.close()


if __name__ == "__main__":
    main()
