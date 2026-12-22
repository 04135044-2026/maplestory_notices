"""Explicit, backed up recurrence rollout. Never run during implementation."""

import argparse
import json
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app import models as m
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.period_recalculate import apply_activity
from app.periods import TAIPEI
from app.recurrence_store import save
from app.reward_class_rollout import backup, rows_sha


def inventory(conn, tables):
    return {
        t.name: rows_sha(conn.execute(sa.select(t)).mappings().all()) for t in tables
    }


def apply(conn, activity_id, anchor, *, now):
    """One transaction; official evidence, corrections and identities must survive."""
    from app.notice_jobs import write_lock

    write_lock(conn)
    stable = [
        t
        for t in m.metadata.sorted_tables
        if t not in (m.periods, m.recurrence_anchors)
    ]
    before = inventory(conn, stable)
    period_count = conn.scalar(sa.select(sa.func.count()).select_from(m.periods))
    changes = [
        apply_activity(conn, aid)
        for aid in conn.scalars(
            sa.select(m.activities.c.id).order_by(m.activities.c.id)
        ).all()
    ]
    version = save(conn, activity_id, anchor, now=now)
    if inventory(conn, stable) != before or period_count != conn.scalar(
        sa.select(sa.func.count()).select_from(m.periods)
    ):
        raise ValueError("Unrelated data or period scopes changed; roll back")
    return {
        "activity_id": activity_id,
        "anchor_version": version,
        "changes": changes,
        "stable_tables": before,
        "period_count": period_count,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--activity-id")
    parser.add_argument("--anchor", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.apply or not args.activity_id or not args.anchor:
        raise ValueError("Requires explicit --apply, --activity-id and --anchor")
    settings = Settings()
    if settings.maple_py_read_only:
        raise PermissionError("Production writes are disabled")
    url = postgres_url(settings.maple_py_database_url, "maple_py")
    args.output.mkdir(parents=True, exist_ok=False)
    backup(url, None, args.output)
    config = Config(str(ROOT / "alembic.ini"))
    # Migration uses the configured maple_py URL. A verified backup precedes it.
    command.upgrade(config, "0030_recurrence_anchors")
    db = create_database(url)
    try:
        with db.engine.begin() as conn:
            anchor = json.loads(args.anchor.read_text(encoding="utf-8"))
            report = apply(conn, args.activity_id, anchor, now=datetime.now(TAIPEI))
        (args.output / "result.json").write_text(
            json.dumps(report, ensure_ascii=False, default=str, indent=2),
            encoding="utf-8",
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
