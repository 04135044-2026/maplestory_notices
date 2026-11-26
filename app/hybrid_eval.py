"""Observe first, fit offline, then independently score locked thresholds."""

import argparse
import hashlib
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa
import uvicorn

from app import models as m
from app.config import ROOT
from app.embedding_models import load_embeddings
from app.retrieval import documents, sha
from app.retrieval_adapter import create_adapter
from app.retrieval_thresholds import choose_threshold, rejected
from app.vector_eval import NOW, QUESTIONS_SHA, SNAPSHOT_SHA, isolated_database, write

SUPPLEMENT_SHA = "46acee60da72bb3dad8f1ebb5acebe59280ec8b38dffd75ccdcc758b1a4ce4cd"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_details(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@contextmanager
def serving(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError("HTTP adapter failed to start")
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("HTTP adapter startup timed out")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def readonly(connection):
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")


def audit(connection):
    return [
        dict(r)
        for r in connection.execute(
            sa.select(
                m.retrieval_vectors.c.id,
                m.retrieval_vectors.c.text_hash,
                sa.func.md5(sa.cast(m.retrieval_vectors.c.embedding, sa.Text)).label(
                    "vector_hash"
                ),
            ).order_by(m.retrieval_vectors.c.id)
        ).mappings()
    ]


def validate_cache(connection, composition, fallback, spec):
    docs, title_only = documents(connection, composition, fallback)
    revision_key = json.dumps(spec.identity(), sort_keys=True)
    expected = {
        sha(
            json.dumps(
                [
                    d.method_id,
                    d.version_id,
                    d.block_id,
                    spec.name,
                    revision_key,
                    composition,
                    sha(d.text),
                ]
            )
        )
        for d in docs
    }
    t = m.retrieval_vectors
    existing = set(
        connection.scalars(
            sa.select(t.c.id).where(
                t.c.model_name == spec.name,
                t.c.model_revision == revision_key,
                t.c.composition == composition,
            )
        )
    )
    if expected != existing:
        raise ValueError("Issue 28 vector cache differs from current frozen documents")
    return {
        "documents": len(expected),
        "reused": len(expected),
        "embedded": 0,
        "methods": len({d.method_id for d in docs}),
        "title_only_methods": title_only,
    }


def run_session(
    engine, embeddings, spec, composition, threshold, modes, output, metadata
):
    sys.path.insert(0, str(ROOT / "eval"))
    from run import evaluate

    info = {
        **metadata,
        "schema_version": 1,
        "system": "python-hybrid-evaluation",
        "snapshot_sha256": SNAPSHOT_SHA,
        "fixed_now": NOW,
        "provider": "local",
        "model": None,
        "embedding_model": spec.name,
        "model_settings": spec.identity(),
        "ollama_available": True,
        "generation_enabled": False,
        "organization_baseline": None,
        "organization_sources": [],
        "mode": f"vector:e5-small:{composition}",
        "modes": modes,
        "threshold": threshold,
    }
    revision_key = json.dumps(spec.identity(), sort_keys=True)
    app = create_adapter(
        engine, embeddings, info, revision_key, composition, threshold=threshold
    )
    all_details = []
    with serving(app) as base_url:
        for label, filename, digest in [
            ("original", "questions.jsonl", QUESTIONS_SHA),
            ("supplement", "questions-traps-supplement.jsonl", SUPPLEMENT_SHA),
        ]:
            directory = output / label
            result = evaluate(
                SimpleNamespace(
                    questions=ROOT / "eval" / filename,
                    questions_sha256=digest,
                    snapshot_sha256=SNAPSHOT_SHA,
                    fixed_now=NOW,
                    base_url=base_url,
                    output=directory,
                    level="search",
                    modes=modes,
                    organization="skip",
                    resume=False,
                )
            )
            if result:
                raise RuntimeError(
                    "Evaluation request failed; no curve may use failed observations"
                )
            all_details.extend(
                {**d, "question_set": label}
                for d in read_details(directory / "details.jsonl")
            )
    return all_details


def curve_distances(details, threshold):
    values = [
        (d["id"], d["response"]["trace"]["top1_distance"])
        for d in details
        if d["response"]["trace"]["top1_distance"] is not None
    ]
    if threshold is None:
        return {"threshold": None, "nearest": None, "nearest_other": None}
    nearest = min(abs(distance - threshold) for _, distance in values)
    other = [(qid, distance) for qid, distance in values if distance != threshold]
    nearest_other = (
        min(abs(distance - threshold) for _, distance in other) if other else None
    )
    return {
        "threshold": threshold,
        "nearest": {
            "gap": nearest,
            "ids": [
                qid for qid, distance in values if abs(distance - threshold) == nearest
            ],
        },
        "nearest_other": {
            "gap": nearest_other,
            "ids": [
                qid
                for qid, distance in other
                if abs(distance - threshold) == nearest_other
            ],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError(
            "Use a new output directory; completed observations are immutable"
        )
    for filename, digest in [
        ("questions.jsonl", QUESTIONS_SHA),
        ("questions-traps-supplement.jsonl", SUPPLEMENT_SHA),
    ]:
        if file_hash(ROOT / "eval" / filename) != digest:
            raise ValueError("Frozen evaluation questions changed")
    state = json.loads(args.state.read_text(encoding="utf-8"))
    if (
        state.get("owner") != "vector-eval-28"
        or state["snapshot_sha256"] != SNAPSHOT_SHA
    ):
        raise ValueError("Unrecognized issue 28 state")
    protected_paths = [
        "eval/questions.jsonl",
        "eval/questions-traps-supplement.jsonl",
        "eval/run.py",
        "eval/scoring.py",
        "data/eval/node-expanded-2026-11-23T09-44-41-593Z.json",
    ]
    protected = {p: file_hash(ROOT / p) for p in protected_paths}
    db = isolated_database(state["schema"])
    sa.event.listen(db.engine, "begin", readonly)
    try:
        with db.engine.connect() as conn:
            before = audit(conn)
            assert conn.scalar(sa.text("SHOW transaction_read_only")) == "on"
        print(
            "Loading pinned e5 model once for both compositions and both phases",
            flush=True,
        )
        embeddings, spec = load_embeddings("e5-small", REVISION)
        cache = {}
        with db.engine.connect() as conn:
            for composition in ["method", "block"]:
                cache[composition] = validate_cache(
                    conn, composition, state["fallback_sources"], spec
                )
        sources = [
            "app/hybrid_retrieval.py",
            "app/retrieval_thresholds.py",
            "app/retrieval_adapter.py",
            "app/hybrid_eval.py",
            "app/retrieval.py",
            "app/embedding_models.py",
            "uv.lock",
        ]
        implementation = sha(
            "".join(p + (ROOT / p).read_text(encoding="utf-8") for p in sources)
        )
        metadata = {
            "namespace": state["schema"],
            "implementation_sha256": implementation,
            "cache": cache,
        }
        write(args.output / "protected-before.json", protected)
        for p in sources:
            target = args.output / "implementation" / p
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text((ROOT / p).read_text(encoding="utf-8"), encoding="utf-8")
        observed = {}
        for composition in ["method", "block"]:
            print(f"Unthresholded phase: {composition}", flush=True)
            observed[composition] = run_session(
                db.engine,
                embeddings,
                spec,
                composition,
                None,
                [f"vector:e5-small:{composition}", f"hybrid:e5-small:{composition}"],
                args.output / "unthresholded" / composition,
                metadata,
            )
        curves = {}
        for composition, details in observed.items():
            hybrid = [d for d in details if d["mode"].startswith("hybrid:")]
            assert len(hybrid) == 54 and sum(d["answerable"] for d in hybrid) == 36
            curves[composition] = choose_threshold(hybrid)
            curves[composition]["observations_sha256"] = sha(
                json.dumps(hybrid, sort_keys=True)
            )
            curves[composition]["distances"] = curve_distances(
                hybrid, curves[composition]["selected"]["threshold"]
            )
        # The complete curves are persisted before either selected-threshold run.
        write(args.output / "curves.json", curves)
        formal = {}
        for composition in ["method", "block"]:
            threshold = curves[composition]["selected"]["threshold"]
            print(f"Formal phase: {composition}, threshold={threshold!r}", flush=True)
            formal[composition] = run_session(
                db.engine,
                embeddings,
                spec,
                composition,
                threshold,
                [f"hybrid:e5-small:{composition}"],
                args.output / "formal" / composition,
                metadata,
            )
            predictions = {
                d["id"]: rejected(d, threshold)
                for d in observed[composition]
                if d["mode"].startswith("hybrid:")
            }
            for detail in formal[composition]:
                if detail["response"]["not_found"] != predictions[detail["id"]]:
                    raise ValueError(
                        "Formal result differs from frozen curve prediction"
                    )
            positives = [d for d in formal[composition] if d["answerable"]]
            traps = [d for d in formal[composition] if not d["answerable"]]
            actual_recall = (
                sum(d["score"]["method"]["recall_at_5"] for d in positives) / 36
            )
            actual_traps = sum(d["score"]["correct_rejection"] for d in traps)
            selected = curves[composition]["selected"]
            if (
                abs(actual_recall - selected["method_recall_at_5"]) > 1e-12
                or actual_traps != selected["trap_rejections"]
            ):
                raise ValueError("Formal metrics differ from selected curve point")
            print(
                f"Confirmed curve point {composition}: "
                f"recall={actual_recall}, traps={actual_traps}",
                flush=True,
            )
        with db.engine.connect() as conn:
            unchanged = audit(conn) == before
        after = {p: file_hash(ROOT / p) for p in protected_paths}
        if after != protected or not unchanged:
            raise ValueError("Protected inputs or retained vectors changed")
        write(
            args.output / "integrity.json",
            {
                "protected_before": protected,
                "protected_after": after,
                "vector_cache_unchanged": unchanged,
                "database": "maple_test",
                "schema": state["schema"],
                "read_only_transactions": True,
                "cache": cache,
                "model": spec.identity(),
                "complete": True,
            },
        )
        print(
            "Both phases completed; vector cache and frozen inputs unchanged",
            flush=True,
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
