"""Activity and calendar presentation preserves the published content."""

from copy import deepcopy

import pytest
from bs4 import BeautifulSoup
from starlette.requests import Request
from test_note_display import fact, note_with

from app.main import templates
from app.note_display import present_note


def render_activity(note, **context):
    return BeautifulSoup(
        templates.env.get_template("activity.html").render(
            request=Request(
                {"type": "http", "path": "/activities/activity", "headers": []}
            ),
            note={**note, "display": present_note(note, [])},
            **context,
        ),
        "html.parser",
    )


def test_activity_header_jumps_and_all_methods_preserve_facts_and_sources():
    note = note_with([fact("steps", "步驟", "登入後領取<script>")])
    note["periods"] = [
        {
            "kind": "participation",
            "label": "參加期間",
            "text": "2026/12/02 ～ 2027/02/23",
        }
    ]
    note["eligibility"] = {"text": "Lv101 以上"}
    note["methods"].append(
        {**deepcopy(note["methods"][0]), "id": "second", "title": "另一玩法"}
    )
    for method in note["methods"]:
        method["facts"][0]["evidences"] = [
            {
                "source_id": f"{method['id']}-{i}",
                "kind": "text",
                "text": f"{method['title']}原文{i}<script>",
                "structure": {},
            }
            for i in (1, 2)
        ]
    before = deepcopy(note)
    soup = render_activity(
        note,
        qa_available=True,
        qa_key_ready=True,
        watch=dict(id="activity", saved=False, changed=False, kind="activity"),
    )
    header = soup.select_one(".activity-heading")
    assert header.h1.text == "Activity"
    assert "Lv101 以上" in header.select_one(".activity-meta").text
    assert "2026/12/02 ～ 2027/02/23" in header.select_one(".activity-meta").text
    assert (
        header.select_one('form[action="/watch"] input[name=back]')["value"]
        == "/activities/activity"
    )
    assert header.select_one('a[href="#activity-question"]')
    assert soup.select_one('#activity-question form[action="/qa"]')
    assert [a["href"] for a in soup.select(".method-jumps a")] == ["#method", "#second"]
    assert [a["id"] for a in soup.select("article.note-method")] == ["method", "second"]
    assert all(not a.has_attr("hidden") for a in soup.select("article.note-method"))
    assert [f.text for f in soup.select(".fact-text")] == ["登入後領取<script>"] * 2
    assert len(soup.select("details[data-method-original]")) == 2
    for method in before["methods"]:
        card = soup.select_one(f"article#{method['id']}")
        entrances = card.select("details[data-method-original]")
        assert len(entrances) == 1
        entrance = entrances[0]
        assert entrance["id"] == f"original-{method['id']}"
        assert len(soup.select(f"#{entrance['id']}")) == 1
        assert [s.text for s in entrance.select(":scope > summary")] == [
            "看官方原文 ＋"
        ]
        assert not entrance.has_attr("open")
        originals = entrance.select(".original-scroll > section")
        expected = method["facts"][0]["evidences"]
        assert [s["data-source-id"] for s in originals] == [
            s["source_id"] for s in expected
        ]
        assert [s.get_text(strip=True) for s in originals] == [
            s["text"] for s in expected
        ]
        assert not entrance.select("script")
    assert not soup.select(".note-fact script")
    assert note == before


def test_activity_single_method_has_no_jump_and_read_only_keeps_public_links():
    soup = render_activity(note_with([]), read_only=True, qa_available=True)
    assert not soup.select(".method-jumps, .watch-form, .qa-activity, .note-toolbar")
    assert soup.select_one('.activity-actions a[href="https://example.com"]')
    assert soup.select_one('.activity-actions a[href$="/infographic"]')
    assert not soup.select(".fact-label")


def test_header_uses_shared_official_method_eligibility_when_note_has_none():
    note = note_with([fact("eligible", "參加資格", "Lv101，以帳號為單位")])
    page = render_activity(note)
    assert "Lv101，以帳號為單位" in page.select_one(".activity-meta").text
    assert not page.select_one('[data-fact-id="eligible"]')


def test_activity_omits_empty_fact_and_period_headings():
    note = note_with(
        [dict(fact("empty", "費用"), text=" ")],
        periods=[dict(kind="claim", label="領獎期間", text="公告未載明")],
    )
    page = render_activity(note)
    assert not page.select(".fact-label")


def test_method_explanation_orders_limits_steps_rewards_and_costs():
    note = note_with(
        [
            fact(str(i), label)
            for i, label in enumerate(("費用", "獎勵", "步驟", "限制"))
        ]
    )
    page = render_activity(note)
    assert [e.text for e in page.select(".fact-label")] == [
        "限制",
        "怎麼做",
        "獎勵",
        "費用",
    ]
    assert sorted(e["data-fact-id"] for e in page.select(".note-fact")) == [
        "0",
        "1",
        "2",
        "3",
    ]


def reward_note(count=55, spans=False):
    note = note_with([], org_summary=True)
    rows = [[{"text": text, "heading": True} for text in ("次數", "獎勵", "數量")]]
    rows += [
        [{"text": str(i)}, {"text": f"獎勵{i}"}, {"text": "×1"}]
        for i in range(1, count + 1)
    ]
    if spans:
        rows[1][1]["rowspan"] = 2
        rows[2].pop(1)
    source = dict(
        source_id="rewards", kind="table", text="官方獎勵表", structure={"cells": rows}
    )
    note["methods"][0]["own_sources"] = [source]
    return note


def test_reward_rows_are_all_in_html_without_js_and_keep_original_cells():
    note = reward_note()
    before = deepcopy(note)
    soup = render_activity(note)
    card = soup.select_one(".note-method.method-wide")
    rewards = card.select_one(".method-rewards")
    assert [row.text for row in rewards.select(".reward-name")] == [
        f"獎勵{i}" for i in range(1, 56)
    ]
    assert len(rewards.select(".reward-row")) == 55
    assert not rewards.select(".reward-row[hidden]")
    assert rewards.select_one("button.reward-toggle[hidden]")["aria-expanded"] == "true"
    assert "顯示全部 55 次" in rewards.select_one("button").text
    assert soup.select_one("#method-rewards-row-40").text.strip().startswith("40")
    assert note == before


def test_numbered_reward_continuations_keep_multiple_items_under_the_same_occurrence():
    note = reward_note()
    rows = note["methods"][0]["own_sources"][0]["structure"]["cells"]
    rows[-1][0]["rowspan"] = 2
    rows.append([{"text": "額外獎勵"}, {"text": "2000"}])
    page = render_activity(note)
    assert len(page.select(".reward-row")) == 55
    last = page.select_one("#method-rewards-row-55")
    assert [s.text for s in last.select(".reward-name")] == ["獎勵55", "額外獎勵"]
    assert [s.text for s in last.select(".reward-quantity")] == ["×1", "2000"]
    assert "顯示全部 55 次" in page.select_one(".reward-toggle").text


def test_complex_reward_table_keeps_spans_and_complete_rows():
    soup = render_activity(reward_note(spans=True))
    table = soup.select_one(".method-rewards table")
    assert table.select_one('td[rowspan="2"]').text == "獎勵1"
    assert len(table.select("tr")) == 56
    assert not table.select("tr[hidden]")
    assert soup.select_one(".method-rewards [data-reward-table]")


@pytest.mark.parametrize(
    "days,selected",
    [
        ({"2030-06-01": [{"kind": "start"}]}, "2030-06-01"),
        ({"2030-06-09": [{"kind": "end"}]}, "2030-06-09"),
        ({}, "2030-06-01"),
    ],
)
def test_calendar_default_selection_uses_today_then_next_event(days, selected):
    from test_calendar import NOW

    from app.calendar import build_month
    from app.calendar_display import present_calendar

    data = build_month([], "2030-06", now=NOW)
    for day, events in days.items():
        data["days"][day] = events
    before = deepcopy(data)
    view = present_calendar(data)
    assert view["day"] == selected
    assert view["selected_panel"]["day"] == selected
    assert data == before
    assert present_calendar(data, day="2030-06-30")["day"] == "2030-06-30"


def test_calendar_bars_opt_in_keeps_daily_events_counts_and_urls():
    from urllib.parse import parse_qs, urlsplit

    from test_calendar import NOW, record

    from app.calendar import build_month
    from app.calendar_display import present_calendar

    data = build_month([record()], "2030-06", now=NOW)
    before = deepcopy(data)
    hidden = present_calendar(data)
    assert not any(w["bars"] or w["hidden"] for w in hidden["weeks"])
    params = {
        k: v[0] for k, v in parse_qs(urlsplit(hidden["periods_url"]).query).items()
    }
    opened = present_calendar(data, **{k: v for k, v in params.items() if k != "month"})
    assert any(w["bars"] for w in opened["weeks"])
    assert opened["days"] == hidden["days"] == before["days"]
    assert present_calendar(data, notice="n")["show_periods"]
    assert present_calendar(data, expanded="2030-06-03")["show_periods"]
    assert not present_calendar(data, expanded="bad")["show_periods"]
    assert data == before


def test_calendar_compact_header_day_panel_and_export_html():
    from test_calendar import NOW, record

    from app.calendar import build_month
    from app.calendar_display import present_calendar

    view = present_calendar(
        build_month([record()], "2030-06", now=NOW), day="2030-06-01"
    )
    soup = BeautifulSoup(
        templates.env.get_template("calendar.html").render(
            calendar=view,
            read_only=True,
            request=Request({"type": "http", "path": "/calendar", "headers": []}),
        ),
        "html.parser",
    )
    assert soup.select_one(".calendar-heading h1").text == "2030 年 6 月"
    assert soup.select_one(".calendar-heading [rel=prev]").text == "← 5 月"
    assert soup.select_one(".calendar-heading [rel=next]").text == "7 月 →"
    assert soup.select_one(".calendar-heading .calendar-filters")
    assert "顯示公告期間" in soup.select_one(".calendar-periods-toggle").text
    assert not soup.select(".calendar-bar")
    assert soup.select_one("aside .calendar-day-summary")
    assert not soup.select("aside .overview-heading")
    assert soup.select_one(".calendar-date[aria-current=date]").text.strip() == "1"


def test_duplicate_qualification_becomes_compact_and_is_not_a_jump():
    note = note_with([fact("q", "參加資格", "Lv101")])
    note["methods"].append(
        {
            **deepcopy(note["methods"][0]),
            "id": "other",
            "facts": [fact("s", "步驟", "登入")],
        }
    )
    note["eligibility"] = {"text": "Lv101"}
    page = render_activity(note)
    assert page.select_one("#method.method-compact.method-wide")
    assert not page.select_one('.method-jumps a[href="#method"]')
    assert page.select_one("#original-method")
    assert page.select_one("#other.method-wide")
    assert "Lv101" not in page.select_one("#method .method-description").text


def test_single_and_odd_short_methods_fill_the_row():
    note = note_with([fact("s", "步驟", "登入")])
    assert render_activity(note).select_one("#method.method-wide")
    for i in range(2):
        note["methods"].append({**deepcopy(note["methods"][0]), "id": f"other{i}"})
    page = render_activity(note)
    assert not page.select_one("#method.method-wide")
    assert page.select_one("#other1.method-wide")


def test_header_labels_and_deduplicates_equal_announcement_period():
    note = note_with([])
    note["periods"] = [{"kind": "participation", "label": "參加期間", "text": "same"}]
    note["makeup"] = [{"text": "補完內容"}]
    page = render_activity(note)
    assert "參加期間：same" in page.select_one(".activity-meta").text
    assert "補完規則：補完內容" in page.select_one(".activity-meta").text

    from app.periods import period_text

    note["announcement_period"] = {"permanent": True}
    note["periods"][0]["text"] = period_text(note["announcement_period"])
    assert not render_activity(note).select_one('[data-label="整篇公告的活動時間"]')
    note["periods"][0]["text"] = "different"
    assert (
        "整篇公告的活動時間："
        in render_activity(note).select_one(".activity-meta").text
    )


def test_different_qualification_and_numeric_quantity_are_preserved():
    note = reward_note(2)
    note["eligibility"] = {"text": "Lv101"}
    note["methods"][0]["facts"] = [fact("q", "參加資格", "Lv200")]
    rows = note["methods"][0]["own_sources"][0]["structure"]["cells"]
    rows[1][-1]["text"] = "12"
    page = render_activity(note)
    assert page.select_one('[data-fact-id="q"]').text == "Lv200"
    assert [e.text for e in page.select(".numeric-quantity")] == ["12"]
    assert [e.text for e in page.select(".reward-quantity")] == ["12", "×1"]


def test_question_has_one_disclosure_control_and_no_js_form():
    page = render_activity(note_with([]), qa_available=True, qa_key_ready=True)
    assert page.select_one('.activity-actions a[data-disclosure="activity-question"]')
    assert page.select_one('#activity-question[open] form[action="/qa"]')
    assert "qa-activity > summary { display: none; }" in str(page)


@pytest.mark.parametrize(
    "text", ["活動資格：Lv101 以上", "參加資格: Lv101", "Lv101 以上"]
)
def test_header_qualification_has_only_one_label_and_keeps_text(text):
    note = note_with([])
    note["eligibility"] = {"text": text}
    before = deepcopy(note)
    header = render_activity(note).select_one("dl.activity-meta")
    rows = header.select(".summary-row")
    qualification = [row for row in rows if "資格" in row.select_one("dt").text]
    assert len(qualification) == 1
    row = qualification[0]
    label, content = (
        text.replace(":", "：").split("：", 1)
        if "資格" in text.split("Lv")[0]
        else ("參加資格", text)
    )
    assert row.select_one("dt").get_text() == f"{label}："
    assert row.select_one("dd").get_text().strip() == content.strip()
    assert header.get_text().count("資格") == 1
    assert note == before
