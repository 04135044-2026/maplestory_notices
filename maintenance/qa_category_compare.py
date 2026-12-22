"""Resumable issue 50 paid comparison, using the approved stage 1 replica."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import sqlalchemy as sa
from langchain_core.documents import Document

from app import models as m
from app.config import ROOT
from app.player_qa import GenerationFailed, MethodRetriever, PlayerQA
from app.qa_call_store import QuestionCalls
from app.qa_category_contexts import human_json
from app.qa_keys import protect_payload, question_generator, site_key_source
from app.reward_class_cli import append, digest, write
from app.site_embeddings import load_site_embeddings
from app.term_store import load_terms
from app.vector_eval import isolated_database
from eval.qa_recovery import Recovery, read_rows
from maintenance.qa_category_measure import (
    QUESTION_FILE,
    QUESTIONS,
    QUESTIONS_SHA256,
    inventory,
    measure_case,
    read,
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identities():
    for index, question in enumerate(QUESTIONS, 1):
        for scope in ("active", "all"):
            yield f"category-{index:02d}-{scope}", question, scope == "all"


def check_stage1(source):
    summary = read(source / "summary.json")
    if not summary["passed"] or len(summary["cases"]) != 24:
        raise ValueError("Stage 1 has not passed all 24 cases")
    if sha(QUESTION_FILE) != QUESTIONS_SHA256:
        raise ValueError("Frozen questions changed")
    for name, expected in read(source / "implementation.json").items():
        if sha(ROOT / name) != expected:
            raise ValueError(f"Stage 1 implementation changed: {name}")
    return read(source / "state.json")


def snapshot(db):
    with db.engine.connect() as conn, conn.begin():
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        return inventory(conn)


def prepare(source, output):
    """Verify actual website retrieval in both arms before any paid call."""
    state = check_stage1(source)
    output.mkdir(parents=True, exist_ok=True)
    if (output / "manifest.json").exists():
        raise ValueError("Already prepared; use run to resume")
    db = isolated_database(state["schema"])
    try:
        before = snapshot(db)
        if before != read(source / "backup.json")["tables"]:
            raise ValueError("Stage 1 replica changed")
        embeddings, spec = load_site_embeddings(state["embedding_revision"])
        now = datetime.fromisoformat(state["now"])
        for identity, question, include_all in identities():
            old_case = read(source / "cases" / f"{identity}.json")
            retriever = MethodRetriever(
                engine=db.engine,
                embeddings=embeddings,
                model_name=spec.name,
                revision=spec.revision,
                now=now,
                site_options={"include_all": include_all},
            )
            first, second = retriever.invoke(question)[0], retriever.invoke(question)[0]
            contexts = json.loads(first.page_content)
            if (
                first.metadata != second.metadata
                or first.page_content != second.page_content
                or first.metadata != old_case["retrieval"]
            ):
                raise ValueError(
                    f"Retrieval differs between arms or stage 1: {identity}"
                )
            with db.engine.connect() as conn, conn.begin():
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                measured = measure_case(conn, contexts, question, load_terms(conn), now)
            if any(measured[k] != old_case[k] for k in measured):
                raise ValueError(f"Stage 1 content changed: {identity}")
            write(
                output / "inputs" / f"{identity}.json",
                {
                    **old_case,
                    "full_contexts": contexts,
                },
            )
            print(f"Verified {identity}", flush=True)
        if snapshot(db) != before:
            raise ValueError("Replica changed during preflight")
        write(output / "baseline.json", before)
        write(
            output / "preflight.json",
            {
                "state": state,
                "cases": 24,
                "retrieval_identical": True,
                "stage1_content_identical": True,
                "model_calls": 0,
            },
        )
    finally:
        db.close()


class CheckedGenerator:
    """Check the exact paid payload and retain all facts for human review."""

    def __init__(self, generator, expected):
        self.generator, self.expected = generator, expected
        self.answer = None

    def generate(self, messages):
        if messages[1].content != self.expected:
            raise ValueError("Paid human JSON differs from the frozen stage 1 arm")
        self.answer, trace = self.generator.generate(messages)
        return self.answer, trace


def eligible_methods(case):
    return {
        (c["activity_id"], c["method_id"])
        for c in case["new"]["contexts"]
        if c["reward_list"] or c["table_rows"]
    }


def metrics(case, response, input_tokens):
    cited = {(c["activity_id"], c["method_id"]) for c in response.get("citations", [])}
    missing = sorted(eligible_methods(case) - cited)
    trace = response.get("trace", {})
    return {
        "eligible_methods": len(eligible_methods(case)),
        "omitted_methods": len(missing),
        "omitted_method_ids": missing,
        "invalid_fact_count": trace.get("invalid_fact_count", 0),
        "invalid_block_id_count": len(trace.get("invalid_block_ids", [])),
        "incomplete": bool(response.get("incomplete")),
        "refused": bool(response.get("refused")),
        "input_tokens": input_tokens,
    }


def review_facts(case, raw_answer, response):
    blocks = {b["id"]: b for c in case["full_contexts"] for b in c["blocks"]}

    # Annotation filtering does not determine whether the fact was accepted.
    def identity(fact):
        return json.dumps(
            {"text": fact["text"], "block_ids": fact["block_ids"]}, sort_keys=True
        )

    valid = {identity(f) for f in response.get("facts", [])}
    return [
        {
            **fact,
            "accepted": identity(fact) in valid,
            "sources": [
                {"block_id": bid, "original": blocks.get(bid)}
                for bid in fact["block_ids"]
            ],
        }
        for fact in (raw_answer or {}).get("facts", [])
    ]


def call_rows(db, run_id):
    with db.engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                sa.select(m.model_calls)
                .where(m.model_calls.c.run_id == run_id)
                .order_by(m.model_calls.c.attempt_number)
            ).mappings()
        ]


def run_one(db, output, case, mode, round_number, manifest, source, *, quota_epoch=0):
    key = f"{case['id']}-{mode}-{round_number}"
    if quota_epoch:
        key += f"-quota-{quota_epoch}"
    checkpoint = output / "requests" / f"{key}.json"
    intent = output / "requests" / f"{key}.started.json"
    if checkpoint.exists():
        return read(checkpoint)
    if intent.exists():
        raise ValueError(
            f"Unfinished paid request; inspect call records before resuming: {key}"
        )
    run_id = manifest["run_id"] + ":" + key
    calls = QuestionCalls(
        db.engine.begin, run_id, source, purpose="類別問答比較", run_id_prefix=""
    )
    recording_errors = []

    def record(attempt):
        attempt = protect_payload(attempt, source)
        append(output / "attempts.jsonl", {"request": key, **attempt})
        try:
            calls(attempt)
        except Exception:
            recording_errors.append(True)
            write(
                output / "recording-error.json",
                {"request": key, "attempt": calls.number},
            )

    now = datetime.fromisoformat(manifest["state"]["now"])
    expected = case["old_contexts"] if mode == "old" else case["new"]["contexts"]
    generator = CheckedGenerator(
        question_generator(source, record),
        human_json(
            expected,
            case["question"],
            now,
            category_scope=case["new"].get("category_scope") if mode == "v3" else None,
        ),
    )
    retriever = SimpleNamespace(
        site_options={"include_all": case["include_all"]},
        invoke=lambda question: [
            Document(
                page_content=json.dumps(case["full_contexts"], ensure_ascii=False),
                metadata=case["retrieval"],
            )
        ],
    )
    qa = PlayerQA(
        db.engine,
        retriever,
        generator,
        now,
        category_lists=mode in {"new", "v2", "v3"},
        qa_v3=mode == "v3",
    )
    write(intent, {"request": key, "run_id": run_id})
    error = None
    try:
        response = qa.answer(case["question"])
    except GenerationFailed as exc:
        response = {"trace": {"generation_attempts": exc.attempts}}
        error = {"code": "GENERATION_FAILED"}
    if recording_errors:
        raise ValueError("Model call recording failed; repair before resuming")
    rows = call_rows(db, run_id)
    if len(rows) != calls.number:
        raise ValueError("Not every model attempt was recorded")
    successful = [r for r in rows if r["success"]]
    tokens = successful[-1]["input_tokens"] if successful else None
    if error is None and tokens is None:
        raise ValueError("Successful model call has no input_tokens")
    row = protect_payload(
        {
            "id": case["id"],
            "mode": mode,
            "include_all": case["include_all"],
            "question": case["question"],
            "recovery_round": round_number,
            "run_id": run_id,
            "response": response,
            "error": error,
            "raw_answer": generator.answer.model_dump() if generator.answer else None,
            "metrics": metrics(case, response, tokens),
        },
        source,
    )
    row["review"] = review_facts(case, row["raw_answer"], response)
    write(checkpoint, row)
    return row


def summarize(output, details, complete, integrity):
    totals = {}
    fields = (
        "omitted_methods",
        "invalid_fact_count",
        "invalid_block_id_count",
        "incomplete",
        "refused",
        "input_tokens",
    )
    for scope in ("active", "all"):
        totals[scope] = {}
        for mode in ("old", "new"):
            rows = [
                r
                for r in details
                if r["mode"] == mode and r["include_all"] == (scope == "all")
            ]
            totals[scope][mode] = {
                "cases": len(rows),
                "errors": sum(bool(r["error"]) for r in rows),
                **{f: sum(r["metrics"][f] or 0 for r in rows) for f in fields},
            }
    gates = {}
    for scope, arms in totals.items():
        old, new = arms["old"], arms["new"]
        gates[scope] = {
            "omissions": (
                new["omitted_methods"] < old["omitted_methods"]
                if scope == "all"
                else new["omitted_methods"] <= old["omitted_methods"]
            ),
            "invalid_facts": new["invalid_fact_count"] <= old["invalid_fact_count"],
            "invalid_ids": new["invalid_block_id_count"]
            <= old["invalid_block_id_count"],
            "input_tokens": new["input_tokens"] < old["input_tokens"],
            "misclassified_items": None,
        }
    # Partial arm totals can have unequal case counts and cannot pass a gate.
    if not complete:
        gates = {scope: dict.fromkeys(values) for scope, values in gates.items()}
    summary = {
        "complete": complete,
        "integrity": integrity,
        "totals": totals,
        "gates": gates,
        "passed": None,
        "automatic_passed": (
            integrity
            and not any(r["error"] for r in details)
            and all(
                v
                for group in gates.values()
                for k, v in group.items()
                if k != "misclassified_items"
            )
        )
        if complete
        else None,
        "human_review": "pending Claude",
    }
    write(output / "summary.json", summary)
    write(
        output / "review.json",
        [
            {k: r[k] for k in ("id", "mode", "question", "error", "review")}
            for r in details
        ],
    )
    lines = [
        "# Issue 50 facts and official source blocks",
        "",
        "Claude: count facts mentioning items outside the requested category.",
        "All generated facts are retained; accepted=false facts were filtered.",
        "",
    ]
    for row in details:
        lines += [f"## {row['id']} / {row['mode']}", "", row["question"], ""]
        for i, fact in enumerate(row["review"], 1):
            lines += [
                f"### Fact {i} (accepted={fact['accepted']})",
                "",
                fact["text"],
                "",
            ]
            for source in fact["sources"]:
                lines += [
                    f"Block: {source['block_id']}",
                    "",
                    "```text",
                    (source["original"] or {}).get("text", "[invalid block id]"),
                    "```",
                    "",
                ]
    (output / "review.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def run(output):
    preflight = read(output / "preflight.json")
    state = preflight["state"]
    source = site_key_source()
    if source is None:
        raise ValueError("Configure website Gemini credentials")
    from app.qa_models import configured_models

    models, interval = configured_models("gemini", key_source=source)
    inputs = {
        identity: read(output / "inputs" / f"{identity}.json")
        for identity, _, _ in identities()
    }
    identity = {
        "state": state,
        "inputs_sha256": digest(inputs),
        "models": [[p, n] for p, n, _ in models],
        "interval": interval,
        "implementation": {
            str(p.relative_to(ROOT)).replace("\\", "/"): sha(p)
            for folder in ("app", "maintenance", "eval")
            for p in sorted((ROOT / folder).glob("*.py"))
        },
    }
    manifest_path = output / "manifest.json"
    if manifest_path.exists():
        manifest = read(manifest_path)
        if any(manifest[k] != v for k, v in identity.items()):
            raise ValueError("Paid run identity changed; do not mix implementations")
    else:
        manifest = {**identity, "run_id": "qa-category:" + uuid4().hex}
        write(manifest_path, manifest)
    if (output / "recording-error.json").exists():
        raise ValueError("Repair model call records before resuming")
    db = isolated_database(state["schema"])
    try:
        before = snapshot(db)
        baseline = read(output / "baseline.json")
        if any(
            before[t] != value for t, value in baseline.items() if t != "model_calls"
        ):
            raise ValueError("Replica input data changed")
        recovery = Recovery(output, read_rows(output / "details.jsonl"))
        quota_epoch = len(read_rows(output / "quota-stops.jsonl"))
        # Finish a sweep before service-only recovery; quota guards span cases.
        for sweep in range(3):
            for case in inputs.values():
                for mode in ("old", "new"):
                    previous = recovery.previous((case["id"], mode))
                    if previous is not None and (
                        sweep == 0 or not recovery.eligible(previous)
                    ):
                        continue
                    if previous is None and sweep != 0:
                        continue
                    round_number = (
                        previous.get("recovery_round", 0) + 1 if previous else 0
                    )
                    row = run_one(
                        db,
                        output,
                        case,
                        mode,
                        round_number,
                        manifest,
                        source,
                        quota_epoch=quota_epoch,
                    )
                    recovery.accept(row)
                    print(
                        json.dumps(
                            {
                                "id": case["id"],
                                "mode": mode,
                                "round": round_number,
                                "error": row["error"],
                                "metrics": row["metrics"],
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                    if recovery.stopped:
                        break
                if recovery.stopped:
                    break
            if recovery.stopped:
                break
        if not recovery.stopped:
            recovery.flush()
        after = snapshot(db)
        integrity = all(
            after[t] == value for t, value in baseline.items() if t != "model_calls"
        )
        write(
            output / "integrity.json",
            {"before": before, "after": after, "only_model_calls_changed": integrity},
        )
        summary = summarize(
            output,
            recovery.details,
            len(recovery.details) == 48 and not recovery.stopped,
            integrity,
        )
        if not integrity:
            raise ValueError("Existing data changed during paid comparison")
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("--stage1", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        if args.stage1 is None:
            parser.error("prepare requires --stage1")
        prepare(args.stage1, args.output)
    else:
        run(args.output)


if __name__ == "__main__":
    main()
