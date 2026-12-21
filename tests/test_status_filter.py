"""Status-only searches retain parent states and fall back to matching methods."""

import hashlib
import json

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_search import GOLDEN, case_periods, seed_search_case

from app import models as m
from app.main import create_app, search_connection
from app.periods import FIXED_NOW, database_state
from app.row_builder import append_periods
from app.search import search_catalog
from app.search_terms import STATUSES


def state_periods(state):
    if state == "時間待確認":
        return {kind: {} for kind in ("participation", "claim", "opening", "effect")}
    if state == "尚未開始":
        return case_periods(start="2026-11-01")
    if state == "進行中":
        return case_periods()
    periods = case_periods(start="2026-10-01", end="2026-10-20")
    if state in {"仍可領獎", "尚未開領"}:
        periods["claim"] = case_periods(
            start="2026-10-21" if state == "仍可領獎" else "2026-11-01"
        )["participation"]
    return periods


def set_parent_state(connection, aid, state):
    version = (
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == aid
            )
        )
        .mappings()
        .one()
    )
    connection.execute(
        m.periods.delete().where(
            (m.periods.c.activity_id == aid) & m.periods.c.method_id.is_(None)
        )
    )
    append_periods(
        lambda table, row: connection.execute(table.insert().values(row)),
        aid,
        version["snapshot_id"],
        version["id"],
        {},
        state_periods(state),
    )
    return version


@pytest.mark.database
@pytest.mark.parametrize("state", STATUSES)
def test_each_status_keeps_matching_parent_or_only_matching_children(imported, state):
    connection, *_ = imported
    same, _ = seed_search_case(
        connection, "same", "同狀態活動", "同狀態方法", state_periods(state), []
    )
    other = "已結束" if state != "已結束" else "進行中"
    aid, mid = seed_search_case(
        connection,
        "different",
        "不同狀態活動",
        "符合的方法",
        state_periods(state),
        [{"name": "範圍驗收獎勵", "type": "其他"}],
    )
    version = set_parent_state(connection, aid, other)
    sibling = mid + "-sibling"
    connection.execute(
        m.methods.insert().values(id=sibling, activity_id=aid, title="不符合的方法")
    )
    connection.execute(
        m.method_versions.insert().values(
            method_id=sibling,
            activity_id=aid,
            activity_version_id=version["id"],
            snapshot_id=version["snapshot_id"],
        )
    )
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(payload={**version["payload"], "method_ids": [mid, sibling]})
    )
    append_periods(
        lambda table, row: connection.execute(table.insert().values(row)),
        aid,
        version["snapshot_id"],
        version["id"],
        {},
        state_periods(other),
        sibling,
    )
    rows = search_catalog(connection, status=state, now=FIXED_NOW)
    assert [(r["kind"], r["method_id"]) for r in rows if r["activity_id"] == same] == [
        ("activity", None)
    ]
    assert [(r["kind"], r["method_id"]) for r in rows if r["activity_id"] == aid] == [
        ("method", mid)
    ]
    assert database_state(connection, aid, FIXED_NOW) == other
    assert database_state(connection, aid, FIXED_NOW, mid) == state
    # Combining any other filter retains the existing search modes.
    assert not [
        r
        for r in search_catalog(connection, "不同狀態活動", status=state, now=FIXED_NOW)
        if r["activity_id"] == aid
    ]
    typed = [
        r
        for r in search_catalog(
            connection, status=state, reward_type="其他", now=FIXED_NOW
        )
        if r["activity_id"] == aid
    ]
    assert [(r["kind"], r["method_id"]) for r in typed] == [("reward", mid)]
    connection.execute(
        m.watches.insert().values(
            id=aid,
            kind="activity",
            label="不同狀態活動",
            version="saved",
            seen_version="saved",
        )
    )
    assert not [
        r
        for r in search_catalog(connection, status=state, watched=True, now=FIXED_NOW)
        if r["activity_id"] == aid
    ]
    assert [
        r["kind"]
        for r in search_catalog(connection, now=FIXED_NOW)
        if r["activity_id"] == aid
    ] == ["activity"]


@pytest.mark.database
def test_fixed_claim_method_html_api_escaping_read_only_and_query_counts(
    imported, settings
):
    connection, *_ = imported
    statements = []

    def record(conn, cursor, statement, parameters, context, many):
        assert statement.lstrip().upper().startswith("SELECT")
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", record)
    try:
        rows = search_catalog(connection, status="仍可領獎", now=FIXED_NOW)
        assert len(statements) == 14  # Terminology, classification and slot snapshots.
    finally:
        sa.event.remove(connection, "before_cursor_execute", record)
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "method" and row["activity_title"] == "楓之谷學院"
    assert row["method_title"] == "戰鬥吧！傳說的回歸"
    title = '<script>alert("method")</script>社團博覽會'
    connection.execute(
        m.methods.update().where(m.methods.c.id == row["method_id"]).values(title=title)
    )
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        for read_only in (False, True):
            app.state.read_only = read_only
            statements.clear()
            sa.event.listen(connection, "before_cursor_execute", record)
            try:
                api = client.get("/api/search", params={"status": "仍可領獎"}).json()[
                    "results"
                ]
                assert len(statements) == 14
                statements.clear()
                response = client.get("/", params={"status": "仍可領獎"})
                # Home week projection adds five fixed calendar reads.
                assert len(statements) == (19 if read_only else 21)
            finally:
                sa.event.remove(connection, "before_cursor_execute", record)
            assert len(api) == 1 and api[0]["url"] == row["url"]
            html = BeautifulSoup(response.text, "html.parser")
            cards = html.select("a.home-activity")
            assert [c["href"] for c in cards] == [r["url"] for r in api]
            assert title in cards[0].get_text()
            assert not cards[0].select("script") and "&lt;script&gt;" in response.text
            assert "#" in cards[0]["href"]
            if read_only:
                assert not html.select('input[name="watched"], form[method="post"]')
                assert "watch" not in api[0]


@pytest.mark.database
def test_all_added_reference_methods_match_only_their_own_state(imported):
    connection, *_ = imported
    parents = {
        r["activity_id"]: r["state"]
        for r in search_catalog(connection, now=FIXED_NOW, supplement_notice=False)
    }
    counts = {}
    for case in GOLDEN["cases"]:
        if not case["status"] or case["query"] or case["type"]:
            continue
        rows = search_catalog(
            connection, status=case["status"], now=FIXED_NOW, supplement_notice=False
        )
        methods = [r for r in rows if r["kind"] == "method"]
        counts[case["status"]] = len(methods)
        for row in methods:
            assert parents[row["activity_id"]] != case["status"]
            assert (
                database_state(
                    connection,
                    row["activity_id"],
                    FIXED_NOW,
                    row["method_id"],
                    supplement_notice=False,
                )
                == case["status"]
            )
    assert counts == {
        "尚未開始": 0,
        "進行中": 2,
        "仍可領獎": 1,
        "尚未開領": 0,
        "時間待確認": 1,
        "已結束": 13,
    }


def test_other_38_node_reference_cases_are_unchanged():
    cases = [c for c in GOLDEN["cases"] if not c["status"] or c["query"] or c["type"]]
    assert len(cases) == 38
    # Captured before issue 25; no query/type baseline is regenerated.
    assert hashlib.sha256(
        json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest() == (
        "96a4c27af323a9a9e0523b33e2f1206d413388a49b96e018821fdc6fb48de932"
    )
