"""Routine sources stay manual; their activities can resolve related updates offline."""

from copy import deepcopy
from datetime import timedelta

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_unmatched_notices import action, save_unmatched
from test_unmatched_notices import frozen_backup as frozen_backup
from test_unmatched_notices import imported as imported
from test_unmatched_notices import imported_store as imported_store
from test_unmatched_notices import web as web

from app import models as m
from app.discovery import record_import
from app.manual_splits import split_view
from app.notice_jobs import batch_gate
from app.periods import FIXED_NOW
from app.unmatched_notices import unmatched_view

ROUTINE_URL = "https://maplestory.beanfun.com/bulletin?bid=84440"
ROUTINE_TITLE = "新楓之谷《1209(三)OVERDRIVE例行維護開機公告》"
ROUTINE_HTML = (
    "<p>【神諭者戒指】NEW!</p><p>活動期間：2026/12/09 ~ 2026/12/31</p>"
    "<p>每日參加活動。</p><table><tr><th>道具</th><th>數量</th></tr>"
    "<tr><td>神諭者戒指</td><td>1</td></tr></table>"
    "<p>【皇家美容美髮】NEW!</p><p>商城販售內容。</p>"
)


def seed_routine(conn):
    return record_import(
        conn,
        ROUTINE_URL,
        FIXED_NOW,
        {"title": ROUTINE_TITLE, "html": ROUTINE_HTML, "date": "2026/12/09"},
        None,
        None,
    )


def form_for(conn, nid):
    view = split_view(conn, nid)
    own = []
    for block in view["document"]["blocks"]:
        if "皇家美容美髮" in block["text"]:
            break
        own.append(block["id"])
    return {
        "fingerprint": view["current_fingerprint"],
        "title": "神諭者戒指",
        "method": "參加活動",
        "own": own,
    }


def test_routine_manual_split_offline_rematch_and_source_rechecks_preserve_data(web):
    client, conn, _, http, _ = web
    rid = seed_routine(conn)
    related = save_unmatched(web)
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.activities)
            .where(m.activities.c.notice_id == rid)
        )
        == 0
    )
    initial = BeautifulSoup(client.get("/discover/" + rid).text, "html.parser")
    assert initial.select_one(f'a[href="/discover/{rid}/split"]')
    before_rewards = {
        r["id"]: dict(r) for r in conn.execute(sa.select(m.rewards)).mappings()
    }
    response = client.post(
        f"/discover/{rid}/split", data=form_for(conn, rid), follow_redirects=False
    )
    assert response.status_code == 303
    activity = (
        conn.execute(sa.select(m.activities).where(m.activities.c.notice_id == rid))
        .mappings()
        .one()
    )
    aid = activity["id"]
    assert activity["title"] == "神諭者戒指"
    # FIXED_NOW is October 22; this December activity is not ongoing yet.
    assert "神諭者戒指" in client.get("/?status=all").text
    search = client.get("/api/search", params={"q": "神諭者戒指"})
    assert search.status_code == 200 and aid in search.text
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.rewards)
            .where(m.rewards.c.activity_id == aid, m.rewards.c.name == "神諭者戒指")
        )
        > 0
    )
    assert all(
        dict(r) == before_rewards[r["id"]]
        for r in conn.execute(
            sa.select(m.rewards).where(m.rewards.c.id.in_(list(before_rewards)))
        ).mappings()
    )
    http.before_request = lambda: pytest.fail("Rematch must not call HTTP")
    assert action(client, related, "rematch").status_code == 303
    assert not any(r["id"] == related for r in unmatched_view(conn))
    assert (
        conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == related
            )
        )["outcome"]
        == "related"
    )
    history = [
        dict(r)
        for r in conn.execute(
            sa.select(m.split_versions).where(m.split_versions.c.notice_id == rid)
        ).mappings()
    ]
    methods = list(
        conn.execute(
            sa.select(m.methods).where(m.methods.c.activity_id == aid)
        ).mappings()
    )
    rewards = list(
        conn.execute(
            sa.select(m.rewards).where(m.rewards.c.activity_id == aid)
        ).mappings()
    )
    original_result = deepcopy(
        conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == rid
            )
        )
    )
    record_import(
        conn,
        ROUTINE_URL,
        FIXED_NOW + timedelta(hours=6),
        {"title": ROUTINE_TITLE, "html": ROUTINE_HTML},
        None,
        None,
    )
    assert (
        conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == rid
            )
        )
        == original_result
    )
    assert (
        list(
            conn.execute(
                sa.select(m.methods).where(m.methods.c.activity_id == aid)
            ).mappings()
        )
        == methods
    )
    assert (
        list(
            conn.execute(
                sa.select(m.rewards).where(m.rewards.c.activity_id == aid)
            ).mappings()
        )
        == rewards
    )
    changed = ROUTINE_HTML.replace(
        "每日參加活動。", "每日參加活動，神諭者戒指獎勵更正。"
    )
    record_import(
        conn,
        ROUTINE_URL,
        FIXED_NOW + timedelta(hours=7),
        {"title": ROUTINE_TITLE, "html": changed},
        None,
        None,
    )
    assert [
        dict(r)
        for r in conn.execute(
            sa.select(m.split_versions).where(m.split_versions.c.notice_id == rid)
        ).mappings()
    ] == history
    assert (
        conn.scalar(sa.select(m.activities.c.title).where(m.activities.c.id == aid))
        == "神諭者戒指"
    )
    assert (
        list(
            conn.execute(
                sa.select(m.rewards).where(m.rewards.c.activity_id == aid)
            ).mappings()
        )
        == rewards
    )
    detail = BeautifulSoup(client.get("/discover/" + rid).text, "html.parser")
    assert (
        "已人工拆分" in detail.get_text()
        and "已保存對應活動的異動" in detail.get_text()
    )
    assert detail.select_one(f'.notice-result a[href="/activities/{aid}"]')


def test_cards_ignore_controls_and_routine_busy_read_only_protection(web):
    client, conn, _, _, app = web
    assert not BeautifulSoup(client.get("/discover").text, "html.parser").select_one(
        ".unmatched-notices"
    )
    rid = seed_routine(conn)
    nid = save_unmatched(web)
    page = BeautifulSoup(client.get("/discover").text, "html.parser")
    card = page.select_one(".unmatched-notice-card")
    assert card and card.select_one(f'a[href="/discover/{rid}/split"]')
    assert card.select_one(f'form[action="/discover/{nid}/rematch"]')
    assert card.select_one(f'form[action="/discover/{nid}/ignore"]')
    assert action(client, nid, "ignore").status_code == 303
    assert not BeautifulSoup(client.get("/discover").text, "html.parser").select_one(
        ".unmatched-notices"
    )
    assert BeautifulSoup(client.get("/discover/" + nid).text, "html.parser").select_one(
        f'form[action="/discover/{nid}/unignore"]'
    )
    assert action(client, nid, "unignore").status_code == 303
    form = form_for(conn, rid)
    with batch_gate(conn.engine):
        assert client.post(f"/discover/{rid}/split", data=form).status_code == 409
    app.state.read_only = True
    assert client.post(f"/discover/{rid}/split", data=form).status_code == 404
    assert client.get(f"/discover/{rid}/split").status_code == 404


def test_read_only_render_hides_unmatched_write_controls(web):
    from app.discovery import category
    from app.main import templates
    from app.notice_list import discovery_window

    _, conn, *_ = web
    seed_routine(conn)
    save_unmatched(web)
    html = templates.get_template("discover.html").render(
        read_only=True,
        window=discovery_window(FIXED_NOW),
        run=None,
        progress={"active": False, "total": 0},
        pending_count=0,
        failures=[],
        entries=[],
        counts={},
        kind="all",
        page=1,
        pages=1,
        category=category,
        unmatched_notices=unmatched_view(conn),
    )
    card = BeautifulSoup(html, "html.parser").select_one(".unmatched-notice-card")
    assert card and not card.select("form, button, a[href$='/split']")


def test_legacy_detail_context_does_not_expose_new_actions(web):
    from app.discovery import CHANGES, OUTCOMES, category, error_message, notice_detail
    from app.main import templates

    _, conn, *_ = web
    for nid in (seed_routine(conn), save_unmatched(web)):
        html = templates.get_template("discover_detail.html").render(
            **notice_detail(conn, nid),
            read_only=False,
            category=category,
            changes=CHANGES,
            outcomes=OUTCOMES,
            error_message=error_message,
        )
        soup = BeautifulSoup(html, "html.parser")
        assert not soup.select(".unmatched-actions")
        assert not soup.select_one(f'a[href="/discover/{nid}/split"]')
