"""History controls preserve filters, label meanings and safe deletion returns."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_qa_history import add
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m


def test_history_labels_scoped_title_and_usage(web):
    aid = web.context["activity_id"]
    title = web.conn.scalar(
        sa.select(m.activities.c.title).where(m.activities.c.id == aid)
    )
    long_question = "椅子<img>與獎勵取得條件" * 10
    for ident, status, refused in [
        ("answer", "done", False),
        ("refused", "done", True),
        ("pending", "pending", False),
        ("running", "running", False),
        ("failed", "failed", False),
    ]:
        add(web, ident, long_question, status=status, refused=refused)
    web.conn.execute(
        m.qa_questions.update()
        .where(m.qa_questions.c.id == "answer")
        .values(activity_id=aid, include_all=True)
    )
    page = web.client.get("/qa")
    soup = BeautifulSoup(page.text, "html.parser")
    rows = soup.select(".qa-history-row")
    assert len(rows) == 5 and "qa_recent" not in page.context
    expected = {
        "answer": ("active", "已找到答案"),
        "refused": ("expiring", "找不到答案"),
        "pending": ("upcoming", "處理中"),
        "running": ("upcoming", "處理中"),
        "failed": ("ended", "失敗"),
    }
    for row in rows:
        assert "list-card-rows" in row["class"]
        assert len(row.find_all(recursive=False)) == 3
        link = row.select_one(".qa-history-question")
        ident = link["href"].split("/")[-1]
        tone, label = expected[ident]
        assert row.select_one(f".state-badge.status-{tone}").get_text() == label
        assert row.select_one(".badge").get_text() == (
            "全部活動" if ident == "answer" else "進行中"
        )
        assert (
            row.time.get_text() == "12:00" and row.time["title"] == "2026/12/07 12:00"
        )
        assert long_question in link["title"] and not row.select("img")
        if ident == "answer":
            assert link.small.get_text() == title + "｜"
    options = soup.select('select[name="status"] option')
    assert [o.get_text() for o in options] == [
        "全部",
        "已找到答案",
        "找不到答案",
        "失敗",
    ]
    assert (
        "一般題約 1.5 萬 token，問類別（例如外觀、椅子）時可能多 3～4 倍"
        in soup.get_text()
    )


def test_history_get_form_paging_and_delete_preserve_filters(web):
    for n in range(41):
        add(web, f"{n:02}", at=datetime(2026, 12, 7, 4, tzinfo=UTC))
    params = {
        "q": "椅子",
        "from": "2026-12-07",
        "to": "2026-12-07",
        "status": "answered",
        "page": "2",
    }
    soup = BeautifulSoup(web.client.get("/qa", params=params).text, "html.parser")
    form = soup.select_one(".qa-history-filters")
    assert form["method"] == "get" and form["action"] == "/qa"
    assert not form.select('[name="page"]')
    for name in ("q", "from", "to"):
        assert form.select_one(f'[name="{name}"]')["value"] == params[name]
    assert form.select_one("option[selected]")["value"] == "answered"
    assert form.a["href"] == "/qa" and form.a.get_text() == "清除"
    assert "第 2／共 3 頁" in soup.select_one(".qa-history-pages").get_text()
    for relation, page in [("prev", "1"), ("next", "3")]:
        href = soup.select_one(f'a[rel="{relation}"]')["href"]
        assert parse_qs(urlsplit(href).query) == {
            k: [page if k == "page" else v] for k, v in params.items()
        }
    delete = soup.select_one(".qa-history-delete")
    data = {item["name"]: item["value"] for item in delete.select("input")}
    response = web.client.post(delete["action"], data=data, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == data["back"]
    assert parse_qs(urlsplit(data["back"]).query) == {k: [v] for k, v in params.items()}


def test_history_empty_and_reversed_date_notice_are_visible(web):
    add(web, "hit")
    soup = BeautifulSoup(web.client.get("/qa?q=未知").text, "html.parser")
    assert soup.select_one(".qa-history-empty").get_text() == "沒有符合條件的提問"
    assert "第 1／共 1 頁" in soup.select_one(".qa-history-pages").get_text()
    assert not soup.select(".qa-history-pages a")
    soup = BeautifulSoup(
        web.client.get("/qa?from=2026-12-08&to=2026-12-07").text, "html.parser"
    )
    assert (
        "起始日期晚於結束日期，未套用日期篩選。"
        in soup.select_one('.qa-history [role="status"]').get_text()
    )
    assert len(soup.select(".qa-history-row")) == 1


def test_day_cards_use_taipei_boundaries_and_only_count_current_page(web):
    for n in range(21):
        add(web, f"new-{n:02}", at=datetime(2026, 12, 7, 16, tzinfo=UTC))
    add(web, "previous-day", at=datetime(2026, 12, 7, 15, 59, tzinfo=UTC))
    first = BeautifulSoup(web.client.get("/qa").text, "html.parser")
    assert first.select_one(".qa-history-day h2").get_text() == "2026/12/08（二）"
    assert first.select_one(".qa-history-day .overview-meta").get_text() == "本頁 20 題"
    second = BeautifulSoup(web.client.get("/qa?page=2").text, "html.parser")
    groups = second.select(".qa-history-day.overview-group")
    assert [g.h2.get_text() for g in groups] == ["2026/12/08（二）", "2026/12/07（一）"]
    assert [g.select_one(".overview-meta").get_text() for g in groups] == [
        "本頁 1 題"
    ] * 2
    for group in groups:
        assert group.h2["id"] == group["aria-labelledby"]
        grid = group.select_one(".activity-list.card-list-grid")
        assert grid["style"] == "--card-columns: 2"
        assert len(grid.select(":scope > li > .activity-row.list-card-content")) == 1
    assert [r.time.get_text() for r in second.select(".qa-history-row")] == [
        "00:00",
        "23:59",
    ]
