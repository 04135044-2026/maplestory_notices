"""Span expansion and model-only evidence hashes use complete table rows."""

import json
from copy import deepcopy

import pytest
from test_player_qa import FakeChat, generator
from test_summary_content import context

from app.summary_content import prepare_input, summarize_method
from app.summary_sources import contexts_from_rows
from app.summary_tables import expand_cells


def cell(text, **spans):
    return {"text": text, **spans}


@pytest.mark.parametrize(
    "rows,expected",
    [
        (
            [[cell("幣7", rowspan=2), cell("獎勵甲")], [cell("獎勵乙")]],
            "幣7 | 獎勵甲\n〔同格〕幣7 | 獎勵乙",
        ),
        (
            [[cell("共用條件", colspan=2)], [cell("甲"), cell("乙")]],
            "共用條件 | 〔同格〕共用條件\n甲 | 乙",
        ),
        (
            [[cell("共用", rowspan=2, colspan=2), cell("甲")], [cell("乙")]],
            "共用 | 〔同格〕共用 | 甲\n〔同格〕共用 | 〔同格〕共用 | 乙",
        ),
        (
            [
                [cell("硬幣"), cell("階級")],
                [cell("7"), cell("一級")],
                [cell("碎片"), cell("成功率")],
                [cell("10"), cell("50%")],
            ],
            "硬幣 | 階級\n7 | 一級\n碎片 | 成功率\n10 | 50%",
        ),
        (
            [[cell("幣7", rowspan=999), cell("甲")], [cell("乙")]],
            "幣7 | 甲\n〔同格〕幣7 | 乙",
        ),
    ],
)
def test_spans_and_mid_table_headers_expand_without_mutating_rows(rows, expected):
    before = deepcopy(rows)
    assert expand_cells(rows) == expected
    assert rows == before


def table_block():
    return {
        "id": "B1",
        "text": "幣7 | 甲\n乙",
        "kind": "table",
        "structure": {"cells": [[cell("幣7", rowspan=2), cell("甲")], [cell("乙")]]},
    }


def test_cell_line_breaks_do_not_create_false_table_rows():
    assert (
        expand_cells([[cell("每週\n 一次", rowspan=2), cell("甲")], [cell("乙")]])
        == "每週 一次 | 甲\n〔同格〕每週 一次 | 乙"
    )


def test_only_nonempty_copied_cells_are_marked_in_any_column():
    rows = [
        [cell("20級"), cell("基本獎勵甲"), cell("共用獎勵", rowspan=2)],
        [cell("40級"), cell("基本獎勵乙")],
    ]
    assert (
        expand_cells(rows)
        == "20級 | 基本獎勵甲 | 共用獎勵\n40級 | 基本獎勵乙 | 〔同格〕共用獎勵"
    )
    assert "〔同格〕" not in expand_cells([[cell(" ", rowspan=2, colspan=2)], []])


def test_shared_cell_and_reward_heading_rules_are_sent_to_model():
    source = context([{"id": "b", "text": "進階者優惠：髮型移動"}])
    value = {
        "facts": [
            {"kind": "reward", "text": "髮型移動", "block_ids": ["b"]},
            {"kind": "condition", "text": "髮型移動屬於進階者優惠", "block_ids": ["b"]},
        ],
        "missing_information": "",
    }
    model = FakeChat(outputs=[value], calls=[])
    result = summarize_method(generator(model), source)
    prompt = model.calls[0][0][0].content
    assert "官方同一個合併儲存格" in prompt and "獎勵只計一次" in prompt
    assert "不因此列為待確認" in prompt and "輸出時不寫出〔同格〕標記" in prompt
    assert "取得條件或所屬階級、分類" in prompt
    assert "○○優惠：獎勵名稱" in prompt
    assert [f["kind"] for f in result["facts"]] == ["reward", "condition"]


def test_rendered_table_is_sent_and_hashed_not_the_lossy_text():
    block = table_block()
    source = context([block])
    model = FakeChat(
        outputs=[
            {
                "facts": [{"kind": "costs", "text": "幣7", "block_ids": ["B1"]}],
                "missing_information": "",
            }
        ],
        calls=[],
    )
    before = deepcopy(source)
    result = summarize_method(generator(model), source)
    sent = json.loads(model.calls[0][0][1].content)
    assert sent["blocks"] == [{"id": "B1", "text": "幣7 | 甲\n〔同格〕幣7 | 乙"}]
    assert result["input"] == sent and source == before
    source["blocks"][0]["structure"]["cells"][0][0]["text"] = "幣8"
    assert prepare_input(source)["input_hash"] != result["input_hash"]


def rows_context(block):
    activity = {
        "id": "a",
        "notice_id": "n",
        "title": "活動",
        "snapshot_id": "s",
        "source_fingerprint": "sf",
        "result_fingerprint": "rf",
        "needs_reanalysis": False,
    }
    version = {
        **activity,
        "id": "v",
        "activity_id": "a",
        "payload": {"method_ids": ["m"]},
        "note_context": {"source_order": ["B1"]},
    }
    return contexts_from_rows(
        [{"id": "n", "title": "公告"}],
        [activity],
        [version],
        [{"id": "m", "title": "方法"}],
        [
            {
                "method_id": "m",
                "activity_version_id": "v",
                "snapshot_id": "s",
                "source_id": "B1",
                "role": "own",
            }
        ],
        [{**block, "snapshot_id": "s", "source_id": "B1"}],
    )[0]


def test_source_split_and_input_hashes_follow_expanded_text():
    block = table_block()
    before = deepcopy(block)
    first = rows_context(block)
    assert first["blocks"][0]["text"] == "幣7 | 甲\n〔同格〕幣7 | 乙"
    assert block == before
    block["structure"]["cells"][0][0]["text"] = "幣8"
    second = rows_context(block)
    assert first["split_hash"] != second["split_hash"]
    assert prepare_input(first)["input_hash"] != prepare_input(second)["input_hash"]


def test_method_scope_and_material_cost_requirements_reach_model():
    source = context(
        [
            {
                "id": "table",
                "text": "強化+1 | 碎片10 | 50%\n強化+2 | 碎片20 | 40%\n結晶欄位 | 3",
                "kind": "table",
            }
        ]
    )
    value = {
        "facts": [
            {"kind": "costs", "text": "+1需碎片10；+2需碎片20", "block_ids": ["table"]},
            {
                "kind": "rewardChance",
                "text": "+1成功率50%；+2成功率40%",
                "block_ids": ["table"],
            },
            {
                "kind": "uncertain",
                "text": "原文兩處名稱不一致。",
                "block_ids": ["table"],
            },
        ],
        "missing_information": "原文兩處名稱不一致",
    }
    model = FakeChat(outputs=[value], calls=[])
    result = summarize_method(generator(model), source)
    prompt = model.calls[0][0][0].content
    assert "輸入只是公告的一部分，其他段落可能另有說明" in prompt
    assert "不列出輸入以外的取得方式、計算公式或懲罰" in prompt
    assert "沒有就留空字串" in prompt
    assert "每個表格的內容都要反映在至少一條事實中" in prompt
    assert "強化、升級、製作的材料數量與成功率" in prompt
    assert {f["kind"] for f in result["facts"]} == {
        "costs",
        "rewardChance",
        "uncertain",
    }
    assert result["missing_information"] == ""
