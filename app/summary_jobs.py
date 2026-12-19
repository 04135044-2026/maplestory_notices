"""Read-only inventory and explicit durable summary job commands."""

from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.date_groups import date_groups
from app.notice_jobs import write_lock
from app.notice_rules import effective_rule
from app.periods import database_timelines
from app.summary_content import prepare_input
from app.summary_sources import load_contexts


def available(connection):
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return sa.inspect(connection).has_table("summary_jobs", schema=schema)


def inventory(connection, notice_ids=None, *, read_only=False):
    """Fixed query count regardless of notice/method count; no model or writes."""
    if read_only:
        return []
    query = (
        sa.select(m.notices.c.id)
        .select_from(
            m.notices.outerjoin(
                m.notice_rule_versions,
                m.notices.c.id == m.notice_rule_versions.c.notice_id,
            )
        )
        .where(effective_rule() == "v2")
    )
    if notice_ids is not None:
        query = query.where(m.notices.c.id.in_(notice_ids))
    ids = list(connection.scalars(query))
    contexts = load_contexts(connection, ids)
    periods = database_timelines(connection)
    old = set(
        connection.scalars(
            sa.select(m.facts.c.method_id).union(
                sa.select(m.method_summaries.c.method_id)
            )
        )
    )
    result = []
    for context in contexts:
        if context["has_summary"]:
            continue
        own = [
            {**b, "source_id": b["id"], "text": b.get("original_text", b["text"])}
            for b in context["blocks"]
            if b["id"] in context["own_source_ids"]
        ]
        dated = date_groups(
            own,
            periods.get((context["activity_id"], context["method_id"]), {}).get(
                "participation", {}
            ),
        )
        reason = (
            "not_needed"
            if dated
            else (
                "official_updated" if context["method_id"] in old else "not_generated"
            )
        )
        result.append(
            {
                **context,
                "category": reason,
                "estimated_calls": int(
                    not dated and not prepare_input(context)["no_text"]
                ),
            }
        )
    return result


def require_writable(read_only):
    if read_only:
        raise PermissionError("唯讀模式無法產生摘要。")


def context_identity(contexts):
    return sorted(context_key(c) for c in contexts)


def context_key(context):
    return (
        context["method_id"],
        context["split_hash"],
        prepare_input(context)["input_hash"],
    )


def completed(connection, job_id):
    return {
        (r["method_id"], r["record"]["split_hash"], r["record"]["input_hash"]): r
        for r in connection.execute(
            sa.select(m.summary_drafts)
            .where(
                m.summary_drafts.c.job_id == job_id,
                m.summary_drafts.c.status != "attempt",
            )
            .order_by(m.summary_drafts.c.created_at, m.summary_drafts.c.id)
        ).mappings()
    }


def submit(connection, notice_id, now, *, read_only=False):
    require_writable(read_only)
    write_lock(connection)
    active = connection.scalar(
        sa.select(m.summary_jobs.c.id).where(
            m.summary_jobs.c.notice_id == notice_id,
            m.summary_jobs.c.status.in_(["queued", "running"]),
        )
    )
    if active:
        return active
    contexts = [
        c for c in inventory(connection, [notice_id]) if c["category"] != "not_needed"
    ]
    if not contexts:
        raise ValueError("目前沒有需要產生摘要的方法。")
    # A repeated click after completion still opens the saved drafts, without cost.
    for previous in connection.execute(
        sa.select(m.summary_jobs)
        .where(m.summary_jobs.c.notice_id == notice_id)
        .order_by(m.summary_jobs.c.created_at.desc(), m.summary_jobs.c.id)
    ).mappings():
        if context_identity(previous["contexts"]) == context_identity(contexts):
            return previous["id"]
    ident = uuid4().hex
    connection.execute(
        m.summary_jobs.insert().values(
            id=ident,
            notice_id=notice_id,
            status="queued",
            contexts=contexts,
            processed=0,
            created_at=now,
            updated_at=now,
        )
    )
    return ident


def stop(connection, job_id, now, *, read_only=False):
    require_writable(read_only)
    write_lock(connection)
    connection.execute(
        m.summary_jobs.update()
        .where(
            m.summary_jobs.c.id == job_id,
            m.summary_jobs.c.status.in_(["queued", "running"]),
        )
        .values(stop_requested=True, updated_at=now)
    )


def resume(connection, job_id, now, *, read_only=False):
    require_writable(read_only)
    write_lock(connection)
    job = (
        connection.execute(
            sa.select(m.summary_jobs).where(m.summary_jobs.c.id == job_id)
        )
        .mappings()
        .one()
    )
    if job["status"] in {"queued", "running", "done"}:
        return job_id
    active = connection.scalar(
        sa.select(m.summary_jobs.c.id).where(
            m.summary_jobs.c.notice_id == job["notice_id"],
            m.summary_jobs.c.status.in_(["queued", "running"]),
        )
    )
    if active:
        return active
    contexts = [
        c
        for c in inventory(connection, [job["notice_id"]])
        if c["category"] != "not_needed"
    ]
    saved = completed(connection, job_id)
    done = sum(matches(saved.get(context_key(c)), c) for c in contexts)
    connection.execute(
        m.summary_jobs.update()
        .where(m.summary_jobs.c.id == job_id)
        .values(
            contexts=contexts,
            processed=done,
            status="queued",
            stop_requested=False,
            message="",
            updated_at=now,
        )
    )
    return job_id


def matches(draft, context):
    if draft is None:
        return False
    record = draft["record"]
    return (
        record.get("terminal")
        and record["split_hash"] == context["split_hash"]
        and record["input_hash"] == prepare_input(context)["input_hash"]
    )


def progress(connection, job_id, *, read_only=False):
    if read_only:
        return None
    job = (
        connection.execute(
            sa.select(m.summary_jobs).where(m.summary_jobs.c.id == job_id)
        )
        .mappings()
        .one_or_none()
    )
    if job is None:
        return None
    return {
        **dict(job),
        "total": len(job["contexts"]),
        "drafts": [
            dict(r)
            for r in connection.execute(
                sa.select(m.summary_drafts)
                .where(m.summary_drafts.c.job_id == job_id)
                .order_by(m.summary_drafts.c.created_at, m.summary_drafts.c.id)
            ).mappings()
        ],
    }
