"""The approved retired-page branch applies to upgrades and manual splits only."""

import pytest
from bs4 import BeautifulSoup
from test_discovery import web as web
from test_manual_splits import history, save
from test_manual_splits import split_web as split_web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_rule_upgrade_command import seed

from app import main
from app.periods import FIXED_NOW
from app.rule_upgrade import apply_notice
from app.split_projection import current_rows

MESSAGE = "這個活動已不在目前版本，內容可能已併入同公告的其他活動。"


def check_page(client, aid, read_only):
    result = client.get("/activities/" + aid)
    assert result.status_code == 200
    soup = BeautifulSoup(result.text, "html.parser")
    assert MESSAGE in soup.get_text()
    assert soup.find("h1") and soup.select_one("a.official-button")
    assert not soup.select(
        ".badge,.watch-controls,.note-summary,.note-method,img,.related-notices"
    )
    assert (soup.find("a", string="管理筆記") is not None) is not read_only
    assert "缺少可引用的官方原文" not in result.text and "整理未完成" not in result.text
    assert client.get("/api/activities/" + aid).status_code == 200


@pytest.mark.parametrize("read_only", [False, True])
def test_merged_upgrade_activity_has_retired_page_in_both_modes(web, read_only):
    client, conn, _, _, app = web
    nid = seed(conn)
    apply_notice(conn, nid, FIXED_NOW)
    retired = next(a for a in current_rows(conn, nid) if not a["payload"]["method_ids"])
    app.state.read_only = read_only
    check_page(client, retired["id"], read_only)
    assert client.get("/activities/does-not-exist").status_code == 404
    if not read_only:
        assert client.get("/activities/" + retired["id"] + "/manage").status_code == 200


@pytest.mark.parametrize("read_only", [False, True])
def test_watched_manual_activity_can_retire_and_restore(split_web, read_only):
    client, conn, _, _, app, nid = split_web
    assert save(client, nid).status_code == 303
    first = history(conn, nid)[0]
    aid = first["entries"][0]["id"]
    mid = first["entries"][0]["methods"][0]["id"]
    assert (
        client.post("/watch", data={"id": aid}, follow_redirects=False).status_code
        == 303
    )
    assert save(client, nid, action="remove", target=mid).status_code == 303
    app.state.read_only = read_only
    check_page(client, aid, read_only)
    if not read_only:
        assert "來源待確認" in client.get("/watch").text
        assert client.get("/activities/" + aid + "/manage").status_code == 200
    app.state.read_only = False
    assert (
        save(client, nid, action="restore", version=str(first["id"])).status_code == 303
    )
    app.state.read_only = read_only
    restored = client.get("/activities/" + aid)
    assert restored.status_code == 200 and MESSAGE not in restored.text
    assert BeautifulSoup(restored.text, "html.parser").select(".note-method")


def test_missing_watch_data_for_active_activity_is_not_hidden(web, monkeypatch):
    client, conn, *_ = web
    nid = seed(conn)
    aid = current_rows(conn, nid)[0]["id"]
    monkeypatch.setattr(main, "current_targets", lambda connection: {})
    with pytest.raises(KeyError):
        client.get("/activities/" + aid)
