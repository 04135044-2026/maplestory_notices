"""Small, request-scoped terminology snapshots and validated caller-owned writes."""

from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.reward_classes import FINE_CLASSES
from app.search_terms import (
    WHITESPACE_TABLE,
    SearchTerms,
    contains_terms,
    normalize_name,
)


def available(connection):
    if connection is None:
        return False
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    names = connection.execute(
        sa.text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=:schema "
            "AND table_name IN ('search_aliases','search_category_terms')"
        ),
        {"schema": schema},
    ).scalars()
    return set(names) == {"search_aliases", "search_category_terms"}


def load_terms(connection):
    if not available(connection):
        return SearchTerms()
    aliases = (
        connection.execute(
            sa.select(m.search_aliases)
            .where(m.search_aliases.c.enabled)
            .order_by(m.search_aliases.c.id)
        )
        .mappings()
        .all()
    )
    categories = (
        connection.execute(
            sa.select(m.search_category_terms)
            .where(m.search_category_terms.c.enabled)
            .order_by(m.search_category_terms.c.id)
        )
        .mappings()
        .all()
    )
    from app.reward_class_store import available as classes_available
    from app.reward_class_store import snapshot

    if classes_available(connection):
        classes, corrections = snapshot(connection)
        from app.cash_slot_store import snapshot as slot_snapshot

        slot_index, slot_corrections = slot_snapshot(connection)
        return SearchTerms(
            aliases,
            categories,
            classes=classes,
            corrections=corrections,
            slot_index=slot_index,
            slot_corrections=slot_corrections,
        )
    return SearchTerms(aliases, categories)


def _value(value):
    if not isinstance(value, str):
        raise ValueError("術語與比對詞必須是文字。")
    value = value.translate(WHITESPACE_TABLE)
    if not normalize_name(value):
        raise ValueError("正規化後不得為空白。")
    return value


def _values(values, required=False):
    if isinstance(values, str):
        values = values.split("、") if values else []
    if not isinstance(values, (list, tuple)):
        raise ValueError("比對詞必須是清單或以「、」分隔的文字。")
    result = {}
    for value in values:
        value = _value(value)
        result.setdefault(normalize_name(value), value)
    if required and not result:
        raise ValueError("也找至少需要一個值。")
    return list(result.values())


def _save(connection, table, values, ident, now):
    if now.tzinfo is None:
        raise ValueError("Terminology requires a timezone-aware clock")
    if not available(connection):
        raise ValueError("請先升級至 0022_search_terms。")
    duplicate = connection.scalar(
        sa.select(table.c.id).where(
            table.c.normalized_term == values["normalized_term"],
            table.c.id != ident if ident else sa.true(),
        )
    )
    if duplicate:
        raise ValueError("正規化後的詞已存在。")
    if ident:
        if connection.scalar(sa.select(table.c.id).where(table.c.id == ident)) is None:
            raise ValueError("找不到這筆詞。")
        connection.execute(
            table.update().where(table.c.id == ident).values(**values, updated_at=now)
        )
    else:
        ident = uuid4().hex
        connection.execute(
            table.insert().values(
                id=ident,
                **values,
                builtin=False,
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
    return ident


def save_alias(connection, term, also_find, exclude_terms=(), *, ident=None, now):
    term = _value(term)
    return _save(
        connection,
        m.search_aliases,
        {
            "term": term,
            "normalized_term": normalize_name(term),
            "also_find": _values(also_find, True),
            "exclude_terms": _values(exclude_terms),
        },
        ident,
        now,
    )


def save_category_term(connection, term, category, *, ident=None, now):
    term = _value(term)
    if category not in FINE_CLASSES:
        raise ValueError("請選擇現有獎勵細類。")
    return _save(
        connection,
        m.search_category_terms,
        {"term": term, "normalized_term": normalize_name(term), "category": category},
        ident,
        now,
    )


def set_enabled(connection, kind, ident, enabled, *, now):
    table = {"alias": m.search_aliases, "category": m.search_category_terms}.get(kind)
    if table is None or not isinstance(enabled, bool) or now.tzinfo is None:
        raise ValueError("Invalid terminology state")
    result = connection.execute(
        table.update()
        .where(table.c.id == ident)
        .values(enabled=enabled, updated_at=now)
    )
    if result.rowcount != 1:
        raise ValueError("找不到這筆詞。")


def delete_term(*args, **kwargs):
    raise ValueError("術語與類別詞只能停用，不能刪除。")


def management_view(connection):
    """Preview distinct current reward names using four SELECTs total."""
    view = {
        "terms_available": available(connection),
        "term_groups": [],
        "term_categories": FINE_CLASSES,
    }
    if not view["terms_available"]:
        return view
    rewards = (
        connection.execute(
            sa.select(m.rewards.c.name, m.rewards.c.category)
            .distinct()
            .join(
                m.activity_versions,
                m.rewards.c.activity_version_id == m.activity_versions.c.id,
            )
            .join(
                m.activities,
                sa.and_(
                    m.activities.c.id == m.rewards.c.activity_id,
                    m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint,
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint,
                ),
            )
        )
        .mappings()
        .all()
    )
    for kind, title, table in [
        ("aliases", "術語（也找）", m.search_aliases),
        ("categories", "類別詞", m.search_category_terms),
    ]:
        entries = []
        rows = connection.execute(
            sa.select(table).order_by(
                table.c.enabled.desc(),
                table.c.created_at,
                table.c.id,
            )
        ).mappings()
        for row in rows:
            also = row["also_find"] if kind == "aliases" else [row["term"]]
            excluded = row["exclude_terms"] if kind == "aliases" else []
            matches = sorted(
                {
                    r["name"]
                    for r in rewards
                    if any(
                        contains_terms(r[field] or "", also, excluded)
                        for field in (
                            ("name", "category") if kind == "aliases" else ("name",)
                        )
                    )
                }
            )
            entries.append({**row, "matches": matches})
        view["term_groups"].append({"kind": kind, "title": title, "entries": entries})
    return view
