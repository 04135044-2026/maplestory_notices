"""Human review contracts; downloads and subscription calls are always fake."""

import copy
import json
from datetime import UTC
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
    from bs4 import BeautifulSoup

    assert not BeautifulSoup(client.get("/image-text").text, "html.parser").select(
        "button[name]"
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
    assert 'href="/admin"' in html
    assert 'href="/image-text"' not in html


@pytest.mark.parametrize("with_request", [False, True])
def test_image_menu_without_app(with_request):
    from starlette.requests import Request

    from app.main import templates

    context = {}
    if with_request:
        context["request"] = Request({"type": "http", "path": "/", "headers": []})
    html = templates.env.get_template("base.html").render(**context)
    assert 'href="/admin"' in html
    assert 'href="/discover"' not in html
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
    assert len(calls) == 3
    with image_engine.connect() as c:
        saved = c.scalar(sa.select(images.c.classification))
        assert saved["data"]["title"] == "名稱"
        assert saved["data"]["group"] == "appearance"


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
        assert form.select_one("button[aria-pressed=true]").get("value") == "appearance"
    elif case == "G2":
        assert not page.select("[name=selected]:not([disabled])")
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
            == "辨識文字"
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
    assert "圖片預覽" in macro([{"url": URL, "title": "外觀"}])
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
    import json

    from app.image_cli import KIND_PROMPT
    from app.image_rules import INITIAL

    for rule in INITIAL:
        assert json.dumps(rule, ensure_ascii=False)[1:-1] in KIND_PROMPT
    assert "rule_id" in KIND_PROMPT
    assert "pending" in KIND_PROMPT


def test_check2_group_contrast():
    css = (Path(__file__).parents[1] / "app/templates/base.html").read_text("utf8")
    assert (
        '.image-group-options [aria-pressed="false"] { background: var(--wash);' in css
    )


def test_97_non_image_and_unused_projection():
    from app.images import attach_appearances, official_image_url

    assert not official_image_url("https://maplestory.beanfun.com/bulletin?bid=82166")
    assert official_image_url(URL)
    image = {"url": URL}
    note = {"images": [image], "methods": []}
    evidence = {"s": {"images": [image], "structure": {"image": URL}}}
    attach_appearances(
        note,
        {"images": [URL]},
        evidence,
        {URL: {"saved_group": {"group": "unused"}}},
        [],
    )
    assert note["images"] == []
    assert evidence["s"]["images"] == [image]


def test_97_ajax_group_and_tabs(web, image_engine):
    from bs4 import BeautifulSoup

    client, app, worker = web
    with image_engine.connect() as c:
        before = dict(c.execute(sa.select(images)).mappings().one())
    response = client.post(
        "/image-text/action",
        headers={"Accept": "application/json"},
        data={"action": "group", "sha": "a", "group": "appearance", "title": "名字"},
    )
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["group"] == "appearance"
    page = BeautifulSoup(client.get("/image-text").text, "html.parser")
    assert len(page.select("[data-group-tab]")) == 3
    assert page.select_one('[data-group-panel="appearance"]') is not None
    assert page.select_one("input[name=title]")["placeholder"] == "未命名"
    with image_engine.connect() as c:
        after = dict(c.execute(sa.select(images)).mappings().one())
    for key in before.keys() - {"classification", "selected"}:
        assert after[key] == before[key]


def test_97_all_sources_and_safe_results(web, image_engine, monkeypatch):
    from app import image_routes
    from app.image_jobs import jobs

    scope = image_routes.ImageInventory()
    scope[URL] = "one"
    scope.sources[URL] = [
        dict(id="one", title="活動一", official_url="https://example.com/notice"),
        dict(id="two", title="活動二", official_url=None),
    ]
    monkeypatch.setattr(image_routes, "inventory", lambda c, now: scope)
    client, app, worker = web
    with image_engine.begin() as c:
        c.execute(
            jobs.insert().values(
                id="failure",
                operation="classify",
                status="completed",
                urls=[URL],
                cursor=1,
                results={URL: {"error": "UnidentifiedImageError https://bad.example"}},
            )
        )
    text = client.get("/image-text").text
    assert "活動一" in text and "活動二" in text
    assert "官方公告" in text and "/activities/one" in text
    assert "/activities/two" not in text
    assert "UnidentifiedImageError" not in text and "https://bad.example" not in text
    assert "稍後按重新分類" in text and "原因不明" in text and "複製給 Claude" in text
    from bs4 import BeautifulSoup

    page = BeautifulSoup(text, "html.parser")
    review = page.select_one("[data-review-card]")
    assert "活動一" in review.get_text() and "活動二" in review.get_text()
    assert review.select_one('a[href="https://example.com/notice"]')


def test_97_historical_bulletin_failure_is_not_a_failure(web, image_engine):
    from app.image_jobs import jobs

    client, _, _ = web
    bulletin = "https://maplestory.beanfun.com/bulletin?bid=82166"
    with image_engine.begin() as c:
        c.execute(
            jobs.insert().values(
                id="old",
                operation="classify",
                status="completed",
                urls=[URL, bulletin],
                cursor=2,
                results={URL: {}, bulletin: {"error": "UnidentifiedImageError"}},
            )
        )
    text = client.get("/image-text").text
    assert "已檢查 1 張圖片，全部成功" in text
    assert "需要處理" not in text


def test_97_completed_jobs_are_named_once_and_only_latest_remains(web, image_engine):
    from datetime import datetime, timedelta

    from app.image_jobs import jobs

    client, _, _ = web
    now = datetime.now(UTC)
    with image_engine.begin() as c:
        for index in range(3):
            c.execute(
                jobs.insert().values(
                    id=f"completed-{index}",
                    operation="reclassify",
                    status="completed",
                    urls=[URL],
                    cursor=index,
                    results={},
                    updated_at=now + timedelta(seconds=index),
                )
            )
    from bs4 import BeautifulSoup

    page = BeautifulSoup(client.get("/image-text").text, "html.parser")
    assert len(page.select("[data-job-summary]")) == 1
    assert page.get_text().count("重新分類完成：已檢查 1 張圖片，全部成功") == 1


def test_97_rendered_group_action_is_not_shadowed(web):
    from bs4 import BeautifulSoup

    client, _, _ = web
    form = BeautifulSoup(client.get("/image-text").text, "html.parser").select_one(
        "[data-group-form]"
    )
    assert form["action"] == "/image-text/action"
    assert form.select_one('[name="action"]') is not None
    script = (Path(__file__).parents[1] / "app/static/image-review.js").read_text(
        "utf8"
    )
    assert "fetch(form.getAttribute('action')," in script


def render_group_page(html, tmp_path, viewport):
    import os
    import shutil
    import subprocess
    from html import escape

    # An iframe can be narrower than Chrome's minimum window width.
    html = html.replace(URL, "about:blank")
    page = tmp_path / "group.html"
    page.write_text(
        f'<!doctype html><iframe width="{viewport}" height="800" '
        f'srcdoc="{escape(html)}"></iframe>',
        encoding="utf8",
    )
    chrome = (
        os.environ.get("CHROME_BIN")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("google-chrome")
    )
    cache = Path(
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        or (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache"))
            / "ms-playwright"
        )
    )
    if not chrome:
        candidates = sorted(
            cache.glob(
                "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell.exe"
            )
        )
        chrome = str(candidates[-1]) if candidates else None
    if not chrome:
        pytest.skip("Optional browser smoke test: Chromium is not installed")
    print(f"Browser: {chrome}")
    result = subprocess.run(
        [
            str(chrome),
            "--headless",
            f"--user-data-dir={tmp_path / 'browser-profile'}",
            "--disable-gpu",
            "--no-sandbox",
            "--dump-dom",
            "--virtual-time-budget=1000",
            page.as_uri(),
        ],
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=30,
        cwd=tmp_path,
        check=True,
    )
    return result


def test_98_table_order_only_affects_menu():
    from sqlalchemy.dialects.postgresql import dialect

    from app import image_names

    class Rows:
        def execute(self, query):
            if query.selected_columns.keys() == ["method_id", "name"]:
                sql = str(
                    query.compile(
                        dialect=dialect(), compile_kwargs={"literal_binds": True}
                    )
                )
                if "ORDER BY" in sql:
                    assert (
                        "search_context" in sql
                        and "'order'" in sql
                        and "INTEGER" in sql
                    )
                    return [("m", "First"), ("m", "Second")]
                return [("m", "Second"), ("m", "First")]
            if query.selected_columns.keys() == ["image_context"]:
                return [({"method_images": {"m": [URL]}},)]
            return self

        def mappings(self):
            return [{"method_id": "m", "structure": {}, "text": "First Second"}]

    def choices(**kwargs):
        return image_names.index(image_names.load_blocks(Rows(), **kwargs))[URL]

    original = choices()
    assert original == {"candidates": ["Second", "First"], "equipment": False}
    assert choices(menu=True)["candidates"] == ["First", "Second"]
    assert choices() == original


@pytest.mark.parametrize(
    "group,title,confirm",
    [
        ("appearance", "藍帽交換券", "false"),
        ("appearance", "原名", "true"),
        ("unused", "原名", "true"),
    ],
)
def test_98_save_and_undo_pending(web, image_engine, group, title, confirm):
    client, _, _ = web
    initial = {
        "pending": True,
        "auto_title": True,
        "data": {"group": "appearance", "title": "原名", "useful": False},
    }
    with image_engine.begin() as conn:
        conn.execute(images.update().values(classification=initial, selected=False))

    def post(action, **data):
        response = client.post(
            "/image-text/action",
            headers={"Accept": "application/json"},
            data={"action": action, "sha": "a", **data},
        )
        assert response.status_code == 200
        return response.json()

    saved = post("group", group=group, title=title, confirm_group=confirm)
    assert not saved["pending"] and saved["undoable"]
    assert (saved["group"], saved["title"]) == (group, title)
    restored = post("undo_group")
    assert restored["pending"] and restored["auto_title"]
    assert (restored["group"], restored["title"]) == ("appearance", "原名")
    with image_engine.connect() as conn:
        value = conn.scalar(sa.select(images.c.classification))
        assert value["history"][0]["before"] == initial["data"]
        assert value["data"] == initial["data"]


@pytest.mark.parametrize("viewport", [1350, 390])
def test_98_image_choices(web, image_engine, monkeypatch, tmp_path, viewport):
    import re

    from app import image_routes
    from app.search_terms import SearchTerms

    names = ["銀帽交換券", "藍帽交換券", "紅帽交換券", "木椅", "金幣"]
    monkeypatch.setattr(
        image_routes, "inventory", lambda c, now: {URL: "x", URL + "2": "x"}
    )
    monkeypatch.setattr(
        image_routes,
        "load_blocks",
        lambda c, *, menu: [
            dict(
                method_id="m",
                structure={"images": [URL, URL + "2"]},
                text=" ".join(names),
                reward_names=names,
            )
        ],
    )
    terms = SearchTerms(
        categories=[
            {"term": "帽", "category": "點裝"},
            {"term": "椅", "category": "椅子"},
        ]
    )
    monkeypatch.setattr(image_routes, "load_terms", lambda c: terms)
    with image_engine.begin() as c:
        c.execute(
            images.update().values(
                classification={"data": {"group": "appearance", "title": names[0]}}
            )
        )
        c.execute(urls.insert().values(url=URL + "2", sha256="z"))
        c.execute(
            images.insert().values(
                sha256="z",
                classification={
                    "pending": True,
                    "auto_title": True,
                    "data": {"group": "appearance", "title": names[1]},
                },
            )
        )
    client, _, _ = web

    def read_only(conn, cursor, statement, parameters, context, many):
        assert statement.lstrip().upper().startswith(("SELECT", "SHOW", "WITH"))

    with image_engine.connect() as conn:
        before = list(conn.execute(sa.select(images).order_by(images.c.sha256)))
        sa.event.listen(image_engine, "before_cursor_execute", read_only)
        try:
            html = client.get("/image-text").text
        finally:
            sa.event.remove(image_engine, "before_cursor_execute", read_only)
        assert list(conn.execute(sa.select(images).order_by(images.c.sha256))) == before
    script = client.get("/image-review.js").text
    html += (
        "<script>"
        + script[script.index("const groupLabels") :]
        + """
    function countImages() {}
    (async () => {
      const page = document.body.dataset;
      const card = document.querySelector('#image-z');
      const form = card.querySelector('[data-group-form]');
      const input = form.elements.title;
      const notice = document.querySelector('[data-group-notice]');
      const appearanceTab = document.querySelector('[data-group-tab=appearance]');
      const pending = () => card.parentElement.firstElementChild === card &&
        card.firstElementChild.innerText.includes('⚠ 待確認：請選名稱或分組') &&
        parseFloat(getComputedStyle(card).borderTopWidth) >= 3 &&
        appearanceTab.querySelector('[data-pending-count]').innerText === '1';
      const tabs = [...document.querySelectorAll('[data-group-tab]')];
      const badge = appearanceTab.querySelector('[data-pending-count]');
      page.tabs = String(new Set(tabs.map(t=>t.offsetHeight)).size === 1 &&
        tabs.every(t=>t.offsetTop === tabs[0].offsetTop &&
          t.getBoundingClientRect().right <= innerWidth) &&
        badge.offsetLeft >
          appearanceTab.querySelector('[data-group-count]').offsetLeft &&
        getComputedStyle(badge).color === 'rgb(0, 0, 0)');
      page.priority = String(pending());
      input.scrollIntoView({block:'end'});
      input.focus();
      input.click();
      const options = () => [...document.querySelectorAll('[role=option]')];
      page.allNames = String(options().length === 5 && !input.list);
      const menu = document.getElementById('image-names');
      const bounds = menu.getBoundingClientRect();
      page.fits = String(bounds.width > 0 && bounds.left >= 0 &&
        bounds.right <= innerWidth && bounds.top >= 0 &&
        bounds.bottom <= innerHeight && menu.scrollWidth <= menu.clientWidth);
      page.grouping = String(options().map(o => o.dataset.title).join(',') ===
        '木椅,藍帽交換券,紅帽交換券,銀帽交換券,金幣' &&
        options()[1]?.innerText.includes('目前') &&
        options()[3]?.innerText.includes('另一張已使用') &&
        menu.querySelector('details:not([open]) summary')?.innerText.includes('1'));
      const key = key => input.dispatchEvent(
        new KeyboardEvent('keydown', {key, cancelable:true}));
      const type = value => {
        input.value = value;
        input.dispatchEvent(new Event('input'));
      };
      type('紅');
      page.filter = String(options().length === 2 &&
        options()[0].dataset.title === '紅帽交換券' &&
        options()[1].textContent === '使用自訂名稱：紅');
      type('紅帽交換券');
      page.exact = String(options().length === 1 &&
        options()[0].dataset.title === '紅帽交換券');
      key('Escape');
      page.cancelled = String(menu.hidden && input.value === '藍帽交換券');
      form.querySelector('[data-open-names]').click();
      page.arrow = String(options().length === 5 && !menu.hidden);
      menu.querySelector('summary').click();
      page.expanded = String(options()[4]?.offsetWidth > 0);
      menu.querySelector('summary').click();
      window.fetch = async (_, {body}) => {
        const undo = body.get('action') === 'undo_group';
        return {ok:true, json:async()=>({
          group:body.get('group'), title:body.get('title'), undoable:!undo,
          pending:undo, auto_title:undo
        })};
      };
      const settle = () => new Promise(resolve => setTimeout(resolve, 0));
      key('ArrowDown');
      key('ArrowDown');
      key('ArrowDown');
      key('Enter');
      page.busy = String(form.getAttribute('aria-busy') === 'true' &&
        card.innerText.includes('處理中'));
      await settle();
      page.selected = String(input.value === '紅帽交換券' && !menu.offsetWidth);

      page.oneNotice = String([...document.querySelectorAll('[role=status]')]
        .filter(n=>n.innerText.includes('名稱已儲存')).length === 1 &&
        notice.innerText.includes('名稱已儲存') &&
        !card.innerText.includes('名稱已儲存'));
      page.cleared = String(!card.innerText.includes('待確認') &&
        !badge.innerText);
      notice.querySelector('button').click();
      await settle();
      page.restored = String(pending() && input.value === '藍帽交換券');
      input.focus();
      type('自訂');
      key('Enter');
      await settle();
      page.custom = String(input.defaultValue === '自訂');
      input.focus();
      input.click();
      options()[0].click();
      await settle();
      page.clicked = String(input.defaultValue === '木椅');
      form.querySelector('[data-name-choice]').dataset.candidates = '[]';
      input.click();
      page.empty = String(!options().length && menu.innerText.includes('直接輸入'));
      const forms = [...document.querySelectorAll('[data-group-form]')];
      const other = forms.find(f=>f!==form);
      const success = window.fetch;
      const requests = [];
      window.fetch = (url, opts) => {
        requests.push(opts.body);
        return success(url,opts);
      };
      const cancelled = [];
      for (const original of ['', '木椅']) {
        for (const action of ['outside','Tab','Escape','other','group']) {
          input.value = input.defaultValue = original;
          notice.replaceChildren();
          requests.length = 0;
          input.focus();
          type('未選');
          if (action==='group')
            form.querySelector('[name=group][value=appearance]').click();
          if (action==='outside') { document.body.tabIndex=-1; document.body.focus(); }
          if (action==='Escape') key('Escape');
          if (action==='Tab') {
            key('Tab');
            form.querySelector('[data-open-names]').focus();
          }
          if (action==='other') other.elements.title.focus();
          await settle();
          const ok = action==='group' ? requests.length===1 &&
            requests[0].get('title')===original &&
              !notice.textContent.includes('名稱已儲存') :
            requests.length===0 && !notice.textContent.trim();
          if (!ok || input.value!==original || input.defaultValue!==original)
            cancelled.push(action + original);
        }
      }
      page.discard = String(!cancelled.length);
      input.focus();
      type('帽子');
      const last = menu.lastElementChild;
      page.customChoice = String(last?.textContent==='使用自訂名稱：帽子');
      last?.click();
      await settle();
      page.customChoice = String(page.customChoice==='true' &&
        input.defaultValue==='帽子');
      type('');
      key('Enter');
      await settle();
      page.clearName = String(input.defaultValue==='');
      window.fetch=success;
      for (const failFirst of [true,false]) {
        let fail, finish;
        window.fetch = (_, opts) => new Promise(resolve => {
          if (opts.body.get('sha') === 'z') fail = () => resolve({ok:false});
          else finish = () => resolve(success(_, opts));
        });
        const a = saveImageGroup(form,'appearance','木椅改名');
        const b = saveImageGroup(other,'appearance','另一張');
        if (failFirst) { fail(); await a; finish(); await b; }
        else { finish(); await b; fail(); await a; }
        const retry = [...document.querySelectorAll('button')]
          .filter(n=>n.innerText==='再試一次');
        if (retry.length!==1 ||
            !retry[0].parentElement.innerText.includes('木椅改名')) {
          page.concurrent = 'false';
          break;
        }
        window.fetch = success;
        retry[0].click();
        await settle();
        page.concurrent = String(input.defaultValue==='木椅改名' &&
          !retry[0].isConnected);
      }
      key('Escape');
      parent.document.body.replaceWith(document.body.cloneNode(true));
    })();
    </script>"""
    )
    result = render_group_page(html, tmp_path, viewport)
    checks = dict(re.findall(r'data-([a-z-]+)="(true|false)"', result.stdout))
    failed = [
        key
        for key in (
            "discard",
            "custom-choice",
            "clear-name",
            "all-names",
            "one-notice",
            "priority",
            "tabs",
            "concurrent",
            "cleared",
            "restored",
            "fits",
            "grouping",
            "filter",
            "exact",
            "cancelled",
            "arrow",
            "busy",
            "selected",
            "custom",
            "clicked",
            "empty",
            "expanded",
        )
        if checks.get(key) != "true"
    ]
    assert not failed, (failed, checks)


@pytest.mark.parametrize("viewport", [1280, 390])
def test_97_real_rendered_group_form(web, image_engine, tmp_path, viewport):
    import re

    from app import image_rules

    with image_engine.begin() as connection:
        image_rules.versions.create(connection, checkfirst=True)
        connection.execute(
            image_rules.versions.insert().values(rules=image_rules.INITIAL)
        )
    client, _, _ = web
    html = client.get("/image-text").text
    script = (Path(__file__).parents[1] / "app/static/image-review.js").read_text(
        "utf8"
    )
    script = script[script.index("const groupLabels") :]
    html += (
        "<script>"
        + """
    let failSave = false;
    let requests = 0;
    window.fetch = async (url, options) => {
      requests++;
      if (failSave) return {ok:false};
      document.body.dataset.savedUrl = String(url);
      const action = options.body.get('action');
      return {ok:true,json:async()=>({
        group:options.body.get('group'),title:options.body.get('title'),
        conflict:action==='group' && options.body.get('group')==='appearance'?'3':null,
        undoable:action==='group',
        pending:false,auto_title:false})};
    };
    function countImages() {}
    """
        + script
        + """
    (async () => {
      showGroup('text');
      await saveImageGroup(document.querySelector('[data-group-form]'),
        'appearance', 'new');
      const notice = document.querySelector('[data-conflict-notice]');
      document.body.dataset.immediateConflict = String(!!notice &&
        !document.querySelector('[data-group-panel="text"]').hidden);
      const editor = document.querySelector('[data-rule-editor]');
      const field = editor.querySelector('textarea').getBoundingClientRect();
      document.body.dataset.fieldWidth = String(field.width);
      document.body.dataset.viewportWidth = String(innerWidth);
      document.body.dataset.mediaMatches = String(
        matchMedia(`(width: ${innerWidth}px)`).matches);
      document.body.dataset.editorStacked = String(
        editor.querySelector('button').getBoundingClientRect().top >= field.bottom);
      document.body.dataset.compactConflict = String(
        notice.offsetWidth <= 520 && notice.offsetWidth < innerWidth &&
        notice.querySelector('img').src ===
        document.querySelector('[data-group-card] img').src &&
        notice.textContent.includes('new') &&
        notice.textContent.includes('和規則 3 不同：外觀獎勵') &&
        notice.textContent.includes('→ 只放圖'));
      editor.querySelector('textarea').dataset.fits = String(
        field.width >= editor.clientWidth - 1 && field.right <= innerWidth &&
        notice.getBoundingClientRect().right <= innerWidth &&
        notice.scrollWidth <= notice.clientWidth);
      const link = document.querySelector('[data-conflict-list] a');
      link.click();
      document.body.dataset.conflictNavigation = String(
        !document.querySelector('[data-group-panel="appearance"]').hidden);
      showConflictNotice(document.querySelector('[data-group-card]'));
      const button = document.querySelector('[data-conflict-notice] button');
      await button.onclick();
      document.body.dataset.exceptionSaved = String(
        !document.querySelector('[data-conflict-notice]') &&
        document.querySelector('[data-group-notice]')
          .textContent.includes('已設為例外'));
      const form = document.querySelector('[data-group-form]');
      const box = () => document.querySelector('[data-conflict-notice]');
      const feedback = document.querySelector('.image-feedback');
      await saveImageGroup(form, 'text', 'new');
      await saveImageGroup(form, 'appearance', 'new');
      feedback.querySelector('button').click();
      await new Promise(resolve => setTimeout(resolve, 0));
      document.body.dataset.undoCleared = String(
        !box() && form.closest('[data-group-card]').dataset.group === 'text');
      await saveImageGroup(form, 'appearance', 'new');
      await saveImageGroup(form, 'text', 'new');
      document.body.dataset.directCleared = String(!box());

      await saveImageGroup(form, 'appearance', 'new');
      const other = form.closest('[data-group-card]').cloneNode(true);
      other.dataset.groupCard = 'other';
      other.id = 'image-other';
      other.querySelector('.image-sources').dataset.activityTitle = '測試活動';
      form.closest('[data-group-card]').after(other);
      const otherForm = other.querySelector('[data-group-form]');
      await saveImageGroup(otherForm, 'appearance', '');
      await saveImageGroup(form, 'text', 'new');
      document.body.dataset.latestConflict = String(
        document.querySelectorAll('[data-conflict-notice]').length === 1 &&
        box().textContent.includes('測試活動'));
      await saveImageGroup(form, 'appearance', 'new');
      failSave = true;
      const revert = box().querySelectorAll('button')[1];
      const before = requests;
      const pending = revert.onclick();
      const busy = revert.disabled && box().textContent.includes('處理中');
      revert.click();
      await pending;
      document.body.dataset.busyVisible = String(busy && requests === before + 1);
      document.body.dataset.errorVisible = String(!revert.disabled &&
        feedback.textContent.includes('未能儲存') &&
        !box().textContent.includes('未能儲存'));
      failSave = false;
      feedback.querySelector('button').click();
      await new Promise(resolve => setTimeout(resolve, 0));
      document.body.dataset.retried = String(
        !box() && feedback.textContent.includes('已復原'));
      showGroup('unused');
      failSave = true;
      await saveImageGroup(form, 'appearance', 'renamed');
      document.body.dataset.hiddenError = String(
        feedback.textContent.includes('未能儲存') &&
        !!feedback.querySelector('button'));
      failSave = false;
      feedback.querySelector('button').click();
      await new Promise(resolve => setTimeout(resolve, 0));
      document.body.dataset.renameRetried = String(
        form.elements.title.value === 'renamed' &&
        feedback.textContent.includes('名稱已儲存'));
      // Expose the measured DOM to --dump-dom, which only prints the outer page.
      parent.document.body.replaceWith(document.body.cloneNode(true));
    })();
    </script>"""
    )
    result = render_group_page(html, tmp_path, viewport)
    assert 'data-saved-url="/image-text/action"' in result.stdout
    assert 'data-group="appearance"' in result.stdout
    assert 'data-immediate-conflict="true"' in result.stdout
    assert 'data-conflict-navigation="true"' in result.stdout
    assert 'data-exception-saved="true"' in result.stdout
    width = float(re.search(r'data-field-width="([0-9.]+)"', result.stdout)[1])
    inner_width = re.search(r'data-viewport-width="(\d+)"', result.stdout)[1]
    print(f"Rule editor at {viewport}px: {width}px, innerWidth={inner_width}")
    assert f'data-viewport-width="{viewport}"' in result.stdout
    assert 'data-media-matches="true"' in result.stdout
    if viewport == 1280:
        assert width >= 600
    for check in (
        "fits",
        "editor-stacked",
        "compact-conflict",
        "latest-conflict",
        "undo-cleared",
        "direct-cleared",
        "busy-visible",
        "error-visible",
        "hidden-error",
        "retried",
        "rename-retried",
    ):
        assert f'data-{check}="true"' in result.stdout


def test_97_unused_owned_image_survives_originals_and_inventory(monkeypatch):
    from app import image_routes
    from app.images import attach_appearances, attach_images

    note = dict(
        id="one",
        title="??",
        official_url="https://example.com",
        methods=[dict(id="m", title="??")],
    )
    context = dict(
        shop_images=[], images=[], method_images={"m": [URL]}, announcement=False
    )
    evidence = {"s": dict(source_id="s", text="", structure={"image": URL})}
    links = [dict(method_id="m", source_id="s", role="own")]
    records = {URL: dict(saved_group={"group": "unused"}, selected=True)}
    attach_images(note, context, evidence, records, links=links, is_v2=True)
    attach_appearances(note, context, evidence, records, links)
    assert evidence["s"]["images"][0]["url"] == URL
    note["original_images"] = list(evidence.values())
    monkeypatch.setattr(
        image_routes,
        "search_catalog",
        lambda *a, **k: [dict(activity_id="one", state="???")],
    )
    monkeypatch.setattr(image_routes, "inventory_notes", lambda *a, **k: {"one": note})
    assert URL in image_routes.inventory(None, None)
    assert note["methods"][0]["images"] == []


def test_paused_read_job_explains_quota(web, image_engine):
    from bs4 import BeautifulSoup

    from app.image_jobs import jobs

    with image_engine.begin() as c:
        c.execute(
            jobs.insert().values(
                id="paused-read",
                operation="read",
                status="paused",
                message="CliFailure: quota password=private",
                urls=[URL],
                cursor=0,
                results={URL: {"error": "quota"}},
            )
        )
    page = BeautifulSoup(web[0].get("/image-text").text, "html.parser")
    job = page.select_one('[data-image-job="paused-read"]')
    assert "用完" in job.text and "繼續" in job.text and "重新分類" not in job.text
    assert (
        "複製給 Claude" in job.text
        and "private" not in str(page)
        and "quota" not in str(page)
    )
