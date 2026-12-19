"""Replay a verified production backup with fake models in maple_test only."""

import gzip
import hashlib
import json
import os
import pickle
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app import summary_jobs as jobs
from app.periods import FIXED_NOW
from app.summary_content import prepare_input
from app.summary_review import apply_selected
from app.summary_store import input_hash
from app.vector_eval import isolated_database
from maintenance.calendar_range_trial import read, write
from maintenance.calendar_rollout import inventory


def trial(output, backup):
    output.mkdir(parents=True, exist_ok=True)
    state_path = output / "state.json"
    state = (
        read(state_path)
        if state_path.exists()
        else {"schema": "py_test_" + uuid4().hex, "loaded": [], "phase": "restore"}
    )
    if state["phase"] == "complete":
        return read(output / "result.json")
    manifest = read(backup / "snapshot.json")
    raw = (backup / "snapshot.pickle.gz").read_bytes()
    assert manifest["source"] == "maple_py" and manifest["read_only"]
    assert hashlib.sha256(raw).hexdigest() == manifest["sha256"]
    assert state.get("backup_sha256", manifest["sha256"]) == manifest["sha256"]
    state.update(pid=os.getpid(), backup_sha256=manifest["sha256"])
    write(state_path, state)
    data = pickle.loads(gzip.decompress(raw))
    db = isolated_database(state["schema"])
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from test_site_summaries import create_worker

    try:
        with db.engine.begin() as conn:
            if not conn.scalar(
                sa.text("SELECT to_regnamespace(:s)"), {"s": state["schema"]}
            ):
                conn.execute(sa.schema.CreateSchema(state["schema"]))
            m.metadata.create_all(conn)
        for table in m.metadata.sorted_tables:
            if table.name in state["loaded"]:
                continue
            rows = data.get(table.name, [])
            with db.engine.begin() as conn:
                if conn.scalar(sa.select(sa.func.count()).select_from(table)):
                    assert rows, "Unexpected existing rows; inspect before continuing"
                else:
                    for offset in range(0, len(rows), 100):
                        conn.execute(table.insert(), rows[offset : offset + 100])
            state["loaded"].append(table.name)
            write(state_path, state)
        with db.engine.begin() as conn:
            before = inventory(conn, m.metadata.sorted_tables)
            assert before["activities"]["count"] and before["rewards"]["count"]
            protected = [
                t
                for t in m.metadata.sorted_tables
                if t.name
                not in {
                    "summary_jobs",
                    "summary_drafts",
                    "model_calls",
                    "processing_runs",
                    "facts",
                    "fact_sources",
                    "method_summaries",
                }
            ]

            @contextmanager
            def transactions():
                with conn.begin_nested():
                    yield conn

            @contextmanager
            def gate():
                yield True

            items = jobs.inventory(conn)
            calls = 0
            applied = []
            expired = []
            for nid in sorted(
                {c["notice_id"] for c in items if c["category"] != "not_needed"}
            ):
                ident = jobs.submit(conn, nid, FIXED_NOW)
                worker, models, _ = create_worker(
                    (conn, nid, None, state["schema"], transactions, gate),
                    [
                        {
                            "facts": [
                                {
                                    "kind": "overview",
                                    "text": prepared["input"]["blocks"][-1]["text"],
                                    "block_ids": [
                                        prepared["input"]["blocks"][-1]["id"]
                                    ],
                                }
                            ],
                            "missing_information": "",
                        }
                        for context in jobs.progress(conn, ident)["contexts"]
                        if not (prepared := prepare_input(context))["no_text"]
                    ],
                )
                worker.run_once()
                saved = jobs.progress(conn, ident)
                assert saved["status"] == "done"
                calls += sum(len(model.calls) for model in models)
                if not expired:
                    from copy import deepcopy

                    draft = next(d for d in saved["drafts"] if d["status"] == "ready")
                    stale = deepcopy(draft["record"])
                    stale["input"]["blocks"][-1]["text"] += " stale"
                    stale["input_hash"] = input_hash(stale["input"])
                    conn.execute(
                        m.summary_drafts.update()
                        .where(m.summary_drafts.c.id == draft["id"])
                        .values(record=stale)
                    )
                    expired = apply_selected(conn, [draft["id"]], FIXED_NOW)
                    assert (
                        expired[0]["reason"] == "source_changed"
                        and not expired[0]["applied"]
                    )
                    conn.execute(
                        m.summary_drafts.update()
                        .where(m.summary_drafts.c.id == draft["id"])
                        .values(record=draft["record"])
                    )
                applied.extend(
                    apply_selected(
                        conn,
                        [d["id"] for d in saved["drafts"] if d["status"] == "ready"],
                        FIXED_NOW,
                    )
                )
            assert len(applied) == 5 and all(row["applied"] for row in applied)
            after = inventory(conn, m.metadata.sorted_tables)
            assert all(before[t.name] == after[t.name] for t in protected)
            result = {
                "backup": str(backup),
                "manifest": manifest["captured_at"],
                "schema": state["schema"],
                "fake_calls": calls,
                "applied": applied,
                "expired": expired,
                "before": before,
                "after": after,
                "production_writes": 0,
                "protected_unchanged": True,
            }
            write(output / "result.json", result)
        state["phase"] = "complete"
        write(state_path, state)
        return result
    finally:
        db.close()


if __name__ == "__main__":
    result = trial(Path(sys.argv[1]), Path(sys.argv[2]))
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "schema",
                    "fake_calls",
                    "production_writes",
                    "protected_unchanged",
                )
            }
        )
    )
