"""Back up before an additive migration, or trial exports in private maple_test."""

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
from icalendar import Calendar

from app import models as m
from app.calendar import calendar_month
from app.calendar_export import export_calendar
from app.calendar_export_store import record_exports
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.reward_class_rollout import backup, rows_sha
from app.vector_eval import isolated_database

OLD = "0027_infographic_versions"
HEAD = "0028_calendar_exports"


def write(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def inventory(conn, tables):
    return {
        t.name: {
            "count": len(rows := conn.execute(sa.select(t)).mappings().all()),
            "sha256": rows_sha(rows),
        }
        for t in tables
    }


def capture(output):
    """Reuse only a verified completed snapshot; never overwrite partial output."""
    manifest_path = output / "snapshot.json"
    path = output / "snapshot.pickle.gz"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
            raise ValueError("Snapshot checksum mismatch")
        return manifest, pickle.loads(gzip.decompress(raw))
    if path.exists():
        raise ValueError(
            "Partial snapshot; inspect before using a new output directory"
        )
    source = create_database(postgres_url(Settings().maple_py_database_url, "maple_py"))
    try:
        with (
            source.engine.connect().execution_options(
                isolation_level="REPEATABLE READ"
            ) as conn,
            conn.begin(),
        ):
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            revision = conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            if revision != OLD:
                raise ValueError("Expected reviewed source revision " + OLD)
            tables = [
                t for t in m.metadata.sorted_tables if t is not m.calendar_exports
            ]
            data = {
                t.name: [dict(r) for r in conn.execute(sa.select(t)).mappings()]
                for t in tables
            }
            manifest = {
                "source": "maple_py",
                "revision": revision,
                "read_only": True,
                "captured_at": conn.scalar(
                    sa.text("SELECT transaction_timestamp()")
                ).isoformat(),
                "tables": {
                    name: {"count": len(rows), "sha256": rows_sha(rows)}
                    for name, rows in data.items()
                },
            }
    finally:
        source.close()
    raw = gzip.compress(pickle.dumps(data, protocol=5))
    path.write_bytes(raw)
    manifest["sha256"] = hashlib.sha256(raw).hexdigest()
    write(manifest_path, manifest)
    return manifest, data


def trial(output):
    output.mkdir(parents=True, exist_ok=True)
    manifest, data = capture(output)
    state_path = output / "state.json"
    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.exists()
        else {
            "schema": "py_test_" + uuid4().hex,
            "phase": "preparing restore",
            "snapshot_sha256": manifest["sha256"],
        }
    )
    if state["snapshot_sha256"] != manifest["sha256"]:
        raise ValueError("Checkpoint snapshot differs")
    if state["phase"] == "complete":
        return json.loads((output / "result.json").read_text(encoding="utf-8"))
    state["pid"] = os.getpid()
    write(state_path, state)
    target = isolated_database(state["schema"])
    tables = [t for t in m.metadata.sorted_tables if t.name in data]
    try:
        with target.engine.begin() as conn:
            exists = conn.scalar(
                sa.text("SELECT to_regnamespace(:schema)"), {"schema": state["schema"]}
            )
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(
                connection=conn, version_table_schema=state["schema"]
            )
            if not exists:
                conn.execute(sa.schema.CreateSchema(state["schema"]))
                command.upgrade(config, OLD)
                conn.execute(m.search_aliases.delete())
                for table in tables:
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{state["schema"]}"."{table.name}" '
                        "DISABLE TRIGGER USER"
                    )
                for table in tables:
                    for offset in range(0, len(data[table.name]), 100):
                        conn.execute(
                            table.insert(), data[table.name][offset : offset + 100]
                        )
                for table in tables:
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{state["schema"]}"."{table.name}" '
                        "ENABLE TRIGGER USER"
                    )
            if inventory(conn, tables) != manifest["tables"]:
                raise ValueError("Private restore differs from snapshot")
            command.upgrade(config, HEAD)
        state["phase"] = "restored; preparing export"
        write(state_path, state)
        with target.engine.begin() as conn:
            before = inventory(conn, tables)
            now = datetime.now(UTC)
            activities = calendar_month(conn, "2030-06", now=now)["export_activities"]
            # Exercise generic export behavior without running held-out R1-R5.
            selected = [
                a
                for a in activities
                if a["dates"]
                and not any(
                    word in a["activity_title"]
                    for word in ("終末", "挑戰者", "露希妲", "馬戲團", "次元大騷動")
                )
            ]
            selected.sort(key=lambda a: not bool(a["reminders"]))
            selected = selected[:2]
            if not selected:
                raise ValueError("No non-held-out dated activity available")
            options = {a["activity_id"]: ["WEEKLY", "DAILY"] for a in selected}
            first = export_calendar(selected, now, "https://calendar.invalid", options)
            parsed = Calendar.from_ical(first)
            events = parsed.walk("VEVENT")
            uids = sorted(str(e["UID"]) for e in events)
            assert len(uids) == len(set(uids))
            record_exports(conn, selected, options, now)
            record_exports(conn, selected, options, now)
            second = Calendar.from_ical(
                export_calendar(selected, now, "https://calendar.invalid", options)
            )
            assert uids == sorted(str(e["UID"]) for e in second.walk("VEVENT"))
            assert before == inventory(conn, tables) == manifest["tables"]
            result = {
                "schema": state["schema"],
                "snapshot_sha256": manifest["sha256"],
                "protected_tables_unchanged": True,
                "activities": before["activities"]["count"],
                "rewards": before["rewards"]["count"],
                "exported_activities": len(selected),
                "events": len(events),
                "date_events": sum("RRULE" not in e for e in events),
                "reminders": sum("RRULE" in e for e in events),
                "uids_stable": True,
                "history_rows": conn.scalar(
                    sa.select(sa.func.count()).select_from(m.calendar_exports)
                ),
            }
            (output / "trial.ics").write_bytes(first.encode("utf-8"))
            write(output / "result.json", result)
        state["phase"] = "complete"
        write(state_path, state)
        return result
    finally:
        target.close()


def apply(output):
    """Explicit production command: backup must finish before migrating."""
    output.mkdir(parents=True, exist_ok=False)
    source = create_database(postgres_url(Settings().maple_py_database_url, "maple_py"))
    try:
        with source.engine.connect() as conn:
            conn.execute(sa.text("SELECT pg_advisory_lock(160012)"))
            conn.commit()
            try:
                if (
                    conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
                    != OLD
                ):
                    raise ValueError("Inspect actual schema; expected " + OLD)
                conn.commit()
                archive = backup(source.engine.url, None, output)
                protected = [
                    t for t in m.metadata.sorted_tables if t is not m.calendar_exports
                ]
                before = inventory(conn, protected)
                conn.commit()
                write(
                    output / "state.json",
                    {
                        "phase": "backed up; preparing migration",
                        "pid": os.getpid(),
                        "backup": archive,
                    },
                )
                command.upgrade(Config(str(ROOT / "alembic.ini")), HEAD)
                assert before == inventory(conn, protected)
                assert (
                    conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
                    == HEAD
                )
                assert (
                    conn.scalar(
                        sa.select(sa.func.count()).select_from(m.calendar_exports)
                    )
                    == 0
                )
                write(
                    output / "result.json",
                    {
                        "revision": HEAD,
                        "backup": archive,
                        "protected_tables_unchanged": True,
                        "activities": before["activities"]["count"],
                        "rewards": before["rewards"]["count"],
                    },
                )
                write(
                    output / "state.json",
                    {"phase": "complete", "revision": HEAD, "backup": archive},
                )
            finally:
                conn.rollback()
                conn.execute(sa.text("SELECT pg_advisory_unlock(160012)"))
                conn.commit()
    finally:
        source.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("trial", "apply"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = trial(args.output) if args.action == "trial" else apply(args.output)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
