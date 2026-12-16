"""Manual slot history, category/search integration and legacy invariants."""

from copy import deepcopy

import pytest
import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from test_cash_slots import export, inventory, reference
from test_qa_category_contexts import NOW, insert_reward, table_context
from test_reward_class_page import classes as classes
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app.cash_slot_import import import_export
from app.cash_slot_store import save_slot
from app.cash_slots import SET_NOTE, SLOT_WORDS
from app.qa_category_contexts import category_contexts, category_scope
from app.reward_class_store import apply_models
from app.row_writer import write_rows
from app.search import search_catalog
from app.search_terms import SearchTerms, reward_matches
from app.term_store import load_terms
from app.watch import watch_key


def terms_fixture():
    names = {
        "星光": "武器",
        "月光": "帽子",
        "晨光": "上衣",
        "晨曦": "褲子",
        "夜光": "套服",
        "未知帽子": None,
        "花朵套組": "套組",
        "披風": "披風",
    }
    return SearchTerms(
        classes={
            **{n: {"fine": "點裝"} for n in names},
            "普通裝備": {"fine": "裝備與飾品"},
            "椅子": {"fine": "椅子"},
        },
        slot_index={n: {slot} for n, slot in names.items() if slot and slot != "套組"},
    )


def test_source_row_writes_cannot_add_manual_slot_history():
    with pytest.raises(ValueError, match="personal data"):
        write_rows(None, {"cash_slot_corrections": {("星光", 1): dict(slot="帽子")}})


@pytest.mark.parametrize("word,slots", SLOT_WORDS.items())
def test_slot_words_filter_cash_only_and_include_sets_for_clothes(word, slots):
    terms = terms_fixture()
    targets = set(slots)
    if targets & {"上衣", "褲子", "套服"}:
        targets.add("套組")
    for name in terms.classes:
        if terms.classify(name)["fine"] != "點裝":
            continue
        expected = terms.cash_slot(name)["slot"] in targets
        assert terms.matches_category(name, "有哪些" + word) is expected
        assert reward_matches({"name": name}, word, terms=terms) is expected
        assert reward_matches({"name": name}, "點裝" + word, terms=terms) is expected
    assert terms.matches_category("普通裝備", word) is (word in ("武器", "輔助武器"))
    assert terms.matches_category("普通裝備", "點裝" + word) is False
    assert "點裝・" in category_scope(terms, word)
    assert "整個點裝細類" not in category_scope(terms, word)


@pytest.mark.parametrize("classes_loaded,index_loaded", [(False, True), (True, False)])
def test_unloaded_classes_or_empty_reference_preserves_all_old_matching(
    classes_loaded, index_loaded
):
    terms = terms_fixture()
    if not classes_loaded:
        terms.classes = None
    old = deepcopy(terms)
    old.slot_index = {}
    if not index_loaded:
        terms.slot_index = {}
    for query in ("武器", "帽子", "衣服", "點裝", "外觀", "椅子", "名稱"):
        assert terms.category_labels(query) == old.category_labels(query)
        assert category_scope(terms, query) == category_scope(old, query)
        for name in ("星光", "月光", "未知帽子", "花朵套組", "椅子", "普通裝備"):
            assert terms.classify(name) == old.classify(name)
            assert terms.matches_category(name, query) == old.matches_category(
                name, query
            )
            assert reward_matches({"name": name}, query, terms=terms) == reward_matches(
                {"name": name}, query, terms=old
            )


def test_non_slot_queries_keep_labels_lists_and_search_and_classification(
    summary_db, tmp_path
):
    conn, *_ = summary_db
    names = ["星光", "月光", "花朵套組", "未知帽子", "普通裝備", "椅子"]
    insert_rewards(conn, names)
    fixture = terms_fixture()
    apply_models(
        conn,
        [dict(name=n, **fixture.classes[n]) for n in names],
        model="fixture",
        prompt_version="fixture",
    )
    old = load_terms(conn)
    import_export(
        conn,
        export(tmp_path, [("Weapon", "1700001", "星光"), ("Cap", "1000001", "月光")]),
    )
    new = load_terms(conn)
    for query in ("點裝", "外觀", "椅子", "星光", "套裝", ""):
        assert new.category_labels(query) == old.category_labels(query)
        assert category_scope(new, query) == category_scope(old, query)
        assert search_catalog(conn, query, now=NOW, terms=new) == search_catalog(
            conn, query, now=NOW, terms=old
        )
        for name in names:
            assert new.classify(name) == old.classify(name)
            assert new.matches_category(name, query) == old.matches_category(
                name, query
            )
    assert [
        r["reward"]["name"]
        for r in search_catalog(conn, "帽子", now=NOW, terms=new)
        if r["reward"]
    ] == ["月光"]
    assert [
        r["reward"]["name"]
        for r in search_catalog(conn, "武器", now=NOW, terms=new)
        if r["reward"]
    ] == ["星光", "普通裝備"]
    sets = [
        r["reward"]
        for r in search_catalog(conn, "上衣", now=NOW, terms=new)
        if r["reward"]
    ]
    assert (
        len(sets) == 1
        and sets[0]["name"] == "花朵套組"
        and SET_NOTE in sets[0]["condition"]
    )


def test_manual_append_clear_restore_and_reimports_preserve_history(
    summary_db, tmp_path
):
    conn, *_ = summary_db
    insert_rewards(conn, ["星光"])
    apply_models(
        conn,
        [dict(name="星光", fine="點裝")],
        model="fixture",
        prompt_version="fixture",
    )
    path = export(tmp_path, [("Weapon", "1700001", "星光")])
    import_export(conn, path)
    classify = load_terms(conn).classify("星光")
    assert save_slot(conn, "星光(期限)", "套組") == 1
    before = inventory(conn)
    content = reference(conn)
    first = import_export(conn, path)
    assert import_export(conn, path) == first
    assert inventory(conn) == before
    assert [
        dict(r, imported_at=content[0]["imported_at"]) for r in reference(conn)
    ] == content
    assert load_terms(conn).cash_slot("星光") == dict(slot="套組", method="manual")
    assert save_slot(conn, "星光", cleared=True) == 2
    assert load_terms(conn).cash_slot("星光") == dict(slot="武器", method="exact")
    assert save_slot(conn, "星光", restore=1) == 3
    assert load_terms(conn).cash_slot("星光")["slot"] == "套組"
    assert save_slot(conn, "星光", restore=2) == 4
    assert load_terms(conn).cash_slot("星光")["slot"] == "武器"
    assert load_terms(conn).classify("星光") == classify
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.cash_slot_corrections))
        == 4
    )
    with pytest.raises(ValueError):
        save_slot(conn, "星光", restore=99)
    with pytest.raises(ValueError):
        save_slot(conn, "星光", "亂填")


def test_slot_migration_roundtrip_and_nonempty_history_protection(summary_db):
    conn, _, config, _ = summary_db
    command.downgrade(config, "0025_cash_slot_names")
    command.upgrade(config, "head")
    save_slot(conn, "星光", "帽子")
    with pytest.raises(ValueError, match="history must be preserved"):
        command.downgrade(config, "0025_cash_slot_names")


def test_private_page_slot_edit_filter_clear_restore_and_validation(classes, tmp_path):
    conn, client = classes.conn, classes.client
    insert_rewards(conn, ["星光", "普通物品"])
    apply_models(
        conn,
        [dict(name="星光", fine="點裝"), dict(name="普通物品", fine="其他")],
        model="fixture",
        prompt_version="fixture",
    )
    import_export(conn, export(tmp_path, [("Weapon", "1700001", "星光")]))
    url = "/rewards/classes/slot"
    page = client.get("/rewards/classes")
    soup = BeautifulSoup(page.text, "html.parser")
    assert soup.select_one('select[name="slot"] option')
    assert "（拆檔）" in page.text and "套組" in page.text
    assert len(soup.select('form[action="/rewards/classes/slot"]')) == 1
    assert (
        client.post(
            url,
            data=dict(key="星光", slot="套組", query="slot=未知"),
            follow_redirects=False,
        ).status_code
        == 303
    )
    page = client.get("/rewards/classes?slot=套組")
    assert "（手動）" in page.text and "部位第 1 版" in page.text
    assert "星光" not in client.get("/rewards/classes?slot=未知").text
    assert client.post(url, data=dict(key="星光", action="clear")).status_code == 200
    assert load_terms(conn).cash_slot("星光")["slot"] == "武器"
    assert (
        client.post(
            url, data=dict(key="星光", action="restore", version="1")
        ).status_code
        == 200
    )
    assert load_terms(conn).cash_slot("星光")["slot"] == "套組"
    for data in (
        dict(key="普通物品", slot="帽子"),
        dict(key="missing", slot="帽子"),
        dict(key="星光", slot="亂填"),
        dict(key="星光", action="restore", version="99"),
        dict(key="星光", action="restore", version=""),
    ):
        assert client.post(url, data=data).status_code == 422
    client.headers["origin"] = "https://evil.example"
    assert client.post(url, data=dict(key="星光", slot="帽子")).status_code == 403
    assert not classes.model.calls


def test_unknown_slot_defaults_to_placeholder_and_rejects_empty_save(classes):
    conn, client = classes.conn, classes.client
    insert_rewards(conn, ["未知名稱"])
    apply_models(
        conn,
        [dict(name="未知名稱", fine="點裝")],
        model="fixture",
        prompt_version="fixture",
    )
    page = client.get("/rewards/classes")
    soup = BeautifulSoup(page.text, "html.parser")
    select = soup.select_one('form[action="/rewards/classes/slot"] select[name="slot"]')
    selected = select.select("option[selected]")
    assert len(selected) == 1
    assert selected[0].get("value") == "" and selected[0].text == "請選擇部位"
    response = client.post("/rewards/classes/slot", data=dict(key="未知名稱", slot=""))
    assert response.status_code == 422 and "請選擇有效的部位。" in response.text
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.cash_slot_corrections))
        == 0
    )
    assert not classes.model.calls


def test_category_evidence_unknown_count_and_set_annotation(web, tmp_path):
    values = table_context(web)
    bid = values[0]["blocks"][0]
    names = ["晨光", "月光", "花朵套組", "未知帽子"]
    for i, name in enumerate(names):
        insert_reward(web, f"slot-{i}", name, bid["source_id"])
        web.conn.execute(
            m.rewards.update()
            .where(m.rewards.c.id == f"slot-{i}")
            .values(search_context=dict(order=i, possible=False, type="外觀與收藏"))
        )
    apply_models(
        web.conn,
        [dict(name=n, fine="點裝") for n in names],
        model="fixture",
        prompt_version="fixture",
    )
    import_export(
        web.conn,
        export(tmp_path, [("Coat", "1040001", "晨光"), ("Cap", "1000001", "月光")]),
    )
    terms = load_terms(web.conn)
    result = category_contexts(web.conn, "點裝上衣", values, terms, NOW, qa_v3=True)
    items = [
        r
        for c in result["contexts"]
        for group in c["reward_list"]
        for r in group["items"]
    ]
    assert {r[0] for r in items} == {"晨光", "花朵套組"}
    assert SET_NOTE in next(r[2] for r in items if r[0] == "花朵套組")
    assert "另有 1 項點裝部位未知" in result["category_scope"]
    assert "點裝・" in result["category_scope"]
    assert {r["name"] for r in result["table_rows"]} == {"晨光", "花朵套組"}
    all_pack = category_contexts(
        web.conn, "點裝上衣", values, terms, NOW, qa_v3=True, include_all=True
    )
    assert "另有 1 項點裝部位未知" in all_pack["category_scope"]


def test_unparsed_table_sets_also_show_slot_note(web, tmp_path):
    values = table_context(web)
    values[0]["blocks"][0]["text"] = (
        "階段 | 獎勵 | 數量\n3 | 花朵套組 | 1\n4 | 未知帽子 | 1"
    )
    apply_models(
        web.conn,
        [dict(name=n, fine="點裝") for n in ("花朵套組", "未知帽子")],
        model="fixture",
        prompt_version="fixture",
    )
    import_export(web.conn, export(tmp_path, [("Cap", "1000001", "月光")]))
    result = category_contexts(
        web.conn, "點裝上衣", values, load_terms(web.conn), NOW, qa_v3=True
    )
    assert len(result["table_rows"]) == 1
    assert SET_NOTE in result["table_rows"][0]["text"]
    assert "花朵套組" in result["table_rows"][0]["text"]


def test_home_and_api_share_slot_filter_and_preserve_unknown_without_import(
    classes, tmp_path
):
    conn, client = classes.conn, classes.client
    names = ["星光", "月光", "未知帽子", "花朵套組"]
    insert_rewards(conn, names)
    for version in conn.execute(sa.select(m.activity_versions)).mappings().all():
        rewards = (
            conn.execute(
                sa.select(m.rewards).where(
                    m.rewards.c.activity_version_id == version["id"]
                )
            )
            .mappings()
            .all()
        )
        conn.execute(
            m.activity_versions.update()
            .where(m.activity_versions.c.id == version["id"])
            .values(
                watch_context=[
                    *version["watch_context"],
                    *[
                        dict(
                            id=watch_key(
                                r["activity_id"],
                                r["method_id"],
                                r["name"],
                                r["group_name"],
                            ),
                            kind="reward",
                            label=r["name"],
                            version="fixture",
                            url="/activities/" + r["activity_id"],
                        )
                        for r in rewards
                    ],
                ]
            )
        )
    apply_models(
        conn,
        [dict(name=n, fine="點裝") for n in names],
        model="fixture",
        prompt_version="fixture",
    )
    before = client.get("/api/search", params={"q": "帽子"}).json()
    assert {r["reward"]["name"] for r in before["results"] if r["reward"]} == {
        "未知帽子"
    }
    import_export(
        conn,
        export(tmp_path, [("Weapon", "1700001", "星光"), ("Cap", "1000001", "月光")]),
    )
    for word, expected in (
        ("帽子", {"月光"}),
        ("點裝武器", {"星光"}),
        ("衣服", {"花朵套組"}),
    ):
        response = client.get("/api/search", params={"q": word})
        assert response.status_code == 200
        assert {
            r["reward"]["name"] for r in response.json()["results"] if r["reward"]
        } == expected
        page = client.get("/", params={"q": word})
        assert page.status_code == 200
        assert all(n in page.text for n in expected)
        assert "未知帽子" not in page.text
        if word == "衣服":
            assert SET_NOTE in page.text
