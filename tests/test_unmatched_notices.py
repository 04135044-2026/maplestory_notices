"""Saved unmatched notices and offline management never rewrite activity data."""

from datetime import timedelta

import pytest
import sqlalchemy as sa
from test_discovery import post
from test_discovery import web as web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_official_http import bulletin

from app import models as m
from app.discovery import record_import
from app.node_backup.html import fingerprint
from app.notice_jobs import batch_gate
from app.periods import FIXED_NOW
from app.unmatched_notices import activity_name, unmatched_view

URL = "https://maplestory.beanfun.com/bulletin?bid=84449"
TITLE = "新楓之谷《1210(四)神諭者戒指活動追加說明公告》"
HTML = "<p>【神諭者戒指】</p><p>活動獎勵更正，活動期間延長。</p>"


def save_unmatched(web):
    client, connection, _, http, _ = web
    http.responses = bulletin(TITLE, HTML)
    response = post(client, URL)
    assert response.status_code == 303
    return fingerprint(URL)[:24]


def action(client, nid, name, **kwargs):
    return client.post(
        f"/discover/{nid}/{name}",
        data={"action": name},
        follow_redirects=False,
        **kwargs,
    )


def protected(connection):
    return {
        table.name: [
            dict(r)
            for r in connection.execute(
                sa.select(table).order_by(*table.primary_key.columns)
            ).mappings()
        ]
        for table in (
            m.activities,
            m.activity_versions,
            m.methods,
            m.rewards,
            m.source_snapshots,
            m.original_blocks,
            m.split_versions,
            m.correction_versions,
            m.watches,
        )
    }


def test_unmatched_is_saved_and_rematch_uses_saved_source_only(web):
    client, conn, _, http, _ = web
    nid = save_unmatched(web)
    entry = (
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert entry["snapshot_id"] and entry["result"]["outcome"] == "unmatched"
    assert any(row["id"] == nid for row in unmatched_view(conn))
    http.before_request = lambda: pytest.fail("Offline actions must not fetch HTTP")
    calls = list(http.calls)
    donor = conn.scalar(sa.select(m.activities.c.id).limit(1))
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor)
        .values(title="神諭者戒指")
    )
    before = protected(conn)
    assert action(client, nid, "rematch").status_code == 303
    result = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    assert result["outcome"] == "related" and result["matches"]
    assert any(
        a["id"] == donor for match in result["matches"] for a in match["activities"]
    )
    history = list(
        conn.execute(
            sa.select(m.notice_imports)
            .where(m.notice_imports.c.notice_id == nid)
            .order_by(m.notice_imports.c.attempt)
        ).mappings()
    )
    assert [row["result"]["outcome"] for row in history] == ["unmatched", "related"]
    assert all(row["snapshot_id"] == entry["snapshot_id"] for row in history)
    assert not any(row["id"] == nid for row in unmatched_view(conn))
    assert protected(conn) == before and http.calls == calls


def test_ignore_is_reversible_and_survives_unchanged_and_changed_imports(web):
    client, conn, _, http, _ = web
    nid = save_unmatched(web)
    before = protected(conn)
    entry = dict(
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert action(client, nid, "ignore").status_code == 303
    ignored = (
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert dict(ignored) == {**entry, "result": {**entry["result"], "ignored": True}}
    assert not any(row["id"] == nid for row in unmatched_view(conn))
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.notice_imports)
            .where(m.notice_imports.c.notice_id == nid)
        )
        == 1
    )
    assert protected(conn) == before
    for index, html in enumerate((HTML, HTML + "<p>追加內容。</p>")):
        record_import(
            conn,
            URL,
            FIXED_NOW + timedelta(hours=index + 1),
            {"title": TITLE, "html": html},
            None,
            None,
        )
        assert not any(row["id"] == nid for row in unmatched_view(conn))
    assert action(client, nid, "unignore").status_code == 303
    assert any(row["id"] == nid for row in unmatched_view(conn))


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (TITLE, "神諭者戒指"),
        ("1210(四)神諭者戒指活動追加說明公告", "神諭者戒指"),
        ("新楓之谷《１２１０（四）神諭者戒指活動更正公告》", "神諭者戒指"),
        (
            "新楓之谷《0826(三)迷惑的呼喚活動違規制裁公告》(0902 12:38更新)",
            "迷惑的呼喚活動違規制裁",
        ),
        ("《0909(三)V282改版後已知問題公告》(0911 15:47更新)", "V282改版後已知問題"),
        (
            "新楓之谷《1029(四) 全伺服器商城臨時維護公告》(10/29 16:20維護完畢)",
            "全伺服器商城臨時維護",
        ),
        ("《新楓之谷》2026楓潮派對", "2026楓潮派對"),
    ],
)
def test_activity_name_rules(title, expected):
    assert activity_name(title) == expected


def test_source_suggestions_use_current_version_and_routine_sources_latest_three(web):
    _, conn, *_ = web
    nid = save_unmatched(web)
    for index in range(4):
        record_import(
            conn,
            f"https://maplestory.beanfun.com/bulletin?bid={90000 + index}",
            FIXED_NOW,
            {
                "title": "1209 OVERDRIVE例行維護開機公告",
                "date": f"2026/12/{index + 1:02}",
                "html": f"<p>【神諭者戒指】NEW!</p><p>每日參加 {index} 次。</p>",
            },
            None,
            None,
        )
    row = next(row for row in unmatched_view(conn) if row["id"] == nid)
    assert len(row["sources"]) == 3
    assert [r["published_date"].day for r in row["sources"]] == [4, 3, 2]
    assert all("例行維護開機公告" in r["title"] for r in row["sources"])
    unknown = record_import(
        conn,
        URL + "0",
        FIXED_NOW,
        {"title": "1210(四)完全不存在活動追加說明公告", "html": "<p>未找到內容</p>"},
        None,
        None,
    )
    assert (
        next(row for row in unmatched_view(conn) if row["id"] == unknown)["sources"]
        == []
    )


@pytest.mark.parametrize("name", ["rematch", "ignore", "unignore"])
def test_actions_obey_busy_read_only_origin_and_form_guards(web, name):
    client, conn, _, _, app = web
    nid = save_unmatched(web)
    with batch_gate(conn.engine):
        assert action(client, nid, name).status_code == 409
    assert (
        action(
            client, nid, name, headers={"origin": "https://invalid.test"}
        ).status_code
        == 403
    )
    assert (
        client.post(f"/discover/{nid}/{name}", data={"action": "invalid"}).status_code
        == 422
    )
    app.state.read_only = True
    assert action(client, nid, name).status_code == 404
