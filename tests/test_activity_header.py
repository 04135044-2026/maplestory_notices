"""Header-only projection and independent maintainer controls."""

from copy import deepcopy

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_discovery import web as web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import Settings
from app.key_terms import highlight_key_terms
from app.main import create_app, search_connection, templates
from app.note_display import activity_header_rows


def test_maintainer_setting_and_retired_page(monkeypatch):
    monkeypatch.delenv("MAPLE_PY_MAINTAINER_TOOLS", raising=False)
    assert Settings(_env_file=None).maple_py_maintainer_tools
    monkeypatch.setenv("MAPLE_PY_MAINTAINER_TOOLS", "false")
    assert not Settings(_env_file=None).maple_py_maintainer_tools
    for enabled in [False, True]:
        html = templates.get_template("activity.html").render(
            note={
                "id": "retired",
                "title": "Retired",
                "methods": [],
                "official_url": "https://example.com",
            },
            read_only=False,
            maintainer_tools=enabled,
        )
        page = BeautifulSoup(html, "html.parser")
        assert bool(page.select('a[href$="/manage"]')) == enabled
        assert not page.select(".summary-row")


def test_header_preserves_dates_and_qualification_clauses_without_mutation():
    display = {
        "summary_rows": [
            {"label": "期間", "kind": "period", "text": "1/1；2/2\n3/3"},
            {"label": "參加資格", "text": "一般資格：Lv150；保留；進階資格：Lv250"},
        ],
        "header_eligibility": "",
    }
    before = deepcopy(display)
    rows = activity_header_rows(display)
    assert rows[0]["text"] == "1/1\n2/2\n3/3"
    assert rows[1]["text"] == "一般資格：Lv150；保留\n進階資格：Lv250"
    assert rows[1]["label"] == "參加資格"
    assert display == before  # API and infographic summary inputs remain intact.


def test_single_label_and_missing_rows():
    assert activity_header_rows({"summary_rows": [], "header_eligibility": ""}) == []
    rows = activity_header_rows(
        {"summary_rows": [], "header_eligibility": "活動資格：Lv150\n條件"}
    )
    assert rows == [{"label": "活動資格", "text": "Lv150\n條件", "eligibility": True}]


def test_levels_escape_and_skill_exclusions():
    raw = "<script> Lv150以上；Lv210~259；120 級以下；連結技能未達Lv4；技能未達40等級"
    soup = BeautifulSoup(str(highlight_key_terms(raw, "參加資格")), "html.parser")
    assert soup.get_text() == raw
    assert not soup.select("script")
    assert [s.text for s in soup.select("strong")] == [
        "Lv150以上",
        "Lv210~259",
        "120 級以下",
    ]
    for label in ["步驟", "限制", "獎勵"]:
        assert str(highlight_key_terms("Lv150以上", label)) == "Lv150以上"


def test_shared_qualification_is_highlighted_without_relabeling():
    display = {
        "summary_rows": [
            {"label": "版本共用資格", "text": "活動資格：Lv200，以帳號為單位進行"}
        ]
    }
    before = deepcopy(display)
    row = activity_header_rows(display)[0]
    assert row["label"] == "版本共用資格"
    assert row["text"] == before["summary_rows"][0]["text"]
    assert row["eligibility"]
    soup = BeautifulSoup(
        str(highlight_key_terms(row["text"], "參加資格")), "html.parser"
    )
    assert [s.text for s in soup.select("strong")] == ["Lv200", "帳號"]
    assert display == before


def test_level_before_digits_only_in_qualifications():
    raw = "入場等級250，且完成相關任務；技能等級30；連結技能未達等級40"
    soup = BeautifulSoup(str(highlight_key_terms(raw, "參加資格")), "html.parser")
    assert soup.get_text() == raw
    assert [s.text for s in soup.select("strong")] == ["等級250"]
    for label in ["步驟", "限制", "獎勵"]:
        assert str(highlight_key_terms(raw, label)) == raw


@pytest.mark.parametrize("method", ["get", "post"])
def test_disabled_manage_never_accesses_database(settings, method):
    settings.maple_py_maintainer_tools = False
    app = create_app(settings)

    def forbidden():
        pytest.fail("Disabled management must not access the database")

    app.dependency_overrides[search_connection] = forbidden
    client = TestClient(app)
    assert getattr(client, method)("/activities/example/manage").status_code == 404
    assert not app.state.read_only


def test_disabled_manage_preserves_public_actions_and_shared_outputs(web, monkeypatch):
    client, conn, _, _, app = web
    monkeypatch.setattr(conn, "commit", lambda: None)
    aid = conn.scalar(select(m.methods.c.activity_id))
    route = "/activities/" + aid
    api = client.get("/api/activities/" + aid).json()
    infographic = client.get(route + "/infographic").text
    assert client.get(route + "/manage").status_code == 200
    app.state.maintainer_tools = False
    page = BeautifulSoup(client.get(route).text, "html.parser")
    assert not page.select('a[href$="/manage"]')
    assert page.select_one('form[action="/watch"]')
    assert page.select_one('a[href="#activity-question"]')
    assert client.get("/qa").status_code == 200
    assert (
        client.post("/watch", data={"id": aid}, follow_redirects=False).status_code
        == 303
    )
    assert client.get("/api/activities/" + aid).json() == api
    assert client.get(route + "/infographic").text == infographic
