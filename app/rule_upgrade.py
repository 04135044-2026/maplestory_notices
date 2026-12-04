"""Dry-run by default; explicitly upgrade eligible saved v1 notices offline."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.notice_jobs import write_lock
from app.notice_rules import record_upgrade
from app.periods import timeline
from app.row_builder import build_rows
from app.row_writer import write_rows
from app.rule_splitting import split_notice
from app.split_projection import current_rows, retired_item


def has_upgrades(connection):
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return sa.inspect(connection).has_table("notice_rule_upgrades", schema=schema)


def notice_state(connection, nid):
    notice = (
        connection.execute(sa.select(m.notices).where(m.notices.c.id == nid))
        .mappings()
        .one()
    )
    initial = (
        connection.scalar(
            sa.select(m.notice_rule_versions.c.rule_version).where(
                m.notice_rule_versions.c.notice_id == nid
            )
        )
        or "node"
    )
    upgraded = (
        connection.scalar(
            sa.select(m.notice_rule_upgrades.c.to_version).where(
                m.notice_rule_upgrades.c.notice_id == nid
            )
        )
        if has_upgrades(connection)
        else None
    )
    return dict(notice), upgraded or initial


def saved_snapshot(connection, nid):
    current = connection.scalar(
        sa.select(m.notice_registry.c.snapshot_id).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    return (
        connection.execute(
            sa.select(m.source_snapshots)
            .where(m.source_snapshots.c.notice_id == nid)
            .order_by(
                (m.source_snapshots.c.id == current).desc(),
                m.source_snapshots.c.captured_at.desc().nullslast(),
                m.source_snapshots.c.id,
            )
            .limit(1)
        )
        .mappings()
        .first()
    )


def skip_reasons(connection, nid, version, snapshot):
    reasons = []
    if version != "v1":
        reasons.append("not_v1")
    if snapshot is None:
        reasons.append("no_saved_source")
    aids = connection.scalars(
        sa.select(m.activities.c.id).where(m.activities.c.notice_id == nid)
    ).all()
    if connection.scalar(
        sa.select(sa.func.count())
        .select_from(m.split_versions)
        .where(m.split_versions.c.notice_id == nid)
    ) or connection.scalar(
        sa.select(m.imported_split_reviews.c.entries).where(
            m.imported_split_reviews.c.notice_id == nid
        )
    ):
        reasons.append("manual_split")
    if connection.scalar(
        sa.select(sa.func.count())
        .select_from(m.correction_versions)
        .where(m.correction_versions.c.activity_id.in_(aids))
    ):
        reasons.append("corrections")
    if connection.scalar(
        sa.select(sa.func.count())
        .select_from(m.facts)
        .where(m.facts.c.activity_id.in_(aids))
    ):
        reasons.append("facts")
    # Include historical watch bindings and current/imported unbound targets.
    watch_ids = set(aids)
    for context in connection.scalars(
        sa.select(m.activity_versions.c.watch_context).where(
            m.activity_versions.c.activity_id.in_(aids)
        )
    ):
        watch_ids.update(t["id"] for t in context or [])
    watch_ids.update(
        connection.scalars(
            sa.select(m.watch_sources.c.watch_id).where(
                m.watch_sources.c.activity_id.in_(aids)
            )
        ).all()
    )
    if connection.scalar(
        sa.select(sa.func.count())
        .select_from(m.watches)
        .where(m.watches.c.id.in_(watch_ids))
    ):
        reasons.append("watches")
    return reasons


def describe(items):
    return [
        {
            "id": a["id"],
            "title": a["title"],
            "methods": [
                {"id": method["id"], "title": method["title"]}
                for method in a["methods"]
            ],
        }
        for a in items
    ]


def plan_notice(connection, nid):
    notice, version = notice_state(connection, nid)
    snapshot = saved_snapshot(connection, nid)
    reasons = skip_reasons(connection, nid, version, snapshot)
    before, after = [], []
    if snapshot is not None:
        html = bytes(snapshot["html"]).decode("utf-8")
        before = split_notice(notice, html, version)
        after = split_notice(notice, html, "v2")

    def content(items):
        return [
            {
                **{
                    k: v
                    for k, v in item.items()
                    if k not in {"period_rule", "period_reference"}
                },
                "timelines": [
                    timeline(item),
                    *[timeline(item, method) for method in item["methods"]],
                ],
            }
            for item in items
        ]

    return {
        "notice_id": nid,
        "title": notice["title"],
        "from_version": version,
        "to_version": "v2",
        "eligible": not reasons,
        "skip_reasons": reasons,
        "content_changed": content(before) != content(after),
        "before": describe(before),
        "after": describe(after),
        "snapshot_id": snapshot["id"] if snapshot else None,
    }


def apply_notice(connection, nid, now, *, read_only=False):
    if read_only:
        raise PermissionError("Rule upgrade is disabled in read-only mode")
    if (
        connection.engine.url.database not in {"maple_py", "maple_test"}
        or connection.scalar(sa.text("SELECT current_database()"))
        != connection.engine.url.database
    ):
        raise ValueError(
            "Rule upgrades only accept the selected maple_py or maple_test"
        )
    with connection.begin_nested():
        write_lock(connection)
        plan = plan_notice(connection, nid)
        if not plan["eligible"]:
            return {**plan, "applied": False}
        if not has_upgrades(connection):
            raise ValueError("Apply migrations before writing rule upgrades")
        if plan["content_changed"]:
            notice, _ = notice_state(connection, nid)
            snapshot = saved_snapshot(connection, nid)
            items = split_notice(notice, bytes(snapshot["html"]).decode("utf-8"), "v2")
            old = current_rows(connection, nid)
            active = {a["id"] for a in items}
            retired = {
                a["id"]
                for a in old
                if a["id"] not in active and a["payload"]["method_ids"]
            }
            items.extend(retired_item(a, notice) for a in old if a["id"] in retired)
            for item in items:
                item["discoverySnapshot"] = snapshot["filename"]
            rows, _ = build_rows(
                notices={nid: notice},
                snapshot_data={
                    snapshot["filename"]: {
                        "notice_id": nid,
                        "html": bytes(snapshot["html"]),
                        "captured_at": snapshot["captured_at"],
                    }
                },
                items=items,
                comparison_time=now,
            )
            orders = {a["id"]: a["catalog_order"] for a in old}
            next_order = (
                connection.scalar(sa.select(sa.func.max(m.activities.c.catalog_order)))
                or 0
            ) + 1
            for row in rows["activities"].values():
                row["catalog_order"] = orders.get(row["id"], next_order)
                next_order += row["id"] not in orders
            for row in rows["activity_versions"].values():
                if row["activity_id"] in retired or not row["payload"]["method_ids"]:
                    row["watch_context"] = []
            write_rows(connection, rows)
        if record_upgrade(connection, nid, now) is None:
            raise ValueError("Rule upgrade changed while holding the write lock")
        return {**plan, "applied": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--notice-id", action="append")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    settings = Settings()
    url = getattr(settings, args.database + "_database_url")
    if url is None:
        raise ValueError("Configure the selected database URL in .env")
    db = create_database(postgres_url(url, args.database))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    failed = False
    try:
        with db.engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            ids = (
                args.notice_id
                or connection.scalars(
                    sa.select(m.notices.c.id).order_by(m.notices.c.id)
                ).all()
            )
        for nid in ids:
            try:
                with db.engine.begin() as connection:
                    if args.apply:
                        result = apply_notice(connection, nid, datetime.now(UTC))
                    else:
                        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                        result = plan_notice(connection, nid)
                result["mode"] = "apply" if args.apply else "dry-run"
            except Exception as exc:
                failed = True
                result = {
                    "notice_id": nid,
                    "error_type": type(exc).__name__,
                    "applied": False,
                    "mode": "apply" if args.apply else "dry-run",
                }
            with args.output.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            print(
                json.dumps(
                    {k: v for k, v in result.items() if k not in {"before", "after"}},
                    ensure_ascii=False,
                ),
                flush=True,
            )
    finally:
        db.close()
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
