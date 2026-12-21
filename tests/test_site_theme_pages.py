"""Export real route HTML without entering application lifespan."""

import os
from pathlib import Path

import sqlalchemy as sa
from fastapi.testclient import TestClient
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.main import create_app, search_connection
from app.periods import FIXED_NOW


def test_export(imported, settings, tmp_path):
    conn, *_ = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    client = TestClient(app)
    out = Path(os.environ.get("SITE_THEME_PAGES_DIR", str(tmp_path)))
    aid = conn.scalar(sa.select(m.activities.c.id).limit(1))
    routes = {
        "home": "/",
        "calendar": "/calendar?month=2026-12",
        "qa": "/qa",
        "activity": f"/activities/{aid}",
        "manage": f"/activities/{aid}/manage",
        "watch": "/watch",
        "discover": "/discover",
        "terms": "/terms",
        "rewards": "/rewards/classes",
        "stats": "/stats/models",
    }
    for name, url in routes.items():
        response = client.get(url)
        assert response.status_code == 200, (url, response.status_code)
        assert 'class="site-header"' in response.text
        assert 'class="mobile-navigation"' in response.text
        assert "非官方網站" in response.text
        (out / f"{name}.html").write_text(response.text, encoding="utf-8")
    client.close()
