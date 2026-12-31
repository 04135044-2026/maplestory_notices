"""Recalculate saved v2 periods offline; dry-run unless --apply is explicit."""

import argparse
import json
import os
from pathlib import Path

import sqlalchemy as sa

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.manual_splits import combine
from app.notice_jobs import write_lock
from app.period_reference import reference_date
from app.periods import timeline
from app.row_builder import append_periods
from app.rule_upgrade import notice_state
from app.split_projection import current_rows


def reconcile_periods(before, rows, aid):
    """Preserve saved reward scopes and identity-only historical differences."""

    def key(r):
        return r["method_id"], r["reward_id"], r["kind"]

    old, new = {key(r): dict(r) for r in before}, {key(r): r for r in rows}
    for scope in list(new.keys() - old.keys()):
        row = new[scope]
        if (
            scope[1] is not None
            and not row["source_present"]
            and row["data"] == {"source_id": None}
        ):
            del new[scope]
    if old.keys() != new.keys():
        raise ValueError(f"Period scopes changed: {aid}")
    for scope, row in new.items():
        if {k: v for k, v in row.items() if k != "id"} == {
            k: v for k, v in old[scope].items() if k != "id"
        }:
            new[scope] = old[scope]
    return old, new


def plan_activity(connection, aid):
    activity = (
        connection.execute(sa.select(m.activities).where(m.activities.c.id == aid))
        .mappings()
        .one()
    )
    nid = activity["notice_id"]
    notice, version = notice_state(connection, nid)
    result = {"activity_id": aid, "title": activity["title"], "changes": []}
    if version != "v2" or aid.startswith("agent-"):
        return {**result, "skipped": "legacy"}, []
    current = next(a for a in current_rows(connection, nid) if a["id"] == aid)
    if not current["payload"]["method_ids"]:
        return {**result, "skipped": "retired"}, []
    sid, vid = activity["snapshot_id"], current["version_id"]
    html = bytes(
        connection.scalar(
            sa.select(m.source_snapshots.c.html).where(m.source_snapshots.c.id == sid)
        )
    ).decode("utf-8")
    notice["published_date"] = connection.scalar(
        sa.select(m.notice_registry.c.published_date).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    history = (
        connection.execute(
            sa.select(m.split_versions)
            .where(m.split_versions.c.notice_id == nid)
            .order_by(m.split_versions.c.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    imported = (
        connection.execute(
            sa.select(m.imported_split_reviews).where(
                m.imported_split_reviews.c.notice_id == nid
            )
        )
        .mappings()
        .first()
    )
    selected = history or imported
    entries = selected["entries"] if selected else []
    notice["rule_version"] = version
    items = combine(notice, html, entries)
    item = next((a for a in items if a["id"] == aid), None)
    if item is None or set(current["payload"]["method_ids"]) != {
        x["id"] for x in item["methods"]
    }:
        raise ValueError(f"Current split cannot be reconstructed: {aid}")
    item.update(
        period_rule="v2",
        period_reference=reference_date(html, notice["published_date"]),
    )
    available = dict(
        connection.execute(
            sa.select(
                m.activity_blocks.c.source_id, m.activity_blocks.c.block_id
            ).where(m.activity_blocks.c.activity_version_id == vid)
        ).all()
    )
    rows = []

    def put(table, row):
        rows.append(row)

    periods = {None: timeline(item)}
    for method in item["methods"]:
        periods[method["id"]] = timeline(item, method)
    for mid, value in periods.items():
        append_periods(put, aid, sid, vid, available, value, mid)
    for reward in connection.execute(
        sa.select(m.rewards).where(m.rewards.c.activity_version_id == vid)
    ).mappings():
        value = periods[reward["method_id"]]
        append_periods(
            put,
            aid,
            sid,
            vid,
            available,
            {"claim": value["claim"]},
            reward["method_id"],
            reward["id"],
        )
    before = list(
        connection.execute(
            sa.select(m.periods).where(m.periods.c.activity_version_id == vid)
        ).mappings()
    )

    old, new = reconcile_periods(before, rows, aid)
    titles = {x["id"]: x["title"] for x in item["methods"]}
    for scope, row in new.items():
        if {k: v for k, v in row.items() if k != "id"} == {
            k: v for k, v in old[scope].items() if k != "id"
        }:
            new[scope] = old[scope]
            continue
        if row != old[scope]:
            result["changes"].append(
                {
                    "method_id": scope[0],
                    "method_title": titles.get(scope[0]),
                    "reward_id": scope[1],
                    "kind": scope[2],
                    "before": old[scope],
                    "after": row,
                }
            )
    return result, list(new.values())


def apply_activity(connection, aid, *, read_only=False):
    if read_only:
        raise PermissionError("Period writes are disabled in read-only mode")
    if connection.engine.url.database not in {"maple_test", "maple_py"}:
        raise ValueError("Unsupported database")
    # The savepoint rolls back the whole activity even if a caller catches errors.
    with connection.begin_nested():
        write_lock(connection)
        result, rows = plan_activity(connection, aid)
        if result["changes"]:
            vid = rows[0]["activity_version_id"]
            connection.execute(
                m.periods.delete().where(m.periods.c.activity_version_id == vid)
            )
            connection.execute(m.periods.insert(), rows)
        from app.routine_store import refresh

        refresh(connection)
        return {**result, "applied": bool(result["changes"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--activity-id", action="append")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    settings = Settings()
    url = getattr(settings, args.database + "_database_url")
    if url is None:
        raise ValueError("Configure the selected database URL")
    db = create_database(postgres_url(url, args.database))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with db.engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            ids = (
                args.activity_id
                or connection.scalars(
                    sa.select(m.activities.c.id).order_by(m.activities.c.catalog_order)
                ).all()
            )
        for aid in ids:
            with db.engine.begin() as connection:
                if args.apply:
                    result = apply_activity(
                        connection,
                        aid,
                        read_only=settings.maple_py_read_only
                        and args.database == "maple_py",
                    )
                else:
                    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                    result, _ = plan_activity(connection, aid)
            result["mode"] = "apply" if args.apply else "dry-run"
            with args.output.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            print(
                json.dumps(
                    {k: v for k, v in result.items() if k != "changes"}
                    | {"changed_periods": len(result["changes"])},
                    ensure_ascii=False,
                ),
                flush=True,
            )
    finally:
        db.close()


if __name__ == "__main__":
    main()
