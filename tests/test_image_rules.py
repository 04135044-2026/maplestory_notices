"""Rule provenance and manual state are explicit, never inferred from old groups."""

from copy import deepcopy

import sqlalchemy as sa
from test_image_review import web as web
from test_image_text import URL, fake_cli, picture
from test_image_text import image_engine as image_engine

from app import image_rules as r
from app.image_jobs import ImageWorker, images


def classified(group="appearance", rule_id="3"):
    return {
        "data": {
            "group": group,
            "title": None,
            "useful": group == "text",
            "rule_id": rule_id,
            "pending": False,
        }
    }


def test_unknown_provenance_never_conflicts():
    old = {"manual": True, "data": {"group": "text", "title": "Saved"}}
    changed = r.manual_change(old, "unused", "Saved")
    assert r.conflict(changed) is None
    merged = r.merge_result(old, classified(), {"id": 1, "rules": r.INITIAL})
    assert merged["data"]["group"] == "text"
    assert merged["data"]["title"] == "Saved"
    assert r.conflict(merged) is None
    assert merged["applied_rule"]["id"] == "3"
    assert r.conflict(r.manual_change(merged, "unused", "Saved")) == "3"


def test_undo_restores_automatic_state_and_keeps_history():
    original = r.merge_result({}, classified(), {"id": 1, "rules": r.INITIAL})
    changed = r.manual_change(original, "unused", "")
    assert r.conflict(changed) == "3"
    restored = r.undo(changed)
    assert restored["data"] == original["data"]
    assert restored["manual_group"] is False
    assert not restored["manual"]
    assert len(restored["history"]) == 2
    assert r.conflict(restored) is None
    updated = r.merge_result(
        restored, classified("text", "1"), {"id": 2, "rules": r.INITIAL}
    )
    assert updated["data"]["group"] == "text"
    assert updated["rule_version"] == 2


def test_animation_pending_and_independent_title_protection():
    old = {"manual": True, "data": {"group": "unused", "title": ""}}
    result = classified()
    result["data"]["title"] = "Official reward"
    value = r.merge_result(old, result, {"id": 1, "rules": r.INITIAL}, animated=True)
    assert value["data"]["group"] == "unused"
    assert value["data"]["title"] == "Official reward"
    assert value["auto_title"] and value["pending"]
    saved = r.manual_change(value, "appearance", "My title")
    assert not saved["pending"]
    assert saved["manual_title"]
    result["data"]["title"] = "Other reward"
    assert (
        r.merge_result(saved, result, {"id": 2, "rules": r.INITIAL})["data"]["title"]
        == "My title"
    )


def test_versions_reclassify_once_and_keep_outputs(image_engine):
    calls = []

    def cli(*args, **kwargs):
        calls.append(kwargs)
        return fake_cli(*args, **kwargs)

    worker = ImageWorker(image_engine, enabled=True, fetch=lambda u: picture(), cli=cli)
    with image_engine.begin() as c:
        r.versions.create(c, checkfirst=True)
        c.execute(r.versions.insert().values(rules=r.INITIAL))
    worker.run(worker.create([URL], "reclassify"))
    worker.run(worker.create([URL], "reclassify"))
    assert len(calls) == 1
    with image_engine.begin() as c:
        c.execute(r.versions.insert().values(rules=r.INITIAL))
        expected_version = r.current(c)["id"]
        c.execute(
            images.update().values(
                claude={"data": {"saved": True}}, codex={"data": {"saved": True}}
            )
        )
    worker.run(worker.create([URL], "reclassify"))
    assert len(calls) == 2
    with image_engine.connect() as c:
        value = c.execute(sa.select(images)).mappings().one()
        assert value["classification"]["rule_version"] == expected_version
        assert value["claude"] == value["codex"] == {"data": {"saved": True}}


def test_tiny_animation_equipment_and_manual_race(image_engine, monkeypatch):
    from app import image_jobs

    monkeypatch.setattr(
        image_jobs,
        "name_context",
        lambda c, u: {"equipment": "equipment" in u, "candidates": []},
    )
    calls = []

    def cli(*args, **kwargs):
        calls.append(args)
        return fake_cli(*args, **kwargs)

    worker = ImageWorker(
        image_engine,
        enabled=True,
        fetch=lambda u: picture(animated=True, size=(30, 30)),
        cli=cli,
    )
    worker.run(worker.create([URL], "reclassify"))
    assert not calls
    with image_engine.begin() as c:
        value = c.scalar(sa.select(images.c.classification))
        assert value["applied_rule"]["id"] == "5"
        assert value["pending"]
        c.execute(images.update().values(classification=None))
    worker.run(worker.create([URL + "?equipment"], "reclassify"))
    assert len(calls) == 1
    import io

    from PIL import Image

    assert Image.open(io.BytesIO(calls[0][1])).n_frames == 1


def test_conflict_immediate_undo_and_rule_preview(web, image_engine, monkeypatch):
    from bs4 import BeautifulSoup

    client, app, _ = web
    with image_engine.begin() as c:
        c.execute(
            images.update().values(
                classification=r.merge_result({}, classified(), r.current(c))
            )
        )
        old_version = r.current(c)["id"]
    result = client.post(
        "/image-text/action",
        data={"action": "group", "sha": "a", "group": "unused", "title": ""},
        headers={"Accept": "application/json"},
    )
    assert result.status_code == 200
    assert result.json()["conflict"] == "3"
    page = BeautifulSoup(client.get("/image-text").text, "html.parser")
    assert page.select_one("[data-rule-conflict]").get("hidden") is None
    response = client.post(
        "/image-text/action",
        data={"action": "undo_group", "sha": "a"},
        headers={"Accept": "application/json"},
    )
    assert response.json()["group"] == "appearance"
    with image_engine.connect() as c:
        assert not c.scalar(sa.select(images.c.classification))["manual_group"]
    proposed = deepcopy(r.INITIAL)
    proposed[2]["description"] = "New category description"
    monkeypatch.setattr(r, "propose", lambda description, rules: proposed)
    preview = client.post(
        "/image-text/action", data={"action": "rule_preview", "description": "Update"}
    )
    assert preview.status_code == 200
    with image_engine.connect() as c:
        assert r.current(c)["id"] == old_version
    page = BeautifulSoup(preview.text, "html.parser")
    form = {e["name"]: e["value"] for e in page.select("input[name]")}
    form["action"] = "rule_confirm"
    assert client.post("/image-text/action", data=form).status_code == 200
    with image_engine.connect() as c:
        assert r.current(c)["rules"] == proposed
    assert client.post("/image-text/action", data=form).status_code == 400


def test_rule_failure_and_0031_fallback(web, image_engine, monkeypatch):
    client, _, _ = web

    def failed(*args):
        raise ValueError("Failed")

    monkeypatch.setattr(r, "propose", failed)
    with image_engine.connect() as c:
        before = r.current(c)
    assert (
        client.post(
            "/image-text/action",
            data={"action": "rule_preview", "description": "Change"},
        ).status_code
        == 400
    )
    with image_engine.begin() as c:
        assert r.current(c) == before
        r.versions.drop(c)
    assert client.get("/image-text").status_code == 200
    assert (
        client.post(
            "/image-text/action",
            data={"action": "rule_preview", "description": "Change"},
        ).status_code
        == 400
    )


def test_official_method_names_are_scoped_and_indexed():
    from app.image_names import context, index

    blocks = [
        {"method_id": "a", "text": "新裝備", "structure": {"images": ["one"]}},
        {
            "method_id": "a",
            "text": "",
            "structure": {"rows": [["Reward", "Reward"], ["Other"]]},
        },
        {
            "method_id": "b",
            "text": "",
            "structure": {"images": ["two"], "rows": [["Unrelated"]]},
        },
    ]
    blocks[0]["reward_names"] = ["Reward", "Other"]
    blocks[2]["reward_names"] = ["Unrelated"]
    indexed = index(blocks)
    assert context(None, "one", indexed) == {
        "candidates": ["Reward", "Other"],
        "equipment": True,
    }
    assert context(None, "two", indexed)["candidates"] == ["Unrelated"]
    assert context(None, "unknown", indexed)["candidates"] == []


def test_pending_choice_same_group_protects_and_conflict_undo_ignores_rename():
    value = r.merge_result(
        {}, classified(), {"id": 1, "rules": r.INITIAL}, animated=True
    )
    value = r.manual_change(value, "appearance", "", confirm_group=True)
    assert value["manual_group"] and not value["pending"]
    changed = r.manual_change(value, "unused", "")
    renamed = r.manual_change(changed, "unused", "Renamed")
    restored = r.undo(renamed, group_only=True)
    assert restored["data"]["group"] == "appearance"
    assert restored["manual_group"]


def test_concurrent_manual_change_wins(image_engine):
    import hashlib

    payload = picture()
    sha = hashlib.sha256(payload).hexdigest()
    saved = {"manual": True, "data": {"group": "unused", "title": "Saved"}}

    def cli(*args, **kwargs):
        with image_engine.begin() as c:
            c.execute(images.insert().values(sha256=sha, classification=saved))
        return fake_cli(*args, **kwargs)

    worker = ImageWorker(image_engine, enabled=True, fetch=lambda u: payload, cli=cli)
    worker.run(worker.create([URL], "reclassify"))
    with image_engine.connect() as c:
        assert c.scalar(sa.select(images.c.classification)) == saved
