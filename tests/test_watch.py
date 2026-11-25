"""Watch parity and single-user write behavior; all SQL uses maple_test."""

import json

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import changed_backup
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import ROOT, Settings
from app.import_node import import_backup
from app.main import create_app, search_connection
from app.node_backup.prepare import prepare
from app.periods import FIXED_NOW
from app.watch import current_targets, saved_watches, watch_key
from app.writes import safe_back


def test_read_only_setting_defaults_and_environment(monkeypatch):
    monkeypatch.delenv("MAPLE_PY_READ_ONLY", raising=False)
    assert not Settings(_env_file=None).maple_py_read_only
    monkeypatch.setenv("MAPLE_PY_READ_ONLY", "true")
    settings = Settings(_env_file=None)
    assert settings.maple_py_read_only
    assert create_app(settings).state.read_only


def test_all_node_watch_keys_and_versions(frozen_backup):
    rows, _ = prepare(frozen_backup)
    actual = [
        {k: target[k] for k in ("id", "label", "version")}
        for row in rows["activity_versions"].values()
        for target in row["watch_context"]
    ]
    expected = json.loads(
        (ROOT / "tests/fixtures/node_watches.json").read_text(encoding="utf-8")
    )
    assert len(rows["activities"]) == 75
    assert len(actual) == len(expected) == 304
    assert sorted(actual, key=lambda r: r["id"]) == sorted(
        expected, key=lambda r: r["id"]
    )


@pytest.fixture
def client(imported, settings, monkeypatch):
    connection, *_ = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    # Production commits each request. Tests keep the outer schema transaction
    # and its per-test savepoint intact, so no test data can survive rollback.
    monkeypatch.setattr(connection, "commit", lambda: None)
    with TestClient(app) as client:
        yield client, connection, app


@pytest.mark.database
def test_toggle_seen_missing_and_get_is_read_only(client):
    web, connection, _ = client
    targets = current_targets(connection)
    activity = next(t for t in targets.values() if t["kind"] == "activity")
    key = activity["id"]
    for path in ("/watch", "/watch/seen", "/?watched=1", "/activities/" + key):
        assert web.get(path, params={"id": key}).status_code in (200, 405)
    assert saved_watches(connection) == {}
    assert web.post("/watch", data={"id": "missing"}).status_code == 404
    response = web.post(
        "/watch", data={"id": key, "back": "/activities/" + key}, follow_redirects=False
    )
    assert (
        response.status_code == 303
        and response.headers["location"] == "/activities/" + key
    )
    original = saved_watches(connection)[key]
    connection.execute(m.watches.update().values(seen_version="old"))
    for path in ("/watch", "/activities/" + key):
        html = web.get(path).text
        assert "關注項目的來源已更新" in html and "已看過" in html
    assert (
        web.post("/watch/seen", data={"id": key}, follow_redirects=False).status_code
        == 303
    )
    assert "關注項目的來源已更新" not in web.get("/watch").text
    assert saved_watches(connection)[key]["version"] == original["version"]
    assert (
        web.post("/watch", data={"id": key}, follow_redirects=False).status_code == 303
    )
    assert not saved_watches(connection)
    connection.execute(
        m.watches.insert().values(
            id="missing",
            kind="activity",
            label='<script>未知&"</script>',
            version="old",
            seen_version="old",
        )
    )
    html = BeautifulSoup(web.get("/watch").text, "html.parser")
    assert "來源待確認" in html.text and '<script>未知&"</script>' in html.text
    assert not html.select("script")
    assert web.post("/watch/seen", data={"id": "missing"}).status_code == 404
    assert (
        web.post("/watch", data={"id": "missing"}, follow_redirects=False).status_code
        == 303
    )
    assert not saved_watches(connection)


@pytest.mark.database
def test_reward_filters_and_buttons(client):
    web, connection, _ = client
    all_rows = web.get("/api/search", params={"type": "外觀與收藏"}).json()["results"]
    row = next(r for r in all_rows if r["kind"] == "reward")
    key = watch_key(
        row["activity_id"],
        row["method_id"],
        row["reward"]["name"],
        row["reward"]["group"],
    )
    assert (
        web.post("/watch", data={"id": key}, follow_redirects=False).status_code == 303
    )
    assert web.get("/api/search", params={"watched": "1"}).json()["count"] == 1
    params = {
        "watched": "1",
        "q": row["reward"]["name"],
        "status": row["state"],
        "type": "外觀與收藏",
    }
    assert web.get("/api/search", params=params).json()["count"] == 1
    assert (
        web.get("/api/search", params={**params, "q": "no-such-name"}).json()["count"]
        == 0
    )
    assert (
        web.get(
            "/api/search",
            params={
                **params,
                "status": "尚未開始" if row["state"] != "尚未開始" else "已結束",
            },
        ).json()["count"]
        == 0
    )
    html = BeautifulSoup(web.get("/", params=params).text, "html.parser")
    assert html.select_one(".watch-form button").text == "取消關注"
    assert not html.select("a form")
    assert not BeautifulSoup(web.get("/").text, "html.parser").select(
        'form[action="/watch"]'
    )
    assert (
        web.get("/api/search", params={"type": "外觀與收藏"}).json()["results"]
        == all_rows
    )


@pytest.mark.parametrize("path", ["/watch", "/watch/seen"])
@pytest.mark.parametrize(
    "headers,code",
    [
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Sec-Fetch-Site": ""}, 403),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://testserver"}, 404),
        ({"Sec-Fetch-Site": "same-origin"}, 404),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "https://evil.example"}, 404),
        ({"Sec-Fetch-Site": "none"}, 404),
        ({}, 404),
    ],
)
@pytest.mark.database
def test_shared_write_guard(client, path, headers, code):
    web, connection, _ = client
    assert web.post(path, data={"id": "missing"}, headers=headers).status_code == code
    assert not saved_watches(connection)


@pytest.mark.database
def test_read_only_hides_controls_and_refuses_writes(client):
    web, connection, app = client
    target = next(iter(current_targets(connection).values()))
    web.post("/watch", data={"id": target["id"]})
    connection.execute(m.watches.update().values(seen_version="old"))
    app.state.read_only = True
    for path in ("/", "/?q=椅子", "/watch", target["url"]):
        html = BeautifulSoup(web.get(path).text, "html.parser")
        assert not html.select('form[method="post"], input[name="watched"]')
    for path in ("/watch", "/watch/seen"):
        assert web.post(path, data={"id": target["id"]}).status_code == 403
    assert saved_watches(connection)[target["id"]]["seen_version"] == "old"


@pytest.mark.parametrize(
    "path", ["/", "/watch", "/activities/abc-123_", "/?q=x&watched=1"]
)
def test_return_whitelist(path):
    assert safe_back(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "//evil.example",
        "https://evil.example",
        "/watch?x=1",
        "/activities/x#y",
        "/watch\n",
        "/?q=x\r\nLocation: //evil",
        "/\\evil",
        "/api/search",
    ],
)
def test_return_rejects_other_paths(path):
    assert safe_back(path) == "/watch"


@pytest.mark.database
def test_import_watches_add_only_and_preserve_on_replay(imported):
    connection, backup, report = imported
    targets = current_targets(connection)
    key = next(iter(targets))
    incoming = {
        key: {"label": "original", "version": targets[key]["version"]},
        "lost": {"label": "missing", "version": "v1"},
    }
    source = changed_backup({"watches.json": json.dumps(incoming).encode()})
    first = import_backup(connection, source)
    assert first["watches"] == {"added": 2, "skipped": 0}
    connection.execute(
        m.watches.update()
        .where(m.watches.c.id == key)
        .values(label="local", seen_version="seen")
    )
    before = saved_watches(connection)
    assert import_backup(connection, source)["watches"] == {"added": 0, "skipped": 2}
    connection.execute(m.watches.delete().where(m.watches.c.id == "lost"))
    assert import_backup(connection, source)["watches"] == {"added": 1, "skipped": 1}
    assert saved_watches(connection)[key] == before[key]
    before = saved_watches(connection)
    # Force a full replay as well as the idempotent fast path.
    connection.execute(m.activity_versions.update().values(watch_context=sa.null()))
    connection.execute(
        m.import_batches.update().values(report={**report, "import_revision": 6})
    )
    assert import_backup(connection, source)["watches"] == {"added": 0, "skipped": 2}
    assert current_targets(connection) == targets
    import_backup(connection, backup)
    assert saved_watches(connection) == before


@pytest.mark.parametrize(
    "record",
    [None, [], {}, {"label": 1, "version": "v"}, {"label": "a", "version": None}],
)
def test_import_rejects_invalid_watch(record):
    with pytest.raises(ValueError, match="watches.json"):
        changed_backup({"watches.json": json.dumps({"id": record}).encode()})


@pytest.mark.database
def test_reimport_changed_sources_then_acknowledge(client, imported):
    web, connection, _ = client
    _, backup, _ = imported
    name = backup.json("activity-source.json")["snapshot"]
    original = backup.text(name)
    revised = original.replace("活動資格：", "活動資格：修訂後，")
    assert revised != original
    changed = changed_backup({name: revised.encode()})
    rows, _ = prepare(changed)
    current = current_targets(connection)
    updated = {
        t["id"]: t
        for row in rows["activity_versions"].values()
        for t in row["watch_context"]
    }
    keys = []
    for kind in ("activity", "reward"):
        keys.append(
            next(
                key
                for key, t in current.items()
                if t["kind"] == kind
                and key in updated
                and t["version"] != updated[key]["version"]
            )
        )
    for key in keys:
        assert (
            web.post("/watch", data={"id": key}, follow_redirects=False).status_code
            == 303
        )
    before = saved_watches(connection)
    import_backup(connection, changed)
    assert saved_watches(connection) == before
    html = web.get("/watch").text
    assert html.count("關注項目的來源已更新") == 2
    for key in keys:
        assert (
            web.post(
                "/watch/seen", data={"id": key}, follow_redirects=False
            ).status_code
            == 303
        )
        assert saved_watches(connection)[key]["version"] == before[key]["version"]
        assert saved_watches(connection)[key]["seen_version"] == updated[key]["version"]
    assert "關注項目的來源已更新" not in web.get("/watch").text


@pytest.mark.database
def test_select_counts_fixed_with_many_watches(client):
    web, connection, _ = client
    targets = current_targets(connection)
    activity = next(t for t in targets.values() if t["kind"] == "activity")
    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        counts = []
        for populated in (False, True):
            if populated:
                connection.execute(
                    m.watches.insert(),
                    [
                        {k: t[k] for k in ("id", "kind", "label", "version")}
                        | {"seen_version": t["version"]}
                        for t in targets.values()
                    ],
                )
            current = []
            for path in (
                "/",
                "/?q=椅子",
                activity["url"],
                "/api/search",
                "/api/search?watched=1",
                "/watch",
            ):
                statements.clear()
                assert web.get(path).status_code == 200
                current.append(len(statements))
            counts.append(current)
        assert counts[0] == counts[1] == [6, 6, 11, 4, 5, 2]
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)
