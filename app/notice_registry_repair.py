"""Restore registry results from import history; default to read-only planning."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import sqlalchemy as sa

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.notice_jobs import batch_gate, write_lock
from app.reward_class_rollout import pg_tool


class RepairError(ValueError):
    pass


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def plan(connection):
    registry = [
        dict(r)
        for r in connection.execute(
            sa.select(m.notice_registry).order_by(m.notice_registry.c.notice_id)
        ).mappings()
    ]
    affected = [r for r in registry if r["result"].get("outcome") == "unchanged"]
    titles = dict(
        connection.execute(sa.select(m.notices.c.id, m.notices.c.title)).all()
    )
    latest = {}
    if affected:
        for row in connection.execute(
            sa.select(m.notice_imports)
            .where(
                m.notice_imports.c.notice_id.in_([r["notice_id"] for r in affected]),
                m.notice_imports.c.result["outcome"].astext.notin_(
                    ["unchanged", "failed"]
                ),
            )
            .order_by(m.notice_imports.c.notice_id, m.notice_imports.c.attempt.desc())
        ).mappings():
            latest.setdefault(row["notice_id"], row)
    changes, unresolved = [], []
    for row in affected:
        nid = row["notice_id"]
        if nid not in latest:
            unresolved.append(dict(notice_id=nid, title=titles[nid]))
            continue
        accepted = latest[nid]
        changes.append(
            dict(
                notice_id=nid,
                title=titles[nid],
                source_import_id=accepted["id"],
                source_attempt=accepted["attempt"],
                before=row["result"],
                after=accepted["result"],
            )
        )
    counts = {
        name: connection.scalar(sa.select(sa.func.count()).select_from(table))
        for name, table in (("activities", m.activities), ("rewards", m.rewards))
    }
    return dict(
        version=1,
        registry_sha256=digest(registry),
        counts=counts,
        unchanged_count=len(affected),
        restore_count=len(changes),
        outcomes=dict(sorted(Counter(r["after"]["outcome"] for r in changes).items())),
        changes=changes,
        unresolved=unresolved,
    )


def restore(connection, reviewed):
    """Caller owns the batch gate and transaction; preserve all non-result columns."""
    write_lock(connection)
    current = plan(connection)
    if digest(current) != digest(reviewed):
        raise RepairError("Database differs from the reviewed plan; run a new dry run")
    restored = 0
    for change in reviewed["changes"]:
        restored += connection.execute(
            sa.update(m.notice_registry)
            .where(
                m.notice_registry.c.notice_id == change["notice_id"],
                m.notice_registry.c.result == change["before"],
            )
            .values(result=change["after"])
        ).rowcount
    after = plan(connection)
    expected_unresolved = {r["notice_id"] for r in reviewed["unresolved"]}
    actual_unresolved = {r["notice_id"] for r in after["unresolved"]}
    if (
        restored != reviewed["restore_count"]
        or after["counts"] != reviewed["counts"]
        or after["restore_count"] != 0
        or actual_unresolved != expected_unresolved
        or after["unchanged_count"] != len(expected_unresolved)
    ):
        raise RepairError("Post-write verification failed; transaction must roll back")
    return dict(
        restored=restored,
        counts=after["counts"],
        remaining_unchanged=after["unchanged_count"],
        unresolved=after["unresolved"],
    )


def backup_registry(url, schema, output):
    """Dump only the registry, then decode the full archive without executing SQL."""
    archive = output / "notice_registry.dump"
    env = {
        **os.environ,
        "PGPASSWORD": url.password or "",
        "PGHOST": url.host or "localhost",
        "PGPORT": str(url.port or 5432),
        "PGUSER": url.username or "",
        "PGDATABASE": url.database,
    }
    args = [
        pg_tool("pg_dump"),
        "--no-password",
        "--lock-wait-timeout=30s",
        "--format=custom",
        "--file",
        str(archive),
        "--table",
        f"{schema or 'public'}.notice_registry",
    ]
    with (output / "backup.log").open("w", encoding="utf-8") as log:
        for command in (
            args,
            [pg_tool("pg_restore"), "--file", os.devnull, str(archive)],
        ):
            subprocess.run(
                command,
                env=env,
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    if not archive.is_file() or not archive.stat().st_size:
        raise RepairError("Backup archive is empty")
    result = dict(
        file=str(archive.resolve()),
        sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        readable=True,
    )
    write(output / "backup.json", result)
    return result


@contextmanager
def transaction(engine, schema, *, readonly=False):
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                if readonly
                else "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
            )
        )
        if schema:
            connection = connection.execution_options(
                schema_translate_map={None: schema}
            )
        yield connection


def run(
    engine, url, schema, output, *, apply=False, reviewed=None, backup=backup_registry
):
    if url.database not in {"maple_py", "maple_test"}:
        raise RepairError("Only maple_py and maple_test are supported")
    if schema and (
        url.database != "maple_test" or not re.fullmatch(r"py_test_[0-9a-f]+", schema)
    ):
        raise RepairError(
            "Custom schemas are only allowed for isolated maple_test runs"
        )
    output.mkdir(parents=True, exist_ok=True)
    if apply:
        if reviewed is None:
            raise RepairError("Apply requires a saved dry-run plan")
        if (output / "apply-attempt.json").exists():
            raise RepairError(
                "Apply already attempted; inspect database state and evidence"
            )
        with transaction(engine, schema, readonly=True) as connection:
            if digest(plan(connection)) != digest(reviewed):
                raise RepairError("Database differs from the reviewed plan")
        write(
            output / "apply-attempt.json",
            dict(state="preparing", plan_sha256=digest(reviewed)),
        )
        saved = backup(url, schema, output)
        with batch_gate(engine):
            with transaction(engine, schema) as connection:
                result = restore(connection, reviewed)
        result["backup"] = saved
        write(output / "result.json", result)
        write(
            output / "apply-attempt.json",
            dict(state="applied", plan_sha256=digest(reviewed)),
        )
        return result
    if (output / "plan.json").exists():
        raise RepairError("Plan already exists; use a fresh output directory")
    with transaction(engine, schema, readonly=True) as connection:
        result = plan(connection)
    write(output / "plan.json", dict(database=url.database, schema=schema, plan=result))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--schema")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args(argv)
    if args.apply != bool(args.plan):
        parser.error("--apply and --plan must be supplied together")
    settings = Settings()
    value = getattr(settings, args.database + "_database_url")
    if value is None:
        parser.error("Selected database is not configured")
    url = postgres_url(value, args.database)
    reviewed = None
    if args.plan:
        document = json.loads(args.plan.read_text(encoding="utf-8"))
        if document["database"] != args.database or document["schema"] != args.schema:
            parser.error("Plan targets a different database or schema")
        reviewed = document["plan"]
    db = create_database(url)
    try:
        result = run(
            db.engine,
            url,
            args.schema,
            args.output,
            apply=args.apply,
            reviewed=reviewed,
        )
        print(
            json.dumps(
                {
                    k: v
                    for k, v in result.items()
                    if k not in {"changes", "registry_sha256"}
                },
                ensure_ascii=False,
            )
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
