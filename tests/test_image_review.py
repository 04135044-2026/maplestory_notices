"""Human review contracts; downloads and subscription calls are always fake."""

import copy
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from test_image_text import fake_cli, picture
from test_image_text import image_engine as image_engine

from app.config import Settings
from app.db import Database
from app.image_jobs import ImageWorker, differences, images
from app.image_review import append, latest, public_content, quantity, urls, versions
from app.main import create_app, search_connection

URL = "https://tw.hicdn.beanfun.com/review.png"


def content():
    data = fake_cli("claude", b"", "image/png")["data"]
    data["rows"] = [
        dict(
            name="商品",
            pack="10",
            price="100",
            currency="硬幣",
            limit="5",
            limit_marker="M",
            section=None,
        )
    ]
    return data


def test_versions_sha_replacement_and_unused(image_engine):
    with image_engine.begin() as c:
        c.execute(urls.insert().values(url=URL, sha256="a"))
        assert public_content(c) == {}
        append(c, "a", content())
        c.execute(urls.insert().values(url=URL + "?shared", sha256="a"))
        assert len(public_content(c)) == 2
        append(c, "a", unused=True)
        assert public_content(c) == {}
        append(c, "a", content())
        c.execute(urls.update().where(urls.c.url == URL).values(sha256="b"))
        assert URL not in public_content(c)
        assert len(list(c.execute(sa.select(versions)))) == 3
        assert latest(c)["a"]["content"] == content()


def test_quantity_and_order():
    assert quantity({}) == "圖上未標示"
    assert quantity({"limit": "28", "limit_marker": "W"}) == "剩餘 28（世界共用）"
    assert quantity({"limit": "5", "limit_marker": "M"}) == "剩餘 5（帳號共用）"
    assert quantity({"limit": "0"}) == "0"
    a = content()
    b = copy.deepcopy(a)
    a["rows"].append({**a["rows"][0], "name": "另一件"})
    b["rows"] = a["rows"][::-1]
    assert differences(a, b) == []
    b["rows"][0] = {**b["rows"][0], "name": "錯字"}
    assert differences(a, b)


def test_real_order_fixtures_keep_spelling_and_missing_digits():
    samples = json.loads(
        (Path(__file__).parent / "fixtures/image_order_review.json").read_text("utf8")
    )
    for name in ("016", "068", "069"):
        assert not differences(samples[name]["claude"], samples[name]["codex"])
    assert differences(samples["044"]["claude"], samples["044"]["codex"]) == [
        "/unreadable"
    ]
    for name in ("059", "060", "063", "092"):
        assert differences(samples[name]["claude"], samples[name]["codex"])


@pytest.fixture
def web(image_engine, monkeypatch):
    from app import image_routes

    monkeypatch.setattr(image_routes, "inventory", lambda c, now: {URL: "activity"})
    settings = Settings(
        _env_file=None,
        image_text_enabled=True,
        maple_py_database_url=None,
        maple_test_database_url=None,
    )
    app = create_app(settings, database=Database())
    worker = ImageWorker(
        image_engine, enabled=True, fetch=lambda u: picture(), cli=fake_cli
    )
    app.state.image_worker = worker
    with image_engine.begin() as c:
        c.execute(urls.insert().values(url=URL, sha256="a"))
        c.execute(
            images.insert().values(
                sha256="a",
                claude={"data": content()},
                codex={"data": content()},
                selected=True,
                classification={"data": {"useful": True, "reason": "商店"}},
            )
        )
    with image_engine.connect() as c:
        app.dependency_overrides[search_connection] = lambda: c
        with TestClient(app) as client:
            yield client, app, worker


def review_form():
    data = content()
    form = {
        "action": "review",
        "confirm": "a",
        "a-title": "核對標題",
        "a-text": "已核對內容",
        "a-unreadable": "",
    }
    for index, row in enumerate(data["rows"]):
        form.update({f"a-{index}-{key}": value or "" for key, value in row.items()})
    return form


def test_web_review_and_safety(web, image_engine):
    client, app, worker = web
    page = client.get("/image-text")
    assert page.status_code == 200
    assert 'name="confirm" value="a" checked' in page.text
    assert "約使用" in page.text
    assert (
        client.post(
            "/image-text/action",
            data=review_form(),
            headers={"sec-fetch-site": "cross-site"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/image-text/action", data=review_form(), follow_redirects=False
        ).status_code
        == 303
    )
    with image_engine.connect() as c:
        assert public_content(c)[URL]["text"] == "已核對內容"
    app.state.image_text_enabled = False
    assert client.post("/image-text/action", data=review_form()).status_code == 403
    assert (
        "<button"
        not in client.get("/image-text").text.split("<main>")[1].split("</main>")[0]
    )
    app.state.image_text_enabled = True
    app.state.read_only = True
    assert client.get("/image-text").status_code == 404
    assert client.post("/image-text/action", data=review_form()).status_code == 403


def test_worker_refreshes_same_url_without_reusing_old_review(image_engine):
    worker = ImageWorker(
        image_engine, enabled=True, fetch=lambda u: picture(), cli=fake_cli
    )
    job = worker.create([URL], "classify")
    worker.run(job)
    with image_engine.begin() as c:
        sha = c.scalar(sa.select(urls.c.sha256))
        append(c, sha, content())
    worker.fetch = lambda u: picture(size=(200, 200))
    job = worker.create([URL], "classify")
    worker.run(job)
    with image_engine.connect() as c:
        assert c.scalar(sa.select(urls.c.sha256)) != sha
        assert public_content(c) == {}


def test_web_selection_unused_restore_and_explicit_start(
    web, image_engine, monkeypatch
):
    client, app, worker = web
    started = []
    monkeypatch.setattr(worker, "start", started.append)
    assert client.get("/image-text").status_code == 200
    assert started == []
    assert (
        client.post("/image-text/action", data={"action": "select"}).status_code == 200
    )
    with image_engine.connect() as c:
        assert c.scalar(sa.select(images.c.selected)) is False
    client.post("/image-text/action", data=review_form())
    client.post("/image-text/action", data={"action": "unused", "sha": "a"})
    with image_engine.connect() as c:
        assert public_content(c) == {}
        first = c.scalar(sa.select(versions.c.id).order_by(versions.c.id))
    assert (
        client.post(
            "/image-text/action",
            data={"action": "restore", "sha": "a", "version": str(first)},
        ).status_code
        == 200
    )
    with image_engine.connect() as c:
        assert URL in public_content(c)
        assert c.scalar(sa.select(sa.func.count()).select_from(versions)) == 3
    assert (
        client.post(
            "/image-text/action", data={"action": "read", "selected": "a"}
        ).status_code
        == 200
    )
    assert len(started) == 1
    assert client.get("/image-text").status_code == 200
    assert len(started) == 1


def test_hidden_windows_launch_and_missing_cli(monkeypatch):
    from app import image_cli

    if image_cli.os.name != "nt":
        pytest.skip("Windows launch contract")
    assert (
        image_cli.launch_options()["creationflags"]
        == image_cli.subprocess.CREATE_NO_WINDOW
    )
    monkeypatch.setattr(image_cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(image_cli.Path, "is_file", lambda p: False)
    with pytest.raises(image_cli.CliFailure, match="找不到"):
        image_cli.recognize("claude", picture(), "image/png")


def test_review_projection():
    from app.image_review import diff_values, display_content, submitted_content

    a = content()
    a["title"] = "挑戰安可箱子"
    a["text"] = "商品 10 100 硬幣 5 M\n操作說明"
    b = copy.deepcopy(a)
    b["title"] = "挑戰認可箱子"
    b["text"] = "商品 10 100 硬幣 5 M\n不同說明"
    diff = diff_values(a, b, ["/title", "/text"])
    assert diff[0]["left"] == a["title"]
    assert diff[0]["right"] == b["title"]
    assert "<mark>安</mark>" in str(diff[0]["left_html"])
    assert diff[1]["left"] == "操作說明"
    view = display_content(a)
    assert "section" not in view["fields"]
    assert view["text"] == "操作說明"
    a["rows"][0]["price"] = None
    a["rows"][0]["currency"] = None
    assert "price" not in display_content(a)["fields"]
    form = {
        "a-title": [a["title"]],
        "a-text": [a["text"].replace("\n", "\r\n")],
        "a-unreadable": [""],
    }
    for key, value in a["rows"][0].items():
        form[f"a-0-{key}"] = [value or ""]
    assert submitted_content(a, form, "a") == a
    form["a-row"] = ["new"]
    for key in a["rows"][0]:
        form[f"a-new-{key}"] = ["新增" if key == "name" else ""]
    assert submitted_content(a, form, "a")["rows"][0]["name"] == "新增"


def test_unchanged_browser_review_preserves_exact_draft(web, image_engine):
    client, _, _ = web
    data = content()
    data["text"] = "第一行\n第二行\n"
    data["unreadable"] = ["日期", "遮住的文字"]
    data["title"] = None
    with image_engine.begin() as c:
        c.execute(images.update().values(claude={"data": data}, codex={"data": data}))
    from bs4 import BeautifulSoup

    page = BeautifulSoup(client.get("/image-text").text, "html.parser")
    assert page.select_one('[name="a-unreadable"]').text == "日期\n遮住的文字"
    form = review_form()
    form["a-unreadable"] = "日期\r\n遮住的文字"
    form["a-title"] = ""
    form["a-text"] = data["text"].replace("\n", "\r\n")
    assert client.post("/image-text/action", data=form).status_code == 200
    with image_engine.connect() as c:
        assert latest(c)["a"]["content"] == data


def test_review_diff_html_and_public_projection(web, image_engine):
    client, _, _ = web
    data = content()
    data["title"] = "挑戰安可箱子"
    other = copy.deepcopy(data)
    other["title"] = "挑戰認可箱子"
    with image_engine.begin() as c:
        c.execute(images.update().values(claude={"data": data}, codex={"data": other}))
    page = client.get("/image-text").text
    assert "挑戰<mark>安</mark>可箱子" in page
    assert "挑戰<mark>認</mark>可箱子" in page
    assert 'data-adopt="a-title"' in page
    assert 'data-confirm-one="a"' in page
    assert 'data-add-row="a"' in page
    from app.main import templates

    data["rows"][0]["pack"] = None
    data["rows"][0]["price"] = None
    data["rows"][0]["currency"] = None
    data["text"] = "商品\n操作說明"
    rendered = templates.env.get_template("image_content.html").render(content=data)
    assert "<th>價格</th>" not in rendered
    assert "<th>件數</th>" not in rendered
    assert "操作說明" in rendered
    assert "<pre>商品" not in rendered


def test_diff_text_ignores_formatting_but_keeps_spelling():
    from app.image_review import diff_values

    a = {"text": "共同說明（每個帳號）\n挑戰安可箱子\n可以領取"}
    b = {"text": "共同說明 (每個帳號)\n挑戰認可箱子\n可使領取"}
    diff = diff_values(a, b, ["/text"])[0]
    assert diff["left"] == "挑戰安可箱子\n可以領取"
    assert diff["right"] == "挑戰認可箱子\n可使領取"
    assert "<mark>安</mark>" in diff["left_html"]
    assert "<mark>以</mark>" in diff["left_html"]
    assert diff["left_full"] == a["text"]
    assert diff["right_full"] == b["text"]


def test_review_longest_real_name_is_multiline_editable(web, image_engine):
    from bs4 import BeautifulSoup

    samples = json.loads(
        (Path(__file__).parent / "fixtures/image_order_review.json").read_text("utf8")
    )
    name = max(
        (
            r["name"]
            for sample in samples.values()
            for data in sample.values()
            for r in data.get("rows", [])
        ),
        key=len,
    )
    data = content()
    data["rows"][0]["name"] = name
    with image_engine.begin() as c:
        c.execute(images.update().values(claude={"data": data}, codex={"data": data}))
    page = BeautifulSoup(web[0].get("/image-text").text, "html.parser")
    assert len(name) == 24
    assert page.select_one('textarea[name="a-0-name"]').text == name
    assert page.select_one('textarea[name="a-0-currency"]').text == "硬幣"
    assert page.select_one("#image-review-area .image-confirm-bar")
    assert not page.select_one("#image-selection .image-confirm-bar")


@pytest.mark.parametrize("ready", [False, True])
def test_image_menu_uses_shared_context(ready):
    from starlette.requests import Request

    from app.main import templates

    app = create_app(Settings(_env_file=None), database=Database())
    app.state.image_review_ready = ready
    request = Request({"type": "http", "path": "/", "headers": [], "app": app})
    context = {}
    for processor in templates.context_processors:
        context.update(processor(request))
    html = templates.env.get_template("base.html").render(request=request, **context)
    assert ('href="/image-text"' in html) is ready


@pytest.mark.parametrize("with_request", [False, True])
def test_image_menu_without_app(with_request):
    from starlette.requests import Request

    from app.main import templates

    context = {}
    if with_request:
        context["request"] = Request({"type": "http", "path": "/", "headers": []})
    html = templates.env.get_template("base.html").render(**context)
    assert 'href="/discover"' in html
    assert 'href="/image-text"' not in html


def test_review_stage1_markup(web, image_engine):
    from bs4 import BeautifulSoup

    page = BeautifulSoup(web[0].get("/image-text").text, "html.parser")
    assert page.select_one(".image-review-columns > .image-original + section")
    assert page.select_one('.image-review-table textarea[placeholder="—"]')
    css = (Path(__file__).parents[1] / "app/templates/base.html").read_text("utf8")
    assert (
        ".image-review-table { max-width: 100%; max-height: 65vh; overflow: auto;"
        in css
    )
    assert ".image-review-table th { position: sticky; top: 0;" in css


def test_three_groups_preserve_drafts_and_review(web, image_engine):
    from app import models as m
    from app.image_review import public_groups

    client, app, worker = web
    client.post("/image-text/action", data=review_form())
    with image_engine.begin() as c:
        before = dict(c.execute(sa.select(images)).mappings().one())
        review = latest(c)
        unchanged = [m.activities, m.rewards, m.image_records]
        snapshots = [
            list(c.execute(sa.select(table)).mappings()) for table in unchanged
        ]
    for group in ["appearance", "unused", "text"]:
        response = client.post(
            "/image-text/action",
            data={"action": "group", "sha": "a", "group": group, "title": "自訂名稱"},
        )
        assert response.status_code == 200
        with image_engine.begin() as c:
            draft = c.execute(sa.select(images)).mappings().one()
            assert draft["claude"] == before["claude"]
            assert draft["codex"] == before["codex"]
            assert latest(c) == review
            assert public_content(c)[URL] == review["a"]["content"]
            assert public_groups(c)[URL]["group"] == group
            assert draft["classification"]["manual"] is True
            assert draft["selected"] == (group == "text")
            assert [
                list(c.execute(sa.select(table)).mappings()) for table in unchanged
            ] == snapshots
        if group == "appearance":
            assert 'value="自訂名稱"' in response.text


def test_appearance_projection_and_legacy_fallback():
    from app.images import attach_appearances

    other = URL + "?other"
    note = {
        "methods": [
            {"id": "m", "images": [{"url": URL}], "collapsed_images": [{"url": URL}]}
        ],
        "images": [{"url": other}],
    }
    evidence = {
        "s": {
            "structure": {"images": [URL, other]},
            "images": [{"url": URL}, {"url": other}],
        }
    }
    context = {"method_images": {"m": [URL]}, "images": [other]}
    original = copy.deepcopy(note)
    attach_appearances(note, context, evidence, {}, [])
    assert note["methods"][0]["images"] == original["methods"][0]["images"]
    attach_appearances(
        note,
        context,
        evidence,
        {
            URL: {"saved_group": {"group": "appearance", "title": "名稱"}},
            other: {"saved_group": {"group": "appearance"}},
        },
        [],
    )
    assert note["methods"][0]["appearances"] == [{"url": URL, "title": "名稱"}]
    assert note["methods"][0]["collapsed_images"] == []
    assert note["appearances"] == [{"url": other, "title": "外觀圖"}]
    assert evidence["s"]["images"] == []


def test_reclassify_is_explicit_resumable_and_keeps_manual(image_engine):
    calls = []

    def cli(*args, **kwargs):
        calls.append(kwargs)
        return fake_cli(*args, **kwargs)

    worker = ImageWorker(image_engine, enabled=True, fetch=lambda u: picture(), cli=cli)
    job = worker.create([URL], "classify")
    worker.run(job)
    assert len(calls) == 1
    job = worker.create([URL], "reclassify")
    worker.run(job)
    assert len(calls) == 1
    with image_engine.begin() as c:
        c.execute(images.update().values(classification={"data": {"useful": False}}))
    job = worker.create([URL], "classify")
    worker.run(job)
    assert len(calls) == 1
    job = worker.create([URL], "reclassify")
    worker.run(job)
    assert len(calls) == 2

    with image_engine.begin() as c:
        c.execute(
            images.update().values(
                classification={
                    "manual": True,
                    "data": {"group": "appearance", "title": "名稱"},
                },
                selected=True,
            )
        )
    job = worker.create([URL], "reclassify")
    worker.run(job)
    job = worker.create([URL], "read")
    worker.run(job)
    assert len(calls) == 2


def test_missing_image_schema_displays_selection_without_writes(web, monkeypatch):
    from app import image_routes

    client, app, worker = web
    monkeypatch.setattr(image_routes, "available", lambda c: False)
    page = client.get("/image-text")
    assert page.status_code == 200
    assert 'id="selection"' in page.text
    assert '<button name="group"' not in page.text


@pytest.mark.parametrize("case", ["G1", "G2", "G3", "G4"])
def test_check2_selection_contract(web, image_engine, case):
    from bs4 import BeautifulSoup

    client, app, worker = web
    with image_engine.begin() as c:
        c.execute(
            images.update().values(
                selected=False, classification={"data": {"useful": True}}
            )
        )
    if case == "G3":
        with image_engine.begin() as c:
            c.execute(
                images.update().values(classification={"data": {"group": "text"}})
            )
    if case in {"G1", "G2"}:
        client.post(
            "/image-text/action",
            data={"action": "group", "sha": "a", "group": "appearance"},
        )
    page = BeautifulSoup(client.get("/image-text").text, "html.parser")
    if case == "G1":
        form = page.select_one("input[name=title]").find_parent("form")
        assert form.select_one("button").get("value") == "appearance"
    elif case == "G2":
        assert not page.select("[name=selected]")
        worker.start = lambda job: None
        client.post("/image-text/action", data={"action": "read", "selected": "a"})
        from app.image_jobs import jobs

        with image_engine.connect() as c:
            assert c.execute(sa.select(jobs.c.urls)).scalar_one() == []
    elif case == "G3":
        box = page.select_one("[name=selected]")
        assert box and not box.has_attr("checked")
        assert "讀取這張圖" in box.find_parent("label").get_text()
    else:
        assert (
            page.select_one("[name=selected]").find_parent("section").h3.text
            == "讀文字"
        )


def test_check2_G5_appearance_heading():
    from app.main import templates

    source = (Path(__file__).parents[1] / "app/templates/activity.html").read_text(
        "utf8"
    )
    template = templates.env.from_string(
        source[
            source.index("{% macro appearances") : source.index(
                "{% endmacro %}", source.index("{% macro appearances")
            )
            + len("{% endmacro %}")
        ]
    )
    macro = template.module.appearances
    assert "外觀預覽" in macro([{"url": URL, "title": "外觀"}])
    assert not macro([]).strip()


def test_check2_G6_mobile_preview_layout():
    css = (Path(__file__).parents[1] / "app/templates/base.html").read_text("utf8")
    assert ".appearance-previews figure { width: calc((100% - 1rem) / 2);" in css
    assert ".appearance-previews img { max-width: 100%;" in css


def test_check2_G7_mobile_fields():
    css = (Path(__file__).parents[1] / "app/templates/base.html").read_text("utf8")
    assert "[data-review-card] { min-width: 0; }" in css
    assert (
        "[data-compact-field] { max-width: 100%;"
        in css.split("@media(max-width:700px)")[1]
    )


def test_check2_G8_prompt():
    from app.image_cli import KIND_PROMPT

    for term in [
        "商店",
        "箱子內容",
        "任務",
        "使用條件",
        "椅子",
        "角色背景",
        "聊天框",
        "名牌",
        "勳章",
        "稱號",
        "機器人",
        "傷害字型",
        "特效",
        "場景",
        "按鈕",
        "操作畫面",
        "標題圖",
        "即使有文字也是外觀",
        "展示角色背景的角色資訊視窗是外觀",
    ]:
        assert term in KIND_PROMPT


def test_check2_group_contrast():
    css = (Path(__file__).parents[1] / "app/templates/base.html").read_text("utf8")
    assert (
        '.image-group-options [aria-pressed="false"] { background: var(--wash);' in css
    )
