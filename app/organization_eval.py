"""Frozen org-v1 evaluation in a dedicated maple_test schema."""

import argparse
import hashlib
import json
import random
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app import models as m
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.hybrid_eval import file_hash, readonly, serving
from app.node_backup.backup import Backup
from app.node_backup.catalog import analyzed_items
from app.node_backup.html import original_blocks
from app.organization import PROMPT, notice_result, organize_method, period_metrics
from app.organization_recovery import OrganizationRecovery
from app.player_qa import Generator, RateLimiter
from app.qa_evidence import evidence
from app.qa_models import configured_models
from app.row_builder import build_rows
from app.row_writer import write_rows
from app.rule_splitting import split_notice
from app.vector_eval import (
    NOW,
    QUESTIONS_SHA,
    SNAPSHOT,
    SNAPSHOT_SHA,
    isolated_database,
    write,
)
from eval.qa_recovery import read_rows, replace_rows

MANIFEST = ROOT / "data/eval/issue08-expanded-manifest.json"
CALLS = ROOT / "data/eval/issue08-model-calls.json"
FROZEN = {
    str(SNAPSHOT.relative_to(ROOT)): SNAPSHOT_SHA,
    "eval/questions.jsonl": QUESTIONS_SHA,
    str(
        MANIFEST.relative_to(ROOT)
    ): "89b0a952f2be752440f9e95e1ebd4e7d65b97848222b7422ad616d3c045bc965",
    str(
        CALLS.relative_to(ROOT)
    ): "e266c03603f9da184241e7e91a98359808cdd29d3a4a92b885649084ad03622e",
}


def frozen_sources():
    for path, digest in FROZEN.items():
        if file_hash(ROOT / path) != digest:
            raise ValueError("Frozen evaluation input changed")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    backup = Backup.read(SNAPSHOT)
    sources = [s for s in manifest["source"]["imports"] if s["kind"] == "version"]
    if len(sources) != 17 or manifest["sha256"] != backup.sha256:
        raise ValueError("Organization requires the frozen 17 sources")
    registry = backup.json("discovery.json")["entries"]
    for source in sources:
        entry = registry[source["id"]]
        if entry["url"] != source["url"]:
            raise ValueError("Source identity changed")
        source["snapshot"] = entry["snapshot"]
        source["html_sha256"] = hashlib.sha256(
            backup.files[entry["snapshot"]]
        ).hexdigest()
    return backup, sources


def prepare(backup, sources):
    notices, snapshots, items = {}, {}, []
    for source in sources:
        name = source["snapshot"]
        notice = {k: source[k] for k in ("id", "url", "title", "kind")}
        notices[source["id"]] = notice
        snapshots[name] = {
            "notice_id": source["id"],
            "html": backup.files[name],
            "captured_at": datetime.fromisoformat(NOW),
        }
        split = split_notice(notice, backup.text(name), "v1")
        for item in split:
            item["discoverySnapshot"] = name
        items.extend(split)
    return build_rows(
        notices=notices,
        snapshot_data=snapshots,
        items=items,
        comparison_time=datetime.fromisoformat(NOW),
    )[0]


class OrganizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str


def annotate_images(block, structure):
    """Expose image locations without sending URLs or image contents."""
    count = len(structure.get("images", [])) + int(bool(structure.get("image")))
    block["image_positions"] = list(range(1, count + 1))
    if count and not block["text"] and block["kind"] != "table":
        block["kind"] = "image"


class OrganizationService:
    def __init__(self, contexts, generator, output, now):
        self.contexts, self.generator, self.now = contexts, generator, now
        self.output = output
        self.recovery = OrganizationRecovery(
            output, read_rows(output / "details.jsonl")
        )

    def organize(self, source_id):
        contexts = self.contexts[source_id]
        for round_number in range(3):
            for context in contexts:
                identity = (context["method_id"], "organization")
                previous = self.recovery.previous(identity)
                if previous is not None and not self.recovery.eligible(previous):
                    continue
                if previous is None and round_number:
                    continue
                result = organize_method(self.generator, context, self.now)
                replace_rows(
                    self.output / "attempts.jsonl",
                    read_rows(self.output / "attempts.jsonl")
                    + [{"method_id": identity[0], "response": result}],
                )
                row = {
                    "id": identity[0],
                    "mode": identity[1],
                    "response": result,
                    "error": result.get("error"),
                    "recovery_round": previous.get("recovery_round", 0) + 1
                    if previous
                    else 0,
                }
                self.recovery.accept(row)
                print(
                    json.dumps(
                        {
                            "method": identity[0],
                            "success": result["success"],
                            "round": row["recovery_round"],
                        }
                    ),
                    flush=True,
                )
                if self.recovery.stopped:
                    return None
            self.recovery.flush()
        methods = [
            self.recovery.previous((c["method_id"], "organization"))["response"]
            for c in contexts
        ]
        return notice_result(source_id, methods)


def create_app(service, info):
    app = FastAPI()

    @app.get("/eval/info")
    def metadata():
        return info

    @app.post("/eval/organize")
    def organize(request: OrganizeRequest):
        if request.source_id not in service.contexts:
            return JSONResponse({"error": {"code": "UNKNOWN_SOURCE"}}, status_code=404)
        result = service.organize(request.source_id)
        if result is None:
            code = service.recovery.stop_code
            return JSONResponse(
                {"error": {"code": code}},
                status_code=402 if code == "PAYMENT_REQUIRED" else 503,
            )
        return result

    return app


def node_methods(backup, sources, now):
    analysis = backup.json("notice-analysis.json")
    results = []
    for source in sources:
        entry = analysis.get(source["id"], {})
        published = entry.get("published")
        if not published:
            continue
        blocks = original_blocks(backup.text(published["snapshot"]), entry["url"])
        by_id = {b["id"]: b for b in blocks}
        for item in analyzed_items(entry) or []:
            for method in item["methods"]:
                facts = [
                    {"kind": f["kind"], "text": f["text"], "block_ids": [f["source"]]}
                    for f in method["original_method"]["facts"]
                ]
                results.append(
                    {
                        "method_id": method["id"],
                        "facts": facts,
                        "uncertain": any(f["kind"] == "uncertain" for f in facts),
                        "invalid_block_ids": [
                            bid
                            for f in facts
                            for bid in f["block_ids"]
                            if bid not in by_id
                        ],
                        **period_metrics(facts, blocks, now),
                    }
                )
    return results


def summarize_methods(methods):
    successful = [m for m in methods if m.get("success", True)]
    count = len(methods)
    total = sum(
        len(m.get("output", {}).get("facts", m.get("facts", []))) for m in successful
    )
    rejected = sum(len(m.get("rejected_facts", [])) for m in successful)
    return {
        "methods": count,
        "successful": len(successful),
        "failed_methods": count - len(successful),
        "success_ratio": len(successful) / count if count else None,
        "model_complete_ratio": sum(
            m.get("output", {}).get("complete", False) for m in successful
        )
        / count
        if count
        else None,
        "uncertain_methods": sum(m["uncertain"] for m in successful),
        "cited_date_ratio": sum(m["cited_date"] for m in successful) / count
        if count
        else None,
        # Output-free failures have no usable timeline and remain unknown.
        "time_uncertain": sum(m["time_uncertain"] for m in successful)
        + count
        - len(successful),
        "time_uncertain_ratio": (
            sum(m["time_uncertain"] for m in successful) + count - len(successful)
        )
        / count
        if count
        else None,
        "rejected_facts": rejected,
        "facts": total,
        "rejected_fact_ratio": rejected / total if total else 0,
    }


def review_sample(notices, output):
    rng = random.Random(32)
    selected, rest = [], []
    for notice in sorted(notices, key=lambda n: n["source_id"]):
        methods = sorted(notice["output"], key=lambda m: m["method_id"])
        if methods:
            choice = rng.choice(methods)
            selected.append({"source_id": notice["source_id"], **choice})
            rest.extend(
                {"source_id": notice["source_id"], **m}
                for m in methods
                if m is not choice
            )
    selected.extend(rng.sample(rest, min(max(0, 20 - len(selected)), len(rest))))
    write(output / "review-sample.json", selected)
    text = ["# org-v1 quality review", "Seed: 32. Claude review pending."]
    for method in selected:
        text.extend(
            [
                "\n## "
                + method["input"]["notice_title"]
                + " / "
                + method["input"]["method_name"],
                "```json\n"
                + json.dumps(method, ensure_ascii=False, indent=2)
                + "\n```",
            ]
        )
    (output / "review-sample.md").write_text("\n\n".join(text), encoding="utf-8")


def comparison_markdown(comparison):
    rows = [
        "# Organization evaluation: org-v1",
        "",
        "| Metric | Python / Gemini | Node baseline |",
        "| --- | ---: | ---: |",
    ]
    for label, key in [
        ("Complete notices", "complete"),
        ("Partial notices", "partial"),
        ("Failed notices", "failed"),
        ("Split failures", "split_failed"),
        ("Notices with timeouts", "timed_out"),
        ("Methods", "methods"),
        ("Method success ratio", "success_ratio"),
        ("Model self-complete ratio", "model_complete_ratio"),
        ("Methods containing uncertain facts", "uncertain_methods"),
        ("Cited original date ratio", "cited_date_ratio"),
        ("Time uncertain methods", "time_uncertain"),
        ("Time uncertain ratio", "time_uncertain_ratio"),
        ("Rejected fact ratio", "rejected_fact_ratio"),
    ]:
        values = []
        for system in ["python", "node"]:
            value = comparison[system].get(key)
            values.append(
                "N/A"
                if value is None
                else f"{value:.1%}"
                if key.endswith("ratio")
                else str(value)
            )
        rows.append(f"| {label} | {' | '.join(values)} |")
    rows.extend(
        [
            "",
            "Only 17 notices; method counts differ. Input differs in rule "
            "splitting, per-method calls and textual tables. No prompt tuning. "
            "Gemini aliases may update. Claude quality review pending.",
            "",
            "```json",
            json.dumps(
                {k: v for k, v in comparison.items() if k not in {"python", "node"}},
                ensure_ascii=False,
                indent=2,
            ),
            "```",
        ]
    )
    return "\n".join(rows) + "\n"


def personal_impact(sources):
    """Read current personal data only; never migrate or write maple_py."""
    settings = Settings()
    if settings.maple_py_database_url is None:
        return {"available": False}
    db = create_database(postgres_url(settings.maple_py_database_url, "maple_py"))
    sa.event.listen(db.engine, "begin", readonly)
    try:
        with db.engine.connect() as conn:
            if conn.scalar(sa.text("SELECT current_database()")) != "maple_py":
                raise ValueError("Personal impact requires maple_py")
            aids = conn.scalars(
                sa.select(m.activities.c.id).where(
                    m.activities.c.notice_id.in_([s["id"] for s in sources]),
                    m.activities.c.id.startswith("agent-"),
                )
            ).all()
            latest = {}
            for row in conn.execute(
                sa.select(m.correction_versions)
                .where(m.correction_versions.c.activity_id.in_(aids))
                .order_by(m.correction_versions.c.id)
            ).mappings():
                latest[(row["activity_id"], row["method_id"], row["field"])] = row
            from app.watch import current_targets

            targets = current_targets(conn)
            watch_ids = {
                wid
                for wid, t in targets.items()
                if t["url"].split("/")[-1].split("#")[0] in aids
            }
            watch_ids.update(
                conn.scalars(
                    sa.select(m.watch_sources.c.watch_id).where(
                        m.watch_sources.c.activity_id.in_(aids)
                    )
                ).all()
            )
            watches = conn.scalars(
                sa.select(m.watches.c.id).where(m.watches.c.id.in_(watch_ids))
            ).all()
            return {
                "available": True,
                "read_only": True,
                "agent_activities": len(aids),
                "corrections": sum(bool(r["text"]) for r in latest.values()),
                "watches": len(watches),
                "watch_ids": watches,
            }
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    backup, sources = frozen_sources()
    models, interval = configured_models("gemini")
    now = datetime.fromisoformat(NOW)
    args.output.mkdir(parents=True, exist_ok=True)
    state_path = args.output / "state.json"
    files = sorted((ROOT / "app").glob("*.py")) + [
        ROOT / p
        for p in [
            "eval/run.py",
            "eval/scoring.py",
            "eval/qa_recovery.py",
            "eval/README.md",
            "uv.lock",
        ]
    ]
    identity = {
        "implementation": {str(p.relative_to(ROOT)): file_hash(p) for p in files},
        "frozen": FROZEN,
        "sources": sources,
        "prompt_version": "org-v1",
        "prompt_sha256": hashlib.sha256(PROMPT.encode()).hexdigest(),
        "models": [[p, n] for p, n, _ in models],
        "interval": interval,
    }
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not args.resume or state["identity"] != identity:
            raise ValueError(
                "Resume requires identical frozen implementation and settings"
            )
    else:
        if args.resume:
            raise ValueError("No existing organization run")
        state = {"schema": "py_test_" + uuid4().hex, "identity": identity}
        write(state_path, state)
        for path in files:
            target = args.output / "implementation" / path.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
    db = isolated_database(state["schema"])
    try:
        with db.engine.begin() as conn:
            if not conn.scalar(
                sa.select(sa.func.count())
                .select_from(sa.text("information_schema.schemata"))
                .where(sa.text("schema_name = :schema")),
                {"schema": state["schema"]},
            ):
                conn.execute(sa.schema.CreateSchema(state["schema"]))
                config = Config(str(ROOT / "alembic.ini"))
                config.attributes.update(
                    connection=conn, version_table_schema=state["schema"]
                )
                command.upgrade(config, "head")
                write_rows(conn, prepare(backup, sources), table_rewards=False)
        sa.event.listen(db.engine, "begin", readonly)
        contexts = {s["id"]: [] for s in sources}
        with db.engine.connect() as conn:
            aid_source = dict(
                conn.execute(
                    sa.select(m.activities.c.id, m.activities.c.notice_id)
                ).all()
            )
            pairs = [
                dict(r)
                for r in conn.execute(
                    sa.select(
                        m.methods.c.id.label("method_id"), m.methods.c.activity_id
                    ).order_by(m.methods.c.activity_id, m.methods.c.id)
                ).mappings()
            ]
            titles = {s["id"]: s["title"] for s in sources}
            block_types = dict(
                conn.execute(
                    sa.select(m.original_blocks.c.id, m.original_blocks.c.kind)
                ).all()
            )
            structures = dict(
                conn.execute(
                    sa.select(m.original_blocks.c.id, m.original_blocks.c.structure)
                ).all()
            )
            for context in evidence(conn, methods=pairs):
                sid = aid_source[context["activity_id"]]
                context["notice_title"] = titles[sid]
                context["input_version"] = "org-input-v2"
                for block in context["blocks"]:
                    block["kind"] = block_types[block["id"]]
                    annotate_images(block, structures[block["id"]])
                contexts[sid].append(context)
        method_output = args.output / "methods"
        method_output.mkdir(exist_ok=True)
        service = OrganizationService(
            contexts,
            Generator(models, limiter=RateLimiter(interval)),
            method_output,
            now,
        )
        info = {
            "schema_version": 1,
            "system": "python-organization-eval",
            "snapshot_sha256": SNAPSHOT_SHA,
            "fixed_now": NOW,
            "provider": "gemini",
            "model": models[0][1],
            "embedding_model": None,
            "ollama_available": True,
            "organization_baseline": None,
            "input_version": "org-input-v2",
            "organization_sources": [
                {"id": s["id"], "title": s["title"]} for s in sources
            ],
            "implementation_sha256": hashlib.sha256(
                json.dumps(identity, sort_keys=True).encode()
            ).hexdigest(),
        }
        write(args.output / "info.json", info)
        sys.path.insert(0, str(ROOT / "eval"))
        from run import evaluate

        complete = False
        try:
            with serving(create_app(service, info)) as base_url:
                evaluate(
                    SimpleNamespace(
                        questions=ROOT / "eval/questions.jsonl",
                        questions_sha256=QUESTIONS_SHA,
                        snapshot_sha256=SNAPSHOT_SHA,
                        fixed_now=NOW,
                        base_url=base_url,
                        output=args.output / "http",
                        level="organization",
                        modes=[],
                        organization="rerun",
                        resume=args.resume,
                    )
                )
            report = json.loads(
                (args.output / "http/report.json").read_text(encoding="utf-8")
            )
            notices = report["organization"]["details"]
            methods = [m for n in notices for m in n["output"]]
            node = node_methods(backup, sources, now)
            comparison = {
                "python": {
                    **summarize_methods(methods),
                    **report["organization"]["counts"],
                    "split_failed": sum(n["split_failed"] for n in notices),
                    "timed_out": sum(n["timed_out"] for n in notices),
                },
                "node": {
                    **summarize_methods(node),
                    "complete": 0,
                    "partial": 14,
                    "failed": 3,
                    "split_failed": None,
                    "timed_out": 2,
                },
                "personal_impact": personal_impact(sources),
            }
            for key in ["success_ratio", "model_complete_ratio", "rejected_fact_ratio"]:
                comparison["node"][key] = None
            all_rows = read_rows(method_output / "attempts.jsonl")
            attempts = [
                a
                for r in all_rows
                for a in r["response"]["trace"]["generation_attempts"]
            ]
            comparison["service"] = {
                "primary_methods": sum(
                    m["success"]
                    and not m["trace"]["generation_attempts"][-1]["fallback"]
                    for m in methods
                ),
                "fallback_methods": sum(
                    m["success"] and m["trace"]["generation_attempts"][-1]["fallback"]
                    for m in methods
                ),
                "retries": sum(a["retry"] > 0 for a in attempts),
                "recovery_attempts": len(service.recovery.history),
                "quota_stops": len(read_rows(method_output / "quota-stops.jsonl")),
            }
            source_text = {
                s["id"]: "\n".join(
                    b.get("text", "")
                    for b in original_blocks(backup.text(s["snapshot"]), s["url"])
                )
                for s in sources
            }
            comparison["known_rewards"] = {
                name: {
                    "source_ids": [
                        s["id"] for s in sources if name in source_text[s["id"]]
                    ],
                    "recovered_methods": [
                        m["method_id"]
                        for m in methods
                        if any(
                            f["kind"] == "reward" and name in f["text"]
                            for f in m.get("facts", [])
                        )
                    ],
                }
                for name in ["江湖‧曉之陣方塊椅桌面擺飾", "樂豆點"]
            }
            write(args.output / "comparison.json", comparison)
            (args.output / "comparison.md").write_text(
                comparison_markdown(comparison), encoding="utf-8"
            )
            write(args.output / "node-methods.json", node)
            review_sample(notices, args.output)
            complete = True
            print(json.dumps(comparison, ensure_ascii=False, indent=2), flush=True)
        finally:
            frozen_sources()
            write(
                args.output / "integrity.json",
                {
                    "database": "maple_test",
                    "schema": state["schema"],
                    "frozen_unchanged": True,
                    "complete": complete,
                    "finished_at": datetime.now(UTC).isoformat(),
                },
            )
    finally:
        db.close()


if __name__ == "__main__":
    main()
