"""Parenthetical search details remain visible; stripped rules stay line-local."""

import pytest
from test_site_qa import NOW
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app import site_retrieval as site
from app.search import search_catalog
from app.search_terms import contains_terms, normalize_name, reward_type
from app.term_store import load_terms


def test_general_reward_search_preserves_pre_issue_parenthetical_counts(summary_db):
    conn, *_ = summary_db
    names = [f"經驗值{i}倍券(30分)" for i in range(1, 6)]
    names += ["紀念物(永久)"]
    names += [f"寶物{i}(1個)交換券" for i in range(4)]
    names += [f"獎勵{i}1個" for i in range(3)]
    insert_rewards(conn, names)
    for query, count in [("30分", 5), ("永久", 1), ("1個", 7)]:
        actual = {
            r["reward"]["name"]
            for r in search_catalog(conn, query, now=NOW)
            if r["reward"]
        }
        expected = {name for name in names if query in name}
        assert actual == expected and len(actual) == count
    assert reward_type("禮物(椅子)", terms=load_terms(conn)) == "外觀與收藏"


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\u2028"])
def test_parentheses_never_consume_other_lines(separator):
    value = separator.join(["活動期間(12/4", "報名後", "可領)獎勵"])
    assert "報名後" in normalize_name(value)
    assert contains_terms(value, ["報名後"])
    assert not contains_terms("獎勵(報名後)", ["報名後"])
    assert normalize_name("核心（1個）交換券") == "核心交換券"


def test_parenthetical_titles_and_quoted_official_text_remain_searchable(web):
    aid, mid = web.context["activity_id"], web.context["method_id"]
    web.conn.execute(
        m.activities.update().where(m.activities.c.id == aid).values(title="活動(永久)")
    )
    web.conn.execute(
        m.methods.update().where(m.methods.c.id == mid).values(title="方法(30分)")
    )
    for query in ("永久", "30分"):
        assert search_catalog(web.conn, query, now=NOW)
    _, methods = site.catalog(web.conn, NOW)
    assert any(
        r["explicit_name_hit"]
        for r in site.keyword_methods(web.conn, "活動(永久)", methods)
    )
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="活動期間(12/4\n報名後\n可領)獎勵(永久)")
    )
    assert mid in {
        r["method_id"] for r in site.keyword_methods(web.conn, "「永久」", methods)
    }
    assert mid in {
        r["method_id"] for r in site.keyword_methods(web.conn, "「報名後」", methods)
    }
