"""Issue 56 question vocabulary stays separate from reward classification."""

import json

import pytest
import sqlalchemy as sa
from test_qa_category_contexts import NOW, insert_reward, table_context
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.config import ROOT
from app.qa_category_contexts import category_contexts, category_scope
from app.reward_class_store import apply_models
from app.reward_classes import FINE_CLASSES
from app.search import search_catalog
from app.search_terms import (
    FULL_FINE_SYNONYMS,
    QUESTION_CATEGORY_SYNONYMS,
    SearchTerms,
    normalize_name,
    reward_matches,
    reward_type,
)
from app.site_retrieval import category_question
from app.term_store import load_terms
from app.watch import watch_key
from maintenance.qa_category_scope_measure import frozen_questions

EXPECTED = {
    **dict.fromkeys(
        "衣服 時裝 套服 套裝 披風 手套 鞋子 耳環 眼飾 臉飾 上衣 褲子".split(), ("點裝",)
    ),
    **dict.fromkeys(("武器", "輔助武器"), ("點裝", "裝備與飾品")),
    "座椅": ("椅子",),
    "傢俱": ("家具",),
    "坐騎": ("騎寵",),
    "稱號": ("稱號與勳章",),
    "勛章": ("稱號與勳章",),
    "字型": ("傷害字型",),
    "名片戒指": ("名牌與聊天戒指",),
    "對話框": ("名牌與聊天戒指",),
    "ㄐㄐ人": ("機器人",),
    "登入畫面": ("背景與主題",),
    **dict.fromkeys(("膚色", "美髮", "整形"), ("其他外觀",)),
}
FULL = set("服裝 衣服 時裝 座椅 傢俱 坐騎 字型 ㄐㄐ人 名片戒指".split())
BASELINE = json.loads(
    (ROOT / "tests/fixtures/category_words_before_56.json").read_text(encoding="utf-8")
)


def classified():
    return SearchTerms(classes=BASELINE["classes"], categories=BASELINE["categories"])


@pytest.mark.parametrize(
    "word,name",
    [
        ("套裝", "神祕冥界防具套裝箱"),
        ("披風", "披風"),
        ("手套", "手套"),
        ("鞋子", "永恆鞋子"),
    ],
)
def test_home_synonym_keeps_literal_equipment_matches(word, name):
    terms = classified()
    terms.classes = {**terms.classes, normalize_name(name): {"fine": "裝備與飾品"}}
    assert terms.classify(name)["fine"] == "裝備與飾品"
    assert reward_matches({"name": name}, word, terms=terms)


def test_support_weapon_uses_only_longest_synonym_and_scope():
    terms = classified()
    question = "有哪些輔助武器可以拿"
    assert terms.category_labels(question) == ["輔助武器"]
    assert terms.category_targets(question) == {"點裝", "裝備與飾品"}
    scope = category_scope(terms, question)
    assert scope.count("需再依名稱或原文確認是輔助武器") == 2
    assert "確認是武器" not in scope


@pytest.mark.parametrize(
    "word,existing,name",
    [("稱號", "勳章", "神之冒險家稱號交換券"), ("披風", "服裝", "未分類披風")],
)
def test_existing_scope_does_not_expand_unclassified_table_matches(
    word, existing, name
):
    terms = classified()
    assert terms.classify(name)["fine"] is None
    assert terms.matches_category(name, word)
    question = f"{word}或{existing}"
    assert word in terms.category_labels(question)
    assert terms.category_words(question) == terms.category_words(existing)
    assert not terms.matches_category(name, question)


def result(terms, question):
    return {
        "labels": terms.category_labels(question),
        "words": terms.category_words(question),
        "matched": [
            n for n in BASELINE["names"] if terms.matches_category(n, question)
        ],
        "search": [
            n
            for n in BASELINE["names"]
            if reward_matches({"name": n}, question, terms=terms)
        ],
        "scope": category_scope(terms, question),
    }


def test_vocabulary_constants_match_maintainer_decisions():
    assert QUESTION_CATEGORY_SYNONYMS == EXPECTED
    assert FULL_FINE_SYNONYMS == FULL


@pytest.mark.parametrize("word, fines", EXPECTED.items())
def test_each_word_drives_labels_lists_search_and_scope(word, fines):
    terms = classified()
    question = f"哪些{word}能獲得"
    assert word in terms.category_labels(question)
    assert terms.category_targets(question) == set(fines)
    assert set(fines) <= set(terms.category_words(question))
    assert category_question(question, terms)
    for name, fine in zip(BASELINE["names"], FINE_CLASSES, strict=False):
        assert terms.matches_category(name, question) == (fine in fines)
        assert reward_matches({"name": name}, word, terms=terms) == (fine in fines)
    assert not terms.matches_category("系統說明", question)
    assert not reward_matches({"name": "系統說明"}, word, terms=terms)
    scope = category_scope(terms, question)
    if word == "勛章":
        assert "勛章" not in scope
        assert "勳章" in scope
    for fine in fines:
        assert f"{fine}（細類）" in scope
        if word not in FULL:
            display = "勳章" if word == "勛章" else word
            assert f"清單為整個{fine}細類，需再依名稱或原文確認是{display}" in scope
    assert ("需再依名稱" not in scope) == (word in FULL)


@pytest.mark.parametrize("word", ["武器", "輔助武器"])
def test_explicit_point_and_appearance_override_weapon_targets(word):
    terms = classified()
    assert terms.category_targets(f"點裝{word}") == {"點裝"}
    assert "裝備與飾品" not in category_scope(terms, f"點裝{word}")
    assert "需再依名稱" not in category_scope(terms, f"點裝{word}")
    for name, fine in zip(BASELINE["names"], FINE_CLASSES, strict=False):
        assert terms.matches_category(name, f"點裝{word}") == (fine == "點裝")
        assert terms.matches_category(name, f"外觀{word}") == (
            terms.classify(name)["big"] == "外觀與收藏"
        )
    assert terms.category_labels(f"外觀點裝{word}") == ["外觀"]
    # Home search still requires the complete query, as it did in issue 55.
    assert not reward_matches(
        {"name": BASELINE["names"][0]}, f"點裝{word}", terms=terms
    )


@pytest.mark.parametrize("question", ["服裝", "衣服和帽子", "時裝和披風", "稱號或勛章"])
def test_whole_fine_or_other_fine_parts_do_not_narrow(question):
    assert "需再依名稱" not in category_scope(classified(), question)


def test_classification_types_and_unloaded_paths_match_prechange_snapshot():
    terms = classified()
    assert {n: terms.classify(n) for n in BASELINE["names"]} == BASELINE[
        "classifications"
    ]
    assert {n: reward_type(n, terms=terms) for n in BASELINE["names"]} == BASELINE[
        "types"
    ]
    legacy = SearchTerms(categories=BASELINE["categories"])
    for question, expected in BASELINE["legacy"].items():
        assert result(legacy, question) == expected, question
    for word in EXPECTED:
        # New words must not activate the new taxonomy on the unloaded path.
        assert legacy.category_targets(word) <= {"外觀"}


def test_unchanged_questions_and_all_frozen_category_lists_match_snapshot():
    terms = classified()
    for question, expected in BASELINE["loaded"].items():
        if not any(word in normalize_name(question) for word in EXPECTED):
            actual = result(terms, question)
            if "服裝" in question:
                assert "需再依名稱" not in actual.pop("scope")
                expected = {k: v for k, v in expected.items() if k != "scope"}
            assert actual == expected, question
    questions = frozen_questions()
    assert len(questions) == 15
    for row in questions:
        question = row["question"]
        expected = BASELINE["loaded"][question]
        actual = result(terms, question)
        assert actual["matched"] == expected["matched"], row["id"]
        assert actual["search"] == expected["search"], row["id"]
        assert set(actual["labels"]) - set(expected["labels"]) <= {"稱號"}
    for question in ("帽子", "等級還不到200可以拿哪些勳章"):
        assert category_scope(terms, question) == BASELINE["loaded"][question]["scope"]


@pytest.mark.parametrize("word", ["小屋", "主題", "徽章", "安卓", "光環"])
def test_unapproved_words_are_not_category_questions(word):
    assert not category_question(word, classified())


def test_existing_kill_effect_is_still_effects():
    assert classified().category_targets("擊殺特效") == {"特效"}


def test_every_word_reaches_current_lists_home_and_api_without_writes(web):
    values = table_context(web)
    source = values[0]["blocks"][0]["source_id"]
    items = [
        {"name": f"分類獎勵-{i:02d}-項", "fine": f} for i, f in enumerate(FINE_CLASSES)
    ]
    for i, item in enumerate(items):
        insert_reward(web, f"synonym-{i}", item["name"], source)
    web.conn.execute(
        m.rewards.update()
        .where(m.rewards.c.id.in_([f"synonym-{i}" for i in range(len(items))]))
        .values(search_context={"order": 0, "type": "其他", "possible": False})
    )
    version = (
        web.conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == values[0]["activity_id"]
            )
        )
        .mappings()
        .one()
    )
    web.conn.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(
            watch_context=[
                *version["watch_context"],
                *[
                    {
                        "id": watch_key(
                            values[0]["activity_id"],
                            values[0]["method_id"],
                            item["name"],
                            "累積獎勵",
                        ),
                        "kind": "reward",
                        "label": item["name"],
                        "version": "test",
                        "url": (
                            f"/activities/{values[0]['activity_id']}"
                            f"#{values[0]['method_id']}"
                        ),
                    }
                    for item in items
                ],
            ]
        )
    )
    apply_models(web.conn, items, model="test", prompt_version="test")
    terms = load_terms(web.conn)
    before = {n: terms.classify(n) for n in BASELINE["names"]}
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(web.conn, "before_cursor_execute", capture)
    try:
        for word, fines in EXPECTED.items():
            expected = {item["name"] for item in items if item["fine"] in fines}
            pack = category_contexts(
                web.conn, f"哪些{word}能獲得", values, terms, NOW, qa_v3=True
            )
            assert {
                r["name"] for r in pack["table_rows"] if r["kind"] == "reward"
            } == expected
            found = search_catalog(web.conn, word, now=NOW)
            assert {r["reward"]["name"] for r in found if r.get("reward")} == expected
            response = web.client.get("/api/search", params={"q": word})
            assert response.status_code == 200
            assert {
                r["reward"]["name"]
                for r in response.json()["results"]
                if r.get("reward")
            } == expected
            page = web.client.get("/", params={"q": word})
            assert page.status_code == 200
            assert all(name in page.text for name in expected)
            assert all(
                item["name"] not in page.text
                for item in items
                if item["name"] not in expected
            )
    finally:
        sa.event.remove(web.conn, "before_cursor_execute", capture)
    assert statements and all(
        s.lstrip().upper().startswith("SELECT") for s in statements
    )
    assert {n: load_terms(web.conn).classify(n) for n in before} == before
    assert not web.conn.scalar(
        sa.select(sa.func.count())
        .select_from(m.search_category_terms)
        .where(m.search_category_terms.c.term.in_(EXPECTED))
    )
