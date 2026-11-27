"""Read-only private-cache player QA evaluation; no website integration."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa

from app.config import ROOT
from app.embedding_models import load_embeddings
from app.hybrid_eval import (
    REVISION,
    SUPPLEMENT_SHA,
    audit,
    file_hash,
    readonly,
    serving,
    validate_cache,
)
from app.player_qa import (
    Generator,
    MethodRetriever,
    PlayerQA,
    RateLimiter,
    sha256_prompt,
)
from app.qa_models import configured_models
from app.retrieval import sha
from app.retrieval_adapter import create_adapter
from app.vector_eval import (
    NOW,
    QUESTIONS_SHA,
    SNAPSHOT,
    SNAPSHOT_SHA,
    isolated_database,
    write,
)

QA_SHA = "2f496fbbbeaad8a1dcc20c1644d7e314b7260981e41f06780eba688e8e0f5c30"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["gemini", "codex"], required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    models, interval = configured_models(args.provider)
    sources = sorted(
        [
            str(p.relative_to(ROOT)).replace("\\", "/")
            for p in (ROOT / "app").glob("*.py")
        ]
    ) + [
        "eval/run.py",
        "eval/qa_recovery.py",
        "eval/qa_report.py",
        "eval/scoring.py",
        "eval/codex_chat.mjs",
        "legacy/src/codex.mjs",
        "legacy/src/notice.mjs",
        "uv.lock",
    ]
    configuration = {
        "models": [[p, n] for p, n, _ in models],
        "interval": interval,
        "prompt_sha256": sha256_prompt(),
    }
    implementation = sha(
        json.dumps({p: file_hash(ROOT / p) for p in sources}, sort_keys=True)
        + json.dumps(configuration, sort_keys=True)
    )
    state = json.loads(args.state.read_text(encoding="utf-8"))
    if (
        state.get("owner") != "vector-eval-28"
        or state["snapshot_sha256"] != SNAPSHOT_SHA
    ):
        raise ValueError("Unrecognized private cache state")
    frozen = {
        "eval/questions.jsonl": QUESTIONS_SHA,
        "eval/questions-traps-supplement.jsonl": SUPPLEMENT_SHA,
        "eval/questions-traps-qa.jsonl": QA_SHA,
        str(SNAPSHOT.relative_to(ROOT)).replace("\\", "/"): SNAPSHOT_SHA,
    }
    for path, digest in frozen.items():
        if file_hash(ROOT / path) != digest:
            raise ValueError("Frozen evaluation input changed")
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = args.output / "manifest.json"
    identity = {
        "implementation_sha256": implementation,
        "configuration": configuration,
        "frozen": frozen,
        "schema": state["schema"],
    }
    if manifest.exists():
        if (
            not args.resume
            or json.loads(manifest.read_text(encoding="utf-8")) != identity
        ):
            raise ValueError(
                "Existing run requires --resume and identical configuration"
            )
    else:
        write(manifest, identity)
    for path in sources:
        target = args.output / "implementation" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / path).read_bytes())
    db = isolated_database(state["schema"])
    sa.event.listen(db.engine, "begin", readonly)
    try:
        with db.engine.connect() as conn:
            before = audit(conn)
            assert conn.scalar(sa.text("SHOW transaction_read_only")) == "on"
        embeddings, spec = load_embeddings("e5-small", REVISION)
        with db.engine.connect() as conn:
            cache = validate_cache(conn, "block", state["fallback_sources"], spec)
        revision = json.dumps(spec.identity(), sort_keys=True)
        now = datetime.fromisoformat(NOW.replace("Z", "+00:00"))
        retriever = MethodRetriever(
            engine=db.engine,
            embeddings=embeddings,
            model_name=spec.name,
            revision=revision,
            now=now,
        )
        qa = PlayerQA(
            db.engine, retriever, Generator(models, limiter=RateLimiter(interval)), now
        )
        info = {
            "schema_version": 1,
            "system": "python-player-qa",
            "snapshot_sha256": SNAPSHOT_SHA,
            "fixed_now": NOW,
            "provider": args.provider,
            "model": models[0][1],
            "embedding_model": spec.name,
            "ollama_available": True,
            "generation_enabled": True,
            "organization_baseline": None,
            "organization_sources": [],
            "namespace": state["schema"],
            "implementation_sha256": implementation,
            "qa_configuration": configuration,
            "mode": "hybrid:e5-small:block",
            "cache": cache,
        }
        app = create_adapter(db.engine, embeddings, info, revision, "block", qa=qa)
        sys.path.insert(0, str(ROOT / "eval"))
        from run import evaluate

        results = []
        quota_guard = []
        with serving(app) as base_url:
            for label, filename, digest, level in [
                ("answer", "questions.jsonl", QUESTIONS_SHA, "answer"),
                ("pipeline-original", "questions.jsonl", QUESTIONS_SHA, "pipeline"),
                (
                    "pipeline-supplement",
                    "questions-traps-supplement.jsonl",
                    SUPPLEMENT_SHA,
                    "pipeline",
                ),
                ("pipeline-qa", "questions-traps-qa.jsonl", QA_SHA, "pipeline"),
            ]:
                print(f"Running {args.provider}: {label}", flush=True)
                results.append(
                    evaluate(
                        SimpleNamespace(
                            questions=ROOT / "eval" / filename,
                            questions_sha256=digest,
                            snapshot_sha256=SNAPSHOT_SHA,
                            fixed_now=NOW,
                            base_url=base_url,
                            output=args.output / label,
                            level=level,
                            modes=["pipeline"],
                            organization="skip",
                            resume=args.resume,
                            qa_recovery=True,
                            quota_guard=quota_guard,
                        )
                    )
                )
                if results[-1] == 2:
                    break
        with db.engine.connect() as conn:
            unchanged = audit(conn) == before
        frozen_unchanged = all(
            file_hash(ROOT / p) == digest for p, digest in frozen.items()
        )
        write(
            args.output / "integrity.json",
            {
                "database": "maple_test",
                "read_only": True,
                "cache": cache,
                "cache_unchanged": unchanged,
                "frozen_unchanged": frozen_unchanged,
                "complete": len(results) == 4
                and all(result in (0, 1) for result in results),
                "request_errors": any(results),
                "implementation_sha256": implementation,
            },
        )
        if not unchanged or not frozen_unchanged:
            raise ValueError("Cache or frozen input changed")
    finally:
        db.close()


if __name__ == "__main__":
    main()
