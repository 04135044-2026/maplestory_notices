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
    calendar = web.get("/calendar")
    assert calendar.status_code == 200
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
    assert not soup.select('[name="big_number"],[name="number_label"]')
    assert "level:" not in soup.find("script", id="editor-data").text
    assert soup.select_one(".infographic-preview svg")["viewbox"] == "0 0 1080 1920"
    assert activity_note(connection, aid, now=FIXED_NOW) == before_note
    assert web.get("/calendar").text == calendar.text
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
    assert (
        submit(
            web,
            route,
            big_number="3",
            advice="保留設定",
            settings='{"steps":["改短文字"]}',
            selected_methods=[entry["methods"][0]["title"]],
        ).status_code
        == 303
    )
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
    assert "改短文字" in web.get(route).text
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


@pytest.mark.database
def test_0032_explains_upgrade_and_activity_still_opens(client):
    from alembic import command
    from alembic.config import Config

    from app.config import ROOT

    web, connection, _ = client
    aid, _, route = chosen(connection)
    schema = connection.get_execution_options()["schema_translate_map"][None]
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes.update(connection=connection, version_table_schema=schema)
    command.downgrade(config, "0032_image_rules")
    response = web.get(route)
    assert response.status_code == 200 and "0033" in response.text
    assert web.get("/activities/" + aid).status_code == 200
    assert web.get("/").status_code == 200
    assert web.get(route + "/download/svg").status_code == 503
    assert submit(web, route).status_code == 503
    command.upgrade(config, "head")
    assert web.get(route).status_code == 200


@pytest.mark.database
def test_write_guards_cover_images_and_versions(client):
    web, connection, app = client
    aid, _, route = chosen(connection)
    for read_only, headers in [
        (False, {"Origin": "https://evil.test"}),
        (False, {"Sec-Fetch-Site": "cross-site"}),
        (True, {}),
    ]:
        app.state.read_only = read_only
        for path in ("", "/upload", "/official", "/palettes"):
            assert (
                web.post(
                    route + path, data={"action": "save"}, headers=headers
                ).status_code
                == 403
            )
    assert not version_history(connection, aid)
    assert not connection.scalar(
        sa.select(sa.func.count()).select_from(m.infographic_images)
    )


@pytest.mark.database
def test_append_restore_frozen_artwork_and_sources(client, monkeypatch):
    import json
    from dataclasses import replace

    from test_infographic_storage import picture

    from app import infographic_images as images
    from app.infographic_documents import save_palette
    from app.infographic_svg import THEMES

    web, connection, _ = client
    aid, note, route = chosen(connection)
    schema = connection.get_execution_options()["schema_translate_map"][None]
    tracked = [
        t
        for t in sa.inspect(connection).get_table_names(schema=schema)
        if t.startswith("image_") or t in {"activities", "methods", "rewards"}
    ]

    def hashes():
        return {
            table: connection.execute(
                sa.text(
                    "SELECT count(*),md5(string_agg(h,'' ORDER BY h)) FROM "
                    f"(SELECT md5(row_to_json(t)::text) h "
                    f'FROM "{schema}"."{table}" t) s'
                )
            ).one()
            for table in tracked
        }

    before = hashes()
    url = "https://tw.hicdn.beanfun.com/news/image.png"
    monkeypatch.setattr(images, "official_urls", lambda *_: [url])
    monkeypatch.setattr(images, "fetch_image", lambda _: picture())
    photo = web.post(route + "/official", data={"url": url})
    assert photo.status_code == 200
    digest = photo.json()["digest"]
    upload = web.post(
        route + "/upload",
        content=picture("JPEG", "orange"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert upload.status_code == 200
    assert web.post(route + "/upload", content=picture()).json()["digest"] == digest
    images.set_default(connection, picture("JPEG", "orange"))
    save_palette(connection, "黃昏", replace(THEMES["over"], heading="abcdef"))
    for name, reason in [("  ", "空白"), (" 黃昏 ", "重複"), ("over", "重複")]:
        with pytest.raises(ValueError, match=reason):
            save_palette(connection, name, THEMES["over"])
    settings = {
        "theme": "黃昏",
        "steps": ["自己的步驟"],
        "title": "我的標題",
        "limits": ["別忘記"],
        "extra": ["補充"],
        "bottom": {"digest": digest, "zoom": 2, "x": 0.3, "height": 350},
        "opacity": 0.65,
        "blur": 2,
    }
    assert submit(web, route, settings=json.dumps(settings)).status_code == 303
    first = version_history(connection, aid)[0]
    assert first["document"]["settings"]["top"]["digest"] == upload.json()["digest"]
    assert first["document"]["snapshot"]["steps"] == ["自己的步驟"]

    def png():
        response = web.get(route + "/download/png")
        assert response.status_code == 200
        return response.content

    original = png()
    monkeypatch.setattr(images, "fetch_image", lambda _: pytest.fail("offline"))
    connection.execute(
        m.infographic_palettes.delete().where(m.infographic_palettes.c.name == "黃昏")
    )
    images.set_default(connection, picture("JPEG", "purple"))
    assert png() == original
    assert submit(web, route, settings="{}").status_code == 303
    assert png() != original
    assert (
        submit(web, route, action="restore", version_id=str(first["id"])).status_code
        == 303
    )
    history = version_history(connection, aid)
    assert len(history) == 3 and history[-1] == first
    assert history[0]["document"] == first["document"] and png() == original
    assert hashes() == before


@pytest.mark.database
def test_refresh_keeps_edits_formats_and_unmatched_selection(client, frozen_backup):
    import json

    from test_infographic import synthetic_note
    from test_infographic_storage import picture

    from app.infographic import save_version
    from app.infographic_documents import draw
    from app.infographic_images import store_image

    _, connection, _ = client
    aid, _, _ = chosen(connection)
    note = synthetic_note(rewards=0)
    note["id"] = aid
    cells = [
        [{"text": v} for v in row]
        for row in [["簽到次數", "獎勵"], ["2", "券"], ["3", "箱"]]
    ]
    note["methods"][0]["own_sources"] = [
        {"kind": "table", "source_id": "B1", "structure": {"cells": cells}}
    ]
    row = reward_choices(note)[0]
    settings = {
        "formats": {row["table"]: ["第", "次"]},
        "reward_edits": {
            row["key"]: {
                "name": "自訂券",
                "image": store_image(connection, picture("WEBP")),
            }
        },
        "steps": ["提醒"],
    }
    save_version(
        connection,
        note,
        {
            "action": ["save"],
            "settings": [json.dumps(settings)],
            "selected_rewards": [row["key"]],
        },
        [],
    )
    first = version_history(connection, aid)[0]
    expected = project_infographic(note, first)
    assert expected["rewards"][0]["label"] == "第2次"
    svg = draw(connection, expected, first).svg()
    assert "data:image/png;base64," in svg
    assert expected["choices"][1]["label"] == "第3次"
    import_backup(connection, frozen_backup)
    cells[1][1]["text"] = "不同獎勵"
    note["methods"][0]["title"] = "重拆後"
    current = version_history(connection, aid)[0]
    data = project_infographic(note, current)
    assert current == first and data["steps"] == ["提醒"]
    assert current["selected_rewards"] == data["stale"] == [row["key"]]
    assert data["rewards"][0]["name"] == "自訂券"
    assert draw(connection, data, current).svg() == svg


@pytest.mark.database
@pytest.mark.parametrize("revision", ["62dbdff", "45c194a"])
def test_legacy_reads_new_version(revision, test_database, frozen_backup, tmp_path):
    import subprocess
    import sys
    from io import BytesIO
    from zipfile import ZipFile

    from conftest import seeded_schema

    from app.config import ROOT
    from app.infographic import save_version

    archive = subprocess.check_output(
        ["git", "archive", "--format=zip", revision, "app", "eval/*.md", "eval/*.py"],
        cwd=ROOT,
    )
    with ZipFile(BytesIO(archive)) as source:
        source.extractall(tmp_path)

    def seed(connection):
        import_backup(connection, frozen_backup)
        aid, note, _ = chosen(connection)
        save_version(
            connection,
            note,
            {
                "action": ["save"],
                "advice": ["新版"],
                "settings": [
                    '{"requirements":["Lv120"],"limits":["每日一次","每週兩次","每月一次"]}'
                ],
            },
            [],
        )
        return aid

    script = """
import sys,sqlalchemy as sa
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app,search_connection
from app.periods import FIXED_NOW
from app.infographic import version_history

app=create_app(Settings(_env_file=None),clock=lambda:FIXED_NOW)
engine=sa.create_engine(sys.stdin.read())
schema,aid=sys.argv[1:]
with engine.connect() as conn:
    assert conn.scalar(sa.text("SELECT current_database()"))=="maple_test"
    conn.execution_options(schema_translate_map={None:schema})
    assert version_history(conn,aid)[0]["advice"]=="新版"
    app.dependency_overrides[search_connection]=lambda:conn
    with TestClient(app) as web:
        for suffix in ["/infographic","","/infographic/download/svg"]:
            result=web.get("/activities/"+aid+suffix)
            assert result.status_code==200
"""
    with seeded_schema(test_database, seed) as (_, _, schema, aid):
        subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", script, schema, aid],
            cwd=tmp_path,
            input=test_database.engine.url.render_as_string(hide_password=False),
            text=True,
            check=True,
            timeout=90,
        )


@pytest.mark.database
def test_default_command_and_immutable_old_default(client, tmp_path):
    import base64
    import json

    from test_infographic_storage import picture

    from app.infographic_images import default_image, image_content
    from maintenance.infographic_background import replace

    web, connection, _ = client
    aid, _, route = chosen(connection)
    path = tmp_path / "ed_img.json"
    raw = picture("JPEG", "red")
    path.write_text(
        json.dumps({"over": {"s": base64.b64encode(raw).decode("ascii")}}),
        encoding="utf8",
    )
    first = replace(connection, path)
    assert (
        first == default_image(connection) and image_content(connection, first) == raw
    )
    assert submit(web, route).status_code == 303
    previous = web.get(route + "/download/png").content
    path = tmp_path / "new.jpg"
    path.write_bytes(picture("JPEG", "blue"))
    second = replace(connection, path)
    assert first != second and default_image(connection) == second
    assert web.get(route + "/download/png").content == previous
    assert (
        version_history(connection, aid)[0]["document"]["settings"]["top"]["digest"]
        == first
    )
    path.write_bytes(b"bad")
    with pytest.raises(ValueError):
        replace(connection, path)
    assert default_image(connection) == second


@pytest.mark.database
def test_failed_image_and_invalid_settings_leave_input_intact(client):
    import json

    from test_infographic_storage import picture

    web, connection, _ = client
    aid, _, route = chosen(connection)
    assert (
        web.post(route + "/upload", content=b"x" * (10 * 1024 * 1024 + 1)).status_code
        == 413
    )
    assert web.post(route + "/upload", content=picture("GIF")).status_code == 400
    assert (
        web.post(
            route + "/official", data={"url": "https://invalid.test/x"}
        ).status_code
        == 400
    )
    for settings in [
        {"theme": "unknown"},
        {"top": {"digest": "a" * 64}},
        {"steps": ["x"] * 4},
        {"opacity": -1},
        {"formats": {"x": [""]}},
    ]:
        response = submit(web, route, settings=json.dumps(settings), advice="保留輸入")
        assert response.status_code == 400 and "保留輸入" in response.text
    assert not version_history(connection, aid)
    assert not connection.scalar(
        sa.select(sa.func.count()).select_from(m.infographic_images)
    )


@pytest.mark.database
def test_0032_legacy_version_survives_upgrade(client):
    from alembic import command
    from alembic.config import Config

    from app.config import ROOT

    web, connection, _ = client
    aid, _, route = chosen(connection)
    schema = connection.get_execution_options()["schema_translate_map"][None]
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes.update(connection=connection, version_table_schema=schema)
    command.downgrade(config, "0032_image_rules")
    connection.execute(
        m.infographic_versions.insert().values(
            activity_id=aid, **{**empty_values(), "advice": "舊版"}
        )
    )
    command.upgrade(config, "head")
    version = version_history(connection, aid)[0]
    assert version["document"] is None
    assert "舊版" in web.get(route).text
    assert submit(web, route).status_code == 303
    assert (
        submit(web, route, action="restore", version_id=str(version["id"])).status_code
        == 303
    )
    assert version_history(connection, aid)[0]["advice"] == "舊版"
    assert web.get(route + "/download/svg").status_code == 200


@pytest.mark.database
def test_preserve_manual_picks_and_frozen_marks_on_download_and_restore(
    client, monkeypatch
):
    import json
    from copy import deepcopy
    from io import BytesIO
    from zipfile import ZipFile

    from app import infographic

    web, connection, _ = client
    aid, note, route = chosen(connection)
    rows = reward_choices(note)[-5:]
    body = dict(
        settings=json.dumps(
            dict(
                requirements=["等級120以上"],
                steps=["每日任務"],
                limits=["每月一次", "不交換", "每日領取"] * 2,
                explicit_rewards=True,
            )
        ),
        selected_rewards=[r["key"] for r in rows],
    )
    assert web.post(route + "/preview", data=body).status_code == 200
    assert not version_history(connection, aid)
    assert submit(web, route, **body).status_code == 303
    first = version_history(connection, aid)[0]
    saved = first["document"]["snapshot"]
    assert saved["limits"] == ["每月一次", "不交換", "每日領取"] * 2
    assert [r["key"] for r in saved["rewards"]] == body["selected_rewards"]
    assert saved["marks"]["ranges"]["requirements"] == [[[0, 7]]]
    svg = web.get(route + "/download/svg").content
    assert b"#FFE066" in svg

    png = web.get(route + "/download/png").content
    with ZipFile(BytesIO(web.get(route + "/download/zip").content)) as z:
        assert z.read("0-full.png") == png
        assert any(f.endswith("-requirements.png") for f in z.namelist())
    assert len(version_history(connection, aid)) == 1
    before = deepcopy(first["document"])
    legacy = deepcopy(before)
    for field in ("marks", "requirements"):
        del legacy["snapshot"][field]
    legacy["settings"].pop("requirements")
    legacy["snapshot"]["level"] = "Lv120"
    legacy["settings"]["limits"] = ["舊版"]
    legacy["snapshot"]["limits"] = ["舊版"]
    old_id = connection.scalar(
        m.infographic_versions.insert()
        .values(activity_id=aid, **{**empty_values(), "document": legacy})
        .returning(m.infographic_versions.c.id)
    )
    assert web.get(route).status_code == 200
    assert web.get(route + "/download/png").status_code == 200
    assert (
        submit(web, route, action="restore", version_id=str(old_id)).status_code == 303
    )
    assert "舊版" in web.get(route + "/download/svg").text

    def changed_rules(data):
        return {**saved["marks"], "color": "000000"}

    monkeypatch.setattr(infographic, "automatic_marks", changed_rules)
    assert (
        submit(web, route, action="restore", version_id=str(first["id"])).status_code
        == 303
    )
    assert web.get(route + "/download/svg").content == svg
    assert version_history(connection, aid)[0]["document"] == before
    assert len(version_history(connection, aid)) == 4


@pytest.mark.database
def test_manual_marks_recalculate_on_color_change_and_freeze_versions(
    client, monkeypatch
):
    import json

    from app import infographic_svg

    web, connection, _ = client
    aid, _, route = chosen(connection)
    settings = dict(
        requirements=["等級120以上"],
        steps=["星星與月亮"],
        limits=["每日任務"],
        mark_edits={"steps.0": {"add": ["星星"]}, "limits": {"cancel": ["每日"]}},
    )
    assert submit(web, route, settings=json.dumps(settings)).status_code == 303
    original = version_history(connection, aid)[0]
    frozen = original["document"]["snapshot"]["marks"]
    assert frozen["ranges"]["steps"] == [[[0, 2]]]
    assert frozen["ranges"]["limits"] == [[]]
    svg = web.get(route + "/download/svg").content
    rules = infographic_svg.key_term_spans

    def updated(text, label):
        if text == "星星與月亮":
            return [(3, 5)]
        if label == "參加資格":
            return []
        return rules(text, label)

    monkeypatch.setattr(infographic_svg, "key_term_spans", updated)
    page = BeautifulSoup(web.get(route).text, "html.parser")
    editor = json.loads(page.select_one("#editor-data").string)
    assert editor["marks"] == frozen
    assert web.get(route + "/download/svg").content == svg
    settings = dict(editor["settings"], mark_color="111122")
    body = dict(settings=json.dumps(settings), base_version=str(original["id"]))
    preview = web.post(route + "/preview", data=body).json()
    assert len(version_history(connection, aid)) == 1
    assert submit(web, route, **body).status_code == 303
    current, old = version_history(connection, aid)
    assert old == original
    assert current["document"]["settings"]["mark_edits"] == settings["mark_edits"]
    marks = current["document"]["snapshot"]["marks"]
    assert marks == preview["marks"]
    assert marks["ranges"]["requirements"] == [[]]
    assert marks["ranges"]["steps"] == [[[0, 2], [3, 5]]]
    assert marks["ranges"]["limits"] == [[]]
    assert marks["color"] == "111122"
    restore = submit(web, route, action="restore", version_id=str(old["id"]))
    assert restore.status_code == 303
    assert web.get(route + "/download/svg").content == svg


@pytest.mark.database
def test_editor_preview_no_write_duplicate_and_stale_tab(client):
    import json
    import re

    web, connection, _ = client
    aid, _, route = chosen(connection)
    soup = BeautifulSoup(web.get(route).text, "html.parser")
    assert len(soup.select("[data-theme]")) == 6
    assert soup.select_one("#draft") and soup.select_one("#preview")
    body = dict(
        action="save",
        base_version="",
        settings=json.dumps(
            {
                "theme": "blood",
                "title": "草稿",
                "steps": ["試跑"],
                "explicit_rewards": True,
            }
        ),
    )
    preview = web.post(route + "/preview", data=body)
    assert preview.status_code == 200
    assert "草稿" in preview.json()["svg"]
    assert not version_history(connection, aid)
    assert submit(web, route, **body).status_code == 303

    download = web.get(route + "/download/svg").text
    assert re.sub(r"@font-face[^}]+}", "", download) == preview.json()["svg"]
    assert submit(web, route, **body).status_code == 303
    assert submit(web, route, **body, advice="舊分頁").status_code == 409
    assert len(version_history(connection, aid)) == 1


@pytest.mark.database
def test_editor_clear_fields_and_warn_on_overflow(client):
    import json

    web, connection, _ = client
    aid, _, route = chosen(connection)
    settings = dict(
        title="",
        date="",
        limits=[""],
        level="",
        steps=[""],
        explicit_rewards=True,
        theme="wood",
    )
    data = dict(action="save", settings=json.dumps(settings))
    preview = web.post(route + "/preview", data=data).json()
    assert not preview["overflow"] and '<g id="title"' not in preview["svg"]
    settings["steps"] = ["過長欄位" * 400]
    data["settings"] = json.dumps(settings)
    assert web.post(route + "/preview", data=data).json()["overflow"]
    assert submit(web, route, **data).status_code == 303
    assert len(version_history(connection, aid)) == 1


@pytest.mark.database
def test_check3_editor_errors_return_the_server_reason(client):
    web, connection, _ = client
    _, _, route = chosen(connection)
    for path, params in [
        ("/upload", {"content": b"broken"}),
        ("/official", {"data": {"url": "invalid"}}),
        ("/preview", {"data": {"preview_day": "invalid"}}),
    ]:
        response = web.post(
            route + path, headers={"Accept": "application/json"}, **params
        )
        assert response.status_code == 400
        assert response.headers["content-type"].startswith("application/json")
        assert (
            response.json()["detail"]
            == {
                "/upload": "圖片損壞或格式不符，請使用 PNG、JPEG 或 WebP",
                "/official": "請選擇這篇公告的官方圖片",
                "/preview": "請重新載入頁面以更新日期",
            }[path]
        )


@pytest.mark.database
def test_check3_save_duplicate_restore_feedback(client):
    web, connection, _ = client
    aid, _, route = chosen(connection)

    def post(**data):
        return web.post(route, headers={"Accept": "application/json"}, data=data).json()

    other = connection.scalar(
        sa.select(m.activities.c.id).where(m.activities.c.id != aid)
    )
    submit(web, f"/activities/{other}/infographic", advice="別的活動")
    saved = post(action="save", advice="第一筆")
    assert saved["message"] == "已儲存第 1 版。"
    same = post(action="save", advice="第一筆")
    assert same["version"] == saved["version"]
    assert same["message"] == "內容沒有變更，仍是第 1 版。"
    restored = post(action="restore", version_id=saved["version"])
    assert restored["version"] != saved["version"]
    assert restored["message"] == "已還原第 1 版，儲存為第 2 版。"
    page = BeautifulSoup(web.get(route).text, "html.parser")
    assert [b.text for b in page.select(".infographic-history article b")] == [
        "版本 2",
        "版本 1",
    ]
    stale = post(action="save", base_version=saved["version"], advice="較舊")
    assert stale["detail"] == "其他分頁已儲存新版，請先核對修改紀錄。"


@pytest.mark.database
def test_check3_history_uses_taipei_minutes(client):
    from app.periods import TAIPEI

    web, connection, _ = client
    aid, _, route = chosen(connection)
    submit(web, route, advice="紀錄")
    created = version_history(connection, aid)[0]["created_at"]
    history = BeautifulSoup(web.get(route).text, "html.parser").select_one(
        ".infographic-history article"
    )
    assert created.astimezone(TAIPEI).strftime("%Y/%m/%d %H:%M") in history.text


@pytest.mark.database
def test_palette_dirty_download_and_leave_warning(client, tmp_path):
    import json

    from test_image_review import render_group_page

    web, connection, _ = client
    _, _, route = chosen(connection)
    colors = dict(base="123456", main="123456", tip="ffffff")
    settings = json.dumps(dict(theme="", colors=colors))
    assert submit(web, route, settings=settings).status_code == 303
    html = web.get(route).text
    probe = """
    <script>
    const nameBox = document.getElementById('palette-name');
    const download = document.getElementById('saved-only');
    function snapshot() {
      const event = new Event('beforeunload', {cancelable:true});
      window.dispatchEvent(event);
      return [download.textContent, event.defaultPrevented];
    }
    const original = snapshot();
    nameBox.value = '晚霞';
    nameBox.dispatchEvent(new Event('input'));
    const named = snapshot();
    const color = document.querySelector('[data-color]');
    color.value = color.value === '#ffffff' ? '#000000' : '#ffffff';
    color.dispatchEvent(new Event('input'));
    const edited = snapshot();
    // Capture the state passed to the next page before the editor reloads.
    window.fetch = async () => Response.json({version:1, message:'saved'});
    history.replaceState = state => {
      parent.document.body.textContent = JSON.stringify([
        original, named, edited, state.paletteName, Boolean(state.paletteDraft)
      ]);
    };
    document.getElementById('save').click();
    </script>
    """
    page = render_group_page(html.replace("</body>", probe + "</body>"), tmp_path, 1024)
    result = json.loads(BeautifulSoup(page.stdout, "html.parser").body.get_text())
    original, named, edited, name, draft = result
    assert original == ["下載已儲存的版本", False]
    assert edited[0].startswith("目前修改尚未儲存") and edited[1]
    assert named == [original[0], True]
    assert name == "晚霞" and not draft


@pytest.mark.database
def test_stage4_palette_write_preview_and_frozen_restore(client):
    import json

    from test_infographic_storage import picture

    from app.infographic_images import store_image

    web, connection, _ = client
    aid, _, route = chosen(connection)
    endpoint = route + "/palettes"
    digest = store_image(connection, picture())
    connection.commit()
    response = web.post(
        endpoint, data=dict(action="suggest", top=json.dumps({"digest": digest}))
    )
    assert len(response.json()["suggestions"]) == 3
    colors = dict(base="123456", main="123456", tip="ffffff")

    def palette(name, action="create"):
        return web.post(
            endpoint, data=dict(action=action, name=name, colors=json.dumps(colors))
        )

    for name in (" ", " 暗紅 ", "blood"):
        assert palette(name).status_code == 400
    assert palette(" 雨天 ").json()["name"] == "雨天"
    assert palette("雨天 ").status_code == 400
    assert not version_history(connection, aid)
    settings = json.dumps(dict(theme="雨天", colors=colors))
    preview = web.post(route + "/preview", data={"settings": settings}).json()["svg"]
    assert "#123456" in preview
    assert submit(web, route, settings=settings).status_code == 303
    first = version_history(connection, aid)[0]
    svg = web.get(route + "/download/svg").content
    assert palette("雨天", "delete").status_code == 200
    assert palette("雨天", "delete").status_code == 400
    assert web.get(route + "/download/svg").content == svg
    assert (
        web.post(route + "/preview", data={"settings": settings}).json()["svg"]
        == preview
    )
    submit(web, route, settings=json.dumps({"theme": "wood"}))
    assert (
        submit(web, route, action="restore", version_id=first["id"]).status_code == 303
    )
    assert web.get(route + "/download/svg").content == svg
    history = version_history(connection, aid)
    assert len(history) == 3 and history[2] == first
