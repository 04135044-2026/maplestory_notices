"""Stage one rules: no database, stored corrections or calendar integration."""

from copy import deepcopy
from datetime import datetime

import pytest

from app.periods import TAIPEI, activity_state, date_range, timeline


@pytest.mark.parametrize("action", ["陸續寄出", "直接將點數派至帳號", "派發", "發放"])
def test_delivery_deadline(action):
    source = {"id": "delivery", "text": f"將於 2026/12/21 前{action}"}
    assert date_range(source, []) == {
        "source": source,
        "end": {"date": "2026-12-21", "exact": None},
    }


def item_with_deadline(text=None):
    placeholder = {"id": "date", "text": "1900/01/01 ~ 2100/12/31"}
    sources = [placeholder]
    if text:
        sources.append({"id": "deadline", "text": text})
    return {
        "id": "activity",
        "title": "名單",
        "period_rule": "v2",
        "date": placeholder,
        "sources": sources,
        "local": sources,
        "methods": [{"id": "method", "title": "獎勵", "sourceIds": ["deadline"]}],
        "rewards": [{"id": "reward", "text": "原文獎勵"}],
        "corrections": [{"id": "manual", "text": "人工修正"}],
    }


@pytest.mark.parametrize("text", ["將於 2026/12/21 前陸續寄出", "領獎期限：2026/12/21"])
def test_placeholder_with_deadline_and_all_methods(text):
    item = item_with_deadline(text)
    before = deepcopy(item)
    for method in [None, *item["methods"]]:
        result = timeline(item, method)
        assert not result["participation"].get("permanent")
        assert (
            activity_state(result, datetime(2026, 12, 21, 12, tzinfo=TAIPEI))
            == "進行中"
        )
        assert activity_state(result, datetime(2026, 12, 22, tzinfo=TAIPEI)) == "已結束"
    # Official evidence, reward/identity fields and manual corrections are untouched.
    assert item == before


def test_other_placeholder_and_explicit_dates_unchanged():
    item = item_with_deadline()
    assert timeline(item)["participation"] == {
        "source": item["date"],
        "permanent": True,
    }
    item["date"] = {"id": "real", "text": "2026/12/01 ~ 2026/12/10"}
    before = deepcopy(item)
    assert timeline(item)["participation"] == date_range(item["date"], [])
    assert item == before


def test_biweekly_rule_separates_official_source_and_anchor():
    from app.recurrence import occurrences, recurrence_rule

    source = {"id": "official", "text": "以兩週為週期進行，星期五18點 ~ 星期天22點"}
    before = deepcopy(source)
    rule = recurrence_rule(source)
    assert rule["weeks"] == 2
    assert rule["source"] == source
    assert (
        occurrences(
            rule,
            None,
            datetime(2027, 1, 1, tzinfo=TAIPEI),
            datetime(2027, 2, 1, tzinfo=TAIPEI),
        )
        == []
    )
    anchor = {
        "start": "2026-12-18T18:00:00+08:00",
        "end": "2026-12-20T22:00:00+08:00",
        "timezone": "Asia/Taipei",
        "source_type": "maintainer",
        "source_note": "維護者提供",
    }
    saved = deepcopy(anchor)
    windows = occurrences(
        rule,
        anchor,
        datetime(2027, 1, 1, tzinfo=TAIPEI),
        datetime(2027, 2, 1, tzinfo=TAIPEI),
    )
    assert [(a.isoformat(), b.isoformat()) for a, b in windows] == [
        (f"2027-01-{a}T18:00:00+08:00", f"2027-01-{b}T22:00:00+08:00")
        for a, b in [("01", "03"), ("15", "17"), ("29", "31")]
    ]
    assert source == before and anchor == saved
    changed = recurrence_rule(
        {**source, "text": "以兩週為週期進行，星期六18點 ~ 星期天22點"}
    )
    assert (
        occurrences(
            changed,
            anchor,
            datetime(2027, 1, 1, tzinfo=TAIPEI),
            datetime(2027, 2, 1, tzinfo=TAIPEI),
        )
        == []
    )


def test_no_anchor_does_not_guess_or_change_state():
    item = item_with_deadline()
    item["date"] = {"id": "rule", "text": "以兩週為週期進行，星期五18點 ~ 星期天22點"}
    assert (
        activity_state(timeline(item), datetime(2026, 12, 22, tzinfo=TAIPEI))
        == "時間待確認"
    )


@pytest.mark.parametrize(
    "text", ["將於 2026/02/30 前寄出", "將於 12/21 前寄出", "2026/12/21 前參加抽獎"]
)
def test_delivery_does_not_guess_invalid_or_missing_year_or_unrelated_action(text):
    assert not date_range({"id": "evidence", "text": text}, []).get("end")


def test_delivery_expires_at_taipei_midnight():
    result = timeline(item_with_deadline("將於 2026/12/21 前派發"))
    assert (
        activity_state(result, datetime.fromisoformat("2026-12-21T15:59:59+00:00"))
        == "進行中"
    )
    assert (
        activity_state(result, datetime.fromisoformat("2026-12-21T16:00:00+00:00"))
        == "已結束"
    )


@pytest.mark.parametrize(
    "text",
    [
        "每週五18點 ~ 星期天22點",
        "每天0:00重置",
        "以兩週為週期進行，星期五24點 ~ 星期天22點",
    ],
)
def test_recurrence_does_not_reinterpret_existing_resets_or_invalid_hours(text):
    from app.recurrence import recurrence_rule

    assert recurrence_rule({"id": "source", "text": text}) is None
