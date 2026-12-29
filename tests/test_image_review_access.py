"""Saved appearances remain public while image mutations are forbidden."""

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_image_text_compat import snapshot
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.db import Database
from app.image_jobs import ImageWorker, images
from app.image_review import urls
from app.main import create_app, search_connection
from app.periods import FIXED_NOW


@pytest.mark.parametrize("mode", ["disabled", "read_only"])
def test_saved_appearance_survives_forbidden_mutations(
    summary_db, settings, monkeypatch, mode
):
    conn, _, _, _ = summary_db
    url = "https://tw.hicdn.beanfun.com/test.png"
    activity_ids = list(conn.scalars(sa.select(m.activities.c.id)))
    conn.execute(urls.insert().values(url=url, sha256="a" * 64))
    conn.execute(
        images.insert().values(
            sha256="a" * 64,
            selected=False,
            classification={
                "manual": True,
                "data": {"group": "appearance", "title": "Saved appearance"},
            },
        )
    )
    app = create_app(settings, database=Database(), clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    app.state.image_text_enabled = mode != "disabled"
    app.state.read_only = mode == "read_only"
    app.state.image_worker = ImageWorker(conn.engine, enabled=True)

    def forbidden(*args, **kwargs):
        pytest.fail("Forbidden image mutations must not start a worker or model")

    monkeypatch.setattr(app.state.image_worker, "create", forbidden)
    monkeypatch.setattr("app.image_cli.subprocess.run", forbidden)
    tables = [
        *m.metadata.sorted_tables,
        *images.metadata.sorted_tables,
        *urls.metadata.sorted_tables,
    ]
    before = {table.name: snapshot(conn, table) for table in tables}

    def assert_appearance(client):
        figures = []
        for aid in activity_ids:
            page = client.get(f"/activities/{aid}")
            assert page.status_code == 200
            html = BeautifulSoup(page.text, "html.parser")
            figures.extend(html.select(".appearance-previews figure"))
        assert len(figures) == 1
        figure = figures[0]
        assert figure.select_one("img")["src"] == url
        assert "Saved appearance" in figure.get_text()

    with TestClient(app) as client:
        assert_appearance(client)
        for form in (
            {"action": "group", "sha": "a" * 64, "group": "unused"},
            {
                "action": "group",
                "sha": "a" * 64,
                "group": "appearance",
                "title": "Changed name",
            },
            {"action": "reclassify"},
        ):
            response = client.post(
                "/image-text/action", data=form, follow_redirects=False
            )
            assert response.status_code == 403
            assert {table.name: snapshot(conn, table) for table in tables} == before
            assert_appearance(client)
