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
        ("靈魂碎片(1個)", "2", "10次"),
        ("椅子(永久)", "1", "10次"),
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
            "<tr><th>獎勵</th><th>道具</th></tr><tr><td>A</td><td>B</td></tr>",
            "ambiguous_header",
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
