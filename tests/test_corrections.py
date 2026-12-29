"""Revision history, private management and reversible migration in maple_test."""

import inspect
import json
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from bs4 import BeautifulSoup
from test_node_import import changed_backup
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_watch import client as client

from app import models as m
from app.config import ROOT
from app.corrections import append_version, edit_changed, edit_evidence
from app.import_node import import_backup
from app.node_backup.html import fingerprint
from app.notes import activity_note
from app.periods import FIXED_NOW
from app.writes import safe_back


def selection(connection):
    fact = (
        connection.execute(sa.select(m.facts).where(m.facts.c.kind == "steps"))
        .mappings()
        .first()
    )
    aid, mid = fact["activity_id"], fact["method_id"]
    return aid, mid, fact


def managed(connection, aid, mid, field="steps"):
    note = activity_note(connection, aid, now=FIXED_NOW, for_manage=True)
    method = next(v for v in note["management"]["methods"] if v["id"] == mid)
    return next(v for v in method["fields"] if v["key"] == field)


def submit(web, aid, mid, **values):
    return web.post(
        "/activities/" + aid + "/manage",
        data={"method_id": mid, "field": "steps", **values},
        follow_redirects=False,
    )


def versions(connection):
    return list(
        connection.execute(
            sa.select(m.correction_versions).order_by(m.correction_versions.c.id)
        ).mappings()
    )


@pytest.mark.database
def test_management_layout_counts_prefill_and_no_script_fallback(client):
    web, connection, _ = client
    aid, mid, fact = selection(connection)
    route = "/activities/" + aid + "/manage"
    initial = BeautifulSoup(web.get(route).text, "html.parser")
    assert all(
        m.name == "details" and not m.has_attr("open")
        for m in initial.select(".manage-method")
    )
    assert initial.select_one(".manage-controls").has_attr("hidden")
    for method in initial.select(".manage-method"):
        layout = method.select_one(".manage-layout")
        assert layout.select_one(":scope > .method-evidence")
        assert not layout.select_one(".method-evidence").has_attr("open")
        assert layout.select_one(":scope > .manage-fields")
        assert not method.select(".correction-history")
        for field in method.select(".correction-field"):
            editor = field.select_one(".correction-editor")
            assert editor["method"] == "post" and not editor.has_attr("hidden")
            assert not editor.select_one("textarea").has_attr("hidden")
            assert field.select_one(".edit-toggle").has_attr("hidden")
    for field in activity_note(connection, aid, now=FIXED_NOW, for_manage=True)[
        "management"
    ]["methods"]:
        for entry in field["fields"]:
            textarea = initial.select_one(
                f'#{field["id"]} [data-field="{entry["key"]}"] textarea'
            )
            assert textarea.get_text() == "\n".join(entry["current"]["facts"])
    assert [s["src"] for s in initial.select("script")] == ["/manage.js", "/admin.js"]
    script = web.get("/manage.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")

    submit(web, aid, mid, action="save", text="Saved steps")
    submit(web, aid, mid, field="limits", action="save", text="Saved limit")
    submit(web, aid, mid, field="costs", action="save", text="Removed cost")
    submit(web, aid, mid, field="costs", action="remove")
    connection.execute(
        m.facts.update().where(m.facts.c.id == fact["id"]).values(text="Changed")
    )
    page = BeautifulSoup(web.get(route).text, "html.parser")
    method = page.select_one("#" + mid)
    assert method.has_attr("open")
    summary = method.select_one(":scope > summary").get_text(" ", strip=True)
    assert "個人修正 2" in summary and "待確認 1" in summary
    assert (
        method.select_one('[data-field="steps"] textarea').get_text() == "Saved steps"
    )
    assert len(method.select(".correction-history")) == 3
    assert all(not h.has_attr("open") for h in method.select(".correction-history"))
    for action in ("confirm", "remove", "save", "restore"):
        response = submit(
            web,
            aid,
            mid,
            action=action,
            text="New steps",
            version_id=str(versions(connection)[0]["id"]),
        )
        assert response.status_code == 303
        assert response.headers["location"] == route + "?method=" + mid + "#" + mid
        returned = BeautifulSoup(
            web.get(response.headers["location"]).text, "html.parser"
        )
        assert returned.select_one("#" + mid).has_attr("open")


@pytest.mark.parametrize(
    "path",
    [
        "/activities/a/manage?method=m#m",
        "/activities/a/manage?method=m",
        "/activities/a/manage#m",
    ],
)
def test_management_return_whitelist(path):
    assert safe_back(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "/activities/a/manage?method=//evil",
        "/activities/a/manage?method=m&back=//evil",
        "/activities/a/manage?method=m%0a",
        "/activities/a/manage?method=",
    ],
)
def test_management_return_rejects_unapproved_query(path):
    assert safe_back(path) == "/watch"


@pytest.mark.database
def test_save_confirm_remove_restore_only_append_and_keep_history(client):
    web, connection, _ = client
    aid, mid, fact = selection(connection)
    route = "/activities/" + aid + "/manage"
    assert web.get(route).status_code == 200
    assert versions(connection) == []
    text = '個人修正 <script>alert("x")</script> & 第一版'
    response = submit(web, aid, mid, action="save", text=text)
    assert (
        response.status_code == 303
        and response.headers["location"] == route + "?method=" + mid + "#" + mid
    )
    first = dict(versions(connection)[0])
    page = web.get("/activities/" + aid)
    assert "個人修正" in page.text and "&lt;script&gt;" in page.text
    assert not BeautifulSoup(page.text, "html.parser").select("script:not([src])")
    assert managed(connection, aid, mid)["changed"] is False
    connection.execute(
        m.facts.update()
        .where(m.facts.c.id == fact["id"])
        .values(text="Changed automatic summary")
    )
    assert managed(connection, aid, mid)["changed"] is True
    pending = web.get(route).text
    assert (
        "儲存時的依據" in pending
        and "目前的依據" in pending
        and "確認仍正確" in pending
    )
    assert submit(web, aid, mid, action="confirm").status_code == 303
    assert managed(connection, aid, mid)["changed"] is False
    assert versions(connection)[-1]["text"] == text
    assert submit(web, aid, mid, action="remove").status_code == 303
    section = next(
        v for v in web.get("/api/activities/" + aid).json()["methods"] if v["id"] == mid
    )
    assert any(f.get("text") == "Changed automatic summary" for f in section["facts"])
    assert not any(f.get("manual") for f in section["facts"])
    assert (
        submit(web, aid, mid, action="restore", version_id=str(first["id"])).status_code
        == 303
    )
    stored = versions(connection)
    assert [v["action"] for v in stored] == ["save", "confirm", "remove", "restore"]
    assert stored[-1]["text"] == text and stored[-1]["id"] != first["id"]
    assert dict(stored[0]) == first
    assert managed(connection, aid, mid)["changed"] is False
    history = BeautifulSoup(web.get(route).text, "html.parser").select_one(
        f'#{mid} [data-field="steps"] .correction-history'
    )
    assert [int(v["data-version-id"]) for v in history.select("[data-version-id]")] == [
        v["id"] for v in reversed(stored)
    ]
    assert not history.has_attr("open")
    assert "management" not in web.get("/api/activities/" + aid).json()
    # Removing a correction can itself be restored as a new tombstone revision.
    assert (
        submit(
            web, aid, mid, action="restore", version_id=str(stored[2]["id"])
        ).status_code
        == 303
    )
    assert versions(connection)[-1]["text"] == ""
    assert submit(web, aid, mid, action="remove").status_code == 404


@pytest.mark.database
def test_four_thousand_chinese_characters_fit_urlencoded_form(client):
    web, connection, _ = client
    aid, mid, _ = selection(connection)
    text = "修" * 4000
    assert submit(web, aid, mid, action="save", text=text).status_code == 303
    assert versions(connection)[-1]["text"] == text


def test_baselines_compare_only_method_sources_and_the_selected_field():
    source = {"text": "Shared official qualification", "structure": {}}
    own = {"text": "Method-specific rule", "structure": {"rows": [["A", "B"]]}}
    facts = [{"kind": "steps", "text": "Step"}, {"kind": "limits", "text": "Limit"}]
    baseline = edit_evidence([source, own], facts, "steps")
    assert baseline["version"] == fingerprint(
        [[source["text"], None], [own["text"], [["A", "B"]]]]
    )
    assert not edit_changed(
        baseline,
        edit_evidence(
            [source, own],
            [facts[0], {"kind": "limits", "text": "Other field"}],
            "steps",
        ),
    )
    assert edit_changed(
        baseline,
        edit_evidence([source, own], [{"kind": "steps", "text": "New step"}], "steps"),
    )
    agent = [
        {"kind": "reward", "text": "Reward"},
        {"kind": "rewardChance", "text": "Chance"},
    ]
    assert edit_evidence([source], agent, "rewards", is_agent=True)["facts"] == [
        "Reward"
    ]
    assert edit_evidence([source], agent, "probability", is_agent=True)["facts"] == [
        "Chance"
    ]
    assert edit_changed(baseline, edit_evidence([own], facts, "steps"))
    assert edit_changed(
        baseline,
        edit_evidence([{**source, "text": "Changed shared rule"}, own], facts, "steps"),
    )


@pytest.mark.database
def test_changes_to_other_method_do_not_mark_this_method_pending(client):
    _, connection, _ = client
    aid, mid, fact = selection(connection)
    note = activity_note(connection, aid, now=FIXED_NOW, for_manage=True)
    method = next(v for v in note["management"]["methods"] if v["id"] == mid)
    own_sources = {v["source_id"] for v in method["sources"]}
    other_source = next(
        source
        for other in note["management"]["methods"]
        if other["id"] != mid
        for source in other["sources"]
        if source["source_id"] not in own_sources
    )
    baseline = managed(connection, aid, mid)["current"]
    append_version(
        connection, aid, mid, "steps", "save", "My step", baseline, method["title"]
    )
    sid = connection.scalar(
        sa.select(m.activities.c.snapshot_id).where(m.activities.c.id == aid)
    )
    connection.execute(
        m.original_blocks.update()
        .where(
            m.original_blocks.c.snapshot_id == sid,
            m.original_blocks.c.source_id == other_source["source_id"],
        )
        .values(text="Changed another method's official source")
    )
    connection.execute(
        m.facts.update()
        .where(m.facts.c.activity_id == aid, m.facts.c.method_id != mid)
        .values(text="Other method result")
    )
    assert not managed(connection, aid, mid)["changed"]
    connection.execute(
        m.original_blocks.update()
        .where(
            m.original_blocks.c.snapshot_id == sid,
            m.original_blocks.c.source_id == method["sources"][0]["source_id"],
        )
        .values(text="Changed this method's shared source")
    )
    assert managed(connection, aid, mid)["changed"]


@pytest.mark.database
def test_orphan_corrections_are_hidden_on_note_but_can_be_removed(client):
    web, connection, _ = client
    aid, mid, _ = selection(connection)
    assert (
        submit(web, aid, mid, action="save", text="Orphan correction").status_code
        == 303
    )
    current = (
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == aid
            )
        )
        .mappings()
        .one()
    )
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == current["id"])
        .values(
            payload={
                **current["payload"],
                "method_ids": [v for v in current["payload"]["method_ids"] if v != mid],
            }
        )
    )
    page = web.get("/activities/" + aid + "/manage")
    assert "來源歸屬待確認的修正" in page.text and "Orphan correction" in page.text
    assert "Orphan correction" not in web.get("/activities/" + aid).text
    assert submit(web, aid, mid, action="restore", version_id="1").status_code == 404
    assert submit(web, aid, mid, action="remove").status_code == 303
    assert "Orphan correction" not in web.get("/activities/" + aid + "/manage").text
    assert [v["text"] for v in versions(connection)] == ["Orphan correction", ""]


@pytest.mark.parametrize(
    "values,code",
    [
        ({"field": "participation", "action": "save", "text": "x"}, 400),
        ({"action": "save", "text": ""}, 400),
        ({"action": "save", "text": " \n\t"}, 400),
        ({"action": "save", "text": "x" * 4001}, 400),
        ({"action": "unknown"}, 400),
        ({"action": "remove"}, 404),
        ({"action": "confirm"}, 404),
        ({"action": "restore", "version_id": "9999999"}, 404),
        ({"action": "restore", "version_id": "bad"}, 404),
        ({"action": "save", "method_id": "foreign", "text": "x"}, 400),
    ],
)
@pytest.mark.database
def test_invalid_edits_return_chinese_4xx_without_writing(client, values, code):
    web, connection, _ = client
    aid, mid, _ = selection(connection)
    response = submit(web, aid, mid, **values)
    assert response.status_code == code
    assert any("\u4e00" <= c <= "\u9fff" for c in response.text)
    assert versions(connection) == []


@pytest.mark.database
def test_restore_cannot_cross_field_or_activity_scope(client):
    web, connection, _ = client
    aid, mid, _ = selection(connection)
    submit(web, aid, mid, action="save", field="limits", text="Private limit")
    assert (
        submit(
            web,
            aid,
            mid,
            action="restore",
            version_id=str(versions(connection)[0]["id"]),
        ).status_code
        == 404
    )
    assert len(versions(connection)) == 1
    other = (
        connection.execute(
            sa.select(m.facts).where(
                m.facts.c.activity_id != aid, m.facts.c.kind == "steps"
            )
        )
        .mappings()
        .first()
    )
    assert (
        submit(
            web,
            other["activity_id"],
            other["method_id"],
            action="save",
            text="Other activity",
        ).status_code
        == 303
    )
    assert (
        submit(
            web,
            aid,
            mid,
            action="restore",
            version_id=str(versions(connection)[-1]["id"]),
        ).status_code
        == 404
    )
    assert (
        submit(
            web, aid, other["method_id"], action="save", text="Wrong owner"
        ).status_code
        == 400
    )
    assert len(versions(connection)) == 2


@pytest.mark.database
def test_management_has_seven_fields_per_method_and_escapes_user_text(client):
    web, connection, _ = client
    aid, mid, _ = selection(connection)
    malicious = '<script>alert("x")</script> & 修正'
    connection.execute(
        m.methods.update().where(m.methods.c.id == mid).values(title=malicious)
    )
    assert submit(web, aid, mid, action="save", text=malicious).status_code == 303
    response = web.get(
        "/activities/" + aid + "/manage",
        params={"action": "save", "text": "GET must not write"},
    )
    page = BeautifulSoup(response.text, "html.parser")
    assert response.status_code == 200 and "&lt;script&gt;" in response.text
    assert not page.select("script:not([src]), [onerror]")
    assert (
        page.select_one(f'#{mid} [data-field="steps"] textarea').get_text() == malicious
    )
    for method in page.select(".manage-method"):
        assert [
            field["data-field"] for field in method.select(".correction-field")
        ] == [
            "eligibility",
            "steps",
            "rewards",
            "costs",
            "probability",
            "payment",
            "limits",
        ]
        assert method.select_one(".method-evidence")
    assert len(versions(connection)) == 1
    assert web.get("/activities/absent/manage").status_code == 404
    assert (
        web.post("/activities/" + aid + "/manage", json={"action": "save"}).status_code
        == 415
    )
    assert (
        web.post(
            "/activities/" + aid + "/manage",
            content="x" * 65537,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ).status_code
        == 413
    )
    assert len(versions(connection)) == 1


@pytest.mark.parametrize(
    "baseline", [{"version": None}, {"facts": "bad"}, {"sources": [{}]}]
)
def test_node_import_rejects_malformed_baseline(baseline, frozen_backup):
    with pytest.raises(ValueError, match="manual-edits.json"):
        changed_backup(
            {
                "manual-edits.json": json.dumps(
                    {
                        "key": {
                            "fields": {
                                "steps": {"text": "Manual", "baseline": baseline}
                            }
                        }
                    }
                ).encode()
            }
        )


@pytest.mark.database
def test_read_only_keeps_latest_overlay_but_hides_management_and_history(client):
    web, connection, app = client
    aid, mid, fact = selection(connection)
    submit(web, aid, mid, action="save", text="PRIVATE_OLD_TEXT")
    submit(web, aid, mid, action="save", text="Visible latest correction")
    connection.execute(
        m.facts.update().where(m.facts.c.id == fact["id"]).values(text="Changed input")
    )
    app.state.read_only = True
    response = web.get("/activities/" + aid)
    assert "Visible latest correction" in response.text and "個人修正" in response.text
    assert "來源或自動摘要已變更，請核對個人修正" in response.text
    assert "PRIVATE_OLD_TEXT" not in response.text and "修改紀錄" not in response.text
    assert "管理筆記" not in response.text and "儲存時的依據" not in response.text
    assert web.get("/activities/" + aid + "/manage").status_code == 404
    assert submit(web, aid, mid, action="remove").status_code == 403
    assert len(versions(connection)) == 2
    assert "management" not in web.get("/api/activities/" + aid).json()


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
    ],
)
@pytest.mark.database
def test_cross_site_edits_use_shared_guard(client, headers):
    web, connection, _ = client
    aid, mid, _ = selection(connection)
    response = web.post(
        "/activities/" + aid + "/manage",
        headers=headers,
        data={"action": "save", "field": "steps", "method_id": mid, "text": "x"},
    )
    assert response.status_code == 403 and versions(connection) == []


@pytest.mark.database
def test_fixed_query_counts_and_sync_write_handlers(client):
    web, connection, app = client
    aid, mid, _ = selection(connection)
    for route in app.routes:
        if "POST" in getattr(route, "methods", ()):
            assert not inspect.iscoroutinefunction(route.endpoint)
    statements = []

    def capture(conn, cursor, statement, params, context, many):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        for populated in (False, True):
            if populated:
                baseline = managed(connection, aid, mid)["current"]
                for index in range(100):
                    append_version(
                        connection,
                        aid,
                        mid,
                        "steps",
                        "save",
                        str(index),
                        baseline,
                        "Method",
                    )
            for path, count in (
                # Includes fixed QA availability and image review reads.
                ("/activities/" + aid, 18),
                ("/activities/" + aid + "/manage", 10),
            ):
                statements.clear()
                assert web.get(path).status_code == 200
                assert len(statements) == count
                assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
        assert len(versions(connection)) == 100
        app.state.read_only = True
        statements.clear()
        assert web.get("/activities/" + aid).status_code == 200
        assert len(statements) == 14
        statements.clear()
        assert web.get("/activities/" + aid + "/manage").status_code == 404
        assert statements == []
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


@pytest.mark.database
def test_node_import_never_overwrites_any_revision_even_after_remove(client, imported):
    web, connection, _ = client
    _, backup, _ = imported
    aid, mid, _ = selection(connection)
    baseline = managed(connection, aid, mid)["current"]
    incoming = {
        fingerprint([aid, mid]): {
            "activity": "Activity",
            "method": "Method",
            "fields": {"steps": {"text": "Node correction", "baseline": baseline}},
        }
    }
    source = changed_backup({"manual-edits.json": json.dumps(incoming).encode()})
    assert import_backup(connection, source)["corrections"] == {
        "added": 1,
        "skipped": 0,
    }
    assert versions(connection)[0]["origin"] == "node"
    assert versions(connection)[0]["baseline"] == baseline
    submit(web, aid, mid, action="remove")
    original = [dict(v) for v in versions(connection)]
    assert import_backup(connection, source)["corrections"] == {
        "added": 0,
        "skipped": 1,
    }
    connection.execute(m.import_batches.update().values(report={"import_revision": 7}))
    assert import_backup(connection, source)["corrections"] == {
        "added": 0,
        "skipped": 1,
    }
    import_backup(connection, backup)
    assert [dict(v) for v in versions(connection)] == original


@pytest.mark.database
def test_migrate_three_legacy_rows_then_downgrade_latest_versions(test_database):
    schema = "py_test_" + uuid4().hex
    with test_database.engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=connection, version_table_schema=schema)
            command.upgrade(config, "0008_watches")
            connection.execute(
                m.notices.insert().values(
                    id="n", url="https://example.test", title="N", kind="version"
                )
            )
            connection.execute(
                m.source_snapshots.insert().values(
                    id="s", notice_id="n", filename="f", sha256="a" * 64, html=b""
                )
            )
            connection.execute(
                m.activities.insert().values(
                    id="a",
                    notice_id="n",
                    snapshot_id="s",
                    title="A",
                    catalog_order=0,
                    needs_reanalysis=False,
                    source_fingerprint="a" * 64,
                    result_fingerprint="b" * 64,
                )
            )
            connection.execute(
                m.methods.insert().values(id="m", activity_id="a", title="Method")
            )
            old = sa.Table(
                "manual_corrections",
                sa.MetaData(),
                schema=schema,
                autoload_with=connection,
            )
            for index, field in enumerate(("steps", "limits", "costs")):
                connection.execute(
                    old.insert().values(
                        id=str(index),
                        activity_id="a",
                        method_id="m" if index < 2 else None,
                        field=field,
                        text="Old " + field,
                        source_baseline="a" * 64,
                        result_baseline="b" * 64,
                        needs_review=False,
                        legacy_baseline={
                            "version": "old",
                            "facts": [field],
                            "sources": ["Saved official prose"],
                        }
                        if index < 2
                        else None,
                    )
                )
            assert connection.scalar(sa.select(sa.func.count()).select_from(old)) == 3
            command.upgrade(config, "head")
            assert "manual_corrections" not in sa.inspect(connection).get_table_names(
                schema=schema
            )
            migrated = versions(connection)
            assert len(migrated) == 3 and all(v["origin"] == "node" for v in migrated)
            assert migrated[0]["baseline"] == {
                "version": "old",
                "facts": ["steps"],
                "sources": ["Saved official prose"],
            }
            assert migrated[-1]["baseline"] == {}
            append_version(
                connection,
                "a",
                "m",
                "steps",
                "save",
                "New",
                {"version": "now", "facts": []},
                "Method",
            )
            append_version(
                connection,
                "a",
                "m",
                "steps",
                "remove",
                "",
                {"version": "now", "facts": []},
                "Method",
            )
            assert len(versions(connection)) == 5
            command.downgrade(config, "0008_watches")
            restored = list(connection.execute(sa.select(old)).mappings())
            assert len(restored) == 3
            assert next(v for v in restored if v["field"] == "steps")["text"] == ""
            command.upgrade(config, "head")
            assert len(versions(connection)) == 3
        finally:
            transaction.rollback()
