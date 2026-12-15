"""Resumable issue 56 comparison on a fresh, read-only production replica.

Run prepare, then run --mode before and run --mode after in separate processes,
then summarize. Historical modules are installed before importing application code.
No generation model is called; retrieval uses the configured local embedding model.
"""

import argparse
import hashlib
import importlib.util
import json
import runpy
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASELINE = "ac1a750"
ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(output):
    from app.reward_class_cli import write
    from maintenance.qa_category_measure import prepare as prepare_replica

    output.mkdir(parents=True, exist_ok=True)
    for name in ("search_terms", "qa_category_contexts"):
        path = output / f"before-{name}.py"
        source = subprocess.check_output(
            ["git", "show", f"{BASELINE}:app/{name}.py"], cwd=ROOT
        )
        if path.exists() and path.read_bytes() != source:
            raise ValueError("Historical implementation changed")
        path.write_bytes(source)
    identity = {
        "baseline": BASELINE,
        "before": {
            name: sha(output / f"before-{name}.py")
            for name in ("search_terms", "qa_category_contexts")
        },
        "current": {
            str(p.relative_to(ROOT)): sha(p)
            for p in sorted((ROOT / "app").glob("*.py"))
        },
        "runner": sha(Path(__file__)),
    }
    manifest = output / "implementation.json"
    if manifest.exists() and read(manifest) != identity:
        raise ValueError("Implementation changed; use a new output directory")
    write(manifest, identity)
    # Existing state means a committed, verified restore already completed.
    # A partial prepare must be investigated rather than blindly retried.
    if not (output / "state.json").exists():
        prepare_replica(output)


def install_before(output):
    import app

    for name in ("search_terms", "qa_category_contexts"):
        qualified = f"app.{name}"
        spec = importlib.util.spec_from_file_location(
            qualified, output / f"before-{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[qualified] = module
        setattr(app, name, module)
        spec.loader.exec_module(module)


def run(output, mode):
    manifest = read(output / "implementation.json")
    if manifest["runner"] != sha(Path(__file__)) or any(
        sha(ROOT / name) != value for name, value in manifest["current"].items()
    ):
        raise ValueError("Implementation changed; use a new comparison")
    if any(
        sha(output / f"before-{name}.py") != value
        for name, value in manifest["before"].items()
    ):
        raise ValueError("Baseline checksum changed")
    if mode == "before":
        install_before(output)

    import sqlalchemy as sa

    from app import models as m
    from app.player_qa import MethodRetriever
    from app.qa_category_contexts import category_contexts, category_scope
    from app.reward_class_cli import write
    from app.search import search_catalog
    from app.search_terms import SearchTerms
    from app.site_embeddings import load_site_embeddings
    from app.site_retrieval import category_question
    from app.term_store import load_terms
    from app.vector_eval import isolated_database
    from maintenance.qa_category_measure import inventory
    from maintenance.qa_category_scope_measure import (
        frozen_questions,
        list_identity,
        require_replica,
    )

    state = read(output / "state.json")
    expected = read(output / "backup.json")["tables"]
    db = isolated_database(state["schema"])

    def read_only(connection):
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")

    sa.event.listen(db.engine, "begin", read_only)
    now = datetime.fromisoformat(state["now"])
    destination = output / mode
    destination.mkdir(exist_ok=True)
    embeddings = spec = None
    try:
        with db.engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_replica(conn, state["schema"])
            if inventory(conn) != expected:
                raise ValueError("Replica differs from fresh backup")
            terms = load_terms(conn)
            rewards = (
                conn.execute(sa.select(m.rewards).order_by(m.rewards.c.id))
                .mappings()
                .all()
            )
            write(
                destination / "classifications.json",
                [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "classification": terms.classify(r["name"], r["category"]),
                    }
                    for r in rewards
                ],
            )
            saved = (
                conn.execute(sa.select(m.qa_questions).order_by(m.qa_questions.c.id))
                .mappings()
                .all()
            )

        def search(conn, word, status=""):
            return [
                {
                    k: r.get(k)
                    for k in ("kind", "activity_id", "method_id", "id", "reward")
                }
                for r in search_catalog(conn, word, status, now=now, terms=terms)
            ]

        # Keep this vocabulary independent of historical modules, which lack it.
        words = list(
            runpy.run_path(str(ROOT / "app/search_terms.py"))[
                "QUESTION_CATEGORY_SYNONYMS"
            ]
        )
        for word in words:
            path = destination / "search" / f"{words.index(word):02d}.json"
            if path.exists():
                continue
            with db.engine.connect() as conn, conn.begin():
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                write(
                    path,
                    {
                        "word": word,
                        "all": search(conn, word),
                        "active": search(conn, word, "進行中"),
                    },
                )
            print(f"{mode} search {word}", flush=True)

        cases = [
            {
                "id": f"saved-{i:05d}",
                "source_id": r["id"],
                "question": r["question"],
                "include_all": r["include_all"],
                "activity_id": r["activity_id"],
            }
            for i, r in enumerate(saved)
        ] + [
            {
                **r,
                "id": f"frozen-{r['id']}-{'all' if include_all else 'active'}",
                "include_all": include_all,
                "activity_id": None,
            }
            for r in frozen_questions()
            for include_all in (False, True)
        ]
        for case in cases:
            path = destination / "cases" / f"{case['id']}.json"
            if path.exists():
                continue
            q = case["question"]
            labels = terms.category_labels(q)
            pack = None
            if labels and not case["activity_id"]:
                if embeddings is None:
                    embeddings, spec = load_site_embeddings(state["embedding_revision"])
                retriever = MethodRetriever(
                    engine=db.engine,
                    embeddings=embeddings,
                    model_name=spec.name,
                    revision=spec.revision,
                    now=now,
                    site_options={"include_all": case["include_all"]},
                )
                contexts = json.loads(retriever.invoke(q)[0].page_content)
                with db.engine.connect() as conn, conn.begin():
                    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                    pack = category_contexts(conn, q, contexts, terms, now, qa_v3=True)
            # Activity-specific questions do not activate category lists on the website.
            with db.engine.connect() as conn, conn.begin():
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                searches = {"all": search(conn, q), "active": search(conn, q, "進行中")}
            legacy = SearchTerms(list(terms.aliases.values()), terms.categories)
            write(
                path,
                {
                    **case,
                    "labels": labels,
                    "scope": category_scope(terms, q) if labels else None,
                    "category_question": category_question(q, terms),
                    "list": list_identity(pack) if pack else None,
                    "item_count": len(pack["table_rows"]) if pack else 0,
                    "search": searches,
                    "unloaded_labels": legacy.category_labels(q),
                },
            )
            print(f"{mode} {case['id']}", flush=True)
        with db.engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            after = inventory(conn)
        write(
            destination / "integrity.json",
            {"unchanged": after == expected, "tables": after},
        )
        if after != expected:
            raise ValueError("Replica changed during read-only comparison")
        write(destination / "complete.json", {"cases": len(cases), "words": len(words)})
    finally:
        db.close()


def summarize(output):
    from app.reward_class_cli import write
    from app.search_terms import QUESTION_CATEGORY_SYNONYMS, normalize_name

    before, after = output / "before", output / "after"
    assert read(before / "complete.json") == read(after / "complete.json")
    assert read(before / "integrity.json")["unchanged"]
    assert read(after / "integrity.json")["unchanged"]
    assert read(before / "classifications.json") == read(after / "classifications.json")
    changed, unchanged, newly_category, frozen = [], [], [], []
    for path in sorted((before / "cases").glob("*.json")):
        old, new = read(path), read(after / "cases" / path.name)
        assert old["unloaded_labels"] == new["unloaded_labels"]
        differences = [
            k
            for k in ("labels", "list", "item_count", "search", "scope")
            if old[k] != new[k]
        ]
        identity = {k: new[k] for k in ("id", "question", "include_all", "activity_id")}
        record = {
            **identity,
            "differences": differences,
            "old_labels": old["labels"],
            "new_labels": new["labels"],
            "old_count": old["item_count"],
            "new_count": new["item_count"],
        }
        if path.stem.startswith("frozen-"):
            assert old["list"] == new["list"], path.stem
            frozen.append(record)
        else:
            (changed if differences else unchanged).append(record)
            if not old["labels"] and new["labels"]:
                newly_category.append(record)
        if not any(
            w in normalize_name(new["question"]) for w in QUESTION_CATEGORY_SYNONYMS
        ):
            assert not set(differences) - {"scope"}, record
            if "scope" in differences:
                assert "服裝" in new["question"], record
    searches = []
    for path in sorted((before / "search").glob("*.json")):
        old, new = read(path), read(after / "search" / path.name)
        searches.append(
            {
                "word": new["word"],
                **{
                    scope: {
                        "before": len(old[scope]),
                        "after": len(new[scope]),
                        "removed": [r for r in old[scope] if r not in new[scope]],
                        "added": [r for r in new[scope] if r not in old[scope]],
                    }
                    for scope in ("all", "active")
                },
            }
        )
        # Matching rewards replace parent rows in search; literal rewards must stay.
        assert all(
            not any(r["reward"] for r in searches[-1][scope]["removed"])
            for scope in ("all", "active")
        )
    summary = {
        "passed": True,
        "rewards": len(read(after / "classifications.json")),
        "complete": read(after / "complete.json"),
        "unchanged_questions": unchanged,
        "changed_questions": changed,
        "new_category_questions": newly_category,
        "frozen": frozen,
        "searches": searches,
    }
    write(output / "summary.json", summary)
    print(
        json.dumps(
            {k: len(v) if isinstance(v, list) else v for k, v in summary.items()},
            ensure_ascii=False,
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "summarize"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("before", "after"))
    args = parser.parse_args()
    if args.command == "run":
        if not args.mode:
            parser.error("run requires --mode")
        run(args.output, args.mode)
    else:
        {"prepare": prepare, "summarize": summarize}[args.command](args.output)


if __name__ == "__main__":
    main()
