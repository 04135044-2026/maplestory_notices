"""Isolated maple_test setup and real-model runs through the frozen HTTP scorer."""

import argparse
import hashlib
import json
import re
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psutil
import sqlalchemy as sa
import uvicorn
from alembic import command
from alembic.config import Config

from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.embedding_models import MODEL_NAMES, load_embeddings
from app.import_node import import_backup
from app.node_backup.backup import Backup
from app.node_backup.catalog import load_catalog
from app.retrieval import build_vectors, documents, sha
from app.retrieval_adapter import create_adapter

SNAPSHOT = ROOT / "data/eval/node-expanded-2026-11-23T09-44-41-593Z.json"
SNAPSHOT_SHA = "85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad"
QUESTIONS_SHA = "2882dfcc754ed3d7875f715cf26a988808f7b9026c1840b9dd3aebc4863fb84d"
NOW = "2026-10-22T04:00:00.000Z"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def isolated_database(schema):
    if not re.fullmatch(r"py_test_[0-9a-f]{32}", schema):
        raise ValueError("A private maple_test schema is required")
    settings = Settings(maple_py_database_url=None)
    if settings.maple_test_database_url is None:
        raise ValueError("Configure MAPLE_TEST_DATABASE_URL")
    db = create_database(postgres_url(settings.maple_test_database_url, "maple_test"))
    db.engine = db.engine.execution_options(schema_translate_map={None: schema})
    with db.engine.connect() as connection:
        if connection.scalar(sa.text("SELECT current_database()")) != "maple_test":
            raise ValueError("Evaluation requires maple_test")
    return db


def initialize(state_path):
    if state_path.exists():
        raise ValueError("Evaluation state already exists; do not overwrite it")
    backup = Backup.read(SNAPSHOT)
    if backup.sha256 != SNAPSHOT_SHA:
        raise ValueError("Frozen snapshot changed")
    schema = "py_test_" + uuid4().hex
    db = isolated_database(schema)
    try:
        with db.engine.begin() as connection:
            connection.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=connection, version_table_schema=schema)
            command.upgrade(config, "head")
            import_backup(connection, backup)
        fallback = {}
        for item in load_catalog(backup):
            for method in item["methods"]:
                if method["id"].startswith("agent-"):
                    fallback[method["id"]] = [
                        s["text"]
                        for s in item["sources"]
                        if s["id"] in method["sourceIds"]
                    ]
        write(
            state_path,
            {
                "schema": schema,
                "owner": "vector-eval-28",
                "snapshot_sha256": backup.sha256,
                "fallback_sources": fallback,
            },
        )
        print(json.dumps({"schema": schema, "database": "maple_test"}), flush=True)
    finally:
        db.close()


class MemorySampler:
    """Sample Python RSS and Ollama service RSS, including model runners."""

    def __init__(self):
        self.stop = threading.Event()
        self.peak = 0
        self.python_peak = 0
        self.ollama_peak = 0
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def sample(self):
        while not self.stop.is_set():
            python = psutil.Process().memory_info().rss
            ollama = 0
            for p in psutil.process_iter(["name", "memory_info"]):
                try:
                    if "ollama" in (p.info["name"] or "").lower():
                        ollama += p.info["memory_info"].rss
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            self.peak = max(self.peak, python + ollama)
            self.python_peak = max(self.python_peak, python)
            self.ollama_peak = max(self.ollama_peak, ollama)
            self.stop.wait(0.1)


def evaluate_group(args, state, db):
    if (
        hashlib.sha256((ROOT / "eval/questions.jsonl").read_bytes()).hexdigest()
        != QUESTIONS_SHA
    ):
        raise ValueError("Frozen question file changed")
    sampler = MemorySampler()
    sampler.thread.start()
    server = None
    thread = None
    try:
        started = time.perf_counter()
        embeddings, spec = load_embeddings(args.model, args.revision)
        load_seconds = time.perf_counter() - started
        revision_key = json.dumps(spec.identity(), sort_keys=True)
        with db.engine.begin() as connection:
            docs, skipped = documents(
                connection, args.composition, state["fallback_sources"]
            )
            started = time.perf_counter()
            build = build_vectors(
                connection, docs, embeddings, spec.name, revision_key, args.composition
            )
            build_seconds = time.perf_counter() - started
            cached = build_vectors(
                connection, docs, embeddings, spec.name, revision_key, args.composition
            )
            if cached["embedded"]:
                raise ValueError(
                    "Identical documents unexpectedly recomputed embeddings"
                )
        mode = f"vector:{args.model}:{args.composition}"
        sources = [
            "app/retrieval.py",
            "app/embedding_models.py",
            "app/retrieval_adapter.py",
            "app/vector_eval.py",
            "uv.lock",
        ]
        implementation = sha(
            "".join(p + (ROOT / p).read_text(encoding="utf-8") for p in sources)
        )
        info = {
            "schema_version": 1,
            "system": "python-vector-evaluation",
            "snapshot_sha256": SNAPSHOT_SHA,
            "fixed_now": NOW,
            "provider": "local",
            "model": None,
            "embedding_model": spec.name,
            "ollama_available": True,
            "generation_enabled": False,
            "organization_baseline": None,
            "organization_sources": [],
            "namespace": state["schema"],
            "mode": mode,
            "model_settings": spec.identity(),
            "implementation_sha256": implementation,
            "candidate_pools": {
                "methods": sorted({d.method_id for d in docs}),
                "fallback_methods": sorted({d.method_id for d in docs if d.fallback}),
                "title_only_methods": skipped,
            },
        }
        app = create_adapter(
            db.engine, embeddings, info, revision_key, args.composition
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(
            target=lambda: server.run(sockets=[sock]), daemon=True
        )
        thread.start()
        for _ in range(200):
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError("Evaluation HTTP server failed")
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("Evaluation HTTP server did not start")
        sys.path.insert(0, str(ROOT / "eval"))
        from run import evaluate

        modes = [mode] + (["keyword"] if args.keyword else [])
        result = evaluate(
            SimpleNamespace(
                questions=ROOT / "eval/questions.jsonl",
                questions_sha256=QUESTIONS_SHA,
                snapshot_sha256=SNAPSHOT_SHA,
                fixed_now=NOW,
                base_url=f"http://127.0.0.1:{port}",
                output=args.output,
                level="search",
                modes=modes,
                organization="skip",
                resume=False,
            )
        )
        if result:
            raise RuntimeError("Evaluation requests failed; inspect private report")
        details = [
            json.loads(line)
            for line in (args.output / "details.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        distances, strata = [], {}
        for detail in details:
            if detail["mode"] != mode:
                continue
            ranking = detail["response"]["trace"]["ranking"]
            correct = [
                (i, r)
                for i, r in enumerate(ranking, 1)
                if r["method_id"] in detail["expected_method_ids"]
            ]
            first = correct[0] if correct else None
            distances.append(
                {
                    "question_id": detail["id"],
                    "top1_distance": ranking[0]["distance"] if ranking else None,
                    "first_correct_distance": first[1]["distance"] if first else None,
                    "first_correct_rank": first[0] if first else None,
                    "in_top12": bool(first and first[0] <= 12),
                    "missing_reason": None
                    if first
                    else "no_expected_method_in_corpus"
                    if detail["answerable"]
                    else "unanswerable",
                    "agent_expected": any(
                        mid.startswith("agent-")
                        for mid in detail["expected_method_ids"]
                    ),
                }
            )
        for mode_name in modes:
            strata[mode_name] = {}
            for label, agent in [("agent", True), ("other", False)]:
                subset = [
                    d
                    for d in details
                    if d["mode"] == mode_name
                    and d["answerable"]
                    and any(
                        mid.startswith("agent-") for mid in d["expected_method_ids"]
                    )
                    == agent
                ]
                strata[mode_name][label] = {
                    "questions": len(subset),
                    "method_recall_at_5": sum(
                        d["score"]["method"]["recall_at_5"] for d in subset
                    )
                    / len(subset)
                    if subset
                    else None,
                }
        write(args.output / "distances.json", distances)
        write(
            args.output / "performance.json",
            {
                "model": spec.identity(),
                "composition": args.composition,
                "model_load_seconds": load_seconds,
                "build_seconds": build_seconds,
                "build": build,
                "cache_verification": cached,
                "query_mean_seconds": sum(
                    d["elapsed_seconds"] for d in details if d["mode"] == mode
                )
                / 38,
                "sampled_peak_rss_bytes": sampler.peak,
                "python_peak_rss_bytes": sampler.python_peak,
                "ollama_peak_rss_bytes": sampler.ollama_peak,
                "sample_interval_seconds": 0.1,
                "strata": strata,
            },
        )
    finally:
        if server:
            server.should_exit = True
        if thread:
            thread.join(timeout=10)
        sampler.stop.set()
        sampler.thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "run", "cleanup"])
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--model", choices=list(MODEL_NAMES))
    parser.add_argument("--revision")
    parser.add_argument("--composition", choices=["method", "block"])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--keyword", action="store_true")
    args = parser.parse_args()
    if args.action == "init":
        initialize(args.state)
        return
    state = json.loads(args.state.read_text(encoding="utf-8"))
    if (
        state.get("owner") != "vector-eval-28"
        or state["snapshot_sha256"] != SNAPSHOT_SHA
    ):
        raise ValueError("Unrecognized evaluation state")
    db = isolated_database(state["schema"])
    try:
        if args.action == "cleanup":
            with db.engine.begin() as connection:
                connection.execute(sa.schema.DropSchema(state["schema"], cascade=True))
            write(
                args.state.with_name("closed.json"),
                {"schema": state["schema"], "removed": True, "database": "maple_test"},
            )
        else:
            if not args.model or not args.composition or not args.output:
                raise ValueError("run requires model, composition and output")
            evaluate_group(args, state, db)
    finally:
        db.close()


if __name__ == "__main__":
    main()
