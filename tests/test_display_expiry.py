"""Notice-wide expiry supplements display without rewriting stored timelines."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from test_note_display import note_with
from test_overview import activity, point, render
from test_summary_apply import reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.note_display import present_note
from app.notes import activity_note
from app.notice_periods import announcement_period, with_announcement
from app.overview import group_activities
from app.periods import activity_state
from app.search import search_catalog

NOW = datetime(2026, 12, 4, 4, tzinfo=UTC)


def html(period="2026/04/08 09:00 ~ 2026/05/05 23:59"):
    return (
        '<div class="content"><h1>Summary</h1><div><h3>活動時間：</h3>'
        f"<p>{period}</p></div><div><h3>Summary</h3><h2>Activity</h2>"
        "<p>活動日期：未定</p><p>活動資格：所有人</p><p>獎勵</p></div></div>"
    )


@pytest.mark.parametrize(
    "text,valid",
    [
        ("2026/04/08 09:00 ~ 2026/05/05 23:59", True),
        ("1900/01/01 ~ 2100/12/31", False),
        ("4/8 ~ 5/5", False),
        ("2026/04/08 ~ 2026/05/05", True),
        ("永久", False),
    ],
)
def test_extracts_only_explicit_announcement_ranges(text, valid):
    assert bool(announcement_period(html(text))) == valid


def test_unknowns_expire_only_after_whole_notice_and_keep_explicit_or_permanent():
    whole = announcement_period(html())
    dates = {"participation": {}, "claim": {}, "opening": {}}
    before = deepcopy(dates)
    assert activity_state(with_announcement(dates, whole), NOW) == "已結束"
    assert (
        activity_state(
            with_announcement(
                dates, announcement_period(html("2026/12/01 ~ 2027/02/23"))
            ),
            NOW,
        )
        == "時間待確認"
    )
    for participation in (
        {"permanent": True},
        {"start": point("2026-12-01"), "end": point("2027-02-23")},
    ):
        assert (
            activity_state(
                with_announcement({**dates, "participation": participation}, whole), NOW
            )
            == "進行中"
        )
    assert dates == before


@pytest.mark.parametrize("kind", ["claim", "opening"])
def test_unreadable_claims_wait_thirty_days(kind):
    end = NOW.astimezone().date() - timedelta(days=29)
    whole = announcement_period(html(f"2026/01/01 ~ {end:%Y/%m/%d}"))
    periods = {"participation": {}, kind: {"source": {"text": "另行公告"}}}
    dates = with_announcement(periods, whole)
    assert activity_state(dates, NOW) == "時間待確認"
    assert activity_state(dates, NOW + timedelta(days=1)) == "已結束"
    expired = {"start": point("2026-01-01"), "end": whole["end"]}
    known = with_announcement({**periods, "participation": expired}, whole)
    assert activity_state(known, NOW) == "時間待確認"
    assert activity_state(known, NOW + timedelta(days=1)) == "已結束"


def test_current_and_claim_groups_share_deadline_order_and_mixed_children_collapse():
    rows = [
        activity("a", notice_id="a", participation={"end": point("2026-12-20")}),
        activity(
            "b", notice_id="b", state="仍可領獎", claim={"end": point("2026-12-10")}
        ),
        activity("c", notice_id="c"),
        activity(
            "old",
            notice_id="a",
            state="已結束",
            participation={"end": point("2026-12-01")},
        ),
    ]
    view = group_activities(rows, now=NOW)
    assert [g["notice_id"] for g in view["current"]] == ["b", "a", "c"]
    group = next(g for g in view["current"] if g["notice_id"] == "a")
    assert group["visible_count"] == 1 and len(group["ended_children"]) == 1
    page = render(rows, now=NOW)
    assert page.select_one(".ended-children summary").text == "已結束 1 項"
    assert not page.select_one(".ended-children").has_attr("open")
    assert not render(rows, status="時間待確認", now=NOW).select(".ended-children")


@pytest.mark.database
def test_date_only_deadline_keeps_search_date_and_matches_activity(summary_db):
    conn, nid, *_ = summary_db
    reimport(
        conn, html().replace("活動日期：未定", "活動日期：2026/12/31 ~ 2027/01/26")
    )
    now = datetime(2027, 1, 26, 15, 59, tzinfo=UTC)
    row = next(
        r
        for r in search_catalog(conn, status="進行中", now=now, for_display=True)
        if r["notice_id"] == nid and r["activity_title"] == "Activity"
    )
    note = activity_note(conn, row["activity_id"], now=now, for_display=True)
    assert row["state"] == note["state"] == "進行中"
    assert row["expiring_soon"] and note["expiring_soon"]
    assert row["end_date"] == "2027-01-26"
    assert row["participation_text"] == "2026/12/31 ～ 2027/01/26（時刻未載明）"


@pytest.mark.database
def test_routes_share_supplemented_state_without_period_writes(summary_db):
    conn, nid, *_ = summary_db
    reimport(conn, html())
    aid = conn.scalar(
        sa.select(m.activities.c.id).where(
            m.activities.c.notice_id == nid, m.activities.c.title == "Activity"
        )
    )
    before = [
        dict(r)
        for r in conn.execute(
            sa.select(m.periods).where(m.periods.c.activity_id == aid)
        ).mappings()
    ]
    note = activity_note(conn, aid, now=NOW, for_display=True)
    rows = search_catalog(conn, now=NOW, for_display=True)
    assert note["state"] == "已結束"
    assert all(r["state"] == "已結束" for r in rows if r["activity_id"] == aid)
    assert any(
        r["label"] == "整篇公告的活動時間" for r in note["display"]["summary_rows"]
    )
    assert any(
        r["activity_id"] == aid for r in search_catalog(conn, status="已結束", now=NOW)
    )
    assert not any(
        r["activity_id"] == aid
        for r in search_catalog(conn, status="時間待確認", now=NOW)
    )
    after = [
        dict(r)
        for r in conn.execute(
            sa.select(m.periods).where(m.periods.c.activity_id == aid)
        ).mappings()
    ]
    assert before == after


def test_no_extra_notice_row_without_supplement():
    note = note_with([])
    assert not any(
        r["label"] == "整篇公告的活動時間"
        for r in present_note(note, [])["summary_rows"]
    )
