"""Whole-table refusal and structured, span-aware extraction without models."""

import pytest

from app.node_backup.html import original_blocks, review_blocks
from app.reward_tables import extract_table


def parse(html):
    block = next(
        b
        for b in original_blocks(html, "https://maplestory.beanfun.com")
        if "table" in b
    )
    return extract_table(block)


def table(body):
    return '<div class="content"><table>' + body + "</table></div>"


def test_rowspan_condition_and_name_parentheses_are_preserved():
    result = parse(
        table(
            "<tr><th>累積階段</th><th>獎勵名稱</th><th>數量</th></tr>"
            '<tr><td rowspan="2">10次</td><td>靈魂碎片(1個)</td><td>2</td></tr>'
            "<tr><td>椅子(永久)</td><td>1</td></tr>"
        )
    )
    assert result["reason"] is None
    assert [(r["name"], r["quantity"], r["condition"]) for r in result["rows"]] == [
        ("靈魂碎片(1個)", "2", "累積階段：10次"),
        ("椅子(永久)", "1", "累積階段：10次"),
    ]


@pytest.mark.parametrize(
    "body,reason",
    [
        (
            "<tr><th>名稱不明</th><th>值</th></tr><tr><td>A</td><td>1</td></tr>",
            "ambiguous_header",
        ),
        (
            "<tr><th>獎勵</th><th>數量</th></tr><tr><td>A</td></tr>",
            "inconsistent_columns",
        ),
        (
            '<tr><th>獎勵</th></tr><tr><td><img src="https://tw.hicdn.beanfun.com/item.png">A</td></tr>',
            "image_cell",
        ),
        (
            "<tr><th>獎勵</th></tr><tr><td><table><tr><td>A</td></tr></table></td></tr>",
            "nested_or_missing_table",
        ),
        (
            '<tr><th>獎勵</th><th>數量</th></tr><tr><td colspan="2">A</td></tr>',
            "merged_data_columns",
        ),
        (
            "<tr><th>獎勵</th></tr><tr><td>A</td></tr><tr><td>B<br>C</td></tr>",
            "ambiguous_reward_name",
        ),
        (
            "<tr><th>數量</th><th>道具</th></tr><tr><td>1</td><td>B</td></tr>",
            "ambiguous_quantity_pairing",
        ),
        ('<tr><th>獎勵</th></tr><tr><td rowspan="1000000">A</td></tr>', "invalid_span"),
    ],
)
def test_one_invalid_cell_refuses_the_entire_table(body, reason):
    result = parse(table(body))
    assert result["rows"] == [] and result["reason"] == reason


def test_merged_group_header_and_review_cells_use_same_extractor():
    html = table(
        '<tr><th colspan="2">每日獎勵</th></tr>'
        "<tr><th>道具</th><th>數量</th></tr><tr><td>A</td><td>1</td></tr>"
    )
    result = parse(html)
    assert result["reason"] is None and result["rows"][0]["name"] == "A"
    structure = review_blocks(html)[1][0][1]
    assert extract_table(structure)["reason"] == "missing_safety_evidence"
    assert extract_table(structure, safety="nested_table")["rows"] == []
    assert extract_table(structure, safety=False)["rows"] == result["rows"]


def test_text_and_pipe_separators_are_never_used_as_columns():
    assert (
        extract_table(
            {"rows": [["獎勵", "數量"], ["A", "1"]], "text": "獎勵 | 數量\nA | 1"},
            safety=False,
        )["rows"]
        == []
    )


def test_overlapping_spans_and_empty_reward_refuse_every_row():
    cells = [
        [{"text": "條件", "rowspan": 2}, {"text": "道具"}],
        [{"text": "A", "colspan": 2}],
    ]
    assert (
        extract_table({"cells": cells}, safety=False)["reason"]
        == "inconsistent_columns"
    )
    result = parse(table("<tr><th>獎勵</th></tr><tr><td>A</td></tr><tr><td></td></tr>"))
    assert result["rows"] == []


@pytest.mark.parametrize(
    "headers",
    [
        ["週次", "獎勵", "數量"],
        ["任務內容", "獎勵"],
        ["運勢", "獎勵", "數量"],
        ["狩獵任務", "獎勵"],
        ["時間差", "獎勵"],
        ["可領取角色", "條件", "獎勵", "數量"],
        ["次元穩定等級", "獎勵", "數量"],
        ["累積數量", "獎勵", "數量"],
        ["特殊任務", "一般世界獎勵", "數量"],
        ["養成任務", "新曉之陣專屬獎勵", "數量"],
        ["階級", "達成分數、條件", "獎勵", "數量", "備註"],
        ["道具名稱", "數量", "備註"],
        ["任務條件", "獎勵", "任務開放日期"],
        ["獎項", "轉輪顏色", "獎勵"],
    ],
)
def test_review_reward_headers_keep_every_other_column_as_labelled_conditions(headers):
    values = [
        "測試獎勵(永久)"
        if "獎勵" in h or h == "道具名稱"
        else "2"
        if h == "數量"
        else "條件值"
        for h in headers
    ]
    result = parse(
        table(
            "<tr>"
            + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr><tr>"
            + "".join(f"<td>{v}</td>" for v in values)
            + "</tr>"
        )
    )
    assert result["reason"] is None
    assert len(result["rows"]) == 1
    reward = result["rows"][0]
    assert reward["name"] == "測試獎勵(永久)"
    assert reward["quantity"] == ("2" if "數量" in headers else None)
    assert reward["condition"] == " · ".join(
        f"{h}：條件值" for h, v in zip(headers, values, strict=True) if v == "條件值"
    )


@pytest.mark.parametrize(
    "headers",
    [
        ["活動", "開放時間"],
        ["強化階段", "普通", "特殊"],
        ["傭兵等級", "Lv1"],
        ["分類", "效果", "1等級"],
        ["獎項", "角色名稱", "遊戲帳號"],
        ["任務", "埼玉", "埼玉", "楓之谷帳號", "楓之谷帳號"],
        ["回合", "賽制", "名次", "結果", "活躍點數"],
        ["地圖", "入場條件"],
        ["Boss", "分數"],
        ["指揮等級", "名聲點數"],
        ["任務內容", "內容物"],
    ],
)
def test_review_non_reward_tables_have_no_name_column(headers):
    result = parse(
        table(
            "<tr>"
            + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr><tr>"
            + "<td>值</td>" * len(headers)
            + "</tr>"
        )
    )
    assert result["rows"] == [] and result["reason"] == "ambiguous_header"
    assert result["headings"] == headers


@pytest.mark.parametrize(
    "headers",
    [
        ["露希妲等級", "變身燃燒角色獎勵", "數量", "露希妲獎勵", "數量"],
        ["累積學分", "學分獎勵", "高級通行證 獎勵"],
        [
            "累積積分",
            "超能力擲柶 獎勵",
            "維多利亞船艇競賽 獎勵",
            "戰鬥吧！傳說的回歸 獎勵",
        ],
    ],
)
def test_parallel_rewards_pair_quantities_and_keep_group_names(headers):
    values = (
        ["10", "A", "1", "B", "2"]
        if "數量" in headers
        else ["10", "A", "B", "C"][: len(headers)]
    )
    result = parse(
        table(
            "<tr>"
            + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr><tr>"
            + "".join(f"<td>{v}</td>" for v in values)
            + "</tr>"
        )
    )
    assert result["reason"] is None
    rows = result["rows"]
    assert [r["name"] for r in rows] == (
        ["A", "B"] if len(headers) != 4 else ["A", "B", "C"]
    )
    assert [r["group_name"] for r in rows] == [h for h in headers if "獎勵" in h]
    assert [r["quantity"] for r in rows] == (
        ["1", "2"] if "數量" in headers else [None] * len(rows)
    )
    assert all(r["condition"] == f"{headers[0]}：10" for r in rows)


def test_unpaired_quantity_refuses_all_parallel_rewards():
    result = parse(
        table(
            "<tr><th>獎勵</th><th>備註</th><th>數量</th><th>道具</th></tr>"
            "<tr><td>A</td><td>條件</td><td>1</td><td>B</td></tr>"
        )
    )
    assert result["rows"] == []
    assert result["reason"] == "ambiguous_quantity_pairing"


def test_tree_is_safety_evidence_but_review_cells_still_need_html():
    html = table("<tr><th>獎勵</th></tr><tr><td>A</td></tr>")
    tree = next(b for b in original_blocks(html, "") if "table" in b)
    assert (
        extract_table(tree, safety="missing_safety_evidence")["rows"][0]["name"] == "A"
    )
    cells = review_blocks(html)[1][0][1]
    assert extract_table(cells, safety="missing_safety_evidence")["rows"] == []


def test_reward_words_in_data_never_turn_non_reward_table_into_headers():
    result = parse(
        table(
            "<tr><th>任務內容</th><th>效果</th></tr>"
            "<tr><td>領取道具</td><td>獎勵說明</td></tr>"
            "<tr><td>做任務</td><td>提升能力</td></tr>"
        )
    )
    assert result["reason"] == "ambiguous_header" and result["rows"] == []


def test_identical_parallel_rewards_keep_column_identity():
    result = parse(
        table(
            "<tr><th>獎勵</th><th>數量</th><th>獎勵</th><th>數量</th></tr>"
            "<tr><td>A</td><td>1</td><td>A</td><td>1</td></tr>"
        )
    )
    assert result["reason"] is None and len(result["rows"]) == 2
    assert [r["column"] for r in result["rows"]] == [0, 2]
