from bs4 import BeautifulSoup
from starlette.requests import Request
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app.main import templates


def test_other_activity_methods_keep_parent_title_and_anchor():
    from test_overview import activity

    from app.home import notice_cards
    from app.overview import group_activities
    from app.periods import FIXED_NOW

    for count in (1, 2):
        methods = [
            activity(
                activity_title=f"玩法{i}",
                source_title="【派對樂園】",
                method_id=f"m{i}",
                method_title=f"玩法{i}",
                url=f"/activities/activity#m{i}",
            )
            for i in range(count)
        ]
        row = activity(
            activity_title="派對樂園",
            method_title="玩法0",
            url="/activities/activity#m0",
            overview_methods=[*methods],
        )
        cards = notice_cards(group_activities([row], status="進行中"), FIXED_NOW)
        soup = BeautifulSoup(
            templates.env.get_template("home_cards.html").render(home_cards=cards),
            "html.parser",
        )
        links = soup.select(".home-activity")
        assert len(soup.select(".home-notice > a, .home-activity-group")) == 1
        details = soup.select_one("details")
        assert bool(details) == (count > 1)
        if details:
            assert not details.has_attr("open")
            assert details.summary.text == f"{count} 個取得方法"
            assert links[0]["href"] == "/activities/activity"
            assert links[0].span.contents[0].strip() == "派對樂園"
            assert not links[0].select(".home-source")
            links = details.select("a")
        assert len(links) == count
        for i, link in enumerate(links):
            assert link["data-activity-id"] == methods[i]["activity_id"]
            if count == 1:
                assert link.select_one("span").contents[0].strip() == "派對樂園"
                assert link.select_one(".home-method").text == f"玩法{i}"
            else:
                assert link.span.text == f"玩法{i}"
            assert link.b.text == "時間待確認"
            assert link["href"].endswith(f"#m{i}")


def test_revision_date_labels():
    from app.home import date_label

    assert date_label(dict(state="進行中", participation={"permanent": True})) == "常駐"
    assert date_label(dict(state="時間待確認")) == "時間待確認"
    assert (
        date_label(
            dict(state="尚未開始", participation={"start": {"date": "2027-01-01"}})
        )
        == "01/01 開始"
    )
    assert (
        date_label(dict(state="已結束", participation={"end": {"date": "2026-01-01"}}))
        == "01/01 已結束"
    )


def test_home_grouping_keeps_method_order_dates_sources_and_named_cards():
    from copy import deepcopy

    from test_overview import activity

    from app.home import notice_cards
    from app.overview import group_activities
    from app.periods import FIXED_NOW

    methods = [
        activity(
            method_title=f"方法{i}",
            method_id=f"m{i}",
            url=f"/activities/activity#m{i}",
            participation={"end": {"date": day}},
            expiring_soon=True,
        )
        for i, day in enumerate(("2026-12-29", "2026-12-25"))
    ]
    single = activity("single", notice_id="single", participation={"permanent": True})
    named = [activity("a", notice_id="named"), activity("b", notice_id="named")]
    groups = group_activities([activity(overview_methods=methods), single, *named])
    before = deepcopy(next(g for g in groups["groups"] if g["notice_id"] == "named"))
    cards = notice_cards(groups, FIXED_NOW)
    other = cards[-1]
    parent = other["children"][0]
    assert parent["date_label"] == "12/25"
    assert parent["remaining_days"] == parent["methods"][0]["remaining_days"]
    assert [r["method_id"] for r in parent["methods"]] == ["m1", "m0"]
    soup = BeautifulSoup(
        templates.env.get_template("home_cards.html").render(home_cards=cards),
        "html.parser",
    )
    links = soup.select("details a")
    assert [(a.span.text.split("剩")[0], a.b.text, a["href"]) for a in links] == [
        ("方法1", "12/25", "/activities/activity#m1"),
        ("方法0", "12/29", "/activities/activity#m0"),
    ]
    assert soup.select_one(".home-activity-group .home-source").text == "官方公告"
    single_link = soup.select_one("a[data-activity-id=single]")
    assert single_link.span.contents[0] == "single"
    assert single_link.b.text == "常駐" and single_link["href"] == "/activities/single"
    named_card = cards[0]
    assert [r["activity_id"] for r in named_card["children"]] == ["a", "b"]
    assert [r["url"] for r in named_card["children"]] == [
        "/activities/a",
        "/activities/b",
    ]
    assert before["title"] == named_card["title"]
    for actual, expected in zip(
        named_card["children"], before["children"], strict=True
    ):
        assert all(actual[key] == value for key, value in expected.items())
    assert not soup.select_one(".home-notice").select("details")


def test_revision_compact_search_and_sunday():
    request = Request(
        {"type": "http", "path": "/", "query_string": b"status=test", "headers": []}
    )
    html = templates.env.get_template("index.html").render(
        request=request,
        query="椅子",
        status="已結束",
        reward_types=[],
        statuses=[],
        configured=False,
        week=[
            dict(
                date="2026-12-27",
                number=27,
                weekday="日",
                today=False,
                events=[dict(kind="sunday", title="星期天楓之谷")],
            )
        ],
    )
    soup = BeautifulSoup(html, "html.parser")
    assert not soup.select("select[name=status]")
    assert soup.select_one("input[type=hidden][name=status]")["value"] == "已結束"
    assert soup.select_one(".home-controls select[name=type]")
    assert "星期天楓之谷" in soup.select_one(".home-week").text


def test_revision_qa_single_fact():
    from test_overview import activity

    rows = [dict(activity(), facts=[{"text": "fact"}], sources=[], deadline=None)]
    soup = BeautifulSoup(
        templates.env.get_template("qa_cards.html").module.cards(
            [dict(title="可以取得", cards=rows)]
        ),
        "html.parser",
    )
    assert not soup.select(".qa-card-period, .qa-facts li")
    assert "進行中" not in soup.text


def test_admin_current_location():
    for path in ("/discover", "/terms", "/rewards/classes", "/stats/models"):
        request = Request({"type": "http", "path": path, "headers": []})
        soup = BeautifulSoup(
            templates.env.get_template("base.html").render(request=request),
            "html.parser",
        )
        for menu in soup.select(".admin-menu"):
            assert menu.select_one("summary[aria-current=page]")
            assert menu.select_one("a[aria-current=page]")["href"] == path


def test_revision_other_last_and_source_deduplication():
    from test_overview import activity

    from app.home import notice_cards
    from app.overview import group_activities
    from app.periods import FIXED_NOW

    rows = [activity("single", notice_id="single"), activity("a"), activity("b")]
    cards = notice_cards(group_activities(rows), FIXED_NOW)
    assert cards[-1]["title"] == "其他活動"
    rows = [activity("single", activity_title="【官方公告】 ")]
    card = notice_cards(group_activities(rows), FIXED_NOW)[0]
    assert not card["children"][0]["show_source"]


def test_revision_qa_permanent_and_exception_states():
    from test_overview import activity

    rows = [
        dict(
            activity(str(i), state=state, participation={"permanent": i == 0}),
            facts=[{"text": "fact"}],
            sources=[],
            deadline=None,
        )
        for i, state in enumerate(("進行中", "已結束", "尚未開始", "仍可領獎"))
    ]
    soup = BeautifulSoup(
        templates.env.get_template("qa_cards.html").module.cards(
            [dict(title="回答", cards=rows)]
        ),
        "html.parser",
    )
    assert "常駐" in soup.text
    assert [e.text for e in soup.select(".state-badge")] == [
        "已結束",
        "尚未開始",
        "仍可領獎",
    ]


def test_home_status_default():
    from app.home import default_status

    assert default_status({}, "") == "進行中"
    assert default_status({}, "  ") == "進行中"
    assert default_status({}, "椅子") == ""
    for value in ("", "已結束", "invalid"):
        assert default_status({"status": value}, "") == value


def test_week_uses_calendar_days():
    from datetime import datetime

    from app.home import week_days
    from app.periods import TAIPEI

    calls = []

    def load(month):
        calls.append(month)
        return {
            "days": {"2026-12-31": [{"kind": "reset"}], "2027-01-01": [{"kind": "end"}]}
        }

    days = week_days(load, datetime(2027, 1, 1, tzinfo=TAIPEI))
    assert [d["date"] for d in days] == [
        "2026-12-28",
        "2026-12-29",
        "2026-12-30",
        "2026-12-31",
        "2027-01-01",
        "2027-01-02",
        "2027-01-03",
    ]
    assert days[3]["events"] == [{"kind": "reset"}]
    assert days[4]["events"] == [{"kind": "end"}]
    assert calls == ["2026-12", "2027-01"]


def test_status_counts_reuse_reads_and_preserve_results(imported):
    from app.periods import FIXED_NOW
    from app.search import search_catalog
    from app.search_terms import STATUSES

    conn, *_ = imported
    from app.term_store import load_terms

    terms = load_terms(conn)

    class Reads:
        def __getattr__(self, name):
            return getattr(conn, name)

        def __init__(self):
            self.calls = 0

        def execute(self, *args, **kwargs):
            self.calls += 1
            return conn.execute(*args, **kwargs)

    for query, watched in (("", False), ("椅子", False), ("", True)):
        plain = Reads()
        expected = search_catalog(
            plain, query, now=FIXED_NOW, for_display=True, watched=watched, terms=terms
        )
        counted = Reads()
        counts = {}
        actual = search_catalog(
            counted,
            query,
            now=FIXED_NOW,
            for_display=True,
            watched=watched,
            status_counts=counts,
            terms=terms,
        )
        assert actual == expected
        assert counted.calls == plain.calls
        assert counts[""] == len(expected)
        covered = set()
        for status in STATUSES:
            rows = search_catalog(
                conn, query, status, now=FIXED_NOW, for_display=True, watched=watched
            )
            assert counts[status] == len(rows)
            covered.update(r["activity_id"] for r in rows)
        assert {r["activity_id"] for r in expected} <= covered


def test_single_notice_uses_filtered_activity_count():
    from test_overview import activity

    from app.home import notice_cards
    from app.overview import group_activities
    from app.periods import FIXED_NOW

    row = activity(
        overview_methods=[activity(method_id="m1"), activity(method_id="m2")]
    )
    cards = notice_cards(group_activities([row], status="進行中"), FIXED_NOW)
    assert len(cards) == 1 and cards[0]["title"] == "其他活動"
    assert all(r["source_title"] == "官方公告" for r in cards[0]["children"])


def test_qa_header_keeps_order_facts_and_sources():
    from test_overview import activity

    cards = [
        dict(
            activity(str(i)),
            facts=[{"text": "fact" + str(i)}],
            sources=[],
            deadline={"date": "2026-12-25", "label": "截止日"},
        )
        for i in range(3)
    ]
    html = templates.env.get_template("qa_cards.html").module.cards(
        [{"title": "回答", "cards": cards}]
    )
    soup = BeautifulSoup(html, "html.parser")
    assert [c["data-activity-id"] for c in soup.select("article")] == ["0", "1", "2"]
    assert len(soup.select(".qa-card-heading .qa-deadline")) == 3
    assert [p.text for p in soup.select(".qa-facts p")] == ["fact0", "fact1", "fact2"]
    from pathlib import Path

    from app.periods import FIXED_NOW

    question = dict(
        id="preview",
        question="活動獎勵？",
        now=FIXED_NOW,
        status="done",
        include_all=False,
        answer={},
        refused=False,
        incomplete=False,
    )
    view = dict(
        fact_sections=[{"title": "回答", "cards": cards}],
        table_rows_available=False,
        invalid_fact_count=0,
    )
    request = Request({"type": "http", "path": "/qa/preview", "headers": []})
    output = Path(".scratch/python-rewrite/75-screens/stage2")
    output.mkdir(parents=True, exist_ok=True)
    (output / "qa.html").write_text(
        templates.env.get_template("qa_answer.html").render(
            request=request, question=question, view=view, qa_labels={"done": "已完成"}
        ),
        encoding="utf-8",
    )


def test_remaining_days_uses_existing_expiry_flag():
    from datetime import timedelta

    from test_overview import activity

    from app.home import notice_cards
    from app.overview import group_activities
    from app.periods import FIXED_NOW, TAIPEI

    end = (FIXED_NOW.astimezone(TAIPEI).date() + timedelta(days=2)).isoformat()
    rows = [
        activity(str(i), participation={"end": {"date": end}}, expiring_soon=flag)
        for i, flag in enumerate((True, False))
    ]
    cards = notice_cards(group_activities(rows, status="進行中"), FIXED_NOW)
    assert [r["remaining_days"] for c in cards for r in c["children"]] == [2, None]


def test_home_links_counts_partial_and_export(imported, settings):
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from fastapi.testclient import TestClient

    from app.main import create_app, search_connection
    from app.periods import FIXED_NOW

    conn, *_ = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    client = TestClient(app)  # Deliberately do not enter lifespan.
    output = Path(".scratch/python-rewrite/75-screens/stage2")
    output.mkdir(parents=True, exist_ok=True)
    for query in ("", "?q=椅子&type=&watched=1&limit=2"):
        response = client.get("/" + query)
        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")
        assert soup.select_one('form[data-partial=".home-page"][data-loading="filter"]')
        assert (
            response.text
            == client.get("/" + query, headers={"Sec-Fetch-Dest": "empty"}).text
        )
        for link in soup.select(".home-filters a"):
            params = parse_qs(urlsplit(link["href"]).query, keep_blank_values=True)
            assert "limit" not in params
            if query:
                assert params["q"] == ["椅子"] and params["watched"] == ["1"]
            target = client.get(link["href"])
            assert target.status_code == 200
            expected = int(link.text.split()[-1])
            assert len(target.context["results"]) == expected
            if not query and expected:
                assert BeautifulSoup(target.text, "html.parser").select(".home-notice")
        if not query:
            (output / "home.html").write_text(response.text, encoding="utf-8")
