"""Activity grouping and saved official rows use only test data and fake models."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from test_player_qa import answer
from test_qa_category_contexts import insert_reward
from test_site_qa import post
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import qa_answer_cards as cards
from app.player_qa import PROMPT
from app.qa_category_contexts import PARTIAL_ANSWER_SUFFIX, PROMPT_SUFFIX
from app.qa_evidence import evidence
from app.qa_store import answer_view
from app.search import search_catalog

NOW = datetime(2026, 12, 7, tzinfo=UTC)


def contexts(web, text, *, whole=False):
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text=text, kind="table")
    )
    return evidence(
        web.conn,
        methods=[
            {
                "activity_id": web.context["activity_id"],
                "method_id": None if whole else web.context["method_id"],
            }
        ],
        whole_activities=whole,
    )


@pytest.mark.parametrize("role", ["own", "shared", "context"])
def test_appearance_matches_rows_not_headers_weapons_or_unprovided_blocks(web, role):
    provided = contexts(
        web,
        "條件 | 外觀獎勵\n2次 | 普通的槍交換券\n"
        "4次 | 凱伊拉機器人交換券\n390秒 | 烏龜勳章交換券",
    )
    web.conn.execute(
        m.method_blocks.update()
        .where(m.method_blocks.c.method_id == web.context["method_id"])
        .values(role=role)
    )
    original = deepcopy(provided)
    rows = cards.official_table_rows(web.conn, "外觀點裝", provided * 2)
    assert [r["text"] for r in rows] == (
        []
        if role == "context"
        else ["4次 | 凱伊拉機器人交換券", "390秒 | 烏龜勳章交換券"]
    )
    assert all(r["header"] == "條件 | 外觀獎勵" for r in rows)
    assert original == provided
    assert not cards.official_table_rows(
        web.conn, "外觀", [{**provided[0], "blocks": []}]
    )


def test_other_categories_are_literal_and_whole_activity_uses_only_links(web):
    provided = contexts(
        web, "條件 | 獎勵\n任務甲 | 椅子交換券\n任務乙 | 機器人交換券", whole=True
    )
    rows = cards.official_table_rows(web.conn, "椅子要怎麼拿", provided)
    assert [r["text"] for r in rows] == ["任務甲 | 椅子交換券"]
    assert all(r["method_id"] for r in rows)
    web.conn.execute(m.method_blocks.delete())
    assert not cards.official_table_rows(web.conn, "椅子", provided)
    assert not cards.official_table_rows(None, "其他", provided)
    assert not cards.official_table_rows(None, "一般問題", provided)


def test_save_all_rows_but_display_thirty_with_one_header(web):
    provided = contexts(
        web, "條件 | 獎勵\n" + "\n".join(f"任務{i} | 椅子{i}" for i in range(35))
    )
    rows = cards.official_table_rows(web.conn, "椅子", provided)
    assert len(rows) == 35
    grouped = cards.activity_cards(web.conn, [], rows, NOW)
    card = grouped["table_sections"][0]["cards"][0]
    assert len(card["rows"]) == 30 and card["remaining_rows"] == 5
    assert card["headers"] == ["條件 | 獎勵"]
    assert card["rows"][0]["text"] == "任務0 | 椅子0"


def test_group_first_fact_block_not_global_citation_order_and_use_question_clock(web):
    conn = web.conn
    activity_ids = (
        conn.execute(sa.select(m.activities.c.id).order_by(m.activities.c.id))
        .scalars()
        .all()
    )
    assert len(activity_ids) >= 2
    a, b = activity_ids[:2]
    block_ids = conn.execute(sa.select(m.original_blocks.c.id).limit(2)).scalars().all()
    x, y = block_ids
    row = {
        "question": "一般問題",
        "now": NOW,
        "answer": {
            "facts": [
                {"text": "B-first", "block_ids": [y, x]},
                {"text": "B-second", "block_ids": [y]},
                {"text": "A-fact", "block_ids": [x]},
            ],
            "citations": [
                {"activity_id": a, "method_id": None, "block_id": x},
                {"activity_id": b, "method_id": None, "block_id": y},
            ],
        },
    }
    for now in (NOW, datetime(2027, 2, 1, tzinfo=UTC)):
        row["now"] = now
        view = answer_view(conn, row)
        grouped = {
            c["activity_id"]: c for s in view["fact_sections"] for c in s["cards"]
        }
        assert [f["text"] for f in grouped[b]["facts"]] == ["B-first", "B-second"]
        assert [s["block_id"] for s in grouped[b]["sources"]] == [y, x]
        assert [f["text"] for f in grouped[a]["facts"]] == ["A-fact"]
        home = {
            r["activity_id"]: r
            for r in search_catalog(
                conn, now=now, for_display=True, include_watches=False
            )
        }
        for aid, card in grouped.items():
            assert card["state"] == home[aid]["state"]
            assert card["participation_text"] == home[aid]["participation_text"]
        assert view["fact_sections"][0]["title"] == (
            "可以取得" if now == NOW else "已結束／尚未開始"
        )
        assert not view["table_rows_available"] and not view["table_sections"]
    row["answer"]["table_rows"] = []
    assert not answer_view(conn, row)["table_rows_available"]
    row["question"] = "椅子"
    assert answer_view(conn, row)["table_rows_available"]


def test_card_order_is_state_date_activity_id_and_empty_sections_are_omitted():
    values = [
        {"activity_id": "z", "published_date": "2027-01-01", "state": "已結束"},
        {"activity_id": "b", "published_date": "2026-12-01", "state": "進行中"},
        {"activity_id": "a", "published_date": "2026-12-01", "state": "仍可領獎"},
        {"activity_id": "c", "published_date": "2026-11-01", "state": "進行中"},
        {"activity_id": "future", "published_date": "2026-12-01", "state": "尚未開始"},
    ]
    result = cards.sections(values)
    assert [[c["activity_id"] for c in s["cards"]] for s in result] == [
        ["a", "b", "c"],
        ["z", "future"],
    ]
    assert not cards.sections([])
    assert [s["title"] for s in cards.sections(values[1:4])] == ["可以取得"]


@pytest.mark.parametrize("scoped", [False, True])
def test_worker_saves_rows_without_changing_model_input_or_resnapshot_on_get(
    web, scoped
):
    contexts(web, "條件 | 獎勵\n任務 | 機器人交換券\n通關 | 勳章交換券")
    web.model.outputs.append(answer([web.block]))
    response = post(
        web,
        "外觀點裝可以拿什麼？",
        activity_id=web.context["activity_id"] if scoped else None,
    )
    assert web.worker.run_once()
    qid = response.headers["location"].split("/")[-1]
    saved = (
        web.conn.execute(sa.select(m.qa_questions).where(m.qa_questions.c.id == qid))
        .mappings()
        .one()
    )
    rows = saved["answer"]["table_rows"]
    activities = {r["activity_id"] for r in rows}
    assert len(rows) == 2 * len(activities) and activities
    payload = json.loads(web.model.calls[0][0][1].content)
    expected_keys = {"now", "question", "contexts"}
    if not scoped:
        expected_keys.add("category_scope")
        assert "外觀與收藏" in payload["category_scope"]
    assert set(payload) == expected_keys
    provided_ids = {block["id"] for c in payload["contexts"] for block in c["blocks"]}
    assert all(r["block_id"] in provided_ids for r in rows)
    assert any("table_rows" in c for c in payload["contexts"]) is (not scoped)
    assert ("methods_truncated" in saved["answer"]) is (not scoped)
    expected_prompt = (
        PROMPT if scoped else PROMPT + PROMPT_SUFFIX + PARTIAL_ANSWER_SUFFIX
    )
    assert web.model.calls[0][0][0].content == expected_prompt
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="已改變原文")
    )
    view = answer_view(web.conn, saved)
    assert view["table_activity_count"] == len(activities)
    for section in view["table_sections"]:
        for card in section["cards"]:
            assert [r["text"] for r in card["rows"]] == [
                r["text"] for r in rows if r["activity_id"] == card["activity_id"]
            ]
    assert len(web.model.calls) == 1


def test_site_worker_saves_reward_snapshot_and_reuses_thirty_row_card_limit(web):
    source_id = web.context["blocks"][0]["source_id"]
    for index in range(35):
        insert_reward(web, f"site-chair-{index:02}", f"雪花椅子{index}", source_id)
    web.conn.execute(
        m.rewards.update()
        .where(m.rewards.c.id.like("site-chair-%"))
        .values(search_context={"order": 0, "type": "外觀", "possible": False})
    )
    web.model.outputs.append(answer([web.block]))
    response = post(web, "椅子")
    assert web.worker.run_once()
    saved = (
        web.conn.execute(
            sa.select(m.qa_questions).where(
                m.qa_questions.c.id == response.headers["location"].rsplit("/", 1)[-1]
            )
        )
        .mappings()
        .one()
    )
    assert saved["status"] == "done", saved["error_message"]
    rows = saved["answer"]["table_rows"]
    assert len(rows) == 35
    assert all(r["kind"] == "reward" and r["quantity"] == "1" for r in rows)
    assert all(r["condition"] == "階段 3" for r in rows)
    assert saved["answer"]["methods_truncated"] is False
    assert "reward_list" in json.loads(web.model.calls[0][0][1].content)["contexts"][0]
    # Rendering uses the saved reward snapshot even when live rewards change.
    web.conn.execute(m.rewards.update().values(name="已修改"))
    view = answer_view(web.conn, saved)
    card = next(c for s in view["table_sections"] for c in s["cards"])
    assert len(card["rows"]) == 30 and card["remaining_rows"] == 5
    assert all(r["name"].startswith("雪花椅子") for r in card["rows"])
