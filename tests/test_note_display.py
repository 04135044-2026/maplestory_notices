from copy import deepcopy

import pytest
from bs4 import BeautifulSoup

from app.main import templates
from app.note_display import present_note, reward_sentence_groups


def sentence_fact(fid, kind, text, evidences=(), **extra):
    labels = {
        "reward": "獎勵",
        "condition": "取得條件",
        "rewardQuantity": "獎勵數量",
        "rewardChance": "取得性質／機率",
        "costs": "費用",
        "payment": "付費條件",
    }
    return fact(
        fid,
        labels[kind],
        text,
        kind=kind,
        evidences=list(evidences),
        evidence=None,
        **extra,
    )


def project(facts):
    groups = []
    for f in facts:
        group = next((g for g in groups if g["label"] == f["label"]), None)
        if group is None:
            group = {"label": f["label"], "facts": [], "periods": []}
            groups.append(group)
        group["facts"].append(f)
    return reward_sentence_groups(groups)


@pytest.mark.parametrize(
    "kind", ["condition", "rewardQuantity", "rewardChance", "costs", "payment"]
)
def test_sentence_hidden_details_have_same_method_sentence_and_manual_survives(kind):
    e = {
        "source_id": "s",
        "kind": "text",
        "text": "⭐每天取得2個測試石。",
        "structure": {},
    }
    facts = [
        sentence_fact("r", "reward", "測試石", [e]),
        sentence_fact("d", kind, "2個", [e]),
        sentence_fact("m", kind, "個人內容", [e], manual=True),
    ]
    note = note_with(facts)
    before = deepcopy(note)
    page = render(note)
    assert "每天取得2個測試石。" in page.text
    assert not page.select_one('[data-fact-id="d"]')
    assert page.select_one('[data-fact-id="m"] .badge').text == "個人修正"
    assert "測試石" in [s.text for s in page.select(".fact-text strong")]
    assert note == before  # The API/source payload is not mutated.
    other = project([facts[1]])
    assert other[0]["facts"] == [facts[1]]  # No cross-method coverage.


@pytest.mark.parametrize("case", ["table", "text", "no_evidence", "condition_only"])
def test_sentence_missing_data_and_table_preservation(case, monkeypatch):
    import app.note_display as display

    e = {**source("s"), "kind": "table" if case == "table" else "text"}
    f = sentence_fact(
        "r",
        "condition" if case == "condition_only" else "reward",
        "合成獎品",
        [] if case == "no_evidence" else [e],
    )
    note = note_with([f], org_summary=True)
    before = deepcopy(note)
    page = render(note)
    assert note == before
    if case == "table":
        monkeypatch.setattr(
            display, "reward_sentence_groups", lambda groups, order: groups
        )
        assert str(page.select_one(".summary-table")) == str(
            render(note).select_one(".summary-table")
        )
        assert page.select_one(".summary-table") is not None
    elif case == "text":
        assert e["text"] in page.text
    else:
        assert page.select_one('[data-fact-id="r"]') is not None


def test_sentence_multiple_sources_names_order_escaping_and_deduplication():
    from app.key_terms import highlight_reward_sentence

    header = {"source_id": "h", "text": "獎品介紹", "kind": "text"}
    first = {"source_id": "a", "text": "✦短石與短石箱（<危險>）", "kind": "text"}
    second = {"source_id": "b", "text": "└短石箱數量", "kind": "text"}
    facts = [
        sentence_fact("r", "reward", "短石箱", [header, first, second]),
        sentence_fact("r2", "reward", "短石", [first]),
        sentence_fact("x", "reward", "不存在名稱", [second]),
        sentence_fact("label", "reward", "獎勵", [header]),
    ]
    rows = project(facts)[0]["facts"]
    assert [r["source_id"] for r in rows] == ["a", "b"]
    html = str(highlight_reward_sentence(rows[0]))
    assert "<strong>短石箱</strong>" in html and "<strong>短石</strong>" in html
    assert "&lt;危險&gt;" in html and "<strong><strong>" not in html
    assert str(highlight_reward_sentence(rows[1])).startswith(
        "<strong>不存在名稱</strong>"
    )
    plain = sentence_fact("p", "reward", "無來源")
    assert len(project([plain, {**plain, "id": "p2"}])[0]["facts"]) == 1


def source(source_id):
    return {
        "source_id": source_id,
        "text": "Official <script>source</script>",
        "structure": {
            "cells": [
                [
                    {
                        "text": "<b>heading</b>",
                        "heading": True,
                        "colspan": 2,
                        "rowspan": 3,
                    }
                ]
            ]
        },
    }


def fact(fid, label, text=None, source_id="A", **extra):
    return {
        "id": fid,
        "label": label,
        "text": text or fid,
        "manual": False,
        "evidence": source(source_id),
        **extra,
    }


def note_with(facts, **method_extra):
    return {
        "id": "activity",
        "title": "Activity",
        "official_url": "https://example.com",
        "state": "進行中",
        "expiring_soon": False,
        "needs_reanalysis": False,
        "incomplete": False,
        "eligibility": None,
        "shared_eligibility": None,
        "makeup": [],
        "periods": [],
        "methods": [
            {
                "id": "method",
                "title": "Method",
                "state": "進行中",
                "expiring_soon": False,
                "periods": [],
                "facts": facts,
                "summary_pending": False,
                "originals": [],
                **method_extra,
            }
        ],
    }


def render(note, order=(), period_sources=None):
    return BeautifulSoup(
        templates.get_template("activity.html").render(
            note={**note, "display": present_note(note, order, period_sources)}
        ),
        "html.parser",
    )


@pytest.mark.parametrize("placement", ["method", "shared", None])
def test_verified_text_only_appears_below_a_placed_image_not_its_original(placement):
    image = {
        "src": "/images/" + "a" * 64,
        "caption": "官方原圖",
        "verified_text": {"text": "<script>核對文字</script>"},
        "method_id": "method" if placement == "method" else None,
    }
    note = note_with(
        [fact("reward", "獎勵")], images=[image] if placement == "method" else []
    )
    note["images"] = [image] if placement == "shared" else []
    note["methods"][0]["facts"][0]["evidence"]["images"] = [image]
    before = deepcopy(note)
    page = render(note)
    assert len(page.select(".official-image")) == (2 if placement else 1)
    assert len(page.select(".verified-image-text")) == int(placement is not None)
    originals = page.select_one(".method-originals")
    assert originals.img["data-src"] == image["src"]
    assert originals.figcaption.text == image["caption"]
    assert not originals.select(".verified-image-text")
    if placement:
        selector = (
            ".method-organized > .official-image > .verified-image-text"
            if placement == "method"
            else "main > .official-image > .verified-image-text"
        )
        assert page.select_one(selector).pre.text == image["verified_text"]["text"]
    assert not page.select(
        "script:not([src='/note-images.js']):not([src='/partial.js']):not([src='/admin.js'])"
    )
    assert note == before


def test_group_order_relative_order_missing_data_and_one_originals_block():
    facts = [
        fact("limit", "限制"),
        fact("step1", "步驟", "<script>step</script>", "B"),
        fact("reward1", "獎勵"),
        fact("step2", "步驟", source_id="B"),
        fact("unknown", "未來標籤", source_id="C"),
        fact("eligibility", "參加資格"),
        fact("missing1", "待確認", source_id="D"),
        fact("cost", "費用"),
        fact("condition", "取得條件"),
        fact("reward2", "獎勵"),
        fact("missing2", "待確認", source_id="D"),
    ]
    facts[4]["evidence"]["structure"] = {}
    note = note_with(facts)
    before = deepcopy(note)
    display = present_note(note, ["D", "B", "A", "B", "C"])
    assert note == before
    view = display["methods"]["method"]
    assert [g["label"] for g in view["groups"]] == [
        "參加資格",
        "步驟",
        "取得條件",
        "獎勵",
        "限制",
        "費用",
        "未來標籤",
    ]
    assert [f["id"] for f in view["groups"][1]["facts"]] == ["step1", "step2"]
    assert [s["source_id"] for s in view["originals"]] == ["D", "B", "A", "C"]
    page = render(note, ["D", "B", "A", "B", "C"])
    assert [dt.text for dt in page.select(".fact-label")] == [
        "限制",
        "怎麼做",
        "取得條件",
        "獎勵",
        "費用",
        "未來標籤",
    ]
    assert page.select_one(".missing-data > summary").text == "資料缺漏（2）"
    assert [li["data-fact-id"] for li in page.select(".missing-data li")] == [
        "missing1",
        "missing2",
    ]
    assert not page.select_one(".missing-data").has_attr("open")
    assert page.select_one("article > [data-method-original]")
    originals = page.select("article details.method-originals")
    assert len(originals) == 1 and originals[0].summary.text == "看官方原文 ＋"
    assert not originals[0].has_attr("open")
    assert [s["data-source-id"] for s in originals[0].select("section")] == [
        "D",
        "B",
        "A",
        "C",
    ]
    assert not page.select(
        "script:not([src='/note-images.js']):not([src='/partial.js'])"
        ":not([src='/admin.js']), "
        "b:not(nav.site-nav > a.admin-entry > b.admin-count[data-count='total'])"
    )
    assert originals[0].select_one("pre").text == "Official <script>source</script>"
    assert (
        page.select_one('[data-fact-id="step1"] .fact-text').text
        == "<script>step</script>"
    )
    assert page.select_one('th[colspan="2"][rowspan="3"]').text == "<b>heading</b>"
    assert not page.select(".note-fact details") and "核對原文" not in page.text


def test_period_containment_requires_same_source_and_keeps_manual_values():
    period = {
        "kind": "participation",
        "label": "參加期間",
        "text": "2026/01/01 ～ 01/02（時刻未載明）",
    }
    method_period = {
        "kind": "opening",
        "label": "開領時間",
        "text": "開領：2026/01/03 09:00（時間待確認）",
    }
    facts = [
        fact("header-duplicate", "參加期間", period["text"], "A"),
        fact("method-duplicate", "開領時間", " 2026/01/03 09:00 ", "B"),
        fact("different-source", "開領時間", "2026/01/03 09:00", "C"),
        fact("partial-containment", "開領時間", "2026/01/03 09:00～01/04 10:00", "B"),
        fact("different-precision", "參加期間", "2026/01/01 09:00 ～ 01/02 23:59"),
        fact("extra-condition", "開領時間", method_period["text"] + "，完成任務後"),
        fact("different-label", "領獎期間", period["text"]),
        fact(
            "manual",
            "參加期間",
            period["text"],
            manual=True,
            needs_review=True,
            evidence=None,
        ),
    ]
    note = note_with(facts, periods=[method_period])
    note["periods"] = [period]
    sources = {"activity": {"participation": "A"}, "method": {"opening": "B"}}
    view = present_note(note, ["B", "A", "C"], sources)["methods"]["method"]
    assert [f["id"] for f in view["duplicates"]] == [
        "header-duplicate",
        "method-duplicate",
    ]
    assert {f["id"] for g in view["groups"] for f in g["facts"]} == {
        "different-precision",
        "extra-condition",
        "different-label",
        "different-source",
        "partial-containment",
        "manual",
    }
    assert [s["source_id"] for s in view["originals"]] == ["B", "A", "C"]
    assert not present_note(note, [])["methods"]["method"]["duplicates"]
    page = render(note, period_sources=sources)
    assert not page.select(
        '[data-fact-id="header-duplicate"], [data-fact-id="method-duplicate"]'
    )
    assert page.select_one('[data-fact-id="manual"] .badge').text == "個人修正"
    assert "來源或自動摘要已變更，請核對個人修正" in page.text
    assert (
        page.select_one('.activity-meta [data-label="參加期間"]').text
        == "參加期間：" + period["text"]
    )
    labels = [dt.text for dt in page.select("article dt")]
    assert len(labels) == len(set(labels))
    assert labels[:2] == ["開領時間", "參加期間"]
    opening = next(
        dt for dt in page.select("article dt") if dt.text == "開領時間"
    ).find_next_sibling("dd")
    assert opening.select_one("li").text == method_period["text"]
    assert opening.select_one(".period-list").find_next_sibling("ul").get("class") == [
        "fact-list"
    ]


def test_period_and_fact_share_one_heading_even_with_different_content():
    period = {
        "kind": "participation",
        "label": "參加期間",
        "text": "2026/01/01 ～ 01/02",
    }
    note = note_with(
        [
            fact("eligibility", "參加資格"),
            fact("other-period", "參加期間", "另一期間說明"),
        ],
        periods=[period],
    )
    page = render(note)
    assert [dt.text for dt in page.select("article dt")] == ["參加期間"]
    assert "eligibility" in page.select_one(".activity-meta").text
    period_group = page.select("article dd")[0]
    assert period_group.select_one(".period-list li").text == period["text"]
    assert period_group.select_one(".fact-text").text == "另一期間說明"


@pytest.mark.parametrize(
    "state,expiring,shown",
    [("進行中", False, False), ("進行中", True, True), ("已結束", False, True)],
)
def test_method_badge_is_hidden_only_when_state_and_expiry_match(
    state, expiring, shown
):
    page = render(note_with([], state=state, expiring_soon=expiring))
    assert bool(page.select("article > .method-organized > .state-badge")) is shown
    assert len(page.select(".activity-state > .state-badge")) == 1


def test_header_omits_empty_rows_and_collapses_unique_originals():
    note = note_with([])
    note["eligibility"] = {"text": "未載明／待確認", "evidence": None}
    note["periods"] = [
        {"kind": "participation", "label": "參加期間", "text": "公告未載明"}
    ]
    assert not render(note).select(".note-summary")
    note["eligibility"] = {"text": "資格", "evidence": source("A")}
    note["shared_eligibility"] = {"text": "共用資格", "evidence": source("B")}
    note["makeup"] = [{"text": "補完規則", "evidence": source("A")}]
    page = render(note, ["B", "A"])
    assert [
        span["data-label"] for span in page.select(".activity-meta [data-label]")
    ] == [
        "參加資格",
        "版本共用資格",
        "補完規則",
    ]
    blocks = page.select(".note-summary details")
    assert len(blocks) == 1 and blocks[0].summary.text == "官方原文"
    assert not blocks[0].has_attr("open")
    assert [s["data-source-id"] for s in blocks[0].select("section")] == ["B", "A"]


def test_no_accepted_facts_keeps_pending_message_and_fallback_originals():
    note = note_with(
        [], summary_pending=True, originals=[source("A"), source("A"), source("B")]
    )
    page = render(note, ["B", "A"])
    assert "活動摘要尚未完成" in page.text
    blocks = page.select("article details")
    assert len(blocks) == 1 and blocks[0].summary.text == "看官方原文 ＋"
    assert [s["data-source-id"] for s in blocks[0].select("section")] == ["B", "A"]


def test_eligibility_covered_sources():
    blocks = [
        {"id": "B64", "text": "活動資格："},
        {"id": "B65", "text": "(1) 創建角色時，指定為究極燃燒MAX的角色"},
        {
            "id": "B66",
            "text": (
                "(2) 參加挑戰連接，並利用活動左側星星指定為"
                "究極燃燒MAX或究極燃燒MAX安可的角色"
            ),
        },
        {"id": "B67", "text": "(3) 究極燃燒MAX安可的角色"},
        {"id": "B68", "text": "(4) 究極燃燒MAX加速器效果套用中的角色"},
        {
            "id": "B69",
            "text": (
                "※在角色選單中，指定Lv200~258的角色使用究極燃燒MAX時，"
                "無法參加燃燒衝刺班。"
            ),
        },
    ]
    sources = [{"source_id": b["id"], "text": b["text"]} for b in blocks]
    facts = [
        fact(
            b["id"],
            "參加資格",
            "摘要改寫：" + b["text"],
            kind="eligibility",
            evidences=[sources[i]],
        )
        for i, b in enumerate(blocks[1:], 1)
    ]
    view = present_note(note_with(facts, rule_sources=sources), [])["methods"]["method"]
    assert [f["id"] for g in view["groups"] for f in g["facts"] if "id" in f] == ["B69"]


def test_review_multisource_rewards_and_details_remain_visible():
    a = {"source_id": "a", "kind": "text", "text": "甲石與全新戰利品"}
    b = {"source_id": "b", "kind": "text", "text": "額外效果全屬性+30"}
    fs = [
        sentence_fact("a", "reward", "甲石", [a]),
        sentence_fact("b", "reward", "乙箱", [a, b]),
        sentence_fact("d", "condition", "額外限制", [a, b]),
    ]
    rows = [f for g in project(fs) for f in g["facts"]]
    assert fs[2] in rows
    assert any("乙箱" in f["text"] or "乙箱" in f.get("reward_names", []) for f in rows)
    assert [f["source_id"] for f in rows if "source_id" in f] == ["a"]
    fs[1] = sentence_fact("b", "reward", "甲石全屬性+30", [a, b])
    rows = [f for g in project(fs) for f in g["facts"]]
    assert any(f.get("id") == "b" for f in rows)  # Preserve reward effects, too.


def test_review_leading_decorations_preserve_meaningful_characters():
    prefixes = ["🐑", "🎄", "🐰", "🐙", "🌵", "🕯️", "🔴", "🌌", "🦦", "✦└", "🏳️‍🌈"]
    for prefix in prefixes:
        for meaningful in ["※", "（1）", "【", "「", "1", "+", "-", "−"]:
            text = meaningful + "測試石，句中🐑保留"
            e = {"source_id": "a", "kind": "text", "text": prefix + " " + text}
            assert (
                project([sentence_fact("r", "reward", "測試石", [e])])[0]["facts"][0][
                    "text"
                ]
                == text
            )
