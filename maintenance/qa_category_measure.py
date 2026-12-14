"""Freeze and measure issue 50 cases in a durable private maple_test replica."""

import argparse
import gzip
import hashlib
import json
import pickle
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.player_qa import MethodRetriever
from app.qa_category_contexts import category_contexts, human_json
from app.reward_class_cli import write
from app.reward_class_rollout import rows_sha
from app.site_embeddings import load_site_embeddings
from app.site_retrieval import category_question, limit_contexts
from app.term_store import load_terms
from app.vector_eval import isolated_database

QUESTIONS = (
    "進行中活動有外觀點裝可以拿嗎？條件是甚麼？",
    "椅子要從那些活動取得",
    "家具要從哪些活動取得",
    "背景交換券有哪些",
    "騎寵在哪裡拿",
    "傷害字型有哪些活動",
    "可以拿到哪些稱號或勳章",
    "機器人怎麼拿",
    "哪裡可以拿到聊天戒指",
    "有哪些活動送名牌",
    "特效可以在哪裡拿到",
    "點裝要從哪些活動拿",
)
QUESTION_FILE = ROOT / "eval/qa-category-questions.jsonl"
# Bound to the approved wording and both website scopes, independent of output files.
QUESTION_BYTES = "".join(
    json.dumps({"id": f"category-{i:02d}", "question": q}, ensure_ascii=False) + "\n"
    for i, q in enumerate(QUESTIONS, 1)
).encode("utf-8")
QUESTIONS_SHA256 = "533f3e720019095b63e7c1e014d0a760c807797c94f4eb0a882f1036b50663e0"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def inventory(connection):
    return {
        table.name: {
            "count": len(rows := connection.execute(sa.select(table)).mappings().all()),
            "sha256": rows_sha(rows),
        }
        for table in m.metadata.sorted_tables
    }


def prepare(output):
    """Create a new consistent logical backup, then restore only to a new schema."""
    output.mkdir(parents=True, exist_ok=True)
    state_path = output / "state.json"
    if state_path.exists():
        raise ValueError("Replica already prepared; use measure to resume")
    manifest_path = output / "backup.json"
    backup_path = output / "source-backup.pickle.gz"
    if not manifest_path.exists():
        settings = Settings()
        source = create_database(
            postgres_url(settings.maple_py_database_url, "maple_py")
        )
        try:
            with (
                source.engine.connect().execution_options(
                    isolation_level="REPEATABLE READ"
                ) as connection,
                connection.begin(),
            ):
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                if (
                    connection.exec_driver_sql("SELECT current_database()").scalar_one()
                    != "maple_py"
                ):
                    raise ValueError("Backup requires maple_py")
                data = {
                    t.name: [
                        dict(r) for r in connection.execute(sa.select(t)).mappings()
                    ]
                    for t in m.metadata.sorted_tables
                }
                captured = (
                    connection.exec_driver_sql("SELECT transaction_timestamp()")
                    .scalar_one()
                    .isoformat()
                )
        finally:
            source.close()
        raw = gzip.compress(pickle.dumps(data, protocol=5))
        backup_path.write_bytes(raw)
        write(
            manifest_path,
            {
                "captured_at": captured,
                "source": "maple_py",
                "transaction_read_only": True,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "tables": {
                    name: {"count": len(rows), "sha256": rows_sha(rows)}
                    for name, rows in data.items()
                },
            },
        )
    manifest = read(manifest_path)
    raw = backup_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
        raise ValueError("Backup checksum mismatch")
    # Only our locally generated backup, verified against its durable manifest.
    data = pickle.loads(gzip.decompress(raw))
    schema = "py_test_" + uuid4().hex
    target = isolated_database(schema)
    try:
        with target.engine.begin() as connection:
            connection.execute(sa.schema.CreateSchema(schema))
            m.metadata.create_all(connection)
            for table in m.metadata.sorted_tables:
                rows = data[table.name]
                for offset in range(0, len(rows), 100):
                    connection.execute(table.insert(), rows[offset : offset + 100])
            if inventory(connection) != manifest["tables"]:
                raise ValueError("Restored data differs from backup")
            terms = load_terms(connection)
            invalid = [q for q in QUESTIONS if not category_question(q, terms)]
            if invalid:
                write(output / "invalid-questions.json", invalid)
                raise ValueError("Approved questions are not category queries; stop")
        if QUESTION_FILE.exists() and QUESTION_FILE.read_bytes() != QUESTION_BYTES:
            raise ValueError("Frozen questions differ; do not overwrite")
        QUESTION_FILE.write_bytes(QUESTION_BYTES)
        state = {
            "schema": schema,
            "now": datetime.now(UTC).isoformat(),
            "backup_sha256": manifest["sha256"],
            "questions_sha256": QUESTIONS_SHA256,
            "embedding_revision": Settings().qa_embedding_revision,
            "category_questions_verified": 12,
        }
        write(state_path, state)
        return state
    finally:
        target.close()


def measure_case(connection, contexts, question, terms, now):
    old, truncated = limit_contexts(contexts, question, now)
    new = category_contexts(connection, question, contexts, terms, now)
    metrics = {
        "selected_methods": len(contexts),
        "old_chars": len(human_json(old, question, now)),
        "old_provided_methods": sum(bool(c["blocks"]) for c in old),
        "old_context_truncated": truncated,
        "new_chars": len(human_json(new["contexts"], question, now)),
        "new_provided_methods": len(new["contexts"]),
        **new["trace"],
        "original_row_count": sum(
            len(group["rows"]) for c in new["contexts"] for group in c["table_rows"]
        ),
    }
    return {"metrics": metrics, "old_contexts": old, "new": new}


def measure(output):
    state = read(output / "state.json")
    if (
        hashlib.sha256(QUESTION_FILE.read_bytes()).hexdigest() != QUESTIONS_SHA256
        or state["questions_sha256"] != QUESTIONS_SHA256
        or hashlib.sha256(QUESTION_BYTES).hexdigest() != QUESTIONS_SHA256
    ):
        raise ValueError("Frozen question checksum mismatch")
    implementation = {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in (
            "maintenance/qa_category_measure.py",
            "app/qa_category_contexts.py",
            "app/player_qa.py",
            "app/site_retrieval.py",
            "app/hybrid_retrieval.py",
            "app/qa_evidence.py",
            "app/search_terms.py",
            "app/reward_classes.py",
        )
    }
    implementation_path = output / "implementation.json"
    if implementation_path.exists() and read(implementation_path) != implementation:
        raise ValueError("Measurement implementation changed; use a new output")
    write(implementation_path, implementation)
    target = isolated_database(state["schema"])
    now = datetime.fromisoformat(state["now"])
    try:
        with target.engine.connect() as connection, connection.begin():
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            before = inventory(connection)
        if before != read(output / "backup.json")["tables"]:
            raise ValueError("Replica changed since backup; stop")
        embeddings, spec = load_site_embeddings(state["embedding_revision"])
        results = []
        for index, question in enumerate(QUESTIONS, 1):
            for include_all in (False, True):
                identity = f"category-{index:02d}-{'all' if include_all else 'active'}"
                path = output / "cases" / (identity + ".json")
                if path.exists():
                    case = read(path)
                    if case["state"] != state or case["question"] != question:
                        raise ValueError("Checkpoint identity mismatch")
                else:
                    retriever = MethodRetriever(
                        engine=target.engine,
                        embeddings=embeddings,
                        model_name=spec.name,
                        revision=spec.revision,
                        now=now,
                        site_options={"include_all": include_all},
                    )
                    # Both arms run the actual website retrieval, including vectors.
                    first = retriever.invoke(question)[0]
                    second = retriever.invoke(question)[0]
                    if first.metadata["methods"] != second.metadata["methods"]:
                        raise ValueError("Selected methods differ between arms; stop")
                    contexts = json.loads(first.page_content)
                    if contexts != json.loads(second.page_content):
                        raise ValueError("Evidence changed between arms; stop")
                    with target.engine.connect() as connection, connection.begin():
                        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                        terms = load_terms(connection)
                        if not category_question(question, terms):
                            raise ValueError(
                                "Approved question no longer a category; stop"
                            )
                        case = {
                            "id": identity,
                            "state": state,
                            "question": question,
                            "include_all": include_all,
                            "retrieval": first.metadata,
                            "retrieval_methods_identical": True,
                            **measure_case(connection, contexts, question, terms, now),
                        }
                    write(path, case)
                results.append(
                    {
                        "id": identity,
                        "question": question,
                        "include_all": include_all,
                        **case["metrics"],
                    }
                )
                print(
                    identity,
                    json.dumps(case["metrics"], ensure_ascii=False),
                    flush=True,
                )
        with target.engine.connect() as connection, connection.begin():
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            after = inventory(connection)
        if before != after:
            raise ValueError("Replica data changed during measurement")
        summary = {
            "state": state,
            "cases": results,
            "data_unchanged": True,
            "model_calls": 0,
            "implementation": implementation,
            "passed": len(results) == 24
            and not any(r["methods_truncated"] for r in results),
        }
        write(output / "summary.json", summary)
        return {k: v for k, v in summary.items() if k != "cases"}
    finally:
        target.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "measure"])
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    result = prepare(args.output) if args.action == "prepare" else measure(args.output)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
