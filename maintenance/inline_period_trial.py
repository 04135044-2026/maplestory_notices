"""Issue 74: read-only production plan and verified private replica apply."""

import os
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.period_recalculate import apply_activity, plan_activity
from app.vector_eval import isolated_database
from maintenance.calendar_range_trial import capture, read, write
from maintenance.calendar_rollout import inventory


def main():
    output = Path(".scratch/python-rewrite/74-trial")
    output.mkdir(exist_ok=True)
    manifest, data = capture(output)
    state_path = output / "state.json"
    state = (
        read(state_path)
        if state_path.exists()
        else {"schema": "py_test_" + uuid4().hex, "phase": "restore"}
    )
    state["pid"] = os.getpid()
    write(state_path, state)
    db = isolated_database(state["schema"])
    try:
        with db.engine.begin() as conn:
            assert conn.scalar(sa.text("SELECT current_database()")) == "maple_test"
            if not conn.scalar(
                sa.text("SELECT to_regnamespace(:s)"), {"s": state["schema"]}
            ):
                conn.execute(sa.schema.CreateSchema(state["schema"]))
                m.metadata.create_all(conn)
                for table in m.metadata.sorted_tables:
                    rows = data[table.name]
                    for offset in range(0, len(rows), 100):
                        conn.execute(table.insert(), rows[offset : offset + 100])
            if state["phase"] in {"restore", "apply"}:
                assert inventory(conn, m.metadata.sorted_tables) == manifest["tables"]
        if state["phase"] == "complete":
            return
        state["phase"] = "apply"
        write(state_path, state)
        plans = []
        ids = [r["id"] for r in data["activities"]]
        for aid in ids:
            with db.engine.begin() as conn:
                result, _ = plan_activity(conn, aid)
            plans.append(result)
            write(output / "plans.json", plans)
        changed = [r["activity_id"] for r in plans if r["changes"]]
        assert changed == ["beanfun-event-9f6b50a35560638d38ae"], changed
        with db.engine.begin() as conn:
            before = inventory(conn, m.metadata.sorted_tables)
            results = [apply_activity(conn, aid) for aid in changed]
            after = inventory(conn, m.metadata.sorted_tables)
            assert {k for k in before if before[k] != after[k]} == {"periods"}
            assert before["periods"]["count"] == after["periods"]["count"]
            for aid in changed:
                assert not plan_activity(conn, aid)[0]["changes"]
        write(
            output / "result.json",
            {
                "activities": len(ids),
                "changed": changed,
                "applied": results,
                "before": before,
                "after": after,
                "schema": state["schema"],
                "backup_sha256": manifest["sha256"],
                "idempotent": True,
            },
        )
        state["phase"] = "complete"
        write(state_path, state)
    finally:
        db.close()


if __name__ == "__main__":
    main()
