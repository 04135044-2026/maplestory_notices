"""Offline reward-table backfill: read-only by default, explicit --apply only."""

import argparse
import json
import os
from pathlib import Path

import sqlalchemy as sa

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.notice_jobs import write_lock
from app.reward_table_rows import enrich_rows
from app.row_writer import write_rows


def current_source_rows(connection):
    current = m.activity_versions.join(
        m.activities,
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
    versions = list(
        connection.execute(
            sa.select(m.activity_versions).select_from(current)
        ).mappings()
    )
    vids, sids = [r["id"] for r in versions], [r["snapshot_id"] for r in versions]
    rows = {name: {} for name in m.metadata.tables}

    def put(name, values):
        table = m.metadata.tables[name]
        rows[name] = {
            tuple(r[c.name] for c in table.primary_key.columns): dict(r) for r in values
        }

    put("activity_versions", versions)
    for name in ("activity_blocks", "method_blocks", "rewards", "periods"):
        table = m.metadata.tables[name]
        put(
            name,
            connection.execute(
                sa.select(table).where(table.c.activity_version_id.in_(vids))
            ).mappings(),
        )
    for name in ("source_snapshots", "original_blocks"):
        table = m.metadata.tables[name]
        key = table.c.id if name == "source_snapshots" else table.c.snapshot_id
        put(name, connection.execute(sa.select(table).where(key.in_(sids))).mappings())
    return rows


def plan(connection):
    before = current_source_rows(connection)
    after, report = enrich_rows(connection, before)
    additions = {
        key: row
        for key, row in after["rewards"].items()
        if key not in before["rewards"]
    }
    titles = dict(
        connection.execute(sa.select(m.activities.c.id, m.activities.c.title)).all()
    )
    names = {}
    for row in [*before["rewards"].values(), *additions.values()]:
        entry = names.setdefault(
            row["name"],
            {
                "name": row["name"],
                "old_categories": set(),
                "activities": set(),
                "headers": set(),
                "origins": set(),
            },
        )
        if row["category"]:
            entry["old_categories"].add(row["category"])
        entry["activities"].add(titles[row["activity_id"]])
        entry["headers"].add(row["group_name"] or "")
        for table in report["methods"]:
            if (
                table["method_id"] == row["method_id"]
                and table["source_id"] == row["source_id"]
            ):
                entry["headers"].add(" | ".join(table["headings"]))
        entry["origins"].add(
            "table" if (row["search_context"] or {}).get("table_rule") else "existing"
        )
    for entry in names.values():
        for field in ("old_categories", "activities", "headers", "origins"):
            entry[field] = sorted(entry[field])
    report.update(
        new_rewards=len(additions),
        candidates=sorted(names.values(), key=lambda r: r["name"]),
    )
    return report, before, after, additions


def backfill(connection, *, apply=False):
    if apply:
        write_lock(connection)
    report, before, after, additions = plan(connection)
    if apply and additions:
        rows = {name: {} for name in m.metadata.tables}
        rows["rewards"] = additions
        ids = {r["id"] for r in additions.values()}
        rows["periods"] = {
            key: r for key, r in after["periods"].items() if r["reward_id"] in ids
        }
        write_rows(connection, rows, table_rewards=False)
        for key, version in after["activity_versions"].items():
            if (
                version["watch_context"]
                != before["activity_versions"][key]["watch_context"]
            ):
                connection.execute(
                    m.activity_versions.update()
                    .where(m.activity_versions.c.id == version["id"])
                    .values(watch_context=version["watch_context"])
                )
    return {**report, "applied": apply}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--schema")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.schema:
        import re

        if args.database != "maple_test" or not re.fullmatch(
            r"py_test_[0-9a-f]{32}", args.schema
        ):
            parser.error("Private schemas are restricted to maple_test")
    settings = Settings()
    url = getattr(settings, args.database + "_database_url")
    if url is None:
        raise ValueError("Configure the selected database")
    if args.apply and args.database == "maple_py" and settings.maple_py_read_only:
        raise ValueError("The website is read-only")
    database = create_database(postgres_url(url, args.database))
    args.output.mkdir(parents=True, exist_ok=True)
    try:
        with database.engine.begin() as connection:
            if args.schema:
                connection = connection.execution_options(
                    schema_translate_map={None: args.schema}
                )
            if not args.apply:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            result = backfill(connection, apply=args.apply)
            # Persist the report before commit so a failed commit is visible.
            for name, content in (
                ("report.json", {k: v for k, v in result.items() if k != "candidates"}),
                ("candidates.json", result["candidates"]),
            ):
                with (args.output / name).open("w", encoding="utf-8") as stream:
                    json.dump(content, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
        print(
            json.dumps(
                {
                    "new_rewards": result["new_rewards"],
                    "candidates": len(result["candidates"]),
                    "shared_tables": len(result["shared"]),
                    "applied": result["applied"],
                }
            )
        )
    finally:
        database.close()


if __name__ == "__main__":
    main()
