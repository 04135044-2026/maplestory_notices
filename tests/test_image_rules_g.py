from pathlib import Path

import pytest
import sqlalchemy as sa
from test_image_review import web as web
from test_image_rules import classified
from test_image_text import image_engine as image_engine

from app import image_rules as r
from app.image_jobs import ImageWorker, images


def test_rule_error_retains_draft_and_stale_preview(web, monkeypatch):
    client, _, worker = web
    monkeypatch.setattr(
        r, "propose", lambda *args: (_ for _ in ()).throw(ValueError("failed"))
    )
    response = client.post(
        "/image-text/action",
        data={"action": "rule_preview", "description": "Keep this draft"},
    )
    assert response.status_code == 400
    assert "<textarea" in response.text and "Keep this draft" in response.text
    response = client.post(
        "/image-text/action",
        data={"action": "rule_confirm", "payload": "{}", "signature": "bad"},
    )
    assert response.status_code == 400 and "<textarea" in response.text


def test_preview_filters_changes_and_releases_transaction(
    web, image_engine, monkeypatch
):
    from copy import deepcopy

    from bs4 import BeautifulSoup

    client, _, worker = web
    with image_engine.begin() as c:
        c.execute(
            images.update().values(
                classification=r.merge_result({}, classified(), r.current(c))
            )
        )
    baseline = image_engine.pool.checkedout()

    def propose(*args):
        assert image_engine.pool.checkedout() == baseline
        rules = deepcopy(r.INITIAL)
        rules[0]["description"] = "Updated category"
        return rules

    monkeypatch.setattr(r, "propose", propose)
    page = client.post(
        "/image-text/action",
        data={"action": "rule_preview", "description": "Change first category"},
    )
    assert page.status_code == 200
    soup = BeautifulSoup(page.text, "html.parser")
    assert not soup.select("img")
    assert "Updated category" in page.text and "Claude" in page.text


def test_tiny_current_group_and_deleted_rule(image_engine):
    from copy import deepcopy

    from test_image_text import URL, fake_cli, picture

    rules = deepcopy(r.INITIAL)
    rules[-1]["group"] = "appearance"
    calls = []

    def cli(*args, **kwargs):
        calls.append(kwargs)
        return fake_cli(*args, **kwargs)

    worker = ImageWorker(
        image_engine, enabled=True, fetch=lambda u: picture(size=(30, 30)), cli=cli
    )
    with image_engine.begin() as c:
        c.execute(r.versions.insert().values(rules=rules))
    worker.run(worker.create([URL], "reclassify"))
    with image_engine.begin() as c:
        assert (
            c.scalar(sa.select(images.c.classification))["data"]["group"]
            == "appearance"
        )
        c.execute(r.versions.insert().values(rules=rules[:-1]))
    worker.run(worker.create([URL], "reclassify"))
    assert len(calls) == 1


def test_g1():
    old = {"data": {"group": "appearance", "title": "Saved reward"}}
    assert (
        r.merge_result(old, classified(), {"id": 2, "rules": r.INITIAL})["data"][
            "title"
        ]
        == "Saved reward"
    )


def test_g2():
    from app.image_names import index

    blocks = [
        {
            "method_id": "a",
            "text": "Reward outside table",
            "structure": {"images": ["u"], "rows": [["數量", "123"]]},
            "reward_names": ["Reward", "Missing"],
        }
    ]
    assert index(blocks)["u"]["candidates"] == ["Reward"]


def test_g4():
    value = r.merge_result(
        {}, classified("appearance", "2"), {"id": 1, "rules": r.INITIAL}
    )
    assert (
        r.conflict(r.manual_change(value, "appearance", "", confirm_group=True)) is None
    )
    assert r.conflict(r.manual_change(value, "unused", "")) == "2"


def test_g5():
    value = r.merge_result({}, classified(), {"id": 1, "rules": r.INITIAL})
    value = r.manual_change(value, "unused", "Saved")
    value = r.merge_result(
        value, classified("unused", "2"), {"id": 2, "rules": r.INITIAL}
    )
    assert r.conflict(value) is None
    assert value["data"]["title"] == "Saved"
    assert 'and classification.get(\n                "manual_title"' not in Path(
        "app/image_jobs.py"
    ).read_text("utf8")


def test_g6():
    value = r.merge_result(
        {}, classified(), {"id": 1, "rules": r.INITIAL}, animated=True
    )
    value = r.undo(r.manual_change(value, "unused", "Saved"))
    assert value["pending"]
    with pytest.raises(ValueError):
        r.undo(value)


def test_g7():
    value = r.merge_result({}, classified(), {"id": 1, "rules": r.INITIAL})
    value = r.manual_change(r.manual_change(value, "unused", ""), "unused", "Saved")
    value = r.undo(value, group_only=True)
    assert value["data"]["title"] == "Saved" and value["manual_title"]


@pytest.mark.parametrize(
    "marker",
    [
        "showConflictNotice",
        "已設為例外",
        "scrollIntoView",
        "data-rule-editor",
        "整理中",
    ],
)
def test_g3_g8_g9_g11(marker):
    assert marker in Path("app/static/image-review.js").read_text("utf8")


def test_g10():
    assert "rule_error" in Path("app/image_routes.py").read_text("utf8")


def test_g12_g13():
    preview = Path("app/templates/image_rule_preview.html").read_text("utf8")
    home = Path("app/templates/image_text.html").read_text("utf8")
    assert (
        "原本" in preview
        and "改成" in preview
        and "Claude" in preview
        and "unknown" in preview
    )
    assert "version.created_at" in home and "version.id != rules.id" in home


def test_g14():
    assert '"rule_id": "5"' not in Path("app/image_jobs.py").read_text("utf8")


def test_old_rule_time_uses_taipei_minutes(web, image_engine):
    from datetime import UTC, datetime

    client, _, _ = web
    with image_engine.begin() as connection:
        r.versions.create(connection, checkfirst=True)
        connection.execute(
            r.versions.insert().values(
                rules=r.INITIAL,
                created_at=datetime(2026, 12, 28, 17, 45, 17, 282248, UTC),
            )
        )
        connection.execute(r.versions.insert().values(rules=r.INITIAL))
    assert "2026-12-29 01:45</h3>" in client.get("/image-text").text
