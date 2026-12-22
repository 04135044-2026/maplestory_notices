"""Category lists preserve method coverage, canonical citations and legacy QA."""

import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from langchain_core.documents import Document
from test_player_qa import FakeChat, answer, generator
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import player_qa
from app import site_retrieval as site
from app.qa_category_contexts import (
    PROMPT_SUFFIX,
    assemble_contexts,
    category_contexts,
    grouped_rewards,
    grouped_tables,
    human_json,
)
from app.search_terms import SearchTerms, normalize_name
from maintenance.qa_category_measure import (
    QUESTION_FILE,
    QUESTIONS_SHA256,
    measure_case,
)

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def contexts(count=3, chars=100):
    return [
        {
            "activity_id": "a",
            "method_id": f"m{i}",
            "activity_name": "活動",
            "method_name": f"方法{i}",
            "blocks": [{"id": f"b{i}", "source_id": f"s{i}", "text": "中" * chars}],
        }
        for i in range(count)
    ]


def material(values):
    return [
        {
            "context": {
                **c,
                "blocks": [],
                "reward_list": grouped_rewards(
                    [
                        {
                            "name": "椅子",
                            "quantity": "1",
                            "condition": "第三階段",
                            "group": "累積",
                            "block_id": c["blocks"][0]["id"],
                        }
                    ]
                ),
                "table_rows": [],
            },
            "rows": [
                {
                    "kind": "reward",
                    "activity_id": c["activity_id"],
                    "method_id": c["method_id"],
                    "reward_id": f"r{i}",
                    "block_id": c["blocks"][0]["id"],
                    "name": "椅子",
                    "quantity": "1",
                    "condition": "第三階段",
                }
            ],
        }
        for i, c in enumerate(values)
    ]


def test_first_pass_preserves_every_method_when_raw_blocks_do_not_fit():
    values = contexts(chars=60_000)
    result = assemble_contexts(values, material(values), "椅子", NOW)
    assert len(result["contexts"]) == 3
    assert all(c["reward_list"] and not c["blocks"] for c in result["contexts"])
    assert result["trace"] == {
        "context_truncated": True,
        "methods_truncated": False,
        "reward_list_count": 3,
        "unmapped_reward_count": 0,
    }
    assert set(result["allowed"]) == {"b0", "b1", "b2"}
    assert len(human_json(result["contexts"], "椅子", NOW)) <= 60_000


def test_first_pass_is_atomic_and_reports_method_truncation(monkeypatch):
    values = contexts()
    entries = material(values)
    limit = len(human_json([entries[0]["context"]], "椅子", NOW))
    monkeypatch.setattr(site, "MAX_CONTEXT_JSON_CHARS", limit)
    result = assemble_contexts(values, entries, "椅子", NOW)
    assert len(result["contexts"]) == len(result["table_rows"]) == 1
    assert result["contexts"][0]["reward_list"] == entries[0]["context"]["reward_list"]
    assert result["trace"]["methods_truncated"]
    assert result["trace"]["context_truncated"]
    assert set(result["allowed"]) == {"b0"}


def test_exact_human_json_boundary_does_not_split_blocks(monkeypatch):
    values = contexts(1)
    full = [{**material(values)[0]["context"], "blocks": values[0]["blocks"]}]
    limit = len(human_json(full, "椅子", NOW))
    monkeypatch.setattr(site, "MAX_CONTEXT_JSON_CHARS", limit)
    result = assemble_contexts(values, material(values), "椅子", NOW)
    assert result["contexts"] == full
    assert not result["trace"]["context_truncated"]
    monkeypatch.setattr(site, "MAX_CONTEXT_JSON_CHARS", limit - 1)
    result = assemble_contexts(values, material(values), "椅子", NOW)
    assert result["contexts"][0]["blocks"] == []
    assert result["trace"]["context_truncated"]


def test_shared_block_text_is_sent_once_but_citations_keep_each_owner():
    values = contexts(2)
    values[1]["blocks"] = values[0]["blocks"]
    result = assemble_contexts(values, material(values), "椅子", NOW)
    assert sum(len(c["blocks"]) for c in result["contexts"]) == 1
    assert len(result["allowed"]["b0"]) == 2
    entries = material(values)
    entries[1]["rows"] = entries[0]["rows"]
    assert len(assemble_contexts(values, entries, "椅子", NOW)["table_rows"]) == 1


def test_oversized_question_is_rejected_before_any_method():
    with pytest.raises(ValueError, match="Question exceeds"):
        assemble_contexts([], [], "中" * 60_000, NOW)


def test_grouped_reward_columns_preserve_missing_quantity_and_item_counts():
    values = contexts(1, 60_000)
    entries = material(values)
    items = [
        {"block_id": "b0", "name": "椅子甲", "quantity": None, "condition": "階段 3"},
        {"block_id": "b0", "name": "椅子乙", "quantity": "2", "condition": None},
        {"block_id": "b1", "name": "椅子丙", "quantity": None, "condition": None},
    ]
    grouped = grouped_rewards(items)
    assert grouped == [
        {"block_id": "b0", "items": [["椅子甲", None, "階段 3"], ["椅子乙", "2"]]},
        {"block_id": "b1", "items": [["椅子丙"]]},
    ]
    entries[0]["context"]["reward_list"] = grouped
    result = assemble_contexts(values, entries, "椅子", NOW)
    assert result["trace"]["reward_list_count"] == 3
    assert result["table_rows"] == entries[0]["rows"]
    assert set(result["allowed"]) == {"b0"}


def insert_reward(web, identity, name, source_id):
    context = web.context
    version = (
        web.conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == context["activity_id"]
            )
        )
        .mappings()
        .one()
    )
    web.conn.execute(
        m.rewards.insert().values(
            id=identity,
            name=name,
            activity_id=context["activity_id"],
            method_id=context["method_id"],
            activity_version_id=version["id"],
            snapshot_id=version["snapshot_id"],
            source_id=source_id,
            quantity="1",
            condition="階段 3",
            group_name="累積獎勵",
        )
    )


def table_context(web):
    web.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(
            kind="table", text="階段 | 獎勵 | 數量\n3 | 雪花椅子 | 1\n4 | 普通物品 | 1"
        )
    )
    return [
        {
            **web.context,
            "blocks": [
                {
                    **web.context["blocks"][0],
                    "text": "階段 | 獎勵 | 數量\n3 | 雪花椅子 | 1\n4 | 普通物品 | 1",
                }
            ],
        }
    ]


def test_current_rewards_have_priority_and_not_item_never_leaks_into_lists(web):
    values = table_context(web)
    bid = values[0]["blocks"][0]
    insert_reward(web, "issue50-chair", "雪花椅子", bid["source_id"])
    insert_reward(web, "issue50-not-item", "椅子活動說明", bid["source_id"])
    insert_reward(web, "issue50-unmapped", "無來源椅子", None)
    terms = SearchTerms(
        classes={
            normalize_name("椅子活動說明"): {"fine": "其他", "not_item": True},
        }
    )
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(web.conn, "before_cursor_execute", capture)
    try:
        result = category_contexts(web.conn, "椅子", values, terms, NOW)
    finally:
        sa.event.remove(web.conn, "before_cursor_execute", capture)
    assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
    items = result["contexts"][0]["reward_list"]
    assert items[0]["items"] == [["雪花椅子", "1", "階段 3"]]
    assert items[0]["block_id"] == bid["id"]
    assert "group" not in items[0]
    assert result["contexts"][0]["table_rows"] == []
    assert result["trace"]["unmapped_reward_count"] == 1
    assert result["trace"]["reward_list_count"] == 1
    assert [r["name"] for r in result["table_rows"]] == ["雪花椅子"]


def test_undisassembled_table_rows_keep_headers_and_canonical_block(web):
    values = table_context(web)
    result = category_contexts(web.conn, "椅子", values, SearchTerms(), NOW)
    assert result["contexts"][0]["reward_list"] == []
    assert result["contexts"][0]["table_rows"] == [
        {
            "block_id": web.block,
            "header": "階段 | 獎勵 | 數量",
            "rows": ["3 | 雪花椅子 | 1"],
        }
    ]
    assert result["table_rows"][0]["kind"] == "original"
    assert result["table_rows"][0]["row_index"] == 1
    measured = measure_case(web.conn, values, "椅子", SearchTerms(), NOW)
    assert measured["metrics"]["original_row_count"] == 1
    assert measured["metrics"]["new_provided_methods"] == 1


def test_multiple_original_rows_share_header_but_keep_row_count_and_citations(web):
    values = table_context(web)
    values[0]["blocks"][0]["text"] += "\n5 | 暖爐椅子 | 2"
    result = category_contexts(web.conn, "椅子", values, SearchTerms(), NOW)
    rows = result["table_rows"]
    assert len(rows) == 2
    assert result["contexts"][0]["table_rows"] == grouped_tables(rows)
    assert result["contexts"][0]["table_rows"][0]["rows"] == [
        "3 | 雪花椅子 | 1",
        "5 | 暖爐椅子 | 2",
    ]
    assert set(result["allowed"]) == {web.block}
    measured = measure_case(web.conn, values, "椅子", SearchTerms(), NOW)
    assert measured["metrics"]["original_row_count"] == 2


def test_reward_source_maps_to_current_activity_even_without_a_method_raw_link(web):
    values = table_context(web)
    block = values[0]["blocks"][0]
    insert_reward(web, "issue50-unlinked", "來源椅子", block["source_id"])
    values[0]["blocks"] = []
    result = category_contexts(web.conn, "椅子", values, SearchTerms(), NOW)
    assert result["trace"]["unmapped_reward_count"] == 0
    assert result["contexts"][0]["reward_list"][0]["block_id"] == block["id"]
    assert result["allowed"][block["id"]][0]["source_id"] == block["source_id"]
    web.conn.execute(
        m.activities.update()
        .where(m.activities.c.id == web.context["activity_id"])
        .values(result_fingerprint="f" * 64)
    )
    stale = category_contexts(web.conn, "椅子", values, SearchTerms(), NOW)
    assert stale["contexts"][0]["reward_list"] == []
    assert stale["allowed"] == {}


@pytest.mark.parametrize(
    "question,site_options,activity_id",
    [
        ("指定獎勵名稱", {}, None),
        ("椅子", None, None),
        ("椅子", {}, "a"),
    ],
)
def test_opt_in_does_not_change_ineligible_human_json_or_qa_v1(
    monkeypatch, question, site_options, activity_id
):
    values = contexts(1)
    engine = SimpleNamespace(connect=lambda: nullcontext(None))
    retriever = SimpleNamespace(
        site_options=site_options,
        invoke=lambda q: [Document(page_content=json.dumps(values), metadata={})],
    )
    monkeypatch.setattr(player_qa, "load_terms", lambda c: SearchTerms())
    monkeypatch.setattr(player_qa, "evidence", lambda *a, **kw: values)
    monkeypatch.setattr(site, "activity_targets", lambda *a, **kw: [])
    from app import qa_answer_cards

    monkeypatch.setattr(qa_answer_cards, "official_table_rows", lambda *a: [])
    outputs, sent = [], []
    for enabled, qa_v3 in ((False, False), (True, False), (True, True)):
        model = FakeChat(outputs=[answer(["b0"])], calls=[])
        outputs.append(
            player_qa.PlayerQA(
                engine,
                retriever,
                generator(model),
                NOW,
                category_lists=enabled,
                qa_v3=qa_v3,
            ).answer(question, activity_id)
        )
        sent.append([m.content for m in model.calls[0][0]])
    for output in outputs:
        output["trace"].pop("generation_attempts")
    assert outputs[0] == outputs[1] == outputs[2]
    assert sent[0] == sent[1] == sent[2]
    assert sent[0][0] == player_qa.PROMPT
    assert sent[0][1] == human_json(values, question, NOW)
    assert outputs[1]["metadata"]["prompt_version"] == "qa-v1"


def test_qa_v2_uses_list_only_citations_and_rejects_unprovided_blocks(monkeypatch):
    from app import qa_category_contexts as lists

    values = contexts(2, 60_000)
    pack = assemble_contexts(values, material(values), "椅子", NOW)
    monkeypatch.setattr(lists, "category_contexts", lambda *a: pack)
    monkeypatch.setattr(player_qa, "load_terms", lambda c: SearchTerms())
    engine = SimpleNamespace(connect=lambda: nullcontext(None))
    retriever = SimpleNamespace(
        site_options={},
        invoke=lambda q: [Document(page_content=json.dumps(values), metadata={})],
    )
    model = FakeChat(
        outputs=[
            answer(
                refused=False,
                incomplete=False,
                facts=[
                    {"text": "雪花椅子", "block_ids": ["b1"]},
                    {"text": "猜測", "block_ids": ["not-provided"]},
                ],
            )
        ],
        calls=[],
    )
    result = player_qa.PlayerQA(
        engine, retriever, generator(model), NOW, category_lists=True
    ).answer("椅子")
    assert result["facts"] == [
        {"text": "雪花椅子", "block_ids": ["b1"], "answer_terms": []}
    ]
    assert result["trace"]["invalid_block_ids"] == ["not-provided"]
    assert result["trace"]["invalid_fact_count"] == 1
    invalid = result["trace"]["model_citations"][-1]
    assert invalid["activity_id"] is None and invalid["source_id"] is None
    assert len(result["trace"]["provided_methods"]) == 2
    assert (
        result["metadata"]["prompt_version"]
        == result["trace"]["prompt_version"]
        == "qa-v2"
    )
    assert model.calls[0][0][0].content == player_qa.PROMPT + PROMPT_SUFFIX
    assert model.calls[0][0][1].content == human_json(pack["contexts"], "椅子", NOW)


def test_approved_question_set_is_frozen():
    assert (
        QUESTIONS_SHA256
        == "533f3e720019095b63e7c1e014d0a760c807797c94f4eb0a882f1036b50663e0"
    )
    assert hashlib.sha256(QUESTION_FILE.read_bytes()).hexdigest() == QUESTIONS_SHA256
