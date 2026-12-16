import json
from collections import Counter
from copy import deepcopy
from datetime import UTC, date, datetime

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app.main import create_app, search_connection, templates
from app.node_backup.catalog import load_catalog
from app.notice_periods import with_announcement
from app.overview import (
    STATE_PRIORITY,
    activity_deadline,
    deadline_text,
    group_activities,
    group_state,
    present_overview,
    reward_context,
    should_group,
)
from app.periods import (
    FIXED_NOW,
    TAIPEI,
    activity_state,
    database_timelines,
    expiring_soon,
)
from app.search import search_catalog
from app.search_terms import REWARD_TYPES, STATUSES

CURRENT_NOW = datetime.now(UTC)
RECENT_NOW = datetime(2026, 6, 30, 16, 5, tzinfo=UTC)  # July 1 in Taipei.


def activity(aid="activity", **values):
    row = {
        "kind": "activity",
        "activity_id": aid,
        "notice_id": "notice",
        "catalog_order": 0,
        "activity_title": aid,
        "method_title": None,
        "method_count": 1,
        "reward": None,
        "url": "/activities/" + aid,
        "state": "進行中",
        "expiring_soon": False,
        "needs_reanalysis": False,
        "participation": {},
        "claim": {},
        "participation_text": "公告未載明",
        "claim_text": "公告未載明",
        "end_date": None,
        "availability": None,
        "source_title": "官方公告",
    }
    return {**row, **values}


def render(rows, query="", reward_type="", status="", now=None):
    return BeautifulSoup(
        templates.get_template("index.html").render(
            results=rows,
            query=query,
            status=status,
            type=reward_type,
            statuses=STATUSES,
            reward_types=REWARD_TYPES,
            configured=True,
            reward_context=reward_context,
            overview=present_overview(rows, query, reward_type, status=status, now=now),
        ),
        "html.parser",
    )


@pytest.mark.parametrize(
    "query,reward_type,expected",
    [
        ("", "", True),
        (" \ufeff　", "", True),
        ("", "invalid", True),
        ("椅子", "", False),
        ("", REWARD_TYPES[0], False),
    ],
)
def test_grouping_depends_only_on_query_and_valid_reward_type(
    query, reward_type, expected
):
    assert should_group(query, reward_type) is expected


def test_group_state_has_the_maintainer_priority():
    for index, state in enumerate(STATE_PRIORITY):
        assert (
            group_state(
                [
                    activity(str(i), state=s)
                    for i, s in enumerate(reversed(STATE_PRIORITY[index:]))
                ]
            )
            == state
        )


@pytest.mark.parametrize(
    "category,reward_type,expected",
    [("椅子", "其他", "活動 · 椅子"), ("", "其他", "活動 · 其他"), ("  ", "", "活動")],
)
def test_reward_context_omits_blank_categories_and_extra_separators(
    category, reward_type, expected
):
    row = activity(
        activity_title="活動", reward={"category": category, "type": reward_type}
    )
    before = deepcopy(row)
    assert reward_context(row) == expected
    assert row == before
    assert reward_context({**row, "activity_title": ""}) == expected.removeprefix(
        "活動 · "
    ).removeprefix("活動")


def test_flat_card_is_one_keyboard_link_and_escapes_text():
    row = activity(
        activity_title="<script>活動</script>",
        source_title="<b>公告</b>",
        availability="participation",
    )
    page = render([row], query="活動")
    link = page.select_one("a.result-card")
    assert link["href"] == row["url"] and link.select_one("article")
    assert link["aria-labelledby"] == link.h2["id"]
    assert link.h2.text == row["activity_title"]
    assert not link.select("a, button, script, b")
    assert "查看活動" not in link.text and "依活動期間顯示" not in link.text
    assert link.select_one(".source").text == "來源 · <b>公告</b>"


def grouped(rows, status=""):
    return group_activities(rows, lambda r: r.get("test_deadline"), status=status)


def point(day):
    return {"date": day, "exact": None}


def test_group_deadlines_ignore_ended_children_until_every_child_has_ended():
    rows = [
        activity(
            "old", state="已結束", test_deadline=point("2026-01-01"), catalog_order=0
        ),
        activity(
            "active",
            test_deadline=point("2026-02-02"),
            catalog_order=2,
            expiring_soon=True,
        ),
        activity(
            "future",
            state="尚未開始",
            test_deadline=point("2026-03-03"),
            catalog_order=1,
        ),
    ]
    before = deepcopy(rows)
    group = grouped(rows)["groups"][0]
    assert group["state"] == "進行中" and group["expiring_soon"]
    assert group["deadline"] == point("2026-02-02")
    assert [r["activity_id"] for r in group["children"]] == ["future", "active"]
    assert [r["show_state"] for r in group["children"]] == [True, False]
    assert rows == before
    for row in rows:
        row["state"] = "已結束"
    assert grouped(rows)["groups"][0]["deadline"] == point("2026-03-03")
    for row in rows:
        row["test_deadline"] = None
    assert grouped(rows)["groups"][0]["deadline"] is None


def test_groups_sort_by_state_deadline_recent_end_missing_date_and_catalog_order():
    rows = [
        activity("missing", notice_id="missing", catalog_order=0),
        activity(
            "late", notice_id="late", catalog_order=0, test_deadline=point("2026-02-02")
        ),
        activity(
            "near-second",
            notice_id="near-second",
            catalog_order=2,
            test_deadline=point("2026-01-01"),
        ),
        activity(
            "near-first",
            notice_id="near-first",
            catalog_order=1,
            test_deadline=point("2026-01-01"),
        ),
        activity(
            "claim",
            notice_id="claim",
            state="仍可領獎",
            test_deadline=point("2025-01-01"),
        ),
        activity(
            "ended-old",
            notice_id="ended-old",
            state="已結束",
            test_deadline=point("2025-01-01"),
        ),
        activity(
            "ended-new",
            notice_id="ended-new",
            state="已結束",
            test_deadline=point("2025-02-01"),
        ),
        activity("ended-missing", notice_id="ended-missing", state="已結束"),
    ]
    assert [g["notice_id"] for g in grouped(rows)["groups"]] == [
        "claim",
        "near-first",
        "near-second",
        "late",
        "missing",
        "ended-new",
        "ended-old",
        "ended-missing",
    ]


def test_notice_ids_are_the_group_identity_and_visible_singletons_are_rows():
    rows = [
        activity("one", notice_id="one"),
        activity("two", notice_id="two"),
        activity("three", notice_id="two"),
    ]
    result = grouped(rows)
    assert len(result["groups"]) == 2
    assert [g["single"] for g in result["groups"]] == [True, False]
    assert [g["title"] for g in result["groups"]] == ["官方公告", "官方公告"]


def test_overview_links_and_expired_collapse_preserve_every_activity():
    rows = [
        activity("single", notice_id="single", activity_title="<script>單一</script>"),
        activity("a", notice_id="group", source_title="<b>公告</b>", catalog_order=1),
        activity("b", notice_id="group", state="尚未開始", catalog_order=2),
        activity("old-a", notice_id="old", state="已結束", catalog_order=3),
        activity("old-b", notice_id="old", state="已結束", catalog_order=4),
    ]

    def page(status=""):
        return BeautifulSoup(
            templates.get_template("overview.html").render(
                overview=grouped(rows, status)
            ),
            "html.parser",
        )

    html = page()
    assert (
        len(html.select(".overview-single")) == 1
        and len(html.select(".overview-group")) == 2
    )
    assert html.select_one(".ended-overview > summary").text == "已結束的活動（2）"
    assert not html.select_one(".ended-overview").has_attr("open")
    assert not page("已結束").select(".ended-overview")
    assert not html.select("script, b")
    assert "來源" not in html.text and "查看活動" not in html.text
    assert {a["data-activity-id"] for a in html.select("a.activity-row")} == {
        r["activity_id"] for r in rows
    }
    for link in html.select("a.activity-row"):
        assert link["href"] == "/activities/" + link["data-activity-id"]
        assert link["aria-labelledby"] == link.select_one(".activity-name")["id"]
    group = html.select_one('[data-notice-id="group"]')
    assert not group.select_one('[data-activity-id="a"]').select(".state-badge")
    assert group.select_one('[data-activity-id="b"] .state-badge').text == "尚未開始"


def test_deadline_display_preserves_known_precision():
    assert deadline_text(None) == ""
    assert deadline_text(point("2026-01-01")) == "2026/01/01"
    assert (
        deadline_text({"date": "2026-01-01", "exact": 1767229200000})
        == "2026/01/01 09:00"
    )


@pytest.mark.parametrize(
    "state,day,label",
    [
        ("進行中", "2026-01-01", "截止日"),
        ("尚未開始", "2026-01-01", "截止日"),
        ("仍可領獎", "2026-02-02", "領獎至"),
        ("尚未開領", "2026-02-02", "領獎至"),
        ("已結束", "2026-02-02", "結束於"),
        ("時間待確認", None, None),
    ],
)
def test_deadline_policy_matches_maintainer_clarification(state, day, label):
    row = activity(
        state=state,
        participation={"end": point("2026-01-01")},
        claim={"end": point("2026-02-02")},
        end_date="2026-01-01",
    )
    before = deepcopy(row)
    chosen = activity_deadline(row)
    assert chosen == ({"date": day, "exact": None, "label": label} if day else None)
    assert row == before


def test_missing_deadline_never_borrows_an_unrelated_period():
    for state in ("進行中", "尚未開始"):
        assert (
            activity_deadline(activity(state=state, claim={"end": point("2026-02-02")}))
            is None
        )
    for state in ("仍可領獎", "尚未開領"):
        assert (
            activity_deadline(
                activity(state=state, participation={"end": point("2026-02-02")})
            )
            is None
        )
    assert activity_deadline(activity(state="已結束")) is None
    ended = activity(
        state="已結束",
        participation={"end": point("2026-03-03")},
        claim={"end": point("2026-02-02")},
    )
    assert activity_deadline(ended)["date"] == "2026-03-03"
    assert activity_deadline({**ended, "claim": {}})["date"] == "2026-03-03"


def test_group_deadline_label_follows_selected_child_deadline():
    rows = [
        activity("active", participation={"end": point("2026-03-03")}),
        activity("claim", state="仍可領獎", claim={"end": point("2026-02-02")}),
    ]
    result = present_overview(rows)
    group = result["groups"][0]
    assert group["state"] == "進行中" and group["deadline_label"] == "領獎至"
    assert group["deadline_text"] == "2026/02/02"
    html = render(rows)
    assert html.select_one(".overview-heading .deadline").text == "領獎至 · 2026/02/02"
    assert (
        html.select_one('[data-activity-id="claim"] .deadline').text
        == "領獎至 · 2026/02/02"
    )


@pytest.mark.parametrize(
    "query,kind,grouped",
    [
        ("", "", True),
        ("　\ufeff ", "", True),
        ("活動", "", False),
        ("", REWARD_TYPES[0], False),
    ],
)
def test_root_template_groups_only_overview_requests(query, kind, grouped):
    page = render([activity()], query, kind)
    assert bool(page.select(".activity-overview")) is grouped
    assert bool(page.select(".result-card")) is not grouped


@pytest.mark.database
def test_frozen_overview_sets_order_deadlines_html_and_statistics(
    imported, settings, record_property
):
    connection, *_ = imported
    reports = []
    catalog = {item["id"]: item for item in load_catalog(imported[1])}
    for clock in (FIXED_NOW, CURRENT_NOW):
        rows = search_catalog(connection, now=clock, for_display=True)
        timelines = database_timelines(connection, require_search=True)
        assert sum(len(row["overview_methods"]) for row in rows) == 207
        for row in rows:
            assert [m["method_id"] for m in row["overview_methods"]] == [
                m["id"]
                for m in catalog[row["activity_id"]]["methods"]
                if m["kind"] == "method"
            ]
            for method in row["overview_methods"]:
                dates = with_announcement(
                    timelines[(row["activity_id"], method["method_id"])],
                    row["announcement_period"],
                )
                assert method["state"] == activity_state(dates, clock)
                assert method["expiring_soon"] == expiring_soon(
                    dates, method["state"], clock
                )
                assert method["participation"] == dates["participation"]
                assert method["claim"] == dates["claim"]
        overview = present_overview(rows)
        groups = overview["groups"]
        previous = {
            g["notice_id"]: g
            for g in present_overview(
                [
                    {k: v for k, v in row.items() if k != "overview_methods"}
                    for row in rows
                ]
            )["groups"]
        }
        assert len(rows) == 75 and len(groups) == 23
        assert (
            sum(
                g["activity_count"]
                + (0 if g["method_group"] else len(g["ended_children"]))
                for g in groups
            )
            == 75
        )
        reports.append(
            {
                "now_utc": clock.isoformat(),
                "now_taipei": clock.astimezone(TAIPEI).isoformat(),
                "notice_groups": len(groups),
                "multi_activity_groups": sum(g["activity_count"] > 1 for g in groups),
                "method_groups": sum(g["method_group"] for g in groups),
                "method_children": sum(
                    len(g["children"]) for g in groups if g["method_group"]
                ),
                "single_rows": sum(g["single"] for g in groups),
                "all_notice_states": dict(Counter(g["state"] for g in groups)),
                "multi_group_states": dict(
                    Counter(g["state"] for g in groups if not g["single"])
                ),
                "single_row_states": dict(
                    Counter(g["state"] for g in groups if g["single"])
                ),
                "ended_activity_count": overview["ended_count"],
                "recent_ended_activity_count": present_overview(rows, now=clock)[
                    "ended_count"
                ],
                "recent_visible_activity_count": sum(
                    g["activity_count"]
                    for g in present_overview(rows, now=clock)["groups"]
                ),
                "has_older_ended": present_overview(rows, now=clock)["older_ended"],
                "changed_group_states": [
                    {
                        "notice_id": g["notice_id"],
                        "title": g["title"],
                        "before": previous[g["notice_id"]]["state"],
                        "after": g["state"],
                    }
                    for g in groups
                    if g["state"] != previous[g["notice_id"]]["state"]
                ],
            }
        )
        app = create_app(settings, clock=lambda clock=clock: clock)
        app.dependency_overrides[search_connection] = lambda: connection
        with TestClient(app) as client:
            for status in ("", *STATUSES):
                params = {"status": status}
                expected = search_catalog(
                    connection, status=status, now=clock, for_display=True
                )
                view = present_overview(expected, status=status, now=clock)
                if status:
                    assert all(row["state"] == status for row in expected)
                html = BeautifulSoup(client.get("/", params=params).text, "html.parser")
                links = html.select("a.activity-row")
                if view is None:
                    # Status-only results can include methods, which use the
                    # existing result cards rather than the activity overview.
                    assert status and any(r["kind"] == "method" for r in expected)
                    assert not links
                    assert [a["href"] for a in html.select("a.result-card")] == [
                        r["url"] for r in expected
                    ]
                    continue
                assert {a["data-activity-id"] for a in links} == {
                    r["activity_id"]
                    for g in view["groups"]
                    for r in [*g["children"], *g["ended_children"]]
                }
                assert len(links) == sum(
                    len(g["children"]) + len(g["ended_children"])
                    for g in view["groups"]
                )
                if status == "已結束":
                    assert not html.select(".ended-overview")
                for g in view["groups"]:
                    if status and not g["method_group"]:
                        assert g["state"] == status
                    assert g["state"] == group_state(g["children"])
                    container = html.select_one(
                        '[data-notice-id="' + g["notice_id"] + '"]'
                    )
                    if not g["single"]:
                        assert container.select_one(
                            ".overview-meta .state-badge"
                        ).text.strip() == (
                            ("即將到期 · " if g["expiring_soon"] else "") + g["state"]
                        )
                    assert [
                        a["data-activity-id"] for a in container.select(".activity-row")
                    ] == [
                        r["activity_id"] for r in [*g["children"], *g["ended_children"]]
                    ]
                    assert [a["href"] for a in container.select(".activity-row")] == [
                        r["url"] for r in [*g["children"], *g["ended_children"]]
                    ]
                    for child in g["children"]:
                        link = container.select_one(
                            '[aria-labelledby="overview-title-'
                            + child["item_id"]
                            + '"]'
                        )
                        cutoff = activity_deadline(child)
                        assert bool(link.select(".state-badge")) == (
                            g["single"] or child["show_state"]
                        )
                        badge = link.select_one(".state-badge")
                        if badge:
                            assert (
                                badge.text.strip()
                                == ("即將到期 · " if child["expiring_soon"] else "")
                                + child["state"]
                            )
                        assert (
                            link.select_one(".deadline").text if cutoff else ""
                        ) == (
                            (cutoff["label"] + " · " + deadline_text(cutoff))
                            if cutoff
                            else ""
                        )
    record_property("overview_statistics", json.dumps(reports, ensure_ascii=False))


@pytest.mark.database
def test_html_metadata_does_not_change_api_results_or_select_count(
    imported, settings, monkeypatch
):
    from app import corrections
    from app.node_backup.backup import Backup

    connection, *_ = imported

    def forbidden(*args, **kwargs):
        pytest.fail("Overview must not read a backup or write corrections")

    monkeypatch.setattr(Backup, "read", forbidden)
    monkeypatch.setattr(corrections, "append_version", forbidden)
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        with TestClient(app) as client:
            for query, status, kind in [
                ("", "", ""),
                ("", "已結束", ""),
                ("", "時間待確認", ""),
                ("椅子", "", ""),
                ("", "", REWARD_TYPES[0]),
            ]:
                plain = search_catalog(connection, query, status, kind, now=FIXED_NOW)
                display = search_catalog(
                    connection, query, status, kind, now=FIXED_NOW, for_display=True
                )
                assert [
                    {
                        k: v
                        for k, v in r.items()
                        if k
                        not in (
                            "notice_id",
                            "catalog_order",
                            "overview_methods",
                            "watch",
                        )
                    }
                    for r in display
                ] == plain
                assert all("notice_id" in r and "catalog_order" in r for r in display)
                statements.clear()
                api = client.get(
                    "/api/search", params={"q": query, "status": status, "type": kind}
                )
                assert api.json()["results"] == plain
                assert len(statements) == 14  # Terminology, class and slot snapshots.
                statements.clear()
                html = client.get(
                    "/", params={"q": query, "status": status, "type": kind}
                )
                assert html.status_code == 200 and len(statements) == 16
                assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


def test_method_children_aggregate_header_and_keep_method_order_states_deadlines():
    methods = [
        activity(
            "one",
            method_id="second",
            activity_title="方法二",
            state="已結束",
            participation={"end": point("2026-01-01")},
            url="/activities/one#second",
        ),
        activity(
            "one",
            method_id="first",
            activity_title="方法一",
            state="仍可領獎",
            claim={"end": point("2026-02-02")},
            expiring_soon=True,
            url="/activities/one#first",
        ),
    ]
    row = activity(
        "one",
        state="尚未開始",
        source_title="公告標題",
        participation={"end": point("2026-03-03")},
        overview_methods=methods,
    )
    before = deepcopy(row)
    view = present_overview([row], status="尚未開始")
    group = view["groups"][0]
    assert group["method_group"] and not group["single"]
    assert group["state"] == "仍可領獎" and group["expiring_soon"]
    assert group["deadline_text"] == "2026/02/02"
    assert view["ended_count"] == 0
    page = render([row], status="尚未開始")
    assert page.select_one('p[role="status"]').text == "共 1 個活動。"
    assert "共 2 項" in page.select_one(".overview-heading").text
    assert page.select_one(".overview-heading h2").text == "公告標題"
    links = page.select(".activity-row")
    assert [a["href"] for a in links] == [m["url"] for m in methods]
    assert [a["data-method-id"] for a in links] == ["second", "first"]
    assert [a.select_one(".deadline").text for a in links] == [
        "結束於 · 2026/01/01",
        "領獎至 · 2026/02/02",
    ]
    assert links[0].select_one(".state-badge").text.strip() == "已結束"
    assert not links[1].select(".state-badge")
    assert len({a["aria-labelledby"] for a in links}) == 2
    assert row == before
    single = render([{**row, "overview_methods": methods[:1]}])
    assert single.select_one(".overview-single") and not single.select(
        "[data-method-id]"
    )
    assert present_overview([{**row, "state": "已結束"}])["ended_count"] == 0
    ended = present_overview(
        [{**row, "overview_methods": [{**m, "state": "已結束"} for m in methods]}]
    )
    assert ended["ended_count"] == 1


@pytest.mark.parametrize(
    "states",
    [
        ("進行中", "已結束"),
        ("進行中", "仍可領獎"),
        ("仍可領獎", "尚未開始"),
        ("尚未開領", "尚未開始"),
        ("尚未開始", "時間待確認"),
        ("時間待確認", "已結束"),
        ("已結束", "已結束"),
    ],
)
@pytest.mark.parametrize("missing_dates", [False, True])
def test_method_groups_use_the_same_aggregation_and_sorting_as_activity_groups(
    states, missing_dates
):
    methods = [
        activity(
            str(i),
            state=state,
            method_id=str(i),
            expiring_soon=(state == "仍可領獎"),
            participation={} if missing_dates else {"end": point(f"2026-0{i + 1}-01")},
            claim={} if missing_dates else {"end": point(f"2026-0{i + 2}-01")},
        )
        for i, state in enumerate(states)
    ]
    general = present_overview(methods)["groups"][0]
    parent = activity(
        "parent", notice_id="methods", state="時間待確認", overview_methods=methods
    )
    method_group = present_overview([parent])["groups"][0]
    for field in (
        "state",
        "expiring_soon",
        "deadline",
        "deadline_label",
        "deadline_text",
    ):
        assert method_group[field] == general[field]
    nearby = activity(
        "near",
        notice_id="near",
        state="進行中",
        participation={"end": point("2025-12-01")},
    )
    faraway = activity("far", notice_id="far", state="時間待確認", catalog_order=99)
    view = present_overview([faraway, parent, nearby])
    assert [g["notice_id"] for g in view["groups"]] == (
        ["near", "far", "methods"]
        if states == ("已結束", "已結束")
        else ["near", "methods", "far"]
    )
    if states == ("已結束", "已結束"):
        assert view["ended_count"] == 1 and view["ended"][0]["notice_id"] == "methods"


def test_group_heading_centers_title_above_wrapping_metadata():
    title = '<script>"很長的公告名稱&</script>' * 20
    methods = [activity("parent", method_id=str(i)) for i in range(2)]
    page = render(
        [
            activity("a", source_title=title),
            activity("b"),
            activity(
                "parent",
                notice_id="methods",
                source_title=title,
                overview_methods=methods,
            ),
        ]
    )
    for heading in page.select(".overview-heading"):
        assert [tag.name for tag in heading.find_all(recursive=False)] == ["h2", "div"]
        assert heading.h2.text == title
        assert heading.select_one(".overview-meta .state-badge")
        assert "共 2" in heading.select_one(".overview-meta").text
        assert not heading.select("script")
    assert len(page.select(".overview-heading")) == 2
    assert ".overview-heading { display: grid;" in page.style.text
    assert "text-align: center; min-width: 0;" in page.style.text
    assert ".overview-meta { display: flex; justify-content: center;" in page.style.text
    assert "align-items: center; flex-wrap: wrap;" in page.style.text


def ended_row(aid, day=None, **values):
    return activity(
        aid, state="已結束", participation={"end": point(day)} if day else {}, **values
    )


def test_recent_ended_filters_mixed_children_then_reaggregates_and_counts():
    rows = [
        ended_row("old", "2026-05-31", catalog_order=0),
        ended_row("boundary", "2026-06-01", catalog_order=1),
        ended_row("today", "2026-07-01", catalog_order=2),
        ended_row("missing", catalog_order=3),
    ]
    before = deepcopy(rows)
    view = present_overview(rows, now=RECENT_NOW)
    assert len(view["groups"]) == 1 and view["older_ended"]
    group = view["groups"][0]
    assert [r["activity_id"] for r in group["children"]] == ["boundary", "today"]
    assert group["activity_count"] == view["ended_count"] == 2
    assert group["catalog_order"] == 1 and group["deadline_text"] == "2026/07/01"
    assert group["deadline_label"] == "結束於" and group["state"] == "已結束"
    page = render(rows, now=RECENT_NOW)
    assert page.select_one(".ended-overview > summary").text == "已結束的活動（2）"
    assert "共 2 個活動" in page.select_one(".overview-heading").text
    assert (
        page.select_one(".older-ended").text
        == "更早結束的活動，請用搜尋或篩選「已結束」"
    )
    assert page.select_one(".older-ended a")["href"] == "/?status=已結束"
    assert rows == before


@pytest.mark.parametrize(
    "rows",
    [
        [ended_row("old", "2026-05-31"), ended_row("missing")],
        [ended_row("missing", notice_id="single")],
    ],
)
def test_all_excluded_groups_and_missing_dates_only_leave_the_older_hint(rows):
    view = present_overview(rows, now=RECENT_NOW)
    assert view["groups"] == [] and view["ended_count"] == 0 and view["older_ended"]
    page = render(rows, now=RECENT_NOW)
    assert not page.select(".activity-row, .overview-group, .overview-single")
    assert page.select_one(".ended-overview > summary").text == "已結束的活動（0）"
    assert page.select_one(".older-ended a")
    all_ended = render(rows, status="已結束", now=RECENT_NOW)
    assert len(all_ended.select(".activity-row")) == len(rows)
    assert not all_ended.select(".ended-overview, .older-ended")


def test_method_recent_filter_uses_own_deadlines_and_still_counts_one_activity():
    methods = [
        ended_row(
            "parent", "2026-05-31", method_id="old", url="/activities/parent#old"
        ),
        ended_row(
            "parent", "2026-06-01", method_id="recent", url="/activities/parent#recent"
        ),
        ended_row("parent", method_id="missing", url="/activities/parent#missing"),
    ]
    row = activity("parent", state="時間待確認", overview_methods=methods)
    view = present_overview([row], now=RECENT_NOW)
    assert view["ended_count"] == 1
    group = view["groups"][0]
    assert group["method_group"] and not group["single"]
    assert [child["method_id"] for child in group["children"]] == ["recent"]
    assert group["state"] == "已結束" and group["deadline_text"] == "2026/06/01"
    page = render([row], now=RECENT_NOW)
    assert "共 1 項" in page.select_one(".overview-heading").text
    assert page.select_one(".activity-row")["href"] == "/activities/parent#recent"
    methods[1]["participation"] = {"end": point("2026-05-31")}
    assert present_overview([row], now=RECENT_NOW)["groups"] == []


def test_recent_filter_uses_taipei_days_exact_cutoffs_and_later_claim_deadline():
    exact = datetime(2026, 5, 31, 16, 1, tzinfo=UTC).timestamp() * 1000
    rows = [ended_row("exact", notice_id="exact")]
    rows[0]["participation"] = {"end": {"date": "2026-06-01", "exact": exact}}
    rows.append(
        ended_row(
            "claim", "2026-05-31", notice_id="claim", claim={"end": point("2026-06-02")}
        )
    )
    view = present_overview(rows, now=RECENT_NOW)
    assert view["ended_count"] == 2 and not view["older_ended"]
    assert [g["notice_id"] for g in view["groups"]] == ["claim", "exact"]
    assert view["groups"][0]["deadline_text"] == "2026/06/02"


def test_recent_filter_only_changes_the_unfiltered_overview_ended_section():
    rows = [ended_row("old", "2026-05-31"), activity("active")]
    page = render(rows, now=RECENT_NOW)
    assert len(page.select(".activity-row")) == 2 and not page.select(".older-ended")
    rows = rows[:1]
    for status in ("已結束", "時間待確認"):
        assert len(present_overview(rows, status=status, now=RECENT_NOW)["groups"]) == 1
    assert present_overview(rows, status="invalid", now=RECENT_NOW)["groups"] == []
    assert present_overview(rows, query="old", now=RECENT_NOW) is None
    assert len(render(rows, query="old", now=RECENT_NOW).select(".result-card")) == 1
    assert not present_overview([activity()], now=RECENT_NOW)["older_ended"]


def test_fixed_card_slots_preserve_empty_fields_full_text_and_escaping():
    text = '<script>"長文字&</script>' * 20
    rows = [
        activity("blank"),
        activity(
            "long",
            activity_title=text,
            source_title=text,
            reward={
                "name": text,
                "quantity": "2",
                "category": text,
                "type": "其他",
                "condition": text,
            },
            participation_text=text,
        ),
    ]
    page = render(rows, query="搜尋")
    cards = page.select(".result-card article")
    selectors = [
        ".card-title",
        ".reward-context",
        ".result-state",
        ".card-condition",
        ".source",
    ]
    for card in cards:
        assert len(card.select(":scope > *")) == 7
        for selector in selectors:
            slot = card.select_one(selector)
            assert "card-slot" in slot["class"]
            assert slot["title"] == slot.get_text().strip()
        assert not card.select("script, a, button")
    assert cards[0].select_one(".card-condition").text == ""
    assert cards[0].select_one(".reward-context").text == ""
    assert text in cards[1].h2["title"]
    css = page.style.text
    assert "grid-template-rows: 2rem 3.3rem 1.65rem 2rem 3.3rem 3.3rem 1.65rem" in css
    assert "height: 21.5rem" in css and "-webkit-line-clamp: 2" in css
    assert "minmax(min(100%, 20rem), 1fr)" in css


def legacy_expiring_soon(row, now):
    """Issue 13's prior rule, retained solely as a comparison oracle."""
    state = row["state"]
    if state not in ("進行中", "仍可領獎"):
        return False
    end = row["participation" if state == "進行中" else "claim"].get("end")
    if not end:
        return False
    if end.get("exact") is not None:
        return 0 <= end["exact"] / 1000 - now.timestamp() <= 7 * 24 * 60 * 60
    return (
        bool(end.get("date"))
        and 0
        <= (date.fromisoformat(end["date"]) - now.astimezone(TAIPEI).date()).days
        <= 7
    )


@pytest.mark.database
def test_new_expiry_only_changes_api_flags_and_reports_snapshot_counts(
    imported, settings, monkeypatch, record_property
):
    from app import search

    connection, *_ = imported
    reports = []
    for clock in (FIXED_NOW, CURRENT_NOW):
        app = create_app(settings, clock=lambda clock=clock: clock)
        app.dependency_overrides[search_connection] = lambda: connection
        changed = {"activity": {}, "method": {}, "reward": {}}
        reward_ids = set()
        display = search_catalog(connection, now=clock, for_display=True)
        for activity_row in display:
            for row in [activity_row, *activity_row["overview_methods"]]:
                if row["expiring_soon"] != legacy_expiring_soon(row, clock):
                    changed[row["kind"]][row["method_id"] or row["activity_id"]] = (
                        row["method_title"] or row["activity_title"]
                    )
        with TestClient(app) as client:
            for params in [
                {},
                *({"type": t} for t in REWARD_TYPES),
                {"q": "HEXA"},
                {"q": "露希妲"},
            ]:
                new = client.get("/api/search", params=params).json()
                with monkeypatch.context() as patch:
                    patch.setattr(
                        search,
                        "expiring_soon",
                        lambda periods, state, now: legacy_expiring_soon(
                            {**periods, "state": state}, now
                        ),
                    )
                    old = client.get("/api/search", params=params).json()
                assert new.keys() == old.keys()
                for current, previous in zip(
                    new["results"], old["results"], strict=True
                ):
                    if current["reward"]:
                        reward_ids.add(current["reward"]["id"])
                    if current["expiring_soon"] != previous["expiring_soon"]:
                        assert current["expiring_soon"] is True
                        key = (
                            current["reward"]["id"]
                            if current["reward"]
                            else current["method_id"] or current["activity_id"]
                        )
                        changed[current["kind"]][key] = (
                            current["reward"]["name"]
                            if current["reward"]
                            else current["method_title"] or current["activity_title"]
                        )
                    assert {
                        k: v for k, v in current.items() if k != "expiring_soon"
                    } == {k: v for k, v in previous.items() if k != "expiring_soon"}
                assert {k: v for k, v in new.items() if k != "results"} == {
                    k: v for k, v in old.items() if k != "results"
                }
        assert len(reward_ids) == 227
        reports.append(
            {
                "now_utc": clock.isoformat(),
                "now_taipei": clock.astimezone(TAIPEI).isoformat(),
                "changed_counts": {k: len(v) for k, v in changed.items()},
                "changed_rows": changed,
            }
        )
    record_property("expiry_statistics", json.dumps(reports, ensure_ascii=False))
