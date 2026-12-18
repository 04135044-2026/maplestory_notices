"""Trial range exports on a fresh read-only backup in a private maple_test schema."""

import argparse
import gzip
import hashlib
import json
import os
import pickle
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient
from icalendar import Calendar

from app import models as m
from app.calendar import calendar_month
from app.calendar_export import clip_export_activity
from app.calendar_export_display import has_export_events
from app.config import Settings, postgres_url
from app.db import Database, create_database
from app.main import create_app, search_connection
from app.periods import TAIPEI
from app.vector_eval import isolated_database
from maintenance.calendar_rollout import inventory


def write(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def capture(output):
    archive = output / "snapshot.pickle.gz"
    manifest_path = output / "snapshot.json"
    if not manifest_path.exists():
        if archive.exists():
            raise ValueError(
                "Partial backup; inspect it before using a new output directory"
            )
        source = create_database(
            postgres_url(Settings().maple_py_database_url, "maple_py")
        )
        try:
            with (
                source.engine.connect().execution_options(
                    isolation_level="REPEATABLE READ"
                ) as conn,
                conn.begin(),
            ):
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                data = {
                    table.name: [
                        dict(row) for row in conn.execute(sa.select(table)).mappings()
                    ]
                    for table in m.metadata.sorted_tables
                }
                manifest = {
                    "source": "maple_py",
                    "read_only": True,
                    "revision": conn.scalar(
                        sa.text("SELECT version_num FROM alembic_version")
                    ),
                    "captured_at": conn.scalar(
                        sa.text("SELECT transaction_timestamp()")
                    ).isoformat(),
                    "tables": inventory(conn, m.metadata.sorted_tables),
                }
        finally:
            source.close()
        raw = gzip.compress(pickle.dumps(data, protocol=5))
        archive.write_bytes(raw)
        manifest["sha256"] = hashlib.sha256(raw).hexdigest()
        write(manifest_path, manifest)
    manifest = read(manifest_path)
    raw = archive.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
        raise ValueError("Backup checksum mismatch")
    # Only load our own local backup after verifying its durable manifest.
    return manifest, pickle.loads(gzip.decompress(raw))


def trial(output):
    output.mkdir(parents=True, exist_ok=True)
    state_path = output / "state.json"
    if state_path.exists() and read(state_path)["phase"] == "complete":
        return read(output / "result.json")
    manifest, data = capture(output)
    state = (
        read(state_path)
        if state_path.exists()
        else {
            "schema": "py_test_" + uuid4().hex,
            "backup_sha256": manifest["sha256"],
            "now": datetime.now(UTC).isoformat(),
            "phase": "preparing restore",
        }
    )
    if state["backup_sha256"] != manifest["sha256"]:
        raise ValueError("Checkpoint backup differs")
    state["pid"] = os.getpid()
    write(state_path, state)
    target = isolated_database(state["schema"])
    tables = m.metadata.sorted_tables
    protected = [t for t in tables if t is not m.calendar_exports]
    try:
        with target.engine.begin() as conn:
            exists = conn.scalar(
                sa.text("SELECT to_regnamespace(:schema)"), {"schema": state["schema"]}
            )
            if not exists:
                conn.execute(sa.schema.CreateSchema(state["schema"]))
                m.metadata.create_all(conn)
                for table in tables:
                    rows = data[table.name]
                    for offset in range(0, len(rows), 100):
                        conn.execute(table.insert(), rows[offset : offset + 100])
            if (
                state["phase"] == "preparing restore"
                and inventory(conn, tables) != manifest["tables"]
            ):
                raise ValueError("Private restore differs from fresh backup")
        state["phase"] = "restored; trial exports"
        write(state_path, state)
        now = datetime.fromisoformat(state["now"])
        app = create_app(
            Settings(_env_file=None), database=Database(), clock=lambda: now
        )
        with target.engine.connect() as conn:
            app.dependency_overrides[search_connection] = lambda: conn
            expected = {
                name: value
                for name, value in manifest["tables"].items()
                if name != "calendar_exports"
            }
            if inventory(conn, protected) != expected:
                raise ValueError("Protected data changed before trial")
            month = now.astimezone(TAIPEI).strftime("%Y-%m")
            activities = calendar_month(conn, month, now=now)["export_activities"]
            ids = [a["activity_id"] for a in activities]
            today = now.astimezone(TAIPEI).date()
            cases = [
                ("all", None, None),
                ("next-week", today, today + timedelta(days=7)),
            ]
            with TestClient(app) as client:
                for name, start, end in cases:
                    path = output / (name + ".json")
                    if path.exists():
                        continue
                    before = inventory(conn, tables)
                    get = client.get(
                        "/calendar",
                        params={
                            "month": month,
                            "export_range": "custom",
                            "export_start": start.isoformat() if start else "",
                            "export_end": end.isoformat() if end else "",
                        },
                    )
                    assert get.status_code == 200 and inventory(conn, tables) == before
                    failed = client.post(
                        "/calendar/export",
                        data={
                            "activity": ids,
                            "export_start": "invalid",
                            "export_end": "",
                        },
                    )
                    assert (
                        failed.status_code == 422 and inventory(conn, tables) == before
                    )
                    projections = [
                        clip_export_activity(a, start, end) for a in activities
                    ]
                    expected_ids = {
                        a["activity_id"]
                        for a in projections
                        if has_export_events(a, ("DAILY", "WEEKLY"))
                    }
                    result = client.post(
                        "/calendar/export",
                        data={
                            "activity": ids,
                            "weekly": ids,
                            "daily": ids,
                            "export_start": start.isoformat() if start else "",
                            "export_end": end.isoformat() if end else "",
                        },
                    )
                    assert result.status_code == (200 if expected_ids else 422)
                    events = (
                        Calendar.from_ical(result.content).walk("VEVENT")
                        if expected_ids
                        else []
                    )
                    assert len(events) == sum(
                        len(a["dates"])
                        + sum(len(r["occurrences"]) for r in a["reminders"])
                        for a in projections
                    )
                    assert len(events) == len({str(e["UID"]) for e in events})
                    assert all("RRULE" not in e for e in events)
                    if expected_ids:
                        (output / (name + ".ics")).write_bytes(result.content)
                    assert inventory(conn, protected) == expected
                    saved = set(
                        conn.scalars(sa.select(m.calendar_exports.c.activity_id))
                    )
                    assert expected_ids <= saved
                    if name == "all" and not data["calendar_exports"]:
                        assert saved == expected_ids
                    write(
                        path,
                        {
                            "activities": len(activities),
                            "exported_activities": len(expected_ids),
                            "events": len(events),
                            "reminders": sum(bool(e.walk("VALARM")) for e in events),
                            "get_and_failed_post_unchanged": True,
                            "protected_tables_unchanged": True,
                        },
                    )
                write(
                    output / "result.json",
                    {
                        "source": "maple_py",
                        "source_read_only": True,
                        "backup_sha256": manifest["sha256"],
                        "schema": state["schema"],
                        "activities": expected["activities"]["count"],
                        "rewards": expected["rewards"]["count"],
                        "protected_tables": len(protected),
                        "protected_tables_unchanged": True,
                        "cases": {
                            name: read(output / (name + ".json"))
                            for name, _, _ in cases
                        },
                    },
                )
        with target.engine.begin() as conn:
            conn.execute(sa.schema.DropSchema(state["schema"], cascade=True))
        state["phase"] = "complete"
        write(state_path, state)
        return read(output / "result.json")
    finally:
        target.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(trial(parser.parse_args().output), ensure_ascii=False))
