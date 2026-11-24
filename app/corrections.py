"""Manual values overlay immutable facts and become reviewable when inputs change."""

from sqlalchemy import select, update

from app.models import activities, manual_corrections


def refresh_corrections(
    connection, activity_id, source_fingerprint, result_fingerprint
):
    changed = (manual_corrections.c.source_baseline != source_fingerprint) | (
        manual_corrections.c.result_baseline != result_fingerprint
    )
    connection.execute(
        update(manual_corrections)
        .where(manual_corrections.c.activity_id == activity_id, changed)
        .values(needs_review=True)
    )


def overlay(connection, activity_id, method_id, automatic):
    """Read overlays and persist needs_review flags in the caller's transaction."""
    current = (
        connection.execute(select(activities).where(activities.c.id == activity_id))
        .mappings()
        .one()
    )
    refresh_corrections(
        connection,
        activity_id,
        current["source_fingerprint"],
        current["result_fingerprint"],
    )
    corrections = connection.execute(
        select(manual_corrections).where(
            manual_corrections.c.activity_id == activity_id,
            manual_corrections.c.method_id == method_id,
        )
    ).mappings()
    return compare_corrections(automatic, corrections, current)


def compare_corrections(automatic, corrections, current):
    """Project manual fields and compare baselines without database access."""
    result = dict(automatic)
    for correction in corrections:
        result[correction["field"]] = {
            "text": correction["text"],
            "manual": True,
            "needs_review": correction["needs_review"]
            or correction["source_baseline"] != current["source_fingerprint"]
            or correction["result_baseline"] != current["result_fingerprint"],
        }
    return result
