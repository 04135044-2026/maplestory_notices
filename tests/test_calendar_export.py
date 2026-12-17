"""ICS parsing, stable identity, selected reminder history and write boundaries."""

import json
import os
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from icalendar import Calendar
from test_calendar import NOW, period, record
from test_resets import participation
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.calendar import build_month
from app.calendar_export import (
    export_activities,
    export_calendar,
    export_changed,
    export_record,
)
from app.calendar_export_store import saved_exports
from app.db import Database
from app.main import create_app, search_connection
from maintenance.calendar_rollout import inventory


def export_records():
    r = record()
    r.update(
        activity_title="測試;活動,\\椅子\n開始",
        official_url="https://official.invalid/activity",
        watched=True,
    )
    r["timeline"] = {
        "participation": participation(),
        "claim": period("2030-07-01", "2030-07-04"),
        "effect": period(end="2030-07-05"),
    }
    r["methods"] = [
        {
            "method_id": "weekly",
            "title": "任務甲",
            "timeline": {"participation": participation()},
            "own_sources": [
                {"source_id": "w", "text": "可購買次數會在每週四0:00增加10個(可累積)"},
                {"source_id": "d", "text": "每天上午9:00初始化"},
            ],
        }
    ]
    other = deepcopy(r)
    other.update(
        activity_id="b", notice_id="n2", activity_title="另一活動", watched=False
    )
    return [r, other]


def parsed(records, options=None):
    activities = export_activities(records)
    content = export_calendar(
        activities, NOW, "https://calendar.invalid", options or {}
    )
    return activities, content, Calendar.from_ical(content).walk("VEVENT")


def test_parse_all_five_kinds_utc_date_only_escaping_and_folding():
    records = export_records()
    records[0]["timeline"]["claim"]["source"]["text"] = (
        "原文;逗號,反斜線\\\r\n" + "活動說明" * 70
    )
    before = deepcopy(records)
    activities, content, events = parsed(records[:1])
    assert records == before
    assert len(events) == len(activities[0]["dates"]) == 5
    assert {str(e["SUMMARY"]).split(" · ")[0] for e in events} == {
        "開始",
        "截止",
        "開始領獎",
        "領獎截止",
        "效果到期",
    }
    assert events[0].decoded("DTSTART") == datetime(2030, 6, 3, 1, tzinfo=UTC)
    assert isinstance(events[2].decoded("DTSTART"), date) and not isinstance(
        events[2].decoded("DTSTART"), datetime
    )
    assert "測試;活動,\\椅子\n開始" in str(events[0]["SUMMARY"])
    assert "原文;逗號,反斜線\\\n" in str(events[2]["DESCRIPTION"])
    assert "https://official.invalid/activity" in str(events[0]["DESCRIPTION"])
    assert "活動筆記 https://calendar.invalid/activities/a" in str(
        events[0]["DESCRIPTION"]
    )
    raw = content.encode("utf-8")
    assert raw.endswith(b"END:VCALENDAR\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert all(len(line) <= 75 for line in raw.split(b"\r\n"))
    assert b"\r\n " in raw


def test_selected_recurrences_have_utc_until_zero_alarm_and_stable_uids():
    records = export_records()
    activities, content, events = parsed(
        records, {"a": ["WEEKLY", "DAILY"], "b": ["WEEKLY"]}
    )
    reminders = [e for e in events if "RRULE" in e]
    assert len(reminders) == 3
    assert sum(str(e["SUMMARY"]).startswith("每週增加") for e in reminders) == 2
    for event in reminders:
        (alarm,) = event.walk("VALARM")
        assert alarm.decoded("TRIGGER").total_seconds() == 0
        assert event["RRULE"]["UNTIL"][0] == datetime(2030, 7, 1, 15, 59, tzinfo=UTC)
        assert "任務甲" in str(event["SUMMARY"])
        assert "#weekly" in str(event["DESCRIPTION"])
    first_uids = [str(e["UID"]) for e in events]
    second = Calendar.from_ical(
        export_calendar(
            activities,
            datetime(2030, 6, 7, tzinfo=UTC),
            "https://elsewhere.invalid",
            {"a": ["WEEKLY", "DAILY"], "b": ["WEEKLY"]},
        )
    )
    assert first_uids == [str(e["UID"]) for e in second.walk("VEVENT")]
    assert len(set(first_uids)) == len(first_uids)
    assert content.count("BEGIN:VALARM") == 3


def test_incomplete_period_no_reminder_non_reset_excluded_and_fallback_shared():
    r = export_records()[0]
    r["timeline"] = {}
    r["methods"][0]["timeline"] = {"participation": {"start": {"date": "2030-06-01"}}}
    assert not export_activities([r])[0]["reminders"]
    r["timeline"] = {"participation": participation()}
    assert len(export_activities([r])[0]["reminders"]) == 2
    r["methods"][0]["own_sources"] = [
        {"text": "每週BOSS攻略次數初始化票券"},
        {"text": "部分玩家格蘭蒂斯每日任務未正常初始化進行補償"},
    ]
    assert not export_activities([r])[0]["reminders"]


def test_phase_dates_have_distinct_uid_and_opening_falls_back():
    r = record()
    r["timeline"] = {
        "participation": {
            "phases": [
                period("2030-06-01", "2030-06-08"),
                period("2030-06-09", "2030-06-28"),
            ]
        },
        "opening": period("2030-07-01", "2030-07-02"),
    }
    _, _, events = parsed([r])
    assert len(events) == len({str(e["UID"]) for e in events}) == 5
    assert str(events[-1]["SUMMARY"]).startswith("開始領獎")
    before = [str(e["UID"]) for e in events]
    r["timeline"]["participation"]["phases"][1]["end"]["date"] = "2030-06-29"
    assert [str(e["UID"]) for e in parsed([r])[2]] == before


def test_versions_track_only_previously_selected_reminders_and_keep_union():
    records = export_records()[:1]
    (activity,) = export_activities(records)
    previous = export_record(activity, ["WEEKLY"], None, NOW)
    assert not export_changed(activity, previous)
    records[0]["methods"][0]["own_sources"][1]["text"] = "每天上午10:00初始化"
    (activity,) = export_activities(records)
    assert not export_changed(activity, previous)
    records[0]["methods"][0]["own_sources"][0]["text"] = (
        "可購買次數會在每週五0:00增加10個(可累積)"
    )
    (activity,) = export_activities(records)
    assert export_changed(activity, previous)
    date_only = export_record(activity, [], previous, NOW)
    assert export_changed(activity, date_only)
    updated = export_record(activity, ["WEEKLY", "DAILY"], previous, NOW)
    assert set(updated["reminder_versions"]) == {"WEEKLY", "DAILY"}
    assert not export_changed(activity, updated)
    records[0]["timeline"]["effect"]["end"]["date"] = "2030-07-06"
    assert export_changed(export_activities(records)[0], updated)


@pytest.fixture
def export_web(summary_db, settings, monkeypatch):
    from app import main

    conn, *_ = summary_db
    ids = list(conn.scalars(sa.select(m.activities.c.id).order_by(m.activities.c.id)))
    records = export_records()
    assert len(ids) >= 2
    for r, aid in zip(records, ids[:2], strict=True):
        r["activity_id"] = aid
    monkeypatch.setattr(conn, "commit", lambda: None)
    app = create_app(settings, database=Database(), clock=lambda: NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    monkeypatch.setattr(
        main,
        "calendar_month",
        lambda connection, month, **kw: build_month(records, month, **kw),
    )
    with TestClient(app) as client:
        yield client, records, app, conn


def test_route_download_writes_only_history_reexport_changes_and_filter(export_web):
    client, records, _, conn = export_web
    aid, other = [r["activity_id"] for r in records]
    protected = [t for t in m.metadata.sorted_tables if t is not m.calendar_exports]
    before = inventory(conn, protected)
    form = {
        "month": "2030-06",
        "activity": [aid, other],
        "weekly": [aid],
        "daily": [aid],
        "watched": "1",
    }
    response = client.post("/calendar/export", data=form)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/calendar; charset=utf-8"
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="maplestory-activities.ics"'
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    events = Calendar.from_ical(response.content).walk("VEVENT")
    assert len(events) == 7
    assert len(saved_exports(conn)) == 1
    assert set(saved_exports(conn)[aid]["reminder_versions"]) == {"WEEKLY", "DAILY"}
    assert inventory(conn, protected) == before
    second = client.post("/calendar/export", data=form)
    assert sorted(str(e["UID"]) for e in events) == sorted(
        str(e["UID"]) for e in Calendar.from_ical(second.content).walk("VEVENT")
    )
    records[0]["methods"][0]["own_sources"][0]["text"] = "每週四0:00增加20個"
    soup = BeautifulSoup(client.get("/calendar?month=2030-06").text, "html.parser")
    assert (
        records[0]["activity_title"] in soup.select_one(".calendar-export-changed").text
    )
    assert "重新匯出後請在外部日曆管理" in soup.text


def test_route_empty_unknown_filtered_and_read_only_write_guards(
    export_web, monkeypatch
):
    client, records, app, conn = export_web
    aid, other = [r["activity_id"] for r in records]
    for form in (
        {"month": "2030-06"},
        {"activity": "unknown"},
        {"activity": other, "watched": "1"},
        {"activity": aid, "notice": "n2"},
    ):
        response = client.post("/calendar/export", data=form)
        assert response.status_code == 422
        soup = BeautifulSoup(response.text, "html.parser")
        assert (
            soup.select_one("details[open] [role=alert]").text
            == "請勾選至少一個有確定日期的活動。"
        )
    records[0]["timeline"] = {}
    records[0]["methods"] = []
    assert client.post("/calendar/export", data={"activity": aid}).status_code == 422
    assert not saved_exports(conn)
    assert (
        client.post(
            "/calendar/export",
            data={"activity": other},
            headers={"Origin": "https://other.invalid"},
        ).status_code
        == 403
    )
    assert client.get("/calendar/export").status_code == 405
    from app import main

    app.state.read_only = True
    monkeypatch.setattr(
        main,
        "saved_exports",
        lambda connection: pytest.fail("Read-only page must not load export history"),
    )
    assert not BeautifulSoup(client.get("/calendar").text, "html.parser").select(
        ".calendar-export"
    )
    assert client.post("/calendar/export", data={"activity": other}).status_code == 404


def test_export_ui_options_and_filters_preserve_state(export_web):
    client, records, _, _ = export_web
    soup = BeautifulSoup(
        client.get(
            "/calendar?month=2030-06&watched=1&day=2030-06-06&expanded=2030-06-03"
        ).text,
        "html.parser",
    )
    form = soup.select_one('form[action="/calendar/export"]')
    assert not soup.select_one("details.calendar-export").has_attr("open")
    assert len(form.select("input[name=activity]")) == 1
    assert "每週重置提醒（1 條）" in form.text and "每日重置提醒（1 條）" in form.text
    assert form.select_one("input[name=day]")["value"] == "2030-06-06"
    assert form.select_one("input[name=expanded]")["value"] == "2030-06-03"
    assert form.select_one("input[name=activity]")["value"] == records[0]["activity_id"]
    assert not form.has_attr("data-partial")


def test_export_browser_fixtures(export_web):
    output = os.environ.get("ICS_PREVIEW_DIR")
    if not output:
        return
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    client, records, _, _ = export_web
    pages = []
    for index, query in enumerate(
        ("month=2030-06", "month=2030-06&watched=1", "month=2030-07")
    ):
        url = "/calendar?" + query
        filename = f"export-{index}.html"
        (out / filename).write_text(client.get(url).text, encoding="utf-8")
        pages.append({"url": url, "file": filename})
    aid = records[0]["activity_id"]
    response = client.post("/calendar/export", data={"month": "2030-06"})
    (out / "error.html").write_text(response.text, encoding="utf-8")
    response = client.post(
        "/calendar/export",
        data={"month": "2030-06", "activity": aid, "weekly": aid, "daily": aid},
    )
    (out / "download.ics").write_bytes(response.content)
    (out / "preview-manifest.json").write_text(json.dumps(pages), encoding="utf-8")
