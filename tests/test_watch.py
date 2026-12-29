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
from app.search import search_catalog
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
    assert [s.get("src") for s in html.select("script")] == ["/admin.js"]
    assert not html.script.text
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
def test_import_rejects_invalid_watch(record, frozen_backup):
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
    assert (
        len(
            BeautifulSoup(html, "html.parser").select(
                '.card-watch-controls [aria-label="關注項目的來源已更新"]'
            )
        )
        == 2
    )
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
                response = web.get(path)
                assert response.status_code == 200
                if path == "/watch":
                    assert len(
                        BeautifulSoup(response.text, "html.parser").select(
                            ".result-with-watch"
                        )
                    ) == (len(targets) if populated else 0)
                current.append(len(statements))
            counts.append(current)
        # Keyword searches and activity HTML add two fixed image review reads.
        # Home includes five SELECTs for the shared calendar week.
        assert counts[0] == counts[1] == [22, 24, 18, 15, 16, 18]
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


@pytest.mark.database
def test_watch_grid_uses_search_rows_order_and_appends_missing_cards(client):
    from test_search import case_periods, seed_search_case

    web, connection, app = client
    claim_id, _ = seed_search_case(
        connection,
        "watch-claim",
        "Claim period activity",
        "Claim method",
        case_periods(
            start="2026-09-01",
            end="2026-10-20",
            claim={
                "source": {"id": "claim-date", "text": "Claim until 2026/10/30"},
                "start": {"date": "2026-10-21", "exact": None},
                "end": {"date": "2026-10-30", "exact": None},
            },
        ),
        [],
    )
    # Put claimable first in catalog order so state priority must reorder it.
    connection.execute(
        m.activities.update()
        .where(m.activities.c.id == claim_id)
        .values(catalog_order=-1)
    )
    targets = current_targets(connection)
    activities = search_catalog(connection, now=FIXED_NOW)
    chosen = [
        next(row for row in activities if row["state"] == state)
        for state in ("已結束", "仍可領獎", "進行中")
    ]
    reward = next(
        row
        for row in search_catalog(connection, "椅子", now=FIXED_NOW)
        if row["kind"] == "reward"
    )
    keys = [row["activity_id"] for row in chosen] + [
        watch_key(
            reward["activity_id"],
            reward["method_id"],
            reward["reward"]["name"],
            reward["reward"]["group"],
        )
    ]
    for key in keys:
        target = targets[key]
        connection.execute(
            m.watches.insert().values(
                **{k: target[k] for k in ("id", "kind", "label", "version")},
                seen_version="old",
            )
        )
    connection.execute(
        m.watches.insert().values(
            id="missing-card",
            kind="reward",
            label='<script>失去來源&"</script>',
            version="old",
            seen_version="old",
        )
    )
    expected = search_catalog(connection, now=FIXED_NOW, watched=True, for_display=True)
    ranks = {
        state: i
        for i, state in enumerate(
            ("進行中", "仍可領獎", "尚未開領", "尚未開始", "時間待確認", "已結束")
        )
    }
    assert [ranks[row["state"]] for row in expected] == sorted(
        ranks[row["state"]] for row in expected
    )
    page = BeautifulSoup(web.get("/watch").text, "html.parser")
    cards = page.select(".results > .result-with-watch")
    assert "共 5 個關注項目" in page.text
    assert len(cards) == 5
    assert [
        card.select_one('form[action="/watch"] input[name=id]')["value"]
        for card in cards
    ] == [row["watch"]["id"] for row in expected] + ["missing-card"]
    for card, row in zip(cards, expected, strict=False):
        assert card.select_one("a.result-card")["href"] == row["url"]
        assert (
            card.select_one(".result-state")
            .text.strip()
            .endswith(row["participation_text"])
        )
        assert (
            card.select_one(".source").text.strip() == "來源 · " + row["source_title"]
        )
        assert card.select_one("input[name=back]")["value"] == "/watch"
        assert len(card.select('form[action="/watch"]')) == 1
        assert not card.select("a form")
        assert card.select_one('form[action="/watch/seen"]')
    missing = cards[-1]
    assert missing.select_one(".badge").text == "獎勵"
    assert missing.select_one("h2").text == '<script>失去來源&"</script>'
    assert missing.select_one(".result-state").text == "來源待確認"
    assert not missing.select("a, script")
    assert missing.select_one('form[action="/watch"] button').text == "取消關注"
    assert not missing.select('form[action="/watch/seen"]')
    search_page = BeautifulSoup(web.get("/?watched=1").text, "html.parser")
    assert [
        card.select_one("input[name=id]")["value"]
        for card in search_page.select(".result-with-watch:has(.watch-form)")
    ] == [row["watch"]["id"] for row in expected if row["kind"] == "reward"]
    app.state.read_only = True
    response = web.get("/watch")
    assert response.status_code == 404
    read_only = BeautifulSoup(response.text, "html.parser")
    assert not read_only.select(".result-with-watch")
    assert not read_only.select("form")
    assert not read_only.select('.card-watch-controls [role="status"]')


@pytest.mark.database
def test_read_only_ignores_watch_filter_and_never_reads_private_watches(
    client, monkeypatch
):
    web, connection, app = client
    targets = current_targets(connection)
    reward = next(
        row
        for row in search_catalog(connection, "椅子", now=FIXED_NOW)
        if row["kind"] == "reward"
    )
    keys = [
        reward["activity_id"],
        watch_key(
            reward["activity_id"],
            reward["method_id"],
            reward["reward"]["name"],
            reward["reward"]["group"],
        ),
    ]
    for key in keys:
        target = targets[key]
        connection.execute(
            m.watches.insert().values(
                **{k: target[k] for k in ("id", "kind", "label", "version")},
                seen_version="old",
            )
        )
    connection.execute(
        m.watches.insert().values(
            id="private-missing",
            kind="reward",
            label="PRIVATE_WATCH_LABEL",
            version="old",
            seen_version="old",
        )
    )
    assert "來源已更新" in web.get("/?q=椅子").text
    assert (
        "關注項目的來源已更新" in web.get("/activities/" + reward["activity_id"]).text
    )
    app.state.read_only = True

    def forbidden(*args, **kwargs):
        pytest.fail("Read-only pages must not load personal watches or watch contexts")

    monkeypatch.setattr("app.search.saved_watches", forbidden)
    monkeypatch.setattr("app.search.current_targets", forbidden)
    monkeypatch.setattr("app.main.saved_watches", forbidden)
    monkeypatch.setattr("app.main.current_targets", forbidden)
    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        statements.append(statement)

    def read(path, count, **kwargs):
        statements.clear()
        response = web.get(path, **kwargs)
        assert response.status_code == 200
        assert len(statements) == count
        assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
        return response

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        for path in ("/", "/?q=椅子", "/activities/" + reward["activity_id"]):
            # Search includes terminology, class and slot snapshots; notes do not.
            response = read(
                path,
                14
                if path.startswith("/activities/")
                else (22 if "?q=" in path else 20),
            )
            html = BeautifulSoup(response.text, "html.parser")
            assert not html.select(
                'a[href="/watch"], form[method="post"], input[name="watched"]'
            )
            for private_text in (
                "我的關注",
                "來源已更新",
                "card-watch-controls",
                "has-watch-controls",
                "has-watch-updates",
                "PRIVATE_WATCH_LABEL",
            ):
                assert private_text not in response.text
        for params in (
            {},
            {"q": "椅子"},
            {"q": "椅子", "status": reward["state"], "type": reward["reward"]["type"]},
        ):
            extra = 2 if params.get("q") and not params.get("type") else 0
            plain_html = read("/", 20 + extra, params=params)
            watched_html = read("/", 20 + extra, params={**params, "watched": "1"})
            assert watched_html.text == plain_html.text
            plain_api = read("/api/search", 15 + extra, params=params).json()
            watched_api = read(
                "/api/search",
                15 + extra,
                params={**params, "watched": "1"},
            ).json()
            assert watched_api == plain_api

            def check_keys(value):
                if isinstance(value, dict):
                    assert not (
                        set(value)
                        & {
                            "watch",
                            "watched",
                            "watch_context",
                            "seen_version",
                            "saved",
                            "changed",
                        }
                    )
                    for child in value.values():
                        check_keys(child)
                elif isinstance(value, list):
                    for child in value:
                        check_keys(child)

            check_keys(watched_api)
        statements.clear()
        hidden = web.get("/watch")
        assert hidden.status_code == 404
        assert hidden.headers["content-type"].startswith("text/html")
        assert "找不到這個頁面" in hidden.text
        assert "我的關注" not in hidden.text
        assert not statements
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


@pytest.mark.database
def test_empty_watch_page_keeps_empty_message_and_count(client):
    web, _, _ = client
    page = BeautifulSoup(web.get("/watch").text, "html.parser")
    assert "共 0 個關注項目" in page.text
    assert "目前沒有關注項目。" in page.text
    assert not page.select(".result-with-watch, form")
