"""Statistics are private, escaped and bounded across data sizes and dates."""

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.db import Database
from app.main import create_app, search_connection
from app.model_stats import model_statistics

NOW = datetime(2026, 12, 5, 0, 30, tzinfo=UTC)


def call(number=1, **values):
    return {
        "run_id": "run",
        "target_key": "method",
        "method_id": "method",
        "attempt_number": number,
        "purpose": "摘要產生",
        "provider": "fake",
        "configured_model": "configured",
        "actual_model": "actual",
        "fallback": False,
        "retry": number - 1,
        "success": True,
        "occurred_at": NOW,
        "time_precision": "attempt_start",
        "duration_ms": 2500,
        "total_tokens": 30,
        "http_status": None,
        "error_type": None,
        "error_message": None,
        "service_code": None,
        **values,
    }


@pytest.fixture
def web(summary_db, settings):
    conn, _, config, _ = summary_db
    app = create_app(settings, database=Database(), clock=lambda: NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    with TestClient(app) as client:
        yield conn, client, app, config


def test_empty_unmigrated_period_validation_and_no_database(web, settings):
    conn, client, _, config = web
    page = client.get("/stats/models")
    assert page.status_code == 200 and "尚無模型呼叫紀錄" in page.text
    assert 'value="30" selected' in page.text
    assert client.get("/stats/models?period=14").status_code == 422
    command.downgrade(config, "0017_hidden_notice_skips")
    page = client.get("/stats/models")
    assert page.status_code == 200 and "升級至 0018_model_calls" in page.text
    with TestClient(create_app(settings, database=Database())) as disconnected:
        page = disconnected.get("/stats/models")
        assert page.status_code == 200 and "升級至 0018_model_calls" in page.text


def test_taipei_calendar_boundaries_and_all_periods(web):
    conn, client, *_ = web
    times = [
        "2026-12-05T00:00:00+00:00",
        "2026-11-28T16:00:00+00:00",  # Nov 29 00:00 Taipei: first of seven days.
        "2026-11-28T15:59:59+00:00",
        "2026-11-05T16:00:00+00:00",  # Nov 6 00:00 Taipei: first of thirty days.
        "2026-11-05T15:59:59+00:00",
        "2026-09-06T16:00:00+00:00",  # Sep 7 00:00 Taipei: first of ninety days.
        "2026-09-06T15:59:59+00:00",
        "2026-12-05T16:00:00+00:00",  # Tomorrow, excluded from dated windows.
    ]
    for i, value in enumerate(times):
        conn.execute(
            m.model_calls.insert().values(
                **call(i + 1, occurred_at=datetime.fromisoformat(value))
            )
        )
    for period, count in [("7", 2), ("30", 4), ("90", 6), ("all", 8)]:
        view = model_statistics(conn, NOW, period)
        assert view["totals"]["count"] == count
        assert client.get("/stats/models?period=" + period).status_code == 200


def test_attempt_success_final_method_unknown_tokens_and_escaped_failures(web):
    conn, client, *_ = web
    method = conn.execute(
        sa.select(m.methods.c.id, m.methods.c.activity_id).limit(1)
    ).one()
    conn.execute(
        m.model_calls.insert(),
        [
            call(
                1,
                method_id=method.id,
                success=False,
                actual_model=None,
                total_tokens=None,
                error_type="<script>bad</script>",
                error_message='<svg onload="bad()">',
                http_status=503,
                service_code="busy",
                time_precision="method_completed",
            ),
            call(2, method_id=method.id),
            call(
                1,
                run_id="another",
                target_key="",
                method_id=None,
                actual_model=None,
                purpose="評估",
                success=False,
                duration_ms=None,
                total_tokens=None,
            ),
        ],
    )
    view = model_statistics(conn, NOW)
    assert view["totals"] == {
        "count": 3,
        "success": 1,
        "tokens": 30,
        "token_known": 1,
        "duration_ms": 2500,
    }
    assert view["final_success"] == 1 and len(view["groups"]) == 3
    page = client.get("/stats/models")
    assert page.status_code == 200 and "33.3%" in page.text
    assert "2026/12/05 08:30" in page.text and "方法完成時間（約）" in page.text
    assert "svg onload" not in page.text and "&lt;script&gt;" not in page.text
    assert "HTTP" not in page.text and "another" not in page.text
    assert "原因不明" in page.text and "服務" in page.text
    soup = BeautifulSoup(page.text, "html.parser")
    assert soup.select_one(f'a[href="/activities/{method.activity_id}#{method.id}"]')
    assert "未提供" in page.text and "1／3" in page.text
    assert soup.select_one(".admin-bar a[aria-current=page]")["href"] == "/stats/models"
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls)) == 3


def test_recent_failures_are_twenty_latest_and_readonly_is_hidden(web):
    conn, client, app, *_ = web
    conn.execute(
        m.model_calls.insert(), [call(i + 1, success=False) for i in range(25)]
    )
    page = client.get("/stats/models?period=all")
    soup = BeautifulSoup(page.text, "html.parser")
    assert len(soup.select(".model-failure")) == 1
    assert "20 次" in soup.select_one(".model-failure").text
    view = model_statistics(conn, NOW, "all")
    assert [row["attempt_number"] for row in view["failures"]] == list(range(25, 5, -1))
    app.state.read_only = True
    assert client.get("/stats/models").status_code == 404
    assert "/stats/models" not in client.get("/").text
    assert client.post("/stats/models").status_code == 405


def test_five_selects_for_zero_one_and_many_calls(web):
    conn, client, *_ = web
    counts = []
    for size in (0, 1, 100):
        conn.execute(m.model_calls.delete())
        if size:
            conn.execute(m.model_calls.insert(), [call(i + 1) for i in range(size)])
        statements = []

        def capture(
            connection,
            cursor,
            statement,
            parameters,
            context,
            executemany,
            statements=statements,
        ):
            statements.append(statement)

        sa.event.listen(conn, "before_cursor_execute", capture)
        try:
            page = client.get("/stats/models")
            assert page.status_code == 200
        finally:
            sa.event.remove(conn, "before_cursor_execute", capture)
        assert all(
            statement.lstrip().upper().startswith("SELECT") for statement in statements
        )
        counts.append(len(statements))
    assert counts == [5, 5, 5]


def test_copy_reports_contain_only_safe_fields(web, tmp_path):
    from test_image_review import render_group_page

    conn, client, *_ = web
    raw = "key=private_key password=private_password https://example.org/?token=private_query"
    for i, delta in enumerate([0, 1, 86400]):
        conn.execute(
            m.model_calls.insert().values(
                **call(
                    i + 1,
                    success=False,
                    occurred_at=NOW - timedelta(seconds=delta),
                    error_type="PrivateError",
                    error_message=raw,
                )
            )
        )
    html = client.get("/stats/models?period=all").text
    assert conn.scalars(sa.select(m.model_calls.c.error_message)).all() == [raw] * 3
    for secret in ("private_key", "private_password", "private_query", "PrivateError"):
        assert secret not in html
    soup = BeautifulSoup(html, "html.parser")
    assert len(soup.select(".model-failure")) == 2
    script = client.get("/admin.js")
    assert script.status_code == 200
    html = html.replace(
        '<script src="/admin.js" defer></script>', f"<script>{script.text}</script>"
    )
    html += """<script>
    let copied='';
    Object.defineProperty(navigator,'clipboard',
      {value:{writeText:async text=>{copied=text;}}});
    document.querySelector('[data-copy-report]').click();
    document.body.dataset.safe=String(copied.includes('摘要產生') &&
      copied.includes('2026') && copied.includes('代號') &&
      !/private_|PrivateError/.test(copied));
    parent.document.body.replaceWith(document.body.cloneNode(true));
    </script>"""
    assert 'data-safe="true"' in render_group_page(html, tmp_path, 1350).stdout
