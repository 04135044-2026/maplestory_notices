"""Real offline search/QA paths use the same editable terminology snapshot."""

import json

import pytest
import sqlalchemy as sa
from test_hybrid_retrieval import FakeEmbeddings
from test_player_qa import answer
from test_site_qa import NOW, post
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import hybrid_retrieval as hybrid
from app import models as m
from app import site_retrieval as site
from app.qa_answer_cards import official_table_rows
from app.search import search_catalog
from app.search_terms import reward_matches, reward_type
from app.term_store import load_terms, save_alias, save_category_term, set_enabled


def test_alias_expands_vector_and_keyword_titles_but_keeps_model_and_stored_question(
    web, monkeypatch
):
    mid, aid = web.context["method_id"], web.context["activity_id"]
    web.conn.execute(
        m.activities.update()
        .where(m.activities.c.id == aid)
        .values(title="梅琳擊破任務")
    )
    ident = save_alias(web.conn, "梅林", ["梅琳"], now=NOW)
    # No vector candidates: the activity title must enter through keyword retrieval.
    monkeypatch.setattr(hybrid, "rank", lambda *a: [])
    embeddings = FakeEmbeddings()
    query = "梅林機器人怎麼拿？"
    result = hybrid.hybrid_search(
        web.conn,
        query,
        embeddings,
        "fake",
        "r",
        "method",
        now=NOW,
        site_options={"include_all": True},
    )
    assert mid in {r["method_id"] for r in result["results"]}
    assert embeddings.queries == [query + "\n梅琳"]
    assert not search_catalog(web.conn, query, now=NOW)  # Exact-only homepage aliases.
    web.model.outputs.append(answer([web.block]))
    response = post(web, query, include_all="1")
    assert response.status_code == 303 and web.worker.run_once()
    assert web.conn.scalar(sa.select(m.qa_questions.c.question)) == query
    assert json.loads(web.model.calls[-1][0][1].content)["question"] == query
    set_enabled(web.conn, "alias", ident, False, now=NOW)
    embeddings.queries.clear()
    result = hybrid.hybrid_search(
        web.conn,
        query,
        embeddings,
        "fake",
        "r",
        "method",
        now=NOW,
        site_options={"include_all": True},
    )
    assert not result["results"] and embeddings.queries == [query]


@pytest.mark.parametrize("title_field", ["activity_title", "method_title"])
def test_keyword_alias_applies_to_both_title_fields(web, title_field):
    _, methods = site.catalog(web.conn, NOW)
    mid = web.context["method_id"]
    methods = {
        mid: {
            **methods[mid],
            "activity_title": "任務甲",
            "method_title": "方法甲",
            title_field: "梅琳擊破任務",
        }
    }
    save_alias(web.conn, "梅林", ["梅琳"], now=NOW)
    assert {
        r["method_id"] for r in site.keyword_methods(web.conn, "梅林機器人", methods)
    } == {mid}


def test_custom_categories_drive_official_rows_classification_and_next_request(web):
    conn = web.conn
    words = [("壁爐", "家具"), ("床", "家具"), ("珈溫的槍", "外觀")]
    ids = [
        save_category_term(conn, word, category, now=NOW) for word, category in words
    ]
    text = (
        "獎勵 | 數量\n魔法之火壁爐交換券 | 1\n古色古香的床交換券（30日） | 1\n"
        "珈溫的槍交換券 | 1\n測試幣 | 10"
    )
    conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text=text)
    )
    context = {**web.context, "blocks": [{"id": web.block, "text": text}]}
    for question, expected in [
        ("有哪些家具？", text.splitlines()[1:3]),
        ("有哪些外觀？", text.splitlines()[1:4]),
    ]:
        assert [
            r["text"] for r in official_table_rows(conn, question, [context])
        ] == expected
    # Classification also changes names lacking an existing appearance word.
    terms = load_terms(conn)
    assert reward_type("魔法之火壁爐交換券", terms=terms) == "外觀與收藏"
    assert reward_matches({"name": "魔法之火壁爐交換券"}, "家具", terms=terms)
    assert site.category_question("壁爐怎麼拿？", terms)
    insert_rewards(
        conn, ["星夜馬戲團床鋪家具交換券", "魔法之火壁爐交換券", "珈溫的槍交換券"]
    )
    assert len([r for r in search_catalog(conn, "外觀", now=NOW) if r["reward"]]) == 3
    assert len([r for r in search_catalog(conn, "家具", now=NOW) if r["reward"]]) == 2
    _, methods = site.catalog(conn, NOW)
    assert web.context["method_id"] in {
        r["method_id"] for r in site.keyword_methods(conn, "家具", methods)
    }
    for ident in ids:
        set_enabled(conn, "category", ident, False, now=NOW)
    assert not official_table_rows(conn, "家具", [context])
    assert reward_type("魔法之火壁爐交換券", terms=load_terms(conn)) == "其他"
    assert len([r for r in search_catalog(conn, "外觀", now=NOW) if r["reward"]]) == 1


def test_search_exact_alias_and_qa_partial_alias_share_exclusions(web):
    insert_rewards(web.conn, ["青銅附加方塊", "卡勒馬珍貴附加方塊(1日)交換券"])
    assert [
        r["reward"]["name"]
        for r in search_catalog(web.conn, "附加", now=NOW)
        if r["reward"]
    ] == ["卡勒馬珍貴附加方塊(1日)交換券"]
    _, methods = site.catalog(web.conn, NOW)
    assert site.keyword_methods(web.conn, "哪裡拿附加？", methods)
    web.conn.execute(m.rewards.delete().where(m.rewards.c.name != "青銅附加方塊"))
    assert not site.keyword_methods(web.conn, "哪裡拿附加？", methods)


@pytest.mark.parametrize("official_only", [False, True])
def test_single_character_custom_alias_matches_rewards_and_official_blocks(
    web, official_only
):
    save_alias(web.conn, "寶", ["特殊寶物"], now=NOW)
    name = "限量特殊寶物交換券"
    if official_only:
        web.conn.execute(m.rewards.delete())
        web.conn.execute(
            m.original_blocks.update()
            .where(m.original_blocks.c.id == web.block)
            .values(text=name)
        )
    else:
        insert_rewards(web.conn, [name])
    _, methods = site.catalog(web.conn, NOW)
    assert web.context["method_id"] in {
        r["method_id"] for r in site.keyword_methods(web.conn, "寶在哪裡？", methods)
    }
