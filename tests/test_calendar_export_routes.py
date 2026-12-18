"""Range-aware calendar routes with synthetic data, outside held-out E1-E5."""

import json
import os
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from icalendar import Calendar
from sqlalchemy import event
from test_calendar import NOW, period
from test_calendar_export import export_web as export_web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.calendar_export import EMPTY_SELECTION, export_activities
from app.calendar_export_store import record_exports, saved_exports
from app.periods import TAIPEI
from maintenance.calendar_rollout import inventory


def page(client, query=""):
    response = client.get("/calendar?month=2030-06" + query)
    return response, BeautifulSoup(response.text, "html.parser")


def query(url):
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def test_default_shortcuts_and_custom_state_across_all_navigation(export_web):
    client, records, _, _ = export_web
    _, soup = page(client)
    form = soup.select_one(".export-range")
    assert form.select_one("[name=export_start]")["value"] == "2030-06-01"
    assert form.select_one("[name=export_end]")["value"] == ""
    assert soup.select_one(".export-shortcuts [aria-current=true]").text == "今天以後"
    _, month = page(client, "&export_range=month&export_open=1")
    assert month.select_one(".calendar-export").has_attr("open")
    assert (
        month.select_one(".export-download [name=export_end]")["value"] == "2030-06-30"
    )
    next_url = month.select_one("[rel=next]")["href"]
    response = client.get(next_url)
    july = BeautifulSoup(response.text, "html.parser")
    assert (
        july.select_one(".export-download [name=export_start]")["value"] == "2030-07-01"
    )
    assert (
        july.select_one(".export-download [name=export_end]")["value"] == "2030-07-31"
    )
    assert july.select_one(".export-shortcuts [aria-current=true]").text == "2030-07"
    assert july.select_one(".calendar-export").has_attr("open")
    _, custom = page(
        client,
        "&export_range=custom&export_start=2030-06-10&export_end=2030-07-05&export_open=1",
    )
    for link in custom.select(
        ".calendar-date, .calendar-more, .calendar-bar, [rel=next]"
    ):
        state = query(link["href"])
        assert state["export_range"] == ["custom"]
        assert state["export_start"] == ["2030-06-10"]
        assert state["export_end"] == ["2030-07-05"]
        assert state["export_open"] == ["1"]
    filters = custom.select_one(".calendar-filters")
    assert filters.select_one("[name=export_start]")["value"] == "2030-06-10"
    _, all_page = page(client, "&export_range=all")
    assert all_page.select_one(".export-download [name=export_start]")["value"] == ""
    assert all_page.select_one(".export-download [name=export_end]")["value"] == ""
    assert len(all_page.select(".export-rows input[name=activity]")) == len(records)


def test_sorted_dates_reminders_only_and_ongoing_explanation(export_web):
    client, records, _, _ = export_web
    # Only reminders in the chosen range, even though participation continues.
    records[0]["timeline"] = {"participation": period("2030-05-01", "2030-08-01")}
    records[1]["timeline"] = {"claim": period("2030-06-11", "2030-06-12")}
    records[1]["methods"] = []
    third = deepcopy(records[0])
    third.update(activity_id="ongoing", activity_title="合成進行中活動", methods=[])
    records.append(third)
    fourth = deepcopy(records[1])
    fourth.update(activity_id="tie", activity_title="同日保持原順序")
    records.append(fourth)
    _, soup = page(
        client, "&export_range=custom&export_start=2030-06-10&export_end=2030-06-15"
    )
    rows = soup.select(".export-rows > li[data-export-activity]")
    assert [r["data-export-activity"] for r in rows] == [
        records[1]["activity_id"],
        "tie",
        records[0]["activity_id"],
    ]
    assert rows[0].select_one(".export-dates").text == "6/11 開始領獎・6/12 領獎截止"
    assert rows[-1].select_one(".export-dates").text == "只有重置提醒"
    assert "每週重置提醒（1 次）" in rows[-1].text
    assert "每日重置提醒（6 次）" in rows[-1].text
    assert soup.select_one(".export-ongoing").text == (
        "另有 1 個活動進行中，但開始與截止都在區段外，沒有日期可匯出。"
    )
    assert soup.select_one(".calendar-select-all").has_attr("hidden")
    toggle = soup.select_one(".calendar-select-all input")
    assert toggle["type"] == "checkbox" and not toggle.has_attr("name")


def test_taipei_exact_dates_cross_year_and_zero_ongoing(export_web):
    client, records, _, _ = export_web
    point = records[0]["timeline"]["participation"]["start"]
    point.update(date="2030-12-31", exact=1924963200000)  # 2031-01-01 00:00 Taipei
    records[0]["timeline"] = {
        "participation": {"start": point, "end": {"date": "2031-01-03"}}
    }
    records[0]["methods"] = []
    _, soup = page(
        client, "&export_range=custom&export_start=2030-12-31&export_end=2031-01-03"
    )
    row = soup.select_one(".export-rows [data-export-activity]")
    assert row.select_one(".export-dates").text == "2031/1/1 開始・2031/1/3 截止"
    assert not soup.select_one(".export-ongoing")


@pytest.mark.parametrize(
    "start,end,error",
    [
        ("2030-06-20", "2030-06-01", "開始日期不能晚於結束日期。"),
        ("2030-02-30", "", "日期格式錯誤，請使用 YYYY-MM-DD。"),
        ("20300601", "", "日期格式錯誤，請使用 YYYY-MM-DD。"),
        ("", "bad", "日期格式錯誤，請使用 YYYY-MM-DD。"),
    ],
)
def test_invalid_get_and_post_keep_calendar_selection_and_do_not_write(
    export_web, start, end, error
):
    client, records, _, conn = export_web
    aid = records[0]["activity_id"]
    before = inventory(conn, m.metadata.sorted_tables)
    response, soup = page(
        client, f"&export_range=custom&export_start={start}&export_end={end}"
    )
    assert response.status_code == 422
    assert soup.select_one(".calendar-grid")
    assert soup.select_one(".calendar-export [role=alert]").text == error
    assert soup.select_one("[data-calendar-export-error]")["tabindex"] == "-1"
    form = {
        "month": "2030-06",
        "day": "2030-06-06",
        "activity": aid,
        "weekly": aid,
        "export_start": start,
        "export_end": end,
    }
    response = client.post("/calendar/export", data=form)
    soup = BeautifulSoup(response.text, "html.parser")
    assert response.status_code == 422
    assert soup.select_one(".calendar-export").has_attr("open")
    assert soup.select_one(".calendar-export [role=alert]").text == error
    assert soup.select_one(".export-range [name=export_start]")["value"] == start
    assert soup.select_one(".export-range [name=export_end]")["value"] == end
    assert soup.select_one(f'.export-download [name=activity][value="{aid}"]').has_attr(
        "checked"
    )
    assert soup.select_one(f'.export-download [name=weekly][value="{aid}"]').has_attr(
        "checked"
    )
    assert (
        soup.select_one(".calendar-cell.is-selected [data-calendar-day]")[
            "data-calendar-day"
        ]
        == "2030-06-06"
    )
    assert inventory(conn, m.metadata.sorted_tables) == before


def test_reminder_only_requires_both_activity_and_reminder_and_records_actual_output(
    export_web,
):
    client, records, _, conn = export_web
    aid, other = [r["activity_id"] for r in records]
    # Both activities have reminders in this range, but no date events.
    form = {
        "month": "2030-06",
        "activity": [aid, other],
        "export_start": "2030-06-10",
        "export_end": "2030-06-15",
    }
    before = inventory(conn, m.metadata.sorted_tables)
    for selection in ({}, {"weekly": "unknown"}, {"weekly": aid, "activity": []}):
        response = client.post("/calendar/export", data={**form, **selection})
        assert response.status_code == 422
        assert EMPTY_SELECTION in response.text
        if selection.get("activity") == []:
            soup = BeautifulSoup(response.text, "html.parser")
            assert soup.select_one(
                f'.export-download [name=weekly][value="{aid}"]'
            ).has_attr("checked")
        assert inventory(conn, m.metadata.sorted_tables) == before
    response = client.post("/calendar/export", data={**form, "weekly": aid})
    assert response.status_code == 200
    events = Calendar.from_ical(response.content).walk("VEVENT")
    assert len(events) == 1 and events[0].walk("VALARM")
    assert (
        events[0].decoded("DTSTART").astimezone(TAIPEI).isoformat()
        == "2030-06-13T00:00:00+08:00"
    )
    assert set(saved_exports(conn)) == {aid}
    assert set(saved_exports(conn)[aid]["reminder_versions"]) == {"WEEKLY"}


def test_actual_post_bounds_win_over_shortcut_and_preserve_outside_reminder_history(
    export_web,
):
    client, records, _, conn = export_web
    activity = export_activities(records)[0]
    aid = activity["activity_id"]
    record_exports(conn, [activity], {aid: ["WEEKLY"]}, NOW)
    original = saved_exports(conn)[aid]
    protected = [t for t in m.metadata.sorted_tables if t is not m.calendar_exports]
    before = inventory(conn, protected)
    # July 4 has a claim deadline but no remaining resets. Forged daily ignored.
    response = client.post(
        "/calendar/export",
        data={
            "activity": aid,
            "weekly": aid,
            "daily": aid,
            "export_range": "all",
            "export_start": "2030-07-04",
            "export_end": "2030-07-04",
        },
    )
    assert response.status_code == 200
    events = Calendar.from_ical(response.content).walk("VEVENT")
    assert len(events) == 1 and not events[0].walk("VALARM")
    assert saved_exports(conn)[aid]["version"] == original["version"]
    assert (
        saved_exports(conn)[aid]["reminder_versions"] == original["reminder_versions"]
    )
    assert inventory(conn, protected) == before


def test_changed_outside_range_and_empty_activity_exception_clears_history(export_web):
    client, records, _, conn = export_web
    activities = export_activities(records)
    aid = activities[0]["activity_id"]
    other = activities[1]["activity_id"]
    record_exports(conn, activities[:1], {aid: ["WEEKLY"]}, NOW)
    records[0]["timeline"] = {}
    records[0]["methods"] = []
    _, soup = page(client)
    assert (
        "不在目前區段，請改選『全部』"
        in soup.select_one(".calendar-export-changed").text
    )
    assert not soup.select_one(f'.export-rows [value="{aid}"]')
    _, all_page = page(client, "&export_range=all")
    assert "不在目前區段" not in all_page.select_one(".calendar-export-changed").text
    assert "沒有確定日期" in all_page.select_one(f'[data-export-activity="{aid}"]').text
    original = dict(saved_exports(conn)[aid])
    assert client.post("/calendar/export", data={"activity": aid}).status_code == 422
    assert dict(saved_exports(conn)[aid]) == original
    response = client.post("/calendar/export", data={"activity": [aid, other]})
    assert response.status_code == 200
    assert saved_exports(conn)[aid]["reminder_versions"] == {}
    _, soup = page(client)
    assert not soup.select_one(".calendar-export-changed")


def test_range_get_is_select_only_and_grid_panels_bars_resets_unchanged(export_web):
    client, _, _, conn = export_web
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(conn, "before_cursor_execute", capture)
    try:
        _, normal = page(client, "&day=2030-06-06")
        _, limited = page(
            client,
            "&day=2030-06-06&export_range=custom&export_start=2030-07-04&export_end=2030-07-04",
        )
    finally:
        event.remove(conn, "before_cursor_execute", capture)
    assert statements and all(
        s.lstrip().upper().startswith("SELECT") for s in statements
    )
    for selector in (
        ".calendar-cell",
        ".calendar-bar",
        ".calendar-details",
        "template[data-calendar-days]",
    ):

        def contents(soup, selector=selector):
            nodes = soup.select(selector)
            for node in nodes:
                for a in [node] if node.name == "a" else node.select("a[href]"):
                    # Export URL state changes; visible calendar content does not.
                    state = query(a["href"])
                    a["href"] = str(
                        {k: v for k, v in state.items() if not k.startswith("export_")}
                    )
            return [str(n) for n in nodes]

        assert contents(normal) == contents(limited)


def test_range_read_only_hides_export_and_post_is_404(export_web):
    client, _, app, _ = export_web
    app.state.read_only = True
    response, soup = page(client, "&export_range=month")
    assert response.status_code == 200 and not soup.select_one(".calendar-export")
    assert (
        client.post("/calendar/export", data={"export_start": "bad"}).status_code == 404
    )


def test_export_range_browser_fixtures(export_web):
    output = os.environ.get("ICS_RANGE_PREVIEW_DIR")
    if not output:
        return
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    client, records, _, _ = export_web
    queries = [
        "month=2030-06",
        "month=2030-07",
        "month=2030-06&export_range=month&export_open=1",
        "month=2030-07&export_range=month&export_open=1",
        "month=2030-06&export_range=all&export_open=1",
        "month=2030-06&day=2030-06-06&export_range=month&export_open=1",
        "month=2030-06&day=2030-06-06&export_range=all&export_open=1",
        "month=2030-06&export_range=month&export_open=1&watched=1",
        "month=2030-06&export_range=custom&export_start=2030-06-10&export_end=2030-06-15&export_open=1",
        "month=2030-06&day=2030-06-06&export_range=custom&export_start=2030-06-10&export_end=2030-06-15&export_open=1",
    ]
    pages = []
    for index, value in enumerate(queries):
        url = "/calendar?" + value
        filename = f"range-{index}.html"
        response = client.get(url)
        assert response.status_code == 200
        (out / filename).write_text(response.text, encoding="utf-8")
        pages.append({"url": url, "file": filename})
    invalid_url = (
        "/calendar?month=2030-06&export_range=custom"
        "&export_start=2030-06-30&export_end=2030-06-01&export_open=1"
    )
    invalid = client.get(invalid_url)
    assert invalid.status_code == 422
    (out / "range-error.html").write_text(invalid.text, encoding="utf-8")
    pages.append({"url": invalid_url, "file": "range-error.html", "status": 422})
    aid = records[0]["activity_id"]
    (out / "error.html").write_text(
        client.post(
            "/calendar/export",
            data={
                "month": "2030-06",
                "export_start": "2030-06-01",
                "export_end": "2030-06-30",
            },
        ).text,
        encoding="utf-8",
    )
    download = client.post(
        "/calendar/export",
        data={
            "activity": aid,
            "weekly": aid,
            "daily": aid,
            "export_start": "2030-06-01",
            "export_end": "2030-06-30",
        },
    )
    assert download.status_code == 200
    (out / "download.ics").write_bytes(download.content)
    (out / "preview-manifest.json").write_text(json.dumps(pages), encoding="utf-8")
