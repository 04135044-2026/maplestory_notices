"""Card layout markup preserves history, notices, citations and snapshot rows."""

from copy import deepcopy

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_player_qa import answer
from test_site_qa import post
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import qa_answer_cards
from app.site_retrieval import catalog


def completed(web, text="一般問題"):
    web.model.outputs.append(answer([web.block], incomplete=True, reason="核對條件"))
    response = post(web, text)
    assert web.worker.run_once()
    url = response.headers["location"]
    row = dict(
        web.conn.execute(
            sa.select(m.qa_questions).where(
                m.qa_questions.c.id == url.rsplit("/", 1)[-1]
            )
        )
        .mappings()
        .one()
    )
    return url, row


def test_answer_terms_are_capped_escaped_highlighted_and_legacy_unchanged(web):
    url, row = completed(web)
    original = web.client.get(url).text
    assert 'class="qa-answer-terms"' not in original
    terms = ["one", "two", "three", "<img>"]
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text="one two three <img>\nunrelated")
    )
    data = deepcopy(row["answer"])
    data["facts"][0].update(text="one two three <img>", answer_terms=terms)
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=data)
    )
    soup = BeautifulSoup(web.client.get(url).text, "html.parser")
    card = soup.select_one(".qa-fact-sections .qa-answer-card")
    top = card.select_one(".qa-answer-terms")
    assert [p.get_text() for p in top.find_all("p", recursive=False)] == terms[:3]
    assert top.details.p.get_text() == "<img>"
    assert not top.details.has_attr("open")
    assert not card.select("img, script")
    assert [
        mark.get_text() for mark in card.select_one(".qa-original").select("mark")
    ] == ["one two three <img>"]
    assert "unrelated" in card.select_one(".qa-original").get_text()
    assert card.select_one(".qa-facts").get_text() == data["facts"][0]["text"]
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=row["answer"])
    )
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text=web.context["blocks"][0]["text"])
    )
    assert web.client.get(url).text == original


@pytest.mark.parametrize("category", ["外觀", "椅子"])
def test_category_list_is_collapsed_capped_escaped_and_old_answer_omits_list(
    web, category
):
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(
            kind="table",
            text="條件 | 外觀獎勵\n"
            + "\n".join(f"任務{i} | 椅子<img>{i}" for i in range(35)),
        )
    )
    url, row = completed(web, f"{category}獎勵？")
    page = web.client.get(url)
    soup = BeautifulSoup(page.text, "html.parser")
    disclosure = soup.select_one("details.qa-table-results")
    assert disclosure and not disclosure.has_attr("open")
    assert "不經模型，共" in disclosure.summary.get_text()
    assert "依獎勵分類整理；圖片中的獎勵不會列出" in disclosure.get_text()
    assert f"未拆解，依關鍵字比對，可能包含非{category}項目" in disclosure.get_text()
    if category == "椅子":
        assert "非外觀項目" not in disclosure.get_text()
    assert not disclosure.select("img")
    for card in disclosure.select(".qa-answer-card"):
        assert len(card.select(".qa-table-rows li")) == 30
        assert len(card.select(".qa-table-header")) == 1
        assert "還有 5 列" in card.select_one(".qa-table-overflow").get_text()
        assert card.select_one(".qa-card-title a")["href"].startswith("/activities/")
    legacy = deepcopy(row["answer"])
    legacy.pop("table_rows")
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=legacy)
    )
    old = BeautifulSoup(web.client.get(url).text, "html.parser")
    assert old.select(".qa-fact-sections .qa-answer-card")
    assert not old.select(".qa-table-results")


@pytest.mark.parametrize("methods_truncated", [False, True])
def test_reward_rows_and_original_fallback_keep_snapshot_fields_and_notices(
    web, methods_truncated
):
    url, row = completed(web, "椅子")
    aid = web.context["activity_id"]
    rows = [
        {
            "kind": "original",
            "activity_id": aid,
            "header": "排名 | 獎勵",
            "text": "第 2 名 | 豪華椅子箱 | 1",
        },
        {
            "kind": "reward",
            "activity_id": aid,
            "name": "雪花椅子<img>",
            "quantity": 1,
            "condition": "階段 3<script>",
        },
        {
            "kind": "reward",
            "activity_id": aid,
            "name": "暖爐椅子",
            "quantity": None,
            "condition": None,
        },
    ]
    data = {
        **row["answer"],
        "table_rows": rows,
        "methods_truncated": methods_truncated,
        "context_truncated": True,
    }
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=data)
    )
    soup = BeautifulSoup(web.client.get(url).text, "html.parser")
    assert "部分原文因長度未提供" in soup.get_text()
    assert ("部分活動因長度未提供" in soup.get_text()) is methods_truncated
    assert "部分活動原文因長度未提供" not in soup.get_text()
    disclosure = soup.select_one(".qa-table-results")
    assert not disclosure.select("img, script")
    assert [e.get_text() for e in disclosure.select(".qa-reward-name")] == [
        "雪花椅子<img>",
        "暖爐椅子",
    ]
    assert [e.get_text() for e in disclosure.select(".qa-reward-quantity")] == ["×1"]
    assert disclosure.select_one(".qa-reward-condition").get_text() == "階段 3<script>"
    assert len(disclosure.select(".qa-table-original-notice")) == 1
    assert "第 2 名 | 豪華椅子箱 | 1" in disclosure.get_text()
    card = disclosure.select_one(".qa-answer-card")
    ordered = card.select(
        ".qa-reward-row, .qa-table-original-notice, .qa-table-header, "
        ".qa-table-rows li:not(.qa-reward-row)"
    )
    assert [element.get("class", []) for element in ordered] == [
        ["qa-reward-row"],
        ["qa-reward-row"],
        ["qa-table-original-notice"],
        ["qa-table-header"],
        [],
    ]
    assert ordered[-1].get_text() == "第 2 名 | 豪華椅子箱 | 1"
    # A saved legacy answer with rows but no kind/flag retains its original copy.
    legacy = {
        **data,
        "table_rows": [{k: v for k, v in rows[0].items() if k != "kind"}],
    }
    legacy.pop("methods_truncated")
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=legacy)
    )
    old = BeautifulSoup(web.client.get(url).text, "html.parser")
    assert "部分活動原文因長度未提供" in old.get_text()
    assert "以下直接取自公告表格" in old.get_text()
    assert not old.select(".qa-table-original-notice, .qa-reward-name")


def test_notices_precede_cards_and_originals_are_per_card(web):
    url, row = completed(web)
    data = {**row["answer"], "invalid_fact_count": 2, "context_truncated": True}
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=data)
    )
    page = web.client.get(url)
    soup = BeautifulSoup(page.text, "html.parser")
    assert page.text.index("部分活動原文因長度未提供") < page.text.index(
        'class="qa-fact-sections"'
    )
    assert page.text.index("資料可能不完整") < page.text.index(
        'class="qa-fact-sections"'
    )
    assert page.text.index("已略過 2 條") < page.text.index('class="qa-fact-sections"')
    card = soup.select_one(".qa-fact-sections .qa-answer-card")
    assert not card.select_one(".state-badge.status-active")
    assert card.select_one("details.qa-citation")
    assert not card.select_one("details.qa-citation").has_attr("open")
    assert (
        web.context["blocks"][0]["text"] in card.select_one(".qa-original").get_text()
    )
    assert not soup.select(".qa-table-results")


def test_all_scope_has_both_sections_and_retains_badges(web, monkeypatch):
    url, row = completed(web)
    metadata, methods = catalog(web.conn, row["now"])
    a, b = list(metadata)[:2]
    metadata[b] = {**metadata[b], "state": "已結束", "published_date": "2027-01-01"}
    monkeypatch.setattr(qa_answer_cards, "catalog", lambda c, now: (metadata, methods))
    blocks = (
        web.conn.execute(sa.select(m.original_blocks.c.id).limit(2)).scalars().all()
    )
    data = {
        "facts": [
            {"text": "active", "block_ids": [blocks[0]]},
            {"text": "ended", "block_ids": [blocks[1]]},
        ],
        "citations": [
            {"activity_id": a, "method_id": None, "block_id": blocks[0]},
            {"activity_id": b, "method_id": None, "block_id": blocks[1]},
        ],
    }
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == row["id"])
        .values(answer=data, include_all=True)
    )
    soup = BeautifulSoup(web.client.get(url).text, "html.parser")
    sections = soup.select(".qa-fact-sections .qa-card-section")
    assert [s.h2.get_text() for s in sections] == ["可以取得", "已結束／尚未開始"]
    assert sections[1].select_one(".qa-answer-card.ended .state-badge.status-ended")


def test_refusal_has_retry_and_no_empty_card_headings(web):
    web.model.outputs.append(answer(None))
    response = post(web, "完全未知的一般題")
    assert web.worker.run_once()
    soup = BeautifulSoup(
        web.client.get(response.headers["location"]).text, "html.parser"
    )
    assert "官方公告中找不到答案" in soup.get_text()
    assert soup.select_one('form[action$="/expand"]')
    assert not soup.select(".qa-card-section, .qa-table-results")
