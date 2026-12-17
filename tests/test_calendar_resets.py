"""Reset projection, existing calendar invariants and browser fixture export."""

import json
import os
from copy import deepcopy
from pathlib import Path

from bs4 import BeautifulSoup
from jinja2 import ChoiceLoader, FileSystemLoader
from test_calendar import NOW, events
from test_calendar_page import web as web
from test_resets import participation

from app.calendar import build_month, calendar_month
from app.main import templates


def with_resets(records):
    for index, record in enumerate(records[:2]):
        record["methods"].append(
            {
                "method_id": "weekly" + str(index),
                "title": "每週任務",
                "timeline": record["timeline"],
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
    url = "/calendar?month=2030-06&day=2030-06-09"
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
        "aside [data-calendar-panel]",
        ".calendar-date",
    ):
        assert [str(e) for e in old.select(selector)] == [
            str(e) for e in new.select(selector)
        ]


def test_reset_cards_filters_preloaded_panels_and_daily_exclusion(web):
    client, records, _ = web
    with_resets(records)
    before = deepcopy(records)
    url = "/calendar?month=2030-06&day=2030-06-06"
    soup = BeautifulSoup(client.get(url).text, "html.parser")
    assert records == before
    links = soup.select(".calendar-reset")
    assert len(links) == 4
    assert all(a["aria-label"] == "2項重置" for a in links)
    assert links[0].select_one("svg[aria-hidden=true]")
    assert "每週重置 2 項" in links[0].select_one(".calendar-reset-tip").text
    assert [s["data-kind"] for s in soup.select("aside section[data-kind]")] == [
        "sunday",
        "reset",
        "start",
        "end",
        "claim_end",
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
            a["aria-label"] == "1項重置" for a in filtered.select(".calendar-reset")
        )
        assert (
            len(filtered.select('aside section[data-kind="reset"] .activity-row')) == 1
        )
    records[0]["methods"][-1]["timeline"] = {"participation": {}}
    result = build_month(records, "2030-06", now=NOW)
    assert {e["activity_id"] for e in events(result) if e["kind"] == "reset"} == {"a1"}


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
        "2030-06-06",
        "2030-06-13",
        "2030-06-20",
    ]
    records[0]["methods"][-1]["timeline"]["participation"] = participation(
        start="2030-06-06T00:00", end="2030-06-19T23:59"
    )
    result = build_month(records, "2030-06", now=NOW)
    assert [e["date"] for e in events(result) if e["kind"] == "reset"] == [
        "2030-06-06",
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


from test_summary_apply import summary_db as summary_db  # noqa: E402
