"""Fixed-clock scheduling and fake official responses; no paid or live services."""

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from test_discovery_worker import background as background
from test_notice_jobs import event_row
from test_official_http import reply
from test_retrieval import FakeEmbeddings
from test_summary_apply import HTML, URL
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.config import Settings
from app.discovery import record_import
from app.embedding_models import DEFAULT_E5_REVISION
from app.node_backup.html import fingerprint
from app.notice_jobs import DiscoveryBusy, check_notices
from app.notice_schedule import TAIPEI, NoticeSchedule, check_due, latest_slot
from app.periods import FIXED_NOW
from app.qa_index import build_index


def at(day, hour=14, minute=10):
    return datetime(2026, 12, day, hour, minute, tzinfo=TAIPEI)


def run(when, pages=1, error=None):
    return dict(checked_at=when, pages=pages, error_type=error)


@pytest.mark.parametrize("value", ["", "00:00", "14:10", "23:59"])
def test_schedule_setting_accepts_only_blank_or_taipei_clock(value):
    assert (
        Settings(_env_file=None, notice_auto_check_time=value).notice_auto_check_time
        == value
    )


@pytest.mark.parametrize(
    "value", ["24:00", "14:60", "1:10", "14:1", " 14:10", "14:10:00", "\n", "１４:１０"]
)
def test_schedule_setting_rejects_bad_time_at_startup(value):
    with pytest.raises(ValidationError, match="NOTICE_AUTO_CHECK_TIME"):
        Settings(_env_file=None, notice_auto_check_time=value)


def test_due_slot_boundaries_manual_success_navigation_and_future_records():
    assert latest_slot(at(20, 10), "14:10") == at(19)
    assert latest_slot(at(20), "14:10") == at(20)
    assert latest_slot(at(20).astimezone(UTC), "14:10") == at(20)
    assert not check_due(at(20), "", [])
    assert check_due(at(20), "14:10", [run(at(19, 15))])
    assert not check_due(at(20, 15), "14:10", [run(at(20, 14, 30))])
    assert check_due(at(20, 15), "14:10", [run(at(20, 14, 30), pages=0)])
    assert check_due(at(20), "14:10", [run(at(21))])


def test_retry_limits_partial_list_failures_and_next_day_reset():
    rows = [run(at(20), 0, "TimeoutError")]
    assert not check_due(at(20, 14, 39), "14:10", rows)
    assert check_due(at(20, 14, 40), "14:10", rows)
    rows += [run(at(20, 14, 40), 1, "IncompleteList")]
    assert check_due(at(20, 15, 10), "14:10", rows)
    rows += [run(at(20, 15, 10), 0, "TimeoutError")]
    assert not check_due(at(20, 23), "14:10", rows)
    assert check_due(at(21), "14:10", rows)
    assert not check_due(at(20, 16), "14:10", rows + [run(at(20, 15, 30))])


def scheduler(b, now):
    service = NoticeSchedule(
        b.conn.engine,
        b.http,
        b.worker,
        check_time="14:10",
        clock=lambda: now[0],
        transactions=b.transactions,
        gate=b.gate,
        autostart=False,
    )
    service.ready_at = now[0] + timedelta(minutes=5)
    return service


def seed_preserved_data(b):
    """Use populated history on the same notice that will be reimported."""
    conn = b.conn
    nid = record_import(
        conn, URL, FIXED_NOW, {"title": "Summary", "html": HTML}, None, None
    )
    activity = (
        conn.execute(sa.select(m.activities).where(m.activities.c.notice_id == nid))
        .mappings()
        .first()
    )
    aid, sid = activity["id"], activity["snapshot_id"]
    method = (
        conn.execute(
            sa.select(m.method_versions).where(m.method_versions.c.activity_id == aid)
        )
        .mappings()
        .first()
    )
    mid, vid = method["method_id"], method["activity_version_id"]
    conn.execute(
        m.rewards.insert().values(
            id="kept-reward",
            activity_id=aid,
            method_id=mid,
            activity_version_id=vid,
            snapshot_id=sid,
            name="Saved reward",
        )
    )
    conn.execute(
        m.correction_versions.insert().values(
            activity_id=aid,
            method_id=mid,
            method_title="Personal method",
            field="steps",
            text="Personal edit",
            action="save",
            baseline={},
            origin="web",
        )
    )
    conn.execute(
        m.watches.insert().values(
            id=aid,
            kind="activity",
            label="Saved watch",
            version="old",
            seen_version="old",
        )
    )
    conn.execute(
        m.split_versions.insert().values(
            notice_id=nid,
            snapshot_id=sid,
            fingerprint="saved",
            entries=[],
            action="add",
            created_at=FIXED_NOW,
        )
    )
    conn.execute(
        m.infographic_versions.insert().values(
            activity_id=aid,
            big_number="1",
            number_label="Saved",
            advice="Personal advice",
            selected_rewards=[],
        )
    )
    conn.execute(
        m.calendar_exports.insert().values(
            activity_id=aid,
            version="saved",
            reminder_versions={"kept": "old"},
            exported_at=FIXED_NOW,
        )
    )
    ignored_url = "https://maplestory.beanfun.com/bulletin?bid=999999"
    ignored = fingerprint(ignored_url)[:24]
    conn.execute(
        m.notices.insert().values(
            id=ignored, url=ignored_url, title="Ignored notice", kind="related"
        )
    )
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=ignored,
            checked_at=FIXED_NOW,
            attempts=1,
            result={"outcome": "unmatched", "ignored": True},
        )
    )
    build_index(b.transactions, FakeEmbeddings(), DEFAULT_E5_REVISION)
    return nid, sid


def nonempty_snapshot(connection, tables):
    result = {}
    for table in tables:
        rows = list(connection.execute(sa.select(table)).mappings())
        assert rows, f"Protection test must populate {table.name}"
        result[table.name] = sorted(repr(dict(row)) for row in rows)
    return result


def test_missed_days_startup_grace_manual_check_and_sleep_resume(background):
    b, now = background, [at(20, 10)]
    b.http.candidates = [event_row(1)]
    service = scheduler(b, now)
    assert not service.run_once()
    now[0] += timedelta(minutes=5)
    assert service.run_once()
    assert not service.run_once()
    now[0] = at(20)
    assert service.run_once()
    now[0] = at(20, 14, 30)
    check_notices(b.transactions, b.http, lambda: now[0], b.gate)
    now[0] = at(21, 14, 9)
    assert not service.run_once()
    now[0] = at(23, 10)
    assert service.run_once()  # Multiple missed days still produce only one check.
    assert not service.run_once()
    assert b.conn.scalar(sa.select(sa.func.count()).select_from(m.discovery_runs)) == 4
    service.close()
    now[0] = at(24)
    assert not service.run_once()


def test_failures_survive_restart_and_do_not_modify_existing_activities(background):
    b, now = background, [at(20)]
    seed_preserved_data(b)
    tables = [m.activities, m.rewards, m.notices, m.notice_registry]
    before = nonempty_snapshot(b.conn, tables)
    b.http.request = Mock(side_effect=TimeoutError("fake official outage"))
    service = scheduler(b, now)
    now[0] += timedelta(minutes=5)
    assert service.run_once()
    assert not service.run_once()
    now[0] += timedelta(minutes=30)
    assert service.run_once()
    service = scheduler(b, now)  # A fresh scheduler must use durable failures.
    now[0] += timedelta(minutes=5)
    assert not service.run_once()
    now[0] += timedelta(minutes=25)
    assert service.run_once()
    now[0] += timedelta(hours=3)
    assert not service.run_once()
    assert b.http.request.call_count == 3
    assert service.view(b.conn)["failure_reason"] == "連線逾時"
    now[0] = at(21)
    assert service.run_once()
    assert nonempty_snapshot(b.conn, tables) == before


def test_busy_gate_is_not_failure_and_unrecorded_exception_backs_off(
    background, caplog
):
    b, now = background, [at(20)]
    service = scheduler(b, now)
    now[0] += timedelta(minutes=5)

    @contextmanager
    def busy():
        raise DiscoveryBusy()
        yield

    service.gate = busy
    assert not service.run_once() and service.retry_at is None
    service.gate = b.gate
    service.transactions = Mock(side_effect=RuntimeError("database offline"))
    assert not service.run_once()
    assert "RuntimeError: database offline" in caplog.text
    assert caplog.records[-1].exc_info
    now[0] += timedelta(minutes=29)
    assert not service.run_once()
    assert service.transactions.call_count == 1
    now[0] += timedelta(minutes=1)
    assert not service.run_once()
    assert service.transactions.call_count == 2


def test_automatic_check_wakes_existing_import_worker_and_preserves_other_tables(
    background,
):
    b, now = background, [at(20)]
    nid, old_snapshot = seed_preserved_data(b)
    b.http.candidates = [{**event_row(1, "Summary", date="2026/12/20"), "urlLink": URL}]
    b.http.responses[URL] = [reply(HTML.replace("測試幣十枚", "測試幣二十枚"))]
    protected = [
        t
        for t in m.metadata.tables.values()
        if t.name
        in {
            "correction_versions",
            "watches",
            "split_versions",
            "calendar_exports",
            "infographic_versions",
            "retrieval_vectors",
        }
    ]
    before = nonempty_snapshot(b.conn, protected)
    ignored_before = b.conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id != nid
        )
    )
    calls_before = b.conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
    service = scheduler(b, now)
    service.worker = Mock(wraps=b.worker)
    now[0] += timedelta(minutes=5)
    assert service.run_once()
    service.worker.enqueue.assert_called_once()
    assert b.worker.run_once()
    assert not b.worker.run_once()
    assert (
        b.conn.scalar(
            sa.select(m.notice_registry.c.snapshot_id).where(
                m.notice_registry.c.notice_id == nid
            )
        )
        != old_snapshot
    )
    assert nonempty_snapshot(b.conn, protected) == before
    assert (
        b.conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id != nid
            )
        )
        == ignored_before
    )
    assert ignored_before["ignored"] is True
    assert (
        b.conn.scalar(sa.select(sa.func.count()).select_from(m.model_calls))
        == calls_before
    )


def test_startup_disabled_missing_database_schema_and_read_only(monkeypatch):
    for kwargs in (
        {},
        {"check_time": "14:10"},
        {"check_time": "14:10", "read_only": True},
    ):
        service = NoticeSchedule(None, Mock(), None, **kwargs)
        service.start()
        assert service.ready_at is None and service.thread is None
    engine = Mock()
    connection = Mock()
    connection.get_execution_options.return_value = {}
    engine.connect.return_value = nullcontext(connection)
    inspector = Mock()
    inspector.get_multi_columns.return_value = {}
    monkeypatch.setattr(sa, "inspect", lambda _: inspector)
    service = NoticeSchedule(engine, Mock(), None, check_time="14:10", autostart=False)
    service.start()
    assert service.ready_at is None
    inspector.get_multi_columns.return_value = {
        (None, t.name): [{"name": c.name} for c in t.c]
        for t in m.metadata.tables.values()
    }
    service.start()
    assert service.ready_at is not None and service.thread is None


def test_scheduler_loop_checks_current_clock_and_stops_promptly():
    service = NoticeSchedule(None, Mock(), None)
    service.run_once = Mock(side_effect=service.stop_event.set)
    service._loop()
    service.run_once.assert_called_once()


def test_automatic_and_manual_check_import_the_same_data(background):
    b, now = background, [at(20)]
    b.http.candidates = [event_row(1, date="2026/12/20")]

    def snapshot():
        # Only sequence-generated IDs and their run reference may differ.
        return {
            t.name: sorted(
                repr(
                    {
                        k: v
                        for k, v in r.items()
                        if not (k == "id" and t.c.id.identity is not None)
                        and not (t.name == "notice_jobs" and k == "run_id")
                    }
                )
                for r in b.conn.execute(sa.select(t)).mappings()
            )
            for t in m.metadata.tables.values()
        }

    with b.conn.begin_nested() as savepoint:
        service = scheduler(b, now)
        now[0] += timedelta(minutes=5)
        assert service.run_once()
        while b.worker.run_once():
            pass
        automatic = snapshot()
        savepoint.rollback()
    with b.conn.begin_nested():
        check_notices(b.transactions, b.http, lambda: now[0], b.gate)
        while b.worker.run_once():
            pass
        assert snapshot() == automatic


def test_stop_during_http_prevents_late_database_write(background):
    b, now = background, [at(20)]
    service = scheduler(b, now)
    now[0] += timedelta(minutes=5)
    b.http.before_request = service.close
    b.http.calls.clear()
    before = list(b.conn.execute(sa.select(m.discovery_runs)).mappings())
    assert not service.run_once()
    assert list(b.conn.execute(sa.select(m.discovery_runs)).mappings()) == before
    assert service.retry_at is None
    assert len(b.http.calls) == 1  # No next-page request after shutdown.


def test_start_uses_real_schema_and_lifecycle_honors_read_only(background, settings):
    from fastapi.testclient import TestClient

    from app.db import Database
    from app.main import create_app

    b, now = background, [at(20)]
    service = scheduler(b, now)
    service.ready_at = None
    engine = Mock()
    engine.connect.return_value = nullcontext(b.conn)
    service.engine = engine
    service.start()
    assert service.ready_at == now[0] + timedelta(minutes=5)

    for read_only in (False, True):
        settings.maple_py_read_only = read_only
        lifecycle = Mock()
        app = create_app(settings, database=Database(), notice_schedule=lifecycle)
        with TestClient(app):
            assert lifecycle.start.call_count == int(not read_only)
        lifecycle.close.assert_called_once()


def test_get_pages_do_not_invoke_schedule_or_write(background):
    b = background
    b.app.state.notice_schedule = Mock()
    before = {
        t.name: list(b.conn.execute(sa.select(t)).mappings())
        for t in m.metadata.tables.values()
    }
    for path in ("/discover", "/discover/status.json"):
        assert b.client.get(path).status_code == 200
    b.app.state.notice_schedule.run_once.assert_not_called()
    assert {
        t.name: list(b.conn.execute(sa.select(t)).mappings())
        for t in m.metadata.tables.values()
    } == before
