from datetime import UTC, datetime

import pytest

from app.periods import (
    TAIPEI,
    activity_state,
    date_range,
    expiring_soon,
    period_text,
    reward_availability,
)


def period(text):
    return date_range({"text": text}, [])


@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("2026-12-30 23:59", "尚未開始"),
        ("2026-12-31 00:00", "進行中"),
        ("2026-12-31 23:59", "進行中"),
        ("2027-01-01 00:00", "進行中"),
        ("2027-01-25 23:59", "進行中"),
        ("2027-01-26 00:00", "進行中"),
        ("2027-01-26 23:59:59", "進行中"),
        ("2027-01-27 00:00", "已結束"),
    ],
)
def test_fanatic_qualification(clock, expected):
    participation = date_range(
        {"text": "活動日期： 12/31 ~ 1/26"},
        ["2026", "2027"],
        {"start": {"date": "2026-12-01"}, "end": {"date": "2027-04-06"}},
    )
    periods = {"participation": participation}
    local = datetime.fromisoformat(clock).replace(tzinfo=TAIPEI)
    for now in (local, local.astimezone(UTC)):
        assert activity_state(periods, now) == expected
        assert reward_availability(periods, now) == (
            "participation" if expected == "進行中" else None
        )
        if clock.startswith("2027-01-26"):
            assert expiring_soon(periods, expected, now)
    assert period_text(participation) == "2026/12/31 ～ 2027/01/26（時刻未載明）"


@pytest.mark.parametrize("text", ["2026/12/02 起", "截止 2026/12/02", "日期另行公告"])
def test_incomplete_participation_on_boundary(text):
    periods = {"participation": period(text)}
    now = datetime(2026, 12, 2, tzinfo=TAIPEI)
    assert activity_state(periods, now) == "時間待確認"
    assert reward_availability(periods, now) is None


@pytest.mark.parametrize("separate_opening", [False, True])
@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("2026-12-01 23:59", "尚未開領"),
        ("2026-12-02 00:00", "仍可領獎"),
        ("2026-12-02 23:59", "仍可領獎"),
        ("2026-12-03 00:00", "仍可領獎"),
        ("2026-12-14 23:59", "仍可領獎"),
        ("2026-12-15 00:00", "仍可領獎"),
        ("2026-12-15 23:59", "仍可領獎"),
        ("2026-12-16 00:00", "已結束"),
    ],
)
def test_claim_and_opening_dates(separate_opening, clock, expected):
    periods = {
        "participation": period("2026/11/01 ~ 2026/11/30"),
        "claim": period("領獎期間：2026/12/2維護後～2026/12/15"),
    }
    if separate_opening:
        periods["opening"] = period("開領：2026/12/2維護後")
        periods["claim"] = period("領獎期限：2026/12/15")
    local = datetime.fromisoformat(clock).replace(tzinfo=TAIPEI)
    for now in (local, local.astimezone(UTC)):
        assert activity_state(periods, now) == expected
        assert reward_availability(periods, now) == (
            "claim" if expected == "仍可領獎" else None
        )


@pytest.mark.parametrize("kind", ["participation", "claim"])
@pytest.mark.parametrize(
    ("clock", "active"),
    [("08:59:59", False), ("09:00", True), ("23:58:59", True), ("23:59", False)],
)
def test_exact_times_keep_exclusive_deadline(kind, clock, active):
    periods = {"participation": period("2026/11/01 ~ 2026/11/30")}
    periods[kind] = period("2026/12/02 09:00 ~ 2026/12/02 23:59")
    now = datetime.fromisoformat("2026-12-02 " + clock).replace(tzinfo=TAIPEI)
    if active:
        expected = "進行中" if kind == "participation" else "仍可領獎"
    elif now.hour < 9:
        expected = "尚未開始" if kind == "participation" else "尚未開領"
    else:
        expected = "已結束"
    assert activity_state(periods, now) == expected
    assert reward_availability(periods, now) == (kind if active else None)
