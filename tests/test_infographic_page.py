"""Append/restore, existing readers and import independence in private test schemas."""

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_discovery import web as web
from test_manual_splits import save as split_save
from test_manual_splits import split_web as split_web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_watch import client as client

from app import models as m
from app.corrections import append_version
from app.import_node import import_backup
from app.infographic import (
    empty_values,
    project_infographic,
    reward_choices,
    version_history,
)
from app.notes import activity_note
from app.periods import FIXED_NOW
from app.qa_evidence import evidence
from app.search import search_catalog


def chosen(connection):
    aid = connection.scalar(
        sa.select(m.activities.c.id)
        .join(m.facts, m.facts.c.activity_id == m.activities.c.id)
        .where(m.facts.c.kind == "steps")
    )
    note = activity_note(
        connection, aid, now=FIXED_NOW, for_display=True, for_infographic=True
    )
    return aid, note, "/activities/" + aid + "/infographic"


def submit(web, route, **values):
    return web.post(route, data={"action": "save", **values}, follow_redirects=False)


@pytest.mark.database
def test_save_restore_only_append_and_leave_other_outputs_and_tables_unchanged(client):
    web, connection, app = client
    aid, note, route = chosen(connection)
    before_note = activity_note(connection, aid, now=FIXED_NOW)
    before_search = search_catalog(connection, now=FIXED_NOW)
    before_qa = evidence(connection, activity_id=aid)
    before_html = web.get("/activities/" + aid).text
    home = web.get("/").text
    api = web.get("/api/search").json()
    before = {
        t.name: connection.scalar(sa.select(sa.func.count()).select_from(t))
        for t in (
            m.activities,
            m.rewards,
            m.facts,
            m.method_summaries,
            m.correction_versions,
            m.watches,
            m.qa_questions,
        )
    }
    assert web.get(route).status_code == 200
    assert version_history(connection, aid) == []
    choice = reward_choices(note)[0]["key"] if reward_choices(note) else None
    selected = {"selected_rewards": [choice]} if choice else {}
    assert (
        submit(
            web,
            route,
            big_number="26",
            number_label="項獎勵",
            advice="先完成任務",
            **selected,
        ).status_code
        == 303
    )
    first = version_history(connection, aid)[0]
    assert first["selected_rewards"] == ([choice] if choice else [])
    assert submit(web, route, big_number="99").status_code == 303
    assert (
        submit(web, route, action="restore", version_id=str(first["id"])).status_code
        == 303
    )
    history = version_history(connection, aid)
    assert len(history) == 3 and history[0]["big_number"] == "26"
    assert history[-1] == first
    soup = BeautifulSoup(web.get(route).text, "html.parser")
    assert soup.select_one('input[name="big_number"]')["value"] == "26"
    assert soup.select_one(".infographic-preview svg")["viewbox"] == "0 0 1080 1920"
    assert activity_note(connection, aid, now=FIXED_NOW) == before_note
    assert search_catalog(connection, now=FIXED_NOW) == before_search
    assert evidence(connection, activity_id=aid) == before_qa
    assert web.get("/").text == home and web.get("/api/search").json() == api
    assert web.get("/activities/" + aid).text == before_html
    for table in (
        m.activities,
        m.rewards,
        m.facts,
        m.method_summaries,
        m.correction_versions,
        m.watches,
        m.qa_questions,
    ):
        assert (
            connection.scalar(sa.select(sa.func.count()).select_from(table))
            == before[table.name]
        )
    app.state.read_only = True
    readonly = BeautifulSoup(web.get(route).text, "html.parser")
    assert readonly.select_one("svg") and not readonly.select("form")
    assert submit(web, route, big_number="100").status_code == 403
    assert version_history(connection, aid) == history


@pytest.mark.database
@pytest.mark.parametrize(
    "values,message",
    [
        ({"big_number": "字" * 9}, "最多 8 字"),
        ({"number_label": "字" * 13}, "最多 12 字"),
        ({"advice": "字" * 41}, "最多 40 字"),
        ({"selected_rewards": [str(i) for i in range(6)]}, "最多勾選 5 項"),
        ({"selected_rewards": ["invented"]}, "獎勵不屬於"),
    ],
)
def test_invalid_fields_are_rejected_without_truncation_or_write(
    client, values, message
):
    web, connection, _ = client
    aid, _, route = chosen(connection)
    result = submit(web, route, **values)
    assert result.status_code == 400 and message in result.text
    assert version_history(connection, aid) == []
    assert submit(web, route, action="restore", version_id="999999").status_code == 404


@pytest.mark.database
def test_cross_site_and_get_do_not_write(client):
    web, connection, _ = client
    aid, _, route = chosen(connection)
    assert (
        web.post(
            route, data={"action": "save"}, headers={"Origin": "https://evil.test"}
        ).status_code
        == 403
    )
    assert (
        web.post(
            route, data={"action": "save"}, headers={"Sec-Fetch-Site": "cross-site"}
        ).status_code
        == 403
    )
    assert web.get(route + "?action=save&big_number=2").status_code == 200
    assert version_history(connection, aid) == []
    assert web.get("/activities/not-found/infographic").status_code == 404


@pytest.mark.database
def test_import_replay_preserves_versions_and_stale_choices_can_be_removed(
    client, frozen_backup
):
    web, connection, _ = client
    aid, _, route = chosen(connection)
    old = '["old method","retired reward","group"]'
    connection.execute(
        m.infographic_versions.insert().values(
            activity_id=aid,
            **{**empty_values(), "big_number": "7", "selected_rewards": [old]},
        )
    )
    before = version_history(connection, aid)
    import_backup(connection, frozen_backup)
    assert version_history(connection, aid) == before
    soup = BeautifulSoup(web.get(route).text, "html.parser")
    assert "來源待確認" in soup.select_one(".infographic-stale").text
    assert "retired reward" not in soup.select_one("svg").text
    assert submit(web, route, big_number="8", selected_rewards=[old]).status_code == 303
    assert version_history(connection, aid)[0]["selected_rewards"] == [old]
    assert submit(web, route, big_number="8").status_code == 303
    assert version_history(connection, aid)[0]["selected_rewards"] == []
    assert version_history(connection, aid)[-1] == before[0]


@pytest.mark.database
def test_personal_fact_correction_is_shared_with_activity_display(client):
    web, connection, _ = client
    aid, note, route = chosen(connection)
    method = note["methods"][0]
    append_version(
        connection,
        aid,
        method["id"],
        "limits",
        "save",
        "手動修正後的限制",
        {},
        method["title"],
    )
    note = activity_note(
        connection, aid, now=FIXED_NOW, for_display=True, for_infographic=True
    )
    data = project_infographic(note, empty_values())
    assert "手動修正後的限制" in data["limits"]
    assert "手動修正後的限制" in web.get("/activities/" + aid).text
    assert "手動修正後的限制" in web.get(route).text


@pytest.mark.database
def test_actual_resplit_and_method_move_preserve_settings_without_cascade(split_web):
    from app.reward_class_cli import check_revision

    web, connection, _, _, _, nid = split_web
    check_revision(connection, None)
    assert split_save(web, nid).status_code == 303
    split = (
        connection.execute(
            sa.select(m.split_versions).order_by(m.split_versions.c.id.desc())
        )
        .mappings()
        .first()
    )
    entry = split["entries"][0]
    aid, mid = entry["id"], entry["methods"][0]["id"]
    route = f"/activities/{aid}/infographic"
    assert submit(web, route, big_number="3", advice="保留設定").status_code == 303
    before = version_history(connection, aid)
    assert (
        split_save(web, nid, title="第二個合成活動", method="第二個方法").status_code
        == 303
    )
    split = (
        connection.execute(
            sa.select(m.split_versions).order_by(m.split_versions.c.id.desc())
        )
        .mappings()
        .first()
    )
    parent = split["entries"][-1]["id"]
    assert (
        split_save(
            web,
            nid,
            target=mid,
            parent=parent,
            method="移動後方法",
            own=["B3"],
            shared=["B2"],
        ).status_code
        == 303
    )
    assert version_history(connection, aid) == before
    assert web.get(route).status_code == 200
    assert version_history(connection, parent) == []


@pytest.mark.database
def test_method_selection_roundtrip_stale_restore_and_validation(client):
    web, connection, app = client
    aid, note, route = chosen(connection)
    from app.infographic import method_choices

    methods = method_choices(note)
    assert submit(web, route, selected_methods=["invented"]).status_code == 400
    selected = methods[:2]
    assert submit(web, route, selected_methods=selected).status_code == 303
    first = version_history(connection, aid)[0]
    assert first["selected_methods"] == selected
    assert submit(web, route).status_code == 303
    assert version_history(connection, aid)[0]["selected_methods"] == []
    assert (
        submit(web, route, action="restore", version_id=str(first["id"])).status_code
        == 303
    )
    assert version_history(connection, aid)[0]["selected_methods"] == selected
    connection.execute(
        m.infographic_versions.insert().values(
            activity_id=aid, **{**empty_values(), "selected_methods": ["舊方法"]}
        )
    )
    connection.commit()
    html = web.get(route).text
    assert "來源待確認" in html and "舊方法" in html
    assert submit(web, route, selected_methods=["舊方法"]).status_code == 303
    assert version_history(connection, aid)[0]["selected_methods"] == ["舊方法"]


@pytest.mark.database
def test_downloads_readonly_offline_dimensions_and_no_writes(client, monkeypatch):
    import socket
    import struct
    from io import BytesIO
    from unittest.mock import Mock
    from urllib.parse import unquote
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile

    from app.infographic_svg import render_infographic

    web, connection, app = client
    aid, note, route = chosen(connection)
    app.state.read_only = True
    monkeypatch.setattr(
        socket, "create_connection", Mock(side_effect=AssertionError("network"))
    )
    before = version_history(connection, aid)
    svg = web.get(route + "/download/svg")
    assert svg.status_code == 200
    assert "attachment" in svg.headers["content-disposition"]
    preview = BeautifulSoup(web.get(route).text, "html.parser").select_one(
        ".infographic-preview svg"
    )
    assert ET.fromstring(svg.content).attrib["viewBox"] == preview["viewbox"]
    png = web.get(route + "/download/png")
    assert struct.unpack(">II", png.content[16:24]) == (1080, 1920)
    result = web.get(route + "/download/zip")
    for extension, response in (("svg", svg), ("png", png), ("zip", result)):
        disposition = response.headers["content-disposition"]
        assert f'filename="infographic-{aid}.{extension}"' in disposition
        assert unquote(disposition.split("filename*=UTF-8''")[1]) == (
            note["title"] + "." + extension
        )
    doc = render_infographic(project_infographic(note, empty_values()))
    with ZipFile(BytesIO(result.content)) as archive:
        assert archive.namelist() == [
            "0-full.png",
            *[f"{i}-{c.key}.png" for i, c in enumerate(doc.cards, 1)],
        ]
        assert archive.read("0-full.png") == png.content
        for i, card in enumerate(doc.cards, 1):
            assert struct.unpack(">II", archive.read(f"{i}-{card.key}.png")[16:24]) == (
                1080,
                card.height,
            )
    assert web.get(route + "/download/nope").status_code == 404
    assert web.get("/activities/not-found/infographic/download/png").status_code == 404
    assert version_history(connection, aid) == before
