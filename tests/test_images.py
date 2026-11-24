"""Image migration, safe read-only delivery and the frozen legacy player oracle."""

import hashlib
import json

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import ROOT
from app.images import IMAGE_MIMES, attach_images, official_image_url
from app.import_node import import_backup
from app.main import create_app, search_connection, templates
from app.notes import activity_note
from app.periods import FIXED_NOW

GOLDEN = json.loads(
    (ROOT / "tests/fixtures/node_activity_images.json").read_text(encoding="utf-8")
)


def hashed(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/a.png",
        "http://tw.hicdn.beanfun.com/a.png",
        "https://tw.hicdn.beanfun.com.evil.example/a.png",
        "//tw.hicdn.beanfun.com/a.png",
        "https://user@tw.hicdn.beanfun.com/a.png",
        "https://tw.hicdn.beanfun.com:444/a.png",
        "https://tw.hicdn.beanfun.com\\@evil.example/a.png",
        "javascript:alert(1)",
        "https://tw.hicdn.beanfun.com/\na.png",
        "https://[invalid/a.png",
    ],
)
def test_untrusted_images_are_not_loadable(url):
    assert not official_image_url(url)


def projected(*, announcement=False, verified=None, selected=True):
    url = 'https://tw.hicdn.beanfun.com/a.png?alt="<script>&'
    note = {"id": "activity", "methods": [{"id": "one"}, {"id": "two"}]}
    context = {
        "announcement": announcement,
        "snapshot": "current",
        "shop_images": [],
        "images": [url],
        "method_images": {"one": [url, url], "two": [url]},
    }
    records = {
        url: {
            "asset_sha256": "a" * 64,
            "version": "v1",
            "selected": selected,
            "selected_for": {"activity": selected},
            "appearance": '<script>"圖說&</script>',
            "verified_text": {"activity": verified} if verified else {},
        }
    }
    evidence = {
        "source": {
            "source_id": "source",
            "text": '<img onerror="bad">',
            "structure": {"image": url},
        }
    }
    attach_images(note, context, evidence, records)
    return note, context, evidence, records


def test_placement_local_priority_lazy_originals_escaping_and_verified_text():
    verified = {
        "text": '<script>"核對&</script>',
        "version": "v1",
        "methodId": "one",
        "snapshot": "current",
    }
    note, context, evidence, records = projected(verified=verified)
    assert len(note["methods"][0]["images"]) == 1
    assert note["methods"][1]["images"] == [] and note["images"] == []
    image = note["methods"][0]["images"][0]
    assert image["src"] == "/images/" + "a" * 64
    assert image["verified_text"]["method_id"] == "one"
    source = evidence["source"]
    html = BeautifulSoup(
        templates.get_template("components.html").module.original(source), "html.parser"
    )
    assert html.img["loading"] == "lazy" and not html.img.has_attr("src")
    assert html.img["data-src"] == image["src"]
    assert html.img["alt"] == source["text"]
    assert not html.select(".verified-image-text")
    selected = BeautifulSoup(
        templates.get_template("components.html").module.image_figure(image),
        "html.parser",
    )
    assert selected.select_one(".verified-image-text pre").text == verified["text"]
    assert not selected.select("script, [onerror]")
    assert not html.select("script, [onerror]")
    # The external official URL is used only if no immutable local bytes exist.
    url = image["url"]
    records[url]["asset_sha256"] = None
    attach_images(note, context, evidence, records)
    assert evidence["source"]["images"][0]["src"] == url
    html = BeautifulSoup(
        templates.get_template("components.html").module.original(source), "html.parser"
    )
    assert html.img["data-src"] == url and not html.select("script")
    source["structure"]["image"] = "https://evil.example/image.png"
    attach_images(note, context, evidence, records)
    assert not evidence["source"]["images"]
    html = BeautifulSoup(
        templates.get_template("components.html").module.original(source), "html.parser"
    )
    assert not html.select("img") and html.pre.text == source["text"]


def test_global_selection_fallback_agent_selection_and_missing_bytes():
    note, context, evidence, records = projected()
    url = context["images"][0]
    records[url]["selected"] = None
    context["shop_images"] = [url]
    attach_images(note, context, evidence, records)
    assert len(note["methods"][0]["images"]) == 1
    saved = records.pop(url)
    attach_images(note, context, evidence, records)
    assert note["methods"][0]["images"][0]["src"] == url
    records[url] = saved
    context["announcement"] = True
    records[url]["selected_for"] = {}
    attach_images(note, context, evidence, records)
    assert not note["methods"][0]["images"]
    records[url]["selected_for"] = {"activity": True}
    records[url]["asset_sha256"] = None
    attach_images(note, context, evidence, records)
    assert note["methods"][0]["images"][0]["src"] == url
    assert evidence["source"]["images"][0]["src"] == url


@pytest.mark.parametrize("scope", ["method", "shared"])
@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("trusted", [False, True])
def test_selected_images_use_only_official_urls_and_prefer_local_bytes(
    scope, stored, trusted
):
    note, context, evidence, records = projected()
    previous_url = context["images"][0]
    url = previous_url if trusted else 'https://evil.example/a.png?alt="<script>&'
    record = records.pop(previous_url)
    record["asset_sha256"] = "a" * 64 if stored else None
    records[url] = record
    context["images"] = [url]
    context["method_images"] = (
        {"one": [url, url], "two": [url]} if scope == "method" else {}
    )
    attach_images(note, context, evidence, records)
    figures = note["methods"][0]["images"] if scope == "method" else note["images"]
    assert len(figures) == int(trusted)
    if not trusted:
        assert not note["images"] and not any(m["images"] for m in note["methods"])
        return
    src = "/images/" + "a" * 64 if stored else url
    assert figures[0]["src"] == src
    assert figures[0]["method_id"] == ("one" if scope == "method" else None)
    assert not note["methods"][1]["images"]
    html = BeautifulSoup(
        templates.get_template("components.html").module.image_figure(figures[0]),
        "html.parser",
    )
    assert html.img["src"] == html.a["href"] == src
    assert html.img["loading"] == "lazy" and not html.img.has_attr("data-src")
    assert html.figcaption.text == record["appearance"]
    assert not html.select("script, [onerror]")


@pytest.mark.parametrize(
    "template,title,method_title,role,expected",
    [
        ("beanfun-eventad-19129-hierarchy-v1", "點數商店", "參與方式", "own", True),
        ("beanfun-eventad-19129-hierarchy-v1", "活動", "點數商店", "own", False),
        ("beanfun-event-layout-v1", "活動", "點數商店", "own", True),
        ("beanfun-event-layout-v1", "活動", "點數商店", "shared", False),
        ("beanfun-event-layout-v1", "活動", "參與方式", "own", False),
        ("agent-v1", "點數商店", "點數商店", "own", False),
    ],
)
def test_missing_shop_context_is_restored_from_template_and_owned_sources(
    template, title, method_title, role, expected
):
    note, context, evidence, _ = projected()
    url = context["images"][0]
    note["title"] = title
    note["methods"][0]["title"] = method_title
    note["methods"][1]["title"] = "其他方法"
    context["method_images"] = {}
    links = [{"method_id": "one", "role": role, "source_id": "source"}]
    attach_images(note, context, evidence, {}, template=template, links=links)
    assert bool(note["images"]) is expected
    if expected:
        assert note["images"][0]["src"] == url
        assert note["images"][0]["sha256"] is None
        # An explicit deselection still takes priority over the shop default.
        attach_images(
            note,
            context,
            evidence,
            {url: {"selected": False}},
            template=template,
            links=links,
        )
        assert not note["images"]


@pytest.mark.parametrize(
    "announcement,version,snapshot,valid",
    [
        (False, "v1", "old", True),
        (False, "old", "current", False),
        (True, "v1", "current", True),
        (True, "v1", "old", False),
    ],
)
def test_verified_text_requires_matching_image_version_and_agent_snapshot(
    announcement, version, snapshot, valid
):
    note, *_ = projected(
        announcement=announcement,
        verified={"text": "verified", "version": version, "snapshot": snapshot},
    )
    assert bool(note["methods"][0]["images"][0]["verified_text"]) is valid
    note, *_ = projected(announcement=announcement, selected=False)
    assert not any(method["images"] for method in note["methods"])


@pytest.mark.database
def test_image_route_bytes_mime_headers_and_invalid_hashes(imported, settings):
    connection, *_ = imported
    app = create_app(settings)
    app.dependency_overrides[search_connection] = lambda: connection
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        with TestClient(app) as client:
            loader = client.get("/note-images.js")
            assert loader.status_code == 200 and loader.headers[
                "content-type"
            ].startswith("text/javascript")
            for mime in [*sorted(IMAGE_MIMES), "text/html", None]:
                content = str(mime).encode()
                sha = hashlib.sha256(content).hexdigest()
                connection.execute(
                    m.image_assets.insert().values(
                        sha256=sha, content=content, mime=mime
                    )
                )
                statements.clear()
                response = client.get("/images/" + sha)
                assert len(statements) == 1 and statements[0].lstrip().startswith(
                    "SELECT"
                )
                if mime in IMAGE_MIMES:
                    assert (
                        response.content == content
                        and response.headers["content-type"] == mime
                    )
                    assert response.headers["x-content-type-options"] == "nosniff"
                    assert (
                        response.headers["cache-control"]
                        == "public, max-age=31536000, immutable"
                    )
                else:
                    assert response.status_code == 404
            for sha in ["A" * 64, "a" * 63, "g" * 64, "short", "a" * 65, "0" * 64]:
                statements.clear()
                assert client.get("/images/" + sha).status_code == 404
                assert len(statements) == (1 if sha == "0" * 64 else 0)
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)


@pytest.mark.database
def test_revision_five_replay_only_fills_missing_image_metadata(imported):
    connection, backup, report = imported
    original_counts = {
        t.name: connection.scalar(sa.select(sa.func.count()).select_from(t))
        for t in m.metadata.sorted_tables
    }
    connection.execute(m.image_records.delete())
    connection.execute(m.image_assets.update().values(mime=None))
    connection.execute(m.activity_versions.update().values(image_context=None))
    connection.execute(
        m.import_batches.update().values(report={**report, "import_revision": 5})
    )
    updated = import_backup(connection, backup)
    assert updated["import_revision"] == 6
    assert (
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.activity_versions)
            .where(m.activity_versions.c.image_context.is_(None))
        )
        == 0
    )
    assert all(
        connection.scalar(sa.select(sa.func.count()).select_from(t))
        == original_counts[t.name]
        for t in m.metadata.sorted_tables
    )
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.image_records)) == 25
    )
    assert (
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.image_assets)
            .where(m.image_assets.c.mime.is_(None))
        )
        == 0
    )
    first = connection.execute(sa.select(m.image_records)).mappings().first()
    connection.execute(
        m.image_records.update()
        .where(m.image_records.c.url == first["url"])
        .values(selected=False, appearance="Preserved caption")
    )
    connection.execute(
        m.import_batches.update().values(report={**updated, "import_revision": 5})
    )
    import_backup(connection, backup)
    row = (
        connection.execute(
            sa.select(m.image_records).where(m.image_records.c.url == first["url"])
        )
        .mappings()
        .one()
    )
    assert row["selected"] is False and row["appearance"] == "Preserved caption"
    assert import_backup(connection, backup) == updated


@pytest.mark.database
def test_all_75_activity_images_against_actual_node_player_renderer(
    imported, settings, record_property
):
    connection, backup, _ = imported
    assert backup.sha256 == GOLDEN["backup_sha256"] and len(GOLDEN["entries"]) == 75
    fallback = hashed("官方原圖 · 物品對應待確認")
    differences = []
    verified_count = 0
    image_count = remote_count = 0
    unplaced_verified = set()
    for expected in GOLDEN["entries"]:
        note = activity_note(
            connection, expected["id"], now=FIXED_NOW, for_display=True
        )
        assert [method["id"] for method in note["methods"]] == [
            method["id"] for method in expected["methods"]
        ]
        for actual, golden in [
            *zip(note["methods"], expected["methods"], strict=True),
            ({"id": None, "images": note["images"]}, {"images": expected["shared"]}),
        ]:
            assert [
                (image["sha256"], hashed(image["url"])) for image in actual["images"]
            ] == [(image["sha256"], image["url_hash"]) for image in golden["images"]]
            for image, legacy in zip(actual["images"], golden["images"], strict=True):
                image_count += 1
                remote_count += image["sha256"] is None
                assert image["src"] == (
                    "/images/" + image["sha256"] if image["sha256"] else image["url"]
                )
                assert official_image_url(image["url"])
                if legacy["caption_hash"] == fallback:
                    assert image["caption"] == "官方原圖"
                    differences.append(
                        {
                            "activity_id": note["id"],
                            "method_id": actual["id"],
                            "sha256": image["sha256"],
                            "url_hash": legacy["url_hash"],
                            "reason": "Fallback caption changed to maintainer wording",
                        }
                    )
                else:
                    assert hashed(image["caption"]) == legacy["caption_hash"]
        all_images = [
            *note["images"],
            *(image for method in note["methods"] for image in method["images"]),
        ]
        verified = [image for image in all_images if image["verified_text"]]
        placed_urls = {image["url"] for image in all_images}
        unplaced_verified.update(
            (note["id"], hashed(image["url"]))
            for source in note["original_images"]
            for image in source["images"]
            if image["verified_text"] and image["url"] not in placed_urls
        )
        verified_count += len(verified)
        assert sorted(
            (
                hashed(image["url"])[:24],
                image["verified_text"]["method_id"],
                hashed(image["verified_text"]["text"]),
            )
            for image in verified
        ) == sorted(
            (v["id"], v["method_id"], v["text_hash"]) for v in expected["verified"]
        )
        page = BeautifulSoup(
            templates.get_template("activity.html").render(note=note), "html.parser"
        )
        assert len(page.select(".verified-image-text")) == len(verified)
        assert not page.select(
            ".method-originals .verified-image-text, "
            ".official-originals .verified-image-text, "
            ".summary-originals .verified-image-text"
        )
        for method in note["methods"]:
            assert len(
                page.find(id=method["id"]).select(
                    ":scope > .official-image > .verified-image-text"
                )
            ) == sum(bool(image["verified_text"]) for image in method["images"])
        for method in note["methods"]:
            section = page.find(id=method["id"])
            direct = section.select(":scope > figure.official-image")
            assert [f.img["src"] for f in direct] == [
                image["src"] for image in method["images"]
            ]
            assert all(f.img["loading"] == "lazy" for f in direct)
            if direct:
                assert direct[-1].find_next_sibling("details")["class"] in [
                    ["method-originals"],
                    ["official-originals"],
                ]
        assert all(not image.has_attr("src") for image in page.select("details img"))
    assert verified_count == 2
    assert image_count == 35 and remote_count == 10
    assert len(differences) == 34
    assert not unplaced_verified
    record_property("unplaced_verified_image_count", len(unplaced_verified))
    record_property("node_image_differences", json.dumps(differences))
