"""Terminology management through protected forms, using maple_test only."""

from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app.qa_answer_cards import official_table_rows
from app.term_routes import term_transactions
from app.term_store import management_view


@pytest.fixture
def terms(web):
    @contextmanager
    def transaction():
        with web.conn.begin_nested():
            yield web.conn

    web.app.dependency_overrides[term_transactions] = lambda: transaction
    return web


def add(terms, kind="aliases", **values):
    return terms.client.post("/terms/" + kind, data=values, follow_redirects=False)


def alias(conn, term):
    return (
        conn.execute(sa.select(m.search_aliases).where(m.search_aliases.c.term == term))
        .mappings()
        .one()
    )


def test_add_edit_disable_enable_preview_and_search_next_request(terms):
    insert_rewards(terms.conn, ["獎勵梅琳機器人", "青銅附加方塊", "珍貴附加方塊"])
    response = add(terms, term=" 梅林 ", also_find=" 梅琳、梅琳 ", exclude_terms="")
    assert response.status_code == 303 and response.headers["location"] == "/terms"
    row = alias(terms.conn, "梅林")
    assert row["also_find"] == ["梅琳"] and not row["builtin"]
    html = terms.client.get("/terms")
    soup = BeautifulSoup(html.text, "html.parser")
    assert html.status_code == 200 and soup.select_one('nav a[href="/terms"]')
    card = soup.select_one(f'[data-term-id="{row["id"]}"]')
    assert card.select_one(".term-matches")["data-count"] == "1"
    assert card.select_one("li").get_text() == "獎勵梅琳機器人"
    assert all(f["method"] == "post" for f in soup.select(".terms-page form"))
    assert terms.client.get("/api/search?q=梅林").json()["results"]
    url = "/terms/aliases/" + row["id"]
    assert terms.client.get(url).status_code == 405
    assert (
        terms.client.post(
            url, data={"action": "disable"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert not terms.client.get("/api/search?q=梅林").json()["results"]
    soup = BeautifulSoup(terms.client.get("/terms").text, "html.parser")
    assert (
        soup.select(".term-group")[0].select(".term-row")[-1]["data-term-id"]
        == row["id"]
    )
    assert "term-disabled" in soup.select_one(f'[data-term-id="{row["id"]}"]')["class"]
    assert (
        terms.client.post(
            url,
            data={
                "term": "梅林",
                "also_find": "附加方塊",
                "exclude_terms": "青銅附加方塊",
            },
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert not alias(terms.conn, "梅林")["enabled"]
    terms.client.post(url, data={"action": "enable"})
    assert [
        r["reward"]["name"]
        for r in terms.client.get("/api/search?q=梅林").json()["results"]
        if r["reward"]
    ] == ["珍貴附加方塊"]
    builtin = alias(terms.conn, "285水")
    terms.client.post(
        "/terms/aliases/" + builtin["id"],
        data={"term": "285水", "also_find": "新藥", "exclude_terms": ""},
    )
    assert alias(terms.conn, "285水")["builtin"]
    assert not soup.find("button", string="刪除")


def test_category_form_updates_search_and_linked_official_rows(terms):
    for word, category in [("壁爐", "家具"), ("床", "家具"), ("珈溫的槍", "點裝")]:
        assert add(terms, "categories", term=word, category=category).status_code == 303
    text = (
        "獎勵 | 數量\n魔法之火壁爐交換券 | 1\n古色古香的床交換券 | 1\n"
        "珈溫的槍交換券 | 1"
    )
    terms.conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == terms.block)
        .values(text=text)
    )
    contexts = [{**terms.context, "blocks": [{"id": terms.block, "text": text}]}]
    assert len(official_table_rows(terms.conn, "家具", contexts)) == 2
    assert len(official_table_rows(terms.conn, "外觀", contexts)) == 3
    insert_rewards(terms.conn, ["星夜馬戲團床鋪家具交換券", "魔法之火壁爐交換券"])
    assert len(terms.client.get("/api/search?q=外觀").json()["results"]) == 2
    ident = terms.conn.scalar(
        sa.select(m.search_category_terms.c.id).where(
            m.search_category_terms.c.term == "壁爐"
        )
    )
    url = "/terms/categories/" + ident
    assert (
        terms.client.post(url, data={"term": "壁爐", "category": "椅子"}).status_code
        == 200
    )
    assert len(official_table_rows(terms.conn, "家具", contexts)) == 1
    terms.client.post(url, data={"action": "disable"})
    assert len(terms.client.get("/api/search?q=外觀").json()["results"]) == 1
    page = terms.client.get("/terms").text
    assert "官方表格列不計入此數" in page
    soup = BeautifulSoup(page, "html.parser")
    from app.reward_classes import FINE_CLASSES

    assert [o["value"] for o in soup.select("#add-categories-category option")] == list(
        FINE_CLASSES
    )


@pytest.mark.parametrize(
    "data",
    [
        {"term": "285水", "also_find": "藥", "exclude_terms": ""},
        {"term": "新詞", "also_find": "（空）", "exclude_terms": ""},
        {"term": "新詞", "also_find": "藥", "exclude_terms": "、"},
        {"term": "新詞", "also_find": "藥", "exclude_terms": "", "builtin": "true"},
        {"action": "delete"},
        {"action": "enable"},
    ],
)
def test_invalid_forms_are_visible_and_atomic(terms, data):
    response = add(terms, **data)
    assert response.status_code == 422 and 'role="alert"' in response.text
    assert (
        terms.conn.scalar(sa.select(sa.func.count()).select_from(m.search_aliases))
        == 14
    )


def test_readonly_cross_origin_and_body_guards(terms):
    data = {"term": "梅林", "also_find": "梅琳", "exclude_terms": ""}
    for headers in (
        {"sec-fetch-site": "cross-site"},
        {"origin": "https://evil.example"},
    ):
        assert (
            terms.client.post("/terms/aliases", data=data, headers=headers).status_code
            == 403
        )
    assert terms.client.post("/terms/aliases", json=data).status_code == 415
    assert add(terms, **{**data, "term": "x" * 17000}).status_code == 413
    terms.app.state.read_only = True
    for url in ("/terms", "/terms/aliases", "/terms/categories/missing"):
        response = (
            terms.client.get(url)
            if url == "/terms"
            else terms.client.post(url, data=data)
        )
        assert response.status_code == 404
    assert '<a href="/terms"' not in terms.client.get("/").text
    assert (
        terms.conn.scalar(sa.select(sa.func.count()).select_from(m.search_aliases))
        == 14
    )


def test_preview_uses_current_distinct_names_and_get_is_read_only(terms):
    insert_rewards(terms.conn, ["珍貴附加方塊", "青銅附加方塊"])
    original = dict(terms.conn.execute(sa.select(m.rewards)).mappings().first())
    terms.conn.execute(
        m.rewards.insert().values(**{**original, "id": "duplicate-reward"})
    )
    statements = []

    def capture(conn, cursor, statement, *args):
        assert statement.lstrip().startswith("SELECT")
        statements.append(statement)

    sa.event.listen(terms.conn, "before_cursor_execute", capture)
    try:
        view = management_view(terms.conn)
        assert len(statements) == 4
    finally:
        sa.event.remove(terms.conn, "before_cursor_execute", capture)
    assert next(r for r in view["term_groups"][0]["entries"] if r["term"] == "附加")[
        "matches"
    ] == ["珍貴附加方塊"]
    # A reward on a non-current version must not inflate preview counts.
    version = dict(
        terms.conn.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.id == original["activity_version_id"]
            )
        )
        .mappings()
        .one()
    )
    terms.conn.execute(
        m.activity_versions.insert().values(
            **{**version, "id": "historical-terms", "result_fingerprint": "old"}
        )
    )
    terms.conn.execute(
        m.method_versions.insert().values(
            **{k: original[k] for k in ("activity_id", "method_id", "snapshot_id")},
            activity_version_id="historical-terms",
        )
    )
    terms.conn.execute(
        m.rewards.insert().values(
            **{
                **original,
                "id": "historical-reward",
                "activity_version_id": "historical-terms",
                "name": "舊珍貴附加方塊",
            }
        )
    )
    assert "舊珍貴附加方塊" not in terms.client.get("/terms").text


def test_missing_schema_shows_no_write_controls(terms):
    command.downgrade(terms.config, "0021_notice_alerts")
    page = terms.client.get("/terms")
    assert page.status_code == 200 and "0022_search_terms" in page.text
    assert not BeautifulSoup(page.text, "html.parser").select(".terms-page form")
    assert (
        add(terms, term="梅林", also_find="梅琳", exclude_terms="").status_code == 503
    )


def test_escaped_names_and_malformed_or_unknown_actions(terms):
    text = '<script>alert("term")</script>'
    assert add(terms, term=text, also_find=text, exclude_terms="").status_code == 303
    page = terms.client.get("/terms").text
    assert text not in page and "&lt;script&gt;" in page
    assert add(terms, "categories", term="壁爐", category="未知").status_code == 422
    assert (
        terms.client.post(
            "/terms/aliases/missing", data={"action": "disable"}
        ).status_code
        == 422
    )
    assert add(terms, "unknown", term="詞").status_code == 404
    response = terms.client.post(
        "/terms/aliases",
        content="term=a&term=b&also_find=x&exclude_terms=",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 422
