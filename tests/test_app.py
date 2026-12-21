from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import OperationalError

from app.db import Database
from app.main import create_app, search_connection


@pytest.mark.parametrize("path", ["/watch", "/activities/missing/manage"])
def test_read_only_watch_returns_html_404_before_database_access(settings, path):
    settings.maple_py_read_only = True
    app = create_app(settings)

    def forbidden():
        pytest.fail("Hidden watch pages must not request a database connection")

    app.dependency_overrides[search_connection] = forbidden
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "找不到這個頁面" in response.text
    assert 'role="alert"' in response.text
    assert "我的關注" not in response.text


def test_health_without_database_and_html_inherits_base(settings):
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/health")
        assert response.status_code == 503
        assert response.json() == {
            "service": "maple-python",
            "status": "degraded",
            "database": {"connected": False, "status": "not_configured"},
        }
        home = client.get("/")
        assert home.status_code == 200
        assert '<html lang="zh-Hant">' in home.text
        assert 'class="site-header"' in home.text
        assert '<h1 class="home-title visually-hidden">活動與獎勵</h1>' in home.text


def test_health_reports_connection_and_releases_pool(settings):
    engine = MagicMock(spec=Engine)
    with TestClient(create_app(settings, database=Database(engine))) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["database"] == {"connected": True, "status": "connected"}
    engine.dispose.assert_called_once()


def test_database_failure_logs_traceback_but_response_is_generic(settings, caplog):
    engine = MagicMock(spec=Engine)
    engine.connect.side_effect = OperationalError(
        "SELECT 1", {}, RuntimeError("private driver failure")
    )
    with TestClient(create_app(settings, database=Database(engine))) as client:
        response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["database"] == {"connected": False, "status": "unavailable"}
    assert "private driver failure" not in response.text
    assert any(
        r.exc_info and "Database health check failed" in r.message
        for r in caplog.records
    )
    assert "private driver failure" in caplog.text


@pytest.mark.parametrize("path", ["/api/search", "/"])
def test_mid_query_database_failure_logs_original_traceback_and_safe_response(
    settings,
    caplog,
    path,
    monkeypatch,
):
    engine = MagicMock(spec=Engine)
    connection = MagicMock(spec=Connection)
    engine.connect.return_value.__enter__.return_value = connection
    first_select = MagicMock()
    first_select.mappings.return_value = [
        {
            "catalog_order": 0,
            "version_id": "version",
            "snapshot_id": "snapshot",
            "notice_html": b"",
            "published_date": None,
        }
    ]
    internal = "private query failure postgresql://private:secret@localhost/private"
    error = OperationalError("SELECT methods", {}, RuntimeError(internal))
    monkeypatch.setattr("app.main.SummaryWorker.start", lambda self: None)
    connection.execute.side_effect = [first_select, error]
    with TestClient(create_app(settings, database=Database(engine))) as client:
        response = client.get(path, params={"q": "椅子"})
    assert connection.execute.call_count == 2
    assert response.status_code == 503
    assert "搜尋暫時無法使用" in response.text
    assert internal not in response.text
    assert (
        "postgresql://" not in response.text and "SELECT methods" not in response.text
    )
    if path == "/":
        assert response.headers["content-type"].startswith("text/html")
        assert '<p role="alert">' in response.text and "返回名稱搜尋" in response.text
    else:
        assert response.json() == {"detail": "搜尋暫時無法使用，請稍後再試"}
    records = [r for r in caplog.records if r.message == "Search database query failed"]
    assert len(records) == 1
    assert records[0].exc_info[1] is error and records[0].exc_info[2] is not None
    assert internal in caplog.text


def test_unhandled_exception_logs_original_traceback_and_returns_generic_error(
    settings, caplog
):
    app = create_app(settings)

    @app.get("/_test/failure")
    def fail():
        raise RuntimeError("private application failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/_test/failure")
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert any(
        r.exc_info and "Unhandled request error" in r.message for r in caplog.records
    )
    assert "private application failure" in caplog.text


@pytest.mark.database
def test_health_with_real_test_database(settings, test_database):
    with TestClient(create_app(settings, database=test_database)) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["database"]["connected"] is True
