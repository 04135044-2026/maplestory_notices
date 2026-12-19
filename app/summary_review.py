"""Explicit review decisions and activity-scoped application transactions."""

import logging

import sqlalchemy as sa

from app import models as m
from app.error_redaction import redact_error_message
from app.notice_jobs import write_lock
from app.summary_apply import apply_activity
from app.summary_jobs import require_writable


def reject(connection, draft_id, *, read_only=False):
    require_writable(read_only)
    write_lock(connection)
    connection.execute(
        m.summary_drafts.update()
        .where(m.summary_drafts.c.id == draft_id, m.summary_drafts.c.status == "ready")
        .values(status="rejected")
    )


def apply_selected(connection, draft_ids, now, *, read_only=False):
    require_writable(read_only)
    write_lock(connection)
    ids = set(draft_ids)
    drafts = list(
        connection.execute(
            sa.select(m.summary_drafts).where(m.summary_drafts.c.id.in_(ids))
        ).mappings()
    )
    if len(drafts) != len(ids) or any(d["status"] != "ready" for d in drafts):
        raise ValueError("請重新整理，選取的草稿已變更。")
    groups = {}
    for draft in drafts:
        groups.setdefault(draft["record"]["activity_id"], []).append(draft)
    results = []
    for aid, selected in groups.items():
        activity_results = []
        try:
            with connection.begin_nested():
                plans = apply_activity(
                    connection, aid, [d["record"] for d in selected], now
                )
                for draft, plan in zip(selected, plans, strict=True):
                    if plan["applied"]:
                        connection.execute(
                            m.summary_drafts.update()
                            .where(m.summary_drafts.c.id == draft["id"])
                            .values(status="applied")
                        )
                    activity_results.append(
                        result_row(draft, plan["applied"], plan["skip_reason"])
                    )
        except Exception as error:
            logging.getLogger(__name__).error(
                "Summary activity %s application failed: %s",
                aid,
                redact_error_message(error),
            )
            activity_results = [result_row(d, False, "failed") for d in selected]
        results.extend(activity_results)
    return results


def result_row(draft, applied, reason):
    context = draft["context"]
    return {
        "draft_id": draft["id"],
        "method_id": draft["method_id"],
        "activity_id": context["activity_id"],
        "activity_name": context["activity_name"],
        "method_name": context["method_name"],
        "applied": applied,
        "reason": reason,
    }
