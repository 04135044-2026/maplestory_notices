"""Back up and remove exactly the four approved issue 45 fake model calls."""

import argparse
import hashlib
import json
import os
from pathlib import Path

import sqlalchemy as sa

from app.config import ROOT, Settings, postgres_url
from app.db import create_database

RUN_IDS = (
    "0d2759dbc6fd783663a11f6aea12bc0a99dce50538f34ac993ad9772833c74d3",
    "2c33908ed933a2884975c3d0fce553c97953389ead011b037906aa4e2485d9d9",
)
OUT = ROOT / ".scratch/python-rewrite/45"


def table_name(connection, schema, name):
    quote = connection.dialect.identifier_preparer.quote_identifier
    return f"{quote(schema)}.{quote(name)}"


def table_rows(connection, schema, name):
    table = table_name(connection, schema, name)
    return (
        connection.exec_driver_sql(f"SELECT to_jsonb(t)::text FROM {table} AS t")
        .scalars()
        .all()
    )


def digest(rows):
    return {
        "rows": len(rows),
        "sha256": hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest(),
    }


def snapshot(connection, schema):
    return {
        name: digest(table_rows(connection, schema, name))
        for name in sa.inspect(connection).get_table_names(schema=schema)
    }


def selected(connection, schema):
    table = table_name(connection, schema, "model_calls")
    query = sa.text(
        f"SELECT to_jsonb(t) FROM {table} AS t "
        "WHERE provider = 'fake' AND run_id IN :runs "
        "ORDER BY run_id,target_key,attempt_number"
    ).bindparams(sa.bindparam("runs", expanding=True))
    return connection.execute(query, {"runs": RUN_IDS}).scalars().all()


def validate(rows):
    if len(rows) != 4:
        raise ValueError(f"Expected exactly 4 approved fake rows, found {len(rows)}")
    for run_id in RUN_IDS:
        group = [r for r in rows if r["run_id"] == run_id]
        if len(group) != 2 or {r["target_key"] for r in group} != {"m0", "m2"}:
            raise ValueError("Approved run/target identity does not match issue 45")
    if any(
        r["provider"] != "fake"
        or r["configured_model"] != "fake-0"
        or r["purpose"] != "摘要產生"
        or r["key_source"] != "網站"
        for r in rows
    ):
        raise ValueError("Approved fake metadata does not match issue 45")


def fake_count(connection, schema):
    table = table_name(connection, schema, "model_calls")
    return connection.exec_driver_sql(
        f"SELECT count(*) FROM {table} WHERE provider = 'fake'"
    ).scalar_one()


def plan(connection, schema="public"):
    rows = selected(connection, schema)
    validate(rows)
    return {
        "approved_rows": 4,
        "all_fake_rows": fake_count(connection, schema),
        "run_ids": list(RUN_IDS),
        "targets": [r["target_key"] for r in rows],
    }


def write_json(path, value, *, exclusive=False):
    with path.open("x" if exclusive else "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())


def cleanup(connection, directory, *, schema="public"):
    """The caller must commit only after this function's checks all succeed."""
    database = connection.scalar(sa.text("SELECT current_database()"))
    if database not in {"maple_py", "maple_test"}:
        raise ValueError("Cleanup only accepts maple_py or maple_test")
    if database == "maple_py" and schema != "public":
        raise ValueError("Production cleanup is limited to public")
    connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
    connection.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
    # Serialize with website writes; shared table locks still allow ordinary GETs.
    connection.exec_driver_sql("SELECT pg_advisory_xact_lock(160012)")
    names = sorted(sa.inspect(connection).get_table_names(schema=schema))
    tables = ",".join(table_name(connection, schema, name) for name in names)
    connection.exec_driver_sql(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE")
    rows = selected(connection, schema)
    validate(rows)
    before = snapshot(connection, schema)
    expected = digest(
        [
            value
            for value in table_rows(connection, schema, "model_calls")
            if not (
                (row := json.loads(value))["provider"] == "fake"
                and row["run_id"] in RUN_IDS
            )
        ]
    )
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    backup = directory / "fake-model-calls-backup.json"
    payload = {
        "database": database,
        "schema": schema,
        "run_ids": list(RUN_IDS),
        "rows": rows,
    }
    write_json(backup, payload, exclusive=True)
    if json.loads(backup.read_text(encoding="utf-8")) != payload:
        raise RuntimeError("Backup read-back does not match; no deletion")
    backup_sha = hashlib.sha256(backup.read_bytes()).hexdigest()
    table = table_name(connection, schema, "model_calls")
    delete = sa.text(
        f"DELETE FROM {table} AS t WHERE provider = 'fake' AND run_id IN :runs "
        "RETURNING to_jsonb(t)"
    ).bindparams(sa.bindparam("runs", expanding=True))
    deleted = connection.execute(delete, {"runs": RUN_IDS}).scalars().all()

    def canonical(values):
        return sorted(json.dumps(r, sort_keys=True) for r in values)

    if len(deleted) != 4 or canonical(deleted) != canonical(rows):
        raise RuntimeError("Deleted rows differ from the readable backup; rollback")
    after = snapshot(connection, schema)
    if set(before) != set(after) or any(
        before[name] != after[name] for name in before if name != "model_calls"
    ):
        raise RuntimeError("Another table changed; rollback")
    if after["model_calls"] != expected or selected(connection, schema):
        raise RuntimeError("Remaining model calls differ from expected; rollback")
    proof = {
        "deleted": 4,
        "backup": str(backup.resolve()),
        "backup_sha256": backup_sha,
        "backup_readable": True,
        "other_tables_unchanged": len(before) - 1,
        "remaining_model_calls_match": True,
        "before": before,
        "after": after,
    }
    write_json(directory / "cleanup-transaction.json", proof)
    return proof


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    settings = Settings()
    if settings.maple_py_database_url is None:
        raise ValueError("Configure MAPLE_PY_DATABASE_URL outside pytest")
    db = create_database(postgres_url(settings.maple_py_database_url, "maple_py"))
    state = {"status": "prepared", "committed": False}
    try:
        with db.engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            if connection.scalar(sa.text("SELECT current_database()")) != "maple_py":
                raise ValueError("Production preflight must target maple_py")
            if connection.scalar(sa.text("SHOW transaction_read_only")) != "on":
                raise RuntimeError("Read-only preflight required")
            preview = plan(connection)
            if preview["all_fake_rows"] != 4:
                raise ValueError("Unexpected extra fake rows; stop before writing")
        if not args.apply:
            print(json.dumps({**preview, "applied": False}, ensure_ascii=False))
            return
        OUT.mkdir(parents=True, exist_ok=True)
        # Never automatically repeat an interrupted or completed cleanup.
        write_json(OUT / "cleanup-state.json", state, exclusive=True)
        try:
            with db.engine.begin() as connection:
                if (
                    connection.scalar(sa.text("SELECT current_database()"))
                    != "maple_py"
                ):
                    raise ValueError("Production cleanup must target maple_py")
                proof = cleanup(connection, OUT)
            state.update(status="committed", committed=True)
            write_json(OUT / "cleanup-state.json", state)
            with db.engine.connect() as connection:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                if selected(connection, "public") or fake_count(connection, "public"):
                    raise RuntimeError(
                        "Post-commit fake count is not zero; do not rerun"
                    )
            result = {
                **proof,
                "committed": True,
                "remaining_fake_rows": 0,
                "migration_executed": False,
                "website_restarted": False,
            }
            write_json(OUT / "cleanup-verification.json", result)
            state.update(status="complete", deleted=4, remaining_fake_rows=0)
            write_json(OUT / "cleanup-state.json", state)
            print(
                json.dumps(
                    {
                        "deleted": 4,
                        "remaining_fake_rows": 0,
                        "other_tables_unchanged": proof["other_tables_unchanged"],
                    }
                )
            )
        except BaseException as exc:
            state.update(
                status="failed_inspect_before_retry", error_type=type(exc).__name__
            )
            write_json(OUT / "cleanup-state.json", state)
            raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
