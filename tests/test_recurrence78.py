from copy import deepcopy
from datetime import datetime

from test_summary_apply import summary_db as summary_db

from app.periods import TAIPEI, activity_state, period_text
from app.recurrence import recurrence_rule

SOURCE = {"id": "official", "text": "以兩週為週期進行，星期五18點 ~ 星期天22點"}
# Synthetic maintainer evidence; never read private rollout artifacts.
ANCHOR = {
    "start": "2026-12-18T18:00:00+08:00",
    "end": "2026-12-20T22:00:00+08:00",
    "not_before": "2026-07-31T18:00:00+08:00",
    "timezone": "Asia/Taipei",
    "source_type": "maintainer",
    "source_note": "Synthetic regression anchor",
    "phases": [
        {"name": "Test phase", "start_minutes": 3030, "end_minutes": 3060},
        {"name": "Test closing", "start_minutes": 3060, "end_minutes": 3120},
    ],
}
NOW = datetime(2026, 12, 22, tzinfo=TAIPEI)


def test_evidence_is_returned_once_per_version(summary_db):
    from test_summary_apply import HTML, reimport

    from app.periods import _current_period_query
    from app.recurrence_store import evidence_query

    conn, _, _, _ = summary_db
    reimport(conn, HTML.replace("活動資格：每個帳號", SOURCE["text"]))
    rows = list(conn.execute(evidence_query(_current_period_query(), conn)).mappings())
    versions = {r["activity_version_id"] for r in rows}
    assert len(rows) > len(versions)
    evidence = [r for r in rows if r["recurrence_sources"]]
    assert len(evidence) == len({r["activity_version_id"] for r in evidence})
    assert any(
        SOURCE["text"] in s["text"] for r in evidence for s in r["recurrence_sources"]
    )

    reimport(conn, HTML)
    rows = list(conn.execute(evidence_query(_current_period_query(), conn)).mappings())
    assert not any(r["recurrence_sources"] for r in rows)


def test_invalid_optional_phases_preserve_occurrences():
    from app.recurrence_store import label, project, windows

    for phases in [
        None,
        {},
        [None],
        [{"name": "invalid", "start_minutes": -1, "end_minutes": 30}],
        [{"name": "invalid", "start_minutes": 0, "end_minutes": 3121}],
        [{"name": "invalid", "start_minutes": 30, "end_minutes": 30}],
        [{"name": "invalid", "start_minutes": "0", "end_minutes": 30}],
    ]:
        anchor = {**ANCHOR, "phases": phases}
        period = project({("a", None): {}}, {"a": (recurrence_rule(SOURCE), anchor)})[
            ("a", None)
        ]["participation"]
        assert windows(period, NOW, NOW.replace(month=1, year=2027))
        text = label(period, NOW)
        assert "下次 2027/01/01 18:00" in text
        assert "invalid" not in text and "派對競技場" not in text


def test_projection_all_scopes_and_preserves_input():
    from app.recurrence_store import project

    values = {
        ("a", None): {"participation": {"source": None}},
        ("a", "m"): {"participation": {"source": None}},
        ("b", None): {"participation": {"source": None}},
    }
    before = deepcopy(values)
    result = project(values, {"a": (recurrence_rule(SOURCE), ANCHOR)})
    assert values == before
    assert result[("b", None)] == before[("b", None)]
    for key in [("a", None), ("a", "m")]:
        assert activity_state(result[key], NOW) == "進行中"
        text = period_text(result[key]["participation"], now=NOW)
        assert (
            "常駐" in text and "2026/12/18 18:00" in text and "2027/01/01 18:00" in text
        )
        assert "每兩週舉辦一次，依 2026/07/31 首次舉辦日推算" in text
        assert "工單" not in text and ANCHOR["source_note"] not in text


def test_missing_or_mismatched_anchor_stays_unknown():
    from app.recurrence_store import project

    values = {("a", None): {"participation": {"source": SOURCE, "permanent": True}}}
    for anchor in [None, {**ANCHOR, "start": "2026-12-19T18:00:00+08:00"}]:
        result = project(values, {"a": (recurrence_rule(SOURCE), anchor)})
        assert activity_state(result[("a", None)], NOW) == "時間待確認"


def test_calendar_lower_bound_and_export():
    from app.calendar import build_month
    from app.calendar_export import export_activities
    from app.recurrence_store import project

    base = {"participation": {"source": SOURCE}}
    enriched = project({("a", None): base}, {"a": (recurrence_rule(SOURCE), ANCHOR)})[
        ("a", None)
    ]
    record = dict(
        activity_id="a",
        activity_title="活動",
        notice_id="n",
        notice_title="公告",
        timeline=base,
        methods=[],
    )
    record["timeline"] = enriched
    from datetime import date

    from app.calendar_export import export_calendar

    activities = export_activities([record])
    ics = export_calendar(
        activities,
        NOW,
        "https://example.test",
        {},
        start=date(2027, 1, 1),
        end=date(2027, 1, 31),
    )
    assert ics.count("BEGIN:VEVENT") == 3
    assert "每兩週舉辦一次，依 2026/07/31 首次舉辦日推算" in ics.replace("\r\n ", "")
    assert "工單" not in ics and ANCHOR["source_note"] not in ics
    assert "DTEND:20270103T140000Z" in ics
    assert "BEGIN:VEVENT" not in export_calendar(
        activities,
        NOW,
        "https://example.test",
        {},
        start=date(2027, 1, 2),
        end=date(2027, 1, 2),
    )
    data = build_month([record], "2027-01", now=NOW)
    assert [d for d, events in data["days"].items() if events] == [
        f"2027-01-{n:02}" for n in [1, 2, 3, 15, 16, 17, 29, 30, 31]
    ]
    july = build_month([record], "2026-07", now=NOW)
    assert [d for d, events in july["days"].items() if events] == ["2026-07-31"]
    august = build_month([record], "2026-08", now=NOW)
    assert all(august["days"][d] for d in ["2026-08-01", "2026-08-02"])
    data = build_month([record], "2026-12", now=NOW)
    assert [d for d, events in data["days"].items() if events] == [
        "2026-12-04",
        "2026-12-05",
        "2026-12-06",
        "2026-12-18",
        "2026-12-19",
        "2026-12-20",
    ]


def test_open_export_cap_and_existing_events_unchanged():
    from app.calendar_export import export_activities, export_calendar
    from app.calendar_export_display import export_range, present_export
    from app.recurrence_store import project

    record = dict(
        activity_id="a",
        activity_title="??",
        notice_id="n",
        notice_title="??",
        timeline={},
        methods=[],
    )
    before = export_calendar(
        export_activities([record]), NOW, "https://example.test", {}
    )
    record["timeline"] = project(
        {("a", None): {}}, {"a": (recurrence_rule(SOURCE), ANCHOR)}
    )[("a", None)]
    activities = export_activities([record])
    result = export_calendar(activities, NOW, "https://example.test", {})
    # All dates now includes the ten confirmed occurrences before December.
    assert result.count("BEGIN:VEVENT") == 24
    assert "202707" not in result
    assert before.replace("END:VCALENDAR\r\n", "") in result
    rows = present_export(
        activities, {}, export_range("all", month="2027-01", now=NOW), now=NOW
    )["rows"]
    assert rows[0]["recurrence_limit"] == "只匯出到 2027/06/22（半年內）"


def test_versioned_store_current_source_and_preservation(summary_db):
    import sqlalchemy as sa
    from test_summary_apply import HTML, reimport

    from app import models as m
    from app.recurrence_store import load, save

    conn, nid, config, schema = summary_db
    reimport(conn, HTML.replace("活動資格：每個帳號", SOURCE["text"]))
    aid = conn.scalar(
        sa.select(m.activities.c.id)
        .where(m.activities.c.notice_id == nid)
        .order_by(m.activities.c.catalog_order)
    )
    tables = [
        m.activities,
        m.methods,
        m.rewards,
        m.original_blocks,
        m.correction_versions,
        m.periods,
    ]
    before = {t.name: list(conn.execute(sa.select(t)).mappings()) for t in tables}
    assert save(conn, aid, ANCHOR, now=NOW) == 1
    second = {
        **ANCHOR,
        "start": "2027-01-01T18:00:00+08:00",
        "end": "2027-01-03T22:00:00+08:00",
    }
    assert save(conn, aid, second, now=NOW) == 2
    value = load(conn, {(aid, None): {}})[(aid, None)]["participation"]
    assert value["recurrence"]["anchor"] == second
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.recurrence_anchors)) == 2
    )
    assert {
        t.name: list(conn.execute(sa.select(t)).mappings()) for t in tables
    } == before
    reimport(conn, HTML)
    assert (
        activity_state(load(conn, {(aid, None): {}})[(aid, None)], NOW) == "時間待確認"
    )


def test_apply_requires_backup_and_explicit_authorization(tmp_path):
    import pytest

    from maintenance.recurrence_rollout import main

    with pytest.raises(ValueError, match="explicit"):
        main(["--output", str(tmp_path / "out")])


def test_rollout_transaction_in_private_database(summary_db):
    import sqlalchemy as sa
    from test_summary_apply import HTML, reimport

    from app import models as m
    from maintenance.recurrence_rollout import apply

    conn, nid, _, _ = summary_db
    reimport(conn, HTML.replace("活動資格：每個帳號", SOURCE["text"]))
    aid = conn.scalar(
        sa.select(m.activities.c.id)
        .where(m.activities.c.notice_id == nid)
        .order_by(m.activities.c.catalog_order)
    )
    result = apply(conn, aid, ANCHOR, now=NOW)
    assert result["anchor_version"] == 1
    assert result["period_count"] > 0


def test_current_note_calendar_and_export_ui(summary_db, settings):
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from test_summary_apply import HTML, reimport

    from app import models as m
    from app.main import create_app, search_connection
    from app.notes import activity_note
    from app.recurrence_store import save

    conn, nid, _, _ = summary_db
    reimport(conn, HTML.replace("活動資格：每個帳號", SOURCE["text"]))
    aid = conn.scalar(
        sa.select(m.activities.c.id)
        .where(m.activities.c.notice_id == nid)
        .order_by(m.activities.c.catalog_order)
    )
    save(conn, aid, ANCHOR, now=NOW)
    note = activity_note(conn, aid, now=NOW)
    assert "2027/01/01 18:00" in str(note)
    app = create_app(settings, clock=lambda: NOW)
    app.dependency_overrides[search_connection] = lambda: conn
    with TestClient(app) as client:
        detail = client.get(f"/activities/{aid}")
        assert detail.status_code == 200
        assert "每兩週舉辦一次，依 2026/07/31 首次舉辦日推算" in detail.text
        for phase in ANCHOR["phases"]:
            assert phase["name"] in detail.text
        for time in ["20:30", "21:00", "22:00"]:
            assert "2027/01/03 " + time in detail.text
        assert "工單" not in detail.text and ANCHOR["source_note"] not in detail.text
        page = client.get(
            "/calendar", params={"month": "2027-01", "export_range": "all"}
        )
        assert page.status_code == 200
        assert "隔週活動" in page.text
        assert "只匯出到 2027/06/22（半年內）" in page.text
        assert f'name="activity" value="{aid}"' in page.text


def test_unmigrated_database_pages(summary_db, settings):
    import sqlalchemy as sa
    from alembic import command
    from fastapi.testclient import TestClient

    from app import models as m
    from app.main import create_app, search_connection

    conn, _, config, _ = summary_db
    aid = conn.scalar(sa.select(m.activities.c.id).limit(1))
    command.downgrade(config, "0029")
    try:
        app = create_app(settings, clock=lambda: NOW)
        app.dependency_overrides[search_connection] = lambda: conn
        with TestClient(app) as client:
            for path in ["/", f"/activities/{aid}", "/calendar?month=2027-01"]:
                assert client.get(path).status_code == 200
    finally:
        command.upgrade(config, "head")


def test_pending_ignores_notice_expiry_and_claim_dates():
    from app.recurrence_store import project

    periods = {
        "participation": {"permanent": True},
        "announcement": {"end": {"date": "2026-01-01"}},
        "claim": {"end": {"date": "2027-01-01"}},
    }
    value = project({("a", None): periods}, {"a": (recurrence_rule(SOURCE), None)})
    assert activity_state(value[("a", None)], NOW) == "時間待確認"


def test_legacy_delivery_projection_is_read_only_and_all_methods(summary_db):
    import sqlalchemy as sa
    from test_summary_apply import HTML, reimport

    from app import models as m
    from app.periods import database_timelines

    conn, nid, _, _ = summary_db
    html = HTML.replace(
        "2026/01/01 ~ 2026/12/31", "1900/01/01 00:00 ~ 2100/12/31 23:59"
    )
    html = html.replace("活動資格：每個帳號", "將於2026/12/21 (一)前陸續寄出")
    reimport(conn, html)
    before = list(conn.execute(sa.select(m.periods)).mappings())
    values = database_timelines(conn)
    changed = [v for v in values.values() if v["participation"].get("deadline_only")]
    assert len(changed) >= 2
    for value in changed:
        assert activity_state(value, datetime(2026, 12, 21, tzinfo=TAIPEI)) == "進行中"
        assert activity_state(value, NOW) == "已結束"
    assert list(conn.execute(sa.select(m.periods)).mappings()) == before


def test_migration_rejects_loss_of_anchor_history(summary_db):
    import pytest
    import sqlalchemy as sa
    from alembic import command
    from test_summary_apply import HTML, reimport

    from app import models as m
    from app.recurrence_store import save

    conn, nid, config, _ = summary_db
    reimport(conn, HTML.replace("活動資格：每個帳號", SOURCE["text"]))
    aid = conn.scalar(
        sa.select(m.activities.c.id)
        .where(m.activities.c.notice_id == nid)
        .order_by(m.activities.c.catalog_order)
    )
    save(conn, aid, ANCHOR, now=NOW)
    with pytest.raises(ValueError, match="Preserve recurrence"):
        command.downgrade(config, "0029_site_summaries")
