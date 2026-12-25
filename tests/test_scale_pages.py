"""Stage 1 observations only: no performance budgets."""

import json
from time import perf_counter

import pytest
import sqlalchemy as sa
from conftest import seeded_schema
from fastapi.testclient import TestClient
from scale_support import NOW, measure_request, seed_scale

from app import models as m
from app.db import Database
from app.main import create_app, search_connection


@pytest.fixture(scope="module")
def scale_data(test_database):
    start = perf_counter()
    with seeded_schema(test_database, seed_scale) as (conn, _, schema, report):
        report["setup_seconds"] = perf_counter() - start
        assert (
            conn.scalar(
                sa.select(sa.func.sum(sa.func.char_length(m.original_blocks.c.text)))
            )
            == 590688
        )
        assert (
            conn.scalar(
                sa.select(sa.func.count())
                .select_from(m.periods)
                .where(m.periods.c.activity_version_id.like("v%"))
            )
            == 1592
        )
        html_bytes = conn.scalar(
            sa.select(
                sa.func.sum(sa.func.octet_length(m.source_snapshots.c.html))
            ).select_from(
                m.activities.join(
                    m.source_snapshots,
                    m.activities.c.snapshot_id == m.source_snapshots.c.id,
                )
            )
        )
        assert abs(html_bytes / 24700000 - 1) <= 0.1
        assert report["activity_characters"][report["longest"]] == max(
            report["activity_characters"].values()
        )
        yield conn, schema, report


@pytest.mark.scale
@pytest.mark.database
@pytest.mark.parametrize("page", ["home", "calendar", "qa", "detail", "search"])
def test_scale_page(scale_data, settings, page, tmp_path_factory):
    conn, schema, seed = scale_data
    assert conn.engine.url.database == "maple_test"
    assert conn.get_execution_options()["schema_translate_map"][None] == schema
    assert seed["characters"] == 590688
    assert abs(seed["html_activity_bytes"] / 24700000 - 1) <= 0.1
    for table, expected in seed["counts"].items():
        assert (
            conn.scalar(
                sa.select(sa.func.count()).select_from(m.metadata.tables[table])
            )
            == expected
        )
    for table, expected in [
        ("notices", 151),
        ("source_snapshots", 102),
        ("activity_versions", 160),
        ("original_blocks", 19943),
        ("activity_blocks", 4846),
        ("method_versions", 387),
        ("method_blocks", 6204),
        ("cash_slot_names", 26604),
        ("activities", 114),
        ("methods", 293),
        ("rewards", 1654),
        ("periods", 5249),
    ]:
        assert (
            conn.scalar(
                sa.select(sa.func.count()).select_from(m.metadata.tables[table])
            )
            == expected
        )
    paths = dict(
        home="/",
        calendar="/calendar",
        qa="/qa",
        detail=f"/activities/{seed['longest']}",
        search="/?q=楓幣",
    )
    app = create_app(settings, database=Database(), clock=lambda: NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    with TestClient(app) as client:
        with measure_request(conn) as measured:
            response = client.get(paths[page])
    assert response.status_code == 200
    report = dict(
        page=page,
        path=paths[page],
        schema=schema,
        seed=seed,
        queries=len(measured.queries),
        rows=measured.rows,
        bytes=measured.bytes,
        bytes_without_html=measured.bytes_without_html,
        seconds=measured.seconds,
        response_bytes=len(response.content),
        statements=measured.queries,
    )
    # Worker-local pytest artifacts avoid shared output filenames.
    output = tmp_path_factory.getbasetemp() / f"scale-{page}.json"
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"SCALE_REPORT {output}")
