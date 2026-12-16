"""Checkpoint a read-only backup and trial slot imports and manual edits privately."""

import argparse
import gzip
import hashlib
import json
import os
import pickle
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app import models as m
from app.cash_slot_import import import_export
from app.cash_slot_store import save_slot
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.reward_class_cli import write
from app.reward_class_rollout import rows_sha
from app.term_store import load_terms
from app.vector_eval import isolated_database


def inventory(connection, tables):
    return {
        t.name: dict(
            count=len(rows := connection.execute(sa.select(t)).mappings().all()),
            sha256=rows_sha(rows),
        )
        for t in tables
    }


def classifications(connection):
    terms = load_terms(connection)
    return {
        r["id"]: terms.classify(r["name"], r["category"])
        for r in connection.execute(sa.select(m.rewards)).mappings()
    }


def run(output, xml, *, resume=False):
    # A partial restore must be inspected using state.json, never silently retried.
    output.mkdir(parents=True, exist_ok=True)
    state_path = output / "state.json"
    if state_path.exists() and not resume:
        raise ValueError("Trial already started; inspect checkpoints before resuming")
    if resume and not state_path.exists():
        raise ValueError("No restore checkpoint to resume")
    manifest_path = output / "backup.json"
    backup_path = output / "source-backup.pickle.gz"
    if not manifest_path.exists():
        settings = Settings()
        source = create_database(
            postgres_url(settings.maple_py_database_url, "maple_py")
        )
        try:
            with (
                source.engine.connect().execution_options(
                    isolation_level="REPEATABLE READ"
                ) as conn,
                conn.begin(),
            ):
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                if conn.scalar(sa.text("SELECT current_database()")) != "maple_py":
                    raise ValueError("Source database mismatch")
                existing = set(sa.inspect(conn).get_table_names(schema="public"))
                missing = set(m.metadata.tables) - existing
                if missing - {"cash_slot_names", "cash_slot_corrections"}:
                    raise ValueError(
                        f"Unexpected missing source tables: {sorted(missing)}"
                    )
                tables = [t for t in m.metadata.sorted_tables if t.name in existing]
                data = {
                    t.name: [dict(r) for r in conn.execute(sa.select(t)).mappings()]
                    for t in tables
                }
                captured = conn.scalar(
                    sa.text("SELECT transaction_timestamp()")
                ).isoformat()
        finally:
            source.close()
        raw = gzip.compress(pickle.dumps(data, protocol=5))
        backup_path.write_bytes(raw)
        write(
            manifest_path,
            dict(
                source="maple_py",
                transaction_read_only=True,
                omitted_tables=sorted(missing),
                captured_at=captured,
                sha256=hashlib.sha256(raw).hexdigest(),
                tables={
                    k: dict(count=len(v), sha256=rows_sha(v)) for k, v in data.items()
                },
            ),
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw = backup_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
        raise ValueError("Backup checksum mismatch")
    # Only the local backup whose digest was checked against our own manifest.
    data = pickle.loads(gzip.decompress(raw))
    if set(data) != set(manifest["tables"]):
        raise ValueError("Backup table manifest mismatch")
    tables = [t for t in m.metadata.sorted_tables if t.name in data]
    if len(tables) != len(data):
        raise ValueError("Backup contains unknown tables")
    schema = "py_test_" + uuid4().hex
    xml_sha = hashlib.sha256(xml.read_bytes()).hexdigest()
    if resume:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if (
            state["phase"] not in {"restored; preparing imports", "complete"}
            or state["backup_sha256"] != manifest["sha256"]
            or state["xml_sha256"] != xml_sha
        ):
            raise ValueError("Resume checkpoint differs; inspect the saved schema")
        schema = state["schema"]
    state = dict(
        schema=schema,
        pid=os.getpid(),
        phase=state["phase"] if resume else "preparing private restore",
        backup_sha256=manifest["sha256"],
        xml_sha256=xml_sha,
    )
    write(output / "state.json", state)
    target = isolated_database(schema)
    try:
        with target.engine.begin() as conn:
            if resume:
                actual = inventory(conn, m.metadata.sorted_tables)
                verified_path = output / "verified.json"
                if verified_path.exists():
                    verified = json.loads(verified_path.read_text(encoding="utf-8"))
                    if actual == verified["final_tables"]:
                        complete(output, state, verified["result"])
                        return
                # A rolled-back trial may resume only from the exact restored data.
                baseline = json.loads(
                    (output / "restored.json").read_text(encoding="utf-8")
                )
                assert actual == baseline, (
                    "Private schema differs; inspect before resuming"
                )
            else:
                restore(conn, schema, tables, data)
                write(
                    output / "restored.json", inventory(conn, m.metadata.sorted_tables)
                )
        state["phase"] = "restored; preparing imports"
        write(state_path, state)
        finish(target, output, xml, state)
    finally:
        target.close()


def restore(conn, schema, tables, data):
    conn.execute(sa.schema.CreateSchema(schema))
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes.update(connection=conn, version_table_schema=schema)
    command.upgrade(config, "head")
    # Migration 0022 seeds aliases. Restore the backup's exact versions.
    conn.execute(m.search_aliases.delete())
    # Restore terminal state rather than replay historical transitions.
    # These identifiers come only from our UUID and static metadata.
    # Foreign-key/constraint triggers remain enabled throughout.
    for table in tables:
        conn.exec_driver_sql(
            f'ALTER TABLE "{schema}"."{table.name}" DISABLE TRIGGER USER'
        )
    for table in tables:
        rows = data[table.name]
        for offset in range(0, len(rows), 100):
            conn.execute(table.insert(), rows[offset : offset + 100])
    for table in tables:
        conn.exec_driver_sql(
            f'ALTER TABLE "{schema}"."{table.name}" ENABLE TRIGGER USER'
        )
    assert inventory(conn, tables) == {
        name: dict(count=len(rows), sha256=rows_sha(rows))
        for name, rows in data.items()
    }


def finish(target, output, xml, state):
    protected = [
        t
        for t in m.metadata.sorted_tables
        if t.name not in {"cash_slot_names", "cash_slot_corrections"}
    ]
    # Keep the complete trial atomic. Resume checks both restored and verified
    # contents to distinguish a rollback from a commit before checkpoint writing.
    with target.engine.begin() as conn:
        before = inventory(conn, protected)
        classes = classifications(conn)
        history_before = inventory(conn, [m.cash_slot_corrections])
        now = datetime.now(UTC)
        first = import_export(conn, xml, now=now)
        ref_before = inventory(conn, [m.cash_slot_names])
        assert inventory(conn, [m.cash_slot_corrections]) == history_before
        write(output / "import-first.json", first)
        name = "啾啾漢堡服裝"
        assert conn.scalar(
            sa.select(m.rewards.c.id).where(m.rewards.c.name == name).limit(1)
        ), "Trial name missing from current backup"
        terms = load_terms(conn)
        assert terms.classify(name)["fine"] == "點裝"
        previous = terms.cash_slot(name)
        version = save_slot(conn, name, "套服", now=now)
        manual = dict(name=name, version=version, slot="套服", previous=previous)
        assert load_terms(conn).cash_slot(name) == dict(slot="套服", method="manual")
        history_after = inventory(conn, [m.cash_slot_corrections])
        assert (
            history_after["cash_slot_corrections"]["count"]
            == history_before["cash_slot_corrections"]["count"] + 1
        )
        write(output / "manual.json", manual)
        second = import_export(conn, xml, now=now)
        assert first == second
        assert inventory(conn, [m.cash_slot_names]) == ref_before
        assert inventory(conn, protected) == before
        assert inventory(conn, [m.cash_slot_corrections]) == history_after
        assert load_terms(conn).cash_slot(name) == dict(slot="套服", method="manual")
        assert classifications(conn) == classes
        write(output / "import-repeat.json", second)
        result = dict(
            schema=state["schema"],
            imported=first["imported"],
            by_slot=first["by_slot"],
            cash_names=first["cash_names"],
            matches=first["matches"],
            unmatched=first["unmatched"],
            ambiguous=first["ambiguous"],
            unchanged=before,
            manual=manual,
            history_before=history_before,
            history_after=history_after,
            manual_preserved=True,
            repeat_identical=True,
            classifications_identical=True,
        )
        write(
            output / "verified.json",
            dict(result=result, final_tables=inventory(conn, m.metadata.sorted_tables)),
        )
    complete(output, state, result)


def complete(output, state, result):
    write(output / "result.json", result)
    state["phase"] = "complete"
    write(output / "state.json", state)
    print(
        json.dumps(
            {k: v for k, v in result.items() if k != "unchanged"},
            ensure_ascii=False,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--xml", type=Path, default=ROOT / "data/wz/String.Eqp.img.xml")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume only after checking restored or fully verified private contents",
    )
    args = parser.parse_args()
    run(args.output, args.xml, resume=args.resume)


if __name__ == "__main__":
    main()
