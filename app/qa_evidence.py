"""Current official blocks for activity or method question contexts."""

import sqlalchemy as sa

from app import models as m


def evidence(connection, *, activity_id=None, methods=None, whole_activities=False):
    current = sa.and_(
        m.activities.c.id == m.activity_versions.c.activity_id,
        m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
        m.activities.c.source_fingerprint == m.activity_versions.c.source_fingerprint,
        m.activities.c.result_fingerprint == m.activity_versions.c.result_fingerprint,
    )
    activities = (
        connection.execute(
            sa.select(
                m.activities,
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.note_context,
                m.activity_versions.c.payload,
            ).join(m.activity_versions, current)
        )
        .mappings()
        .all()
    )
    catalog = {r["id"]: dict(r) for r in activities}
    titles = dict(
        connection.execute(sa.select(m.methods.c.id, m.methods.c.title)).all()
    )
    selected = (
        methods
        if methods is not None
        else [{"activity_id": activity_id, "method_id": None}]
    )
    blocks = (
        connection.execute(
            sa.select(
                m.activity_blocks.c.activity_id,
                m.activity_blocks.c.activity_version_id,
                m.original_blocks,
            ).select_from(
                m.activity_blocks.join(
                    m.original_blocks,
                    m.activity_blocks.c.block_id == m.original_blocks.c.id,
                )
            )
        )
        .mappings()
        .all()
    )
    links = connection.execute(sa.select(m.method_blocks)).mappings().all()
    from app.image_evidence import live

    images = live(connection)
    result = []
    for target in selected:
        aid, mid = target["activity_id"], target["method_id"]
        activity = catalog.get(aid)
        if activity is None or (
            mid is not None and mid not in activity["payload"].get("method_ids", [])
        ):
            continue
        # No summary or agent fallback text is ever promoted to official evidence.
        if activity["needs_reanalysis"]:
            continue
        allowed = {
            r["source_id"]
            for r in links
            if r["activity_id"] == aid
            and r["method_id"] == mid
            and r["activity_version_id"] == activity["version_id"]
            and r["role"] in {"own", "shared"}
        }
        values = [
            r
            for r in blocks
            if r["activity_id"] == aid
            and r["activity_version_id"] == activity["version_id"]
            and (
                activity_id is not None or whole_activities or r["source_id"] in allowed
            )
        ]
        order = (activity["note_context"] or {}).get("source_order", [])
        values.sort(
            key=lambda r: (
                order.index(r["source_id"]) if r["source_id"] in order else len(order),
                r["id"],
            )
        )
        result.append(
            {
                "activity_id": aid,
                "method_id": mid,
                "activity_name": activity["title"],
                "method_name": titles.get(mid),
                "blocks": [
                    {k: r[k] for k in ("id", "source_id", "text")} for r in values
                ]
                + [
                    {
                        k: image[k]
                        for k in ("id", "source_id", "text", "image_reference")
                    }
                    for image in images
                    if image["activity_id"] == aid
                    and (
                        activity_id is not None
                        or whole_activities
                        or not image["methods"]
                        or mid in image["methods"]
                    )
                ],
            }
        )
    add_times(connection, result)
    return result


def add_times(connection, contexts):
    from app.periods import _current_period_query, _restore_timelines, period_text
    from app.recurrence_store import evidence_query, load

    ids = {c["activity_id"] for c in contexts}
    if not ids:
        return
    query = _current_period_query().where(
        m.periods.c.activity_id.in_(ids), m.periods.c.kind == "participation"
    )
    rows = connection.execute(evidence_query(query, connection)).mappings().all()
    timelines = load(connection, _restore_timelines(rows), rows=rows)
    for context in contexts:
        aid, mid = context["activity_id"], context["method_id"]
        period = timelines.get((aid, mid), {}).get("participation", {})
        if "confirmed_time" not in period:
            continue
        text = (
            "目前採用的參加時間：" + period_text(period) + "\n" + period["time_source"]
        )
        context["blocks"].insert(
            0,
            {
                "id": f"time-{aid}-{mid or 'activity'}",
                "source_id": "participation",
                "text": text,
                "time_reference": {
                    "text": text,
                    "url": period.get("routine_url"),
                    "source": period["confirmed_time"],
                },
            },
        )
