"""Personal split histories, current projections, imports and private pages."""

from copy import deepcopy

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_discovery import HTML, URL, post
from test_discovery import web as web
from test_node_import import changed_backup
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_official_http import reply

from app import models as m
from app.corrections import append_version
from app.import_node import import_backup
from app.manual_splits import split_view
from app.node_backup.html import fingerprint
from app.notice_rules import pin_rules


@pytest.fixture
def split_web(web, monkeypatch):
    client, connection, backup, fake, app = web
    monkeypatch.setattr(connection, "commit", lambda: None)
    # These legacy regression scenarios predate rule versioning. Preserve their
    # Node baseline; new-generation personal splits have separate coverage.
    nid = fingerprint(URL)[:24]
    connection.execute(
        m.notices.insert().values(id=nid, url=URL, title="Source", kind="version")
    )
    pin_rules(connection, [nid], "node")
    fake.responses = [
        reply(
            '<article class="bulletin_main"><h1>Source</h1>'
            "<p>活動資格：101級</p><p>每天登入可獲得「測試硬幣」。</p></article>"
        )
    ]
    assert post(client).status_code == 303
    assert "人工拆分" in client.get("/discover/" + nid).text
    return client, connection, backup, fake, app, nid


def save(client, nid, **fields):
    doc = BeautifulSoup(client.get(f"/discover/{nid}/split").text, "html.parser")
    return client.post(
        f"/discover/{nid}/split",
        data={
            "fingerprint": doc.select_one('#split-editor input[name="fingerprint"]')[
                "value"
            ],
            "title": "人工活動",
            "method": "人工方法",
            "own": ["B2", "B3"],
            **fields,
        },
        follow_redirects=False,
    )


def history(connection, nid):
    return [
        dict(r)
        for r in connection.execute(
            sa.select(m.split_versions)
            .where(m.split_versions.c.notice_id == nid)
            .order_by(m.split_versions.c.id)
        ).mappings()
    ]


@pytest.mark.database
def test_add_edit_move_remove_restore_and_preserve_personal_rows(split_web):
    client, conn, _, _, _, nid = split_web
    assert save(client, nid).status_code == 303
    assert "調整拆分" in client.get("/discover/" + nid).text
    first = deepcopy(history(conn, nid))
    entry = first[0]["entries"][0]
    aid, mid = entry["id"], entry["methods"][0]["id"]
    append_version(conn, aid, mid, "steps", "save", "個人修正保留", {}, "人工方法")
    assert (
        client.post("/watch", data={"id": aid}, follow_redirects=False).status_code
        == 303
    )
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.watch_sources)) == 1
    personal = [
        list(conn.execute(sa.select(t)).mappings())
        for t in (m.watches, m.correction_versions)
    ]
    assert save(client, nid, title="其他活動", method="其他方法").status_code == 303
    parent = history(conn, nid)[-1]["entries"][-1]["id"]
    assert (
        save(
            client,
            nid,
            target=mid,
            parent=parent,
            method="改歸方法",
            own=["B3"],
            shared=["B2"],
        ).status_code
        == 303
    )
    assert (
        conn.scalar(sa.select(m.methods.c.activity_id).where(m.methods.c.id == mid))
        == parent
    )
    assert "個人修正保留" not in client.get("/activities/" + parent).text
    old_manage = client.get("/activities/" + aid + "/manage")
    assert old_manage.status_code == 200 and "來源歸屬待確認" in old_manage.text
    assert "個人修正保留" in old_manage.text
    assert "來源待確認" in client.get("/watch").text
    assert save(client, nid, action="remove", target=mid).status_code == 303
    assert (
        save(client, nid, action="restore", version=str(first[0]["id"])).status_code
        == 303
    )
    versions = history(conn, nid)
    assert [v["action"] for v in versions] == [
        "add",
        "add",
        "adjust",
        "remove",
        "restore",
    ]
    assert versions[0] == first[0] and versions[-1]["entries"] == first[0]["entries"]
    assert (
        conn.scalar(sa.select(m.methods.c.activity_id).where(m.methods.c.id == mid))
        == aid
    )
    assert [
        list(conn.execute(sa.select(t)).mappings())
        for t in (m.watches, m.correction_versions)
    ] == personal


@pytest.mark.database
def test_no_js_prefill_validation_read_only_and_fixed_queries(split_web):
    client, conn, _, _, app, nid = split_web
    assert (
        save(
            client, nid, title="<script>Activity</script>", method="<b>Method</b>"
        ).status_code
        == 303
    )
    entry = history(conn, nid)[0]["entries"][0]
    mid = entry["methods"][0]["id"]
    response = client.get(f"/discover/{nid}/split?method={mid}")
    soup = BeautifulSoup(response.text, "html.parser")
    assert (
        soup.select_one('#split-editor input[name="method"]')["value"]
        == "<b>Method</b>"
    )
    assert [c["value"] for c in soup.select('input[name="own"][checked]')] == [
        "B2",
        "B3",
    ]
    assert (
        "&lt;script&gt;Activity" in response.text and "&lt;b&gt;Method" in response.text
    )
    assert not soup.select("script:not([src]):not([type='application/json'])")
    assert client.get("/split.js").status_code == 200
    bad = save(client, nid, method="", own=["B2"])
    assert bad.status_code == 422 and BeautifulSoup(bad.text, "html.parser").select_one(
        'input[name="own"][value="B2"][checked]'
    )
    assert save(client, nid, fingerprint="obsolete").status_code == 409
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        for _ in range(2):
            statements.clear()
            assert client.get(f"/discover/{nid}/split").status_code == 200
            assert len(statements) == 6 and all(
                s.lstrip().upper().startswith("SELECT") for s in statements
            )
            save(client, nid, parent=entry["id"], method="更多方法")
        app.state.read_only = True
        statements.clear()
        assert (
            client.get(f"/discover/{nid}/split").status_code == 404 and not statements
        )
        assert (
            client.post(f"/discover/{nid}/split", data={"action": "save"}).status_code
            == 403
        )
        app.state.read_only = False
        assert (
            client.post(
                f"/discover/{nid}/split",
                data={"action": "save"},
                headers={"Sec-Fetch-Site": "cross-site"},
            ).status_code
            == 403
        )
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)


@pytest.mark.database
def test_new_source_keeps_old_split_until_reconfirmed_and_import_does_not_rewrite(
    split_web,
):
    client, conn, backup, http, _, nid = split_web
    save(client, nid)
    before = deepcopy(history(conn, nid))
    aid = before[0]["entries"][0]["id"]
    old_sid = conn.scalar(
        sa.select(m.activities.c.snapshot_id).where(m.activities.c.id == aid)
    )
    http.responses = [
        reply(
            '<article class="bulletin_main"><h1>Updated</h1><p>New source</p></article>'
        )
    ]
    assert post(client).status_code == 303
    assert (
        conn.scalar(
            sa.select(m.activities.c.snapshot_id).where(m.activities.c.id == aid)
        )
        == old_sid
    )
    page = client.get(f"/discover/{nid}/split")
    assert "官方公告已更新" in page.text and "查看舊版拆分" in page.text
    assert not BeautifulSoup(
        client.get(
            f"/discover/{nid}/split?method="
            + before[0]["entries"][0]["methods"][0]["id"]
        ).text,
        "html.parser",
    ).select("input[checked]")
    assert (
        save(
            client, nid, target=before[0]["entries"][0]["methods"][0]["id"], own=["B2"]
        ).status_code
        == 303
    )
    assert (
        conn.scalar(
            sa.select(m.activities.c.snapshot_id).where(m.activities.c.id == aid)
        )
        != old_sid
    )
    saved = deepcopy(history(conn, nid))
    import_backup(conn, changed_backup({"schedule.json": b'{"enabled": false}'}))
    assert history(conn, nid) == saved


@pytest.mark.database
def test_rule_method_removal_rejected_and_imported_reviews_stay_imported(web):
    client, conn, backup, http, _ = web
    http.responses = [reply(HTML)]
    post(client)
    nid = fingerprint(URL)[:24]
    view = split_view(conn, nid)
    mid = next(iter(view["rule_methods"]))
    assert save(client, nid, action="remove", target=mid).status_code == 422
    assert not history(conn, nid)
    imported = conn.execute(sa.select(m.imported_split_reviews)).mappings().first()
    assert imported and not history(conn, imported["notice_id"])
    imported_view = split_view(conn, imported["notice_id"])
    assert imported_view["items"] and imported_view["entries"]
    assert (
        save(client, imported["notice_id"], title="Python新增", own=["B2"]).status_code
        == 303
    )
    saved = deepcopy(history(conn, imported["notice_id"]))
    import_backup(conn, backup)
    assert history(conn, imported["notice_id"]) == saved


@pytest.mark.database
def test_rule_method_can_move_with_stable_id_and_historical_owner(web):
    client, conn, _, http, _ = web
    http.responses = [reply(HTML)]
    assert post(client).status_code == 303
    nid = fingerprint(URL)[:24]
    view = split_view(conn, nid)
    old_aid = view["items"][0]["id"]
    mid = next(iter(view["rule_methods"]))
    assert save(client, nid, title="新歸屬", own=["B1"]).status_code == 303
    parent = history(conn, nid)[-1]["entries"][0]["id"]
    assert (
        save(
            client, nid, target=mid, parent=parent, method="改歸規則方法", own=["B2"]
        ).status_code
        == 303
    )
    assert (
        conn.scalar(sa.select(m.methods.c.activity_id).where(m.methods.c.id == mid))
        == parent
    )
    owners = set(
        conn.execute(
            sa.select(m.method_versions.c.activity_id).where(
                m.method_versions.c.method_id == mid
            )
        ).scalars()
    )
    assert {old_aid, parent} <= owners
    assert save(client, nid, action="remove", target=mid).status_code == 422


@pytest.mark.database
def test_append_only_trigger_and_personal_method_foreign_keys(split_web):
    from sqlalchemy.exc import DBAPIError, IntegrityError

    client, conn, _, _, _, nid = split_web
    save(client, nid)
    original = history(conn, nid)
    for statement in (
        m.split_versions.update().values(action="restore"),
        m.split_versions.delete(),
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            with conn.begin_nested():
                conn.execute(statement)
    assert history(conn, nid) == original
    aid = original[0]["entries"][0]["id"]
    conn.execute(
        m.methods.insert().values(id="watch-guard", activity_id=aid, title="Guard")
    )
    conn.execute(
        m.watches.insert().values(
            id="guard", kind="reward", label="Guard", version="v", seen_version="v"
        )
    )
    conn.execute(
        m.watch_sources.insert().values(
            watch_id="guard", activity_id=aid, method_id="watch-guard"
        )
    )
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(m.methods.delete().where(m.methods.c.id == "watch-guard"))
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            append_version(
                conn, aid, "missing-method", "steps", "save", "Test", {}, "Missing"
            )


@pytest.mark.database
def test_clear_without_javascript_and_large_history_constant_queries(split_web):
    client, conn, _, http, _, nid = split_web
    save(client, nid)
    first = history(conn, nid)[0]
    target = first["entries"][0]["methods"][0]["id"]
    cleared = save(
        client, nid, action="clear", target=target, method="仍在編輯", own=["B2"]
    )
    assert cleared.status_code == 200
    soup = BeautifulSoup(cleared.text, "html.parser")
    assert not soup.select('input[type="checkbox"][checked]')
    assert soup.select_one('#split-editor input[name="method"]')["value"] == "仍在編輯"
    assert len(history(conn, nid)) == 1
    for _ in range(25):
        conn.execute(
            m.split_versions.insert().values(
                **{k: v for k, v in first.items() if k != "id"}
            )
        )
    http.responses = [
        reply(
            '<article class="bulletin_main">'
            + "".join(f"<p>Block {i}</p>" for i in range(90))
            + "</article>"
        )
    ]
    assert post(client).status_code == 303
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        page = client.get(f"/discover/{nid}/split")
        assert page.status_code == 200 and len(statements) == 6
        assert len(BeautifulSoup(page.text, "html.parser").select("[data-block]")) == 90
        assert "拆分紀錄（26 版）" in page.text
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)


@pytest.mark.database
def test_agent_duplicate_warning_links_do_not_block_manual_splitting(web):
    client, conn, _, _, _ = web
    row = (
        conn.execute(sa.select(m.activities).where(m.activities.c.id.like("agent-%")))
        .mappings()
        .first()
    )
    assert row is not None
    result = client.get("/discover/" + row["notice_id"] + "/split")
    assert (
        result.status_code == 200 and "人工拆分會另外建立活動，可能重複" in result.text
    )
    assert "/activities/" + row["id"] in result.text
    assert BeautifulSoup(result.text, "html.parser").select_one("#split-editor")
