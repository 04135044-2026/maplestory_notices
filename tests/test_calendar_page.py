"""Shareable calendar pages preserve originals and existing read routes."""

from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_calendar import NOW, period, record
from test_summary_apply import summary_db as summary_db

from app.calendar import build_month
from app.calendar_display import calendar_selection, present_calendar
from app.db import Database
from app.main import create_app, search_connection


def params(url):
    return parse_qs(urlsplit(url)[3])


@pytest.fixture
def web(settings, monkeypatch):
    from app import main

    records = []
    for i in range(5):
        r = record()
        r.update(
            activity_id=f"a{i}",
            notice_id=f"n{i}",
            notice_title=f"公告{i}",
            watched=i == 0,
        )
        records.append(r)
    sunday = records[0]
    sunday["activity_title"] = "星期天楓之谷 合成活動"
    sunday["methods"] = [
        {
            "method_id": "m",
            "title": "優惠",
            "timeline": sunday["timeline"],
            "own_sources": [
                {"source_id": str(i), "text": t}
                for i, t in enumerate(
                    ["6/9", "優惠甲<script>", "優惠乙", "6/16", "另一日優惠"]
                )
            ],
        }
    ]
    records[1]["methods"] = [
        {
            "method_id": "claim",
            "title": "兌換獎勵",
            "timeline": {"claim": period(end="2030-06-09")},
        }
    ]
    records[2]["methods"] = [
        {
            "method_id": "unknown",
            "title": "未知日期",
            "timeline": {"claim": {"source": {"id": "u", "text": "日期另行公布"}}},
        }
    ]
    app = create_app(settings, database=Database(), clock=lambda: NOW)
    app.dependency_overrides[search_connection] = lambda: object()
    monkeypatch.setattr(
        main,
        "calendar_month",
        lambda connection, month, **kw: build_month(records, month, **kw),
    )
    monkeypatch.setattr(main, "saved_exports", lambda connection: {})
    with TestClient(app) as client:
        yield client, records, app


def test_dates_originals_group_order_unknown_and_accessibility(web):
    client, records, _ = web
    before = deepcopy(records)
    response = client.get("/calendar?month=2030-06&day=2030-06-09")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    assert soup.select_one('nav[aria-label="主要分頁"] a[href="/calendar"]')
    assert [s.text for s in soup.select(".calendar-weekdays span")] == [
        "週" + n for n in "一二三四五六日"
    ]
    dates = soup.select(".calendar-date")
    assert len(dates) == 30
    assert dates[0]["aria-label"] == "6/1 活動清單，今天"
    assert dates[0]["aria-current"] == "date"
    assert dates[0].text == "1"
    assert [g["data-kind"] for g in soup.select("aside section[data-kind]")] == [
        "sunday",
        "claim_end",
    ]
    assert [
        s.text for s in soup.select("aside [data-kind=sunday] .calendar-original")
    ] == ["優惠甲<script>", "優惠乙"]
    assert "另一日優惠" not in soup.select_one("aside").text
    assert all(
        s.get("src") in {"/partial.js", "/admin.js"} and not s.text
        for s in soup.select("script")
    )
    daily = soup.select_one(".calendar-sunday")
    assert daily["title"] == records[0]["activity_title"]
    assert records[0]["activity_title"] in daily["aria-label"]
    assert (
        soup.select_one('aside a[href="/activities/a1#claim"] .activity-name').text
        == "測試活動 › 兌換獎勵"
    )
    assert "日期另行公布" in soup.select_one(".calendar-unknown").text
    assert records == before


def test_navigation_filters_expansion_and_link_round_trips(web):
    client, _, _ = web
    soup = BeautifulSoup(
        client.get("/calendar?month=2030-06&day=2030-06-09").text, "html.parser"
    )
    assert not soup.select(".calendar-bar, .calendar-more")
    soup = BeautifulSoup(
        client.get("/calendar?month=2030-06&day=2030-06-09&expanded=2030-06-01").text,
        "html.parser",
    )
    more = next(a for a in soup.select(".calendar-more") if "2 則公告" in a.text)
    expanded = BeautifulSoup(client.get(more["href"]).text, "html.parser")
    assert (
        max(len(w.select(".calendar-bar")) for w in expanded.select(".calendar-week"))
        == 5
    )
    assert expanded.select_one('.calendar-more[aria-expanded="true"]')
    link = expanded.select_one('.calendar-date[aria-label="6/9 活動清單"]')
    assert params(link["href"])["expanded"] == params(more["href"])["expanded"]
    bar = soup.select_one(".calendar-bar")
    assert params(bar["href"])["notice"] == ["n0"]
    assert "依活動日期彙整" in bar["title"]
    assert {o["value"] for o in soup.select("select[name=notice] option")} == {
        "",
        "n0",
        "n1",
        "n2",
        "n3",
        "n4",
    }
    filtered = BeautifulSoup(
        client.get("/calendar?month=2030-06&day=2030-06-09&watched=1&notice=n0").text,
        "html.parser",
    )
    assert filtered.select_one("input[name=watched]").has_attr("checked")
    assert {o["value"] for o in filtered.select("select[name=notice] option")} == {
        "",
        "n0",
    }
    for a in filtered.select(
        ".calendar-date, .calendar-count, .calendar-sunday, "
        ".calendar-bar, [rel=next], [rel=prev]"
    ):
        state = params(a["href"])
        assert state["watched"] == ["1"] and state["notice"] == ["n0"]
    assert params(filtered.select_one("[rel=next]")["href"])["month"] == ["2030-07"]


def test_empty_month_empty_watches_no_selection_and_read_only(web):
    client, records, app = web
    app.state.read_only = True
    soup = BeautifulSoup(client.get("/calendar?month=2032-06").text, "html.parser")
    assert "這個月份沒有活動日期" in soup.text
    assert "這天沒有活動" in soup.select_one("aside").text
    assert not soup.select(
        ".calendar-unknown, .calendar-count, .calendar-sunday, .calendar-bar"
    )
    for r in records:
        r["watched"] = False
    soup = BeautifulSoup(
        client.get("/calendar?month=2030-06&watched=1").text, "html.parser"
    )
    assert "還沒有關注的活動" in soup.text
    assert "這個月份沒有活動日期" not in soup.text
    assert soup.select_one("aside")
    assert not soup.select(".calendar-count, .calendar-bar, .calendar-sunday")


@pytest.mark.parametrize(
    "month,day",
    [
        ("2030-99", ""),
        ("2031-02", "2031-02-30"),
        ("2030-07", "2030-06-01"),
        ("2030-06", "bad"),
        ("0000-01", "0000-01-01"),
    ],
)
def test_invalid_dates_fall_back_to_taipei_month(web, month, day):
    client, _, _ = web
    response = client.get("/calendar", params={"month": month, "day": day})
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    assert soup.select_one("input[name=month]")["value"] == "2030-06"
    assert soup.select_one("input[name=day]")["value"] == "2030-06-02"


def test_year_edges_and_url_values_are_safe():
    for month in ("0001-01", "9999-12"):
        now = datetime(2030, 6, 1, tzinfo=UTC)
        data = build_month([], month, now=now)
        view = present_calendar(data, notice="x&day=bad", expanded="bad")
        assert view["expanded"] == ""
        assert params(view["previous_url"] or view["next_url"])["notice"] == [
            "x&day=bad"
        ]
        assert len(view["weeks"]) >= 4
    assert calendar_selection("2030-06", "2030-06-01", now=NOW) == (
        "2030-06",
        "2030-06-01",
    )


@pytest.mark.parametrize("month", ["0001-01", "0999-12", "2030-06", "9999-12"])
def test_month_padding_is_independent_of_platform(monkeypatch, month):
    from datetime import date

    from app import calendar, calendar_display

    class UnpaddedYear(date):
        def strftime(self, fmt):
            if fmt == "%Y-%m":
                return f"{self.year}-{self.month:02d}"
            return super().strftime(fmt)

    first = UnpaddedYear.fromisoformat(month + "-01")
    monkeypatch.setattr(calendar, "month_start", lambda *a, **kw: first)
    monkeypatch.setattr(calendar_display, "month_start", lambda *a, **kw: first)
    assert build_month([], month, now=NOW)["month"] == month
    assert calendar_selection(month, "", now=NOW) == (month, "")


def test_weekly_bars_prioritize_new_and_short_notices_before_long_endings():
    data = build_month([], "2030-06", now=NOW)
    # Catalogue order deliberately differs from the weekly priority.
    periods = [
        ("long-ending-later", "2030-04-01", "2030-06-16"),
        ("continuing", "2030-05-01", "2030-08-01"),
        ("new-long", "2030-06-04", "2030-08-01"),
        ("new-short", "2030-06-04", "2030-06-07"),
        ("new-earlier", "2030-06-03", "2030-08-01"),
        ("short-ending", "2030-04-26", "2030-06-09"),
        ("46-day-ending", "2030-04-25", "2030-06-09"),
        ("long-ending-earlier", "2030-04-01", "2030-06-11"),
        ("tie-first", "2030-05-20", "2030-06-20"),
        ("tie-second", "2030-05-20", "2030-06-20"),
    ]
    data["bars"] = [
        dict(notice_id=n, title=n, start=s, end=e, description="")
        for n, s, e in periods
    ]
    assert not present_calendar(data)["weeks"][1]["bars"]
    collapsed = present_calendar(data, notice="test")["weeks"][1]
    expanded = present_calendar(data, expanded="2030-06-03")["weeks"][1]
    assert [b["notice_id"] for b in expanded["bars"]] == [
        "new-earlier",
        "new-short",
        "new-long",
        "tie-first",
        "tie-second",
        "short-ending",
        "long-ending-earlier",
        "long-ending-later",
        "continuing",
        "46-day-ending",
    ]
    assert [b["notice_id"] for b in collapsed["bars"]] == [
        b["notice_id"] for b in expanded["bars"][:3]
    ]
    # In the following week, long notices ending now fall behind continuing ones.
    following = present_calendar(data, expanded="2030-06-10")["weeks"][2]
    names = [b["notice_id"] for b in following["bars"]]
    assert names[-2:] == ["long-ending-earlier", "long-ending-later"]


def test_calendar_request_is_select_only_and_existing_outputs_stay_unchanged(
    summary_db, settings, monkeypatch
):
    from sqlalchemy import event, select

    from app import models as m
    from app.player_qa import Generator

    connection, *_ = summary_db
    forbidden = Mock(
        side_effect=AssertionError("Calendar must not call a model or HTTP")
    )
    monkeypatch.setattr(Generator, "generate", forbidden)
    app = create_app(
        settings, database=Database(), clock=lambda: NOW, official_http=forbidden
    )
    app.dependency_overrides[search_connection] = lambda: connection
    aid = connection.scalar(select(m.activities.c.id))
    paths = ["/", f"/activities/{aid}", "/api/search?q=Alpha", "/qa"]
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    with TestClient(app) as client:
        before = [client.get(p) for p in paths]
        event.listen(connection, "before_cursor_execute", capture)
        try:
            for query in (
                "month=2026-04",
                "month=2026-04&day=2026-04-01",
                "month=2026-04&watched=1",
                "month=bad",
            ):
                assert client.get("/calendar?" + query).status_code == 200
        finally:
            event.remove(connection, "before_cursor_execute", capture)
        after = [client.get(p) for p in paths]
    assert statements and all(
        s.lstrip().upper().startswith("SELECT") for s in statements
    )
    assert all(r.status_code == 200 for r in before + after)
    assert [(r.status_code, r.content) for r in before] == [
        (r.status_code, r.content) for r in after
    ]
    forbidden.assert_not_called()
