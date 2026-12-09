"""Saved-notice cards group the current page without changing navigation."""

from datetime import date

from bs4 import BeautifulSoup
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m


def seed_notices(web):
    for i in range(34):
        kind = "version" if i < 32 else "related" if i == 32 else "routine"
        web.conn.execute(
            m.notices.insert().values(
                id=f"card-{i}",
                url=f"https://maplestory.beanfun.com/bulletin?bid={90000 + i}",
                title="很長的公告標題<script>" * 12,
                kind=kind,
            )
        )
        web.conn.execute(
            m.notice_registry.insert().values(
                notice_id=f"card-{i}",
                checked_at=web.tick[0],
                attempts=1,
                published_date=None if i == 33 else date(2026, 12, 7 if i == 32 else 8),
                result={"outcome": "failed" if i == 32 else "pending"},
            )
        )


def test_saved_groups_page_counts_order_and_preserved_entry_information(web):
    seed_notices(web)
    response = web.client.get("/discover?kind=all")
    assert response.status_code == 200
    first = BeautifulSoup(response.text, "html.parser")
    group = first.select_one(".saved-notice-group")
    assert group.h2.get_text() == "版本公告"
    assert (
        group.select_one(".overview-meta").get_text() == "本頁 30 篇 · 最新 2026/12/08"
    )
    response = web.client.get("/discover?kind=all&page=2")
    soup = BeautifulSoup(response.text, "html.parser")
    groups = soup.select(".saved-notice-group.overview-group")
    assert [g.h2.get_text() for g in groups] == ["版本公告", "相關異動", "例行維護"]
    for group in groups:
        assert group.h2["id"] == group["aria-labelledby"]
        grid = group.select_one(".activity-list.card-list-grid")
        assert grid["style"] == "--card-columns: 3"
        for card in grid.select(
            ":scope > li > .notice-entry.activity-row.list-card-content"
        ):
            if not card.select_one("h3 a")["href"].startswith("/discover/card-"):
                continue
            assert card.select_one("h3 a")["title"] == "很長的公告標題<script>" * 12
            assert card.select_one("h3 a")["href"].startswith("/discover/card-")
            assert "最後檢查：" in card.get_text()
            assert not card.select("script")
            assert card.select_one(".rule-split.badge")
    assert "共 1 篇 · 最新 2026/12/07" in groups[1].get_text()
    assert "失敗" in groups[1].select_one(".rule-split").get_text()
    assert "發布日未載明" in groups[2].get_text()
    assert "最新" not in groups[2].select_one(".overview-meta").get_text()
    assert (
        soup.select_one('[aria-label="公告分頁"] a')["href"]
        == "/discover?kind=all&page=1"
    )
    single = BeautifulSoup(web.client.get("/discover?kind=related").text, "html.parser")
    assert len(single.select(".saved-notice-group")) == 1
    assert single.select_one(".saved-notice-group h2").get_text() == "相關異動"


def test_only_event_page_category_badges_remain_and_slots_keep_split_links(web):
    seed_notices(web)
    web.conn.execute(
        m.notices.update()
        .where(m.notices.c.id == "card-1")
        .values(url="https://maplestory-event.beanfun.com/Event/E99990001/Index")
    )
    soup = BeautifulSoup(web.client.get("/discover?kind=all").text, "html.parser")
    for card in soup.select(".notice-entry"):
        assert len(card.find_all(recursive=False)) == 4
        link = card.select_one("h3 a")
        badges = card.select(".notice-published .badge")
        if link["href"] == "/discover/card-1":
            assert [b.get_text() for b in badges] == ["活動專頁"]
            assert card.select_one(".rule-split a")["href"] == "/discover/card-1/split"
            assert "需要人工拆分" in card.select_one(".rule-split")["title"]
        else:
            assert not badges
    second = BeautifulSoup(
        web.client.get("/discover?kind=all&page=2").text, "html.parser"
    )
    for group in second.select(".saved-notice-group"):
        if group.h2.get_text() in ("相關異動", "例行維護"):
            assert not group.select(".notice-category")
            assert all(
                len(c.find_all(recursive=False)) == 4
                for c in group.select(".notice-entry")
            )


def test_empty_categories_do_not_create_empty_groups(web):
    soup = BeautifulSoup(web.client.get("/discover?kind=routine").text, "html.parser")
    assert not soup.select(".saved-notice-group")
    assert "這個分類尚無公告。" in soup.get_text()
