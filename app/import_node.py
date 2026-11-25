"""Transactional, repeatable Node backup import. No subprocesses, models or network."""

import argparse
import json
from pathlib import Path

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.config import Settings, postgres_url
from app.corrections import refresh_corrections
from app.db import create_database
from app.node_backup.backup import Backup
from app.node_backup.prepare import IMPORT_REVISION, prepare


def import_watches(connection, backup):
    """Replay user records independently of the source-import fast path."""
    from app.watch import current_targets

    incoming = backup.json("watches.json", {})
    targets = current_targets(connection) if incoming else {}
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
    previous = connection.execute(
        select(m.import_batches.c.report).where(
            m.import_batches.c.sha256 == backup.sha256
        )
    ).scalar_one_or_none()
    if previous is not None and previous.get("import_revision", 1) >= IMPORT_REVISION:
        return {
            **previous,
            "watches": import_watches(connection, backup),
        }
    rows, report = prepare(backup)
    mutable = {"notices", "activities", "methods", "import_batches"}
    for table in m.metadata.sorted_tables:
        values = list(rows[table.name].values())
        for start in range(0, len(values), 100):
            statement = insert(table).values(values[start : start + 100])
            if table.name in mutable:
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        c.name: statement.excluded[c.name]
                        for c in table.columns
                        if not c.primary_key
                    },
                )
            elif table.name == "periods":
                # Stable period IDs let older imports regain lost source presence.
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        "source_present": statement.excluded.source_present,
                        "search_context": statement.excluded.search_context,
                    },
                )
            elif table.name == "activity_versions":
                # Historical payloads are immutable except for missing display metadata.
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        "note_context": func.coalesce(
                            table.c.note_context, statement.excluded.note_context
                        ),
                        "watch_context": func.coalesce(
                            table.c.watch_context, statement.excluded.watch_context
                        ),
                        "image_context": func.coalesce(
                            table.c.image_context, statement.excluded.image_context
                        ),
                        "payload": case(
                            (
                                ~table.c.payload.has_key("page_title"),
                                table.c.payload.op("||")(
                                    func.jsonb_build_object(
                                        "page_title",
                                        statement.excluded.payload["page_title"],
                                    )
                                ),
                            ),
                            else_=table.c.payload,
                        ),
                    },
                )
            elif table.name in {"image_assets", "image_records"}:
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        c.name: func.coalesce(
                            table.c[c.name], statement.excluded[c.name]
                        )
                        for c in table.columns
                        if not c.primary_key and c.name != "content"
                    },
                )
            elif table.name == "rewards":
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={"search_context": statement.excluded.search_context},
                )
            else:
                statement = statement.on_conflict_do_nothing()
            connection.execute(statement)
    for activity in rows["activities"].values():
        refresh_corrections(
            connection,
            activity["id"],
            activity["source_fingerprint"],
            activity["result_fingerprint"],
        )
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
