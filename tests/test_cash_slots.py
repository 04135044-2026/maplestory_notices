"""WZ import isolation, exact matching and conservative fallback behavior."""

import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from xml.sax.saxutils import quoteattr

import pytest
import sqlalchemy as sa
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app.cash_slot_import import import_export, parse_export
from app.cash_slots import match_slot, name_index
from app.reward_class_rollout import rows_sha
from app.reward_class_store import apply_models, save_correction
from app.term_store import load_terms


def export(tmp_path, entries):
    path = tmp_path / "Eqp.xml"
    path.write_text(
        '<dir name="Eqp.img"><dir name="Eqp">'
        + "".join(
            f"<dir name={quoteattr(folder)}><dir name={quoteattr(ident)}>"
            f'<string name="name" value={quoteattr(name)}/></dir></dir>'
            for folder, ident, name in entries
        )
        + "</dir></dir>",
        encoding="utf-8",
    )
    return path


def test_supported_folders_accessory_prefixes_and_normalization(tmp_path):
    folders = {
        "Cap": "帽子",
        "Coat": "上衣",
        "Pants": "褲子",
        "Longcoat": "套服",
        "Shoes": "鞋子",
        "Glove": "手套",
        "Cape": "披風",
        "Weapon": "武器",
        "Shield": "盾",
    }
    entries = [
        (folder, str(2000000 + i), f"名稱{i}") for i, folder in enumerate(folders)
    ]
    entries += [
        ("Accessory", "01010001", " Ａ 臉飾 (期限) "),
        ("Accessory", "1020001", "眼飾"),
        ("Accessory", "1030001", "耳環"),
        ("Accessory", "1140001", "勳章"),
        *[
            (f, str(3000000 + i), "略過")
            for i, f in enumerate(
                ("Hair", "Face", "Ring", "PetEquip", "Android", "Taming")
            )
        ],
    ]
    rows, batch = parse_export(export(tmp_path, entries))
    assert len(rows) == 13 and len(batch) == 64
    assert {r["slot"] for r in rows} == set(folders.values()) | {
        "臉飾",
        "眼飾",
        "耳環",
        "其他飾品",
    }
    assert next(r for r in rows if r["item_id"] == "01010001") == dict(
        item_id="01010001", normalized_name="a臉飾", slot="臉飾"
    )


@pytest.mark.parametrize(
    "suffix", ("兌換券", "交換券", "選擇券", "選擇箱", "箱子", "箱")
)
def test_only_terminal_coupon_or_box_suffix_is_removed(suffix):
    index = {"星光": {"帽子"}}
    assert match_slot("星光" + suffix + "(30日)", index) == dict(
        slot="帽子", method="suffix"
    )
    assert match_slot(suffix + "星光", index)["method"] == "unknown"


def test_exact_precedence_same_slot_duplicates_and_cross_slot_ambiguity():
    index = name_index(
        [
            dict(normalized_name="星光箱", slot="武器"),
            dict(normalized_name="星光", slot="帽子"),
            dict(normalized_name="星光", slot="帽子"),
            dict(normalized_name="重名套裝", slot="帽子"),
            dict(normalized_name="重名套裝", slot="上衣"),
        ]
    )
    assert match_slot("星光箱", index) == dict(slot="武器", method="exact")
    assert match_slot("星光兌換券", index) == dict(slot="帽子", method="suffix")
    assert match_slot("重名套裝", index) == dict(slot=None, method="ambiguous")
    assert match_slot("重名套裝交換券", index)["method"] == "ambiguous"


def test_unnamed_placeholders_are_skipped_but_empty_export_is_rejected(tmp_path):
    rows, _ = parse_export(
        export(
            tmp_path,
            [
                ("Cap", "1000001", ""),
                ("Cap", "1000002", "(預留)"),
                ("Weapon", "1700001", "星光"),
            ],
        )
    )
    assert len(rows) == 1 and rows[0]["slot"] == "武器"
    with pytest.raises(ValueError, match="no supported names"):
        parse_export(export(tmp_path, [("Cap", "1000001", "")]))
    path = export(tmp_path, [("Weapon", "1700001", "星光")])
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            '<dir name="Eqp">',
            '<dir name="Eqp"><dir name="Cap"><dir name="1000000"/></dir>',
        ),
        encoding="utf-8",
    )
    assert len(parse_export(path)[0]) == 1


@pytest.mark.parametrize(
    "name", ("星光套組", "星光套裝箱", "星光服裝套交換券", "XX服裝")
)
def test_sets_follow_reference_matching(name):
    assert match_slot(name, {}) == dict(slot="套組", method="set")
    from app.search_terms import normalize_name

    assert match_slot(name, {normalize_name(name): {"套服"}})["slot"] == "套服"
    assert match_slot("內容不明箱", {}) == dict(slot=None, method="unknown")


def inventory(conn):
    return {
        t.name: rows_sha(conn.execute(sa.select(t)).mappings().all())
        for t in m.metadata.sorted_tables
        if t is not m.cash_slot_names
    }


def reference(conn):
    return (
        conn.execute(sa.select(m.cash_slot_names).order_by(m.cash_slot_names.c.item_id))
        .mappings()
        .all()
    )


def test_repeat_import_replaces_reference_only_and_keeps_classification(
    summary_db, tmp_path
):
    conn, *_ = summary_db
    cash = ["星光", "星光交換券", "月光套組", "重名", "陌生"]
    insert_rewards(conn, [*cash, "經驗道具"])
    apply_models(
        conn,
        [dict(name=n, fine="點裝") for n in cash],
        model="fixture",
        prompt_version="fixture",
    )
    save_correction(conn, "經驗道具", "經驗")
    path = export(
        tmp_path,
        [
            ("Weapon", "01701234", "星光"),
            ("Cap", "1000001", "重名"),
            ("Coat", "1040001", "重名"),
        ],
    )
    names = conn.execute(sa.select(m.rewards.c.name, m.rewards.c.category)).all()
    terms = load_terms(conn)
    before_classify = [terms.classify(n, c) for n, c in names]
    before = inventory(conn)
    now = datetime(2026, 12, 16, tzinfo=UTC)
    first = import_export(conn, path, now=now)
    content = reference(conn)
    assert import_export(conn, path, now=now + timedelta(days=1)) == first
    assert [dict(r, imported_at=now) for r in reference(conn)] == content
    assert all(r["imported_at"] == now + timedelta(days=1) for r in reference(conn))
    assert first["imported"] == 3 and first["by_slot"] == {
        "帽子": 1,
        "武器": 1,
        "上衣": 1,
    }
    assert first["matches"] == dict(exact=1, suffix=1, set=1, ambiguous=1, unknown=1)
    assert first["cash_names"] == 5 and first["unmatched"] == ["陌生"]
    assert first["ambiguous"] == ["重名"]
    assert inventory(conn) == before
    after_terms = load_terms(conn)
    assert [after_terms.classify(n, c) for n, c in names] == before_classify
    import_export(conn, export(tmp_path, [("Cap", "1000001", "星光帽")]))
    assert len(reference(conn)) == 1 and reference(conn)[0]["slot"] == "帽子"
    assert inventory(conn) == before


@pytest.mark.parametrize(
    "failure", ("missing", "malformed", "wrong-root", "empty", "sql")
)
def test_failed_import_preserves_reference(summary_db, tmp_path, failure):
    conn, *_ = summary_db
    path = export(tmp_path, [("Weapon", "01701234", "星光")])
    import_export(conn, path)
    before = reference(conn)
    if failure == "missing":
        path = tmp_path / "missing.xml"
    elif failure == "malformed":
        path.write_text("<broken>", encoding="utf-8")
    elif failure == "wrong-root":
        path.write_text('<dir name="Other.img"/>', encoding="utf-8")
    elif failure == "empty":
        path = export(tmp_path, [("Hair", "3000000", "髮型")])

    def reject_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO") and "cash_slot_names" in statement:
            raise RuntimeError("Simulated insert failure")

    if failure == "sql":
        sa.event.listen(conn, "before_cursor_execute", reject_insert)
    try:
        with pytest.raises((OSError, ValueError, RuntimeError, ET.ParseError)):
            import_export(conn, path)
    finally:
        if failure == "sql":
            sa.event.remove(conn, "before_cursor_execute", reject_insert)
    assert reference(conn) == before
