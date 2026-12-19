"""Read current v2 method evidence without summaries or personal corrections."""

from copy import deepcopy

import sqlalchemy as sa

from app import models as m
from app.notice_rules import effective_rule
from app.summary_content import fingerprint, prepare_input
from app.summary_store import available, current_summaries
from app.summary_tables import model_block_text


def contexts_from_rows(notices, activities, versions, methods, links, blocks):
    """Use semantic source IDs so unrelated snapshot changes do not invalidate text."""
    notices = {r["id"]: r for r in notices}
    blocks = {(r["snapshot_id"], r["source_id"]): r for r in blocks}
    methods = {r["id"]: r for r in methods}
    versions = {r["id"]: r for r in versions}
    result = []
    for activity in activities:
        if activity["id"].startswith("agent-"):
            continue
        version = next(
            (
                v
                for v in versions.values()
                if v["activity_id"] == activity["id"]
                and all(
                    v[k] == activity[k]
                    for k in ("snapshot_id", "source_fingerprint", "result_fingerprint")
                )
            ),
            None,
        )
        if version is None or activity["needs_reanalysis"]:
            continue
        order = (version["note_context"] or {}).get("source_order", [])
        for mid in version["payload"].get("method_ids", []):
            selected = [
                r
                for r in links
                if r["method_id"] == mid
                and r["activity_version_id"] == version["id"]
                and r["role"] in {"own", "shared"}
            ]
            selected.sort(
                key=lambda r: (
                    order.index(r["source_id"])
                    if r["source_id"] in order
                    else len(order),
                    r["source_id"],
                )
            )
            source = []
            for link in selected:
                block = blocks[(link["snapshot_id"], link["source_id"])]
                structure = block["structure"] or {}
                source.append(
                    {
                        "id": link["source_id"],
                        "text": model_block_text(block),
                        "kind": block["kind"],
                        "images": structure.get("images", []),
                        "image": structure.get("image"),
                        "original_structure": deepcopy(structure),
                        "original_text": block["text"],
                    }
                )
            result.append(
                {
                    "notice_id": activity["notice_id"],
                    "notice_title": notices[activity["notice_id"]]["title"],
                    "activity_id": activity["id"],
                    "activity_name": activity["title"],
                    "method_id": mid,
                    "method_name": methods[mid]["title"],
                    "activity_version_id": version["id"],
                    "snapshot_id": activity["snapshot_id"],
                    "rule_version": "v2",
                    "blocks": source,
                    "own_source_ids": [
                        r["source_id"] for r in selected if r["role"] == "own"
                    ],
                }
            )
    for context in result:
        roles = {
            r["source_id"]: r["role"]
            for r in links
            if r["method_id"] == context["method_id"]
            and r["activity_version_id"] == context["activity_version_id"]
        }
        sent = prepare_input(context)["input"]["blocks"]
        context["split_hash"] = fingerprint(
            [
                context["activity_id"],
                context["method_id"],
                [(roles[b["id"]], b["text"]) for b in sent],
            ]
        )
    return sorted(
        result, key=lambda c: (c["notice_id"], c["activity_id"], c["method_id"])
    )


def load_contexts(connection, notice_ids):
    ids = list(dict.fromkeys(notice_ids))
    notices = (
        connection.execute(
            sa.select(m.notices, effective_rule().label("rule_version"))
            .where(m.notices.c.id.in_(ids))
            .select_from(
                m.notices.outerjoin(
                    m.notice_rule_versions,
                    m.notices.c.id == m.notice_rule_versions.c.notice_id,
                )
            )
        )
        .mappings()
        .all()
    )
    if set(ids) != {r["id"] for r in notices} or any(
        r["rule_version"] != "v2" for r in notices
    ):
        raise ValueError("Every selected notice must exist and use v2")
    activities = (
        connection.execute(
            sa.select(m.activities).where(m.activities.c.notice_id.in_(ids))
        )
        .mappings()
        .all()
    )
    aids = [r["id"] for r in activities]
    versions = (
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id.in_(aids)
            )
        )
        .mappings()
        .all()
    )
    methods = (
        connection.execute(
            sa.select(m.methods).where(m.methods.c.activity_id.in_(aids))
        )
        .mappings()
        .all()
    )
    links = (
        connection.execute(
            sa.select(m.method_blocks).where(m.method_blocks.c.activity_id.in_(aids))
        )
        .mappings()
        .all()
    )
    sids = {r["snapshot_id"] for r in activities}
    blocks = (
        connection.execute(
            sa.select(m.original_blocks).where(
                m.original_blocks.c.snapshot_id.in_(sids)
            )
        )
        .mappings()
        .all()
    )
    contexts = contexts_from_rows(notices, activities, versions, methods, links, blocks)
    ready = available(connection)
    summaries = current_summaries(connection, contexts, summary_table_available=ready)
    counts_query = sa.select(
        m.facts.c.method_id,
        m.facts.c.activity_version_id,
        sa.func.count().label("total"),
    ).where(m.facts.c.activity_id.in_(aids))
    if ready:
        counts_query = counts_query.where(
            m.facts.c.run_id.not_in(sa.select(m.method_summaries.c.run_id))
        )
    counts = {
        (r.method_id, r.activity_version_id): r.total
        for r in connection.execute(
            counts_query.group_by(m.facts.c.method_id, m.facts.c.activity_version_id)
        )
    }
    for context in contexts:
        summary = summaries.get(context["method_id"])
        count = (
            len(summary["facts"])
            if summary
            else counts.get((context["method_id"], context["activity_version_id"]), 0)
        )
        context["summary_fact_count"] = count
        context["has_summary"] = summary is not None or bool(count)
    return contexts


def select_methods(contexts, method_ids=(), exclude_method_ids=()):
    """Validate method scope before filtering; never silently ignore an ID."""
    included, excluded = set(method_ids), set(exclude_method_ids)
    known = {c["method_id"] for c in contexts}
    unknown = (included | excluded) - known
    if unknown:
        raise ValueError(
            "Method IDs are not current methods of selected notices: "
            + ", ".join(sorted(unknown))
        )
    return [
        c
        for c in contexts
        if (not included or c["method_id"] in included)
        and c["method_id"] not in excluded
    ]
