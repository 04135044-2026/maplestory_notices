"""Transactional terminology, isolated migrations and source import protection."""

from datetime import timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError
from test_summary_apply import HTML, reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.periods import FIXED_NOW
from app.row_writer import write_rows
from app.search_terms import reward_matches
from app.term_defaults import BUILTIN_TERMS
from app.term_store import (
    delete_term,
    load_terms,
    save_alias,
    save_category_term,
    set_enabled,
)
from maintenance.cleanup_issue45_fake_calls import snapshot


def test_migration_seed_downgrade_and_no_other_table_changes(summary_db):
    conn, _, config, schema = summary_db
    command.downgrade(config, "0021_notice_alerts")
    before = snapshot(conn, schema)
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(conn, "before_cursor_execute", record)
    try:
        assert len(load_terms(conn).aliases) == 14  # No auto-seeding old databases.
        assert len(statements) == 1 and statements[0].startswith("SELECT")
    finally:
        sa.event.remove(conn, "before_cursor_execute", record)
    command.upgrade(config, "0022_search_terms")
    after = snapshot(conn, schema)
    assert {k: after[k] for k in before if k != "alembic_version"} == {
        k: v for k, v in before.items() if k != "alembic_version"
    }
    rows = conn.execute(sa.select(m.search_aliases)).mappings().all()
    assert {
        (r["term"], tuple(r["also_find"]), tuple(r["exclude_terms"])) for r in rows
    } == set(BUILTIN_TERMS)
    assert all(
        r["builtin"] and r["enabled"] and r["created_at"] == r["updated_at"]
        for r in rows
    )
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.search_category_terms))
        == 0
    )
    assert (
        conn.scalar(sa.text(f'SELECT version_num FROM "{schema}".alembic_version'))
        == "0022_search_terms"
    )
    command.downgrade(config, "0021_notice_alerts")
    assert snapshot(conn, schema) == before


def test_edits_flags_normalized_uniqueness_and_immediate_disable(summary_db):
    conn, *_ = summary_db
    row = (
        conn.execute(
            sa.select(m.search_aliases).where(m.search_aliases.c.term == "285水")
        )
        .mappings()
        .one()
    )
    later = FIXED_NOW + timedelta(days=1)
    save_alias(
        conn,
        "２８５ 水",
        " 真祕藥、真秘藥、別的藥 ",
        "其他、其他",
        ident=row["id"],
        now=later,
    )
    saved = (
        conn.execute(
            sa.select(m.search_aliases).where(m.search_aliases.c.id == row["id"])
        )
        .mappings()
        .one()
    )
    assert saved["also_find"] == ["真祕藥", "別的藥"] and saved["exclude_terms"] == [
        "其他"
    ]
    assert (
        saved["builtin"]
        and saved["created_at"] == row["created_at"]
        and saved["updated_at"] == later
    )
    assert reward_matches({"name": "真秘藥"}, "285水", terms=load_terms(conn))
    with pytest.raises(ValueError, match="已存在"):
        save_alias(conn, "285水(期限)", ["藥"], now=later)
    set_enabled(conn, "alias", row["id"], False, now=later)
    assert not reward_matches({"name": "真秘藥"}, "285水", terms=load_terms(conn))
    save_alias(conn, "285水", ["新藥"], ident=row["id"], now=later)
    assert "285水" not in load_terms(conn).aliases  # Editing preserves disabled state.
    set_enabled(conn, "alias", row["id"], True, now=later)
    assert load_terms(conn).aliases["285水"]["also_find"] == ["新藥"]
    for kind in ("alias", "category"):
        with pytest.raises(ValueError, match="不能刪除"):
            delete_term(conn, kind, row["id"])
    custom = save_alias(conn, "梅林", ["梅琳"], now=later)
    assert not conn.scalar(
        sa.select(m.search_aliases.c.builtin).where(m.search_aliases.c.id == custom)
    )
    set_enabled(conn, "alias", custom, False, now=later)
    assert not load_terms(conn).matched_aliases("梅林機器人")


@pytest.mark.parametrize(
    "term,also,excluded",
    [
        ("（期限）", ["藥"], []),
        (" ", ["藥"], []),
        ("詞", [], []),
        ("詞", ["(空)"], []),
        ("詞", ["藥"], [""]),
        ("詞", None, []),
    ],
)
def test_invalid_alias_input_writes_nothing(summary_db, term, also, excluded):
    conn, *_ = summary_db
    with pytest.raises(ValueError):
        save_alias(conn, term, also, excluded, now=FIXED_NOW)
    assert len(load_terms(conn).aliases) == 14


def test_category_validation_and_database_constraints(summary_db):
    conn, *_ = summary_db
    ident = save_category_term(conn, "壁 爐", "家具", now=FIXED_NOW)
    with pytest.raises(ValueError, match="已存在"):
        save_category_term(conn, "壁爐（7日）", "家具", now=FIXED_NOW)
    with pytest.raises(ValueError, match="現有外觀類別"):
        save_category_term(conn, "床", "成長與強化", now=FIXED_NOW)
    for table, values in [
        (m.search_aliases, {"also_find": []}),
        (m.search_category_terms, {"category": "invalid"}),
    ]:
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(table.update().values(**values))
    set_enabled(conn, "category", ident, False, now=FIXED_NOW)
    assert not load_terms(conn).categories


def test_source_import_cannot_replace_terminology(summary_db):
    conn, _, _, schema = summary_db
    save_alias(conn, "梅林", ["梅琳"], now=FIXED_NOW)
    save_category_term(conn, "壁爐", "家具", now=FIXED_NOW)
    before = snapshot(conn, schema)
    reimport(conn, HTML)
    after = snapshot(conn, schema)
    for name in ("search_aliases", "search_category_terms"):
        assert before[name] == after[name]
        with pytest.raises(ValueError, match="Source row writes"):
            write_rows(conn, {name: {"fake": {"id": "fake"}}})
