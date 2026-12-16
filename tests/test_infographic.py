"""Synthetic content, layout limits and offline rendering; no held-out activities."""

import base64
import re
import struct
from copy import deepcopy
from io import BytesIO
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest
from fontTools.ttLib import TTFont
from resvg_py import svg_to_bytes

from app.infographic import empty_values, project_infographic, reward_choices
from app.infographic_svg import (
    FONT_PATH,
    MAX_HEIGHTS,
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


def test_method_route_and_fallback_fact_order_without_mutation():
    note = synthetic_note(methods=7)
    before = deepcopy(note)
    data = project_infographic(note, empty_values())
    assert data["steps"] == ["路線 1", "路線 2", "路線 3", "＋3 步"]
    assert [r["name"] for r in data["rewards"]] == ["獎勵 0", "獎勵 1", "獎勵 2"]
    assert data["remaining"] == 46 and len(data["limits"]) == 2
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
def test_real_advances_wrap_and_ellipsis(text):
    lines = wrap(text, 36, 420, 2)
    assert len(lines) == 2 and lines[-1].endswith("…")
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
    assert [c.key for c in cards] == ["title", "number", "advice"]
    assert cards[1].y == cards[0].y + cards[0].height + 20


def test_all_maximum_blocks_keep_fixed_fonts_and_fit_canvas():
    note = synthetic_note(methods=7, rewards=8)
    note["title"] *= 30
    note["periods"].append({"kind": "claim", "text": "1/21–2/1"})
    for view in note["display"]["methods"].values():
        for group in view["groups"]:
            for fact in group["facts"]:
                fact["text"] *= 70
    values = {
        "big_number": "12345678",
        "number_label": "共計獎勵可以獲得的數量",
        "advice": "建議" * 20,
        "selected_rewards": [c["key"] for c in reward_choices(note)[:5]],
    }
    document = render_infographic(project_infographic(note, values))
    assert [c.key for c in document.cards] == list(MAX_HEIGHTS)
    for card in document.cards:
        assert card.height <= MAX_HEIGHTS[card.key]
        for line in card.lines:
            assert text_width(line["text"], line["size"]) <= line["width"] + 0.01
            assert line["y"] + line["height"] <= card.height
            assert (
                line["x"]
                + (
                    text_width(line["text"], line["size"])
                    if line["centered"]
                    else line["width"]
                )
                <= 1000
            )
    assert document.cards[-1].y + document.cards[-1].height <= 1880


def test_method_defaults_explicit_selection_stale_and_reward_dedup():
    note = synthetic_note(methods=7, rewards=2)
    note["methods"][1]["title"] = "共同資格"
    data = project_infographic(note, empty_values())
    assert "共同資格" not in data["checked_methods"]
    assert [r["name"] for r in data["rewards"]] == ["獎勵 0", "獎勵 1"]
    assert data["remaining"] == 12
    values = {**empty_values(), "selected_methods": ["路線 3", "共同資格", "舊方法"]}
    data = project_infographic(note, values)
    assert data["steps"] == ["共同資格", "路線 3"]
    assert data["stale_methods"] == ["舊方法"]
    assert values["selected_methods"][-1] == "舊方法"
    values["selected_methods"] = []
    assert project_infographic(note, values)["steps"][0] == "進入場地"


def test_centered_layout_number_nodes_spacing_and_independent_crop():
    data = project_infographic(
        synthetic_note(methods=5),
        {**empty_values(), "big_number": "123", "number_label": "項獎勵"},
    )
    doc = render_infographic(data)
    assert abs(doc.cards[0].y - (1920 - doc.cards[-1].y - doc.cards[-1].height)) <= 1
    number = next(c for c in doc.cards if c.key == "number")
    assert number.lines[0]["size"] >= 160
    for line in number.lines:
        assert abs(line["x"] + text_width(line["text"], line["size"]) / 2 - 540) < 0.01
    steps = next(c for c in doc.cards if c.key == "steps")
    for line in steps.lines[1:]:
        assert line["y"] in (100, 224)
    assert "M785 165v30l-9 -9m9 9l9 -9" in doc.svg()
    assert steps.height == 308 <= MAX_HEIGHTS["steps"]
    rewards = next(c for c in doc.cards if c.key == "rewards")
    assert " ×1" in rewards.lines[1]["text"]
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
        if "×1" in (t.text or "")
    )
    assert text.text == "• 獎勵 0 ×1"
    assert text.attrib["{http://www.w3.org/XML/1998/namespace}space"] == "preserve"
    joined = doc.svg("rewards")
    collapsed = joined.replace(" 0 ×1", " 0×1")

    def png(svg):
        return svg_to_bytes(
            svg_string=svg, skip_system_fonts=True, font_files=[str(FONT_PATH)]
        )

    assert png(joined) != png(collapsed)
