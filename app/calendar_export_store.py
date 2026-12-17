"""Per-activity export history, independent of imported content."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.calendar_export import export_record


def saved_exports(connection):
    return {
        r["activity_id"]: r
        for r in connection.execute(select(m.calendar_exports)).mappings()
    }


def record_exports(connection, activities, options, now):
    previous = saved_exports(connection)
    for activity in activities:
        row = export_record(
            activity,
            options.get(activity["activity_id"], []),
            previous.get(activity["activity_id"]),
            now,
        )
        statement = insert(m.calendar_exports).values(**row)
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=[m.calendar_exports.c.activity_id],
                set_={
                    k: row[k] for k in ("version", "reminder_versions", "exported_at")
                },
            )
        )
