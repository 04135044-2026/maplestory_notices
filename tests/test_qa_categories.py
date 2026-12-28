"""Category coverage, keyword ordering and read-time appearance classification."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from test_player_qa import FakeChat, answer, generator
from test_site_qa import web as web
from test_site_retrieval import row
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import player_qa
from app import site_retrieval as site
from app.search import search_catalog
from app.search_terms import APPEARANCE, reward_matches, reward_type

NOW = datetime(2026, 12, 7, 3, 10, tzinfo=UTC)


@pytest.mark.parametrize("role", ["own", "shared", "context"])
@pytest.mark.parametrize(
    "question,explicit",
    [
        ("「甲乙」在哪裡拿？", True),
        ("「甲乙」或「丙丁」", True),
        ("甲乙在哪裡拿？", False),
        ("「甲」在哪裡拿？", False),
        ("「椅子」在哪裡拿？", False),
    ],
)
def test_quoted_official_names_use_the_existing_batch_query(
    web, role, question, explicit
):
    _, methods = site.catalog(web.conn, NOW)
    mid = web.context["method_id"]
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="獎勵甲乙、丙丁、椅子")
    )
    web.conn.execute(
        m.method_blocks.update()
        .where(m.method_blocks.c.method_id == mid)
        .values(role=role)
    )
    links, blocks = m.method_blocks, m.activity_blocks
    eligible = set(
        web.conn.execute(
            sa.select(links.c.method_id)
            .join(
                blocks,
                sa.and_(
                    links.c.activity_id == blocks.c.activity_id,
                    links.c.activity_version_id == blocks.c.activity_version_id,
                    links.c.source_id == blocks.c.source_id,
                ),
            )
            .where(blocks.c.block_id == web.block, links.c.role.in_(["own", "shared"]))
        ).scalars()
    )
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(web.conn, "before_cursor_execute", capture)
    try:
        hits = site.keyword_methods(web.conn, question, methods)
        # Includes two fixed reads for review availability and latest versions.
        assert len(statements) == 14
        assert all(sql.lstrip().upper().startswith("SELECT") for sql in statements)
    finally:
        sa.event.remove(web.conn, "before_cursor_execute", capture)
    actual = next((r for r in hits if r["method_id"] == mid), {})
    assert actual.get("explicit_name_hit", False) is (explicit and role != "context")
    assert {r["method_id"] for r in hits if r["explicit_name_hit"]} == (
        eligible if explicit else set()
    )


def test_quoted_name_in_unlinked_official_block_is_not_a_hit(web):
    _, methods = site.catalog(web.conn, NOW)
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="官方獎勵甲乙")
    )
    web.conn.execute(m.method_blocks.delete())
    assert not site.keyword_methods(web.conn, "「甲乙」怎麼拿？", methods)


@pytest.mark.parametrize(
    "name,question,explicit",
    [
        ("紀念物甲交換券", "紀念物甲怎麼拿？", True),
        ("甲乙交換券", "甲乙", True),
        ("紀念物甲", "紀念物甲", True),
        ("甲交換券", "甲", False),
        ("甲乙交換券", "甲", False),
        ("椅子交換券", "椅子", False),
        ("機器人交換券", "機器人", False),
        ("其他交換券", "其他", False),
        ("紀念物甲交換券(30日)", "紀念物甲", True),
        ("交換券甲乙", "甲乙", False),
    ],
)
def test_reward_name_may_omit_only_terminal_exchange_ticket(
    web, name, question, explicit
):
    _, methods = site.catalog(web.conn, NOW)
    version = (
        web.conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == web.context["activity_id"]
            )
        )
        .mappings()
        .one()
    )
    web.conn.execute(
        m.rewards.insert().values(
            id="short-ticket-name",
            activity_id=version["activity_id"],
            activity_version_id=version["id"],
            snapshot_id=version["snapshot_id"],
            method_id=web.context["method_id"],
            name=name,
            search_context={"order": 0, "possible": False, "type": "其他"},
        )
    )
    hits = site.keyword_methods(web.conn, question, methods)
    actual = next((r for r in hits if r["method_id"] == web.context["method_id"]), {})
    assert actual.get("explicit_name_hit", False) is explicit


@pytest.mark.parametrize(
    "name", ["機器人交換券", "技能特效交換券", "角色選擇畫面交換券"]
)
def test_new_appearance_words_classify_rewards_before_growth_words(name):
    assert reward_type(name) == "外觀與收藏"
    assert reward_matches({"name": name}, "外觀")
    assert reward_matches({"name": name}, "點裝")


def test_keywords_sort_without_vector_distance_or_missing_vector_zero(monkeypatch):
    methods = {
        r["method_id"]: r
        for r in [
            row("ended", 0, state="已結束", date="2027-01-01"),
            row("old-active", 0.01, date="2026-01-01"),
            row("b-active", 0.9, date="2026-12-01"),
            row("a-active", 0.99, date="2026-12-01"),
        ]
    }
    monkeypatch.setattr(site, "catalog", lambda *a: ({}, methods))
    monkeypatch.setattr(
        site, "keyword_methods", lambda c, q, allowed, terms: list(allowed.values())
    )
    result = site.retrieve(
        None, "q", [methods["old-active"]], now=NOW, include_all=True
    )
    assert [r["method_id"] for r in result["results"]] == [
        "a-active",
        "b-active",
        "old-active",
        "ended",
    ]


def test_explicit_names_precede_category_hits_but_keep_all_category_methods(
    monkeypatch,
):
    methods = {f"m{i}": row(f"m{i}") for i in range(8)}
    methods["m6"].update(explicit_name_hit=True, state="已結束")
    methods["m7"].update(explicit_name_hit=True, state="仍可領獎")
    monkeypatch.setattr(site, "catalog", lambda *a: ({}, methods))
    monkeypatch.setattr(
        site, "keyword_methods", lambda c, q, allowed, terms: list(allowed.values())
    )
    found = site.retrieve(None, "指定椅子", [], now=NOW, include_all=True)
    assert [r["method_id"] for r in found["results"]] == [
        "m7",
        "m6",
        "m0",
        "m1",
        "m2",
        "m3",
        "m4",
        "m5",
    ]


@pytest.mark.parametrize("field", ["activity_title", "method_title"])
@pytest.mark.parametrize(
    "name,explicit",
    [("指名椅子任務", True), ("任務", True), ("椅子", False), ("椅", False)],
)
def test_full_activity_and_method_names_exclude_category_and_single_character(
    web, field, name, explicit
):
    _, methods = site.catalog(web.conn, NOW)
    mid = web.context["method_id"]
    methods[mid].update(activity_title="無關活動", method_title="無關方法")
    methods[mid][field] = name
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="獎勵椅子")
    )
    hits = site.keyword_methods(web.conn, name + "怎麼拿椅子", methods)
    assert (
        next(r for r in hits if r["method_id"] == mid)["explicit_name_hit"] is explicit
    )


@pytest.mark.parametrize(
    "question,unlimited",
    [
        ("椅子", True),
        ("外觀", True),
        ("點裝", True),
        ("機器人", True),
        ("特效", True),
        ("角色選擇畫面", True),
        ("成長與強化", True),
        ("貨幣與點數", True),
        ("其他", False),
        ("附加方塊", False),
        ("紀念物A", False),
    ],
)
def test_category_detection_and_all_names_before_vector_padding(
    monkeypatch, question, unlimited
):
    methods = {f"m{i}": row(f"m{i}") for i in range(9)}
    monkeypatch.setattr(site, "catalog", lambda *a: ({}, methods))
    monkeypatch.setattr(
        site, "keyword_methods", lambda c, q, allowed, terms: list(allowed.values())[:7]
    )
    result = site.retrieve(None, question, list(methods.values()), now=NOW)
    assert result["category_query"] is unlimited
    assert len(result["results"]) == (7 if unlimited else 5)
    assert len({r["method_id"] for r in result["results"]}) == len(result["results"])
    monkeypatch.setattr(
        site, "keyword_methods", lambda c, q, allowed, terms: list(allowed.values())[:2]
    )
    assert (
        len(site.retrieve(None, question, list(methods.values()), now=NOW)["results"])
        == 5
    )


@pytest.mark.parametrize(
    "word", ["勳章", "機器人", "特效", "角色選擇畫面", "名牌", "聊天戒指", "背景"]
)
def test_raw_appearance_fallback_matches_the_whole_category(web, word):
    _, methods = site.catalog(web.conn, NOW)
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="任務獎勵：" + word)
    )
    for question in ["外觀可以拿什麼？", "外觀點裝可以拿什麼？"]:
        assert web.context["method_id"] in {
            r["method_id"] for r in site.keyword_methods(web.conn, question, methods)
        }
    assert web.context["method_id"] not in {
        r["method_id"]
        for r in site.keyword_methods(web.conn, "點裝可以拿什麼？", methods)
    }


@pytest.mark.parametrize("name", ["一般槍交換券", "普通交換券"])
def test_weapons_and_generic_exchange_tickets_are_not_appearance(web, name):
    assert not APPEARANCE.search(name)
    assert reward_type(name) == "其他" and not reward_matches({"name": name}, "點裝")
    _, methods = site.catalog(web.conn, NOW)
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text=name)
    )
    assert not site.keyword_methods(web.conn, "外觀點裝", methods)


def test_home_filter_uses_current_classification_without_updating_cache(web):
    conn = web.conn
    version = (
        conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == web.context["activity_id"]
            )
        )
        .mappings()
        .one()
    )
    cache = {"order": 0, "possible": False, "type": "其他"}
    conn.execute(
        m.rewards.insert().values(
            id="new-appearance",
            activity_version_id=version["id"],
            activity_id=version["activity_id"],
            snapshot_id=version["snapshot_id"],
            method_id=web.context["method_id"],
            name="凱伊拉機器人交換券",
            search_context=cache,
        )
    )
    found = search_catalog(
        conn, reward_type="外觀與收藏", now=NOW, include_watches=False
    )
    assert any(
        r["reward"]["id"] == "new-appearance" and r["reward"]["type"] == "外觀與收藏"
        for r in found
    )
    assert (
        conn.scalar(
            sa.select(m.rewards.c.search_context).where(
                m.rewards.c.id == "new-appearance"
            )
        )
        == cache
    )
    assert reward_matches({"name": "角色選擇畫面交換券"}, "點裝")


@pytest.mark.parametrize(
    "category,chars,count,truncated",
    [(True, 100, 8, False), (True, 10000, 5, True), (False, 100, 5, False)],
)
def test_real_retriever_to_model_keeps_category_methods_and_respects_json_budget(
    monkeypatch, category, chars, count, truncated
):
    from app import qa_answer_cards

    monkeypatch.setattr(qa_answer_cards, "official_table_rows", lambda *a: [])
    rows = [{"activity_id": "a", "method_id": f"m{i}"} for i in range(8)]
    monkeypatch.setattr(
        player_qa,
        "hybrid_search",
        lambda *a, **kw: {
            "results": rows,
            "category_query": category,
            "name_hit": True,
            "top1_distance": None,
        },
    )

    def contexts(connection, *, methods):
        return [
            {
                "activity_id": r["activity_id"],
                "method_id": r["method_id"],
                "blocks": [
                    {
                        "id": r["method_id"],
                        "source_id": r["method_id"],
                        "text": "中" * chars,
                    }
                ],
            }
            for r in methods
        ]

    monkeypatch.setattr(player_qa, "evidence", contexts)
    retriever = player_qa.MethodRetriever(
        engine=SimpleNamespace(connect=lambda: nullcontext(None)),
        embeddings=None,
        model_name="fake",
        revision="fake",
        now=NOW,
        site_options={},
    )
    model = FakeChat(outputs=[answer(["m0"])], calls=[])
    result = player_qa.PlayerQA(
        retriever.engine, retriever, generator(model), NOW
    ).answer("外觀獎勵" if category else "指定獎勵名稱")
    sent = model.calls[0][0][1].content
    assert len(sent) <= site.MAX_CONTEXT_JSON_CHARS
    assert len([c for c in json.loads(sent)["contexts"] if c["blocks"]]) == count
    assert len(result["trace"]["provided_methods"]) == count
    assert result["trace"]["context_truncated"] is truncated
