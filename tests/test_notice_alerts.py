"""Durable alert state, preview and retries; maple_test and fake HTTP only."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from pydantic import SecretStr
from test_discord_webhook import WEBHOOK
from test_notice_list import page, row
from test_official_http import FakeHTTP, bulletin, reply
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import notice_alerts as alerts
from app.discord_webhook import DiscordWebhook
from app.row_writer import write_rows
from maintenance.cleanup_issue45_fake_calls import snapshot

NOW = datetime(2026, 12, 8, 4, tzinfo=UTC)


@pytest.fixture
def core(summary_db):
    conn, _, config, schema = summary_db
    active, tick = [], [NOW]

    @contextmanager
    def transactions():
        with conn.begin_nested():
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    def no_transaction():
        assert not active, "HTTP may not span an application transaction"

    discord = FakeHTTP()
    discord.before_request = no_transaction
    sender = DiscordWebhook(WEBHOOK, discord)

    def run(rows=(), *, apply=True, details=(), failure=None):
        responses = [bulletin()[0], page(list(rows))]
        if failure:
            responses = [failure]
        for detail in details:
            if isinstance(detail, Exception) or hasattr(detail, "status"):
                responses.append(detail)
            else:
                responses.extend(bulletin(content=detail))
        official = FakeHTTP(*responses)
        official.before_request = no_transaction
        result = alerts.check_once(
            transactions,
            official,
            sender,
            gate=lambda: alerts.alert_gate(conn.engine),
            apply=apply,
            clock=lambda: tick[0],
        )
        return result, official

    yield SimpleNamespace(
        conn=conn,
        config=config,
        schema=schema,
        transactions=transactions,
        tick=tick,
        discord=discord,
        sender=sender,
        run=run,
    )


def stored(core):
    return [
        dict(r)
        for r in core.conn.execute(
            sa.select(m.notice_alerts).order_by(m.notice_alerts.c.url)
        ).mappings()
    ]


def test_skipped_link_preserves_recorded_notices_and_sends_neighbors_once(core):
    old = row(10, title="緊急維護舊公告")
    core.run([old])
    core.discord.responses.append(reply(b"", 204))
    sent = row(11, title="補償舊公告")
    core.run([old, sent], details=["無時間"])
    before = stored(core)
    bad = dict(row(20, title="緊急維護入口"), urlLink="https://example.invalid/promo")
    rows = [row(19, title="異常說明"), bad, row(21, title="補償說明"), old, sent]
    core.discord.responses.extend([reply(b"", 204), reply(b"", 204)])
    result, _ = core.run(rows, details=["無時間", "無時間"])
    assert not result["error"] and result["sent"] == 2
    after = stored(core)
    assert after[:2] == before
    assert len(after) == 4 and not any(r["url"].endswith("=20") for r in after)
    content = [json.loads(c[2]["data"])["content"] for c in core.discord.calls[1:]]
    assert any("異常說明" in c for c in content) and any(
        "補償說明" in c for c in content
    )
    core.run(rows)
    assert stored(core) == after and len(core.discord.calls) == 3


@pytest.mark.parametrize("table", ["notice_alerts", "notice_alert_state"])
def test_source_import_cannot_write_notification_state(core, table):
    before = snapshot(core.conn, core.schema)
    with pytest.raises(ValueError, match="Source row writes"):
        write_rows(core.conn, {table: {"injected": {}}})
    assert snapshot(core.conn, core.schema) == before


def test_first_baseline_dedup_updates_and_nonqualifying_titles(core):
    old = row(1, title="臨時維護")
    result, http = core.run([old])
    assert result["baseline"] and not result["would_send"] and not core.discord.calls
    assert len(http.calls) == 2 and stored(core)[0]["state"] == "skipped"
    core.run([old])
    assert not core.discord.calls
    new = row(2, title="補償公告")
    core.discord.responses.append(reply(b"", 204))
    result, _ = core.run([old, new], details=["12/04 (五) 11:00~13:00"])
    assert result["sent"] == 1 and len(core.discord.calls) == 1
    sent = stored(core)[1]
    assert sent["last_notified_title"] == "補償公告" and sent["last_sent_at"] == NOW
    core.run([old, new])
    assert len(core.discord.calls) == 1
    core.tick[0] += timedelta(minutes=30)
    core.discord.responses.append(reply(b"", 204))
    result, _ = core.run(
        [old, row(2, title="補償公告（更新）")], details=["時間另行公告"]
    )
    assert result["sent"] == 1
    assert json.loads(core.discord.calls[-1][2]["data"])["content"].startswith(
        "🔁 公告更新"
    )
    assert stored(core)[1]["first_seen_at"] == NOW and stored(core)[1]["attempts"] == 1
    core.run([row(2, title="例行維護")])
    assert stored(core)[1]["state"] == "skipped" and len(core.discord.calls) == 2


def test_empty_first_list_still_initializes_and_later_qualifying_notice_sends(core):
    assert core.run()[0]["baseline"]
    assert core.conn.scalar(sa.select(m.notice_alert_state.c.initialized_at)) == NOW
    core.discord.responses.append(reply(b"", 204))
    result, _ = core.run([row(1, title="已知問題")], details=["無時間"])
    assert not result["baseline"] and result["sent"] == 1
    assert (
        "時間：請見官方公告" in json.loads(core.discord.calls[-1][2]["data"])["content"]
    )


@pytest.mark.parametrize("title", ["臨時維護", "例行維護"])
def test_baseline_title_change_is_new_when_never_sent(core, title):
    core.run([row(1, title=title)])
    core.discord.responses.append(reply(b"", 204))
    result, _ = core.run([row(1, title="臨時維護延長")], details=["11:00~延長至15:00"])
    assert result["sent"] == 1 and not result["would_send"][0]["is_update"]
    assert json.loads(core.discord.calls[-1][2]["data"])["content"].startswith("🔧")


def test_preview_does_not_initialize_write_or_send_and_shows_exact_message(core):
    before = snapshot(core.conn, core.schema)
    result, _ = core.run([row(1, title="臨時維護")], apply=False)
    assert result["baseline"] and not result["would_send"]
    assert snapshot(core.conn, core.schema) == before
    core.run()
    before = snapshot(core.conn, core.schema)
    result, _ = core.run(
        [row(1, title="臨時維護")], apply=False, details=["12/04 11:00~13:00"]
    )
    assert (
        len(result["would_send"]) == 1
        and "時間：12/04 11:00～13:00" in result["would_send"][0]["message"]
    )
    assert snapshot(core.conn, core.schema) == before and not core.discord.calls


def test_failed_delivery_retries_off_list_and_stops_after_five_attempts(core, caplog):
    core.run()
    for attempt in range(1, 6):
        core.discord.responses.append(RuntimeError("failed " + WEBHOOK))
        result, _ = core.run(
            [row(1, title="異常公告")] if attempt == 1 else [], details=["11:00~13:00"]
        )
        assert result["failed"] == 1 and len(core.discord.calls) == attempt
        assert stored(core)[0]["attempts"] == attempt
    assert stored(core)[0]["state"] == "failed"
    core.run([])
    assert len(core.discord.calls) == 5
    serialized = (
        json.dumps(snapshot(core.conn, core.schema))
        + json.dumps(stored(core), default=str)
        + caplog.text
    )
    assert WEBHOOK not in serialized and "synthetic-fake-token" not in serialized
    # A new title starts a distinct bounded attempt series.
    core.discord.responses.append(reply(b"", 204))
    result, _ = core.run([row(1, title="異常修正（更新）")], details=["無時間"])
    assert result["sent"] == 1 and stored(core)[0]["attempts"] == 1


def test_429_persists_destination_deadline_without_sleep_or_same_round_retry(core):
    core.run()
    both = [row(1, title="緊急維護"), row(2, title="補償公告")]
    core.discord.responses.append(reply('{"retry_after": 1800.5}', 429))
    result, _ = core.run(both, details=["11:00~13:00", "14:00~15:00"])
    assert result["failed"] == 1 and len(core.discord.calls) == 1
    assert stored(core)[0]["attempts"] == 1 and stored(core)[1]["attempts"] == 0
    core.tick[0] += timedelta(minutes=30)
    result, http = core.run(both)
    assert (
        result["deferred"] == 2
        and len(http.calls) == 2
        and len(core.discord.calls) == 1
    )
    core.tick[0] += timedelta(seconds=1)
    core.discord.responses.extend([reply(b"", 204), reply(b"", 204)])
    result, _ = core.run([], details=["11:00~13:00", "14:00~15:00"])
    assert result["sent"] == 2 and len(core.discord.calls) == 3


def test_official_failure_is_redacted_and_next_check_still_establishes_baseline(
    core, caplog
):
    result, _ = core.run(failure=RuntimeError("official failure " + WEBHOOK))
    assert result["error"] and not core.discord.calls
    assert core.conn.scalar(sa.select(m.notice_alert_state.c.initialized_at)) is None
    assert WEBHOOK not in result["error"] + caplog.text
    assert WEBHOOK not in json.dumps(
        [
            dict(r)
            for r in core.conn.execute(sa.select(m.notice_alert_state)).mappings()
        ],
        default=str,
    )
    assert core.run()[0]["baseline"]


def test_one_detail_404_still_sends_both_notices_with_safe_fallback(core):
    core.run()
    both = [row(1, title="異常公告"), row(2, title="錯誤修正")]
    core.discord.responses.extend([reply(b"", 204), reply(b"", 204)])
    result, _ = core.run(both, details=[reply("gone " + WEBHOOK, 404), "14:00~15:00"])
    assert not result["error"] and result["sent"] == 2
    content = [json.loads(c[2]["data"])["content"] for c in core.discord.calls]
    assert "時間：請見官方公告" in content[0] and "時間：14:00～15:00" in content[1]
    assert "404" in stored(core)[0]["last_error"]
    assert WEBHOOK not in json.dumps(stored(core), default=str)


def test_unsent_pending_title_change_is_still_a_new_notice(core):
    core.run()
    core.discord.responses.append(reply("failure", 500))
    assert (
        core.run([row(1, title="臨時維護")], details=["11:00~13:00"])[0]["failed"] == 1
    )
    core.discord.responses.append(reply(b"", 204))
    result, _ = core.run([row(1, title="維護延長")], details=["11:00~15:00"])
    assert result["sent"] == 1 and not result["would_send"][0]["is_update"]


def test_session_gate_contention_does_no_http_and_unlocks_after_exception(core):
    with alerts.alert_gate(core.conn.engine) as first:
        assert first
        result, http = core.run()
        assert result["busy"] and not http.calls
    with pytest.raises(RuntimeError):
        with alerts.alert_gate(core.conn.engine) as acquired:
            assert acquired
            raise RuntimeError("test release")
    assert core.run()[0]["baseline"]


def test_migration_upgrade_downgrade_preserves_existing_tables(core):
    # Exercise 0021 independently of subsequent migrations and their seed rows.
    command.downgrade(core.config, "0021_notice_alerts")
    before = snapshot(core.conn, core.schema)
    old = {
        k: v
        for k, v in before.items()
        if k not in {"alembic_version", "notice_alerts", "notice_alert_state"}
    }
    command.downgrade(core.config, "0020_qa_scope_and_progress")
    assert not alerts.available(core.conn)
    result, http = core.run()
    assert "0021_notice_alerts" in result["error"] and not http.calls
    command.upgrade(core.config, "0021_notice_alerts")
    assert alerts.available(core.conn)
    after = snapshot(core.conn, core.schema)
    assert {k: after[k] for k in old} == old
    assert not stored(core)
    assert (
        core.conn.scalar(
            sa.text(f'SELECT version_num FROM "{core.schema}".alembic_version')
        )
        == "0021_notice_alerts"
    )


def test_cli_default_is_readonly_preview_and_apply_is_explicit(
    core, monkeypatch, capsys
):
    core.run()
    monkeypatch.setattr(
        alerts,
        "Settings",
        lambda: SimpleNamespace(
            maple_test_database_url="postgresql://localhost/maple_test",
            discord_webhook_url=SecretStr(WEBHOOK),
        ),
    )
    monkeypatch.setattr(
        alerts,
        "create_database",
        lambda _: SimpleNamespace(
            engine=SimpleNamespace(begin=core.transactions), close=lambda: None
        ),
    )
    original_gate = alerts.alert_gate
    monkeypatch.setattr(alerts, "alert_gate", lambda _: original_gate(core.conn.engine))
    commands = []
    original = core.conn.exec_driver_sql
    monkeypatch.setattr(
        core.conn,
        "exec_driver_sql",
        lambda sql, *a, **kw: (
            commands.append(sql)
            if sql == "SET TRANSACTION READ ONLY"
            else original(sql, *a, **kw)
        ),
    )
    monkeypatch.setattr(alerts, "DiscordWebhook", lambda _: core.sender)

    def official():
        return FakeHTTP(
            bulletin()[0],
            page([row(1, title="臨時維護")]),
            *bulletin(content="11:00~13:00"),
        )

    monkeypatch.setattr(alerts, "OfficialHTTP", official)
    before = snapshot(core.conn, core.schema)
    args = ["--once", "--database", "maple_test"]
    assert alerts.main(args) == 0
    output = capsys.readouterr().out
    assert (
        "would_send" in output
        and "時間：11:00～13:00" in output
        and WEBHOOK not in output
    )
    assert (
        commands
        and snapshot(core.conn, core.schema) == before
        and not core.discord.calls
    )
    core.discord.responses.append(reply(b"", 204))
    assert alerts.main(args + ["--apply"]) == 0
    assert len(core.discord.calls) == 1 and stored(core)[0]["state"] == "sent"
