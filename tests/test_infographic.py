"""Synthetic content, layout limits and offline rendering; no held-out activities."""

import base64
import re
import struct
from copy import deepcopy
from datetime import datetime
from io import BytesIO
from unittest.mock import Mock
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from fontTools.ttLib import TTFont
from PIL import Image
from resvg_py import svg_to_bytes

from app.infographic import empty_values, project_infographic, reward_choices
from app.infographic_svg import (
    FONT_PATH,
    OVERFLOW,
    SAFE_BOTTOM,
    THEMES,
    prepare_background,
    render_infographic,
    text_width,
    wrap,
)


def synthetic_note(methods=1, rewards=7):
    note = {
        "id": "synthetic",
        "title": "合成活動 <冬日 & 旅程>",
        "methods": [],
        "rewards": [],
        "periods": [{"kind": "participation", "text": "12/1–1/20"}],
        "display": {"summary_rows": [], "methods": {}},
    }
    for i in range(methods):
        method = {
            "id": f"m{i}",
            "title": note["title"] if i == 0 else f"路線 {i}",
            "periods": [],
            "facts": [],
        }
        note["methods"].append(method)
        for label, texts in (
            ("步驟", ["進入場地", "收集任務道具", "兌換獎勵"]),
            ("限制", ["每帳號每天一次", "需在活動期限前完成", "第三則不畫"]),
            ("參加資格", ["等級 101 以上角色"]),
        ):
            method["facts"].extend(
                {"label": label, "text": t, "manual": False} for t in texts
            )
        note["display"]["methods"][method["id"]] = {
            "groups": [
                {
                    "label": label,
                    "facts": [f for f in method["facts"] if f["label"] == label],
                }
                for label in ("步驟", "限制", "參加資格")
            ]
        }
        note["rewards"].extend(
            {
                "id": f"r{i}-{r}",
                "method_id": method["id"],
                "name": f"獎勵 {r}",
                "quantity": str(r + 1),
                "group_name": "旅行獎勵",
            }
            for r in range(rewards)
        )
    return note


def page_note(**groups):
    note = synthetic_note(rewards=0)
    note["display"]["methods"]["m0"]["groups"] = [
        {"label": label, "facts": [{"text": text} for text in texts]}
        for label, texts in groups.items()
    ]
    return note


def test_page_rewards_keep_unmatched_source_and_scope():
    note = page_note(獎勵=["彩券", "禮物"], 取得條件=["彩券：" + "條" * 25])
    second = synthetic_note(methods=2, rewards=0)
    note["methods"].append(second["methods"][1])
    note["display"]["methods"]["m1"] = {
        "groups": [{"label": "取得條件", "facts": [{"text": "禮物：通關"}]}]
    }
    rows = reward_choices(note)
    assert not any(row["condition"] for row in rows)
    assert rows[0]["original"] == "彩券：" + "條" * 25
    assert not rows[1]["original"]


def test_other_sources_and_long_page_condition_remain_verbatim():
    original = "星塵：" + "完成" * 13
    note = page_note(獎勵=["星塵"], 取得條件=[original])
    choices = reward_choices(note)
    assert choices[0]["original"] == original and choices[0]["condition"] == ""
    note["rewards"] = [dict(method_id="m0", name="表格券")]
    assert [r["name"] for r in reward_choices(note)] == ["表格券"]


def test_prefill_unique_before_repeat_and_official_order():
    note = page_note()
    note["rewards"] = [
        dict(method_id="m0", name=name, condition=label)
        for name, label in zip(
            "甲甲乙丙丁戊", ["", "", "", "完成", "完成", "完成"], strict=True
        )
    ]
    assert [r["name"] for r in project_infographic(note, {})["rewards"]] == list(
        "甲乙丙丁戊"
    )
    assert not project_infographic(note, dict(explicit_rewards=True))["rewards"]


def test_only_dates_and_boilerplate_are_not_restrictions():
    note = page_note(
        參加資格=["活動資格：初學者；參加條件：初學者專用", "原文資格：「初學者專用」"],
        限制=[
            "02/04 10:20～03/05 23:59",
            "2月4日（星期一）",
            "3/5維護後",
            "營運政策另計",
            "不可抗力",
            "官方保留變更權利",
            "初學者專用。",
            "不可轉移",
            "領取後綁定",
            "限制交換",
            "每日最多完成2次",
        ],
    )
    data = project_infographic(note, empty_values())
    assert data["requirements"] == ["初學者專用"]
    assert data["limit_choices"] == [
        "每日最多完成2次",
        "不可轉移",
        "領取後綁定",
        "限制交換",
    ]
    assert data["limits"] == data["limit_choices"][:3]


def test_selection_does_not_mutate_notes_and_does_not_mix_method_conditions():
    note = page_note(獎勵=["紀念幣"], 取得條件=["紀念幣：通關"])
    note["methods"].append(synthetic_note(methods=2, rewards=0)["methods"][1])
    note["display"]["methods"]["m1"] = page_note(獎勵=["紀念幣"])["display"]["methods"][
        "m0"
    ]
    before = deepcopy(note)
    data = project_infographic(note, {})
    assert [row["label"] for row in data["choices"]] == ["通關", ""]
    assert note == before


def test_only_automatic_content_can_be_trimmed():
    note = synthetic_note()
    values = {
        "steps": ["字" * 700],
        "limits": ["完整內容"] * 4,
        "explicit_rewards": True,
        "selected_rewards": [r["key"] for r in reward_choices(note)[:5]],
    }
    data = project_infographic(note, values)
    assert OVERFLOW in render_infographic(data).issues()
    assert len(data["rewards"]) == 5 and data["limits"] == values["limits"]
    auto = project_infographic(note, {"steps": values["steps"]})
    assert auto["limits"] == [] and auto["rewards"] == []
    assert OVERFLOW in render_infographic(auto).issues()


def test_manual_marks_merge_overlap_cancel_and_follow_literal_words():
    values = dict(
        limits=["最多領取3次，最多領取", "最多領取"],
        steps=["最多領取", "最多領取"],
        mark_edits={
            "limits": {"add": ["最多領取"]},
            "steps.1": {"add": ["最多領取"]},
        },
    )
    note = page_note()
    marks = project_infographic(note, values)["marks"]
    ranges = marks["ranges"]
    assert marks["sources"]["limits"][0][0] == {
        "add": ["最多領取"],
        "cancel": ["最多領取3次"],
    }
    assert ranges["limits"] == [[[0, 6], [7, 11]], [[0, 4]]]
    assert ranges["steps"] == [[], [[0, 4]]]
    values["mark_edits"]["limits"] = {"cancel": ["最多領取3次"]}
    assert project_infographic(note, values)["marks"]["ranges"]["limits"] == [[], []]
    values["limits"] = ["請先報名，再報名", "已截止"]
    values["mark_edits"]["limits"] = {"add": ["報名"]}
    assert project_infographic(note, values)["marks"]["ranges"]["limits"] == [
        [[2, 4], [6, 8]],
        [],
    ]


def test_manual_marks_keep_step_identity_and_overlapping_literal_offsets():
    values = dict(
        steps=["", "前   後", "前 後"],
        limits=["票票票，票票"],
        mark_edits={
            "steps.1": {"add": ["前 後"]},
            "limits": {"add": ["票票"]},
        },
    )
    marks = project_infographic(page_note(), values)["marks"]
    assert marks["ranges"]["steps"] == [[[0, 3]], []]
    assert marks["ranges"]["limits"] == [[[0, 3], [4, 6]]]
    assert marks["sources"]["limits"][0][0]["add"] == ["票票"]


def test_manual_marks_color_and_wrapping():
    values = dict(
        requirements=["字" * 18 + "領取星光兌換券"],
        extra=["", "星光", "星光"],
        advice="星光",
        mark_color="101020",
        mark_edits={
            "requirements": {"add": ["領取星光兌換券"]},
            "extra": {"add": ["星光"]},
        },
    )
    data = project_infographic(page_note(), values)
    assert data["marks"]["ink"].upper() == "FFFFFF"
    assert data["extra"] == ["補充", "星光", "星光"]
    assert data["marks"]["ranges"]["extra"] == [[], [[0, 2]], [[0, 2]]]
    assert data["marks"]["ranges"]["advice"] == [[]]
    svg = render_infographic(data).svg("requirements").upper()
    assert svg.count("#101020") == 2
    assert svg.count('FILL="#FFFFFF"') >= 2


def test_marks_across_lines_and_tight_layout():
    values = dict(
        requirements=["字" * 18 + "等級150以上"],
        steps=["每日簽到"],
        limits=["每月一次"],
        extra=["補充", "每週簽到"],
        advice="每日完成",
    )
    data = project_infographic(page_note(), values)
    doc = render_infographic(data)
    assert not doc.issues()
    assert [c.key for c in doc.cards] == [
        "title",
        "requirements",
        "steps",
        "limits",
        "extra",
        "advice",
    ]
    for card in doc.cards[1:]:
        assert "#FFE066" in doc.svg(card.key)
    assert doc.svg("requirements").count("#FFE066") == 2
    assert doc.cards[1].lines[1]["y"] > doc.cards[1].lines[0]["y"]
    for count in range(4, 25):
        dense = project_infographic(
            page_note(), dict(values, limits=["每日簽到"] * count)
        )
        layout = render_infographic(dense)
        if layout.cards[1].lines[1]["y"] == layout.cards[1].lines[0]["y"]:
            assert not layout.issues()
            break
    else:
        pytest.fail("no left heading")


def test_prefill_from_method_facts_without_tables():
    note = page_note(
        獎勵=["雪花", "雪人帽", "銀章"],
        取得條件=["完成任務：雪花", "集滿印章（對應雪人帽）", "銀章：通關"],
        獎勵數量=["雪花：12個", "銀章：2枚"],
    )
    data = project_infographic(note, empty_values())
    assert [(r["name"], r["label"], r["quantity"]) for r in data["rewards"]] == [
        ("雪花", "完成任務", "12"),
        ("雪人帽", "集滿印章", None),
        ("銀章", "通關", None),
    ]


def test_prefill_later_conditions_and_frequency():
    note = page_note(限制=["道具無法交換", "每日最多完成2次"])
    note["rewards"] = [
        {"method_id": "m0", "name": name, "condition": condition}
        for name, condition in zip(
            "甲乙丙丁戊己庚",
            ["", "", "初級", "中級", "高級", "專家", "大師"],
            strict=True,
        )
    ]
    data = project_infographic(note, empty_values())
    assert [r["name"] for r in data["rewards"]] == list("丙丁戊己庚")
    assert data["limits"] == ["每日最多完成2次", "道具無法交換"]


def test_method_route_and_fallback_fact_order_without_mutation():
    note = synthetic_note(methods=7)
    before = deepcopy(note)
    data = project_infographic(note, empty_values())
    assert data["steps"] == ["進入場地", "收集任務道具", "兌換獎勵"]
    assert [r["name"] for r in data["rewards"]] == [f"獎勵 {i}" for i in range(5)]
    assert data["remaining"] == 44 and len(data["limits"]) == 3
    assert note == before
    for count in (1, 2):
        note = synthetic_note(methods=count)
        assert project_infographic(note, empty_values())["steps"][:3] == [
            "進入場地",
            "收集任務道具",
            "兌換獎勵",
        ]


def test_selected_rewards_use_official_order_stable_identity_and_stale_preservation():
    note = synthetic_note()
    choices = reward_choices(note)
    values = {
        **empty_values(),
        "selected_rewards": [choices[4]["key"], choices[1]["key"]],
    }
    for row in note["rewards"]:
        row["id"] = "new-" + row["id"]
    data = project_infographic(note, values)
    assert [r["name"] for r in data["rewards"]] == ["獎勵 1", "獎勵 4"]
    assert data["remaining"] == 5
    note["rewards"][4]["name"] = "改名獎勵"
    data = project_infographic(note, values)
    assert data["stale"] == [choices[4]["key"]]
    assert [r["name"] for r in data["rewards"]] == ["獎勵 1"]
    values["selected_rewards"] = [choices[4]["key"]]
    data = project_infographic(note, values)
    assert data["rewards"] == [] and data["remaining"] == 7
    assert values["selected_rewards"] == [choices[4]["key"]]


def test_personal_reward_fact_replaces_automatic_reward_choices():
    note = synthetic_note()
    note["methods"][0]["facts"] = [
        {"label": "獎勵", "manual": True, "text": "修正後獎勵"}
    ]
    assert [r["name"] for r in reward_choices(note)] == ["修正後獎勵"]


def test_source_writer_refuses_infographic_settings():
    from app.row_writer import write_rows

    with pytest.raises(ValueError, match="personal data"):
        write_rows(None, {"infographic_versions": {"injected": empty_values()}})


@pytest.mark.parametrize(
    "text",
    [
        "繁體中文的長句測試" * 80,
        "OVERDRIVE123abc" * 90,
        "中文 123 Maple & <> 混排" * 70,
        "窄i寬W" * 100,
    ],
)
def test_real_advances_wrap_without_ellipsis(text):
    lines = wrap(text, 36, 420)
    assert "".join(lines).replace(" ", "") == text.replace(" ", "")
    assert all(text_width(line, 36) <= 420 for line in lines)
    assert text_width("WWW", 36) > text_width("iii", 36)


def test_empty_blocks_collapse_and_png_dimensions_and_embedded_font(monkeypatch):
    import socket

    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("network")))
    note = synthetic_note(methods=0, rewards=0)
    values = empty_values()
    document = render_infographic(project_infographic(note, values))
    assert [c.key for c in document.cards] == ["title"]
    svg = document.svg()
    root = ET.fromstring(svg)
    assert root.attrib["width"] == "1080" and root.attrib["height"] == "1920"
    assert not re.search(r'(?:href|src)=["\']https?://', svg)
    assert "&lt;冬日 &amp; 旅程&gt;" in svg
    encoded = re.search(r"base64,([^)]*)", svg)[1]
    face = TTFont(BytesIO(base64.b64decode(encoded)))
    assert ord("合") in face.getBestCmap()
    png = svg_to_bytes(
        svg_string=svg, skip_system_fonts=True, font_files=[str(FONT_PATH)]
    )
    assert struct.unpack(">II", png[16:24]) == (1080, 1920)
    values.update(big_number="123", advice="建議文字")
    cards = render_infographic(project_infographic(note, values)).cards
    assert [c.key for c in cards] == ["title", "advice"]
    assert cards[1].y > cards[0].y + cards[0].height


def test_all_maximum_blocks_warn_without_cutting_text():
    note = synthetic_note()
    note["title"] = "極" * 22
    data = project_infographic(note, empty_values())
    data["steps"] = ["完整文字" * 40 + "末尾"] * 3
    document = render_infographic(data)
    assert OVERFLOW in document.issues()
    svg = document.svg()
    assert OVERFLOW in svg and svg.count("末尾") == 3
    assert "…" not in svg
    assert int(ET.fromstring(svg).attrib["viewBox"].split()[-1]) > 1920


def test_short_frame_fails_even_when_the_canvas_has_room():
    doc = render_infographic(project_infographic(synthetic_note(), empty_values()))
    assert not doc.issues()
    card = next(c for c in doc.cards if c.key == "rewards")
    card.frames[-1].height -= 1
    assert any("height" in issue for issue in doc.issues())


def test_method_defaults_explicit_selection_stale_and_repeat_rows():
    note = synthetic_note(methods=7, rewards=2)
    note["methods"][1]["title"] = "共同資格"
    data = project_infographic(note, empty_values())
    assert "共同資格" not in data["checked_methods"]
    assert [r["name"] for r in data["rewards"]] == [
        "獎勵 0",
        "獎勵 1",
        "獎勵 0",
        "獎勵 1",
        "獎勵 0",
    ]
    assert data["remaining"] == 9
    values = {**empty_values(), "selected_methods": ["路線 3", "共同資格", "舊方法"]}
    data = project_infographic(note, values)
    assert data["steps"] == ["共同資格", "路線 3"]
    assert data["stale_methods"] == ["舊方法"]
    assert values["selected_methods"][-1] == "舊方法"
    values["selected_methods"] = []
    assert project_infographic(note, values)["steps"][0] == "進入場地"


def test_safe_area_level_steps_and_independent_crop():
    data = project_infographic(
        synthetic_note(methods=5),
        {**empty_values(), "big_number": "123", "number_label": "項獎勵"},
    )
    doc = render_infographic(data)
    assert doc.cards[0].y >= 78
    assert doc.cards[-1].y + doc.cards[-1].height <= SAFE_BOTTOM
    assert not doc.issues()
    assert all(card.key != "number" for card in doc.cards)
    assert data["requirements"] == ["等級 101 以上角色"]
    steps = next(c for c in doc.cards if c.key == "steps")
    assert [line["text"] for line in steps.lines if line["text"].isdecimal()] == [
        "1",
        "2",
        "3",
    ]
    assert all(line["size"] >= 40 for c in doc.cards for line in c.lines)
    for card in doc.cards:
        root = ET.fromstring(doc.svg(card.key))
        assert root.attrib["height"] == str(card.height)
        assert len(root.findall("{http://www.w3.org/2000/svg}g")) == 1
    with pytest.raises(ValueError):
        doc.svg("unknown")


def test_reward_halfwidth_space_survives_svg_and_png():
    doc = render_infographic(project_infographic(synthetic_note(), empty_values()))
    root = ET.fromstring(doc.svg("rewards"))
    text = next(
        t
        for t in root.iter("{http://www.w3.org/2000/svg}text")
        if "×2" in (t.text or "")
    )
    assert text.text == "獎勵 1 ×2"
    assert text.attrib["{http://www.w3.org/XML/1998/namespace}space"] == "preserve"
    joined = doc.svg("rewards")
    collapsed = joined.replace(" 1 ×2", " 1×2")

    def png(svg):
        return svg_to_bytes(
            svg_string=svg, skip_system_fonts=True, font_files=[str(FONT_PATH)]
        )

    assert png(joined) != png(collapsed)


def test_official_rows_spans_conditions_and_independent_selections():
    note = synthetic_note(rewards=0)
    cells = [
        [
            {"text": v}
            for v in [
                "簽到次數",
                "一般獎勵",
                "數量",
                "高級獎勵",
                "數量",
                "額外獎勵",
                "數量",
            ]
        ],
        [{"text": "1", "rowspan": 2}]
        + [{"text": v} for v in ["寶箱", "2", "代幣", "3", "鞋", "1"]],
        [{"text": v} for v in ["戒指", "2", "", "", "", ""]],
        [{"text": v} for v in ["3", "寶箱", "2", "", "", "", ""]],
        [{"text": v} for v in ["2(左側)", "寶箱", "5", "", "", "", ""]],
        [{"text": v} for v in ["羊毛球7", "寶箱", "7", "", "", "", ""]],
    ]
    note["methods"][0]["own_sources"] = [
        {"kind": "table", "source_id": "A", "structure": {"cells": cells}}
    ]
    choices = reward_choices(note)
    assert [r["name"] for r in choices] == [
        "寶箱",
        "代幣",
        "鞋",
        "戒指",
        "寶箱",
        "寶箱",
        "寶箱",
    ]
    assert len({r["key"] for r in choices}) == 7
    data = project_infographic(
        note, {**empty_values(), "formats": {choices[0]["table"]: ("第 ", " 次")}}
    )
    assert [r["label"] for r in data["choices"]] == ["第 1 次"] * 4 + [
        "第 3 次",
        "簽到次數 2(左側)",
        "羊毛球7",
    ]
    assert [r["column"] for r in data["rewards"]] == [2, 4, 6, 2, 2]
    assert choices[2]["quantity"] == "1"
    values = {
        **empty_values(),
        "selected_rewards": [choices[i]["key"] for i in (0, 4, 5, 6)],
    }
    selected = project_infographic(note, values)
    assert [r["row"] for r in selected["rewards"]] == [2, 4, 5, 6]
    assert all(r["name"] == "寶箱" for r in selected["rewards"])
    assert not render_infographic(selected).issues()


@pytest.mark.parametrize(
    ("moment", "states"),
    [
        ("2026-12-31T00:00:00+08:00", ["past", "next", "future"]),
        ("2027-01-01T00:00:00+08:00", ["past", "next", "future"]),
        ("2027-01-03T23:59:59+08:00", ["past", "next", "future"]),
        ("2027-01-03T16:00:00+00:00", ["past", "past", "next"]),
    ],
)
def test_daily_year_boundary_in_taipei(moment, states):
    note = synthetic_note(rewards=0)
    note["periods"][0]["text"] = "2026/12/06 00:00 ～ 2027/01/10 23:59"
    method = note["display"]["methods"]["m0"]
    method["groups"] = [{"label": "獎勵", "facts": [{"text": "每日贈品"}]}]
    method["dated"] = {
        "groups": [
            {
                "date": day,
                "sources": [{"text": day + "限時優惠" + str(i)} for i in range(4)]
                + [{"text": "共同好禮"}],
            }
            for day in ["2026-12-27", "2027-01-03", "2027-01-10"]
        ]
    }
    data = project_infographic(note, empty_values(), now=datetime.fromisoformat(moment))
    assert not data["choices"]
    assert "36 天" in data["date"]
    assert [day["state"] for day in data["days"]] == states
    assert data["common"] == ["共同好禮"]
    doc = render_infographic(data)
    assert not doc.issues()
    svg = doc.svg()
    assert svg.count("共同好禮") == 1 and svg.count("限時優惠") == 12
    assert "每週都有" in svg
    for card, state in zip(doc.cards[1:], states, strict=False):
        assert ('opacity=".72"' in doc.svg(card.key)) == (state == "past")
        assert ('fill="#ff6a2a"' in doc.svg(card.key)) == (state == "next")


def test_six_themes_images_transparent_crops_and_no_blank_boxes():
    note = synthetic_note(rewards=3)
    buffer = BytesIO()
    Image.new("RGB", (60, 60), "yellow").save(buffer, "PNG")
    photo = buffer.getvalue()
    bg = prepare_background(photo)
    results = set()
    for theme in THEMES:
        data = project_infographic(note, {**empty_values(), "theme": theme})
        for row in data["rewards"]:
            row["image"] = photo
        doc = render_infographic(data, background=bg)
        svg = doc.svg()
        assert "data:image/jpeg;base64," in svg
        assert svg.count("data:image/png;base64,") == 3
        assert not doc.issues()
        results.add(doc.theme.date)
    assert len(results) == 6
    with ZipFile(BytesIO(doc.archive())) as archive:
        for name in archive.namelist():
            png = Image.open(BytesIO(archive.read(name))).convert("RGBA")
            assert png.getbbox()
            assert png.getpixel((0, 0))[3] == (255 if name.startswith("0-") else 0)


def test_title_22_and_no_date_or_missing_fields():
    note = synthetic_note(methods=0, rewards=0)
    note["title"] = "長" * 22
    note["periods"] = []
    doc = render_infographic(project_infographic(note, empty_values()))
    assert len(doc.cards) == 1 and not doc.issues()
    assert "".join(line["text"] for line in doc.cards[0].lines) == note["title"]
    assert min(line["size"] for line in doc.cards[0].lines) >= 80


def test_repeated_two_line_headers_switch_columns_and_keep_embedded_counts():
    note = synthetic_note(rewards=0)
    labels = [{"text": "道具名稱"}, {"text": "數量"}]
    cells = []
    for group in ("進階", "大師"):
        cells.extend(
            [
                [{"text": "等級", "rowspan": 2}, {"text": group, "colspan": 2}],
                labels,
                [{"text": "30"}, {"text": "鑰匙"}, {"text": "2"}],
            ]
        )
    method = note["methods"][0]
    method["own_sources"] = [
        {"kind": "table", "source_id": "B1", "structure": {"cells": cells}},
        {
            "kind": "table",
            "source_id": "B2",
            "structure": {
                "cells": [[{"text": "獎勵"}], [{"text": "經驗值4倍券(30分) 2個"}]]
            },
        },
    ]
    choices = reward_choices(note)
    assert [(r["row"], r["group"], r["quantity"]) for r in choices] == [
        (3, "進階", "2"),
        (6, "大師", "2"),
        (2, "獎勵", "2"),
    ]
    assert choices[-1]["name"] == "經驗值4倍券(30分)"
    assert not choices[-1]["condition"]


def test_levels_dates_extra_and_reminder():
    from app.infographic_content import level_text

    assert level_text(["限裝備等級150以上"]) == ""
    assert level_text(["參加資格：Lv.101以上，技能未達Lv3"]) == "Lv101"
    assert level_text(["入場等級：250"]) == "Lv250"
    data = project_infographic(synthetic_note(), empty_values())
    data = project_infographic(
        synthetic_note(), {"extra": ["補充說明", "", "原文內容"], "advice": "提醒"}
    )
    doc = render_infographic(data)
    assert not doc.issues()
    assert [c.key for c in doc.cards][-2:] == ["extra", "advice"]
    assert data["date"] == "12/1 到 1/20"


def test_catalog_title_alone_does_not_create_a_reward_panel():
    note = synthetic_note(rewards=1)
    note["rewards"][0].update(name=note["title"], quantity=None)
    data = project_infographic(note, empty_values())
    assert data["rewards"] == []
    assert "rewards" not in [c.key for c in render_infographic(data).cards]
    choice = data["choices"][0]
    values = {**empty_values(), "selected_rewards": [choice["key"]]}
    assert project_infographic(note, values)["rewards"][0]["name"] == note["title"]


@pytest.mark.parametrize(
    ("text", "level"),
    [
        ("指定Lv200~258的角色使用道具時，無法參加燃燒衝刺班。", ""),
        ("擁有 100 級以上角色時，才可以創建「神之子」職業", ""),
        ("活動資格：Lv200以上；只有達成Lv101的角色可進行伺服器轉移。", "Lv200"),
    ],
)
def test_participation_level_only(text, level):
    from app.infographic_content import level_text

    assert level_text([text]) == level


def test_numeric_variant_has_context():
    from app.infographic_content import condition_text

    row = {"table": "t", "header": "登錄羊毛種類"}
    for value in ["2(左側)", "2(右側)"]:
        assert condition_text(dict(row, condition=value), {}) == "登錄羊毛種類 " + value
    for value in ["羊毛球7", "達到285等"]:
        assert condition_text(dict(row, condition=value), {}) == value


@pytest.mark.parametrize(
    "value", ["今天可以。", "進入(場地)", "明天1/30開始", "領取×10", "收集ABC道具"]
)
def test_wrap_boundary(value):
    from app.infographic_svg import text_width, wrap

    lines = wrap(value, 40, text_width(value[:4], 40))
    assert "".join(lines) == value
    for left, right in zip(lines, lines[1:], strict=False):
        assert left[-1] not in "（(×"
        assert right[0] not in "。)、"
        assert not re.match(r"[A-Za-z0-9/]{2}", left[-1] + right[0])


def table_note(*rows):
    note = synthetic_note(rewards=0)
    note["methods"][0]["own_sources"] = [
        {
            "kind": "table",
            "source_id": "B",
            "structure": {"cells": [[{"text": v} for v in row] for row in rows]},
        }
    ]
    return note


def test_effects_are_not_rewards():
    note = table_note(
        ["優惠", "神器啟用", "核心Lv1", "最大合計"], ["成功機率", "20%", "10%", "30%"]
    )
    assert not reward_choices(note)


def test_pass_free_defaults_and_mixed_labels():
    note = table_note(
        ["等級", "動量獎勵", "巔峰動量獎勵"],
        *[[str(i), "券", "藥水"] for i in range(1, 5)],
    )
    note["methods"][0]["own_sources"].append(
        {"kind": "text", "text": "購買【巔峰通行證】，可以獲得追加獎勵。"}
    )
    data = project_infographic(note, {})
    assert [r["name"] for r in data["rewards"]] == ["券"] * 4
    assert data["reward_title"] == "可以拿什麼（免費）"
    assert data["reward_footer"] == "還有 4 項付費通行證獎勵"
    mixed = project_infographic(
        note, {"selected_rewards": [r["key"] for r in data["choices"][:2]]}
    )
    assert mixed["reward_title"] == "可以拿什麼"
    assert [r["label"] for r in mixed["rewards"]] == [
        "等級 1（免費）",
        "等級 1（巔峰通行證）",
    ]


def test_pass_note_and_recipient_columns():
    note = table_note(
        ["階段", "獎勵", "備註"],
        ["1", "箱", "需啟用高級通行證 才可以完成"],
        ["2", "鞋", ""],
    )
    data = project_infographic(note, {})
    assert data["reward_footer"] == "還有 1 項付費通行證獎勵"
    note = table_note(
        ["達成條件", "新創角色獎勵", "蕾媞獎勵"], ["完成角色成長任務", "箱", "鞋"]
    )
    data = project_infographic(note, {})
    assert data["rewards"][0]["label"] == "完成角色成長任務（新創角色）"
    card = next(c for c in render_infographic(data).cards if c.key == "rewards")
    label = next(line for line in card.lines if line["text"] == "（新創角色）")
    assert label["x"] > 82
    note = table_note(["任務", "安可硬幣", "追加獎勵"], ["成功", "1", "鞋"])
    assert project_infographic(note, {})["rewards"][0]["label"] == "成功"


def test_check3_catalog_merges_sources_and_methods_but_keeps_conditions_and_groups():
    note = synthetic_note(methods=2, rewards=1)
    first, second = note["rewards"]
    note["reward_sources"] = {
        key: {"source_id": "original-1"} for key in ("agent-1", "agent-2", "original-1")
    }
    first.update(source_id="agent-1", condition="簽到次數：1")
    second.update(source_id="agent-2", condition="簽到次數：1")
    note["rewards"] = [
        first,
        dict(first, source_id="original-1"),
        second,
        dict(first, condition="簽到次數：2"),
        dict(first, quantity="2"),
        dict(first, group_name="追加獎勵"),
    ]
    data = project_infographic(note, empty_values())
    assert len(data["choices"]) == 4
    assert [row["condition"] for row in data["rewards"]] == [
        "簽到次數：1",
        "簽到次數：2",
        "簽到次數：1",
        "簽到次數：1",
    ]
    assert data["reward_footer"] == ""


def test_check3_same_official_cell_across_methods_keeps_two_real_rows():
    note = synthetic_note(methods=2, rewards=0)
    table = {
        "kind": "table",
        "source_id": "table-1",
        "structure": {
            "cells": [
                [{"text": value} for value in row]
                for row in [("次數", "獎勵"), ("1", "箱子"), ("1", "箱子")]
            ]
        },
    }
    for method in note["methods"]:
        method["own_sources"] = [table]
    assert [row["row"] for row in reward_choices(note)] == [2, 3]


def test_check3_catalog_keeps_two_columns_but_counts_a_rowspan_once():
    note = synthetic_note(rewards=1)
    first = note["rewards"][0]
    first.update(source_id="B1", condition="等級：20", search_context={"order": 1})
    note["rewards"] = [
        first,
        dict(first, id="another-column"),
        dict(first, id="expanded", source_id="B2"),
        dict(first, id="continued", source_id="B2", search_context={"order": 2}),
    ]
    note["reward_sources"] = {
        "B1": {"source_id": "B1"},
        "B2": {
            "source_id": "B2",
            "structure": {
                "cells": [
                    [{"text": "等級"}, {"text": "獎勵"}],
                    [
                        {"text": "20", "rowspan": 2},
                        {"text": first["name"], "rowspan": 2},
                    ],
                    [],
                ]
            },
        },
    }
    assert len(reward_choices(note)) == 3


def test_stage4_identical_catalog_awards_use_parent_headers():
    note = synthetic_note(rewards=1)
    item = note["rewards"][0]
    item.update(
        source_id="B",
        condition="累積學分：95",
        group_name="獎勵",
        search_context={"order": 2},
    )
    note["rewards"].append(dict(item, id="second"))
    cells = [
        [
            {"text": "累積學分", "rowspan": 2},
            {"text": "學分獎勵", "colspan": 2},
            {"text": "高級通行證 獎勵", "colspan": 2},
        ],
        [{"text": v} for v in ["獎勵", "數量", "獎勵", "數量"]],
        [{"text": v} for v in ["95", item["name"], "1", item["name"], "1"]],
    ]
    note["reward_sources"] = {
        "B": {"kind": "table", "source_id": "B", "structure": {"cells": cells}}
    }
    data = project_infographic(note, empty_values())
    assert [r["group"] for r in data["choices"]] == [
        "累積學分：95 · 學分獎勵",
        "累積學分：95 · 高級通行證獎勵",
    ]
    assert [r["label"] for r in data["rewards"]] == [
        "累積學分：95（學分）",
        "累積學分：95（高級通行證）",
    ]


def test_stage4_visible_crop_and_manual_contrast():
    from io import BytesIO

    from PIL import Image

    from app.infographic_palettes import Colors, contrast, suggestions

    image = Image.new("RGB", (200, 100), "red")
    image.paste("blue", (100, 0, 200, 100))
    buf = BytesIO()
    image.save(buf, "PNG")
    left, right = [
        suggestions(buf.getvalue(), {"height": 1080, "x": x}) for x in (0, 1)
    ]
    assert len(left) == len(right) == 3 and left != right
    for colors in [
        *left,
        *right,
        *[
            Colors(base=v, main=v, tip=v)
            for v in ["000000", "ffffff", "757575", "767676", "ff00ff"]
        ],
    ]:
        p = colors.theme()
        assert (
            min(
                contrast(text, bg)
                for text, bg in [
                    (p.title, p.outline),
                    (p.heading, p.outline),
                    (p.date_text, p.date),
                    (p.ink, p.panel),
                    (p.past_ink, p.panel),
                    (p.condition, p.panel),
                    (p.accent_text, p.accent),
                    (p.tip_text, p.tip),
                    ("170600", "ff6a2a"),
                ]
            )
            >= 4.5
        )
