"""Back up and verify the additive 0029 migration without calling models."""

import argparse
import gzip
import hashlib
import json
import os
import pickle
import re
import subprocess
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app import models as m
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.reward_class_rollout import backup, pg_tool
from app.vector_eval import isolated_database
from maintenance.calendar_rollout import inventory, write

OLD = "0028_calendar_exports"
HEAD = "0029_site_summaries"
NEW = {"summary_jobs", "summary_drafts"}
SNAPSHOT = ROOT / ".scratch/python-rewrite/66-stage3/trial-text"


def require(value, message):
    if not value:
        raise ValueError(message)


def revision(conn, schema):
    table = sa.Table(
        "alembic_version",
        sa.MetaData(),
        sa.Column("version_num", sa.String),
        schema=schema,
    )
    return conn.scalar(sa.select(table.c.version_num))


def tables(conn, schema):
    metadata = sa.MetaData()
    metadata.reflect(bind=conn, schema=schema)
    return [t for t in metadata.sorted_tables if t.name != "alembic_version"]


def verify_backup(archive, before, output):
    """Decode every data record and compare every table's COPY row count."""
    decoded = output / "backup-data.sql"
    with (output / "backup-verify.log").open("w", encoding="utf-8") as log:
        subprocess.run(
            [
                pg_tool("pg_restore"),
                "--data-only",
                "--file",
                str(decoded),
                archive["file"],
            ],
            stdout=log,
            stderr=log,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    counts = {}
    active = None
    with decoded.open(encoding="utf-8") as stream:
        for line in stream:
            if active is not None:
                if line.rstrip("\r\n") == r"\.":
                    active = None
                else:
                    counts[active] += 1
            elif line.startswith("COPY "):
                match = re.fullmatch(r"COPY (.+) \(.*\) FROM stdin;\s*", line)
                require(match, "Unrecognized backup COPY header")
                active = match[1].rsplit(".", 1)[-1].strip('"')
                require(active not in counts, "Duplicate backup table")
                counts[active] = 0
    require(active is None, "Incomplete backup data")
    expected = {name: value["count"] for name, value in before.items()}
    expected["alembic_version"] = 1
    require(counts == expected, "Backup row counts differ from source")
    return counts


def upgrade_and_verify(db, output, schema=None):
    """Shared apply/trial flow; caller reserves a new output directory."""
    with db.engine.connect() as conn:
        conn.execute(sa.text("SELECT pg_advisory_lock(160012)"))
        conn.commit()
        try:
            require(revision(conn, schema) == OLD, "Expected revision " + OLD)
            protected = tables(conn, schema)
            require(
                not NEW.intersection(t.name for t in protected),
                "Summary tables already exist",
            )
            before = inventory(conn, protected)
            conn.commit()
            archive = backup(db.engine.url, schema, output)
            counts = verify_backup(archive, before, output)
            write(
                output / "state.json",
                {
                    "phase": "verified backup; preparing migration",
                    "pid": os.getpid(),
                    "schema": schema,
                    "backup": archive,
                    "before": before,
                    "backup_counts": counts,
                },
            )
            require(
                inventory(conn, protected) == before, "Source changed during backup"
            )
            conn.commit()
            config = Config(str(ROOT / "alembic.ini"))
            if schema:
                with conn.begin():
                    config.attributes.update(
                        connection=conn, version_table_schema=schema
                    )
                    command.upgrade(config, HEAD)
                    result = verify(conn, schema, protected, before, archive)
            else:
                command.upgrade(config, HEAD)
                result = verify(conn, schema, protected, before, archive)
            write(output / "result.json", result)
            write(output / "state.json", {"phase": "complete", **result})
            return result
        finally:
            conn.rollback()
            conn.execute(sa.text("SELECT pg_advisory_unlock(160012)"))
            conn.commit()


def verify(conn, schema, protected, before, archive):
    require(inventory(conn, protected) == before, "Existing data changed")
    require(revision(conn, schema) == HEAD, "Incorrect migrated revision")
    after = tables(conn, schema)
    require(
        {t.name for t in after} == {t.name for t in protected} | NEW,
        "Unexpected migrated tables",
    )
    new = inventory(conn, [t for t in after if t.name in NEW])
    require(all(v["count"] == 0 for v in new.values()), "New tables are not empty")
    return {
        "revision": HEAD,
        "schema": schema,
        "backup": archive,
        "protected_tables_unchanged": True,
        "new_tables": new,
        "activities": before["activities"]["count"],
        "rewards": before["rewards"]["count"],
    }


def apply(output):
    output.mkdir(parents=True, exist_ok=False)
    db = create_database(postgres_url(Settings().maple_py_database_url, "maple_py"))
    try:
        return upgrade_and_verify(db, output)
    finally:
        db.close()


def trial(output):
    output.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((SNAPSHOT / "snapshot.json").read_text(encoding="utf-8"))
    raw = (SNAPSHOT / "snapshot.pickle.gz").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == manifest["sha256"], "Snapshot changed")
    require(manifest["revision"] == OLD, "Incorrect snapshot revision")
    data = pickle.loads(gzip.decompress(raw))
    schema = "py_test_" + uuid4().hex
    write(output / "trial-state.json", {"schema": schema, "pid": os.getpid()})
    db = isolated_database(schema)
    try:
        with db.engine.begin() as conn:
            conn.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, OLD)
            conn.execute(m.search_aliases.delete())
            restore = [t for t in m.metadata.sorted_tables if t.name in data]
            for t in restore:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{schema}"."{t.name}" DISABLE TRIGGER USER'
                )
            for t in restore:
                for offset in range(0, len(data[t.name]), 100):
                    conn.execute(t.insert(), data[t.name][offset : offset + 100])
            for t in restore:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{schema}"."{t.name}" ENABLE TRIGGER USER'
                )
            require(inventory(conn, restore) == manifest["tables"], "Restore differs")
        result = upgrade_and_verify(db, output, schema)
        with db.engine.connect() as conn:
            protected = tables(conn, schema)
            before = inventory(conn, protected)
        rejected = output / "wrong-version"
        rejected.mkdir()
        try:
            upgrade_and_verify(db, rejected, schema)
        except ValueError as error:
            require(str(error) == "Expected revision " + OLD, "Unexpected refusal")
        else:
            raise ValueError("Wrong version accepted")
        try:
            trial(output)
        except FileExistsError:
            pass
        else:
            raise ValueError("Existing output accepted")
        with db.engine.connect() as conn:
            require(inventory(conn, protected) == before, "Refusal changed data")
            require(revision(conn, schema) == HEAD, "Refusal changed revision")
        result["refusals_unchanged"] = ["wrong_version", "existing_output"]
        write(output / "result.json", result)
        return result
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("apply", "trial"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = {"apply": apply, "trial": trial}[args.action](args.output)
    except Exception:
        # Never print driver/subprocess exceptions, which can contain credentials.
        parser.exit(
            1, "Summary rollout failed; inspect local state and verification logs.\n"
        )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
