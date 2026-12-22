"""Reset projection, existing calendar invariants and browser fixture export."""

import json
import os
from copy import deepcopy
from pathlib import Path

from bs4 import BeautifulSoup
from jinja2 import ChoiceLoader, FileSystemLoader
from test_calendar import NOW, events, period, record
from test_calendar_page import web as web
from test_resets import participation

from app.calendar import build_month, calendar_month
from app.main import templates
from app.resets import method_reset_rules


def with_resets(records):
    for index, activity in enumerate(records[:2]):
        activity["methods"].append(
            {
                "method_id": "weekly" + str(index),
                "title": "每週任務",
                "timeline": activity["timeline"],
                "own_sources": [
                    {
                        "source_id": "reset",
                        "text": "可購買次數會在每週四0:00增加10個(可累積)。",
                    },
                    {"source_id": "daily", "text": "每天0:00初始化"},
                ],
            }
        )


def test_existing_page_components_match_before_templates(web):
    client, records, _ = web
    url = "/calendar?month=2030-06&day=2030-06-09&expanded=2030-06-03"
    loader = templates.env.loader
    try:
        templates.env.loader = ChoiceLoader(
            [FileSystemLoader("tests/fixtures/calendar63"), loader]
        )
        templates.env.cache.clear()
        before = client.get(url).text
    finally:
        templates.env.loader = loader
        templates.env.cache.clear()
    # Preserve a concrete pre-change page output alongside browser evidence.
    out = os.environ.get("RESET_PREVIEW_DIR")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        Path(out, "calendar-before.html").write_text(before, encoding="utf-8")
    with_resets(records)
    after = client.get(url).text
    old, new = (BeautifulSoup(html, "html.parser") for html in (before, after))
    for selector in (
        ".calendar-bar",
        ".calendar-count:not(.calendar-reset)",
        ".calendar-sunday",
        ".calendar-unknown",
    ):
        assert [str(e) for e in old.select(selector)] == [
            str(e) for e in new.select(selector)
        ]
    # Headings and dates change; preserve event names, links and original sources.
    for selector in (
        ".calendar-date",
        "aside .activity-name",
        "aside .calendar-original",
    ):

        def content(page, selector=selector):
            return [
                (e.get("href"), e.get("data-source-id"), e.text.replace(" · 今天", ""))
                for e in page.select(selector)
            ]

        assert content(old) == content(new)


def test_reset_cards_filters_preloaded_panels_and_daily_exclusion(web):
    client, records, _ = web
    with_resets(records)
    before = deepcopy(records)
    url = "/calendar?month=2030-06&day=2030-06-06"
    soup = BeautifulSoup(client.get(url).text, "html.parser")
    assert records == before
    links = soup.select(".calendar-reset")
    assert len(links) == 4
    assert all(a["aria-label"] == "2 項重置" for a in links)
    assert links[0].select_one("svg[aria-hidden=true]")
    assert "每週重置 2 項" in links[0].select_one(".calendar-reset-tip").text
    assert [s["data-kind"] for s in soup.select("aside section[data-kind]")] == [
        "reset",
    ]
    cards = soup.select('aside section[data-kind="reset"] .activity-row')
    assert len(cards) == 2
    assert all(
        "週四 00:00" in c.text
        and "首週：公告未寫" in c.text
        and "每週增加 10個" in c.text
        for c in cards
    )
    assert cards[0].select_one('a[href="/activities/a0#weekly0"]')
    assert "每天0:00初始化" not in soup.text
    panel = soup.select_one("template").select_one('[data-calendar-panel="2030-06-06"]')
    assert str(panel) == str(soup.select_one("aside [data-calendar-panel]"))
    for query in ("&watched=1", "&notice=n0"):
        filtered = BeautifulSoup(client.get(url + query).text, "html.parser")
        assert all(
            a["aria-label"] == "1 項重置" for a in filtered.select(".calendar-reset")
        )
        assert (
            len(filtered.select('aside section[data-kind="reset"] .activity-row')) == 1
        )
    records[0]["methods"][-1]["timeline"] = {"participation": {}}
    result = build_month(records, "2030-06", now=NOW)
    assert {e["activity_id"] for e in events(result) if e["kind"] == "reset"} == {
        "a0",
        "a1",
    }


def test_database_official_method_evidence_only_and_select_only(summary_db):
    from sqlalchemy import event
    from test_summary_apply import HTML, reimport

    connection, *_ = summary_db
    html = HTML.replace("2026/01/01 ~ 2026/12/31", "2030/06/02 ~ 2030/06/28").replace(
        "<p>完成任務可領取測試幣十枚</p>", "<p>紀錄會於每週三0點進行初始化</p>"
    )
    reimport(connection, html)
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", capture)
    try:
        result = calendar_month(connection, "2030-06", now=NOW)
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    resets = [e for e in events(result) if e["kind"] == "reset"]
    assert resets
    assert {e["date"] for e in resets} == {
        "2030-06-05",
        "2030-06-12",
        "2030-06-19",
        "2030-06-26",
    }
    assert all(
        e["rule"]["details"][0]["text"] == "紀錄會於每週三0點進行初始化" for e in resets
    )
    assert all(s.lstrip().upper().startswith("SELECT") for s in statements)


def test_last_reset_does_not_exceed_exact_end_time(web):
    _, records, _ = web
    with_resets(records)
    records = records[:1]
    records[0]["methods"][-1]["timeline"] = {
        "participation": participation(start="2030-06-06T00:00", end="2030-06-20T00:00")
    }
    result = build_month(records, "2030-06", now=NOW)
    assert [e["date"] for e in events(result) if e["kind"] == "reset"] == [
        "2030-06-13",
        "2030-06-20",
    ]
    records[0]["methods"][-1]["timeline"]["participation"] = participation(
        start="2030-06-06T00:00", end="2030-06-19T23:59"
    )
    result = build_month(records, "2030-06", now=NOW)
    assert [e["date"] for e in events(result) if e["kind"] == "reset"] == [
        "2030-06-13",
    ]
    records[0]["methods"][-1]["own_sources"][0]["text"] = "每週四下午1:00初始化"
    records[0]["methods"][-1]["timeline"]["participation"] = participation(
        start="2030-06-06T00:00", end="2030-06-20T12:59"
    )
    result = build_month(records, "2030-06", now=NOW)
    assert [e["date"] for e in events(result) if e["kind"] == "reset"] == [
        "2030-06-06",
        "2030-06-13",
    ]


def test_export_reset_browser_pages(web):
    output = os.environ.get("RESET_PREVIEW_DIR")
    if not output:
        return
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    client, records, _ = web
    with_resets(records)
    pages = []
    for i, query in enumerate(
        (
            "month=2030-06",
            "month=2030-06&day=2030-06-06",
            "month=2030-07",
            "month=2030-06&day=2030-06-06&watched=1",
            "month=2030-06&day=2030-06-06&notice=n0",
        )
    ):
        url = "/calendar?" + query
        response = client.get(url)
        assert response.status_code == 200
        filename = f"reset-{i}.html"
        (out / filename).write_text(response.text, encoding="utf-8")
        pages.append({"url": url, "file": filename})
    (out / "preview-manifest.json").write_text(json.dumps(pages), encoding="utf-8")


def test_conflicting_first_week_is_pending_in_related_month_only(web):
    client, records, _ = web
    with_resets(records)
    records[0]["methods"][-1]["own_sources"].append(
        {"source_id": "conflict", "text": "首個週三除外"}
    )
    result = build_month(records, "2030-06", now=NOW, notice="n0")
    assert result["reset_pending"]
    assert not [e for e in events(result) if e["kind"] == "reset"]
    assert not build_month(records, "2030-07", now=NOW)["reset_pending"]
    assert not build_month(records, "2030-06", now=NOW, notice="n1")["reset_pending"]
    soup = BeautifulSoup(
        client.get("/calendar?month=2030-06&notice=n0").text, "html.parser"
    )
    assert (
        "首週規則與重置星期或規則不一致"
        in soup.select_one(".calendar-reset-pending").text
    )


def period_record():
    """Octopus celebration originals, paired with synthetic dates."""
    r = record()
    r["timeline"] = {}
    r["methods"] = [
        {
            "method_id": "common",
            "title": "活動期間與共同資格",
            "timeline": {"participation": participation()},
            "own_sources": [],
        },
        {
            "method_id": "weekly",
            "title": "每週任務",
            "timeline": {},
            "own_sources": [
                {
                    "source_id": "weekly",
                    "text": "🐙每週最多可完成3次，活動期間最多完成18次，"
                    "每週可簽到次數會於每週三0:00初始化。",
                }
            ],
        },
    ]
    return r


def test_method_period_precedence_and_unique_sibling_period():
    r = period_record()
    method = r["methods"][1]
    before = deepcopy(r)
    result = build_month([r], "2030-06", now=NOW)
    assert [e["date"] for e in events(result) if e["kind"] == "reset"] == [
        "2030-06-05",
        "2030-06-12",
        "2030-06-19",
        "2030-06-26",
    ]
    assert r == before
    # The sibling's source identity does not make the same range ambiguous.
    duplicate = deepcopy(r["methods"][0])
    duplicate["method_id"] = "duplicate"
    duplicate["timeline"]["participation"]["source"] = {
        "id": "different",
        "text": "其他期間來源",
    }
    r["methods"].append(duplicate)
    assert method_reset_rules(r, method) == method_reset_rules(
        before, before["methods"][1]
    )
    # A complete activity period takes precedence over sibling ranges.
    r["methods"].append(
        {
            "method_id": "different",
            "timeline": {"participation": period(start="2030-06-12")},
        }
    )
    r["timeline"] = {"participation": period(start="2030-06-10", end="2030-06-28")}
    (rule,) = method_reset_rules(r, method)["rules"]
    assert rule["first"].day == 12
    # A complete method period takes precedence over both of the above.
    method["timeline"] = {"participation": period(start="2030-06-17", end="2030-06-28")}
    (rule,) = method_reset_rules(r, method)["rules"]
    assert rule["first"].day == 19


def test_different_sibling_periods_are_pending_and_filters_apply(web):
    client, records, _ = web
    r = period_record()
    other = deepcopy(r["methods"][0])
    other["method_id"] = "other"
    other["timeline"] = {"participation": period(start="2030-06-10")}
    r["methods"].append(other)
    records[:] = [r]
    result = build_month(records, "2030-06", now=NOW)
    assert not [e for e in events(result) if e["kind"] == "reset"]
    (pending,) = result["reset_pending"]
    assert "多個不同的完整參加期間" in pending["reason"]
    assert pending["text"].startswith("🐙每週最多")
    assert pending["method_id"] == "weekly"
    assert not build_month(records, "2030-06", now=NOW, notice="other")["reset_pending"]
    assert not build_month(records, "2030-06", now=NOW, watched=True)["reset_pending"]
    soup = BeautifulSoup(client.get("/calendar?month=2030-06").text, "html.parser")
    assert "多個不同的完整參加期間" in soup.select_one(".calendar-reset-pending").text


def test_no_complete_effective_period_has_no_rules_and_evidence_is_not_inherited():
    r = period_record()
    method = r["methods"][1]
    r["methods"][0]["timeline"] = {}
    assert method_reset_rules(r, method) == {"rules": [], "pending": []}
    for missing in ("start", "end"):
        incomplete = participation()
        incomplete.pop(missing)
        method["timeline"] = {"participation": incomplete}
        assert not method_reset_rules(r, method)["rules"]
    r["methods"][0]["timeline"] = {"participation": participation()}
    method["own_sources"] = []
    method["shared_sources"] = [{"text": "可簽到次數於每週三0點初始化"}]
    assert not method_reset_rules(r, method)["rules"]


def test_phase_periods_are_kept_when_falling_back_to_activity():
    r = period_record()
    r["timeline"] = {
        "participation": {
            "phases": [
                period("2030-06-03", "2030-06-09"),
                period("2030-06-10", "2030-06-28"),
            ]
        }
    }
    method = r["methods"][1]
    method["own_sources"][0]["text"] = (
        "🐙每週可進行次數會於每週三0:00初始化。首個週三除外"
    )
    rules = method_reset_rules(r, method)["rules"]
    assert [rule["first"].day for rule in rules] == [19]


from test_summary_apply import summary_db as summary_db  # noqa: E402
