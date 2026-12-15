"""Issue 55 scope, prompt opt-in, saved labels and frozen conditions."""

import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from langchain_core.documents import Document
from test_player_qa import FakeChat, answer, generator
from test_qa_category_contexts import (
    NOW,
    contexts,
    insert_reward,
    material,
    table_context,
)
from test_site_qa import post
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import player_qa, qa_store, site_retrieval
from app import qa_category_contexts as lists
from app.reward_classes import CLASSES
from app.search import search_catalog
from app.search_terms import SearchTerms, normalize_name, reward_matches, reward_type
from maintenance import qa_category_scope_measure as measurement


def classified():
    return SearchTerms(
        aliases=[{"term": "點裝", "also_find": ["椅子"], "exclude_terms": []}],
        categories=[{"term": "服裝", "category": "點裝"}],
        classes={
            normalize_name("甲服裝"): {"fine": "點裝"},
            normalize_name("乙椅子"): {"fine": "椅子"},
            normalize_name("點裝說明"): {"fine": "其他", "not_item": True},
        },
    )


@pytest.mark.parametrize("question", ["點裝要從哪些活動拿", " 活動有 點裝 可以獲得？"])
def test_loaded_point_scope_excludes_other_fines_and_alias_fallback(question):
    terms = classified()
    assert terms.category_labels(question) == ["點裝"]
    assert terms.category_words(question) == ["點裝", "服裝"]
    for name, expected in (("甲服裝", True), ("乙椅子", False), ("點裝說明", False)):
        assert terms.matches_category(name, question) is expected
        assert reward_matches({"name": name}, "點裝", terms=terms) is expected
    assert terms.category_labels("外觀點裝有哪些") == ["外觀"]
    assert terms.matches_category("乙椅子", "外觀點裝有哪些")
    assert reward_matches({"name": "乙椅子"}, "外觀", terms=terms)


def test_unloaded_categories_keep_legacy_results():
    terms = SearchTerms(categories=[{"term": "服裝", "category": "點裝"}])
    assert (
        terms.category_labels("點裝") == terms.category_labels("外觀點裝") == ["外觀"]
    )
    assert "椅子" in terms.category_words("點裝")
    assert terms.matches_category("乙椅子", "點裝")
    assert reward_matches({"name": "乙椅子"}, "點裝", terms=terms)
    assert reward_type("乙椅子", terms=terms) == "外觀與收藏"
    assert not terms.matches_category("未知物品", "點裝")


def test_scope_descriptions_follow_taxonomy_constants():
    terms = classified()
    scope = lists.category_scope(terms, "外觀點裝")
    assert all(fine in scope for fine in CLASSES["外觀與收藏"])
    assert lists.category_scope(terms, "點裝") == "已依問題類別篩選：點裝（細類）"


@pytest.mark.parametrize(
    ("question", "label", "fine"),
    [
        ("等級還不到200可以拿哪些勳章", "勳章", "稱號與勳章"),
        ("背景交換券有哪些", "背景", "背景與主題"),
        *[
            (f"有哪些{label}可以拿", label, fine)
            for label, fine in (
                ("帽子", "點裝"),
                ("服裝", "點裝"),
                ("皮膚", "其他外觀"),
                ("髮型", "其他外觀"),
                ("臉型", "其他外觀"),
                ("名牌", "名牌與聊天戒指"),
                ("聊天戒指", "名牌與聊天戒指"),
                ("背景", "背景與主題"),
                ("角色選擇畫面", "背景與主題"),
            )
        ],
    ],
)
def test_narrow_terms_explain_full_fine_scope(question, label, fine):
    scope = lists.category_scope(classified(), question)
    assert f"{label}（清單為整個{fine}細類，需再依名稱或原文確認是{label}）" in scope
    assert "只列名稱或原文能確認屬於該用詞的項目" in lists.PARTIAL_ANSWER_SUFFIX


@pytest.mark.parametrize("question", ["椅子", "騎寵"])
def test_direct_fine_scope_description_is_unchanged(question):
    assert (
        lists.category_scope(classified(), question)
        == f"已依問題類別篩選：{question}（細類）"
    )


@pytest.mark.parametrize(
    "question",
    ["可以拿到哪些稱號或勳章", "點裝跟帽子", "背景與主題有哪些", "背景或主題有哪些"],
)
def test_combined_fine_parts_do_not_narrow_the_scope(question):
    scope = lists.category_scope(classified(), question)
    assert "需再依名稱或原文確認" not in scope
    assert "已依問題類別篩選：" in scope


@pytest.mark.parametrize("other", ["椅子", "騎寵", "家具"])
def test_point_combinations_keep_other_category_labels_and_matches(other):
    terms = classified()
    terms.classes[normalize_name("乙物品")] = {"fine": other}
    question = f"點裝和{other}有哪些"
    assert set(terms.category_labels(question)) == {"點裝", other}
    assert terms.matches_category("甲服裝", question)
    assert terms.matches_category("乙物品", question)
    scope = lists.category_scope(terms, question)
    assert "點裝（細類）" in scope and f"{other}（細類）" in scope


def test_point_category_search_requires_the_complete_query():
    terms = classified()
    assert not reward_matches({"name": "甲服裝"}, "點裝帽子", terms=terms)
    assert reward_matches({"name": "點裝帽子甲"}, "點裝帽子", terms=terms)


@pytest.mark.parametrize("question", ["椅子", "家具", "騎寵", "外觀點裝"])
def test_scope_is_the_only_human_payload_change_when_evidence_fits(web, question):
    values = table_context(web)
    terms = classified()
    old = lists.category_contexts(web.conn, question, values, terms, NOW)
    new = lists.category_contexts(web.conn, question, values, terms, NOW, qa_v3=True)
    scope = new.pop("category_scope")
    assert new == old
    old_json = json.loads(lists.human_json(old["contexts"], question, NOW))
    new_json = json.loads(
        lists.human_json(new["contexts"], question, NOW, category_scope=scope)
    )
    assert new_json.pop("category_scope") == scope
    assert new_json == old_json


def test_scope_bytes_count_against_exact_human_json_limit(monkeypatch):
    values = contexts(1)
    entries = material(values)
    scope = lists.category_scope(classified(), "點裝")
    full = [{**entries[0]["context"], "blocks": values[0]["blocks"]}]
    size = len(lists.human_json(full, "點裝", NOW, category_scope=scope))
    monkeypatch.setattr(site_retrieval, "MAX_CONTEXT_JSON_CHARS", size)
    assert (
        lists.assemble_contexts(values, entries, "點裝", NOW, category_scope=scope)[
            "contexts"
        ]
        == full
    )
    monkeypatch.setattr(site_retrieval, "MAX_CONTEXT_JSON_CHARS", size - 1)
    pack = lists.assemble_contexts(values, entries, "點裝", NOW, category_scope=scope)
    assert pack["trace"]["context_truncated"]
    assert pack["contexts"][0]["blocks"] == []


def test_qa_v3_is_opt_in_and_records_actual_prompt_version(monkeypatch):
    values = contexts(1)
    terms = classified()
    scope = lists.category_scope(terms, "點裝")
    pack = lists.assemble_contexts(
        values, material(values), "點裝", NOW, category_scope=scope
    )

    def fake_pack(*args, qa_v3=False):
        return {**pack, **({"category_scope": scope} if qa_v3 else {})}

    monkeypatch.setattr(lists, "category_contexts", fake_pack)
    monkeypatch.setattr(player_qa, "load_terms", lambda c: terms)
    retriever = SimpleNamespace(
        site_options={}, invoke=lambda q: [Document(page_content=json.dumps(values))]
    )
    engine = SimpleNamespace(connect=lambda: nullcontext(None))
    for enabled in (False, True):
        model = FakeChat(outputs=[answer(["b0"])], calls=[])
        result = player_qa.PlayerQA(
            engine, retriever, generator(model), NOW, category_lists=True, qa_v3=enabled
        ).answer("點裝")
        expected = "qa-v3" if enabled else "qa-v2"
        assert (
            result["metadata"]["prompt_version"]
            == result["trace"]["prompt_version"]
            == expected
        )
        assert result["table_category"] == "點裝"
        messages = model.calls[0][0]
        assert messages[0].content == player_qa.PROMPT + lists.PROMPT_SUFFIX + (
            lists.PARTIAL_ANSWER_SUFFIX if enabled else ""
        )
        assert messages[1].content == lists.human_json(
            pack["contexts"], "點裝", NOW, category_scope=scope if enabled else None
        )


def test_search_and_lists_share_point_scope_without_database_writes(web):
    values = table_context(web)
    for identity, name in (("point", "甲服裝"), ("chair", "乙椅子")):
        insert_reward(web, identity, name, values[0]["blocks"][0]["source_id"])
    web.conn.execute(
        m.rewards.update()
        .where(m.rewards.c.id.in_(["point", "chair"]))
        .values(search_context={"order": 0, "type": "外觀與收藏", "possible": False})
    )
    terms = classified()
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(web.conn, "before_cursor_execute", capture)
    try:
        pack = lists.category_contexts(web.conn, "點裝", values, terms, NOW, qa_v3=True)
        found = search_catalog(web.conn, query="點裝", now=NOW, terms=terms)
    finally:
        sa.event.remove(web.conn, "before_cursor_execute", capture)
    assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
    assert [r["name"] for r in pack["table_rows"] if r["kind"] == "reward"] == [
        "甲服裝"
    ]
    assert {r["reward"]["name"] for r in found if r.get("reward")} == {"甲服裝"}
    combined = lists.category_contexts(
        web.conn, "點裝和椅子有哪些", values, terms, NOW, qa_v3=True
    )
    assert {r["name"] for r in combined["table_rows"] if r["kind"] == "reward"} == {
        "甲服裝",
        "乙椅子",
    }
    assert "點裝（細類）" in combined["category_scope"]
    assert "椅子（細類）" in combined["category_scope"]


@pytest.mark.parametrize("version", ["qa-v1", "qa-v2"])
def test_old_answer_category_and_saved_rows_remain_unchanged(web, version):
    row = {
        "question": "點裝",
        "now": NOW,
        "metadata": {"prompt_version": version},
        "answer": {"facts": [], "citations": [], "table_rows": []},
    }
    view = qa_store.answer_view(web.conn, row)
    assert view["table_category"] == "外觀"
    assert view["table_rows_available"]


def test_worker_saves_category_and_get_never_reclassifies_snapshot(web, monkeypatch):
    table_context(web)
    web.model.outputs.append(answer([web.block]))
    response = post(web, "點裝")
    assert web.worker.run_once()
    qid = response.headers["location"].rsplit("/", 1)[-1]
    saved = (
        web.conn.execute(sa.select(m.qa_questions).where(m.qa_questions.c.id == qid))
        .mappings()
        .one()
    )
    assert saved["status"] == "done", saved["error_message"]
    assert web.model.calls[0][0][0].content == (
        player_qa.PROMPT + lists.PROMPT_SUFFIX + lists.PARTIAL_ANSWER_SUFFIX
    )
    assert "點裝" in json.loads(web.model.calls[0][0][1].content)["category_scope"]
    assert saved["answer"]["table_category"] == "點裝"

    def unexpected(*args):
        raise AssertionError("GET must not reclassify saved category")

    monkeypatch.setattr(qa_store, "load_terms", unexpected)
    view = qa_store.answer_view(web.conn, saved)
    assert view["table_category"] == "點裝"
    assert len(web.model.calls) == 1


def test_new_conditions_are_frozen_and_missing_replica_stops_without_creation():
    assert (
        hashlib.sha256(measurement.CONDITION_BYTES).hexdigest()
        == measurement.CONDITIONS_SHA256
    )
    assert (
        hashlib.sha256(measurement.CONDITIONS_FILE.read_bytes()).hexdigest()
        == measurement.CONDITIONS_SHA256
    )
    assert len(measurement.frozen_questions()) == 15
    connection = SimpleNamespace(
        exec_driver_sql=lambda q: SimpleNamespace(scalar_one=lambda: "maple_test"),
        scalar=lambda *args: False,
    )
    with pytest.raises(ValueError, match="replica missing"):
        measurement.require_replica(connection, "missing")
