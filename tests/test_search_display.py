"""Deadline display boundaries and the actual rendered status palette."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from bs4 import BeautifulSoup

from app.main import templates
from app.periods import FIXED_NOW, expiring_soon
from app.search_terms import REWARD_TYPES, STATUSES


@pytest.mark.parametrize(
    ("state", "kind"), [("進行中", "participation"), ("仍可領獎", "claim")]
)
@pytest.mark.parametrize(
    ("distance", "expected"),
    [
        (timedelta(days=7), True),
        (timedelta(days=8), False),
        (timedelta(days=7, milliseconds=1), True),
        (timedelta(), True),
        (-timedelta(milliseconds=1), False),
    ],
)
def test_exact_deadline_uses_taipei_calendar_days_and_rejects_expired(
    state, kind, distance, expected
):
    deadline = FIXED_NOW + distance
    periods = {
        kind: {
            "end": {
                "date": deadline.date().isoformat(),
                "exact": deadline.timestamp() * 1000,
            }
        }
    }
    assert expiring_soon(periods, state, FIXED_NOW) is expected


@pytest.mark.parametrize(
    ("state", "kind"), [("進行中", "participation"), ("仍可領獎", "claim")]
)
@pytest.mark.parametrize(
    ("days", "expected"), [(0, True), (7, True), (8, False), (-1, False)]
)
def test_date_deadline_uses_taipei_day_including_final_day(state, kind, days, expected):
    now = datetime(2026, 10, 22, 20, tzinfo=UTC)  # Already October 23 in Taipei.
    deadline = (datetime(2026, 10, 23) + timedelta(days=days)).date().isoformat()
    assert (
        expiring_soon({kind: {"end": {"date": deadline, "exact": None}}}, state, now)
        is expected
    )


def test_display_flag_only_uses_the_matching_active_deadline():
    soon = {"end": {"date": "2026-10-23", "exact": None}}
    distant = {"end": {"date": "2026-11-22", "exact": None}}
    assert not expiring_soon(
        {"participation": distant, "claim": soon}, "進行中", FIXED_NOW
    )
    assert not expiring_soon(
        {"participation": soon, "claim": distant}, "仍可領獎", FIXED_NOW
    )
    assert not expiring_soon({}, "進行中", FIXED_NOW)
    for state in set(STATUSES) - {"進行中", "仍可領獎"}:
        assert not expiring_soon(
            {"participation": soon, "claim": soon}, state, FIXED_NOW
        )


@pytest.mark.parametrize("days", [0, 7, 8])
@pytest.mark.parametrize(
    "state,kind", [("進行中", "participation"), ("仍可領獎", "claim")]
)
def test_exact_and_date_only_deadlines_on_same_taipei_day_agree(days, state, kind):
    now = datetime(2026, 11, 23, 20, tzinfo=UTC)  # November 24 in Taipei.
    deadline = datetime(2026, 11, 24, 15, 59, tzinfo=UTC) + timedelta(days=days)
    date_end = {"date": deadline.date().isoformat(), "exact": None}
    exact_end = {**date_end, "exact": deadline.timestamp() * 1000}
    assert (
        expiring_soon({kind: {"end": date_end}}, state, now)
        == expiring_soon({kind: {"end": exact_end}}, state, now)
        == (days <= 7)
    )
    # The exact timestamp, rather than its UTC date or an inconsistent date field,
    # determines the Taipei deadline day.
    next_day = datetime(2026, 11, 30, 20, tzinfo=UTC)
    assert expiring_soon(
        {kind: {"end": {"date": "2026-12-02", "exact": next_day.timestamp() * 1000}}},
        state,
        now,
    )


def status_page(state, expiring=False):
    row = {
        "kind": "activity",
        "activity_title": "驗收活動",
        "method_title": None,
        "reward": None,
        "url": "/activities/test",
        "state": state,
        "expiring_soon": expiring,
        "needs_reanalysis": False,
        "participation_text": "公告未載明",
        "end_date": None,
        "availability": None,
        "source_title": "驗收公告",
    }
    return templates.get_template("index.html").render(
        results=[row],
        query="",
        status="",
        type="",
        statuses=STATUSES,
        reward_types=REWARD_TYPES,
        configured=True,
    )


def test_all_badges_preserve_status_text_and_use_the_intended_color_group():
    for state, tone in [
        ("進行中", "active"),
        ("仍可領獎", "active"),
        ("尚未開始", "upcoming"),
        ("尚未開領", "upcoming"),
        ("時間待確認", "unknown"),
        ("已結束", "ended"),
    ]:
        badge = BeautifulSoup(status_page(state), "html.parser").select_one(
            ".state-badge"
        )
        assert badge.get_text(strip=True) == state
        assert "status-" + tone in badge["class"]
    for state in ("進行中", "仍可領獎"):
        badge = BeautifulSoup(status_page(state, True), "html.parser").select_one(
            ".state-badge"
        )
        assert badge.get_text(strip=True) == "即將到期 · " + state
        assert "status-expiring" in badge["class"]


def contrast(foreground, background):
    def luminance(color):
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [
            v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
            for v in channels
        ]
        return sum(
            v * weight
            for v, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
        )

    first, second = sorted((luminance(foreground), luminance(background)))
    return (second + 0.05) / (first + 0.05)


def test_actual_css_status_badges_meet_wcag_aa_contrast():
    css = BeautifulSoup(status_page("進行中"), "html.parser").style.get_text()
    variables = dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-f]{6})", css))
    css = re.sub(r"var\((--[\w-]+)\)", lambda m: variables.get(m[1], m[0]), css)
    foreground = re.search(r"\.state-badge\s*\{[^}]*\bcolor:\s*(#[0-9a-f]{6})", css)[1]
    for tone in ("active", "expiring", "upcoming", "unknown", "ended"):
        background = re.search(
            r"\.status-" + tone + r"\s*\{[^}]*background:\s*(#[0-9a-f]{6})", css
        )[1]
        assert contrast(foreground, background) >= 4.5, tone
