"""Issue 57 stage 1: checkpoint a read-only backup and test imports in isolation."""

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
    tables = [t for t in m.metadata.sorted_tables if t is not m.cash_slot_names]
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
    schema = "py_test_" + uuid4().hex
    xml_sha = hashlib.sha256(xml.read_bytes()).hexdigest()
    if resume:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if (
            state["phase"] != "restored; preparing imports"
            or state["backup_sha256"] != manifest["sha256"]
            or state["xml_sha256"] != xml_sha
        ):
            raise ValueError("Resume checkpoint differs or import already committed")
        schema = state["schema"]
    state = dict(
        schema=schema,
        pid=os.getpid(),
        phase="preparing private restore",
        backup_sha256=manifest["sha256"],
        xml_sha256=xml_sha,
    )
    write(output / "state.json", state)
    target = isolated_database(schema)
    try:
        with target.engine.begin() as conn:
            if resume:
                # Inspect actual state before deciding it is safe to continue.
                assert inventory(conn, tables) == manifest["tables"]
                assert (
                    conn.scalar(
                        sa.select(sa.func.count()).select_from(m.cash_slot_names)
                    )
                    == 0
                )
            else:
                restore(conn, schema, tables, data)
        state["phase"] = "restored; preparing imports"
        write(state_path, state)
        finish(target, output, xml, state, tables)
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


def finish(target, output, xml, state, tables):
    with target.engine.begin() as conn:
        before = inventory(conn, tables)
        classes = classifications(conn)
        now = datetime.now(UTC)
        first = import_export(conn, xml, now=now)
        ref_before = inventory(conn, [m.cash_slot_names])
    write(output / "import-first.json", first)
    state["phase"] = "first import committed"
    write(output / "state.json", state)
    with target.engine.begin() as conn:
        second = import_export(conn, xml, now=now)
        assert first == second
        assert inventory(conn, [m.cash_slot_names]) == ref_before
        assert inventory(conn, tables) == before
        assert classifications(conn) == classes
    write(output / "import-repeat.json", second)
    state["phase"] = "complete"
    write(output / "state.json", state)
    result = dict(
        schema=state["schema"],
        imported=first["imported"],
        by_slot=first["by_slot"],
        cash_names=first["cash_names"],
        matches=first["matches"],
        unmatched=first["unmatched"],
        ambiguous=first["ambiguous"],
        unchanged=before,
        repeat_identical=True,
        classifications_identical=True,
    )
    write(output / "result.json", result)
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
        help="Resume a verified restore before any committed import",
    )
    args = parser.parse_args()
    run(args.output, args.xml, resume=args.resume)


if __name__ == "__main__":
    main()
