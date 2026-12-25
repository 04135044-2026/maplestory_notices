"""Verify payload counts on real libpq results without scale data."""

import pytest
import sqlalchemy as sa
from scale_support import measure_request

pytestmark = pytest.mark.scale


@pytest.mark.database
def test_raw_rows_bytes_and_non_consuming_measurement(test_database):
    with test_database.engine.connect() as conn:
        with measure_request(conn) as measured:
            result = conn.execute(
                sa.text(
                    "SELECT * FROM (VALUES ('中文'::text, 12, NULL::text), "
                    "('a', -3, '')) AS t(a,b,c)"
                )
            )
            assert result.fetchall() == [("中文", 12, None), ("a", -3, "")]
            assert conn.execute(sa.text("SELECT 1 WHERE false")).fetchall() == []
        assert len(measured.queries) == 2
        assert measured.rows == 2
        assert measured.bytes == 11  # UTF-8: 6+2+0 + 1+2+0
        conn.execute(sa.text("SELECT 123"))
        assert len(measured.queries) == 2


@pytest.mark.database
def test_meter_removed_after_exception(test_database):
    with test_database.engine.connect() as conn:
        with pytest.raises(ValueError):
            with measure_request(conn) as measured:
                conn.execute(sa.text("SELECT 'é'"))
                raise ValueError("stop")
        conn.execute(sa.text("SELECT 1"))
        assert measured.rows == 1
        assert measured.bytes == 2


@pytest.mark.database
def test_html_query_exclusion(test_database):
    from conftest import seeded_schema

    from app import models as m

    def seed(conn):
        conn.execute(
            m.notices.insert(),
            dict(id="n", url="https://example.invalid", title="n", kind="event"),
        )
        conn.execute(
            m.source_snapshots.insert(),
            dict(
                id="s", notice_id="n", filename="s.html", sha256="0" * 64, html=b"abc"
            ),
        )

    with seeded_schema(test_database, seed) as (conn, _, _, _):
        with measure_request(conn) as measured:
            conn.execute(
                sa.select(
                    m.source_snapshots.c.html.label("notice_html"),
                    m.source_snapshots.c.id,
                )
            ).all()
            conn.execute(sa.select(m.source_snapshots.c.html)).all()
            conn.execute(sa.select(m.source_snapshots.c.id)).all()
        assert [q["includes_html"] for q in measured.queries] == [True, True, False]
        assert measured.bytes_without_html == 1
        assert measured.bytes > measured.bytes_without_html
