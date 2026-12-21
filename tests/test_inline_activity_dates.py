"""Issue 74: scope, identity and display regression boundaries."""

from copy import deepcopy

import pytest
from icalendar import Calendar
from test_calendar_export import NOW, export_records

from app.activity_titles import activity_title
from app.calendar_export import export_activities, export_calendar, export_changed
from app.period_recalculate import reconcile_periods
from app.periods import timeline

TITLE = "【小雪人的幸福】 活動日期： 12/16 ~ 12/29"


@pytest.mark.parametrize(
    "text",
    [
        "敘述活動日期：12/16 ~ 12/29",
        "【名稱】12/16 ~ 12/29",
        "正常標題",
        "【名稱】 活動日期：待確認",
    ],
)
def test_other_titles_and_prose_unchanged(text):
    assert activity_title(text) == text
    shared = {
        "id": "B2",
        "text": "2026/12/12 09:00 ~ 2026/12/29 23:59",
        "scope": "版本共用期間",
    }
    item = {
        "id": "a",
        "title": text,
        "sources": [shared, {"id": "B4", "text": text}],
        "local": [],
        "date": shared,
        "period_rule": "v2",
        "methods": [{"sourceIds": ["B4"]}],
    }
    assert timeline(item)["participation"]["start"]["date"] == "2026-12-12"


@pytest.mark.parametrize(
    "rule,aid,title",
    [("v2", "a", "其他活動"), ("v1", "a", TITLE), ("v2", "agent-a", TITLE)],
)
def test_child_inline_and_legacy_do_not_change_activity(rule, aid, title):
    shared = {
        "id": "B2",
        "text": "2026/12/12 09:00 ~ 2026/12/29 23:59",
        "scope": "版本共用期間",
    }
    item = {
        "id": aid,
        "title": title,
        "sources": [shared, {"id": "B4", "text": TITLE}],
        "local": [],
        "date": shared,
        "period_rule": rule,
        "methods": [{"sourceIds": ["B4"]}],
    }
    assert timeline(item)["participation"]["start"]["date"] == "2026-12-12"


def test_title_display_keeps_export_identity_and_history():
    records = export_records()[:1]
    records[0]["activity_title"] = TITLE
    before = deepcopy(records)
    old = export_activities(records)
    records[0]["activity_title"] = activity_title(TITLE)
    new = export_activities(records)
    assert old[0]["version"] == new[0]["version"]
    assert not export_changed(new[0], old[0])

    def events(rows):
        return Calendar.from_ical(
            export_calendar(rows, NOW, "https://example.invalid", {})
        ).walk("VEVENT")

    assert [str(e["UID"]) for e in events(old)] == [str(e["UID"]) for e in events(new)]
    assert all("活動日期" not in str(e["SUMMARY"]) for e in events(old))
    assert before[0]["activity_title"] == TITLE


@pytest.mark.parametrize(
    "kinds", [["claim"], ["participation", "claim", "opening", "effect"]]
)
def test_reward_scope_shapes_preserve_saved_ids(kinds):
    rows = [
        {
            "id": k,
            "method_id": "m",
            "reward_id": "r",
            "kind": k,
            "source_present": False,
            "data": {"source_id": None},
        }
        for k in ["participation", "claim", "opening", "effect"]
    ]
    before = [{**r, "id": "saved-" + r["id"]} for r in rows if r["kind"] in kinds]
    old, new = reconcile_periods(before, rows, "a")
    assert old == new


@pytest.mark.parametrize("reward,content", [(None, False), ("r", True)])
def test_missing_nonempty_or_activity_scope_still_fails(reward, content):
    row = {
        "id": "p",
        "method_id": None,
        "reward_id": reward,
        "kind": "claim",
        "source_present": content,
        "data": {"source_id": "B1" if content else None},
    }
    with pytest.raises(ValueError, match="scopes changed"):
        reconcile_periods([], [row], "a")
