import re

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_routine_times import LINE, NOTICE, WAVES, routine, seed
from test_summary_apply import HTML, reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.main import create_app, search_connection
from app.periods import FIXED_NOW
from app.routine_store import state

TITLE = WAVES.split("【")[1].split("】")[0]
PASS = HTML.replace("Alpha", TITLE).replace(
    "活動日期：2026/01/01 ~ 2026/12/31",
    "活動日期：</p><p>第一波：2026/12/02 ~ 2027/01/12</p>"
    "<p>第二波：2027/01/13 ~ 2027/02/23",
    1,
)


@pytest.fixture
def web(summary_db, settings, monkeypatch):
    conn = summary_db[0]
    monkeypatch.setattr(conn, "commit", lambda: None)
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    return TestClient(app), conn


def waves(conn):
    reimport(conn, PASS)
    routine(conn, WAVES)
    aid = conn.scalar(sa.select(m.activities.c.id).where(m.activities.c.title == TITLE))
    assert state(conn, aid)
    return f"/activities/{aid}"


def header(html):
    return BeautifulSoup(html, "html.parser").select_one("dl.activity-meta").text


def test_adopt_april_six(web):
    client, conn = web
    url = waves(conn)
    html = client.get(url).text
    assert "官方日期不一致" in html
    response = send(client, url, html, "routine")
    assert response.status_code == 200
    assert "你已確認" in response.text
    assert "04/06 23:59" in header(response.text)
    assert "02/23" in header(html)
    assert header(send(client, url, response.text, "auto").text) == header(html)


def revision(html):
    return re.search(r'name="revision" value="([^"]+)"', html)[1]


def send(client, url, html, source, **fields):
    return client.post(
        url + "/time", data={"revision": revision(html), "source": source, **fields}
    )


def test_dashboard_review_stale_and_duplicate(web):
    client, conn = web
    url = waves(conn)

    def links():
        return BeautifulSoup(client.get("/admin").text, "html.parser").select(
            f'a[href="{url}#routine-time"]'
        )

    assert [a.get_text() for a in links()] == ["核對時間", TITLE]
    html = client.get(url).text
    assert [
        x.text for x in BeautifulSoup(html, "html.parser").select(".time-card mark")
    ] == ["2027/02/23", "2027/04/06"]
    accepted = send(client, url, html, "routine").text
    assert "看兩個官方日期" in accepted
    assert not links()
    assert send(client, url, html, "routine").status_code == 409
    updated = WAVES.replace("2027/04/06", "2027/04/07")
    routine(conn, updated, NOTICE[:-1] + "9")
    stale = send(client, url, accepted, "auto")
    assert stale.status_code == 409
    assert "官方資料剛更新，請重新核對" in stale.text
    assert "開機公告第2波" in stale.text
    assert "2027/04/07" in stale.text
    assert "04/06 23:59" in header(stale.text)
    assert len(links()) == 2
    assert "官方改了日期" in client.get("/admin").text
    kept = send(client, url, stale.text, "keep")
    assert "維持我確認的時間" not in kept.text
    assert not links()
    restored = send(client, url, kept.text, "auto")
    assert "官方日期不一致" in restored.text
    assert state(conn, url.split("/")[-1])["version"] == 3


def test_both_official_ends_required(web):
    from datetime import datetime

    from app.periods import TAIPEI
    from app.routine_ui import pending

    _, conn = web
    waves(conn)
    assert pending(conn, datetime(2027, 3, 1, tzinfo=TAIPEI))[0]
    assert not pending(conn, datetime(2027, 4, 7, tzinfo=TAIPEI))[0]


def test_private_controls_and_read_only_evidence(web):
    client, conn = web
    url = waves(conn)
    page = client.get(url).text
    assert (
        client.post(
            url + "/time",
            data={"revision": revision(page), "source": "page"},
            headers={"sec-fetch-site": "cross-site"},
        ).status_code
        == 403
    )
    assert send(client, url, page, "invalid").status_code == 400
    adopted = send(client, url, page, "page")
    assert "採用活動頁" in adopted.text
    client.app.state.read_only = True
    section = BeautifulSoup(client.get(url).text, "html.parser").select_one(
        "#routine-time"
    )
    assert "採用活動頁" in section.get_text()
    assert section.select("a[target=_blank]")
    assert not section.select("button,form,input")
    assert send(client, url, adopted.text, "auto").status_code == 403
    assert state(conn, url.split("/")[-1])["version"] == 1


def test_auto_supplement_original_and_unmatched(web, summary_db):
    client, conn = web
    url = "/activities/" + seed(conn, summary_db[1])
    assert 'id="routine-time"' not in client.get(url).text
    routine(conn)
    html = client.get(url).text
    box = BeautifulSoup(html, "html.parser").select_one("#routine-time")
    assert "日期和活動頁相同" in box.text
    assert "12/30" in box.text
    assert "早上9點" in box.text and "貝蘿娜" in box.text
    full = box.details.extract()
    assert not full.has_attr("open")
    assert LINE in full.text and "19:00" in full.text and full.a["href"] == NOTICE
    assert LINE not in box.text
    assert "23:59" in header(html)
    confirmed = send(
        client, url, html, "manual", **{"1-start": "2026-12-31", "1-end": "2027-01-26"}
    )
    assert "時刻未載明" in header(confirmed.text)
    assert "日期和活動頁相同" in send(client, url, confirmed.text, "auto").text
    client.app.state.read_only = True
    box = BeautifulSoup(client.get(url).text, "html.parser").select_one("#routine-time")
    assert "早上9點" in box.text and box.details and not box.select("button")


@pytest.fixture
def single(web, summary_db):
    client, conn = web
    url = "/activities/" + seed(conn, summary_db[1])
    routine(conn)
    return client, conn, url


def test_stage2b_date_picker(single):
    client, _, url = single
    page = BeautifulSoup(client.get(url).text, "html.parser")
    assert [
        field["value"] for field in page.select("#time-editor input[type=date]")
    ] == [
        "2026-12-31",
        "2027-01-26",
    ]


@pytest.mark.parametrize(
    ("start", "end", "hour", "minute"),
    [
        ("2027/01/06", "2027/1/26", "9:00", "23：59"),
        ("2027-1-6", "2027-01-26", "9：5", "23:9"),
    ],
)
def test_stage2b_formats(single, start, end, hour, minute):
    client, _, url = single
    result = send(
        client,
        url,
        client.get(url).text,
        "manual",
        **{"1-start": start, "1-end": end, "1-start-time": hour, "1-end-time": minute},
    )
    assert result.status_code == 200
    editor = BeautifulSoup(result.text, "html.parser").select_one("#time-editor")
    assert editor.find(attrs={"name": "1-start"})["value"] == "2027-01-06"
    assert editor.find(attrs={"name": "1-end"})["value"] == "2027-01-26"
    assert editor.find(attrs={"name": "1-start-time"})["value"] == (
        "09:00" if hour == "9:00" else "09:05"
    )
    assert editor.find(attrs={"name": "1-end-time"})["value"] == (
        "23:59" if minute == "23：59" else "23:09"
    )


@pytest.mark.parametrize(
    ("field", "value", "example"),
    [("1-start", "2027/2/29", "2027/01/26"), ("1-end-time", "24：00", "23:59")],
)
def test_stage2b_error_example(single, field, value, example):
    client, _, url = single
    fields = {"1-start": "2027-01-01", "1-end": "2027-01-26", field: value}
    result = send(client, url, client.get(url).text, "manual", **fields)
    assert result.status_code == 422
    assert result.json()["field"] == field
    assert example in result.json()["message"]
    assert "第1波" not in result.json()["message"]


def test_stage2b_period(single):
    client, _, url = single
    html = client.get(url).text
    page = BeautifulSoup(html, "html.parser")
    assert page.select_one("#time-editor legend").text == "期間"
    error = send(client, url, html, "manual")
    assert error.status_code == 422
    assert "第1波" not in error.json()["message"]


def timed_activity(conn):
    dates = "2026/12/31 00:00 ~ 2027/01/26 23:59"
    reimport(
        conn, HTML.replace("Alpha", TITLE).replace("2026/01/01 ~ 2026/12/31", dates, 2)
    )
    aid = conn.scalar(sa.select(m.activities.c.id).where(m.activities.c.title == TITLE))
    notice = f"<p>【{TITLE}】</p><p>活動時間：{dates}</p>"
    routine(conn, notice)
    return f"/activities/{aid}", notice


def test_stage2b_changed_period(web):
    client, conn = web
    url, notice = timed_activity(conn)
    send(client, url, client.get(url).text, "routine")
    routine(conn, notice.replace("2027/01/26", "2027/01/27"), NOTICE[:-1] + "9")
    panel = BeautifulSoup(client.get(url).text, "html.parser").select_one(
        "#routine-time"
    )
    assert "開機公告截止從" in panel.text
    assert "第1波" not in panel.text


def test_stage2b_existing_times(web):
    client, conn = web
    url, _ = timed_activity(conn)
    status = BeautifulSoup(client.get(url).text, "html.parser").select_one(
        "#time-status"
    )
    assert "開機公告（12/30）的日期和活動頁相同" in status.text
    assert [a["href"] for a in status.select("a")] == [NOTICE]
    assert "修改時間" in status.text


def test_manual_validation_and_maintenance(web):
    client, conn = web
    url = waves(conn)
    html = client.get(url).text
    fields = {
        "1-start": "2026-12-02",
        "1-end": "2027-01-12",
        "2-start": "2027-01-13",
        "2-end": "2027-03-03",
        "1-maintenance": "on",
        "1-start-time": "08:00",
    }
    for field, value in [
        ("1-start", ""),
        ("2-end", ""),
        ("1-end", "2027-02-30"),
        ("2-start", "2027/1/1"),
        ("2-start-time", "25:01"),
        ("1-end", "2026-11-30"),
        ("2-start", "2027-01-01"),
    ]:
        error = send(client, url, html, "manual", **{**fields, field: value})
        assert error.status_code == 422
        assert error.json()["field"] == field
        assert f"第{field[0]}波" in error.json()["message"]
    assert state(conn, url.split("/")[-1])["version"] == 0
    result = send(client, url, html, "manual", **fields)
    assert result.status_code == 200
    assert "03/03" in result.text
    saved = state(conn, url.split("/")[-1])["choice"]["selected"]
    assert saved[0]["after_maintenance"] and saved[0]["start"]["exact"] is None
    assert saved[1]["end"]["exact"] is None
    assert 'name="1-maintenance" checked' in result.text


def test_confirmation_outlives_missing_announcement(web):
    client, conn = web
    url = waves(conn)
    accepted = send(client, url, client.get(url).text, "routine")
    routine(conn, "<p>維護完成</p>")
    html = client.get(url).text
    assert "04/06 23:59" in header(html) == header(accepted.text)
    box = BeautifulSoup(html, "html.parser").select_one("#routine-time")
    assert box.a["href"] == NOTICE
    assert not box.select("[data-edit-time], .time-card")
    assert 'id="routine-time"' not in send(client, url, html, "auto").text
