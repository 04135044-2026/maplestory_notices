"""Pinned rule choices survive imports, source updates and personal splits."""

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_discovery import HTML, URL, post
from test_discovery import web as web
from test_manual_splits import save
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_notice_jobs import action, event_row
from test_notice_jobs import queue_web as queue_web
from test_official_http import bulletin, reply

from app import models as m
from app.discovery import OUTCOMES, category
from app.import_node import import_backup
from app.main import templates
from app.manual_splits import reapply_splits, split_view
from app.node_backup.html import fingerprint
from app.notice_jobs import discovery_view
from app.notice_list import discovery_window
from app.notice_rules import pin_rules, record_upgrade
from app.periods import FIXED_NOW


def choices(conn):
    return dict(conn.execute(sa.select(m.notice_rule_versions)).all())


@pytest.mark.database
def test_queued_new_notice_is_pinned_to_initial_rules_before_first_fetch(queue_web):
    client, conn, _, http, _ = queue_web
    candidate = event_row(76543210, title="新活動")
    http.candidates = [candidate]
    http.responses[candidate["urlLink"]] = [reply(HTML)]
    assert action(client).status_code == 303
    nid = fingerprint(candidate["urlLink"])[:24]
    assert choices(conn)[nid] == "v2"
    assert split_view(conn, nid)["notice"]["rule_version"] == "v2"


@pytest.mark.database
@pytest.mark.parametrize("initial", ["v1", "v2"])
def test_new_rule_choice_and_ids_survive_updates_manual_projection_and_node_replay(
    web, initial
):
    client, conn, backup, fake, _ = web
    initial_choices = choices(conn)
    assert initial_choices and set(initial_choices.values()) == {"node"}
    nid = fingerprint(URL)[:24]
    if initial == "v1":
        conn.execute(
            m.notices.insert().values(id=nid, url=URL, title="Legacy", kind="version")
        )
        pin_rules(conn, [nid], "v1")
    fake.responses = [reply(HTML), reply(HTML.replace("測試硬幣", "新硬幣"))]
    assert post(client).status_code == 303
    assert choices(conn)[nid] == initial
    first = split_view(conn, nid)
    ids = [(a["id"], [m["id"] for m in a["methods"]]) for a in first["items"]]
    assert post(client).status_code == 303
    current = split_view(conn, nid)
    assert current["notice"]["rule_version"] == initial
    assert [(a["id"], [m["id"] for m in a["methods"]]) for a in current["items"]] == ids
    editor = current["editor_data"][0]
    assert (
        save(
            client,
            nid,
            target=editor["id"],
            parent=editor["parent"],
            method="人工調整",
            own=editor["own"],
            shared=editor["shared"],
        ).status_code
        == 303
    )
    personal = list(conn.execute(sa.select(m.split_versions)).mappings())
    reapply_splits(conn, FIXED_NOW, nid)
    import_backup(conn, backup)
    assert choices(conn) == {**initial_choices, nid: initial}
    assert list(conn.execute(sa.select(m.split_versions)).mappings()) == personal
    assert any(e["title"] == "人工調整" for e in split_view(conn, nid)["editor_data"])
    fake.responses = [reply(HTML.replace("測試硬幣", "再次更新"))]
    assert post(client).status_code == 303
    updated = split_view(conn, nid)
    assert updated["stale"] and updated["notice"]["rule_version"] == initial
    assert (
        save(
            client,
            nid,
            target=editor["id"],
            parent=editor["parent"],
            method="依新原文調整",
            own=editor["own"],
            shared=editor["shared"],
        ).status_code
        == 303
    )
    assert not split_view(conn, nid)["stale"] and choices(conn)[nid] == initial


@pytest.mark.database
def test_append_only_upgrade_survives_official_update_manual_rebuild_and_node_import(
    web,
):
    client, conn, backup, fake, _ = web
    nid = fingerprint(URL)[:24]
    conn.execute(
        m.notices.insert().values(id=nid, url=URL, title="Old", kind="version")
    )
    pin_rules(conn, [nid], "v1")
    assert record_upgrade(conn, nid, FIXED_NOW) == nid
    before = list(conn.execute(sa.select(m.notice_rule_upgrades)).mappings())
    fake.responses = [reply(HTML)]
    assert post(client).status_code == 303
    assert choices(conn)[nid] == "v1"
    assert split_view(conn, nid)["notice"]["rule_version"] == "v2"
    reapply_splits(conn, FIXED_NOW, nid)
    import_backup(conn, backup)
    assert split_view(conn, nid)["notice"]["rule_version"] == "v2"
    assert list(conn.execute(sa.select(m.notice_rule_upgrades)).mappings()) == before


@pytest.mark.database
def test_existing_notice_keeps_node_after_official_update_and_manual_rebuild(web):
    client, conn, backup, fake, _ = web
    nid = "718f1389679bbf00245aebc0"
    notice = backup.json("discovery.json")["entries"][nid]
    assert choices(conn)[nid] == "node"
    fake.responses = [reply(backup.text(notice["snapshot"]) + "<!-- source update -->")]
    assert post(client, notice["url"]).status_code == 303
    view = split_view(conn, nid)
    assert view["notice"]["rule_version"] == "node"
    assert len(view["items"]) == 6
    editor = next(e for e in view["editor_data"] if e["own"])
    assert (
        save(
            client,
            nid,
            target=editor["id"],
            parent=editor["parent"],
            method="舊規則調整",
            own=editor["own"],
            shared=editor["shared"],
        ).status_code
        == 303
    )
    reapply_splits(conn, FIXED_NOW, nid)
    assert choices(conn)[nid] == "node"


@pytest.mark.database
def test_rule_counts_warning_body_and_fixed_list_query_count(web):
    client, conn, _, fake, app = web
    fake.responses = [reply(HTML)]
    assert post(client).status_code == 303
    empty = "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=999998"
    fake.responses = [reply('<div class="content"><h1>Empty</h1></div>')]
    assert post(client, empty).status_code == 303
    body = "https://maplestory.beanfun.com/bulletin?bid=999998"
    fake.responses = bulletin("V283 改版內容", "<p>版本公告正文</p>")
    assert post(client, body).status_code == 303
    # Issue 67: fixed summary inventory reads, independent of row count.
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        response = client.get("/discover")
        assert response.status_code == 200 and len(statements) == 48
        assert all(
            s.lstrip().upper().startswith(("SELECT", "WITH")) for s in statements
        )
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)
    page = BeautifulSoup(response.text, "html.parser")
    assert "1 個活動 · 1 個方法" in page.get_text()
    warning = page.find("a", string="⚠ 拆不出活動，需要人工拆分")
    assert warning["href"] == f"/discover/{fingerprint(empty)[:24]}/split"
    assert "待整理（版本公告正文）" in page.get_text()
    # The private route remains hidden; the template also suppresses edit links.
    view = discovery_view(conn)
    rendered = templates.env.get_template("discover.html").render(
        **view,
        read_only=True,
        window=discovery_window(FIXED_NOW),
        category=category,
        outcomes=OUTCOMES,
        progress=dict(active=False, total=0, new_count=0, tracked_count=0),
        recheck_hours=6,
    )
    assert not BeautifulSoup(rendered, "html.parser").select('a[href$="/split"]')
    app.state.read_only = True
    assert client.get("/discover").status_code == 404
