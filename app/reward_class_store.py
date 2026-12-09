"""Request snapshots and append-only name corrections under the common lock."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.notice_jobs import write_lock
from app.reward_classes import FINE_CLASSES
from app.search_terms import normalize_name


def available(connection):
    if connection is None:
        return False
    schema = (
        connection.get_execution_options().get("schema_translate_map", {}).get(None)
    )
    return sa.inspect(connection).has_table("reward_class_models", schema=schema)


def snapshot(connection):
    model = {
        r["normalized_name"]: dict(r)
        for r in connection.execute(sa.select(m.reward_class_models)).mappings()
    }
    corrections = {}
    for row in connection.execute(
        sa.select(m.reward_class_corrections).order_by(
            m.reward_class_corrections.c.version
        )
    ).mappings():
        corrections[row["normalized_name"]] = dict(row)
    return model, corrections


def unclassified_candidates(connection):
    """Read current rewards and saved headers, excluding already classified names."""
    from app.reward_classify import candidates
    from app.reward_table_backfill import current_source_rows
    from app.reward_tables import extract_table
    from app.term_store import load_terms

    rows = current_source_rows(connection)
    terms = load_terms(connection)
    headers = {}
    for block in rows["original_blocks"].values():
        if block["kind"] == "table":
            headers[(block["snapshot_id"], block["source_id"])] = extract_table(
                block["structure"], safety=False
            )["headings"]
    names = candidates(
        [
            dict(
                name=row["name"],
                old_categories=[row["category"]] if row["category"] else [],
                headers=[
                    *([row["group_name"]] if row["group_name"] else []),
                    *headers.get((row["snapshot_id"], row["source_id"]), []),
                ],
            )
            for row in rows["rewards"].values()
        ]
    )
    return [
        r
        for r in names
        if r["id"] not in (terms.classes or {})
        and terms.classify(r["name"])["source"] == "舊規則"
    ]


def save_correction(
    connection,
    name,
    fine=None,
    *,
    not_item=False,
    cleared=False,
    restore=None,
    now=None,
):
    write_lock(connection)
    key = normalize_name(name)
    if not key or type(not_item) is not bool or type(cleared) is not bool:
        raise ValueError("Invalid reward correction")
    table = m.reward_class_corrections
    if restore is not None:
        old = (
            connection.execute(
                sa.select(table).where(
                    table.c.normalized_name == key, table.c.version == restore
                )
            )
            .mappings()
            .one()
        )
        fine, not_item, cleared = old["fine"], old["not_item"], old["cleared"]
    if not cleared and fine not in FINE_CLASSES:
        raise ValueError("Unknown reward class")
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
            fine=None if cleared else fine,
            not_item=not_item,
            cleared=cleared,
            uncertain=False,
            created_at=now or datetime.now(UTC),
        )
    )
    return version


def apply_models(connection, results, *, model, prompt_version):
    write_lock(connection)
    for result in results:
        fine = result.get("fine")
        valid = fine in FINE_CLASSES
        values = dict(
            normalized_name=normalize_name(result["name"]),
            fine=fine if valid else None,
            not_item=result.get("not_item", False) if valid else False,
            uncertain=result.get("uncertain", False) or not valid,
            model=model,
            prompt_version=prompt_version,
            created_at=datetime.now(UTC),
        )
        statement = insert(m.reward_class_models).values(**values)
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=["normalized_name"], set_=values
            )
        )
