"""Transactional, repeatable Node backup import. No subprocesses, models or network."""

import argparse
import json
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.config import Settings, postgres_url
from app.corrections import import_corrections
from app.db import create_database
from app.node_backup.backup import Backup
from app.node_backup.prepare import IMPORT_REVISION, prepare
from app.row_writer import write_rows


def import_watches(connection, backup):
    """Replay user records independently of the source-import fast path."""
    from app.watch import bind_watch, current_targets

    incoming = backup.json("watches.json", {})
    targets = current_targets(connection) if incoming else {}
    historical = {}
    if set(incoming) - set(targets):
        for context in connection.execute(
            select(m.activity_versions.c.watch_context)
        ).scalars():
            for target in context or []:
                if target["id"] in incoming:
                    historical.setdefault(target["id"], target)
    added = 0
    for key, record in incoming.items():
        kind = (
            targets[key]["kind"]
            if key in targets
            else ("reward" if len(key) == 64 else "activity")
        )
        inserted = connection.execute(
            insert(m.watches)
            .values(
                id=key,
                kind=kind,
                label=record["label"],
                version=record["version"],
                seen_version=record["version"],
            )
            .on_conflict_do_nothing()
            .returning(m.watches.c.id)
        ).scalar_one_or_none()
        if key in targets or key in historical:
            bind_watch(connection, targets.get(key) or historical[key])
        added += int(inserted is not None)
    return {"added": added, "skipped": len(incoming) - added}


def import_backup(connection, backup):
    """Import or replay a backup, selecting its activity versions as current.

    Import order wins over snapshot chronology; callers must not replay older
    backups after newer ones unless they intend to select the older versions.
    Repeating an already current-revision backup is a no-op.
    """
    database = connection.engine.url.database
    if database not in {"maple_py", "maple_test"}:
        raise ValueError("Imports only accept maple_py or maple_test")
    if not connection.in_transaction():
        raise ValueError("Import requires an outer transaction")
    if connection.execute(text("SELECT current_database()")).scalar_one() != database:
        raise ValueError("Connected database does not match the selected target")
    # Serialize imports while leaving unrelated Node test data untouched.
    connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
    from app.manual_splits import import_reviews, reapply_splits
    from app.periods import FIXED_NOW

    previous = connection.execute(
        select(m.import_batches.c.report).where(
            m.import_batches.c.sha256 == backup.sha256
        )
    ).scalar_one_or_none()
    if previous is not None and previous.get("import_revision", 1) >= IMPORT_REVISION:
        import_reviews(connection, backup)
        # Frozen Node rows stay unchanged, but current personal edits must use
        # the same projection rules as their original website save.
        reapply_splits(connection, FIXED_NOW)
        return {
            **previous,
            "watches": import_watches(connection, backup),
            "corrections": import_corrections(connection, backup),
        }
    rows, report = prepare(backup)
    write_rows(connection, rows, table_rewards=False)
    import_reviews(connection, backup)
    reapply_splits(connection, FIXED_NOW)
    report["corrections"] = import_corrections(connection, backup)
    report["watches"] = import_watches(connection, backup)
    connection.execute(
        m.import_batches.update()
        .where(m.import_batches.c.sha256 == backup.sha256)
        .values(report=report)
    )
    return report


def answer_evidence(connection, activity_id):
    """Return current official evidence only for eligible activities."""
    query = (
        select(
            m.activity_blocks.c.source_id,
            m.original_blocks.c.text,
            m.original_blocks.c.structure,
        )
        .select_from(
            m.activities.join(
                m.activity_versions,
                (m.activities.c.id == m.activity_versions.c.activity_id)
                & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id)
                & (
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint
                )
                & (
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint
                ),
            )
            .join(
                m.activity_blocks,
                m.activity_versions.c.id == m.activity_blocks.c.activity_version_id,
            )
            .join(
                m.original_blocks,
                m.original_blocks.c.id == m.activity_blocks.c.block_id,
            )
        )
        .where(
            m.activities.c.id == activity_id, m.activities.c.needs_reanalysis.is_(False)
        )
    )
    return list(connection.execute(query).mappings())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--database", required=True, choices=["maple_py", "maple_test"])
    parser.add_argument(
        "--schema", help="Existing isolated py_test_<UUID hex> schema (maple_test only)"
    )
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        import re

        if args.database == "maple_test" and (
            not args.schema or not re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema)
        ):
            raise ValueError("maple_test imports require an existing private --schema")
        if args.database == "maple_py" and args.schema:
            raise ValueError("Development imports use the default maple_py schema")
        if args.report and args.report.resolve() == args.backup.resolve():
            raise ValueError("The report must not overwrite its input backup")
        backup = Backup.read(args.backup)
        settings = Settings()
        secret = (
            settings.maple_py_database_url
            if args.database == "maple_py"
            else settings.maple_test_database_url
        )
        if secret is None:
            raise ValueError(f"Configure the connection for {args.database}")
        database = create_database(postgres_url(secret, args.database))
        try:
            with database.engine.begin() as connection:
                if args.schema:
                    connection = connection.execution_options(
                        schema_translate_map={None: args.schema}
                    )
                report = import_backup(connection, backup)
        finally:
            database.close()
        output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.report:
            args.report.write_text(output, encoding="utf-8")
        print(output)
        return 0
    except (ValueError, OSError) as error:
        parser.exit(2, f"Import rejected: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
