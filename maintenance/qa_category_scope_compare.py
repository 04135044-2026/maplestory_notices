"""Issue 55 paid comparison with frozen inputs and resumable service recovery."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from app.config import ROOT
from app.player_qa import MethodRetriever
from app.qa_category_contexts import category_contexts
from app.qa_keys import site_key_source
from app.qa_models import configured_models
from app.reward_class_cli import digest, write
from app.site_embeddings import load_site_embeddings
from app.term_store import load_terms
from app.vector_eval import isolated_database
from eval.qa_recovery import Recovery, read_rows
from maintenance.qa_category_compare import run_one, sha, snapshot
from maintenance.qa_category_measure import read
from maintenance.qa_category_scope_measure import frozen_questions, require_replica


def validate_offline_implementation(implementation):
    """Allow only the website rollout flag to differ from frozen offline code."""
    for name, expected in implementation.items():
        path = ROOT / name
        if sha(path) == expected:
            continue
        if path == ROOT / "app/qa_worker.py":
            source = path.read_bytes()
            flags = (
                b"                        qa_v3=True,\n",
                b"                        qa_v3=True,\r\n",
            )
            for flag in flags:
                if source.count(flag) == 1:
                    legacy = source.replace(flag, b"", 1)
                    if hashlib.sha256(legacy).hexdigest() == expected:
                        break
            else:
                raise ValueError(f"Offline implementation changed: {name}")
            continue
        raise ValueError(f"Offline implementation changed: {name}")


def prepare(baseline, offline, previous, output, questions=None):
    if (output / "preflight.json").exists():
        raise ValueError("Already prepared; use run to resume")
    summary = read(offline / "summary.json")
    if not summary["passed"] or len(summary["cases"]) != 30:
        raise ValueError("Offline measurement has not passed all 30 cases")
    validate_offline_implementation(summary["implementation"])
    state = read(baseline / "state.json")
    if state != summary["state"]:
        raise ValueError("Offline state differs from issue 50")
    old_summary = read(previous / "summary.json")
    old_rows = read_rows(previous / "details.jsonl")
    if not old_summary["complete"] or len(old_rows) != 48:
        raise ValueError("Issue 50 paid baseline incomplete")
    rows = (
        [json.loads(s) for s in questions.read_text(encoding="utf-8").splitlines() if s]
        if questions
        else frozen_questions()
    )
    ids = [r["id"] for r in rows]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or any(not isinstance(i, str) or not i.replace("-", "").isalnum() for i in ids)
    ):
        raise ValueError("Question IDs must be unique safe identifiers")
    output.mkdir(parents=True, exist_ok=True)
    preparation = {
        "state": state,
        "questions": rows,
        "custom_questions": questions is not None,
        "offline_sha256": sha(offline / "summary.json"),
        "previous_sha256": sha(previous / "details.jsonl"),
        "implementation": implementation_hashes(),
    }
    preparation_path = output / "preparation.json"
    if preparation_path.exists() and read(preparation_path) != preparation:
        raise ValueError("Partial preflight identity changed; use a new output")
    write(preparation_path, preparation)
    db = isolated_database(state["schema"])
    try:
        with db.engine.connect() as conn:
            require_replica(conn, state["schema"])
        before = snapshot(db)
        if any(
            before[t] != v
            for t, v in summary["approved_inventory"].items()
            if t != "model_calls"
        ):
            raise ValueError("Replica differs from approved offline inventory")
        embeddings, spec = load_site_embeddings(state["embedding_revision"])
        now = datetime.fromisoformat(state["now"])
        inputs = {}
        for row in rows:
            for include_all in (False, True):
                identity = f"{row['id']}-{'all' if include_all else 'active'}"
                path = output / "inputs" / f"{identity}.json"
                if path.exists():
                    case = read(path)
                    if case["question"] != row["question"] or case["state"] != state:
                        raise ValueError("Partial preflight inputs changed")
                else:
                    retriever = MethodRetriever(
                        engine=db.engine,
                        embeddings=embeddings,
                        model_name=spec.name,
                        revision=spec.revision,
                        now=now,
                        site_options={"include_all": include_all},
                    )
                    doc = retriever.invoke(row["question"])[0]
                    contexts = json.loads(doc.page_content)
                    with db.engine.connect() as conn, conn.begin():
                        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                        terms = load_terms(conn)
                        packs = {
                            mode: category_contexts(
                                conn,
                                row["question"],
                                contexts,
                                terms,
                                now,
                                qa_v3=mode == "v3",
                            )
                            for mode in ("v2", "v3")
                        }
                    if not packs["v3"] or packs["v3"]["trace"]["methods_truncated"]:
                        raise ValueError(
                            f"Ineligible or truncated category: {identity}"
                        )
                    if not questions:
                        measured = read(offline / "cases" / f"{identity}.json")
                        if (
                            packs["v3"] != measured["new"]
                            or doc.metadata != measured["retrieval"]
                        ):
                            raise ValueError(f"Offline input changed: {identity}")
                    case = {
                        "id": identity,
                        "state": state,
                        "question": row["question"],
                        "include_all": include_all,
                        "retrieval": doc.metadata,
                        "full_contexts": contexts,
                        "packs": packs,
                        "modes": ["v3", "v2"]
                        if not questions and row["id"].startswith("condition-")
                        else ["v3"],
                    }
                    write(path, case)
                inputs[identity] = case
                print(f"Verified {identity}", flush=True)
        if snapshot(db) != before:
            raise ValueError("Replica changed during preflight")
        write(output / "baseline.json", before)
        write(
            output / "comparison-baseline.json",
            [r for r in old_rows if r["mode"] == "new"],
        )
        write(
            output / "preflight.json",
            {
                "state": state,
                "inputs_sha256": digest(inputs),
                "questions": rows,
                "questions_sha256": sha(questions) if questions else None,
                "custom_questions": questions is not None,
                "requests": sum(len(c["modes"]) for c in inputs.values()),
                "model_calls": 0,
            },
        )
    finally:
        db.close()


FIELDS = (
    "omitted_methods",
    "invalid_fact_count",
    "invalid_block_id_count",
    "refused",
    "incomplete",
    "input_tokens",
)


def implementation_hashes():
    return {
        str(p.relative_to(ROOT)): sha(p)
        for folder in ("app", "maintenance", "eval")
        for p in sorted((ROOT / folder).glob("*.py"))
    }


def totals(rows):
    return {
        "cases": len(rows),
        "errors": sum(bool(r["error"]) for r in rows),
        **{f: sum(r["metrics"][f] or 0 for r in rows) for f in FIELDS},
    }


def summarize(output, details, complete, integrity, custom):
    baseline = read(output / "comparison-baseline.json")
    groups, gates = {}, {}
    for scope in ("active", "all"):

        def select(rows, include_all=scope == "all"):
            return [r for r in rows if r["include_all"] == include_all]

        old = totals(select(baseline))
        new = totals(
            select(
                [
                    r
                    for r in details
                    if r["mode"] == "v3" and r["id"].startswith("category-")
                ]
            )
        )
        groups[scope] = {"v2": old, "v3": new}
        gates[scope] = {
            f: new[f] <= old[f]
            for f in ("omitted_methods", "invalid_fact_count", "invalid_block_id_count")
        }
    conditions = {
        mode: totals(
            [
                r
                for r in details
                if r["id"].startswith("condition-") and r["mode"] == mode
            ]
        )
        for mode in ("v2", "v3")
    }
    gates["conditions"] = {
        f: conditions["v3"][f] == 0
        for f in ("refused", "invalid_fact_count", "invalid_block_id_count")
    }
    automatic = (
        complete
        and integrity
        and not any(r["error"] for r in details)
        and all(v for g in gates.values() for v in g.values())
    )
    summary = {
        "complete": complete,
        "integrity": integrity,
        "requests": len(details),
        "original_totals": groups,
        "condition_totals": conditions,
        "gates": gates if complete and not custom else None,
        "automatic_passed": automatic if complete and not custom else None,
        "all_totals": {
            mode: totals([r for r in details if r["mode"] == mode])
            for mode in ("v2", "v3")
        },
        "passed": None,
        "human_review": "pending Claude",
    }
    write(output / "summary.json", summary)
    write(output / "review.json", details)
    return summary


def run(output):
    preflight = read(output / "preflight.json")
    source = site_key_source()
    if source is None:
        raise ValueError("Configure website Gemini credentials")
    models, interval = configured_models("gemini", key_source=source)
    inputs = {p.stem: read(p) for p in sorted((output / "inputs").glob("*.json"))}
    if digest(inputs) != preflight["inputs_sha256"]:
        raise ValueError("Prepared inputs changed")
    identity = {
        "state": preflight["state"],
        "inputs_sha256": digest(inputs),
        "models": [[p, n] for p, n, _ in models],
        "interval": interval,
        "implementation": implementation_hashes(),
        "preflight_sha256": sha(output / "preflight.json"),
    }
    path = output / "manifest.json"
    if path.exists():
        manifest = read(path)
        if any(manifest[k] != v for k, v in identity.items()):
            raise ValueError("Paid run identity changed")
    else:
        manifest = {**identity, "run_id": "qa-scope:" + uuid4().hex}
        write(path, manifest)
    if (output / "recording-error.json").exists():
        raise ValueError("Repair call records before resuming")
    db = isolated_database(preflight["state"]["schema"])
    try:
        with db.engine.connect() as conn:
            require_replica(conn, preflight["state"]["schema"])
        before, baseline = snapshot(db), read(output / "baseline.json")
        if any(before[t] != v for t, v in baseline.items() if t != "model_calls"):
            raise ValueError("Replica input data changed")
        recovery = Recovery(output, read_rows(output / "details.jsonl"))
        quota_epoch = len(read_rows(output / "quota-stops.jsonl"))
        for sweep in range(3):
            for case in inputs.values():
                for mode in case["modes"]:
                    previous = recovery.previous((case["id"], mode))
                    if previous is not None and (
                        sweep == 0 or not recovery.eligible(previous)
                    ):
                        continue
                    if previous is None and sweep != 0:
                        continue
                    row = run_one(
                        db,
                        output,
                        {**case, "new": case["packs"][mode]},
                        mode,
                        previous.get("recovery_round", 0) + 1 if previous else 0,
                        manifest,
                        source,
                        quota_epoch=quota_epoch,
                    )
                    recovery.accept(row)
                    print(
                        json.dumps(
                            {k: row[k] for k in ("id", "mode", "error", "metrics")},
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
            after[t] == v for t, v in baseline.items() if t != "model_calls"
        )
        write(
            output / "integrity.json",
            {"before": before, "after": after, "only_model_calls_changed": integrity},
        )
        summary = summarize(
            output,
            recovery.details,
            len(recovery.details) == preflight["requests"] and not recovery.stopped,
            integrity,
            preflight["custom_questions"],
        )
        if not integrity:
            raise ValueError("Existing data changed")
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    finally:
        db.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--offline", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--questions", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "prepare":
        if any(v is None for v in (args.baseline, args.offline, args.previous)):
            parser.error("prepare requires --baseline, --offline and --previous")
        prepare(args.baseline, args.offline, args.previous, args.output, args.questions)
    else:
        run(args.output)


if __name__ == "__main__":
    main()
