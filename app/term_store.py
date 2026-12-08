"""Small, request-scoped terminology snapshots and validated caller-owned writes."""

from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.search_terms import APPEARANCE, WHITESPACE_TABLE, SearchTerms, normalize_name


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
    if category not in APPEARANCE.pattern.split("|"):
        raise ValueError("請選擇現有外觀類別。")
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
