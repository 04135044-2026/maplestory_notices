"""Official tables, dated benefits and owned images preserve display evidence."""

from copy import deepcopy

import pytest
from test_note_display import fact, note_with, render
from test_summary_display import table, table_fact

from app.date_groups import date_groups
from app.images import attach_images
from app.note_display import present_note


def text(sid, value, **extra):
    return {"source_id": sid, "text": value, "kind": "text", "structure": {}, **extra}


def test_every_owned_table_without_facts_and_mixed_citation_prose():
    h = text("H", "獎勵", heading=True)
    p, q = text("P", "使用箱子，有機會取得以下道具"), text("Q", "需要先完成任務")
    t, u = table("T", 40), table("U", 41)
    facts = [table_fact("mixed", sources=[t, p, q, h])]
    note = note_with(facts, org_summary=True, own_sources=[h, q, p, t, u])
    before = deepcopy(note)
    page = render(note, ["H", "Q", "P", "T", "U"])
    assert [s.text for s in page.select(".summary-table > .reward-caption")] == [
        p["text"]
    ]
    assert [len(s.select("tr")) for s in page.select(".summary-table")] == [40, 41]
    assert not page.select(".summary-table tr[hidden]")
    assert [s.text.strip() for s in page.select(".table-prose")] == [q["text"]]
    assert not page.select(".note-fact, .fact-label")
    assert note == before
    note["methods"][0]["facts"].append(table_fact("visible", "limits", [q, t]))
    assert not render(note).select(".table-prose")


PERIOD = {"start": {"date": "2026-12-02"}, "end": {"date": "2027-01-12"}}


def dated_sources():
    return [
        text("P", "每週優惠"),
        text("1", "12/6"),
        text("2", "經驗值+300%"),
        text("3", "12/13"),
        text("4", "額外獎勵"),
        text("5", "1/3"),
        text("6", "優惠三"),
        text("7", "1/10"),
        text("8", "優惠四"),
        text("9", "本公司保留修改活動內容之權利。"),
    ]


def test_dated_groups_cross_year_original_ids_and_manual_priority():
    sources = dated_sources()
    value = date_groups(sources, PERIOD)
    assert [g["date"] for g in value["groups"]] == [
        "2026-12-06",
        "2026-12-13",
        "2027-01-03",
        "2027-01-10",
    ]
    assert all(g["label"].endswith("（日）") for g in value["groups"])
    assert value["groups"][0]["sources"][0]["source_id"] == "2"
    assert all(s["source_id"] != "9" for g in value["groups"] for s in g["sources"])
    note = note_with(
        [fact("auto", "獎勵"), fact("manual", "獎勵", manual=True)],
        is_v2=True,
        own_sources=sources,
        rule_sources=sources,
        participation=PERIOD,
        summary_pending=True,
    )
    page = render(note)
    assert len(page.select(".date-benefit")) == 4
    assert [f["data-fact-id"] for f in page.select(".note-fact")] == ["manual"]
    assert "活動摘要尚未完成" not in page.text
    originals = present_note(note, [str(i) for i in range(10)])["methods"]["method"][
        "originals"
    ]
    assert originals[-1]["source_id"] == "9"


@pytest.mark.parametrize(
    "change", ["one", "descending", "empty", "outside", "ambiguous", "no_period"]
)
def test_invalid_dated_sections_fall_back_entirely(change):
    sources, period = dated_sources()[:5], deepcopy(PERIOD)
    if change == "one":
        sources = sources[:3]
    if change == "descending":
        sources[3] = text("3", "12/1")
    if change == "empty":
        sources = sources[:-1]
    if change == "outside":
        sources[3] = text("3", "2/13")
    if change == "ambiguous":
        period["end"]["date"] = "2027-12-31"
    if change == "no_period":
        period = {}
    assert date_groups(sources, period) is None


def test_v2_owned_images_shop_selection_priority_dedup_and_deferred():
    a, b = "https://tw.hicdn.beanfun.com/a.png", "https://tw.hicdn.beanfun.com/b.png"
    evidence = {
        "A": text("A", "圖片說明", images=[]),
        "B": text("B", "圖二", images=[]),
    }
    evidence["A"]["structure"] = {"images": [a, a, "http://evil.test/x.png"]}
    evidence["B"]["structure"] = {"images": [b]}
    note = note_with([], is_v2=True)
    note.update(title="活動商店", official_url="https://example.com")
    context = {
        "shop_images": [],
        "announcement": False,
        "snapshot": "s",
        "images": [],
        "method_images": {},
    }
    links = [
        {"method_id": "method", "source_id": sid, "role": "own"} for sid in evidence
    ]
    attach_images(
        note, context, evidence, {b: {"selected": False}}, links=links, is_v2=True
    )
    method = note["methods"][0]
    assert [i["url"] for i in method["images"]] == [a]
    assert [i["url"] for i in method["collapsed_images"]] == [b]
    page = render(note)
    assert page.select_one(".method-images img")["data-src"] == b
    assert not page.select_one(".method-images img").has_attr("src")
    assert page.select_one(".method-images .image-official-link")
    assert all(not s["images"] for s in evidence.values())
