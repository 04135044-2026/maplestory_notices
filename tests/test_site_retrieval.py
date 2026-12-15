"""Website scope and ranking remain separate from frozen retrieval evaluation."""

import json
import math
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic import command
from test_player_qa import answer
from test_site_qa import post
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import site_retrieval as site
from app.qa_store import used_today
from app.search_terms import SearchTerms

NOW = datetime(2026, 12, 6, tzinfo=UTC)


def row(mid, distance=0.1, state="進行中", date="2026-12-01", aid="a", notice="n"):
    return {
        "activity_id": aid,
        "method_id": mid,
        "distance": distance,
        "state": state,
        "published_date": date,
        "notice_id": notice,
    }


@pytest.mark.parametrize("offset,first", [(0, "new"), (-1, "new"), (1, "old")])
def test_similar_distance_inclusive_boundary(offset, first):
    edge = 0.125 + site.SIMILAR_DISTANCE
    if offset:
        edge = math.nextafter(edge, math.inf if offset > 0 else -math.inf)
    rows = [row("old", 0.125, date="2025-01-01"), row("new", edge)]
    assert site.order_candidates(rows)[0]["method_id"] == first
    assert site.SIMILAR_DISTANCE == 0.02


def test_scope_dedup_name_priority_no_outside_padding(monkeypatch):
    methods = {
        r["method_id"]: r
        for r in [
            row("active", 0.4),
            row("claim", 0.3, "仍可領獎"),
            row("ended", 0.01, "已結束"),
            row("future", 0.001, "尚未開始"),
        ]
    }
    monkeypatch.setattr(site, "catalog", lambda *a: ({}, methods))
    monkeypatch.setattr(
        site,
        "keyword_methods",
        lambda c, q, allowed, terms: [methods["claim"]] if "claim" in allowed else [],
    )
    vectors = list(methods.values())
    default = site.retrieve(None, "q", vectors, now=NOW)
    assert [r["method_id"] for r in default["results"]] == ["claim", "active"]
    all_states = site.retrieve(None, "q", vectors, now=NOW, include_all=True)
    assert len(all_states["results"]) == 4
    assert all_states["results"][0]["method_id"] == "claim"
    assert {r["method_id"] for r in all_states["results"]} == set(methods)


def test_same_notice_current_always_first_and_scope(monkeypatch):
    activities = {
        r["activity_id"]: r
        for r in [
            row(None, aid="current", state="已結束"),
            row(None, aid="old", date="2026-01-01"),
            row(None, aid="new"),
            row(None, aid="future", state="尚未開始"),
            row(None, aid="other", notice="other"),
        ]
    }
    monkeypatch.setattr(site, "catalog", lambda *a: (activities, {}))
    assert [
        r["activity_id"] for r in site.activity_targets(None, "current", now=NOW)
    ] == ["current", "new", "old"]
    assert len(site.activity_targets(None, "current", now=NOW, include_all=True)) == 4


def test_close_states_then_newest_but_large_distance_stays_relevant():
    ranked = site.order_candidates(
        [
            row("ended", 0.1, "已結束", "2026-12-05"),
            row("active-old", 0.11, "進行中", "2026-01-01"),
            row("claim-new", 0.12, "仍可領獎", "2026-12-01"),
            row("far", 0.5, "進行中", "2026-12-06"),
        ]
    )
    assert [r["method_id"] for r in ranked] == [
        "claim-new",
        "active-old",
        "ended",
        "far",
    ]


def test_scope_migration_preserves_legacy_all_states(summary_db):
    conn, _, config, _ = summary_db
    command.downgrade(config, "0019_site_player_qa")
    conn.execute(
        m.qa_questions.insert().values(
            id="legacy",
            question="old",
            status="done",
            asked_at=NOW,
            now=NOW,
            key_source="網站",
        )
    )
    command.upgrade(config, "head")
    assert (
        conn.scalar(
            sa.select(m.qa_questions.c.include_all).where(
                m.qa_questions.c.id == "legacy"
            )
        )
        is True
    )
    conn.execute(
        m.qa_questions.insert().values(
            id="new",
            question="new",
            status="pending",
            asked_at=NOW,
            now=NOW,
            key_source="網站",
        )
    )
    assert (
        conn.scalar(
            sa.select(m.qa_questions.c.include_all).where(m.qa_questions.c.id == "new")
        )
        is False
    )


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_exact_sent_json_limit_and_whole_blocks(extra):
    context = {
        "activity_id": "current",
        "method_id": None,
        "blocks": [{"id": "b", "text": ""}],
    }

    def payload(values):
        return json.dumps(
            {"now": NOW.isoformat(), "question": "椅子？", "contexts": values},
            ensure_ascii=False,
        )

    context["blocks"][0]["text"] = "中" * (
        site.MAX_CONTEXT_JSON_CHARS - len(payload([context])) + extra
    )
    limited, truncated = site.limit_contexts([context], "椅子？", NOW)
    assert len(payload(limited)) <= 60_000
    assert truncated == (extra > 0)
    assert limited[0]["blocks"] == ([] if extra > 0 else context["blocks"])


def test_current_activity_consumes_budget_before_siblings(monkeypatch):
    contexts = [
        {"activity_id": aid, "blocks": [{"id": aid, "text": "x" * 40}]}
        for aid in ["current", "sibling"]
    ]
    size = len(
        json.dumps(
            {"now": NOW.isoformat(), "question": "q", "contexts": contexts[:1]},
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr(site, "MAX_CONTEXT_JSON_CHARS", size)
    limited, truncated = site.limit_contexts(contexts, "q", NOW)
    assert truncated and limited == contexts[:1]


def test_keyword_names_alias_category_single_character_and_constant_queries(web):
    conn = web.conn
    activities, methods = site.catalog(conn, NOW)
    version = (
        conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == web.context["activity_id"]
            )
        )
        .mappings()
        .one()
    )
    reward = {
        "id": "reward-test",
        "activity_id": version["activity_id"],
        "activity_version_id": version["id"],
        "snapshot_id": version["snapshot_id"],
        "method_id": next(
            mid
            for mid, r in methods.items()
            if r["activity_id"] == version["activity_id"]
        ),
        "name": "original",
        "search_context": {"order": 0, "type": "外觀與收藏", "possible": False},
    }
    conn.execute(m.rewards.insert().values(**reward))
    conn.execute(
        m.rewards.update()
        .where(m.rewards.c.id == reward["id"])
        .values(name="紀念椅子", category="服裝")
    )
    mid = reward["method_id"]
    assert mid in {
        r["method_id"] for r in site.keyword_methods(conn, "紀念椅子怎麼拿？", methods)
    }
    assert mid in {
        # Issue 56 gives 套服 a fine-category meaning on the loaded path;
        # keep this historical alias assertion on the unloaded path.
        r["method_id"]
        for r in site.keyword_methods(conn, "套服哪裡拿？", methods, SearchTerms())
    }
    assert not site.keyword_methods(conn, "椅", methods)
    other = next(mid for mid in methods if mid != reward["method_id"])
    conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="其他椅子獎勵")
    )
    exact = site.keyword_methods(conn, "紀念椅子怎麼拿？", methods)
    assert reward["method_id"] in {r["method_id"] for r in exact}
    assert next(r for r in exact if r["method_id"] == reward["method_id"])[
        "explicit_name_hit"
    ]
    assert len(exact) > 1  # A category word retains all category hits.
    conn.execute(
        m.rewards.update().where(m.rewards.c.id == reward["id"]).values(name="紀念物甲")
    )
    exact = site.keyword_methods(conn, "紀念物甲怎麼拿？", methods)
    assert {r["method_id"] for r in exact} == {reward["method_id"]}
    assert other not in {r["method_id"] for r in exact}
    statements = []

    def capture(c, cursor, sql, *args):
        if sql.lstrip().startswith("SELECT"):
            statements.append(sql)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        counts = []
        for many in (False, True):
            if many:
                conn.execute(
                    m.rewards.insert(),
                    [{**reward, "id": f"extra-{i}"} for i in range(100)],
                )
            statements.clear()
            site.retrieve(conn, "椅子外觀點裝怎麼拿？", [], now=NOW)
            counts.append(len(statements))
        assert counts[0] == counts[1]
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)


def test_official_reward_table_keyword_without_normalized_reward_rows(web):
    _, methods = site.catalog(web.conn, NOW)
    assert web.conn.scalar(sa.select(sa.func.count()).select_from(m.rewards)) == 0
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="任務獎勵：紀念椅子")
    )
    hits = site.keyword_methods(web.conn, "椅子要去哪裡拿？", methods)
    assert web.context["method_id"] in {r["method_id"] for r in hits}


def test_expand_new_question_scope_quota_and_truncation_notice(web):
    assert 'name="include_all"' in web.client.get("/qa").text
    web.model.outputs.append(answer())
    response = post(web, "椅子要去哪裡拿？")
    url = response.headers["location"]
    assert web.worker.run_once()
    assert "搜尋範圍：進行中、仍可領獎" in web.client.get(url).text
    assert "/expand" in web.client.get(url).text
    expanded = web.client.post(
        url + "/expand", data={"action": "expand"}, follow_redirects=False
    )
    assert expanded.status_code == 303 and expanded.headers["location"] != url
    qid = expanded.headers["location"].split("/")[-1]
    assert conn_row(web, qid)["include_all"] is True
    assert used_today(web.conn, web.tick[0]) == 2
    assert (
        web.client.post(
            expanded.headers["location"] + "/expand", data={"action": "expand"}
        ).status_code
        == 409
    )
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == qid)
        .values(answer={"context_truncated": True}, status="done", refused=True)
    )
    page = web.client.get(expanded.headers["location"]).text
    assert "部分活動原文因長度未提供" in page and "/expand" not in page
    assert "搜尋範圍：全部活動" in page
    assert (
        web.client.post("/qa", data={"question": "q", "include_all": "bad"}).status_code
        == 422
    )


def conn_row(web, qid):
    return (
        web.conn.execute(sa.select(m.qa_questions).where(m.qa_questions.c.id == qid))
        .mappings()
        .one()
    )
