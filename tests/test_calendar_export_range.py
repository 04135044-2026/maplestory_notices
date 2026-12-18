"""Inclusive Taipei export ranges, using synthetic data outside held-out E1-E5."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from dateutil.rrule import rrulestr
from icalendar import Calendar
from test_calendar import NOW, period, record
from test_calendar_export import export_records
from test_resets import participation

from app.calendar import build_month
from app.calendar_export import (
    clip_export_activity,
    export_activities,
    export_calendar,
    export_record,
)
from app.periods import TAIPEI

ORIGIN = "https://calendar.invalid"
OPTIONS = {"a": ["WEEKLY", "DAILY"]}


def download(activity, start=None, end=None):
    content = export_calendar([activity], NOW, ORIGIN, OPTIONS, start=start, end=end)
    events = Calendar.from_ical(content).walk("VEVENT")
    assert all("RRULE" not in event for event in events)
    assert len(events) == len({str(event["UID"]) for event in events})
    return events


def signature(events):
    return {
        (
            str(event["UID"]),
            event.decoded("DTSTART"),
            str(event["SUMMARY"]),
            str(event["DESCRIPTION"]),
        )
        for event in events
    }


def year_activity():
    r = record()
    r["timeline"] = {
        "participation": period("2030-12-20", "2031-01-20"),
        "claim": period("2031-01-21", "2031-01-25"),
        "effect": period(end="2031-01-31"),
    }
    r["methods"] = [
        {
            "method_id": "m",
            "title": "測試方法",
            "timeline": {
                "participation": participation("2030-12-20T09:00", "2031-01-20T09:00")
            },
            "own_sources": [
                {"text": "每週一0:00初始化"},
                {"text": "每天上午9:00初始化"},
            ],
        }
    ]
    return export_activities([r])[0]


def test_all_matches_frozen_pre65_dates_and_expanded_rrules():
    # Captured from 4aaa507 using export_records; never regenerate from new code.
    old = Calendar.from_ical(
        Path("tests/fixtures/calendar65/legacy-all.ics").read_bytes()
    ).walk("VEVENT")
    activity = export_activities(export_records()[:1])[0]
    new = download(activity)
    assert signature(e for e in old if "RRULE" not in e) == signature(
        e for e in new if not e.walk("VALARM")
    )
    expected = {
        (instant, str(event["SUMMARY"]), str(event["DESCRIPTION"]))
        for event in old
        if "RRULE" in event
        for instant in rrulestr(
            event["RRULE"].to_ical().decode(), dtstart=event.decoded("DTSTART")
        )
    }
    reminders = [event for event in new if event.walk("VALARM")]
    assert len(reminders) == len(expected) == 32
    assert {
        (e.decoded("DTSTART"), str(e["SUMMARY"]), str(e["DESCRIPTION"]))
        for e in reminders
    } == expected
    assert not {str(e["UID"]) for e in old if "RRULE" in e} & {
        str(e["UID"]) for e in reminders
    }
    for event in reminders:
        (alarm,) = event.walk("VALARM")
        assert alarm.decoded("TRIGGER").total_seconds() == 0
        assert str(alarm["ACTION"]) == "DISPLAY"
        assert str(alarm["DESCRIPTION"]) == str(event["SUMMARY"])


@pytest.mark.parametrize(
    "start,end",
    [
        (None, None),
        (date(2031, 1, 1), None),
        (None, date(2030, 12, 31)),
        (date(2030, 12, 31), date(2031, 1, 7)),
        (date(2031, 1, 20), date(2031, 1, 20)),
        (date(2032, 1, 1), None),
    ],
)
def test_projection_matches_download_and_preserves_input_and_versions(start, end):
    activity = year_activity()
    before = deepcopy(activity)
    clipped = clip_export_activity(activity, start, end)
    events = download(activity, start, end)
    assert signature(events) == signature(download(clipped))
    assert len(events) == len(clipped["dates"]) + sum(
        len(r["occurrences"]) for r in clipped["reminders"]
    )
    assert sum(o["count"] for o in clipped["options"]) == sum(
        bool(e.walk("VALARM")) for e in events
    )
    assert activity == before
    assert clipped["version"] == activity["version"]
    assert clipped["reminder_versions"] == activity["reminder_versions"]
    for event in events:
        instant = event.decoded("DTSTART")
        day = (
            instant.astimezone(TAIPEI).date()
            if isinstance(instant, datetime)
            else instant
        )
        assert (start is None or day >= start) and (end is None or day <= end)


def test_date_bounds_include_taipei_midnight_and_last_minute_not_utc_day():
    r = record()
    r["timeline"] = {
        "participation": participation("2031-01-01T00:00", "2031-01-01T23:59"),
        "claim": period("2030-12-31", "2031-01-02"),
    }
    activity = export_activities([r])[0]
    events = download(activity, date(2031, 1, 1), date(2031, 1, 1))
    assert [e.decoded("DTSTART") for e in events] == [
        datetime(2030, 12, 31, 16, tzinfo=UTC),
        datetime(2031, 1, 1, 15, 59, tzinfo=UTC),
    ]
    # The exact instant, rather than an inconsistent stored date, is authoritative.
    activity["dates"][0]["point"]["date"] = "2030-12-31"
    assert signature(
        download(activity, date(2031, 1, 1), date(2031, 1, 1))
    ) == signature(events)


def test_phases_and_all_five_kinds_are_filtered_independently_without_new_boundaries():
    r = record()
    r["timeline"] = {
        "participation": {
            "phases": [
                period("2030-12-01", "2031-01-02"),
                period("2031-01-03", "2031-02-01"),
            ]
        },
        "claim": period("2031-01-04", "2031-01-05"),
        "effect": period(end="2031-01-06"),
    }
    activity = export_activities([r])[0]
    clipped = clip_export_activity(activity, date(2031, 1, 1), date(2031, 1, 31))
    assert [(d["kind"], d["phase"]) for d in clipped["dates"]] == [
        ("start", 1),
        ("end", 0),
        ("claim_open", 0),
        ("claim_end", 0),
        ("effect", 0),
    ]
    assert len(download(activity, date(2031, 1, 1), date(2031, 1, 31))) == 5
    assert not download(activity, date(2031, 1, 7), date(2031, 1, 31))


def test_overlapping_ranges_union_equals_direct_export_and_occurrence_uid_contract():
    activity = year_activity()
    first = download(activity, date(2030, 12, 20), date(2031, 1, 7))
    second = download(activity, date(2031, 1, 1), date(2031, 1, 31))
    union = download(activity, date(2030, 12, 20), date(2031, 1, 31))
    assert signature(first) & signature(second)
    assert signature(first) | signature(second) == signature(union)
    assert signature(union) == signature(download(activity))
    for event in union:
        if not event.walk("VALARM"):
            continue
        occurrence = event.decoded("DTSTART").astimezone(TAIPEI)
        frequency = "WEEKLY" if str(event["SUMMARY"]).startswith("每週") else "DAILY"
        identity = ["a", "m", "reset-occurrence", frequency, occurrence.isoformat()]
        digest = hashlib.sha256(
            json.dumps(
                identity, ensure_ascii=False, sort_keys=True, default=str
            ).encode()
        ).hexdigest()
        assert str(event["UID"]) == digest[:32] + "@maplestory-notices"


@pytest.mark.parametrize(
    "end,expected", [("2031-01-20T09:00", 1), ("2031-01-20T08:59", 0)]
)
def test_until_exact_boundary_and_daily_anchor(end, expected):
    r = export_records()[0]
    r["methods"][0]["timeline"]["participation"] = participation(
        "2030-12-20T09:00", end
    )
    activity = export_activities([r])[0]
    events = download(activity, date(2031, 1, 20), date(2031, 1, 20))
    daily = [e for e in events if str(e["SUMMARY"]).startswith("每日")]
    assert len(daily) == expected
    if daily:
        assert daily[0].decoded("DTSTART") == datetime(2031, 1, 20, 1, tzinfo=UTC)


def test_reminders_only_no_fabricated_dates_and_weekday_anchor():
    activity = year_activity()
    clipped = clip_export_activity(activity, date(2031, 1, 1), date(2031, 1, 7))
    assert not clipped["dates"]
    assert {o["frequency"]: o["count"] for o in clipped["options"]} == {
        "WEEKLY": 1,
        "DAILY": 7,
    }
    weekly = next(r for r in clipped["reminders"] if r["frequency"] == "WEEKLY")
    assert weekly["occurrences"] == [datetime(2031, 1, 6, tzinfo=TAIPEI)]


def test_overlapping_phases_deduplicate_reminder_uids_and_counts():
    r = export_records()[0]
    r["methods"][0]["timeline"]["participation"] = {
        "phases": [
            participation("2030-06-03T09:00", "2030-06-20T23:59"),
            participation("2030-06-10T09:00", "2030-07-01T23:59"),
        ]
    }
    activity = export_activities([r])[0]
    events = download(activity)
    assert sum(bool(e.walk("VALARM")) for e in events) == 32
    assert sum(o["count"] for o in clip_export_activity(activity)["options"]) == 32


def test_invalid_range_rejected_and_empty_range_has_no_content():
    activity = year_activity()
    with pytest.raises(ValueError, match="開始日期不能晚於結束日期。"):
        download(activity, date(2031, 2, 1), date(2031, 1, 1))
    assert not download(activity, date(2029, 1, 1), date(2029, 12, 31))
    empty = clip_export_activity(activity, date(2032, 1, 1))
    assert empty["dates"] == empty["reminders"] == empty["options"] == []


@pytest.mark.parametrize(
    "clause,days",
    [
        ("", [6, 13, 20, 27]),
        ("首個週四除外", [13, 20, 27]),
        ("首週也會初始化", [6, 13, 20, 27]),
    ],
)
def test_clipping_preserves_first_week_rule(clause, days):
    r = export_records()[0]
    r["methods"][0]["own_sources"] = [{"text": "每週四0:00初始化。" + clause}]
    activity = export_activities([r])[0]
    events = download(activity, date(2030, 6, 5), date(2030, 6, 30))
    reminders = [e for e in events if e.walk("VALARM")]
    assert [e.decoded("DTSTART").astimezone(TAIPEI).day for e in reminders] == days


@pytest.mark.parametrize("source", ["method", "activity", "siblings", "conflict"])
def test_clipping_preserves_method_reset_period_precedence(source):
    r = export_records()[0]
    method = r["methods"][0]
    # Three disjoint periods identify which source supplied the reset schedule.
    r["timeline"]["participation"] = participation(
        "2030-06-10T09:00", "2030-06-16T23:59"
    )
    method["timeline"]["participation"] = participation(
        "2030-06-03T09:00", "2030-06-09T23:59"
    )
    r["methods"].append(
        {
            "method_id": "sibling",
            "title": "其他方法",
            "timeline": {
                "participation": participation("2030-06-17T09:00", "2030-06-23T23:59")
            },
            "own_sources": [],
        }
    )
    if source != "method":
        method["timeline"] = {}
    if source in ("siblings", "conflict"):
        r["timeline"]["participation"] = {}
    if source == "conflict":
        sibling = deepcopy(r["methods"][-1])
        sibling["method_id"] = "conflicting"
        sibling["timeline"]["participation"] = participation()
        r["methods"].append(sibling)
    activity = export_activities([r])[0]
    events = download(activity, date(2030, 6, 1), date(2030, 6, 30))
    weekly = [e for e in events if str(e["SUMMARY"]).startswith("每週")]
    expected = {"method": [6], "activity": [13], "siblings": [20], "conflict": []}
    assert [e.decoded("DTSTART").astimezone(TAIPEI).day for e in weekly] == expected[
        source
    ]


def test_range_projection_does_not_change_calendar_or_full_activity_history():
    records = export_records()[:1]
    before = deepcopy(records)
    calendar = build_month(records, "2030-06", now=NOW)
    activity = export_activities(records)[0]
    saved = export_record(activity, ["WEEKLY", "DAILY"], None, NOW)
    for start, end in [(None, None), (date(2030, 6, 15), date(2030, 6, 16))]:
        clipped = clip_export_activity(activity, start, end)
        assert clipped["version"] == saved["version"]
        assert clipped["reminder_versions"] == saved["reminder_versions"]
        download(activity, start, end)
    assert records == before
    assert build_month(records, "2030-06", now=NOW) == calendar
    assert export_record(activity, ["WEEKLY", "DAILY"], None, NOW) == saved


def test_date_bounds_apply_independently_to_multiple_activities():
    activities = export_activities(export_records())
    start, end = date(2030, 6, 6), date(2030, 6, 13)
    content = export_calendar(activities, NOW, ORIGIN, OPTIONS, start=start, end=end)
    events = Calendar.from_ical(content).walk("VEVENT")
    separately = [
        event for activity in activities for event in download(activity, start, end)
    ]
    assert signature(events) == signature(separately)
