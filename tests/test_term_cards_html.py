"""Shared homepage card markup; terminology forms retain their behavior."""

from bs4 import BeautifulSoup
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db
from test_term_routes import add, alias
from test_term_routes import terms as terms


def test_groups_counts_shared_classes_and_collapsed_cards(terms):
    assert (
        add(terms, term="梅林", also_find="梅琳", exclude_terms="").status_code == 303
    )
    row = alias(terms.conn, "梅林")
    terms.client.post("/terms/aliases/" + row["id"], data={"action": "disable"})
    soup = BeautifulSoup(terms.client.get("/terms").text, "html.parser")
    groups = soup.select(".terms-page > .term-group.overview-group")
    assert len(groups) == 2
    for group in groups:
        heading = group.select_one(":scope > .overview-heading")
        assert heading.select_one("h2")["id"] == group["aria-labelledby"]
        assert group.select_one(":scope > .list-group-body > form")["method"] == "post"
        grid = group.select_one(":scope > .activity-list.card-list-grid")
        assert grid["style"] == "--card-columns: 3"
        assert not grid.select("details[open]")
        assert all(
            r.select_one(":scope > .activity-row.list-card-content")
            for r in grid.select(":scope > li")
        )
    assert (
        groups[0].select_one(".overview-meta").get_text(strip=True)
        == "啟用 14 · 停用 1"
    )
    assert (
        groups[1].select_one(".overview-meta").get_text(strip=True) == "啟用 0 · 停用 0"
    )
    assert "尚未建立類別詞。" in groups[1].get_text()
    cards = groups[0].select(":scope > .activity-list > li")
    assert cards[-1]["data-term-id"] == row["id"]
    assert "term-disabled" in cards[-1]["class"]
    for card in cards:
        assert card.select_one(".term-name strong")
        assert card.select_one(".term-also")
        assert card.select_one(".term-matches > summary")
        assert card.select_one(".term-editor > summary")
        assert card.select_one(".term-toggle button")["name"] == "action"
    assert (
        cards[0].select_one(".term-exclusions").get_text(strip=True).startswith("不算")
    )
    empty = cards[-1].select_one(".term-exclusions")
    assert empty.get_text() == "" and empty["aria-hidden"] == "true"
    assert all(
        len(card.select_one(".list-card-rows").find_all(recursive=False)) == 5
        for card in cards
    )


def test_long_values_remain_complete_and_editable(terms):
    word = "這是一段很長的玩家用語" * 12
    also = "真究極成長秘藥" * 12
    excluded = "不列入的獎勵名稱" * 12
    assert (
        add(terms, term=word, also_find=also, exclude_terms=excluded).status_code == 303
    )
    soup = BeautifulSoup(terms.client.get("/terms").text, "html.parser")
    row = alias(terms.conn, word)
    card = soup.select_one(f'[data-term-id="{row["id"]}"]')
    assert card.select_one(".term-name strong").get_text() == word
    assert also in card.select_one(".term-also").get_text()
    assert excluded in card.select_one(".term-exclusions").get_text()
    assert card.select_one(".term-name")["title"] == word
    assert card.select_one(".term-also")["title"] == "→ " + also
    assert card.select_one(".term-exclusions")["title"] == "不算 " + excluded
    assert card.select_one('.term-editor input[name="term"]')["value"] == word
    assert card.select_one('.term-editor input[name="also_find"]')["value"] == also
    assert (
        card.select_one('.term-editor input[name="exclude_terms"]')["value"] == excluded
    )


def test_category_cards_have_four_slots_and_complete_titles(terms):
    word = "很長的類別詞" * 20
    assert add(terms, kind="categories", term=word, category="家具").status_code == 303
    soup = BeautifulSoup(terms.client.get("/terms").text, "html.parser")
    card = soup.select_one(".term-card-categories")
    assert len(card.find_all(recursive=False)) == 4
    assert not card.select(".term-exclusions")
    assert card.select_one(".term-name")["title"] == word
    assert card.select_one(".term-also")["title"] == "→ 家具"
    assert card.select_one('.term-editor input[name="term"]')["value"] == word
