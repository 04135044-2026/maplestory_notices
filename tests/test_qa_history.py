"""Question-history filtering stays in PostgreSQL and uses Taipei dates."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import sqlalchemy as sa
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.qa_history import return_url
from app.search_terms import SEARCH_REPLACEMENTS


def add(web, ident, text="椅子", *, at=None, status="done", refused=False):
    now = at or datetime(2026, 12, 7, 4, tzinfo=UTC)
    web.conn.execute(
        m.qa_questions.insert().values(
            id=ident,
            question=text,
            status=status,
            refused=refused,
            asked_at=now,
            now=now,
            key_source="網站",
        )
    )


def records(web, **params):
    response = web.client.get("/qa", params=params)
    assert response.status_code == 200
    return response.context["qa_history"]


def ids(view):
    return [row["id"] for row in view["rows"]]


@pytest.mark.parametrize("original,replacement", SEARCH_REPLACEMENTS)
def test_shared_search_replacements_match_in_sql(web, original, replacement):
    add(web, "alias", f"{original}獎勵")
    assert ids(records(web, q=f"{replacement}獎勵")) == ["alias"]


def test_combined_filters_normalize_question_and_literal_like_characters(web):
    add(web, "hit", "ＡＢＣ\u3000露西妲 祕密 椅子 100%_", refused=True)
    add(web, "wrong_status", "abc露希妲秘密椅子100%_")
    add(web, "wildcard", "abc露希妲秘密椅子100xyz", refused=True)
    add(
        web,
        "wrong_date",
        "abc露希妲秘密椅子100%_",
        refused=True,
        at=datetime(2026, 12, 6, 4, tzinfo=UTC),
    )
    view = records(
        web,
        q=" abc露希妲\t秘密椅子100%_ ",
        status="refused",
        **{"from": "2026-12-07", "to": "2026-12-07"},
    )
    assert ids(view) == ["hit"] and view["total"] == 1
    assert list(view["statuses"].values()) == ["已找到答案", "找不到答案", "失敗"]


def test_taipei_date_bounds_are_inclusive_and_allow_one_side(web):
    start = datetime(2026, 12, 6, 16, tzinfo=UTC)
    end = start + timedelta(days=1) - timedelta(microseconds=1)
    for ident, at in [
        ("before", start - timedelta(microseconds=1)),
        ("start", start),
        ("end", end),
        ("after", end + timedelta(microseconds=1)),
    ]:
        add(web, ident, at=at)
    assert ids(records(web, **{"from": "2026-12-07", "to": "2026-12-07"})) == [
        "end",
        "start",
    ]
    assert ids(records(web, **{"from": "2026-12-07"})) == ["after", "end", "start"]
    assert ids(records(web, to="2026-12-07")) == ["end", "start", "before"]


def test_reversed_dates_ignore_both_dates_but_keep_other_filters(web):
    add(web, "old", at=datetime(2020, 1, 1, tzinfo=UTC))
    add(web, "other", "別的問題")
    view = records(web, q="椅子", **{"from": "2026-12-08", "to": "2026-12-07"})
    assert ids(view) == ["old"]
    assert view["date_error"] == "起始日期晚於結束日期，未套用日期篩選。"


@pytest.mark.parametrize(
    "status,expected",
    [
        ("answered", ["answer"]),
        ("refused", ["refused"]),
        ("failed", ["failed"]),
        ("running", ["answer", "failed", "pending", "refused", "running"]),
    ],
)
def test_status_filters_and_default_include_processing(web, status, expected):
    for ident, state, refused in [
        ("answer", "done", False),
        ("refused", "done", True),
        ("failed", "failed", False),
        ("pending", "pending", False),
        ("running", "running", False),
    ]:
        add(web, ident, status=state, refused=refused)
    assert ids(records(web, status=status)) == expected


@pytest.mark.parametrize("page", ["0", "-1", "abc", "1.5", "9" * 5000])
def test_invalid_parameters_are_ignored_individually(web, page):
    add(web, "hit")
    view = records(
        web, page=page, status="unknown", **{"from": "2026-02-30", "to": "not-a-date"}
    )
    assert ids(view) == ["hit"] and view["page"] == 1
    assert view["filters"] == {} and not view["date_error"]


def test_database_pagination_stable_order_links_empty_and_out_of_range(web):
    for n in range(43):
        add(
            web,
            f"{n:02}",
            at=datetime(2026, 12, 7, 4, tzinfo=UTC) + timedelta(minutes=n),
        )
    sql = []

    def capture(conn, cursor, statement, params, context, executemany):
        if "qa_questions" in statement:
            sql.append(statement)

    sa.event.listen(web.conn, "before_cursor_execute", capture)
    try:
        view = records(web, q="椅子", page="2", status="answered", to="2026-12-07")
    finally:
        sa.event.remove(web.conn, "before_cursor_execute", capture)
    assert ids(view) == [f"{n:02}" for n in range(22, 2, -1)]
    assert (view["total"], view["page"], view["pages"]) == (43, 2, 3)
    for key, page in [("previous_url", "1"), ("next_url", "3")]:
        assert parse_qs(urlsplit(view[key]).query) == {
            "q": ["椅子"],
            "status": ["answered"],
            "to": ["2026-12-07"],
            "page": [page],
        }
    assert any("count(" in s and "WHERE" in s for s in sql)
    assert any("WHERE" in s and "LIMIT" in s and "OFFSET" in s for s in sql)
    last = records(web, page="999999999999999999999999999")
    assert last["page"] == 3 and len(last["rows"]) == 3 and not last["next_url"]
    empty = records(web, q="不存在")
    assert empty["empty_message"] == "沒有符合條件的提問"
    assert (empty["page"], empty["pages"], empty["total"]) == (1, 1, 0)


def test_delete_returns_to_history_filters_and_last_page_can_shrink(web):
    for n in range(21):
        add(web, f"{n:02}")
    view = records(web, q="椅子", status="answered", page="2")
    target = view["rows"][0]["id"]
    response = web.client.post(
        f"/qa/{target}/delete",
        data={"action": "delete", "back": view["url"]},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == view["url"]
    result = web.client.get(response.headers["location"])
    assert result.context["qa_history"]["total"] == 20
    assert result.context["qa_history"]["page"] == 1
    web.app.state.read_only = True
    assert web.client.get("/qa?q=椅子&page=2").status_code == 404


@pytest.mark.parametrize(
    "back", ["https://evil.test/qa", "//evil.test/qa", "/watch", "/qa/abc", "/qa?x=1\n"]
)
def test_delete_return_rejects_non_history_urls(back):
    assert return_url(back) == "/qa"
