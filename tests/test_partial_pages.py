"""Page enhancements retain ordinary forms and server-rendered HTML."""

import json
import os
from pathlib import Path

import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_qa_history import add
from test_reward_class_page import classes as classes
from test_site_qa import web as web
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards
from test_watch import client as client

from app import models as m


def export(group, pages):
    output = os.environ.get("PARTIAL_PAGES_DIR")
    if not output:
        return
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for index, (url, html) in enumerate(pages):
        filename = f"{group}-{index}.html"
        (out / filename).write_text(html, encoding="utf-8")
        manifest.append(dict(url=url, file=filename))
    (out / f"{group}-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def assert_partial(client, urls, selector, kind):
    pages = []
    for url in urls:
        response = client.get(url)
        assert response.status_code == 200
        assert (
            response.text == client.get(url, headers={"Sec-Fetch-Dest": "empty"}).text
        )
        soup = BeautifulSoup(response.text, "html.parser")
        assert soup.select_one('script[defer][src="/partial.js"]')
        assert soup.select_one(selector)
        form = soup.select_one(f'form[data-partial="{selector}"]')
        assert form["method"] == "get" and form["action"] == url.split("?")[0]
        assert form["data-loading"] == kind
        for link in soup.select(f'a[data-partial="{selector}"]'):
            assert client.get(link["href"]).status_code == 200
        pages.append((url, response.text))
    return pages


def test_qa_partial_history_keeps_question_and_normal_post(web):
    for index in range(23):
        add(web, f"q{index:02}", "椅子" if index % 2 else "其他")
    pages = assert_partial(
        web.client, ["/qa", "/qa?q=椅子", "/qa?page=2"], "#qa-history", "chat"
    )
    soup = BeautifulSoup(pages[0][1], "html.parser")
    form = soup.select_one("form.qa-form")
    assert form["action"] == "/qa" and form["method"] == "post"
    assert form["data-loading"] == "chat-search" and not form.get("data-partial")
    assert {field["name"] for field in form.select("[name]")} == {
        "question",
        "include_all",
    }
    assert soup.select_one(".qa-purpose")
    assert len(soup.select('[data-qa-example][type="button"]')) == 2
    activity = web.client.get("/activities/" + web.context["activity_id"])
    assert BeautifulSoup(activity.text, "html.parser").select_one(
        'form.qa-form[data-loading="chat-search"]'
    )
    export("qa", pages)


def test_reward_partial_filters_keep_editor_posts(classes):
    insert_rewards(classes.conn, [f"椅子{index:02}" for index in range(53)])
    pages = assert_partial(
        classes.client,
        ["/rewards/classes", "/rewards/classes?q=椅子01", "/rewards/classes?page=2"],
        "#reward-classes",
        "chest",
    )
    soup = BeautifulSoup(pages[0][1], "html.parser")
    assert soup.select('form[method="post"]')
    assert not soup.select('form[method="post"][data-partial]')
    export("reward", pages)


def test_watch_response_controls_and_single_write(client):
    client, conn, app = client
    url = "/?q=椅子"
    before = client.get(url)
    soup = BeautifulSoup(before.text, "html.parser")
    controls = soup.select_one("[data-watch-id]")
    assert controls
    key = controls["data-watch-id"]
    conn.execute(m.watches.delete())
    before = client.get(url)
    writes = []

    def capture(_conn, _cursor, statement, *_):
        if ".watches " in statement and statement.lstrip().upper().startswith(
            ("INSERT INTO", "DELETE FROM")
        ):
            writes.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        response = client.post("/watch", data={"id": key, "back": url})
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)
    assert response.status_code == 200 and len(writes) == 1
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.watches)) == 1
    saved = BeautifulSoup(response.text, "html.parser").select_one(
        f'[data-watch-id="{key}"]'
    )
    assert saved.button.text == "取消關注"
    conn.execute(m.watches.update().values(seen_version="old"))
    changed = client.get(url)
    watched = client.get(url + "&watched=1")
    assert "來源已更新" in changed.text
    unsaved = client.post("/watch", data={"id": key, "back": url})
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.watches)) == 0
    assert (
        BeautifulSoup(unsaved.text, "html.parser")
        .select_one(f'[data-watch-id="{key}"]')
        .button.text
        == "關注獎勵"
    )
    export(
        "watch",
        [
            (url, before.text),
            ("/saved", response.text),
            ("/changed", changed.text),
            (url + "&watched=1", watched.text),
        ],
    )
    app.state.read_only = True
    assert not BeautifulSoup(client.get(url).text, "html.parser").select(
        "[data-watch-id]"
    )


def test_discovery_check_only_adds_submit_animation(web):
    response = web.client.get("/discover")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    form = soup.select_one('form[action="/discover/check"]')
    assert form["method"] == "post" and form["data-loading"] == "notice"
    assert not soup.select("[data-partial]")
    export("discover", [("/discover", response.text)])
