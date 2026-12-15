"""Read-only, resumable issue 55 measurement against the issue 50 replica."""

import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa

from app.config import ROOT
from app.player_qa import MethodRetriever
from app.qa_category_contexts import category_contexts, human_json
from app.reward_class_cli import write
from app.site_embeddings import load_site_embeddings
from app.term_store import load_terms
from app.vector_eval import isolated_database
from maintenance.qa_category_measure import (
    QUESTION_FILE,
    QUESTIONS_SHA256,
    inventory,
    read,
)

CONDITIONS_FILE = ROOT / "eval/qa-category-conditions.jsonl"
CONDITIONS = (
    "活動有哪些點裝可以獲得?免費的",
    "等級還不到200可以拿哪些勳章",
    "這個月可以拿到哪些騎寵",
)
CONDITION_BYTES = "".join(
    json.dumps({"id": f"condition-{i:02d}", "question": q}, ensure_ascii=False) + "\n"
    for i, q in enumerate(CONDITIONS, 1)
).encode("utf-8")
CONDITIONS_SHA256 = "ff907636c4a8b88578362de63a9fff9789cb5b6d274c8775b6bbeef763afc7df"


def frozen_questions():
    for path, expected in (
        (QUESTION_FILE, QUESTIONS_SHA256),
        (CONDITIONS_FILE, CONDITIONS_SHA256),
    ):
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Frozen question checksum mismatch")
    return [
        json.loads(line)
        for path in (QUESTION_FILE, CONDITIONS_FILE)
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def list_identity(pack):
    return [
        {k: c[k] for k in ("activity_id", "method_id", "reward_list", "table_rows")}
        for c in pack["contexts"]
    ]


def require_replica(connection, schema):
    if (
        connection.exec_driver_sql("SELECT current_database()").scalar_one()
        != "maple_test"
    ):
        raise ValueError("Measurement requires maple_test")
    if not connection.scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pg_namespace WHERE nspname=:schema)"),
        {"schema": schema},
    ):
        raise ValueError("Issue 50 replica missing; stop without recreating it")


def measure(baseline, output):
    questions = frozen_questions()
    state = read(baseline / "state.json")
    # Stage 2 appended paid-call audit rows to this same replica. Accept only
    # that approved inventory; all source and classification tables stay frozen.
    audit = read(baseline.parent / "50-stage2/integrity.json")
    backup = read(baseline / "backup.json")["tables"]
    if not audit["only_model_calls_changed"] or any(
        audit["after"][name] != value
        for name, value in backup.items()
        if name != "model_calls"
    ):
        raise ValueError("Issue 50 stage 2 changed source data; stop")
    implementation = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in [
            *sorted((ROOT / "app").glob("*.py")),
            Path(__file__).resolve(),
        ]
    }
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "state": state,
        "implementation": implementation,
        "conditions_sha256": CONDITIONS_SHA256,
        "approved_inventory": audit["after"],
    }
    checkpoint = output / "manifest.json"
    if checkpoint.exists() and read(checkpoint) != manifest:
        raise ValueError("Inputs changed; use a new output directory")
    write(checkpoint, manifest)
    target = isolated_database(state["schema"])
    now = datetime.fromisoformat(state["now"])
    try:
        with target.engine.connect() as connection, connection.begin():
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_replica(connection, state["schema"])
            before = inventory(connection)
            if before != audit["after"]:
                raise ValueError(
                    "Replica differs from approved issue 50 inventory; stop"
                )
        embeddings, spec = load_site_embeddings(state["embedding_revision"])
        results = []
        for row in questions:
            for include_all in (False, True):
                identity = f"{row['id']}-{'all' if include_all else 'active'}"
                path = output / "cases" / f"{identity}.json"
                if path.exists():
                    case = read(path)
                else:
                    retriever = MethodRetriever(
                        engine=target.engine,
                        embeddings=embeddings,
                        model_name=spec.name,
                        revision=spec.revision,
                        now=now,
                        site_options={"include_all": include_all},
                    )
                    document = retriever.invoke(row["question"])[0]
                    contexts = json.loads(document.page_content)
                    with target.engine.connect() as connection, connection.begin():
                        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                        terms = load_terms(connection)
                        pack = category_contexts(
                            connection,
                            row["question"],
                            contexts,
                            terms,
                            now,
                            qa_v3=True,
                        )
                        counts = Counter(
                            terms.classify(r["name"])["fine"] or "未分類"
                            for r in pack["table_rows"]
                            if r["kind"] == "reward"
                        )
                    original = None
                    if row["id"].startswith("category-") and row["id"] != "category-12":
                        old = read(baseline / "cases" / f"{identity}.json")
                        original = list_identity(pack) == list_identity(old["new"])
                    point_only = None
                    if row["id"] in {"category-12", "condition-01"}:
                        point_only = bool(counts) and set(counts) == {"點裝"}
                    case = {
                        "id": identity,
                        "state": state,
                        "question": row["question"],
                        "include_all": include_all,
                        "retrieval": document.metadata,
                        "new": pack,
                        "metrics": {
                            "chars": len(
                                human_json(
                                    pack["contexts"],
                                    row["question"],
                                    now,
                                    category_scope=pack["category_scope"],
                                )
                            ),
                            **pack["trace"],
                            "fine_counts": dict(counts),
                            "unchanged_list": original,
                            "point_only": point_only,
                        },
                    }
                    write(path, case)
                results.append({"id": identity, **case["metrics"]})
                print(
                    identity,
                    json.dumps(case["metrics"], ensure_ascii=False),
                    flush=True,
                )
        with target.engine.connect() as connection, connection.begin():
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            after = inventory(connection)
        summary = {
            **manifest,
            "cases": results,
            "data_unchanged": before == after,
            "model_calls": 0,
            "passed": before == after
            and len(results) == 30
            and all(
                not r["methods_truncated"]
                and r["unchanged_list"] is not False
                and r["point_only"] is not False
                for r in results
            ),
        }
        write(output / "summary.json", summary)
        return {
            k: v for k, v in summary.items() if k not in {"cases", "implementation"}
        }
    finally:
        target.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    print(
        json.dumps(measure(args.baseline, args.output), ensure_ascii=False), flush=True
    )


if __name__ == "__main__":
    main()
