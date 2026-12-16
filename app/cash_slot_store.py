"""Request-local slot snapshots and append-only manual overrides."""

from datetime import UTC, datetime

import sqlalchemy as sa

from app import models as m
from app.cash_slot_schema import SLOTS
from app.cash_slots import match_slot, name_index
from app.notice_jobs import write_lock
from app.search_terms import normalize_name

MANUAL_SLOTS = (*SLOTS, "套組")


def available(connection, table="cash_slot_corrections"):
    if connection is None:
        return False
    schema = (
        connection.get_execution_options().get("schema_translate_map", {}).get(None)
    )
    return sa.inspect(connection).has_table(table, schema=schema)


def snapshot(connection):
    index, corrections = {}, {}
    if available(connection, "cash_slot_names"):
        index = name_index(connection.execute(sa.select(m.cash_slot_names)).mappings())
    if available(connection):
        for row in connection.execute(
            sa.select(m.cash_slot_corrections).order_by(
                m.cash_slot_corrections.c.version
            )
        ).mappings():
            corrections[row["normalized_name"]] = dict(row)
    return index, corrections


def resolve_slot(name, index, corrections):
    manual = corrections.get(normalize_name(name))
    if manual and not manual["cleared"]:
        return dict(slot=manual["slot"], method="manual")
    return match_slot(name, index)


def save_slot(connection, name, slot=None, *, cleared=False, restore=None, now=None):
    write_lock(connection)
    key = normalize_name(name)
    table = m.cash_slot_corrections
    if not key or type(cleared) is not bool:
        raise ValueError("請選擇有效的部位。")
    if restore is not None:
        old = (
            connection.execute(
                sa.select(table).where(
                    table.c.normalized_name == key, table.c.version == restore
                )
            )
            .mappings()
            .first()
        )
        if old is None:
            raise ValueError("找不到這個部位版本。")
        slot, cleared = old["slot"], old["cleared"]
    if not cleared and slot not in MANUAL_SLOTS:
        raise ValueError("請選擇有效的部位。")
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("Slot correction requires a timezone-aware clock")
    version = (
        connection.scalar(
            sa.select(sa.func.max(table.c.version)).where(
                table.c.normalized_name == key
            )
        )
        or 0
    ) + 1
    connection.execute(
        table.insert().values(
            normalized_name=key,
            version=version,
            slot=None if cleared else slot,
            cleared=cleared,
            created_at=now,
        )
    )
    return version
